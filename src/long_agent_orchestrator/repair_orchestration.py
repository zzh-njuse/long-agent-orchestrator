"""Controller-owned orchestration for one autonomous repair PLAN round.

This layer connects:

    latest immutable Repair Request
        -> Development repair planning, when no application intent exists
        -> immutable repair PLAN application intent
        -> crash-recoverable PLAN/state reconciliation

An existing application intent is a durable recovery checkpoint. Once it
exists, Development planning must not be invoked again for that Repair Request.

This layer deliberately does not route the autonomous graph, execute repair
stages, enforce the repair-round limit, request human verification, or grant
TASK_COMPLETE.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanError,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.repair_plan_application import (
    RepairPlanApplicationError,
    RepairPlanApplicationIntent,
    RepairPlanApplicationReconcileResult,
    create_repair_plan_application_intent,
    reconcile_repair_plan_application,
    repair_plan_application_commit_path,
    repair_plan_application_intent_path,
)
from long_agent_orchestrator.repair_plan_proposal import (
    RepairPlanProposalError,
)
from long_agent_orchestrator.repair_planning_invocation import (
    RepairPlanningError,
    RepairPlanningRunResult,
    RepairPlanningService,
)
from long_agent_orchestrator.repair_request import (
    RepairRequestDocument,
    RepairRequestError,
    list_repair_requests,
)


class RepairOrchestrationError(
    RuntimeError
):
    """Base error for autonomous repair orchestration."""


class RepairOrchestrationContextError(
    RepairOrchestrationError
):
    """Durable repair checkpoints are missing or inconsistent."""


class RepairOrchestrationPlanningError(
    RepairOrchestrationError
):
    """Development repair planning could not produce an applicable proposal."""


class RepairOrchestrationApplicationError(
    RepairOrchestrationError
):
    """The repair PLAN application transaction could not converge."""


@dataclass(
    frozen=True,
    slots=True,
)
class RepairOrchestrationRunResult:
    """One successful new or resumed repair PLAN orchestration step."""

    state: AutonomousState

    repair_request: RepairRequestDocument

    planning: (
        RepairPlanningRunResult
        | None
    )

    intent: RepairPlanApplicationIntent

    application: RepairPlanApplicationReconcileResult

    planning_ran: bool

    recovered_existing_intent: bool

    @property
    def application_committed(
        self,
    ) -> bool:
        return (
            self.application
            .transaction
            .committed
        )


@dataclass(
    frozen=True,
)
class RepairOrchestrationService:
    """Plan or recover exactly one latest Repair Request."""

    planning: RepairPlanningService

    def _latest_repair_request(
        self,
        *,
        task_directory: Path,
        task_id: str,
    ) -> RepairRequestDocument:
        try:
            requests = (
                list_repair_requests(
                    task_directory=(
                        task_directory
                    ),
                    expected_task_id=(
                        task_id
                    ),
                )
            )
        except (
            OSError,
            RepairRequestError,
            ValueError,
        ) as exc:
            raise (
                RepairOrchestrationContextError(
                    "cannot load authoritative "
                    "repair request history: "
                    f"{exc}"
                )
            ) from exc

        if not requests:
            raise RepairOrchestrationContextError(
                "repair orchestration requires "
                "at least one durable repair request"
            )

        return requests[
            -1
        ]

    def _recover_existing_application(
        self,
        *,
        repository_path: Path,
        task_directory: Path,
        state: AutonomousState,
        repair_request: RepairRequestDocument,
    ) -> RepairOrchestrationRunResult:
        try:
            application = (
                reconcile_repair_plan_application(
                    repository_path=(
                        repository_path
                    ),
                    task_directory=(
                        task_directory
                    ),
                    state=state,
                    repair_request_id=(
                        repair_request
                        .repair_request_id
                    ),
                    expected_task_id=(
                        state.task_id
                    ),
                )
            )
        except (
            OSError,
            RepairPlanApplicationError,
            RepairRequestError,
            AutonomousPlanError,
            RepairPlanProposalError,
            ValueError,
        ) as exc:
            raise (
                RepairOrchestrationApplicationError(
                    "cannot recover existing "
                    "repair PLAN application: "
                    f"{exc}"
                )
            ) from exc

        intent = (
            application
            .transaction
            .intent
        )

        if (
            intent.repair_request_id
            != repair_request
            .repair_request_id
        ):
            raise RepairOrchestrationContextError(
                "recovered application does "
                "not reference the latest "
                "repair request"
            )

        if (
            intent.task_id
            != state.task_id
        ):
            raise RepairOrchestrationContextError(
                "recovered application task "
                "does not match AutonomousState"
            )

        return RepairOrchestrationRunResult(
            state=state,
            repair_request=(
                repair_request
            ),
            planning=None,
            intent=intent,
            application=(
                application
            ),
            planning_ran=False,
            recovered_existing_intent=True,
        )

    def _plan_and_apply(
        self,
        *,
        repository_path: Path,
        task_directory: Path,
        state: AutonomousState,
        repair_request: RepairRequestDocument,
        model_max_turns: int,
    ) -> RepairOrchestrationRunResult:
        try:
            planning_result = (
                self.planning.run(
                    state=state,
                    max_turns=(
                        model_max_turns
                    ),
                )
            )
        except RepairPlanningError as exc:
            raise (
                RepairOrchestrationPlanningError(
                    "Development repair "
                    f"planning failed: {exc}"
                )
            ) from exc

        if (
            planning_result
            .repair_request
            != repair_request
        ):
            raise RepairOrchestrationContextError(
                "Development planning result "
                "does not bind to the latest "
                "repair request"
            )

        current_state = (
            planning_result.state
        )

        if (
            current_state.task_id
            != state.task_id
        ):
            raise RepairOrchestrationContextError(
                "Development planning returned "
                "AutonomousState for a different task"
            )

        try:
            intent = (
                create_repair_plan_application_intent(
                    repository_path=(
                        repository_path
                    ),
                    task_directory=(
                        task_directory
                    ),
                    proposal=(
                        planning_result
                        .proposal
                    ),
                )
            )
        except (
            OSError,
            RepairPlanApplicationError,
            RepairPlanProposalError,
            RepairRequestError,
            AutonomousPlanError,
            ValueError,
        ) as exc:
            raise (
                RepairOrchestrationApplicationError(
                    "cannot create repair PLAN "
                    "application intent: "
                    f"{exc}"
                )
            ) from exc

        if (
            intent.repair_request_id
            != repair_request
            .repair_request_id
        ):
            raise RepairOrchestrationContextError(
                "new application intent does "
                "not bind to the latest "
                "repair request"
            )

        try:
            application = (
                reconcile_repair_plan_application(
                    repository_path=(
                        repository_path
                    ),
                    task_directory=(
                        task_directory
                    ),
                    state=(
                        current_state
                    ),
                    repair_request_id=(
                        repair_request
                        .repair_request_id
                    ),
                    expected_task_id=(
                        current_state
                        .task_id
                    ),
                )
            )
        except (
            OSError,
            RepairPlanApplicationError,
            RepairRequestError,
            AutonomousPlanError,
            RepairPlanProposalError,
            ValueError,
        ) as exc:
            raise (
                RepairOrchestrationApplicationError(
                    "cannot reconcile new repair "
                    "PLAN application: "
                    f"{exc}"
                )
            ) from exc

        if (
            not application
            .transaction
            .committed
        ):
            raise RepairOrchestrationApplicationError(
                "repair PLAN application "
                "reconciliation returned "
                "without a durable commit"
            )

        return RepairOrchestrationRunResult(
            state=current_state,
            repair_request=(
                repair_request
            ),
            planning=(
                planning_result
            ),
            intent=intent,
            application=(
                application
            ),
            planning_ran=True,
            recovered_existing_intent=False,
        )

    def run(
        self,
        *,
        state: AutonomousState,
        model_max_turns: int,
    ) -> RepairOrchestrationRunResult:
        """Plan a new repair or recover its durable application transaction.

        The surrounding task-level Controller lock is expected to be held.
        """

        if (
            isinstance(
                model_max_turns,
                bool,
            )
            or not isinstance(
                model_max_turns,
                int,
            )
            or model_max_turns <= 0
        ):
            raise ValueError(
                "model_max_turns must be "
                "a positive integer"
            )

        runtime = (
            self.planning
            .invocation
            .runtime
        )

        task_directory = (
            runtime.task_directory
        )

        repository_path = (
            runtime.repository_path
        )

        repair_request = (
            self._latest_repair_request(
                task_directory=(
                    task_directory
                ),
                task_id=(
                    state.task_id
                ),
            )
        )

        intent_path = (
            repair_plan_application_intent_path(
                task_directory,
                repair_request_id=(
                    repair_request
                    .repair_request_id
                ),
            )
        )

        commit_path = (
            repair_plan_application_commit_path(
                task_directory,
                repair_request_id=(
                    repair_request
                    .repair_request_id
                ),
            )
        )

        if (
            commit_path.exists()
            and not intent_path.exists()
        ):
            raise RepairOrchestrationContextError(
                "repair PLAN application commit "
                "exists without its required intent"
            )

        if intent_path.exists():
            return (
                self._recover_existing_application(
                    repository_path=(
                        repository_path
                    ),
                    task_directory=(
                        task_directory
                    ),
                    state=state,
                    repair_request=(
                        repair_request
                    ),
                )
            )

        return self._plan_and_apply(
            repository_path=(
                repository_path
            ),
            task_directory=(
                task_directory
            ),
            state=state,
            repair_request=(
                repair_request
            ),
            model_max_turns=(
                model_max_turns
            ),
        )
