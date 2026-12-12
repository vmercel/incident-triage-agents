"""Prompts live in prompts/*.md so the self-improvement loop can version them via PRs."""
import re
from pathlib import Path

DIR = Path(__file__).resolve().parent.parent / "prompts"


def load(name: str) -> tuple[str, str]:
    """Returns (text, version). Version comes from a leading '<!-- version: N -->' line."""
    raw = (DIR / f"{name}.md").read_text()
    m = re.match(r"<!--\s*version:\s*(\S+)\s*-->\n", raw)
    return (raw[m.end():] if m else raw).strip(), (m.group(1) if m else "0")
