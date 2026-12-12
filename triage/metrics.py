"""Monitoring queries over the runs/feedback tables (used by the UI Ops tab and CI cost report)."""
import time

from . import store


def summary(hours: int = 24) -> dict:
    since = time.time() - hours * 3600
    n, cost, tok, lat, cache, calls = store.query(
        "SELECT COUNT(*),COALESCE(SUM(cost_usd),0),COALESCE(SUM(tokens),0),COALESCE(AVG(latency_s),0),"
        "COALESCE(SUM(cache_hits),0),COALESCE(SUM(model_calls),0) FROM runs WHERE ts>?", (since,))[0]
    outcomes = dict(store.query("SELECT outcome,COUNT(*) FROM runs WHERE ts>? GROUP BY outcome", (since,)))
    fb = dict(store.query("SELECT decision,COUNT(*) FROM feedback WHERE ts>? GROUP BY decision", (since,)))
    approve, reject = fb.get("approve", 0), fb.get("reject", 0)
    return {"window_hours": hours, "runs": n, "cost_usd": round(cost, 5), "tokens": tok,
            "avg_latency_s": round(lat, 2), "cache_hits": cache, "model_calls": calls,
            "cache_hit_rate": round(cache / max(cache + calls, 1), 3), "outcomes": outcomes,
            "approval_rate": round(approve / max(approve + reject, 1), 3), "feedback": fb,
            "error_rate": round(sum(v for k, v in outcomes.items() if k.startswith(("error", "budget", "failed")))
                                / max(n, 1), 3)}
