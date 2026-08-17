"""Model-facing semantic proposal contract for Development repair planning.

One supplemental repair PLAN now has two representations:

    RepairPlanSemanticProposal  (model-owned repair semantics, emitted as
                                 Claude ``structured_output`` against a
                                 provider-friendly schema)
        ->
    canonicalize_repair_plan_semantic_proposal
                                (Controller-owned mechanical compiler)
        ->
    RepairPlanProposal          (strict internal protocol, still validated
                                 by ``validate_repair_plan_proposal`` /
                                 ``validate_repair_plan_proposal_runtime``)

Ownership principle, mirroring MB-003 and MB-009:

    MODEL PLANS.
    CONTROLLER REPRESENTS.
    VALIDATOR CHECKS.

The model never authors mechanical protocol representation. The
provider-facing schema contains no ``schema_version`` echo, no
``repair_request_id`` / ``task_id`` / ``base_plan_revision`` identity
echo, no final ``stage_id`` minting, and no runtime authority fields
(``status``, ``attempts``, ``max_attempts``,
``completed_stage_number``, ``last_summary``): every one of those is
Controller-bound from the authoritative repair request, the
authoritative current PLAN, and the existing runtime policy.

Dependency semantics stay fully model-owned but representation-free: a
proposed stage may depend on an exact existing PLAN stage ID (the
Controller already supplied the full PLAN in the prompt) or on
``proposed-N``, the 1-based position of an earlier stage inside the
same proposal. The Controller deterministically maps both forms onto
final contiguous canonical stage IDs.

The canonicalizer never guesses semantic intent and never repairs one
proposal into another: every unknown, forward, self-referential
(cyclic), or capacity-violating dependency fails closed with a precise
actionable reason for the existing bounded protocol-correction
mechanism. Missing semantics are never synthesized.

This module does not weaken or replace
``validate_repair_plan_proposal``. The compiled proposal always passes
through that strict validator, so the validator remains able to catch
canonicalizer defects.
"""

from __future__ import annotations

import re
from typing import NoReturn

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
)

from long_agent_orchestrator.autonomous_plan import (
    DEFAULT_MAX_STAGE_ATTEMPTS,
    MAX_PLAN_STAGES,
    AutonomousPlanDocument,
    AutonomousPlanStage,
)
from long_agent_orchestrator.repair_plan_proposal import (
    RepairPlanDeltaProposal,
    RepairPlanProposal,
    RepairPlanProposalError,
    normalize_repair_plan_delta,
)
from long_agent_orchestrator.repair_request import (
    RepairRequestDocument,
)

_EXISTING_STAGE_DEPENDENCY_PATTERN = (
    re.compile(
        r"^stage-[0-9]{3}$"
    )
)

_PROPOSED_STAGE_DEPENDENCY_PATTERN = (
    re.compile(
        r"^proposed-([1-9][0-9]*)$"
    )
)


class RepairPlanSemanticProposalError(
    RepairPlanProposalError
):
    """Base error for the model-facing repair planning proposal."""


class RepairPlanSemanticProposalSchemaError(
    RepairPlanSemanticProposalError
):
    """Semantic proposal violates the provider-facing proposal schema."""


class RepairPlanSemanticProposalCanonicalizationError(
    RepairPlanSemanticProposalError
):
    """Semantic proposal is inconsistent with Controller-authoritative
    state or with its own dependency semantics.

    Every rejection is a precise actionable issue intended for the
    existing bounded protocol-correction mechanism. The canonicalizer
    never guesses an intended dependency and never repairs one semantic
    proposal into another.
    """


class RepairStageSemanticProposal(
    BaseModel
):
    """One model-owned supplemental repair stage, semantics only.

    ``dependencies`` entries may reference an exact existing PLAN stage
    ID (``stage-NNN``) or an earlier stage inside the same proposal by
    1-based position (``proposed-N``). Final canonical stage IDs,
    runtime state, and every mechanical identity are Controller-owned;
    unknown fields are rejected outright.
    """

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    title: str = Field(
        min_length=1,
    )

    objective: str = Field(
        min_length=1,
    )

    dependencies: tuple[
        str,
        ...,
    ] = ()

    acceptance_criteria: tuple[
        str,
        ...,
    ] = Field(
        min_length=1,
    )

    verification_commands: tuple[
        str,
        ...,
    ] = Field(
        min_length=1,
    )

    repair_for: tuple[
        str,
        ...,
    ] = Field(
        min_length=1,
    )

    @field_validator(
        "dependencies",
    )
    @classmethod
    def _dependency_references_well_formed(
        cls,
        value: tuple[
            str,
            ...,
        ],
    ) -> tuple[
        str,
        ...,
    ]:
        for reference in value:
            if (
                _EXISTING_STAGE_DEPENDENCY_PATTERN
                .fullmatch(
                    reference
                )
                is None
                and _PROPOSED_STAGE_DEPENDENCY_PATTERN
                .fullmatch(
                    reference
                )
                is None
            ):
                raise ValueError(
                    "dependency references must be an existing "
                    "PLAN stage ID (stage-NNN) or proposed-N "
                    "for an earlier proposed stage, got "
                    f"{reference!r}"
                )

        return value


class RepairPlanSemanticProposal(
    BaseModel
):
    """Model-owned supplemental repair planning judgment.

    Contains only the newly proposed repair stages in execution order.
    The orchestrator binds the authoritative repair request, task, and
    base PLAN revision, mints final contiguous stage IDs, translates
    dependencies, and initializes every runtime field.
    """

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    proposed_stages: tuple[
        RepairStageSemanticProposal,
        ...,
    ] = Field(
        min_length=1,
    )


def repair_plan_semantic_proposal_json_schema(
) -> dict[
    str,
    object,
]:
    """Return the provider-facing schema for the semantic proposal.

    This is the ONLY schema sent to the model for Development repair
    planning. It intentionally shares nothing with the strict internal
    repair-plan protocol: no ``schema_version`` echo, no identity echo,
    and no ``AutonomousPlanStage`` runtime surface.
    """

    return (
        RepairPlanSemanticProposal
        .model_json_schema()
    )


def parse_repair_plan_semantic_proposal(
    payload: object,
) -> RepairPlanSemanticProposal:
    """Strictly parse one model-authored semantic proposal."""

    try:
        return (
            RepairPlanSemanticProposal
            .model_validate(
                payload
            )
        )
    except ValidationError as exc:
        raise (
            RepairPlanSemanticProposalSchemaError(
                "semantic proposal schema violated: "
                + f"{exc}"
            )
        ) from exc


def _reject(
    reason: str,
) -> NoReturn:
    raise (
        RepairPlanSemanticProposalCanonicalizationError(
            "semantic proposal rejected: "
            + reason
        )
    )


def canonicalize_repair_plan_semantic_proposal(
    *,
    proposal: RepairPlanSemanticProposal,
    repair_request: RepairRequestDocument,
    current_plan: AutonomousPlanDocument,
) -> RepairPlanProposal:
    """Compile one semantic proposal into the strict internal protocol.

    Mechanical representation only: the authoritative
    ``repair_request_id``, ``task_id``, and ``base_plan_revision`` are
    bound from Controller-owned durable context; final contiguous stage
    IDs are minted after the current PLAN; proposal-local dependency
    references are translated deterministically; runtime fields are
    initialized from the existing policy. Fails closed on every
    unknown, forward, self-referential, or capacity-violating
    dependency. Never guesses intent, never invents missing semantics,
    and never repairs one proposal into another.
    """

    if (
        repair_request.task_id
        != current_plan.task_id
    ):
        _reject(
            "repair request task does not "
            "match authoritative PLAN"
        )

    existing_stage_ids = {
        stage.stage_id
        for stage in (
            current_plan
            .stages
        )
    }

    base_stage_count = len(
        current_plan.stages
    )

    canonical_id_by_position: dict[
        int,
        str,
    ] = {}

    appended_stages: list[
        AutonomousPlanStage
    ] = []

    for index, semantic in (
        enumerate(
            proposal
            .proposed_stages,
            start=1,
        )
    ):
        position = (
            base_stage_count
            + index
        )

        if position > MAX_PLAN_STAGES:
            _reject(
                "proposed stage "
                f"{index} exceeds the lifetime "
                f"PLAN capacity of "
                f"{MAX_PLAN_STAGES} stages"
            )

        canonical_id = (
            f"stage-"
            f"{position:03d}"
        )

        translated: list[
            str
        ] = []

        for reference in (
            semantic
            .dependencies
        ):
            proposed_match = (
                _PROPOSED_STAGE_DEPENDENCY_PATTERN
                .fullmatch(
                    reference
                )
            )

            if proposed_match is None:
                # The only other schema-legal form is an existing
                # canonical stage ID. A reference that is well-formed
                # but absent from the authoritative PLAN is an unknown
                # dependency: rejected, never guessed.
                if (
                    reference
                    not in existing_stage_ids
                ):
                    _reject(
                        f"proposed stage {index} "
                        f"dependency {reference!r} "
                        "does not reference an "
                        "existing PLAN stage"
                    )

                translated.append(
                    reference
                )

                continue

            target_position = int(
                proposed_match
                .group(
                    1
                )
            )

            # Only strictly earlier positions are legal. This one rule
            # rejects self-references, forward references, and every
            # proposal-local cycle by construction.
            if (
                target_position
                >= index
            ):
                _reject(
                    f"proposed stage {index} "
                    f"dependency {reference!r} "
                    "must reference an earlier "
                    "proposed stage"
                )

            translated.append(
                canonical_id_by_position[
                    target_position
                ]
            )

        canonical_id_by_position[
            index
        ] = canonical_id

        try:
            stage = (
                AutonomousPlanStage(
                    stage_id=(
                        canonical_id
                    ),
                    title=(
                        semantic
                        .title
                    ),
                    objective=(
                        semantic
                        .objective
                    ),
                    dependencies=(
                        translated
                    ),
                    acceptance_criteria=(
                        list(
                            semantic
                            .acceptance_criteria
                        )
                    ),
                    verification_commands=(
                        list(
                            semantic
                            .verification_commands
                        )
                    ),
                    repair_for=(
                        list(
                            semantic
                            .repair_for
                        )
                    ),
                    status="pending",
                    attempts=0,
                    max_attempts=(
                        DEFAULT_MAX_STAGE_ATTEMPTS
                    ),
                    completed_stage_number=(
                        None
                    ),
                    last_summary=None,
                )
            )
        except ValidationError as exc:
            _reject(
                f"proposed stage {index} "
                "violates the PLAN stage "
                f"contract: {exc}"
            )

        appended_stages.append(
            stage
        )

    # The delta representation is now purely Controller-authored: the
    # model never sees or fills it. Reusing the existing normalizer
    # keeps the compiled proposal byte-identical to the historical
    # Development-authored valid path.
    delta = (
        RepairPlanDeltaProposal(
            repair_request_id=(
                repair_request
                .repair_request_id
            ),
            task_id=(
                current_plan
                .task_id
            ),
            base_plan_revision=(
                current_plan
                .revision
            ),
            appended_stages=(
                tuple(
                    appended_stages
                )
            ),
        )
    )

    return normalize_repair_plan_delta(
        delta=delta,
        current_plan=(
            current_plan
        ),
    )
