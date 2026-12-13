"""Streamlit UI: triage chat with human approval, live agent DAG, behavior tables, memory and RAG views, ops dashboard."""
import json
import threading
import time
import uuid
from datetime import datetime, timezone

import altair as alt
import streamlit as st

from triage import flow, memory, metrics, rag, runner, store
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
tab_triage, tab_flow, tab_agents, tab_mem, tab_ops, tab_evals = st.tabs(["Triage", "🧭 Flow", "🤖 Agents", "🧠 Memory & RAG", "Ops dashboard", "📊 Evals"])


def run_live(fn, *args, thread_id: str, label: str) -> None:
    """Run the graph in a background thread and redraw the DAG as each step completes (the path is not known in advance)."""
    th = threading.Thread(target=fn, args=args, daemon=True)
    th.start()
    with st.status(label, expanded=True) as status:
        ph = st.empty()
        while th.is_alive():
            ph.graphviz_chart(flow.build_dot(flow.load_steps(thread_id)), width="stretch")
            time.sleep(0.6)
        ph.graphviz_chart(flow.build_dot(flow.load_steps(thread_id)), width="stretch")
        status.update(label="Run finished", state="complete")


def pick_run(key: str) -> str | None:
    runs = flow.recent_threads(25)
    if not runs:
        st.info("No runs yet. Paste a log in the Triage tab.")
        return None
    labels = {r["tid"]: f"{datetime.fromtimestamp(r['ts'], timezone.utc):%H:%M:%S} UTC · {r['steps']} steps · {r['tid'][:6]}"
              + ("  (current)" if r["tid"] == tid else "") for r in runs}
    default = tid if tid in labels else runs[0]["tid"]
    if st.session_state.get(key + "_seen") != tid or st.session_state.get(key) not in labels:
        st.session_state[key] = default  # follow the current run; a stale widget value kept showing the previous run's DAG
        st.session_state[key + "_seen"] = tid
    return st.selectbox("Run", list(labels), format_func=labels.get, key=key)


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
    v = vals.get("verdict")
    if v:
        (st.success if v["ok"] else st.warning)("Verifier: " + ("all blocking checks passed" if v["ok"] else "issues: " + "; ".join(v["issues"])))
    if vals.get("outcome"):
        (st.success if vals["outcome"] == "executed" else st.error)(f"Outcome: {vals['outcome']}")
        for r in vals.get("results", []):
            st.write("•", r)
    last = store.query("SELECT outcome FROM runs WHERE thread_id=? ORDER BY id DESC LIMIT 1", (tid,))
    if last and last[0][0].startswith(("error", "budget", "failed")):
        st.error(f"Run failed: {last[0][0]}")
    if "action_executor" in nxt:
        st.warning("Approval required before opening a GitHub issue and sending a Slack alert.")
        reason = st.text_input("Reason (stored as a lesson for similar incidents if you reject)")
        c1, c2 = st.columns(2)
        if c1.button("✅ Approve"):
            run_live(runner.decide, tid, True, reason, thread_id=tid, label="Executing approved actions...")
            st.rerun()
        if c2.button("❌ Reject"):
            run_live(runner.decide, tid, False, reason, thread_id=tid, label="Recording rejection...")
            st.rerun()
    if prompt := st.chat_input("Paste an error log, e.g. 2026-12-12 ERROR ERR_DB_TIMEOUT on db-prod-01"):
        st.session_state.tid = tid = str(uuid.uuid4())
        run_live(runner.start, tid, prompt, thread_id=tid, label="Agents triaging...")
        st.rerun()

with tab_flow:
    sel = pick_run("flow_run")
    if sel:
        steps = flow.load_steps(sel)
        _, sel_next = runner.state(sel)
        pending = "action_executor" if ("action_executor" in sel_next and not any(s["status"] == "running" for s in steps)) else None
        ok = sum(s["status"] == "success" for s in steps)
        m = st.columns(5)
        m[0].metric("Steps", len(steps))
        m[1].metric("Completed ✔", ok)
        m[2].metric("Wall time", f"{sum(s['dur_ms'] for s in steps) / 1000:.1f}s")
        m[3].metric("Tokens", sum(s["tokens_in"] + s["tokens_out"] for s in steps))
        m[4].metric("Cost", f"${sum(s['cost_usd'] for s in steps):.5f}")
        st.caption("Built from what actually executed, so retries, revision loops and parallel branches appear on their own. "
                   "Green = done, blue = running, red = failed, amber = waiting for a human. Cylinders are memory/RAG, hexagons are the supervisor.")
        st.graphviz_chart(flow.build_dot(steps, pending), width="stretch")
        dec = [(i, s_) for i, s_ in enumerate(steps, 1) if s_.get("options")]
        if dec:
            st.subheader("🧠 Decisions: what was on the table")
            st.caption("The system chose the green option. Rejected options are blurred; hover to reveal them and why they were ruled out.")
            for i, s_ in dec:
                with st.expander(f"{i}. {s_['node']} · {s_['summary']}", expanded=True):
                    st.markdown(f"**Why:** {s_['reasoning']}")
                    st.markdown(flow.options_html(s_["options"]), unsafe_allow_html=True)
        st.subheader("Step details and reasoning")
        for i, s in enumerate(steps, 1):
            title = s["node"] + (f" #{s['attempt']}" if s["attempt"] > 1 else "")
            with st.expander(f"{flow.EMOJI[s['status']]} {i}. {title} · {s['agent']} · {s['dur_ms']}ms"):
                st.markdown(f"**Why:** {s['reasoning']}")
                st.markdown(f"**Result:** {s['summary']}")
                if s["models"] or s["cache_hits"]:
                    st.caption(f"model: {s['models'] or 'cache'} · tokens in/out: {s['tokens_in']}/{s['tokens_out']} · cost ${s['cost_usd']:.6f}")
                if s["detail"]:
                    st.json(s["detail"], expanded=False)

with tab_agents:
    sel = pick_run("agents_run")
    if sel:
        steps = flow.load_steps(sel)
        st.subheader("Multi-agent behavior for this run")
        df = flow.steps_df(steps)
        st.dataframe(df, width="stretch", hide_index=True, column_config={
            "Latency ms": st.column_config.ProgressColumn("Latency ms", min_value=0, max_value=max(int(df["Latency ms"].max()), 1), format="%d"),
            "Cost $": st.column_config.NumberColumn(format="$%.6f"),
            "Reasoning": st.column_config.TextColumn(width="large"),
            "Decision / output": st.column_config.TextColumn(width="large")})
        tl = flow.timeline_df(steps)
        st.subheader("Timeline")
        st.altair_chart(alt.Chart(tl).mark_bar(cornerRadius=3).encode(
            x=alt.X("start:Q", title="ms since start"), x2="end:Q", y=alt.Y("step:N", sort=None, title=None),
            color=alt.Color("agent:N", title="Agent"), tooltip=["step", "agent", "status", "start", "end"]).properties(height=28 * max(len(tl), 3)),
            width="stretch")
    st.subheader("Agent scorecard (all runs)")
    win = st.selectbox("Window", [1, 24, 168], index=1, format_func=lambda h: f"last {h}h", key="agents_win")
    sc = flow.scorecard(win)
    if len(sc):
        st.dataframe(sc, width="stretch", hide_index=True, column_config={
            "Success %": st.column_config.ProgressColumn("Success %", min_value=0, max_value=100, format="%d%%"),
            "Cost $": st.column_config.NumberColumn(format="$%.5f")})
        st.subheader("Handoffs between steps")
        st.dataframe(flow.handoffs(win), width="stretch", hide_index=True, column_config={
            "Handoffs": st.column_config.ProgressColumn("Handoffs", min_value=0, max_value=max(int(flow.handoffs(win)["Handoffs"].max()), 1), format="%d")})

with tab_mem:
    ms = memory.stats()
    c = st.columns(5)
    c[0].metric("Seed runbooks", ms["runbooks_seed"])
    c[1].metric("Learned runbooks", ms["runbooks_learned"])
    c[2].metric("Episodes", ms["episodes"])
    c[3].metric("Approved / rejected", f"{ms['approved']} / {ms['rejected']}")
    c[4].metric("LLM cache entries", ms["cache_entries"])
    st.markdown("**Short-term memory** is the checkpointed state of the current thread (resumable across the approval pause). "
                "**Long-term memory** is semantic (runbooks) and episodic (past incidents with the human decision). "
                "Approved fixes become runbooks, rejections become lessons injected into the drafter next time.")
    vals, _ = runner.state(tid)
    st.subheader("Short-term memory (current thread)")
    if vals:
        st.caption(f"thread {tid[:8]} · {runner.history_len(tid)} checkpoints")
        st.json({k: (v if len(json.dumps(v, default=str)) < 300 else f"<{type(v).__name__}, {len(json.dumps(v, default=str))} chars>") for k, v in vals.items()},
                expanded=False)
    else:
        st.info("No state yet for this thread.")
    left, right = st.columns(2)
    with left:
        st.subheader("Long-term: episodes")
        st.dataframe([{"decision": e["decision"], "severity": e["severity"], "codes": ", ".join(e["error_codes"]), "title": e["title"], "reason": e["reason"]}
                      for e in memory.episodes()], width="stretch", hide_index=True)
    with right:
        st.subheader("Long-term: runbooks")
        st.dataframe(memory.runbooks(), width="stretch", hide_index=True)
    st.subheader("RAG knowledge base")
    info = rag.corpus_info()
    st.caption(f"{info['chunks']} chunks from {info['files']} files + {info['learned']} learned runbooks · {info['vocab']} terms · BM25 with error-code boost")
    q = st.text_input("Try retrieval", "ERR_DB_TIMEOUT connection pool exhausted in production")
    if q:
        st.dataframe([{"source": h["source"], "score": h["score"], "title": h["title"], "snippet": h["snippet"]} for h in rag.retrieve(q, k=5)],
                     width="stretch", hide_index=True, column_config={"score": st.column_config.ProgressColumn("score", min_value=0, max_value=15)})
    if vals.get("context"):
        st.subheader("Chunks retrieved for the current run")
        st.dataframe([{"source": h["source"], "score": h["score"], "snippet": h["snippet"]} for h in vals["context"]], width="stretch", hide_index=True)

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


with tab_evals:
    from triage import scoring
    st.markdown("**What is measured.** Every run is scored automatically. *RAG evals* check retrieval and grounding. *Product evals* check whether the product did its job "
                "(success, verifier pass rate, cost, latency, feedback). Scores are saved locally and, when Langfuse keys are set, attached to that run's Langfuse trace.")
    sm = scoring.summary()
    if sm.empty:
        st.info("No scored runs yet. Run the app once and the metrics appear here.")
    else:
        st.dataframe(sm, width="stretch", hide_index=True)
        st.caption("Per-run scores (latest runs)")
        st.dataframe(scoring.per_run(), width="stretch")
        md = scoring.report_md("Incident Triage Agents", scoring.DESCR)
        st.download_button("⬇ Download eval report (.md)", md, file_name="eval_report.md", key="dl_eval_report")
        with st.expander("Preview the report, with what each metric means"):
            st.markdown(md)
    if st.button("Run the golden incident set now (offline evals)", key="run_golden"):
        from triage import evals as _ev
        with st.spinner("Running the golden cases..."):
            st.session_state["golden"] = _ev.run_all()
        st.rerun()
    if st.session_state.get("golden"):
        st.success(f"Golden-set score: {st.session_state['golden']['score']}")
        st.dataframe([{"case": c["id"], "score": c["score"]} for c in st.session_state["golden"]["cases"]], hide_index=True)
    st.markdown("**In Langfuse:** open *Tracing*, pick a trace, then the *Scores* tab. For the aggregate view use *Scores* in the left menu and filter by name "
                "(`rag.*`, `product.*`" + (", `offline.*`" if True else "") + "). Scores appear a few seconds after the run.")
