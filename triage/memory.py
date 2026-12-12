"""Memory layers.
Short-term: the LangGraph checkpoint for the thread (state + every superstep), resumable after the approval pause.
Long-term semantic: runbooks table (seed + learned from approved reports).
Long-term episodic: episodes table (past incidents with the human decision and rejection reasons), recalled by similarity."""
import time

from . import rag, store

COLS = "id,ts,thread_id,error_codes,severity,title,root_cause,fix,decision,reason"


def _row(r) -> dict:
    keys = COLS.split(",")
    d = dict(zip(keys, r, strict=True))
    d["error_codes"] = [c for c in (d["error_codes"] or "").split(",") if c]
    return d


def similar_episodes(codes: list[str], text: str, k: int = 3) -> list[dict]:
    qt = set(rag.tokens(text))
    out = []
    for r in store.query(f"SELECT {COLS} FROM episodes ORDER BY id DESC LIMIT 300"):
        e = _row(r)
        ec, qc = set(e["error_codes"]), set(codes)
        jc = len(ec & qc) / max(len(ec | qc), 1)
        et = set(rag.tokens(e["title"] + " " + e["root_cause"]))
        jt = len(et & qt) / max(len(et), 1)
        score = 2 * jc + jt
        if jc > 0 or score > 0.25:
            out.append({**e, "similarity": round(score, 2)})
    return sorted(out, key=lambda e: -e["similarity"])[:k]


def lessons(episodes: list[dict]) -> list[str]:
    """Human rejections of similar incidents become instructions for the drafter."""
    return [f"A human rejected a similar report ({e['title']}, {e['severity']}): {e['reason']}"
            for e in episodes if e["decision"] == "reject" and e.get("reason")]


def write_episode(thread_id: str, report: dict, decision: str, reason: str = "") -> None:
    store.execute("INSERT INTO episodes (ts,thread_id,error_codes,severity,title,root_cause,fix,decision,reason) VALUES (?,?,?,?,?,?,?,?,?)",
                  (time.time(), thread_id, ",".join(report.get("error_codes", [])), report.get("severity", ""), report.get("title", ""),
                   report.get("root_cause", ""), report.get("recommended_fix", ""), decision, reason))


def runbooks() -> list[dict]:
    return [{"error_code": c, "resolution": r, "source": s}
            for c, r, s in store.query("SELECT error_code,resolution,source FROM runbooks ORDER BY source,error_code")]


def episodes(limit: int = 50) -> list[dict]:
    return [_row(r) for r in store.query(f"SELECT {COLS} FROM episodes ORDER BY id DESC LIMIT ?", (limit,))]


def stats() -> dict:
    q = lambda sql: store.query(sql)[0][0]  # noqa: E731
    return {"runbooks_seed": q("SELECT COUNT(*) FROM runbooks WHERE source='seed'"),
            "runbooks_learned": q("SELECT COUNT(*) FROM runbooks WHERE source='learned'"),
            "episodes": q("SELECT COUNT(*) FROM episodes"),
            "approved": q("SELECT COUNT(*) FROM episodes WHERE decision='approve'"),
            "rejected": q("SELECT COUNT(*) FROM episodes WHERE decision='reject'"),
            "cache_entries": q("SELECT COUNT(*) FROM cache")}
