"""Typed, immutable provenance for ambiguous autonomous failure signals.

These models are additive observation records. They improve diagnosis but grant
no routing, retry, or budget authority, and legacy state may omit them.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

FailureSignalKind = Literal[
    "process_error",
    "development_blocked",
]

_STRUCTURED_TOKEN_PATTERN = r"^[a-z][a-z0-9_]*(?::[a-z0-9_]+)*$"
_STAGE_ID_PATTERN = r"^stage-[0-9]{3}$"


class FailureSignalProvenance(BaseModel):
    """Trusted producer and cause facts for one ambiguous scalar signal."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    signal: FailureSignalKind
    producer_domain: str = Field(
        min_length=1,
        pattern=_STRUCTURED_TOKEN_PATTERN,
    )
    cause: str = Field(
        min_length=1,
        pattern=_STRUCTURED_TOKEN_PATTERN,
    )
    call_kind: str | None = Field(
        default=None,
        min_length=1,
        pattern=_STRUCTURED_TOKEN_PATTERN,
    )
    runner_subtype: str | None = Field(
        default=None,
        min_length=1,
        pattern=_STRUCTURED_TOKEN_PATTERN,
    )
    stage_id: str | None = Field(
        default=None,
        pattern=_STAGE_ID_PATTERN,
    )
    attempts_used: int | None = Field(
        default=None,
        ge=0,
    )
    max_attempts: int | None = Field(
        default=None,
        ge=1,
    )

    @model_validator(mode="after")
    def _validate_stage_attempt_group(self) -> FailureSignalProvenance:
        stage_values = (
            self.stage_id,
            self.attempts_used,
            self.max_attempts,
        )
        populated = sum(value is not None for value in stage_values)
        if populated not in {0, len(stage_values)}:
            raise ValueError("stage_id, attempts_used, and max_attempts must be provided together")

        return self


class UnhandledStopProvenance(BaseModel):
    """Raw Controller facts explaining one fail-closed unhandled stop."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    action: Literal["stop_unhandled"] = "stop_unhandled"
    status: str = Field(min_length=1)
    last_stage_result: str | None = Field(default=None, min_length=1)
    failure_kind: str | None = Field(default=None, min_length=1)
    handoff_ready: bool
    plan_required: bool
    stage_attempt_retry_pending: bool
    stages_started: int = Field(ge=0)
    max_stages: int = Field(ge=1)
