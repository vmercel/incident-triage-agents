"""SQLite persistence: runbooks (long-term memory), run metrics, human feedback, response cache."""
import sqlite3
import threading
import time

from .config import settings

_lock = threading.Lock()
_conn: sqlite3.Connection | None = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS runbooks (error_code TEXT PRIMARY KEY, resolution TEXT, source TEXT DEFAULT 'seed', updated REAL);
CREATE TABLE IF NOT EXISTS runs (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, thread_id TEXT, outcome TEXT,
  model_calls INTEGER, tokens INTEGER, cost_usd REAL, latency_s REAL, cache_hits INTEGER, error_codes TEXT, prompt_version TEXT);
CREATE TABLE IF NOT EXISTS feedback (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, thread_id TEXT, decision TEXT,
  reason TEXT, report_json TEXT, log_excerpt TEXT);
CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, value TEXT, ts REAL);
CREATE TABLE IF NOT EXISTS steps (id INTEGER PRIMARY KEY AUTOINCREMENT, thread_id TEXT, node TEXT, agent TEXT, kind TEXT,
  status TEXT, t_start REAL, t_end REAL, dur_ms INTEGER DEFAULT 0, tokens_in INTEGER DEFAULT 0, tokens_out INTEGER DEFAULT 0,
  cost_usd REAL DEFAULT 0, models TEXT DEFAULT '', cache_hits INTEGER DEFAULT 0, parents TEXT DEFAULT '[]',
  reasoning TEXT DEFAULT '', summary TEXT DEFAULT '', detail TEXT DEFAULT '{}', attempt INTEGER DEFAULT 1);
CREATE INDEX IF NOT EXISTS steps_thread ON steps(thread_id, id);
CREATE TABLE IF NOT EXISTS episodes (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, thread_id TEXT, error_codes TEXT,
  severity TEXT, title TEXT, root_cause TEXT, fix TEXT, decision TEXT, reason TEXT);
"""
EPISODES = [
    ("ERR_DB_TIMEOUT", "SEV-1", "Checkout database timeouts on db-prod-01", "Connection pool capped at 100 during a batch job",
     "Raise max_connections, cap the batch job, restart the read-replica", "approve", ""),
    ("ERR_OOM_KILLED", "SEV-1", "Worker OOM killed in staging", "Memory limit reached in staging namespace",
     "Raise memory limit and restart the pod", "reject", "staging incidents are SEV-3, never SEV-1"),
    ("ERR_TLS_EXPIRED", "SEV-2", "Internal API certificate expired", "Manual renewal missed",
     "Renew the certificate and reload the ingress", "approve", ""),
]
SEED = {
    "ERR_DB_TIMEOUT": "Check connection pool max_connections and restart the read-replica.",
    "ERR_OOM_KILLED": "Raise container memory limit, inspect heap growth, restart the pod.",
    "ERR_DISK_FULL": "Free disk space (rotate logs), expand the volume, verify inode usage.",
    "ERR_TLS_EXPIRED": "Renew the certificate, reload the ingress, verify the chain.",
    "ERR_RATE_LIMITED": "Back off retries, check client quota, raise limit if legitimate.",
}


def conn() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        _conn = sqlite3.connect(settings().db_path, check_same_thread=False)
        _conn.execute("PRAGMA journal_mode=WAL")
        _conn.execute("PRAGMA busy_timeout=5000")
        _conn.executescript(SCHEMA)
        try:
            _conn.execute("ALTER TABLE steps ADD COLUMN options TEXT DEFAULT '[]'")
        except sqlite3.OperationalError:
            pass
        for k, v in SEED.items():
            _conn.execute("INSERT OR IGNORE INTO runbooks VALUES (?,?,?,?)", (k, v, "seed", time.time()))
        if not _conn.execute("SELECT COUNT(*) FROM episodes").fetchone()[0]:
            for e in EPISODES:
                _conn.execute("INSERT INTO episodes (ts,thread_id,error_codes,severity,title,root_cause,fix,decision,reason) "
                              "VALUES (?,?,?,?,?,?,?,?,?)", (time.time(), "seed", *e))
        _conn.commit()
    return _conn


def reset_for_tests(path: str) -> None:
    global _conn
    _conn = None
    import os
    os.environ["TRIAGE_DB"] = path


def execute(sql: str, args: tuple = ()):
    with _lock:
        c = conn()
        cur = c.execute(sql, args)
        c.commit()
        return cur


def query(sql: str, args: tuple = ()) -> list[tuple]:
    with _lock:
        return conn().execute(sql, args).fetchall()


def runbook(code: str) -> str | None:
    rows = query("SELECT resolution FROM runbooks WHERE error_code=?", (code.upper(),))
    return rows[0][0] if rows else None


def learn_runbook(code: str, resolution: str) -> None:
    """Only called after a human APPROVES a report: approved fixes become memory."""
    execute("INSERT INTO runbooks VALUES (?,?, 'learned', ?) ON CONFLICT(error_code) DO UPDATE SET "
            "resolution=excluded.resolution, source='learned', updated=excluded.updated "
            "WHERE runbooks.source='learned'", (code.upper(), resolution, time.time()))
