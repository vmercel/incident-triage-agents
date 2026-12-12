"""External side effects. Only reachable AFTER human approval. Idempotent and DRY_RUN-safe."""
import hashlib

import requests

from .config import settings
from .models import IncidentReport


def _marker(r: IncidentReport) -> str:
    return "triage-id:" + hashlib.sha1(f"{r.title}|{r.root_cause}".encode()).hexdigest()[:12]


def create_github_issue(r: IncidentReport) -> str:
    s = settings()
    marker = _marker(r)
    if not (s.github_token and s.github_repo):
        return f"DRY_RUN: would open GitHub issue '{r.title}' [{r.severity}]"
    h = {"Authorization": f"Bearer {s.github_token}", "Accept": "application/vnd.github+json"}
    q = requests.get("https://api.github.com/search/issues", headers=h, timeout=15,
                     params={"q": f'repo:{s.github_repo} is:issue "{marker}"'})
    if q.ok and q.json().get("total_count"):
        return "Duplicate suppressed: " + q.json()["items"][0]["html_url"]
    body = (f"**Severity:** {r.severity}\n\n**Root cause:** {r.root_cause}\n\n**Recommended fix:** "
            f"{r.recommended_fix}\n\n**Error codes:** {', '.join(r.error_codes) or 'n/a'}\n\n"
            f"_Confidence {r.confidence:.0%}. Approved by a human. {marker}_")
    resp = requests.post(f"https://api.github.com/repos/{s.github_repo}/issues", headers=h, timeout=15,
                         json={"title": f"[{r.severity}] {r.title}", "body": body, "labels": ["incident"]})
    resp.raise_for_status()
    return resp.json()["html_url"]


def send_slack_alert(r: IncidentReport, issue_ref: str) -> str:
    s = settings()
    text = f":rotating_light: *{r.severity}* {r.title}\n{r.root_cause}\nFix: {r.recommended_fix}\nIssue: {issue_ref}"
    if not s.slack_webhook:
        return "DRY_RUN: would post Slack alert"
    requests.post(s.slack_webhook, json={"text": text}, timeout=15).raise_for_status()
    return "Slack alert sent"
