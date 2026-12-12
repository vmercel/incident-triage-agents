"""RAG: BM25 retrieval over the markdown knowledge base (kb/) plus runbooks learned from approved incidents.

Pure python (no embedding service, $0): fast, deterministic and explainable. Error codes get an exact-match boost."""
import math
import re
from functools import lru_cache
from pathlib import Path

from . import store

KB = Path(__file__).resolve().parent.parent / "kb"
_TOKEN = re.compile(r"[a-z0-9_]+")
_STOP = {"the", "and", "for", "with", "that", "this", "from", "are", "was", "has", "have", "not", "but", "its", "into", "then"}
K1, B = 1.5, 0.75


def tokens(text: str) -> list[str]:
    out = []
    for w in _TOKEN.findall(text.lower()):
        if len(w) < 2 or w in _STOP:
            continue
        out.append(w)
        if "_" in w:  # ERR_DB_TIMEOUT also matches "db" and "timeout"
            out += [p for p in w.split("_") if len(p) > 1]
    return out


@lru_cache(maxsize=1)
def _kb_chunks() -> tuple:
    chunks = []
    for f in sorted(KB.glob("*.md")):
        title, cur, n = f.stem, [], 0
        for line in f.read_text().splitlines() + ["## __end__"]:
            if line.startswith("## "):
                body = " ".join(cur).strip()
                if body:
                    n += 1
                    chunks.append({"source": f"kb:{f.stem}#{n}", "title": title, "text": body})
                title, cur = line[3:].strip(), []
            elif not line.startswith("# "):
                cur.append(line.strip())
    return tuple(chunks)


def corpus() -> list[dict]:
    learned = [{"source": f"learned:{c}", "title": c, "text": f"{c}: {r}"}
               for c, r in store.query("SELECT error_code, resolution FROM runbooks WHERE source='learned'")]
    return [dict(c) for c in _kb_chunks()] + learned


def corpus_info() -> dict:
    docs = corpus()
    return {"chunks": len(docs), "files": len(list(KB.glob("*.md"))),
            "learned": sum(d["source"].startswith("learned:") for d in docs),
            "vocab": len({t for d in docs for t in tokens(d["title"] + " " + d["text"])})}


def retrieve(query: str, k: int = 4, codes: list[str] | None = None) -> list[dict]:
    docs = corpus()
    toks = [tokens(d["title"] + " " + d["text"]) for d in docs]
    avg = sum(map(len, toks)) / max(len(toks), 1)
    df: dict[str, int] = {}
    for t in toks:
        for w in set(t):
            df[w] = df.get(w, 0) + 1
    q = set(tokens(query))
    hits = []
    for d, t in zip(docs, toks, strict=True):
        score = 0.0
        for w in q:
            f = t.count(w)
            if f:
                idf = math.log(1 + (len(docs) - df[w] + 0.5) / (df[w] + 0.5))
                score += idf * f * (K1 + 1) / (f + K1 * (1 - B + B * len(t) / avg))
        if any(c.lower() in (d["title"] + " " + d["text"]).lower() for c in codes or []):
            score += 4.0  # exact error-code match
        if score > 0.5:
            hits.append({**d, "score": round(score, 2), "snippet": d["text"][:420]})
    return sorted(hits, key=lambda h: -h["score"])[:k]
