"""Controller runtime adapter from whole-task audit to autonomous repair.

This layer consumes the result of TaskAuditCoordinator and translates its
Verified Gate into the next Controller runtime action.

Current authority intentionally remains narrow:

    legacy
        -> return control to the legacy completion adapter

    repair_required
        -> create/reuse immutable Repair Request
        -> run/recover the repair runtime chain

    human_required
        -> fail closed until Human Requirement verification runtime exists

    complete
        -> fail closed until final Controller TASK_COMPLETE authority migrates

This module does not invoke the legacy CompletionAuditService and does not
grant TASK_COMPLETE.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.repair_request import (
    RepairRequestDocument,
    create_repair_request,
)
from long_agent_orchestrator.repair_runtime_service import (
    RepairRuntimeRunResult,
    RepairRuntimeService,
)
from long_agent_orchestrator.task_audit_coordinator import (
    TaskAuditCoordinator,
    TaskAuditCoordinatorRunResult,
)
from long_agent_orchestrator.task_audit_runtime_decision import (
    TaskAuditRuntimeDecision,
    decide_task_audit_runtime,
)

TaskAuditCompletionRuntimeMode = Literal[
    "legacy",
    "repair",
]


class TaskAuditCompletionRuntimeError(
    RuntimeError
):
    """Base error for Task Audit completion-runtime adaptation."""


class TaskAuditCompletionRuntimeContextError(
    TaskAuditCompletionRuntimeError
):
    """Task Audit runtime checkpoints are missing or inconsistent."""


class TaskAuditCompletionAuthorityPendingError(
    TaskAuditCompletionRuntimeError
):
    """The requested action belongs to a later authority-migration phase."""


@dataclass(
    frozen=True,
    slots=True,
)
class TaskAuditCompletionRuntimeResult:
    """One Task Audit completion-runtime adaptation result."""

    state: AutonomousState

    mode: TaskAuditCompletionRuntimeMode

    coordinator: TaskAuditCoordinatorRunResult

    decision: (
        TaskAuditRuntimeDecision
        | None
    )

    repair_request: (
        RepairRequestDocument
        | None
    )

    repair_runtime: (
        RepairRuntimeRunResult
        | None
    )

    @property
    def is_legacy(
        self,
    ) -> bool:
        return (
            self.mode
            == "legacy"
        )

    @property
    def repair_routed(
        self,
    ) -> bool:
        return (
            self.mode
            == "repair"
        )


@dataclass(
    frozen=True,
)
class TaskAuditCompletionRuntimeService:
    """Route one completion seam through vNext Task Audit authority."""

    coordinator: TaskAuditCoordinator

    repair_runtime: RepairRuntimeService

    def run(
        self,
        *,
        state: AutonomousState,
        model_max_turns: int,
        phase_b_max_interactions: int,
    ) -> TaskAuditCompletionRuntimeResult:
        """Run/resume Task Audit and act only on supported runtime decisions."""

        coordinator_result = (
            self.coordinator.run(
                state=state,
                model_max_turns=(
                    model_max_turns
                ),
                phase_b_max_interactions=(
                    phase_b_max_interactions
                ),
            )
        )

        current_state = (
            coordinator_result.state
        )

        if coordinator_result.is_legacy:
            if (
                coordinator_result
                .gate_decision
                is not None
            ):
                raise (
                    TaskAuditCompletionRuntimeContextError(
                        "legacy Task Audit resolution "
                        "must not contain a "
                        "Verified Gate decision"
                    )
                )

            return (
                TaskAuditCompletionRuntimeResult(
                    state=current_state,
                    mode="legacy",
                    coordinator=(
                        coordinator_result
                    ),
                    decision=None,
                    repair_request=None,
                    repair_runtime=None,
                )
            )

        gate = (
            coordinator_result
            .gate_decision
        )

        if gate is None:
            raise (
                TaskAuditCompletionRuntimeContextError(
                    "vNext Task Audit completed "
                    "without a Verified Gate decision"
                )
            )

        decision = (
            decide_task_audit_runtime(
                gate
            )
        )

        if (
            decision.action
            == "human_required"
        ):
            raise (
                TaskAuditCompletionAuthorityPendingError(
                    "Task Audit requires Human "
                    "Requirement verification, but "
                    "that runtime authority has not "
                    "migrated yet"
                )
            )

        if (
            decision.action
            == "complete"
        ):
            raise (
                TaskAuditCompletionAuthorityPendingError(
                    "Verified Gate allows completion, "
                    "but final Controller "
                    "TASK_COMPLETE authority has not "
                    "migrated yet"
                )
            )

        if (
            decision.action
            != "repair_required"
        ):
            raise (
                TaskAuditCompletionRuntimeContextError(
                    "unsupported Task Audit runtime "
                    f"decision: {decision.action!r}"
                )
            )

        repair_request = (
            create_repair_request(
                task_directory=(
                    self.coordinator
                    .runtime
                    .task_directory
                ),
                decision=decision,
            )
        )

        repair_result = (
            self.repair_runtime.run(
                state=current_state,
                model_max_turns=(
                    model_max_turns
                ),
            )
        )

        if (
            repair_result.state
            is not current_state
        ):
            raise (
                TaskAuditCompletionRuntimeContextError(
                    "repair runtime returned a "
                    "different AutonomousState object"
                )
            )

        runtime_request = (
            repair_result
            .orchestration
            .repair_request
        )

        if (
            runtime_request
            != repair_request
        ):
            raise (
                TaskAuditCompletionRuntimeContextError(
                    "repair runtime did not consume "
                    "the Repair Request created for "
                    "this Task Audit decision"
                )
            )

        return (
            TaskAuditCompletionRuntimeResult(
                state=current_state,
                mode="repair",
                coordinator=(
                    coordinator_result
                ),
                decision=decision,
                repair_request=(
                    repair_request
                ),
                repair_runtime=(
                    repair_result
                ),
            )
        )
