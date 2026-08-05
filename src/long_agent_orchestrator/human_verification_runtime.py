"""Dedicated waiting-input runtime for Human Requirement verification.

This module deliberately does not reuse Development HumanResolution semantics.

It only observes whether the immutable Human Verification Response exists and,
when present, applies that response through the Human Verification application
transaction.

It does not mutate AutonomousState, route repair, or grant task completion.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from long_agent_orchestrator.human_verification_application import (
    HumanVerificationApplicationError,
    HumanVerificationApplicationResult,
    apply_human_verification_response,
)
from long_agent_orchestrator.human_verification_request import (
    HumanVerificationRequestError,
)
from long_agent_orchestrator.human_verification_response import (
    HumanVerificationResponseError,
    human_verification_response_path,
)

HumanVerificationWaitingAction = Literal[
    "waiting",
    "resolved",
]


class HumanVerificationWaitingInputError(
    RuntimeError
):
    """Human Requirement verification waiting runtime failed closed."""


@dataclass(
    frozen=True,
    slots=True,
)
class HumanVerificationWaitingResult:
    """Result of one Human Requirement waiting-input check."""

    action: HumanVerificationWaitingAction

    application: (
        HumanVerificationApplicationResult
        | None
    ) = None

    @property
    def should_continue(
        self,
    ) -> bool:
        return (
            self.action
            == "resolved"
        )


def handle_human_verification_waiting_input(
    *,
    task_directory: Path,
    task_id: str,
    audit_cycle: int,
) -> HumanVerificationWaitingResult:
    """Wait for or apply one immutable Human Verification Response."""

    response_path = (
        human_verification_response_path(
            task_directory,
            audit_cycle=(
                audit_cycle
            ),
        )
    )

    if not response_path.is_file():
        return (
            HumanVerificationWaitingResult(
                action="waiting",
            )
        )

    try:
        application = (
            apply_human_verification_response(
                task_directory=(
                    task_directory
                ),
                audit_cycle=(
                    audit_cycle
                ),
                expected_task_id=(
                    task_id
                ),
            )
        )
    except (
        HumanVerificationApplicationError,
        HumanVerificationRequestError,
        HumanVerificationResponseError,
        FileNotFoundError,
    ) as exc:
        raise (
            HumanVerificationWaitingInputError(
                "cannot apply Human "
                "Verification Response: "
                f"{exc}"
            )
        ) from exc

    return (
        HumanVerificationWaitingResult(
            action="resolved",
            application=application,
        )
    )
