"""Supervisor-worker LangGraph with memory recall, RAG, a verifier revision loop and a human approval gate.

guard_input -> (memory_recall | rag_retrieve) -> supervisor -> log_analyst -> supervisor -> comms_drafter -> supervisor
-> verifier -> [supervisor -> comms_drafter (revision) -> ...] -> supervisor -> [PAUSE: human] -> action_executor
-> supervisor -> memory_write -> supervisor -> END.   The supervisor is deterministic (zero LLM cost) and explains each routing."""
import operator
import re
import sqlite3
from typing import Annotated, TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph

from . import actions, guardrails, llm, memory, prompts, rag, store
from .config import settings
from .flow import opt
from .models import IncidentReport
from .trace import traced

MAX_REVISIONS = 1


class State(TypedDict, total=False):
    log: str
    warnings: list[str]
    codes: list[str]
    runbooks: dict
    episodes: list
    context: list
    analysis: str
    report: dict
    verdict: dict | None
    revisions: int
    approved: bool | None
    reason: str
    results: list[str]
    outcome: str
    memorized: bool
    route_to: str
    events: Annotated[list[str], operator.add]


def _meter(config) -> llm.Meter:
    return config["configurable"]["meter"]


@traced("guard_input", "Guardrail", "guardrail")
def guard_input(state: State, config):
    clean, warns = guardrails.screen_input(state["log"], settings().max_log_chars)
    return {"log": clean, "warnings": warns, "events": [f"guard_input: {len(warns)} warning(s)"],
            "_meta": {"reasoning": "Logs are untrusted data: redact secrets and PII, cap the size, screen for prompt injection.",
                      "summary": f"{len(warns)} warning(s), redacted={clean != state['log']}",
                      "detail": {"warnings": warns, "chars_in": len(state["log"]), "chars_out": len(clean)}}}


@traced("memory_recall", "Memory", "memory", after=["guard_input"])
def memory_recall(state: State, config):
    codes = guardrails.extract_codes(state["log"])
    books = {c: store.runbook(c) or "No known runbook. Escalate to on-call." for c in codes}
    eps = memory.similar_episodes(codes, state["log"])
    les = memory.lessons(eps)
    return {"codes": codes, "runbooks": books, "episodes": eps, "events": [f"memory_recall: {len(eps)} similar episode(s)"],
            "_meta": {"reasoning": "Regex extracts error codes for free, then long-term memory is queried: exact runbooks (semantic memory) "
                                   "and similar past incidents with the human decision (episodic memory).",
                      "summary": f"codes={codes}; {len(eps)} similar episode(s); {len(les)} lesson(s)",
                      "detail": {"codes": codes, "runbooks": books, "similar_episodes": eps, "lessons": les}}}


@traced("rag_retrieve", "Retriever (RAG)", "rag", after=["guard_input"])
def rag_retrieve(state: State, config):
    codes = guardrails.extract_codes(state["log"])
    hits = rag.retrieve(state["log"][-1500:], k=4, codes=codes)
    return {"context": hits, "events": [f"rag_retrieve: {len(hits)} chunk(s)"],
            "_meta": {"reasoning": "BM25 over the knowledge base (runbooks, severity policy, postmortems) with an exact error-code boost. "
                                   "Runs in parallel with memory recall.",
                      "summary": f"{len(hits)} chunk(s): " + ", ".join(f"{h['source']} ({h['score']})" for h in hits[:3]),
                      "detail": {"corpus": rag.corpus_info(), "hits": hits}}}


PROD = re.compile(r"\b(prod|production|customers?|outage)\b|prod-|-prod", re.I)
NONPROD = re.compile(r"\b(dev|staging|stage|sandbox|test|local|qa)\b", re.I)


def check_report(rep: dict, log: str, codes: list[str], runbooks: dict) -> dict:
    """Rule-based verifier: grounding and policy checks at zero token cost."""
    checks, issues, warns = [], [], []

    def add(name, ok, note, blocking=True):
        checks.append({"name": name, "ok": ok, "note": note})
        if not ok:
            (issues if blocking else warns).append(note)

    ungrounded = [c for c in rep.get("error_codes", []) if c not in log and c not in codes]
    add("codes_grounded", not ungrounded, f"error codes not found in the log: {ungrounded}")
    prod, nonprod = bool(PROD.search(log)), bool(NONPROD.search(log))
    sev = rep.get("severity")
    add("severity_vs_environment", not ((prod and sev == "SEV-3") or (nonprod and not prod and sev == "SEV-1")),
        f"{sev} contradicts the environment in the log (production={prod}, non-production={nonprod}); see the severity policy")
    text = " ".join(str(rep.get(k, "")) for k in ("title", "root_cause", "recommended_fix"))
    add("no_secrets", guardrails.redact(text) == text, "report contains a secret or personal data")
    rb = " ".join(v for v in runbooks.values() if v and not v.startswith("No known"))
    overlap = {w for w in rag.tokens(rep.get("recommended_fix", "")) if len(w) > 4} & {w for w in rag.tokens(rb) if len(w) > 4}
    add("fix_uses_runbook", not rb or bool(overlap), "recommended fix does not reference the matching runbook", blocking=False)
    add("confidence_sane", not (sev == "SEV-1" and rep.get("confidence", 1) < 0.3), "SEV-1 with very low confidence", blocking=False)
    return {"ok": not issues, "issues": issues, "warnings": warns, "checks": checks}


@traced("supervisor", "Supervisor", "control")
def supervisor(state: State, config):
    rev, v = state.get("revisions", 0), state.get("verdict")
    if state.get("memorized"):
        nxt, why = "END", "episode persisted to long-term memory; run complete"
    elif state.get("outcome"):
        nxt, why = "memory_write", f"terminal outcome '{state['outcome'][:60]}'; persist the episode so future runs learn from it"
    elif "analysis" not in state:
        nxt, why = "log_analyst", f"{len(state.get('codes', []))} code(s), {len(state.get('context', []))} chunk(s) and " \
                                  f"{len(state.get('episodes', []))} episode(s) gathered; analysis is missing"
    elif not state.get("report"):
        nxt, why = "comms_drafter", "analysis ready; a structured IncidentReport is missing"
    elif v is None:
        nxt, why = "verifier", "report drafted; verify grounding and policy before any human sees it"
    elif not v["ok"] and rev < MAX_REVISIONS:
        nxt, why = "comms_drafter", f"verifier rejected the report ({'; '.join(v['issues'])[:140]}); revision {rev + 1} of {MAX_REVISIONS}"
    else:
        nxt, why = "action_executor", "report verified" if v["ok"] else "revision budget spent; the human decides with the issues shown"
        why += "; requesting human approval before any external call"
    state_why = {
        "log_analyst": "analysis already exists" if "analysis" in state else "analysis is missing, so this is eligible",
        "comms_drafter": "needs an analysis first" if "analysis" not in state else ("a report exists" if state.get("report") else "report is missing, so this is eligible"),
        "verifier": "no report to verify yet" if not state.get("report") else ("already verified" if v is not None else "report exists and is unverified, so this is eligible"),
        "action_executor": "report is not verified yet" if v is None else "needs human approval before any external call",
        "memory_write": "run is not finished" if not state.get("outcome") else "terminal outcome reached",
        "END": "nothing persisted yet" if not state.get("memorized") else "episode persisted",
    }
    options = [opt(n, n == nxt, (why if n == nxt else "ruled out: " + w)) for n, w in state_why.items()]
    return {"route_to": nxt, "events": [f"supervisor -> {nxt}"],
            "_meta": {"reasoning": why, "summary": f"-> {nxt}", "options": options,
                      "detail": {"decision": nxt, "revisions": rev, "has_verdict": v is not None}}}


def route(state: State) -> str:
    return END if state["route_to"] == "END" else state["route_to"]


@traced("log_analyst", "Log Analyst", "llm")
def log_analyst(state: State, config):
    text, ver = prompts.load("analyst")
    ctx = "\n".join(f"[{h['source']}] {h['text'][:400]}" for h in state.get("context", [])) or "none"
    eps = "\n".join(f"- {e['decision']} {e['severity']} {e['title']}: {e['fix'][:120]}" for e in state.get("episodes", [])) or "none"
    user = (f"Codes: {state.get('codes', [])}\nRunbooks: {state.get('runbooks')}\nRetrieved knowledge:\n{ctx}\n"
            f"Similar past incidents:\n{eps}\nLog:\n{state['log'][-3000:]}")
    analysis = llm.complete("cheap", text, user, _meter(config), config)  # cheap model: summarisation only
    return {"analysis": analysis, "events": ["log_analyst: analysis done"],
            "_meta": {"reasoning": "Cheap model summarises the log using retrieved knowledge and runbooks; instructed to cite sources.",
                      "summary": analysis.replace("\n", " ")[:160],
                      "detail": {"prompt_version": ver, "model_role": "cheap", "context_chunks": len(state.get("context", [])), "analysis": analysis}}}


@traced("comms_drafter", "Comms Drafter", "llm")
def comms_drafter(state: State, config):
    text, ver = prompts.load("drafter")
    v = state.get("verdict")
    revising = v is not None and not v["ok"]
    notes = memory.lessons(state.get("episodes", []))
    fb = f"\nVerifier feedback you must fix: {v['issues']}" if revising else ""
    les = ("\nLessons from past human decisions: " + " | ".join(notes)) if notes else ""
    user = f"Analysis:\n{state['analysis']}\nRunbooks: {state.get('runbooks')}{les}{fb}\nLog excerpt:\n{state['log'][-1500:]}"
    rev = state.get("revisions", 0) + (1 if revising else 0)
    meta = {"reasoning": ("Revising the report after verifier feedback." if revising else
                          "Strong model produces a schema-validated IncidentReport (Pydantic), with a repair loop on invalid output."),
            "detail": {"prompt_version": ver, "model_role": "strong", "revision": rev, "lessons_used": notes, "verifier_feedback": v and v["issues"]}}
    try:
        rep = llm.structured("strong", text, user, IncidentReport, _meter(config), config)
        if not rep.error_codes:
            rep.error_codes = state.get("codes", [])
    except llm.BudgetExceeded:
        raise
    except Exception as e:  # schema never satisfied: refuse rather than ship a malformed ticket
        meta["summary"] = f"validation failed: {e}"
        return {"outcome": f"failed_validation: {e}"[:300], "events": ["comms_drafter: validation failed"], "_meta": meta}
    meta["summary"] = f"{rep.severity}: {rep.title}"
    meta["detail"]["report"] = rep.model_dump()
    return {"report": rep.model_dump(), "verdict": None, "revisions": rev, "events": [f"comms_drafter: {rep.severity} {rep.title}"], "_meta": meta}


@traced("verifier", "Verifier", "check")
def verifier(state: State, config):
    verdict = check_report(state["report"], state["log"], state.get("codes", []), state.get("runbooks", {}))
    ok = sum(c["ok"] for c in verdict["checks"])
    return {"verdict": verdict, "events": [f"verifier: {'pass' if verdict['ok'] else 'FAIL'}"],
            "_meta": {"reasoning": "Deterministic grounding and policy checks (zero tokens): codes appear in the log, severity matches the "
                                   "environment, no secrets, fix follows the runbook.",
                      "summary": f"{'PASS' if verdict['ok'] else 'FAIL'} {ok}/{len(verdict['checks'])} checks" + (f"; {verdict['issues'][0][:80]}" if verdict["issues"] else ""),
                      "detail": verdict}}


@traced("action_executor", "Action Executor", "action")
def action_executor(state: State, config):
    """Runs only after interrupt_before pauses and a human sets approved via update_state."""
    if state.get("approved") is not True:
        return {"outcome": "rejected", "events": ["action_executor: rejected by human"],
                "_meta": {"reasoning": "Human rejected the report; no external call is made.", "summary": "rejected",
                          "detail": {"reason": state.get("reason", "")}}}
    rep = IncidentReport(**state["report"])
    issue = actions.create_github_issue(rep)
    slack = actions.send_slack_alert(rep, issue)
    return {"outcome": "executed", "results": [issue, slack], "events": ["action_executor: done"],
            "_meta": {"reasoning": "Human approved: open an idempotent GitHub issue, then post the Slack alert.",
                      "summary": issue[:120], "detail": {"issue": issue, "slack": slack}}}


@traced("memory_write", "Memory", "memory")
def memory_write(state: State, config):
    outcome = state.get("outcome", "")
    decision = {"executed": "approve", "rejected": "reject"}.get(outcome, "failed")
    rep = state.get("report") or {}
    learned = False
    if rep:
        memory.write_episode(config["configurable"]["thread_id"], rep, decision, state.get("reason", ""))
        if decision == "approve" and rep.get("error_codes"):
            store.learn_runbook(rep["error_codes"][0], rep["recommended_fix"])  # approved fixes become semantic memory
            learned = True
    return {"memorized": True, "events": [f"memory_write: {decision}"],
            "_meta": {"reasoning": "Persist the episode with the human decision; approved fixes also become learned runbooks, "
                                   "rejections become lessons for similar incidents.",
                      "summary": f"episode stored ({decision}); learned_runbook={learned}",
                      "detail": {"decision": decision, "reason": state.get("reason", ""), "learned_runbook": learned}}}


def build(checkpointer=None):
    g = StateGraph(State)
    for name, fn in [("guard_input", guard_input), ("memory_recall", memory_recall), ("rag_retrieve", rag_retrieve),
                     ("supervisor", supervisor), ("log_analyst", log_analyst), ("comms_drafter", comms_drafter),
                     ("verifier", verifier), ("action_executor", action_executor), ("memory_write", memory_write)]:
        g.add_node(name, fn)
    g.add_edge(START, "guard_input")
    g.add_edge("guard_input", "memory_recall")
    g.add_edge("guard_input", "rag_retrieve")
    g.add_edge(["memory_recall", "rag_retrieve"], "supervisor")  # join: waits for both parallel branches
    g.add_conditional_edges("supervisor", route, ["log_analyst", "comms_drafter", "verifier", "action_executor", "memory_write", END])
    for worker in ("log_analyst", "comms_drafter", "verifier", "action_executor", "memory_write"):
        g.add_edge(worker, "supervisor")
    if checkpointer is None:  # separate connection: avoids transaction clashes with metrics writes
        c = sqlite3.connect(settings().db_path, check_same_thread=False)
        c.execute("PRAGMA journal_mode=WAL")
        checkpointer = SqliteSaver(c)
    return g.compile(checkpointer=checkpointer, interrupt_before=["action_executor"])
