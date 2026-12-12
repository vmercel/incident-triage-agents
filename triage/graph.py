"""Supervisor-worker LangGraph. The supervisor is deterministic (zero LLM cost); workers use model tiers."""
import operator
from typing import Annotated, TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph

from . import actions, guardrails, llm, prompts, store
from .config import settings
from .models import IncidentReport


class State(TypedDict, total=False):
    log: str
    warnings: list[str]
    codes: list[str]
    runbooks: dict
    analysis: str
    report: dict
    approved: bool | None
    results: list[str]
    outcome: str
    events: Annotated[list[str], operator.add]


def _meter(config) -> llm.Meter:
    return config["configurable"]["meter"]


def guard_input(state: State, config):
    clean, warns = guardrails.screen_input(state["log"], settings().max_log_chars)
    return {"log": clean, "warnings": warns, "events": [f"guard_input: {len(warns)} warning(s)"]}


def supervisor(state: State, config):
    """Pure-python routing: cheaper, faster and more reliable than an LLM router."""
    if state.get("outcome"):
        nxt = "END"
    elif "analysis" not in state:
        nxt = "log_analyst"
    elif "report" not in state:
        nxt = "comms_drafter"
    else:
        nxt = "action_executor"
    return {"events": [f"supervisor -> {nxt}"]}


def route(state: State) -> str:
    ev = state["events"][-1].split("-> ")[-1]
    return END if ev == "END" else ev


def log_analyst(state: State, config):
    codes = guardrails.extract_codes(state["log"])  # regex first: free
    books = {c: store.runbook(c) or "No known runbook. Escalate to on-call." for c in codes}
    text, ver = prompts.load("analyst")
    user = f"Codes: {codes}\nRunbooks: {books}\nLog:\n{state['log'][-3000:]}"
    analysis = llm.complete("cheap", text, user, _meter(config), config)  # 8B model is enough here
    return {"codes": codes, "runbooks": books, "analysis": analysis,
            "events": [f"log_analyst: codes={codes}"]}


def comms_drafter(state: State, config):
    text, ver = prompts.load("drafter")
    user = f"Analysis:\n{state['analysis']}\nRunbooks: {state.get('runbooks')}\nLog excerpt:\n{state['log'][-1500:]}"
    try:
        rep = llm.structured("strong", text, user, IncidentReport, _meter(config), config)
        if not rep.error_codes:
            rep.error_codes = state.get("codes", [])
    except llm.BudgetExceeded:
        raise
    except Exception as e:  # schema never satisfied: refuse rather than ship a malformed ticket
        return {"outcome": f"failed_validation: {e}"[:300], "events": ["comms_drafter: validation failed"]}
    return {"report": rep.model_dump(), "events": [f"comms_drafter: {rep.severity} {rep.title}"]}


def action_executor(state: State, config):
    """Runs only after interrupt_before pauses and a human sets approved via update_state."""
    if state.get("approved") is not True:
        return {"outcome": "rejected", "events": ["action_executor: rejected by human"]}
    rep = IncidentReport(**state["report"])
    issue = actions.create_github_issue(rep)
    slack = actions.send_slack_alert(rep, issue)
    for c in rep.error_codes[:1]:
        store.learn_runbook(c, rep.recommended_fix)  # approved fixes become memory
    return {"outcome": "executed", "results": [issue, slack], "events": ["action_executor: done"]}


def build(checkpointer=None):
    g = StateGraph(State)
    for name, fn in [("guard_input", guard_input), ("supervisor", supervisor), ("log_analyst", log_analyst),
                     ("comms_drafter", comms_drafter), ("action_executor", action_executor)]:
        g.add_node(name, fn)
    g.add_edge(START, "guard_input")
    g.add_edge("guard_input", "supervisor")
    g.add_conditional_edges("supervisor", route)
    g.add_edge("log_analyst", "supervisor")
    g.add_edge("comms_drafter", "supervisor")
    g.add_edge("action_executor", "supervisor")
    if checkpointer is None:  # separate connection: avoids transaction clashes with metrics writes
        import sqlite3
        c = sqlite3.connect(settings().db_path, check_same_thread=False)
        c.execute("PRAGMA journal_mode=WAL")
        checkpointer = SqliteSaver(c)
    cp = checkpointer
    return g.compile(checkpointer=cp, interrupt_before=["action_executor"])
