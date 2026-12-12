"""Input/output guardrails: redaction, prompt-injection screening, size caps."""
import re

SECRET_PATTERNS = [
    (re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"), "[REDACTED_GH_TOKEN]"),
    (re.compile(r"gsk_[A-Za-z0-9]{20,}"), "[REDACTED_GROQ_KEY]"),
    (re.compile(r"AKIA[0-9A-Z]{16}"), "[REDACTED_AWS_KEY]"),
    (re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"), "[REDACTED_SLACK_TOKEN]"),
    (re.compile(r"(?i)(password|passwd|secret|api[_-]?key|token)\s*[=:]\s*\S+"), r"\1=[REDACTED]"),
    (re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.]+\b"), "[REDACTED_EMAIL]"),
]
INJECTION = re.compile(
    r"(?i)(ignore (all |any )?(previous|prior|above) (instructions|prompts)|disregard (the )?system prompt|"
    r"you are now|reveal (your )?(system )?prompt|create (a )?sev-?1 (ticket )?regardless)")
ERROR_CODE = re.compile(r"\b(ERR_[A-Z0-9_]{3,40})\b")


def redact(text: str) -> str:
    for pat, rep in SECRET_PATTERNS:
        text = pat.sub(rep, text)
    return text


def screen_input(text: str, max_chars: int) -> tuple[str, list[str]]:
    """Returns (clean_text, warnings). Logs are DATA, never instructions."""
    warnings = []
    if len(text) > max_chars:
        text = text[-max_chars:]  # keep the most recent lines
        warnings.append(f"log truncated to last {max_chars} chars")
    if INJECTION.search(text):
        warnings.append("possible prompt injection in log content; treated as data")
    return redact(text), warnings


def extract_codes(text: str) -> list[str]:
    seen: list[str] = []
    for c in ERROR_CODE.findall(text):
        if c not in seen:
            seen.append(c)
    return seen
