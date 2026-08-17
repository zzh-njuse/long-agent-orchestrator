"""Fresh Development invocation that proposes supplemental repair PLAN stages.

The service is deliberately read-only with respect to the product repository.
It grants Development semantic planning authority only: the model returns one
``RepairPlanSemanticProposal`` against the provider-facing semantic schema.
The Controller binds authoritative identity (repair request, task, base PLAN
revision), canonicalizes the semantics into the strict internal
``RepairPlanProposal``, and hands it to the existing mechanical validator.

It does not persist or apply the resulting PLAN and does not route execution.
"""

from __future__ import annotations

from dataclasses import dataclass

from long_agent_orchestrator.autonomous_invocation import (
    AutonomousInvocationRunResult,
    AutonomousInvocationService,
)
from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanError,
    load_autonomous_plan,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.repair_plan_proposal import (
    RepairPlanProposal,
    RepairPlanProposalError,
    ValidatedRepairPlanProposal,
    validate_repair_plan_proposal_runtime,
)
from long_agent_orchestrator.repair_plan_semantic_proposal import (
    RepairPlanSemanticProposalCanonicalizationError,
    RepairPlanSemanticProposalSchemaError,
    canonicalize_repair_plan_semantic_proposal,
    parse_repair_plan_semantic_proposal,
    repair_plan_semantic_proposal_json_schema,
)
from long_agent_orchestrator.repair_planning_prompt import (
    build_repair_planning_prompt,
)
from long_agent_orchestrator.repair_request import (
    RepairRequestDocument,
    RepairRequestError,
    list_repair_requests,
)

_REPAIR_PLANNING_TOOLS = (
    "Read",
    "Glob",
    "Grep",
)


class RepairPlanningError(
    RuntimeError
):
    """Base error for Development repair planning."""


class RepairPlanningContextError(
    RepairPlanningError
):
    """Authoritative repair-planning context cannot be reconstructed."""


class RepairPlanningInvocationError(
    RepairPlanningError
):
    """Development repair-planning model invocation failed."""


class RepairPlanningProtocolError(
    RepairPlanningError
):
    """Development returned no valid Controller-acceptable proposal."""


@dataclass(
    frozen=True,
    slots=True,
)
class RepairPlanningRunResult:
    """One successful Development repair-planning invocation."""

    state: AutonomousState

    repair_request: RepairRequestDocument

    proposal: RepairPlanProposal

    validated_proposal: ValidatedRepairPlanProposal

    invocation: AutonomousInvocationRunResult


@dataclass(
    frozen=True,
)
class RepairPlanningService:
    """Produce one fresh structured repair PLAN proposal."""

    invocation: AutonomousInvocationService

    def run(
        self,
        *,
        state: AutonomousState,
        max_turns: int,
    ) -> RepairPlanningRunResult:
        """Inspect the current product read-only and propose repair stages."""

        runtime = (
            self.invocation.runtime
        )

        task_directory = (
            runtime.task_directory
        )

        repository_path = (
            runtime.repository_path
        )

        try:
            requests = (
                list_repair_requests(
                    task_directory=(
                        task_directory
                    ),
                    expected_task_id=(
                        state.task_id
                    ),
                )
            )
        except (
            OSError,
            RepairRequestError,
            ValueError,
        ) as exc:
            raise RepairPlanningContextError(
                "cannot load authoritative "
                f"repair request history: {exc}"
            ) from exc

        if not requests:
            raise RepairPlanningContextError(
                "repair planning requires at least "
                "one durable repair request"
            )

        repair_request = (
            requests[-1]
        )

        try:
            current_plan = (
                load_autonomous_plan(
                    repository_path,
                    expected_task_id=(
                        state.task_id
                    ),
                )
            )
        except (
            FileNotFoundError,
            AutonomousPlanError,
            ValueError,
        ) as exc:
            raise RepairPlanningContextError(
                "cannot load authoritative "
                f"PLAN.json: {exc}"
            ) from exc

        if (
            repair_request.task_id
            != current_plan.task_id
        ):
            raise RepairPlanningContextError(
                "repair request task does not "
                "match authoritative PLAN"
            )

        prompt = (
            build_repair_planning_prompt(
                repair_request=(
                    repair_request
                ),
                current_plan=(
                    current_plan
                ),
            )
        )

        invocation_result = (
            self.invocation.run(
                state=state,
                max_turns=max_turns,
                prompt=prompt,
                call_kind=(
                    "development_repair_planning"
                ),
                resume_session_id=None,
                json_schema=(
                    repair_plan_semantic_proposal_json_schema()
                ),
                permission_mode="default",
                allowed_tools=(
                    _REPAIR_PLANNING_TOOLS
                ),
                available_tools=(
                    _REPAIR_PLANNING_TOOLS
                ),
                safe_mode=False,
                additional_directories=None,
                include_environment_capabilities=False,
                working_directory=None,
                node_name=(
                    "development_repair_planning"
                ),
                metadata={
                    "repair_request_id": (
                        repair_request
                        .repair_request_id
                    ),
                    "repair_round": (
                        repair_request
                        .repair_round
                    ),
                    "base_plan_revision": (
                        current_plan.revision
                    ),
                    "blocking_requirement_count": (
                        len(
                            repair_request
                            .blocking_requirements
                        )
                    ),
                },
            )
        )

        model_result = (
            invocation_result
            .outcome
            .result
        )

        if not model_result.success:
            reason = (
                model_result
                .terminal_reason
                or model_result
                .failure_kind
                or "unknown_failure"
            )

            raise RepairPlanningInvocationError(
                "Development repair-planning "
                "invocation did not complete "
                f"successfully: {reason}"
            )

        structured_output = (
            model_result
            .structured_output
        )

        if structured_output is None:
            raise RepairPlanningProtocolError(
                "Development repair planning "
                "completed without structured_output"
            )

        try:
            semantic_proposal = (
                parse_repair_plan_semantic_proposal(
                    structured_output
                )
            )
        except (
            RepairPlanSemanticProposalSchemaError
        ) as exc:
            raise RepairPlanningProtocolError(
                "Development returned an invalid "
                "RepairPlanSemanticProposal schema: "
                f"{exc}"
            ) from exc

        try:
            proposal = (
                canonicalize_repair_plan_semantic_proposal(
                    proposal=(
                        semantic_proposal
                    ),
                    repair_request=(
                        repair_request
                    ),
                    current_plan=(
                        current_plan
                    ),
                )
            )
        except (
            RepairPlanSemanticProposalCanonicalizationError
        ) as exc:
            raise RepairPlanningProtocolError(
                "Development repair-plan semantic "
                "proposal rejected by Controller "
                "canonicalization: "
                f"{exc}"
            ) from exc

        try:
            validated = (
                validate_repair_plan_proposal_runtime(
                    repository_path=(
                        repository_path
                    ),
                    task_directory=(
                        task_directory
                    ),
                    proposal=(
                        proposal
                    ),
                )
            )
        except (
            OSError,
            RepairPlanProposalError,
            RepairRequestError,
            AutonomousPlanError,
            ValueError,
        ) as exc:
            raise RepairPlanningProtocolError(
                "Development RepairPlanProposal "
                "failed Controller validation"
            ) from exc

        if (
            validated.repair_request
            != repair_request
        ):
            raise RepairPlanningContextError(
                "validated proposal no longer "
                "binds to the repair request used "
                "for this invocation"
            )

        return RepairPlanningRunResult(
            state=(
                invocation_result.state
            ),
            repair_request=(
                repair_request
            ),
            proposal=proposal,
            validated_proposal=(
                validated
            ),
            invocation=(
                invocation_result
            ),
        )
