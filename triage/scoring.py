# ruff: noqa: E501
"""Evaluation scores. Two kinds, both computed on every run and (when Langfuse keys exist) attached to that run's Langfuse trace:

  rag.*      did retrieval and grounding work? (reference-free: measured from what the run retrieved, cited and verified)
  product.*  did the product do its job? (task success, verifier pass rate, cost, latency, user or human feedback)

Every score is also stored in SQLite (table eval_scores), so the Evals tab and the markdown report work without Langfuse.
In Langfuse open Tracing -> pick a trace -> Scores, or the Scores page, and filter by name (e.g. rag.faithfulness)."""
import os
import time

import pandas as pd

from . import store


def _ensure() -> None:
    store.execute("CREATE TABLE IF NOT EXISTS eval_scores (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, thread_id TEXT, kind TEXT, "
                  "name TEXT, value REAL, comment TEXT, pushed INTEGER DEFAULT 0)")
    store.execute("CREATE TABLE IF NOT EXISTS trace_ids (thread_id TEXT PRIMARY KEY, trace_id TEXT)")


_client = None


def lf():
    global _client
    if _client is None:
        _client = False
        if os.getenv("LANGFUSE_PUBLIC_KEY") and os.getenv("LANGFUSE_SECRET_KEY"):
            try:
                from langfuse import Langfuse
                _client = Langfuse()
            except Exception:  # never break a run because of monitoring
                _client = False
    return _client or None


def trace_id_of(handler) -> str | None:
    v = getattr(handler, "last_trace_id", None)
    if v:
        return v
    try:
        return handler.get_trace_id()
    except Exception:
        return None


def push(trace_id: str | None, name: str, value: float, comment: str = "") -> bool:
    c = lf()
    if not (c and trace_id):
        return False
    try:
        if hasattr(c, "create_score"):
            c.create_score(trace_id=trace_id, name=name, value=float(value), comment=comment[:500], data_type="NUMERIC")
        else:
            c.score(trace_id=trace_id, name=name, value=float(value), comment=comment[:500])
        return True
    except Exception:
        return False


def record(thread_id: str, scores: list[tuple], trace_id: str | None = None) -> None:
    """scores: (kind, name, value, comment). None values are skipped."""
    _ensure()
    if trace_id:
        store.execute("INSERT OR REPLACE INTO trace_ids VALUES (?,?)", (thread_id, trace_id))
    else:
        r = store.query("SELECT trace_id FROM trace_ids WHERE thread_id=?", (thread_id,))
        trace_id = r[0][0] if r else None
    for kind, name, value, comment in scores:
        if value is None:
            continue
        pushed = push(trace_id, f"{kind}.{name}", value, comment)
        store.execute("INSERT INTO eval_scores (ts,thread_id,kind,name,value,comment,pushed) VALUES (?,?,?,?,?,?,?)",
                      (time.time(), thread_id, kind, name, float(value), comment[:300], int(pushed)))
    c = lf()
    if c:
        try:
            c.flush()
        except Exception:
            pass


def _ratio(a, b):
    return round(a / b, 4) if b else None


def run_scores(meter, outcome_ok: bool, comment: str = "") -> list[tuple]:
    """Product scores every app shares."""
    return [("product", "task_success", 1.0 if outcome_ok else 0.0, comment),
            ("product", "latency_s", round(time.time() - meter.started, 2), "wall time of the run"),
            ("product", "cost_usd", round(meter.cost_usd, 6), "LLM spend of the run"),
            ("product", "tokens", meter.tokens, "tokens used")]


def summary() -> pd.DataFrame:
    _ensure()
    rows = store.query("SELECT kind, name, COUNT(*), AVG(value), MIN(value), MAX(value), SUM(pushed) FROM eval_scores GROUP BY kind, name ORDER BY kind DESC, name")
    last = {(k, n): v for k, n, v in store.query("SELECT kind, name, value FROM eval_scores WHERE id IN (SELECT MAX(id) FROM eval_scores GROUP BY kind, name)")}
    return pd.DataFrame([{"Type": k, "Metric": f"{k}.{n}", "Runs": c, "Mean": round(a, 3), "Min": round(lo, 3), "Max": round(hi, 3), "Latest": round(last[(k, n)], 3),
                          "In Langfuse": f"{int(p or 0)}/{c}"} for k, n, c, a, lo, hi, p in rows])


def per_run(limit: int = 15) -> pd.DataFrame:
    _ensure()
    rows = store.query("SELECT thread_id, kind, name, value FROM eval_scores WHERE thread_id IN (SELECT thread_id FROM eval_scores GROUP BY thread_id ORDER BY MAX(ts) DESC LIMIT ?)", (limit,))
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows, columns=["run", "kind", "name", "value"])
    df["metric"] = df.kind + "." + df.name
    out = df.pivot_table(index="run", columns="metric", values="value", aggfunc="last").round(3)
    out.index = [i[:8] for i in out.index]
    return out


def report_md(title: str, descr: dict) -> str:
    s = summary()
    if s.empty:
        return f"# {title}: eval report\n\nNo runs scored yet."
    L = [f"# {title}: eval report", "", f"Generated {time.strftime('%Y-%m-%d %H:%M')} from {int(s.Runs.max())} scored run(s).", ""]
    for kind, head in (("rag", "Retrieval and grounding (RAG) evals"), ("product", "Product evals"), ("offline", "Offline golden-set evals")):
        d = s[s.Type == kind]
        if d.empty:
            continue
        L += [f"## {head}", "", "| Metric | What it measures | Runs | Mean | Min | Max |", "|---|---|---|---|---|---|"]
        L += [f"| {r.Metric} | {descr.get(r.Metric, '')} | {r.Runs} | {r.Mean} | {r.Min} | {r.Max} |" for r in d.itertuples()]
        L.append("")
    return "\n".join(L)


DESCR = {
    "rag.code_recall": "share of error codes in the log that appear in a retrieved chunk (did retrieval find the right runbook?)",
    "rag.context_cited": "share of retrieved chunks the analyst actually cited (is retrieved context used, not ignored?)",
    "rag.faithfulness": "share of verifier grounding and policy checks that passed (is the report supported by the log and runbooks?)",
    "product.task_success": "1 if a verified, schema-valid incident report was produced",
    "product.verifier_revisions": "number of revision loops the verifier forced (lower is better)",
    "product.human_approved": "1 if the on-call human approved the report, 0 if rejected (real user feedback)",
    "product.latency_s": "wall time per run, seconds", "product.cost_usd": "LLM cost per run", "product.tokens": "tokens per run",
    "offline.score": "weighted score on the golden incident set (schema, codes, severity, no secret leak)",
}


def online(vals: dict, meter) -> list[tuple]:
    ctx, codes = vals.get("context") or [], vals.get("codes") or []
    ana, rep, v = vals.get("analysis") or "", vals.get("report") or {}, vals.get("verdict") or {}
    checks = v.get("checks") or []
    s = []
    if codes:
        hit = sum(any(c in (h.get("text", "") + h.get("source", "")) for h in ctx) for c in codes)
        s.append(("rag", "code_recall", _ratio(hit, len(codes)), f"{hit}/{len(codes)} codes found in retrieved context"))
    if ctx:
        cited = sum(h["source"] in ana for h in ctx)
        s.append(("rag", "context_cited", _ratio(cited, len(ctx)), f"{cited}/{len(ctx)} chunks cited"))
    if checks:
        s.append(("rag", "faithfulness", _ratio(sum(c["ok"] for c in checks), len(checks)), "; ".join(v.get("issues", []))[:200]))
    s += run_scores(meter, bool(rep) and bool(v.get("ok")), "report verified" if v.get("ok") else "no verified report")
    s.append(("product", "verifier_revisions", vals.get("revisions", 0), "revision loops"))
    return s
