"""Streamlit UI: chat-style intake, human approval gate, ops dashboard, kill switch."""
import uuid

import streamlit as st

from triage import metrics, runner, store
from triage.config import kill_switch, mock_llm

st.set_page_config(page_title="Incident Triage Agents", page_icon="🚨", layout="wide")
st.title("🚨 Multi-Agent Incident Triage")
if kill_switch():
    st.error("Agent execution is paused by an administrator (KILL_SWITCH active).")
    st.stop()
if mock_llm():
    st.info("Running in MOCK mode (no GROQ_API_KEY). Outputs are deterministic placeholders.")

st.session_state.setdefault("tid", str(uuid.uuid4()))
tid = st.session_state.tid
tab_triage, tab_ops = st.tabs(["Triage", "Ops dashboard"])

with tab_triage:
    vals, nxt = runner.state(tid)
    if vals.get("log"):
        st.chat_message("human").write(vals["log"])
    for w in vals.get("warnings", []):
        st.warning(w)
    if vals.get("analysis"):
        st.chat_message("assistant").write("**Log Analyst:** " + vals["analysis"])
    if vals.get("report"):
        st.chat_message("assistant").json(vals["report"])
    if vals.get("outcome"):
        (st.success if vals["outcome"] == "executed" else st.error)(f"Outcome: {vals['outcome']}")
        for r in vals.get("results", []):
            st.write("•", r)
    last = store.query("SELECT outcome FROM runs WHERE thread_id=? ORDER BY id DESC LIMIT 1", (tid,))
    if last and last[0][0].startswith(("error", "budget", "failed")):
        st.error(f"Run failed: {last[0][0]}")
    if "action_executor" in nxt:
        st.warning("Approval required before opening a GitHub issue and sending a Slack alert.")
        reason = st.text_input("Reason (used to improve the agents when you reject)")
        c1, c2 = st.columns(2)
        if c1.button("✅ Approve"):
            runner.decide(tid, True, reason)
            st.rerun()
        if c2.button("❌ Reject"):
            runner.decide(tid, False, reason)
            st.rerun()
    if prompt := st.chat_input("Paste an error log, e.g. 2026-12-12 ERROR ERR_DB_TIMEOUT on db-prod-01"):
        st.session_state.tid = tid = str(uuid.uuid4())
        with st.spinner("Agents triaging..."):
            runner.start(tid, prompt)
        st.rerun()
    with st.expander("Trace"):
        st.write(vals.get("events", []))

with tab_ops:
    hrs = st.selectbox("Window (hours)", [1, 24, 168], index=1)
    m = metrics.summary(hrs)
    a, b, c, d = st.columns(4)
    a.metric("Runs", m["runs"])
    b.metric("Cost (USD)", m["cost_usd"])
    c.metric("Avg latency (s)", m["avg_latency_s"])
    d.metric("Approval rate", f"{m['approval_rate']:.0%}")
    st.metric("Cache hit rate", f"{m['cache_hit_rate']:.0%}")
    st.json(m)
