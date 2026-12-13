import os
import tempfile

os.environ["MOCK_LLM"] = "1"
os.environ["TRIAGE_DB"] = os.path.join(tempfile.mkdtemp(), "flow.db")

from triage import flow, graph, llm, memory, rag, runner, store  # noqa: E402
from triage.models import IncidentReport  # noqa: E402


def _nodes(tid):
    return [(s["node"], s["attempt"], s["status"]) for s in flow.load_steps(tid)]


def test_dag_is_built_from_execution_with_parallel_branches():
    runner.start("f1", "ERROR ERR_DB_TIMEOUT on db-prod-01, production checkout failing")
    steps = flow.load_steps("f1")
    by = {s["node"]: s for s in steps}
    assert [s["node"] for s in steps][-1] == "supervisor"
    assert all(s["status"] == "success" for s in steps)
    guard = by["guard_input"]["id"]
    assert by["memory_recall"]["parents"] == [guard] and by["rag_retrieve"]["parents"] == [guard]  # parallel diamond
    first_sup = next(s for s in steps if s["node"] == "supervisor")
    assert set(first_sup["parents"]) == {by["memory_recall"]["id"], by["rag_retrieve"]["id"]}  # join
    dot = flow.build_dot(steps, pending="action_executor")
    assert "digraph" in dot and "pending" in dot and "&#10004;" in dot


def test_approval_resumes_and_writes_memory():
    runner.start("f2", "ERROR ERR_DISK_FULL on db-prod-02 production outage")
    runner.decide("f2", True)
    names = [n for n, _, _ in _nodes("f2")]
    assert names[-3:] == ["action_executor", "supervisor", "memory_write"] or "memory_write" in names
    assert any(e["thread_id"] == "f2" and e["decision"] == "approve" for e in memory.episodes())


def test_rejection_becomes_a_lesson_for_similar_incidents():
    runner.start("f3", "ERROR ERR_OOM_KILLED pod worker-9 in staging")
    runner.decide("f3", False, "staging is always SEV-3")
    eps = memory.similar_episodes(["ERR_OOM_KILLED"], "ERR_OOM_KILLED staging worker")
    assert any("SEV-3" in ls for ls in memory.lessons(eps))


def test_verifier_failure_triggers_dynamic_revision_loop(monkeypatch):
    calls = []

    def fake(role, system, user, schema, meter, config=None, attempts=2):
        calls.append(user)
        sev = "SEV-3" if len(calls) == 1 else "SEV-1"  # first draft wrongly downgrades a production outage
        return IncidentReport(title="Checkout database timeout", severity=sev, error_codes=["ERR_DB_TIMEOUT"],
                              root_cause="Connection pool exhausted on db-prod-01", recommended_fix="Restart the read-replica and raise max_connections",
                              confidence=0.8)

    monkeypatch.setattr(llm, "structured", fake)
    runner.start("f4", "ERROR ERR_DB_TIMEOUT on db-prod-01 production customers failing")
    nodes = _nodes("f4")
    assert ("comms_drafter", 2, "success") in nodes and ("verifier", 2, "success") in nodes
    assert "Verifier feedback" in calls[1]
    assert runner.state("f4")[0]["verdict"]["ok"]


def test_verifier_checks_are_pure():
    rep = {"error_codes": ["ERR_X"], "severity": "SEV-3", "title": "t", "root_cause": "r", "recommended_fix": "f", "confidence": 0.9}
    v = graph.check_report(rep, "prod customers down", [], {})
    assert not v["ok"] and len(v["issues"]) == 2


def test_rag_retrieves_runbook_and_policy():
    hits = rag.retrieve("ERR_TLS_EXPIRED certificate expired", codes=["ERR_TLS_EXPIRED"])
    assert hits[0]["title"] == "ERR_TLS_EXPIRED" and hits[0]["score"] > 4
    assert rag.retrieve("severity staging sandbox policy")[0]["source"].startswith("kb:severity_policy")
    assert rag.corpus_info()["chunks"] >= 15


def test_tables_render():
    runner.start("f5", "ERROR ERR_RATE_LIMITED dev-sandbox")
    steps = flow.load_steps("f5")
    assert len(flow.steps_df(steps)) == len(steps) and not flow.timeline_df(steps).empty
    assert "supervisor" in set(flow.scorecard(1)["Agent"].str.lower().replace("supervisor", "supervisor"))
    assert not flow.handoffs(1).empty
    assert store.query("SELECT COUNT(*) FROM steps")[0][0] > 0


def test_supervisor_records_options_and_scores_are_stored():
    from triage import scoring
    runner.start("o1", "ERROR ERR_DB_TIMEOUT on db-prod-01, production checkout failing")
    sups = [s for s in flow.load_steps("o1") if s["node"] == "supervisor"]
    assert len(sups) >= 3
    for s in sups:
        ch = [o["option"] for o in s["options"] if o["chosen"]]
        assert len(s["options"]) >= 5 and len(ch) == 1 and ch[0] in s["summary"]
    assert "options considered" in flow.build_dot(flow.load_steps("o1"))
    runner.decide("o1", True)
    names = set(scoring.summary().Metric)
    assert {"rag.code_recall", "product.task_success", "product.human_approved", "product.cost_usd"} <= names
    assert "RAG" in scoring.report_md("x", scoring.DESCR)
