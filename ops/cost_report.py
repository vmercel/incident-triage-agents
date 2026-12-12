"""Prints the 24h monitoring summary as JSON/markdown. Exit 2 when alert thresholds are breached."""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from triage import metrics  # noqa: E402

s = metrics.summary(24)
print(json.dumps(s, indent=2))
alerts = []
if s["cost_usd"] > float(os.getenv("DAILY_MAX_USD", "1.0")) * 0.8:
    alerts.append("cost above 80% of daily budget")
if s["runs"] >= 5 and s["error_rate"] > 0.2:
    alerts.append(f"error rate {s['error_rate']}")
if s["runs"] >= 5 and s["approval_rate"] < 0.5 and s["feedback"]:
    alerts.append(f"humans approve only {s['approval_rate']:.0%} of reports: quality regression")
Path("alerts.txt").write_text("\n".join(alerts))
sys.exit(2 if alerts else 0)
