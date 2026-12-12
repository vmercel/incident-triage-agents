"""Self-improvement loop (runs weekly in GitHub Actions, or manually).

1. Score the current drafter prompt on evals/dataset.jsonl (+ human-rejection feedback if present).
2. Ask the strong model to propose ONE revised prompt addressing the observed failures.
3. Score the candidate. Accept ONLY if score improves by >= MIN_GAIN and cost does not grow > 25%.
4. Write the new prompt + ops/improve_report.md. The workflow opens a PR: a human always merges.
"""
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("TRIAGE_DB", os.path.join(tempfile.mkdtemp(), "improve.db"))

from triage import evals, llm  # noqa: E402
from triage.config import mock_llm  # noqa: E402

MIN_GAIN = float(os.getenv("MIN_GAIN", "0.02"))
PROMPT = ROOT / "prompts" / "drafter.md"
REPORT = ROOT / "ops" / "improve_report.md"


def feedback_notes() -> str:
    f = ROOT / "evals" / "feedback.jsonl"  # exported human rejections: {"reason":..., "log":...}
    if not f.exists():
        return ""
    rows = [json.loads(x) for x in f.read_text().splitlines()[-20:] if x.strip()]
    return "\n".join(f"- Human rejected: {r.get('reason', '')}" for r in rows)


def main() -> int:
    if mock_llm():
        REPORT.write_text("Self-improvement skipped: no GROQ_API_KEY (mock mode).\n")
        print("skipped (mock mode)")
        return 0
    base = evals.run_all()
    fails = [c for c in base["cases"] if c["score"] < 0.95]
    old = PROMPT.read_text()
    ver = int(re.match(r"<!--\s*version:\s*(\d+)", old).group(1))
    if not fails and not feedback_notes():
        REPORT.write_text(f"No failures at score {base['score']}. Prompt v{ver} unchanged.\n")
        return 0
    meter = llm.Meter()
    ask = (f"Current prompt:\n{old}\n\nFailing eval cases (id, checks, report):\n"
           f"{json.dumps(fails, indent=1)[:6000]}\n\nHuman feedback:\n{feedback_notes()}\n\n"
           "Rewrite the prompt to fix these failures without overfitting to specific ids. Keep it under 250 words. "
           "Return ONLY the new prompt text, no commentary, no version comment.")
    new_body = llm.complete("strong", "You are a prompt engineer improving an incident-report drafting prompt.",
                            ask, meter).strip()
    backup = tempfile.mktemp()
    shutil.copy(PROMPT, backup)
    PROMPT.write_text(f"<!-- version: {ver + 1} -->\n{new_body}\n")
    cand = evals.run_all()
    cost_base, cost_cand = base["cost_usd"], cand["cost_usd"] - base["cost_usd"]
    ok = cand["score"] >= base["score"] + MIN_GAIN and cost_cand <= max(cost_base * 1.25, 0.001)
    REPORT.write_text(f"# Self-improvement report\n\n- baseline v{ver}: {base['score']}\n- candidate v{ver + 1}: "
                      f"{cand['score']}\n- accepted: {ok}\n- failing cases: {[f['id'] for f in fails]}\n")
    if not ok:
        shutil.copy(backup, PROMPT)  # revert: never ship a non-improvement
        print("rejected candidate")
    else:
        print("accepted candidate")
    return 0


if __name__ == "__main__":
    sys.exit(main())
