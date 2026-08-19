"""Dedicated waiting-input runtime for Human Requirement verification.

This module deliberately does not reuse Development HumanResolution semantics.

It observes the durable incremental Human Verification submissions, applies
every decided Requirement through the Human Verification application
transaction, and then decides whether the HVRQ is concluded:

    any rejected decision
        -> resolved (the existing Requirement/Repair authority takes over;
           the human is never forced to answer sibling Requirements);

    every requested Requirement decided verified
        -> resolved (normal Human Verification success, completion
           authority may continue);

    otherwise (unresolved and/or deferred Requirements remain, no rejection)
        -> waiting (partial progress stays durably applied, and the task
           remains waiting_input / requirement_verification on the same
           exact Audit Cycle).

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
    load_human_verification_request,
)
from long_agent_orchestrator.human_verification_response import (
    HumanVerificationResponseDocument,
    HumanVerificationResponseError,
    reconcile_human_verification_response,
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


def _response_concludes(
    *,
    response: HumanVerificationResponseDocument,
    requested_requirement_ids: frozenset[str],
) -> bool:
    """Whether the cumulative response concludes the HVRQ.

    A single real rejection concludes the request immediately: the human
    must not be forced to resolve the remaining Requirements. Full
    verification of every requested Requirement also concludes it. Anything
    else (unresolved and/or deferred Requirements without a rejection)
    keeps the legal waiting state.
    """

    decided: dict[
        str,
        str,
    ] = {
        item.requirement_id: (
            item.status
        )
        for item in (
            response.responses
        )
    }

    if any(
        status == "rejected"
        for status in (
            decided.values()
        )
    ):
        return True

    return (
        requested_requirement_ids
        <= decided.keys()
        and all(
            decided[
                requirement_id
            ]
            == "verified"
            for requirement_id in (
                requested_requirement_ids
            )
        )
    )


def handle_human_verification_waiting_input(
    *,
    task_directory: Path,
    task_id: str,
    audit_cycle: int,
) -> HumanVerificationWaitingResult:
    """Wait for, apply, or conclude incremental Human Verification."""

    try:
        response = (
            reconcile_human_verification_response(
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
        HumanVerificationResponseError,
        HumanVerificationRequestError,
        FileNotFoundError,
    ) as exc:
        raise (
            HumanVerificationWaitingInputError(
                "cannot reconcile Human "
                "Verification Response: "
                f"{exc}"
            )
        ) from exc

    if response is None:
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

        request = (
            load_human_verification_request(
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

    if _response_concludes(
        response=application.response,
        requested_requirement_ids=(
            frozenset(
                item.requirement_id
                for item in (
                    request.requirements
                )
            )
        ),
    ):
        return (
            HumanVerificationWaitingResult(
                action="resolved",
                application=(
                    application
                ),
            )
        )

    # Partial verified/deferred progress with unresolved Requirements and
    # no rejection: progress is durably applied, but the HVRQ is not
    # concluded. The task stays on the dedicated Requirement Verification
    # waiting seam for the same exact Audit Cycle.
    return (
        HumanVerificationWaitingResult(
            action="waiting",
            application=(
                application
            ),
        )
    )
