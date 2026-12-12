"""LLM gateway: model routing, budget enforcement, caching, retries, token/cost accounting, mock mode."""
import hashlib
import json
import time
from dataclasses import dataclass, field

from pydantic import BaseModel

from . import store
from .config import PRICES, mock_llm, settings


class BudgetExceeded(RuntimeError):
    pass


@dataclass
class Meter:
    """Per-run accounting. Lives in graph config, not global state."""
    tokens: int = 0
    cost_usd: float = 0.0
    calls: int = 0
    cache_hits: int = 0
    tin: int = 0
    tout: int = 0
    models: list = field(default_factory=list)
    started: float = field(default_factory=time.time)

    def charge(self, model: str, tin: int, tout: int) -> None:
        pi, po = PRICES.get(model, PRICES["openai/gpt-oss-120b"])
        self.tokens += tin + tout
        self.tin += tin
        self.tout += tout
        self.models.append(model)
        self.cost_usd += (tin * pi + tout * po) / 1e6
        self.calls += 1
        s = settings()
        if self.cost_usd > s.run_max_usd or self.tokens > s.run_max_tokens:
            raise BudgetExceeded(f"run budget exceeded: ${self.cost_usd:.4f}, {self.tokens} tokens")


def daily_spend() -> float:
    day = time.time() - 86400
    rows = store.query("SELECT COALESCE(SUM(cost_usd),0) FROM runs WHERE ts>?", (day,))
    return float(rows[0][0])


def check_daily_budget() -> None:
    if daily_spend() >= settings().daily_max_usd:
        raise BudgetExceeded("daily budget exhausted")


def _key(model: str, system: str, user: str, schema: str) -> str:
    return hashlib.sha256(json.dumps([model, system, user, schema]).encode()).hexdigest()


def _chat(model: str):
    from langchain_groq import ChatGroq
    return ChatGroq(model=model, temperature=0, max_retries=3, timeout=30)


def _is_missing_model(e: Exception) -> bool:
    t = f"{type(e).__name__} {e}".lower()
    return "model_not_found" in t or "notfounderror" in t or "decommissioned" in t


def _mock_text(system: str, user: str) -> str:
    codes = next((ln[7:] for ln in user.splitlines() if ln.startswith("Codes: ")), "[]")
    log = user.split("Log:\n", 1)[-1].strip().splitlines()[:1]
    return f"Mock analysis: codes={codes}. Evidence: {log[0][:200] if log else 'n/a'}"


def _mock_structured(schema: type[BaseModel], user: str) -> BaseModel:
    from .guardrails import extract_codes
    log = user.split("Log excerpt:", 1)[-1]  # only the log decides severity, not retrieved context
    codes = extract_codes(log)
    sev = "SEV-1" if any(w in log.lower() for w in ("prod", "outage", "critical", "down")) else "SEV-3"
    code = codes[0] if codes else "UNKNOWN"
    return schema(title=f"{code} detected in production services"[:100], severity=sev, error_codes=codes,
                  root_cause=f"Logs show {code}; see runbook context for the likely cause.",
                  recommended_fix="Follow the matched runbook, then verify service health.", confidence=0.4)


def complete(role: str, system: str, user: str, meter: Meter, config: dict | None = None) -> str:
    """role='cheap' | 'strong'."""
    s = settings()
    model = s.cheap_model if role == "cheap" else s.strong_model
    k = _key(model, system, user, "")
    hit = store.query("SELECT value FROM cache WHERE key=?", (k,))
    if hit:
        meter.cache_hits += 1
        return hit[0][0]
    if mock_llm():
        out = _mock_text(system, user)
        meter.charge("mock", len(user) // 4, len(out) // 4)
    else:
        from langchain_core.messages import HumanMessage, SystemMessage
        msgs = [SystemMessage(content=system), HumanMessage(content=user)]
        try:
            r = _chat(model).invoke(msgs, config=config)
        except Exception as e:  # cheap model unavailable on this account: fall back to the strong model
            if model == s.strong_model or not _is_missing_model(e):
                raise
            model = s.strong_model
            r = _chat(model).invoke(msgs, config=config)
        um = r.usage_metadata or {}
        meter.charge(model, um.get("input_tokens", 0), um.get("output_tokens", 0))
        out = r.content
    store.execute("INSERT OR REPLACE INTO cache VALUES (?,?,?)", (k, out, time.time()))
    return out


def structured(role: str, system: str, user: str, schema: type[BaseModel], meter: Meter,
               config: dict | None = None, attempts: int = 2) -> BaseModel:
    """Structured output with validation-error repair loop."""
    s = settings()
    model = s.cheap_model if role == "cheap" else s.strong_model
    if mock_llm():
        out = _mock_structured(schema, user)
        meter.charge("mock", len(user) // 4, 80)
        return out
    from langchain_core.messages import HumanMessage, SystemMessage
    runnable = _chat(model).with_structured_output(schema, include_raw=True)
    fallback = _chat(s.strong_model).with_structured_output(schema, include_raw=True) if model != s.strong_model else None
    msgs = [SystemMessage(content=system), HumanMessage(content=user)]
    last_err = None
    for _ in range(attempts):
        try:
            res = runnable.invoke(msgs, config=config)
        except Exception as e:
            if fallback is None or not _is_missing_model(e):
                raise
            model, runnable, fallback = s.strong_model, fallback, None
            res = runnable.invoke(msgs, config=config)
        um = getattr(res["raw"], "usage_metadata", None) or {}
        meter.charge(model, um.get("input_tokens", 0), um.get("output_tokens", 0))
        if res.get("parsed") is not None:
            return res["parsed"]
        last_err = res.get("parsing_error")
        msgs.append(HumanMessage(content=f"Your last output failed validation: {last_err}. Return valid JSON only."))
    raise ValueError(f"structured output failed: {last_err}")
