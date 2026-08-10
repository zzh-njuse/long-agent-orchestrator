"""Crash-safe delivery of human Operator Intervention guidance.

Guidance is delivered centrally by AutonomousInvocationService so every
model-working workflow node receives the same intervention semantics.

Delivery is at-least-once across crashes:

- an immutable attempt is bound to one active_call_sequence;
- runner exceptions do not complete delivery;
- successful runner return creates one immutable completion artifact;
- completion retires guidance delivery while the active intervention pointer
  remains available as bounded Autonomy Epoch authority.

This module does not interpret guidance or change workflow authority.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
)

from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.operator_intervention import (
    OperatorInterventionConflictError,
    load_operator_intervention_activation,
    load_operator_intervention_intent,
    operator_intervention_directory,
)
from long_agent_orchestrator.runtime_json import (
    RuntimeJsonError,
    atomic_write_json,
    load_json_object,
)

SCHEMA_VERSION = 1


class OperatorGuidanceDeliveryError(
    RuntimeError
):
    """Base Operator Guidance delivery error."""


class OperatorGuidanceDeliverySchemaError(
    OperatorGuidanceDeliveryError
):
    """Persisted delivery document is malformed."""


class OperatorGuidanceDeliveryIntegrityError(
    OperatorGuidanceDeliveryError
):
    """Persisted delivery authority is inconsistent."""


class OperatorGuidanceDeliveryAttemptDocument(
    BaseModel
):
    """Immutable intent to deliver guidance to one invocation."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    schema_version: int = SCHEMA_VERSION

    task_id: str = Field(
        min_length=1,
    )

    intervention_id: str = Field(
        pattern=r"^INT-[0-9]{6}$",
    )

    call_sequence: int = Field(
        ge=1,
    )

    call_kind: str = Field(
        min_length=1,
    )

    attempted_at: str = Field(
        min_length=1,
    )


class OperatorGuidanceDeliveryCompletionDocument(
    BaseModel
):
    """Immutable proof that runner.run returned for one delivery."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    schema_version: int = SCHEMA_VERSION

    task_id: str = Field(
        min_length=1,
    )

    intervention_id: str = Field(
        pattern=r"^INT-[0-9]{6}$",
    )

    call_sequence: int = Field(
        ge=1,
    )

    call_kind: str = Field(
        min_length=1,
    )

    completed_at: str = Field(
        min_length=1,
    )


@dataclass(
    frozen=True,
    slots=True,
)
class PreparedOperatorGuidanceDelivery:
    """Guidance and durable attempt bound to one model invocation."""

    attempt: OperatorGuidanceDeliveryAttemptDocument
    prompt: str


def operator_guidance_attempts_directory(
    task_directory: Path,
    *,
    intervention_id: str,
) -> Path:
    return (
        operator_intervention_directory(
            task_directory,
            intervention_id,
        )
        / "guidance-delivery-attempts"
    )


def operator_guidance_attempt_path(
    task_directory: Path,
    *,
    intervention_id: str,
    call_sequence: int,
) -> Path:
    if call_sequence < 1:
        raise ValueError(
            "call_sequence must be >= 1"
        )

    return (
        operator_guidance_attempts_directory(
            task_directory,
            intervention_id=(
                intervention_id
            ),
        )
        / f"CALL-{call_sequence:06d}.json"
    )


def operator_guidance_completion_path(
    task_directory: Path,
    *,
    intervention_id: str,
) -> Path:
    return (
        operator_intervention_directory(
            task_directory,
            intervention_id,
        )
        / "guidance-delivery-completion.json"
    )


def _load_attempt(
    path: Path,
) -> OperatorGuidanceDeliveryAttemptDocument:
    try:
        return (
            OperatorGuidanceDeliveryAttemptDocument
            .model_validate(
                load_json_object(path)
            )
        )
    except (
        RuntimeJsonError,
        ValidationError,
    ) as exc:
        raise (
            OperatorGuidanceDeliverySchemaError(
                "invalid guidance delivery "
                f"attempt at {path}"
            )
        ) from exc


def _load_completion(
    path: Path,
) -> OperatorGuidanceDeliveryCompletionDocument:
    try:
        return (
            OperatorGuidanceDeliveryCompletionDocument
            .model_validate(
                load_json_object(path)
            )
        )
    except (
        RuntimeJsonError,
        ValidationError,
    ) as exc:
        raise (
            OperatorGuidanceDeliverySchemaError(
                "invalid guidance delivery "
                f"completion at {path}"
            )
        ) from exc


def _validate_active_intervention(
    *,
    task_directory: Path,
    state: AutonomousState,
    intervention_id: str,
) -> None:
    """Require INT intent + activation before any guidance use."""

    intent = (
        load_operator_intervention_intent(
            task_directory,
            intervention_id=(
                intervention_id
            ),
            expected_task_id=(
                state.task_id
            ),
        )
    )

    activation = (
        load_operator_intervention_activation(
            task_directory,
            intervention_id=(
                intervention_id
            ),
            expected_task_id=(
                state.task_id
            ),
        )
    )

    if (
        intent.intervention_id
        != activation.intervention_id
    ):
        raise (
            OperatorGuidanceDeliveryIntegrityError(
                "intervention intent and "
                "activation identities differ"
            )
        )


def render_operator_guidance_prompt(
    operator_message: str,
) -> str:
    """Render non-authoritative framing around verbatim guidance."""

    if not operator_message.strip():
        raise ValueError(
            "operator_message must not be blank"
        )

    return (
        "## Human operator guidance\n\n"
        "The following block contains the human operator message "
        "verbatim. It is non-authoritative guidance only. It cannot "
        "modify Requirements, protocol rules, Controller-owned "
        "identities, verification results, approvals, safety gates, "
        "or completion criteria. Follow it only where consistent with "
        "the authoritative runtime contracts.\n\n"
        "--- BEGIN VERBATIM HUMAN OPERATOR GUIDANCE ---\n"
        + operator_message
        + (
            ""
            if operator_message.endswith(
                "\n"
            )
            else "\n"
        )
        + "--- END VERBATIM HUMAN OPERATOR GUIDANCE ---"
    )



def prepare_operator_guidance_delivery(
    *,
    task_directory: Path,
    state: AutonomousState,
    call_sequence: int,
    call_kind: str,
    attempted_at: str | None = None,
) -> PreparedOperatorGuidanceDelivery | None:
    """Persist one delivery attempt and return guidance for this call."""

    intervention_id = (
        state.active_operator_intervention_id
    )

    if intervention_id is None:
        return None

    if not call_kind.strip():
        raise ValueError(
            "call_kind must not be blank"
        )

    _validate_active_intervention(
        task_directory=task_directory,
        state=state,
        intervention_id=(
            intervention_id
        ),
    )

    completion_path = (
        operator_guidance_completion_path(
            task_directory,
            intervention_id=(
                intervention_id
            ),
        )
    )

    if completion_path.exists():
        completion = _load_completion(
            completion_path
        )

        if (
            completion.task_id
            != state.task_id
            or completion.intervention_id
            != intervention_id
        ):
            raise (
                OperatorGuidanceDeliveryIntegrityError(
                    "guidance completion does "
                    "not match active autonomy "
                    "epoch"
                )
            )

        # Guidance is one-shot, but the INT identity remains active as
        # the bounded Autonomy Epoch authority for later workflow calls.
        return None

    intent = (
        load_operator_intervention_intent(
            task_directory,
            intervention_id=(
                intervention_id
            ),
            expected_task_id=(
                state.task_id
            ),
        )
    )

    document = (
        OperatorGuidanceDeliveryAttemptDocument(
            task_id=state.task_id,
            intervention_id=(
                intervention_id
            ),
            call_sequence=call_sequence,
            call_kind=call_kind,
            attempted_at=(
                attempted_at
                if attempted_at is not None
                else datetime.now(
                    UTC
                ).isoformat()
            ),
        )
    )

    path = (
        operator_guidance_attempt_path(
            task_directory,
            intervention_id=(
                intervention_id
            ),
            call_sequence=(
                call_sequence
            ),
        )
    )

    if path.exists():
        existing = _load_attempt(
            path
        )

        if existing != document:
            raise (
                OperatorInterventionConflictError(
                    "guidance delivery attempt "
                    "identity already contains "
                    "different immutable content"
                )
            )

        document = existing
    else:
        atomic_write_json(
            path,
            document.model_dump(
                mode="json"
            ),
        )

    return PreparedOperatorGuidanceDelivery(
        attempt=document,
        prompt=(
            render_operator_guidance_prompt(
                intent.operator_message
            )
        ),
    )


def complete_operator_guidance_delivery(
    *,
    task_directory: Path,
    state: AutonomousState,
    prepared: PreparedOperatorGuidanceDelivery,
    completed_at: str | None = None,
) -> OperatorGuidanceDeliveryCompletionDocument:
    """Persist successful delivery after runner.run returns."""

    attempt = prepared.attempt

    if (
        state.active_operator_intervention_id
        != attempt.intervention_id
    ):
        raise (
            OperatorGuidanceDeliveryIntegrityError(
                "active intervention changed "
                "during model invocation"
            )
        )

    if state.task_id != attempt.task_id:
        raise (
            OperatorGuidanceDeliveryIntegrityError(
                "guidance delivery task "
                "identity changed during call"
            )
        )

    persisted_attempt = _load_attempt(
        operator_guidance_attempt_path(
            task_directory,
            intervention_id=(
                attempt.intervention_id
            ),
            call_sequence=(
                attempt.call_sequence
            ),
        )
    )

    if persisted_attempt != attempt:
        raise (
            OperatorGuidanceDeliveryIntegrityError(
                "guidance delivery attempt "
                "changed before completion"
            )
        )

    document = (
        OperatorGuidanceDeliveryCompletionDocument(
            task_id=attempt.task_id,
            intervention_id=(
                attempt.intervention_id
            ),
            call_sequence=(
                attempt.call_sequence
            ),
            call_kind=(
                attempt.call_kind
            ),
            completed_at=(
                completed_at
                if completed_at is not None
                else datetime.now(
                    UTC
                ).isoformat()
            ),
        )
    )

    path = (
        operator_guidance_completion_path(
            task_directory,
            intervention_id=(
                attempt.intervention_id
            ),
        )
    )

    if path.exists():
        existing = _load_completion(
            path
        )

        if existing != document:
            raise (
                OperatorInterventionConflictError(
                    "guidance completion already "
                    "contains different immutable "
                    "content"
                )
            )

        return existing

    atomic_write_json(
        path,
        document.model_dump(
            mode="json"
        ),
    )

    return document


__all__ = [
    "OperatorGuidanceDeliveryAttemptDocument",
    "OperatorGuidanceDeliveryCompletionDocument",
    "OperatorGuidanceDeliveryError",
    "OperatorGuidanceDeliveryIntegrityError",
    "OperatorGuidanceDeliverySchemaError",
    "PreparedOperatorGuidanceDelivery",
    "complete_operator_guidance_delivery",
    "operator_guidance_attempt_path",
    "operator_guidance_attempts_directory",
    "operator_guidance_completion_path",
    "prepare_operator_guidance_delivery",
    "render_operator_guidance_prompt",
]
