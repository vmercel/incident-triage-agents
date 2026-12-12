"""Central configuration. Every knob is an environment variable (HF Space secrets / GitHub secrets)."""
import os
from dataclasses import dataclass


def _f(name: str, default: float) -> float:
    return float(os.getenv(name, default))


@dataclass(frozen=True)
class Settings:
    # Models: cheap model for routing/summaries, strong model only for the final structured report.
    cheap_model: str = os.getenv("CHEAP_MODEL", "openai/gpt-oss-20b")
    strong_model: str = os.getenv("STRONG_MODEL", "openai/gpt-oss-120b")
    # Budgets (hard stops)
    run_max_usd: float = _f("RUN_MAX_USD", 0.05)
    run_max_tokens: int = int(_f("RUN_MAX_TOKENS", 20000))
    daily_max_usd: float = _f("DAILY_MAX_USD", 1.0)
    recursion_limit: int = int(_f("RECURSION_LIMIT", 12))
    max_log_chars: int = int(_f("MAX_LOG_CHARS", 8000))
    # Storage
    db_path: str = os.getenv("TRIAGE_DB", "triage.db")
    # Integrations (all optional; DRY_RUN when absent)
    github_repo: str = os.getenv("TARGET_GITHUB_REPO", "")  # owner/repo for created issues
    github_token: str = os.getenv("GITHUB_TOKEN", "")
    slack_webhook: str = os.getenv("SLACK_WEBHOOK_URL", "")


def settings() -> Settings:
    return Settings()


def mock_llm() -> bool:
    """Deterministic offline LLM for CI/tests/demo when no key is present or MOCK_LLM=1."""
    return os.getenv("MOCK_LLM", "").lower() in ("1", "true") or not os.getenv("GROQ_API_KEY")


def kill_switch() -> bool:
    return os.getenv("KILL_SWITCH", "false").lower() == "true" or os.path.exists("KILL_SWITCH")


# USD per 1M tokens (input, output). Source: console.groq.com/docs/models; update when prices change.
PRICES = {
    "llama-3.3-70b-versatile": (0.59, 0.79),
    "llama-3.1-8b-instant": (0.05, 0.08),
    "openai/gpt-oss-20b": (0.17, 0.36),
    "openai/gpt-oss-120b": (0.33, 0.71),
    "mock": (0.0, 0.0),
}
