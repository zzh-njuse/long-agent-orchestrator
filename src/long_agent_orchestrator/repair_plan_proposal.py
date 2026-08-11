"""Controller validation for Development-authored repair PLAN proposals.

A repair PLAN proposal is Development-owned planning output produced in
response to one immutable Controller-owned repair request.

The Controller validates scope and coverage mechanically. It does not decide
how the repair should be decomposed and this module does not mutate PLAN.json
or AutonomousState.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)

from long_agent_orchestrator.autonomous_plan import (
    DEFAULT_MAX_STAGE_ATTEMPTS,
    AutonomousPlanDocument,
    AutonomousPlanStage,
    all_plan_stages_completed,
    load_autonomous_plan,
)
from long_agent_orchestrator.repair_request import (
    RepairRequestDocument,
    list_repair_requests,
)

SCHEMA_VERSION = 1


class RepairPlanProposalError(
    ValueError
):
    """Base error for repair PLAN proposal validation."""


class RepairPlanProposalContextError(
    RepairPlanProposalError
):
    """Proposal does not match current durable Controller context."""


class RepairPlanProposalValidationError(
    RepairPlanProposalError
):
    """Development-authored repair PLAN violates the repair contract."""


class RepairPlanProposal(
    BaseModel
):
    """Development-authored candidate supplemental repair PLAN."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    schema_version: int = SCHEMA_VERSION

    repair_request_id: str = Field(
        pattern=r"^RRQ-[0-9]{6}$"
    )

    task_id: str = Field(
        min_length=1
    )

    base_plan_revision: int = Field(
        ge=1
    )

    proposed_plan: AutonomousPlanDocument

    @model_validator(
        mode="after",
    )
    def _proposal_identity(
        self,
    ) -> RepairPlanProposal:
        if (
            self.schema_version
            != SCHEMA_VERSION
        ):
            raise ValueError(
                "schema_version must be "
                f"{SCHEMA_VERSION}"
            )

        if (
            self.proposed_plan.task_id
            != self.task_id
        ):
            raise ValueError(
                "proposed_plan.task_id must "
                "match proposal task_id"
            )

        expected_revision = (
            self.base_plan_revision
            + 1
        )

        if (
            self.proposed_plan.revision
            != expected_revision
        ):
            raise ValueError(
                "proposed_plan.revision must "
                "equal base_plan_revision + 1: "
                f"expected {expected_revision}, "
                "got "
                f"{self.proposed_plan.revision}"
            )

        return self



class RepairPlanDeltaProposal(
    BaseModel
):
    """Development-authored append-only repair PLAN delta.

    Historical PLAN stages, the authoritative PLAN objective, and the
    resulting PLAN revision remain Controller-owned. Development returns
    only newly proposed supplemental repair stages.
    """

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    schema_version: int = SCHEMA_VERSION

    repair_request_id: str = Field(
        pattern=r"^RRQ-[0-9]{6}$"
    )

    task_id: str = Field(
        min_length=1
    )

    base_plan_revision: int = Field(
        ge=1
    )

    appended_stages: tuple[
        AutonomousPlanStage,
        ...,
    ]

    @model_validator(
        mode="after",
    )
    def _delta_identity(
        self,
    ) -> RepairPlanDeltaProposal:
        if (
            self.schema_version
            != SCHEMA_VERSION
        ):
            raise ValueError(
                "schema_version must be "
                f"{SCHEMA_VERSION}"
            )

        return self


def normalize_repair_plan_delta(
    *,
    delta: RepairPlanDeltaProposal,
    current_plan: AutonomousPlanDocument,
) -> RepairPlanProposal:
    """Build the full candidate PLAN from Controller-owned history.

    Development never reproduces historical stages. The Controller copies
    the authoritative current PLAN verbatim and appends only the model-owned
    supplemental stages before ordinary RepairPlanProposal validation.
    """

    plan_payload = current_plan.model_dump(
        mode="python"
    )

    plan_payload["revision"] = (
        current_plan.revision + 1
    )

    plan_payload["stages"] = [
        *[
            stage.model_dump(
                mode="python"
            )
            for stage in current_plan.stages
        ],
        *[
            stage.model_dump(
                mode="python"
            )
            for stage in delta.appended_stages
        ],
    ]

    proposed_plan = (
        AutonomousPlanDocument
        .model_validate(
            plan_payload
        )
    )

    return RepairPlanProposal(
        repair_request_id=(
            delta.repair_request_id
        ),
        task_id=delta.task_id,
        base_plan_revision=(
            delta.base_plan_revision
        ),
        proposed_plan=proposed_plan,
    )



@dataclass(
    frozen=True,
    slots=True,
)
class ValidatedRepairPlanProposal:
    """Mechanically validated repair proposal and derived coverage."""

    proposal: RepairPlanProposal

    repair_request: RepairRequestDocument

    current_plan: AutonomousPlanDocument

    appended_stage_ids: tuple[
        str,
        ...
    ]

    covered_requirement_ids: tuple[
        str,
        ...
    ]


def _require_clean_new_stage_runtime(
    stage: AutonomousPlanStage,
) -> None:
    if stage.status != "pending":
        raise RepairPlanProposalValidationError(
            f"{stage.stage_id} must begin "
            "with status=pending"
        )

    if stage.attempts != 0:
        raise RepairPlanProposalValidationError(
            f"{stage.stage_id} must begin "
            "with attempts=0"
        )

    if stage.max_attempts != DEFAULT_MAX_STAGE_ATTEMPTS:
        raise RepairPlanProposalValidationError(
            f"{stage.stage_id} must begin "
            f"with max_attempts={DEFAULT_MAX_STAGE_ATTEMPTS}"
        )

    if (
        stage.completed_stage_number
        is not None
    ):
        raise RepairPlanProposalValidationError(
            f"{stage.stage_id} must not set "
            "completed_stage_number"
        )

    if stage.last_summary is not None:
        raise RepairPlanProposalValidationError(
            f"{stage.stage_id} must not set "
            "last_summary"
        )


def validate_repair_plan_proposal(
    *,
    proposal: RepairPlanProposal,
    repair_request: RepairRequestDocument,
    current_plan: AutonomousPlanDocument,
) -> ValidatedRepairPlanProposal:
    """Validate one proposal without performing any persistence."""

    if proposal.task_id != repair_request.task_id:
        raise RepairPlanProposalContextError(
            "proposal task_id does not match "
            "repair request task_id"
        )

    if proposal.task_id != current_plan.task_id:
        raise RepairPlanProposalContextError(
            "proposal task_id does not match "
            "current PLAN task_id"
        )

    if (
        proposal.repair_request_id
        != repair_request.repair_request_id
    ):
        raise RepairPlanProposalContextError(
            "proposal repair_request_id does "
            "not match repair request"
        )

    if (
        proposal.base_plan_revision
        != current_plan.revision
    ):
        raise RepairPlanProposalContextError(
            "base_plan_revision does not match "
            "current PLAN revision"
        )

    if not all_plan_stages_completed(
        current_plan
    ):
        raise RepairPlanProposalValidationError(
            "repair PLAN may only extend a "
            "fully completed current PLAN"
        )

    proposed_plan = proposal.proposed_plan

    if (
        proposed_plan.objective
        != current_plan.objective
    ):
        raise RepairPlanProposalValidationError(
            "repair PLAN must preserve the "
            "authoritative PLAN objective"
        )

    current_count = len(
        current_plan.stages
    )

    proposed_count = len(
        proposed_plan.stages
    )

    if proposed_count <= current_count:
        raise RepairPlanProposalValidationError(
            "repair PLAN must append at least "
            "one supplemental repair stage"
        )

    historical = (
        proposed_plan.stages[
            :current_count
        ]
    )

    if historical != current_plan.stages:
        raise RepairPlanProposalValidationError(
            "repair PLAN must preserve every "
            "historical stage exactly"
        )

    new_stages = tuple(
        proposed_plan.stages[
            current_count:
        ]
    )

    blocker_ids = {
        blocker.requirement_id
        for blocker in (
            repair_request
            .blocking_requirements
        )
    }

    covered_ids: set[str] = set()

    for stage in new_stages:
        _require_clean_new_stage_runtime(
            stage
        )

        if not stage.repair_for:
            raise RepairPlanProposalValidationError(
                f"{stage.stage_id} must declare "
                "non-empty repair_for coverage"
            )

        unknown = sorted(
            set(
                stage.repair_for
            )
            - blocker_ids
        )

        if unknown:
            raise RepairPlanProposalValidationError(
                f"{stage.stage_id} repair_for "
                "references Requirements outside "
                "the repair request: "
                + ", ".join(
                    unknown
                )
            )

        covered_ids.update(
            stage.repair_for
        )

    missing = sorted(
        blocker_ids
        - covered_ids
    )

    if missing:
        raise RepairPlanProposalValidationError(
            "repair PLAN leaves blocking "
            "Requirements uncovered: "
            + ", ".join(
                missing
            )
        )

    return ValidatedRepairPlanProposal(
        proposal=proposal,
        repair_request=repair_request,
        current_plan=current_plan,
        appended_stage_ids=tuple(
            stage.stage_id
            for stage in new_stages
        ),
        covered_requirement_ids=tuple(
            sorted(
                covered_ids
            )
        ),
    )


def validate_repair_plan_proposal_runtime(
    *,
    repository_path: Path,
    task_directory: Path,
    proposal: RepairPlanProposal,
) -> ValidatedRepairPlanProposal:
    """Validate against the current PLAN and latest durable repair request."""

    current_plan = load_autonomous_plan(
        repository_path,
        expected_task_id=(
            proposal.task_id
        ),
    )

    repair_requests = (
        list_repair_requests(
            task_directory=(
                task_directory
            ),
            expected_task_id=(
                proposal.task_id
            ),
        )
    )

    if not repair_requests:
        raise RepairPlanProposalContextError(
            "repair PLAN proposal requires "
            "an existing repair request"
        )

    latest = repair_requests[
        -1
    ]

    if (
        proposal.repair_request_id
        != latest.repair_request_id
    ):
        raise RepairPlanProposalContextError(
            "repair PLAN proposal must reference "
            "the latest repair request"
        )

    return validate_repair_plan_proposal(
        proposal=proposal,
        repair_request=latest,
        current_plan=current_plan,
    )
