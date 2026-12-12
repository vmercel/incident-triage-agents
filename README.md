---
title: Incident Triage Agents
emoji: 🚨
colorFrom: red
colorTo: yellow
sdk: streamlit
app_file: app.py
pinned: false
---

# Incident Triage Agents

Supervisor-worker incident response assistant (LangGraph + Groq + Langfuse). It diagnoses logs, drafts a strict
root-cause report, and **waits for human approval** before opening a GitHub issue or sending a Slack alert.
Runs for $0 on a Hugging Face Space (Streamlit, free CPU) with GitHub Actions doing CI, evals, deploys and self-improvement.

```
log -> guard_input -> supervisor -> log_analyst (8B model + runbook memory)
                         |-------> comms_drafter (70B, Pydantic IncidentReport, repair loop)
                         '-------> [INTERRUPT: human Approve/Reject] -> action_executor (GitHub issue + Slack)
```

## What makes it production-grade

| Concern | Implementation |
|---|---|
| Human-in-the-loop | `interrupt_before=["action_executor"]`; approval stored in checkpoint state; rejection recorded as feedback |
| Guardrails | secret/PII redaction, prompt-injection screening (logs are data), size caps, strict Pydantic schema, idempotent GitHub issues (dedupe marker), DRY_RUN without tokens |
| Cost optimization | deterministic supervisor (0 tokens), regex code extraction before any LLM call, 8B model for summaries and 70B only for the final report, SQLite response cache, per-run and daily USD/token budgets |
| Resilience | retries + timeouts, validation repair loop, graceful error outcomes, `recursion_limit`, `KILL_SWITCH` env var or file |
| Observability | Langfuse tracing (optional), `runs` table (tokens, cost, latency, cache hits, prompt version), Ops dashboard tab, 30-min health-check workflow that opens an issue when the Space is down, `ops/cost_report.py` alerts |
| Memory | SQLite checkpointer (resumable threads); runbooks table: human-approved fixes are learned, seed runbooks are never overwritten |
| Evals | `evals/dataset.jsonl` + trajectory/outcome scoring (pause before action, codes, severity, no secret leak); CI gate and baseline regression check |
| Self-improvement | weekly `ops/self_improve.py`: propose a revised prompt from failing evals + human rejections, accept only if the score improves without raising cost, then open a PR for human merge |

## Visual tabs
- **Flow**: a Kubeflow-style DAG built from what actually ran (green check = done, blue = running, red = failed, amber = waiting for a human). Retries, verifier revision loops and the parallel memory/RAG branch appear on their own because every node writes a `steps` row and parents are the run's leaves. Each step has its reasoning, result, tokens, cost and details.
- **Agents**: per-step behavior table, timeline, agent scorecard across runs, handoff table.
- **Memory & RAG**: short-term (checkpointed thread state), long-term semantic (runbooks) and episodic (past incidents with human decisions; rejections become lessons), plus a BM25 knowledge base (`kb/`) with a live retrieval playground.

## Setup

1. Create a free Groq key and (optionally) a Langfuse project.
2. **GitHub repo secrets**: `GROQ_API_KEY` (live evals, self-improve), `HF_TOKEN` (write token, deploy).
   **Repo variables**: `HF_SPACE` (`user/space-name`), `SPACE_URL` (the Space's `https://user-space.hf.space`).
3. Run the *Deploy to Hugging Face Space* workflow once. It creates the Space and uploads the code.
4. **Space secrets**: `GROQ_API_KEY`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_HOST`, `KILL_SWITCH=false`,
   optional `TARGET_GITHUB_REPO` (`owner/repo` for issues), `GITHUB_TOKEN` (issues scope), `SLACK_WEBHOOK_URL`,
   budgets `RUN_MAX_USD`, `DAILY_MAX_USD`.
5. In repo settings, allow Actions to create pull requests (needed by the self-improve workflow).

Without secrets everything runs in deterministic MOCK mode, so CI and local development cost nothing.

```bash
pip install -r requirements-dev.txt
MOCK_LLM=1 pytest -q && MOCK_LLM=1 python evals/run_evals.py
streamlit run app.py
```

## Workflows
- `ci.yml`: ruff, pytest, offline eval gate on every push/PR.
- `eval-nightly.yml`: live evals nightly and on prompt/code changes.
- `self-improve.yml`: weekly prompt optimization PR.
- `deploy-hf.yml`: deploys to the Space after CI passes on `main`.
- `monitor.yml`: health check every 30 minutes.

Prices in `triage/config.py` come from Groq's pricing page; update them when they change.
