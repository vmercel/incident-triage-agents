from typing import Literal

from pydantic import BaseModel, Field, field_validator


class IncidentReport(BaseModel):
    """Strict schema: the only thing allowed to reach GitHub/Slack."""
    title: str = Field(min_length=8, max_length=100)
    severity: Literal["SEV-1", "SEV-2", "SEV-3"]
    error_codes: list[str] = Field(default_factory=list)
    root_cause: str = Field(min_length=10, max_length=1200)
    recommended_fix: str = Field(min_length=10, max_length=1200)
    confidence: float = Field(ge=0, le=1, default=0.5)

    @field_validator("title", "root_cause", "recommended_fix")
    @classmethod
    def no_secrets(cls, v: str) -> str:
        from .guardrails import redact
        return redact(v)
