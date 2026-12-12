"""CLI: python evals/run_evals.py [--min 0.8]. Exits non-zero on low score or regression vs baseline."""
import argparse
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("TRIAGE_DB", os.path.join(tempfile.mkdtemp(), "eval.db"))

from triage import evals  # noqa: E402
from triage.config import mock_llm  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--min", type=float, default=None)
args = ap.parse_args()
mode = "mock" if mock_llm() else "live"
res = evals.run_all()
res["mode"] = mode
(ROOT / "evals" / "report.json").write_text(json.dumps(res, indent=2))
base_file = ROOT / "evals" / f"baseline_{mode}.json"
base = json.loads(base_file.read_text())["score"] if base_file.exists() else None
floor = args.min if args.min is not None else (0.6 if mode == "mock" else 0.85)
lines = [f"### Eval ({mode}): score **{res['score']}** (floor {floor}, baseline {base})",
         f"cost ${res['cost_usd']} / tokens {res['tokens']}", "", "| case | score |", "|---|---|"]
lines += [f"| {r['id']} | {r['score']} |" for r in res["cases"]]
md = "\n".join(lines)
print(md)
if os.getenv("GITHUB_STEP_SUMMARY"):
    Path(os.environ["GITHUB_STEP_SUMMARY"]).write_text(md)
if res["score"] < floor or (base is not None and res["score"] < base - 0.05):
    print("FAIL: below floor or regressed vs baseline")
    sys.exit(1)
