"""Runtime composition for one autonomous repair branch.

This layer composes two already-separated Controller responsibilities:

    RepairOrchestrationService
        -> durable repair PLAN application

    route_committed_repair_plan
        -> ordinary Development-ready runtime state

It does not decide why repair is required, create Repair Requests, execute
Development stages, enforce repair-round limits, handle human verification,
run Task Audit, or grant TASK_COMPLETE.
"""

from __future__ import annotations

from dataclasses import dataclass

from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.repair_orchestration import (
    RepairOrchestrationError,
    RepairOrchestrationRunResult,
    RepairOrchestrationService,
)
from long_agent_orchestrator.repair_runtime_routing import (
    RepairRuntimeRoutingError,
    RepairRuntimeRoutingResult,
    route_committed_repair_plan,
)


class RepairRuntimeServiceError(
    RuntimeError
):
    """Base error for one autonomous repair runtime branch."""


class RepairRuntimeServiceOrchestrationError(
    RepairRuntimeServiceError
):
    """Repair planning/application orchestration failed."""


class RepairRuntimeServiceRoutingError(
    RepairRuntimeServiceError
):
    """Committed repair PLAN could not be routed to Development."""


@dataclass(
    frozen=True,
    slots=True,
)
class RepairRuntimeRunResult:
    """One successful repair orchestration and runtime-routing result."""

    state: AutonomousState

    orchestration: RepairOrchestrationRunResult

    routing: RepairRuntimeRoutingResult

    @property
    def development_ready(
        self,
    ) -> bool:
        return (
            self.routing
            .development_ready
        )


@dataclass(
    frozen=True,
)
class RepairRuntimeService:
    """Apply/recover one repair PLAN and route it toward Development."""

    orchestration: RepairOrchestrationService

    def run(
        self,
        *,
        state: AutonomousState,
        model_max_turns: int,
    ) -> RepairRuntimeRunResult:
        """Run one repair branch under the caller-owned task lock."""

        try:
            orchestration_result = (
                self.orchestration.run(
                    state=state,
                    model_max_turns=(
                        model_max_turns
                    ),
                )
            )
        except RepairOrchestrationError as exc:
            raise (
                RepairRuntimeServiceOrchestrationError(
                    "repair orchestration "
                    f"failed: {exc}"
                )
            ) from exc

        current_state = (
            orchestration_result.state
        )

        runtime = (
            self.orchestration
            .planning
            .invocation
            .runtime
        )

        try:
            routing_result = (
                route_committed_repair_plan(
                    repository_path=(
                        runtime.repository_path
                    ),
                    task_directory=(
                        runtime.task_directory
                    ),
                    state=current_state,
                    application=(
                        orchestration_result
                        .application
                    ),
                )
            )
        except RepairRuntimeRoutingError as exc:
            raise (
                RepairRuntimeServiceRoutingError(
                    "repair runtime routing "
                    f"failed: {exc}"
                )
            ) from exc

        if (
            routing_result.state
            is not current_state
        ):
            raise RepairRuntimeServiceRoutingError(
                "repair runtime routing "
                "returned a different "
                "AutonomousState object"
            )

        return RepairRuntimeRunResult(
            state=current_state,
            orchestration=(
                orchestration_result
            ),
            routing=routing_result,
        )
