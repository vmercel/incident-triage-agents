"""Single entry point used by UI, evals and tests: kill switch, budgets, tracing, metrics."""
import os
import time

from . import llm, scoring, store
from .config import kill_switch, settings
from .graph import build
from .prompts import load

_graph = None


def get_graph():
    global _graph
    if _graph is None:
        _graph = build()
    return _graph


def _handler():
    if not os.getenv("LANGFUSE_PUBLIC_KEY"):
        return []
    try:
        try:
            from langfuse.langchain import CallbackHandler  # langfuse v3
        except ImportError:
            from langfuse.callback import CallbackHandler  # langfuse v2
        return [CallbackHandler()]
    except Exception:
        return []


def _cfg(thread_id: str, meter: llm.Meter) -> dict:
    return {"configurable": {"thread_id": thread_id, "meter": meter}, "callbacks": _handler(),
            "recursion_limit": settings().recursion_limit,
            "metadata": {"langfuse_session_id": thread_id}}


def _record(thread_id: str, meter: llm.Meter, outcome: str, codes: list[str]) -> None:
    store.execute("INSERT INTO runs (ts,thread_id,outcome,model_calls,tokens,cost_usd,latency_s,cache_hits,error_codes,"
                  "prompt_version) VALUES (?,?,?,?,?,?,?,?,?,?)",
                  (time.time(), thread_id, outcome, meter.calls, meter.tokens, meter.cost_usd,
                   time.time() - meter.started, meter.cache_hits, ",".join(codes),
                   f"a{load('analyst')[1]}-d{load('drafter')[1]}"))


def _drive(thread_id: str, inp, update: dict | None = None, as_node: str | None = None) -> dict:
    if kill_switch():
        return {"outcome": "kill_switch"}
    meter = llm.Meter()
    g, cfg = get_graph(), _cfg(thread_id, meter)
    try:
        llm.check_daily_budget()
        if update is not None:
            g.update_state(cfg, update, as_node=as_node)
        g.invoke(inp, cfg)
        vals = g.get_state(cfg).values
    except llm.BudgetExceeded as e:
        vals = {"outcome": f"budget_exceeded: {e}"}
    except Exception as e:  # graceful degradation: never crash the UI, always log
        vals = {"outcome": f"error: {type(e).__name__}: {e}"[:300]}
    _record(thread_id, meter, vals.get("outcome") or "awaiting_approval", vals.get("codes", []))
    if update is None:  # score the first pass (the run up to the approval gate) once
        try:
            cbs = cfg.get("callbacks") or []
            scoring.record(thread_id, scoring.online(vals, meter), scoring.trace_id_of(cbs[0]) if cbs else None)
        except Exception:
            pass
    return vals


def start(thread_id: str, log: str) -> dict:
    return _drive(thread_id, {"log": log, "events": []})


def decide(thread_id: str, approve: bool, reason: str = "") -> dict:
    g = get_graph()
    vals = g.get_state(_cfg(thread_id, llm.Meter())).values
    store.execute("INSERT INTO feedback (ts,thread_id,decision,reason,report_json,log_excerpt) VALUES (?,?,?,?,?,?)",
                  (time.time(), thread_id, "approve" if approve else "reject", reason,
                   str(vals.get("report")), vals.get("log", "")[:500]))
    try:
        scoring.record(thread_id, [("product", "human_approved", 1.0 if approve else 0.0, reason[:200])])
    except Exception:
        pass
    return _drive(thread_id, None, {"approved": approve, "reason": reason}, as_node="supervisor")


def state(thread_id: str) -> tuple[dict, tuple]:
    snap = get_graph().get_state(_cfg(thread_id, llm.Meter()))
    return snap.values, snap.next


def history_len(thread_id: str) -> int:
    return len(list(get_graph().get_state_history(_cfg(thread_id, llm.Meter()))))
