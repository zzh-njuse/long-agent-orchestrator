"""Model-facing repair planning semantic proposal boundary.

MB-010 pins: the model owns repair planning semantics through a
provider-friendly proposal schema; the Controller binds authoritative
identity, mints canonical stage IDs, translates dependency semantics,
and initializes runtime fields through
``canonicalize_repair_plan_semantic_proposal``; the strict internal
``validate_repair_plan_proposal`` /
``validate_repair_plan_proposal_runtime`` stay authoritative.

The provider-facing schema must never again require the model to echo
``schema_version`` / ``repair_request_id`` / ``task_id`` /
``base_plan_revision``, mint final ``stage_id`` values, or author any
runtime authority (``status``, ``attempts``, ``max_attempts``,
``completed_stage_number``, ``last_summary``).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from long_agent_orchestrator.autonomous_plan import (
    DEFAULT_MAX_STAGE_ATTEMPTS,
    AutonomousPlanDocument,
    AutonomousPlanStage,
    load_autonomous_plan,
    save_autonomous_plan,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    save_autonomous_state,
)
from long_agent_orchestrator.repair_plan_application import (
    create_repair_plan_application_intent,
    reconcile_repair_plan_application,
    repair_plan_application_commit_path,
    repair_plan_application_intent_path,
    repair_plan_proposal_digest,
)
from long_agent_orchestrator.repair_plan_proposal import (
    RepairPlanDeltaProposal,
    RepairPlanProposal,
    RepairPlanProposalValidationError,
    normalize_repair_plan_delta,
    validate_repair_plan_proposal,
)
from long_agent_orchestrator.repair_plan_semantic_proposal import (
    RepairPlanSemanticProposalCanonicalizationError,
    RepairPlanSemanticProposalError,
    RepairPlanSemanticProposalSchemaError,
    canonicalize_repair_plan_semantic_proposal,
    parse_repair_plan_semantic_proposal,
    repair_plan_semantic_proposal_json_schema,
)
from long_agent_orchestrator.repair_request import (
    RepairRequestBlocker,
    RepairRequestDocument,
    repair_request_path,
)

_CREATED_AT = "2026-08-04T12:00:00+00:00"
_COMMITTED_AT = "2026-08-04T12:01:00+00:00"

_FORBIDDEN_MODEL_FACING_FIELDS = frozenset(
    {
        "schema_version",
        "repair_request_id",
        "task_id",
        "base_plan_revision",
        "stage_id",
        "status",
        "attempts",
        "max_attempts",
        "completed_stage_number",
        "last_summary",
        "revision",
        "objective_plan",
        "proposed_plan",
        "appended_stages",
    }
)


def _current_plan() -> AutonomousPlanDocument:
    return AutonomousPlanDocument(
        task_id="task-1",
        objective="Complete the task.",
        revision=1,
        stages=[
            AutonomousPlanStage(
                stage_id="stage-001",
                title="Initial implementation",
                objective=(
                    "Implement the initial task."
                ),
                acceptance_criteria=[
                    "Initial implementation works.",
                ],
                verification_commands=[
                    "pytest -q",
                ],
                status="completed",
                attempts=1,
                completed_stage_number=1,
                last_summary=(
                    "Initial stage completed."
                ),
            ),
        ],
    )


def _repair_request(
    *,
    request_id: str = "RRQ-000001",
    task_id: str = "task-1",
) -> RepairRequestDocument:
    return RepairRequestDocument(
        repair_request_id=request_id,
        task_id=task_id,
        repair_round=1,
        requirement_revision_id="REQREV-000001",
        source_project_snapshot_id="SNAP-000001",
        source_audit_cycle=1,
        source_audit_result=(
            "audit/cycle-001/audit-result.json"
        ),
        blocking_requirements=(
            RepairRequestBlocker(
                requirement_id="REQ-001",
                blocker_type="confirmed_gap",
                source="task_auditor",
                check_ids=("CHK-000001",),
                evidence_ids=("EVID-000001",),
            ),
        ),
    )


def _semantic_payload(
    **overrides: Any,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "proposed_stages": [
            {
                "title": "Repair requirement",
                "objective": (
                    "Repair the blocking requirement."
                ),
                "dependencies": [
                    "stage-001",
                ],
                "acceptance_criteria": [
                    "The blocking behavior is repaired.",
                ],
                "verification_commands": [
                    "pytest -q tests/test_repair.py",
                ],
                "repair_for": [
                    "REQ-001",
                ],
            },
        ],
    }
    payload.update(overrides)
    return payload


def _canonicalize(
    payload: object,
    *,
    repair_request: RepairRequestDocument | None = None,
    current_plan: AutonomousPlanDocument | None = None,
) -> RepairPlanProposal:
    return canonicalize_repair_plan_semantic_proposal(
        proposal=(
            parse_repair_plan_semantic_proposal(
                payload
            )
        ),
        repair_request=(
            repair_request
            or _repair_request()
        ),
        current_plan=(
            current_plan
            or _current_plan()
        ),
    )


def _legacy_equivalent_proposal(
    *,
    repair_request: RepairRequestDocument | None = None,
    current_plan: AutonomousPlanDocument | None = None,
) -> RepairPlanProposal:
    """The exact proposal the old Development-authored path produced."""

    request = (
        repair_request
        or _repair_request()
    )

    plan = (
        current_plan
        or _current_plan()
    )

    delta = RepairPlanDeltaProposal(
        repair_request_id=(
            request.repair_request_id
        ),
        task_id=plan.task_id,
        base_plan_revision=(
            plan.revision
        ),
        appended_stages=(
            AutonomousPlanStage(
                stage_id=(
                    f"stage-"
                    f"{len(plan.stages) + 1:03d}"
                ),
                title=(
                    "Repair requirement"
                ),
                objective=(
                    "Repair the blocking "
                    "requirement."
                ),
                dependencies=[
                    "stage-001",
                ],
                acceptance_criteria=[
                    "The blocking behavior "
                    "is repaired.",
                ],
                verification_commands=[
                    "pytest -q "
                    "tests/test_repair.py",
                ],
                repair_for=[
                    "REQ-001",
                ],
            ),
        ),
    )

    return normalize_repair_plan_delta(
        delta=delta,
        current_plan=plan,
    )


def _walk_schema_nodes(
    schema: object,
):
    yield schema

    if isinstance(schema, dict):
        for value in schema.values():
            yield from _walk_schema_nodes(
                value
            )
    elif isinstance(schema, list):
        for item in schema:
            yield from _walk_schema_nodes(
                item
            )


def _all_property_names(
    schema: object,
) -> set[str]:
    names: set[str] = set()

    for node in _walk_schema_nodes(
        schema
    ):
        if isinstance(node, dict):
            properties = node.get(
                "properties"
            )

            if isinstance(
                properties,
                dict,
            ):
                names.update(
                    properties
                    .keys()
                )

    return names


# ══════════════════════════════════════════════════════════════════
# 1-12. Provider-facing schema shape and exact snapshot pin
# ══════════════════════════════════════════════════════════════════


def test_schema_snapshot_is_pinned_exactly() -> None:
    """Any Pydantic regeneration drift must break loudly here."""

    assert (
        repair_plan_semantic_proposal_json_schema()
        == {
            "$defs": {
                "RepairStageSemanticProposal": {
                    "additionalProperties": False,
                    "description": (
                        "One model-owned supplemental repair stage, "
                        "semantics only.\n\n"
                        "``dependencies`` entries may reference an "
                        "exact existing PLAN stage\nID "
                        "(``stage-NNN``) or an earlier stage inside "
                        "the same proposal by\n1-based position "
                        "(``proposed-N``). Final canonical stage IDs,\n"
                        "runtime state, and every mechanical identity "
                        "are Controller-owned;\nunknown fields are "
                        "rejected outright."
                    ),
                    "properties": {
                        "title": {
                            "minLength": 1,
                            "title": "Title",
                            "type": "string",
                        },
                        "objective": {
                            "minLength": 1,
                            "title": "Objective",
                            "type": "string",
                        },
                        "dependencies": {
                            "default": [],
                            "items": {
                                "type": "string",
                            },
                            "title": (
                                "Dependencies"
                            ),
                            "type": "array",
                        },
                        "acceptance_criteria": {
                            "items": {
                                "type": "string",
                            },
                            "minItems": 1,
                            "title": (
                                "Acceptance Criteria"
                            ),
                            "type": "array",
                        },
                        "verification_commands": {
                            "items": {
                                "type": "string",
                            },
                            "minItems": 1,
                            "title": (
                                "Verification Commands"
                            ),
                            "type": "array",
                        },
                        "repair_for": {
                            "items": {
                                "type": "string",
                            },
                            "minItems": 1,
                            "title": "Repair For",
                            "type": "array",
                        },
                    },
                    "required": [
                        "title",
                        "objective",
                        "acceptance_criteria",
                        "verification_commands",
                        "repair_for",
                    ],
                    "title": (
                        "RepairStageSemanticProposal"
                    ),
                    "type": "object",
                }
            },
            "additionalProperties": False,
            "description": (
                "Model-owned supplemental repair planning "
                "judgment.\n\nContains only the newly proposed repair "
                "stages in execution order.\nThe orchestrator binds the "
                "authoritative repair request, task, and\nbase PLAN "
                "revision, mints final contiguous stage IDs, "
                "translates\ndependencies, and initializes every runtime "
                "field."
            ),
            "properties": {
                "proposed_stages": {
                    "items": {
                        "$ref": (
                            "#/$defs/"
                            "RepairStageSemanticProposal"
                        ),
                    },
                    "minItems": 1,
                    "title": "Proposed Stages",
                    "type": "array",
                }
            },
            "required": [
                "proposed_stages",
            ],
            "title": (
                "RepairPlanSemanticProposal"
            ),
            "type": "object",
        }
    )


def test_schema_excludes_every_controller_authority_field() -> None:
    """1-10: no identity echo, no stage_id, no runtime authority."""

    schema = (
        repair_plan_semantic_proposal_json_schema()
    )

    names = _all_property_names(
        schema
    )

    for forbidden in (
        _FORBIDDEN_MODEL_FACING_FIELDS
    ):
        assert (
            forbidden
            not in names
        ), forbidden

    # The only object surfaces are the proposal itself and one
    # semantic stage.
    assert names == {
        "proposed_stages",
        "title",
        "objective",
        "dependencies",
        "acceptance_criteria",
        "verification_commands",
        "repair_for",
    }


def test_schema_does_not_embed_autonomous_plan_stage() -> None:
    """11: no deep reuse of the internal runtime stage type."""

    schema = (
        repair_plan_semantic_proposal_json_schema()
    )

    encoded = json.dumps(
        schema
    )

    assert (
        "AutonomousPlanStage"
        not in encoded
    )

    assert (
        "AutonomousPlanDocument"
        not in encoded
    )

    defs = schema.get(
        "$defs"
    )

    assert isinstance(
        defs,
        dict,
    )

    assert set(
        defs.keys()
    ) == {
        "RepairStageSemanticProposal"
    }


def test_schema_has_no_null_unions_or_branch_coupling() -> None:
    """Plain strings/arrays/enums only; no representation branching."""

    schema = (
        repair_plan_semantic_proposal_json_schema()
    )

    for node in _walk_schema_nodes(
        schema
    ):
        if not isinstance(node, dict):
            continue

        assert (
            "anyOf" not in node
        ), node

        assert (
            "oneOf" not in node
        ), node

        assert (
            "const" not in node
        ), node

        assert (
            node.get("type")
            != "null"
        ), node


# ══════════════════════════════════════════════════════════════════
# 13-15, 42. Canonicalization equivalence and runtime authority
# ══════════════════════════════════════════════════════════════════


def test_canonicalization_matches_legacy_valid_path_exactly() -> None:
    """13: identical internal and durable repair semantics."""

    canonical = _canonicalize(
        _semantic_payload()
    )

    legacy = (
        _legacy_equivalent_proposal()
    )

    assert canonical == legacy

    assert (
        repair_plan_proposal_digest(
            canonical
        )
        == repair_plan_proposal_digest(
            legacy
        )
    )


def test_multiple_stages_receive_deterministic_contiguous_ids() -> None:
    """14: Controller mints the final contiguous stage IDs."""

    payload = _semantic_payload(
        proposed_stages=[
            {
                "title": "First repair",
                "objective": "Repair first.",
                "acceptance_criteria": [
                    "First repaired.",
                ],
                "verification_commands": [
                    "pytest -q a",
                ],
                "repair_for": [
                    "REQ-001",
                ],
            },
            {
                "title": "Second repair",
                "objective": "Repair second.",
                "dependencies": [
                    "proposed-1",
                ],
                "acceptance_criteria": [
                    "Second repaired.",
                ],
                "verification_commands": [
                    "pytest -q b",
                ],
                "repair_for": [
                    "REQ-001",
                ],
            },
            {
                "title": "Third repair",
                "objective": "Repair third.",
                "dependencies": [
                    "stage-001",
                    "proposed-2",
                ],
                "acceptance_criteria": [
                    "Third repaired.",
                ],
                "verification_commands": [
                    "pytest -q c",
                ],
                "repair_for": [
                    "REQ-001",
                ],
            },
        ],
    )

    proposal = _canonicalize(
        payload
    )

    appended = (
        proposal
        .proposed_plan
        .stages[1:]
    )

    assert [
        stage.stage_id
        for stage in appended
    ] == [
        "stage-002",
        "stage-003",
        "stage-004",
    ]

    assert (
        appended[1]
        .dependencies
        == [
            "stage-002",
        ]
    )

    assert (
        appended[2]
        .dependencies
        == [
            "stage-001",
            "stage-003",
        ]
    )

    # Deterministic: the same semantics canonicalize identically.
    assert (
        _canonicalize(payload)
        == proposal
    )


def test_runtime_fields_are_controller_filled_per_policy() -> None:
    """15, 42: exact current runtime initialization semantics."""

    proposal = _canonicalize(
        _semantic_payload()
    )

    stage = (
        proposal
        .proposed_plan
        .stages[1]
    )

    assert stage.status == "pending"

    assert stage.attempts == 0

    assert (
        stage.max_attempts
        == DEFAULT_MAX_STAGE_ATTEMPTS
    )

    assert (
        stage.completed_stage_number
        is None
    )

    assert (
        stage.last_summary
        is None
    )


# ══════════════════════════════════════════════════════════════════
# 16, 26. Model cannot author forbidden or missing semantics
# ══════════════════════════════════════════════════════════════════


@pytest.mark.parametrize(
    "field,value",
    [
        (
            "status",
            "completed",
        ),
        (
            "attempts",
            2,
        ),
        (
            "max_attempts",
            9,
        ),
        (
            "completed_stage_number",
            4,
        ),
        (
            "last_summary",
            "forged summary",
        ),
        (
            "stage_id",
            "stage-099",
        ),
        (
            "schema_version",
            1,
        ),
        (
            "repair_request_id",
            "RRQ-000001",
        ),
        (
            "task_id",
            "task-1",
        ),
        (
            "base_plan_revision",
            1,
        ),
    ],
)
def test_model_cannot_inject_authority_through_extra_keys(
    field: str,
    value: object,
) -> None:
    """16, 42: extra keys fail closed at the proposal boundary."""

    payload = _semantic_payload()

    payload[
        "proposed_stages"
    ][0][field] = value

    with pytest.raises(
        RepairPlanSemanticProposalSchemaError,
    ):
        parse_repair_plan_semantic_proposal(
            payload
        )


def test_missing_required_repair_semantics_is_rejected() -> None:
    """26: no acceptance criteria means no proposal."""

    payload = _semantic_payload()

    payload[
        "proposed_stages"
    ][0].pop(
        "acceptance_criteria"
    )

    with pytest.raises(
        RepairPlanSemanticProposalSchemaError,
        match=(
            "acceptance_criteria"
        ),
    ):
        parse_repair_plan_semantic_proposal(
            payload
        )


# ══════════════════════════════════════════════════════════════════
# 17-19. Authoritative identity binding
# ══════════════════════════════════════════════════════════════════


def test_authoritative_identity_is_controller_bound() -> None:
    """17-19: binding comes from durable context, never the model."""

    request = _repair_request(
        request_id="RRQ-000042",
    )

    plan = _current_plan()

    proposal = _canonicalize(
        _semantic_payload(),
        repair_request=(
            request
        ),
        current_plan=plan,
    )

    assert (
        proposal.repair_request_id
        == "RRQ-000042"
    )

    assert (
        proposal.task_id
        == plan.task_id
    )

    assert (
        proposal.base_plan_revision
        == plan.revision
    )

    assert (
        proposal
        .proposed_plan
        .task_id
        == plan.task_id
    )

    assert (
        proposal
        .proposed_plan
        .revision
        == plan.revision + 1
    )

    # The model output never carried any identity to echo.
    assert (
        "repair_request_id"
        not in json.dumps(
            _semantic_payload()
        )
    )


def test_task_mismatch_between_request_and_plan_fails_closed() -> None:
    with pytest.raises(
        RepairPlanSemanticProposalCanonicalizationError,
        match=(
            "repair request task "
            "does not match "
            "authoritative PLAN"
        ),
    ):
        _canonicalize(
            _semantic_payload(),
            repair_request=(
                _repair_request(
                    task_id="task-other",
                )
            ),
        )


# ══════════════════════════════════════════════════════════════════
# 20-24. Dependency semantics
# ══════════════════════════════════════════════════════════════════


def test_dependency_on_existing_plan_stage_works() -> None:
    """20: Controller-provided canonical IDs stay referencable."""

    proposal = _canonicalize(
        _semantic_payload()
    )

    assert (
        proposal
        .proposed_plan
        .stages[1]
        .dependencies
        == [
            "stage-001",
        ]
    )


def test_dependency_between_newly_proposed_stages_works() -> None:
    """21: proposal-local references translate deterministically."""

    payload = _semantic_payload(
        proposed_stages=[
            {
                "title": "First repair",
                "objective": "Repair first.",
                "acceptance_criteria": [
                    "First repaired.",
                ],
                "verification_commands": [
                    "pytest -q a",
                ],
                "repair_for": [
                    "REQ-001",
                ],
            },
            {
                "title": "Second repair",
                "objective": "Repair second.",
                "dependencies": [
                    "proposed-1",
                ],
                "acceptance_criteria": [
                    "Second repaired.",
                ],
                "verification_commands": [
                    "pytest -q b",
                ],
                "repair_for": [
                    "REQ-001",
                ],
            },
        ],
    )

    proposal = _canonicalize(
        payload
    )

    assert (
        proposal
        .proposed_plan
        .stages[2]
        .dependencies
        == [
            "stage-002",
        ]
    )


def test_unknown_dependency_is_rejected() -> None:
    """22: unknown references are never guessed to a nearest stage."""

    payload = _semantic_payload()

    payload[
        "proposed_stages"
    ][0]["dependencies"] = [
        "stage-001",
        "stage-777",
    ]

    with pytest.raises(
        RepairPlanSemanticProposalCanonicalizationError,
        match=(
            r"proposed stage 1 "
            r"dependency 'stage-777' does "
            r"not reference an existing "
            r"PLAN stage"
        ),
    ):
        _canonicalize(
            payload
        )


def test_dependency_colliding_with_new_id_is_unknown() -> None:
    """A well-formed but not-yet-existing ID is still unknown."""

    payload = _semantic_payload()

    payload[
        "proposed_stages"
    ][0]["dependencies"] = [
        "stage-002",
    ]

    with pytest.raises(
        RepairPlanSemanticProposalCanonicalizationError,
        match=(
            "does not reference "
            "an existing PLAN stage"
        ),
    ):
        _canonicalize(
            payload
        )


def test_illegal_forward_dependency_is_rejected() -> None:
    """23: PLAN policy allows only earlier stages."""

    payload = _semantic_payload(
        proposed_stages=[
            {
                "title": "First repair",
                "objective": "Repair first.",
                "dependencies": [
                    "proposed-2",
                ],
                "acceptance_criteria": [
                    "First repaired.",
                ],
                "verification_commands": [
                    "pytest -q a",
                ],
                "repair_for": [
                    "REQ-001",
                ],
            },
            {
                "title": "Second repair",
                "objective": "Repair second.",
                "acceptance_criteria": [
                    "Second repaired.",
                ],
                "verification_commands": [
                    "pytest -q b",
                ],
                "repair_for": [
                    "REQ-001",
                ],
            },
        ],
    )

    with pytest.raises(
        RepairPlanSemanticProposalCanonicalizationError,
        match=(
            r"proposed stage 1 "
            r"dependency 'proposed-2' "
            r"must reference an earlier "
            r"proposed stage"
        ),
    ):
        _canonicalize(
            payload
        )


def test_cyclic_dependency_is_rejected() -> None:
    """24: cycles are forward references; never reordered away."""

    payload = _semantic_payload(
        proposed_stages=[
            {
                "title": "First repair",
                "objective": "Repair first.",
                "dependencies": [
                    "proposed-2",
                ],
                "acceptance_criteria": [
                    "First repaired.",
                ],
                "verification_commands": [
                    "pytest -q a",
                ],
                "repair_for": [
                    "REQ-001",
                ],
            },
            {
                "title": "Second repair",
                "objective": "Repair second.",
                "dependencies": [
                    "proposed-1",
                ],
                "acceptance_criteria": [
                    "Second repaired.",
                ],
                "verification_commands": [
                    "pytest -q b",
                ],
                "repair_for": [
                    "REQ-001",
                ],
            },
        ],
    )

    with pytest.raises(
        RepairPlanSemanticProposalCanonicalizationError,
        match=(
            "must reference an "
            "earlier proposed stage"
        ),
    ):
        _canonicalize(
            payload
        )


def test_self_dependency_is_rejected() -> None:
    payload = _semantic_payload()

    payload[
        "proposed_stages"
    ][0]["dependencies"] = [
        "proposed-1",
    ]

    with pytest.raises(
        RepairPlanSemanticProposalCanonicalizationError,
        match=(
            "must reference an "
            "earlier proposed stage"
        ),
    ):
        _canonicalize(
            payload
        )


def test_malformed_dependency_reference_is_rejected() -> None:
    for reference in (
        "proposed-0",
        "proposed-01",
        "proposed-1x",
        "stages-001",
        "",
    ):
        payload = _semantic_payload()

        payload[
            "proposed_stages"
        ][0]["dependencies"] = [
            reference,
        ]

        with pytest.raises(
            RepairPlanSemanticProposalSchemaError,
            match=(
                "dependency references "
                "must be an existing "
                "PLAN stage ID"
            ),
        ):
            parse_repair_plan_semantic_proposal(
                payload
            )


# ══════════════════════════════════════════════════════════════════
# 25, 27-30. Semantics preserved, never invented
# ══════════════════════════════════════════════════════════════════


def test_invalid_repair_for_is_rejected_by_strict_validator() -> None:
    """25: non-blocker coverage fails the unchanged internal check."""

    payload = _semantic_payload()

    payload[
        "proposed_stages"
    ][0]["repair_for"] = [
        "REQ-404",
    ]

    proposal = _canonicalize(
        payload
    )

    with pytest.raises(
        RepairPlanProposalValidationError,
        match=(
            "references Requirements "
            "outside the repair request: "
            "REQ-404"
        ),
    ):
        validate_repair_plan_proposal(
            proposal=proposal,
            repair_request=(
                _repair_request()
            ),
            current_plan=(
                _current_plan()
            ),
        )


def test_semantics_survive_canonicalization_unchanged() -> None:
    """27-29: title, objective, criteria, commands are verbatim."""

    proposal = _canonicalize(
        _semantic_payload()
    )

    stage = (
        proposal
        .proposed_plan
        .stages[1]
    )

    assert (
        stage.title
        == "Repair requirement"
    )

    assert (
        stage.objective
        == "Repair the blocking "
        "requirement."
    )

    assert (
        stage.acceptance_criteria
        == [
            "The blocking behavior "
            "is repaired.",
        ]
    )

    assert (
        stage.verification_commands
        == [
            "pytest -q tests/test_repair.py",
        ]
    )

    assert (
        stage.repair_for
        == [
            "REQ-001",
        ]
    )


def test_canonicalizer_does_not_invent_missing_semantics() -> None:
    """30: no guessed dependencies, no synthesized criteria."""

    payload = _semantic_payload()

    payload[
        "proposed_stages"
    ][0].pop(
        "dependencies"
    )

    proposal = _canonicalize(
        payload
    )

    assert (
        proposal
        .proposed_plan
        .stages[1]
        .dependencies
        == []
    )

    # The authoritative objective is never taken from the model.
    assert (
        proposal
        .proposed_plan
        .objective
        == "Complete the task."
    )


def test_resulting_plan_passes_strict_document_validation() -> None:
    """31: the exact resulting PLAN revalidates against the document."""

    proposal = _canonicalize(
        _semantic_payload()
    )

    revalidated = (
        AutonomousPlanDocument
        .model_validate(
            proposal
            .proposed_plan
            .model_dump(
                mode="json"
            )
        )
    )

    assert (
        revalidated
        == proposal.proposed_plan
    )


# ══════════════════════════════════════════════════════════════════
# 32-35. Durable transaction compatibility
# ══════════════════════════════════════════════════════════════════


def _durable_setup(
    tmp_path: Path,
) -> tuple[
    Path,
    Path,
    AutonomousState,
    RepairPlanProposal,
]:
    repository_path = (
        tmp_path / "repo"
    )

    task_directory = (
        tmp_path / "task"
    )

    repository_path.mkdir()

    task_directory.mkdir()

    current = _current_plan()

    save_autonomous_plan(
        repository_path,
        current,
    )

    request = _repair_request()

    path = repair_request_path(
        task_directory,
        repair_request_id=(
            request.repair_request_id
        ),
    )

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    path.write_text(
        json.dumps(
            request.model_dump(
                mode="json"
            ),
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    state = AutonomousState(
        task_id="task-1",
        repository_path=str(
            repository_path
        ),
        task_description=(
            "Test repair planning."
        ),
        base_commit="deadbeef",
        status="paused",
        handoff_ready=False,
        last_stage_result=(
            "plan_exhausted"
        ),
        plan_required=True,
        plan_path=str(
            repository_path
            / "docs"
            / "agent"
            / "PLAN.json"
        ),
        plan_revision=(
            current.revision
        ),
        plan_stage_count=len(
            current.stages
        ),
        completed_plan_stages=len(
            current.stages
        ),
    )

    save_autonomous_state(
        state,
        task_directory,
    )

    proposal = _canonicalize(
        _semantic_payload()
    )

    return (
        repository_path,
        task_directory,
        state,
        proposal,
    )


def test_intent_and_commit_semantics_unchanged(
    tmp_path: Path,
) -> None:
    """32-33: canonicalized proposals persist identically."""

    (
        repository_path,
        task_directory,
        state,
        proposal,
    ) = _durable_setup(
        tmp_path
    )

    intent = (
        create_repair_plan_application_intent(
            repository_path=(
                repository_path
            ),
            task_directory=(
                task_directory
            ),
            proposal=proposal,
            created_at=_CREATED_AT,
        )
    )

    assert (
        intent.repair_request_id
        == "RRQ-000001"
    )

    assert (
        intent.proposal_digest
        == repair_plan_proposal_digest(
            proposal
        )
    )

    assert (
        intent.resulting_plan
        == proposal.proposed_plan
    )

    persisted_intent = json.loads(
        repair_plan_application_intent_path(
            task_directory,
            repair_request_id=(
                "RRQ-000001"
            ),
        )
        .read_text(
            encoding="utf-8"
        )
    )

    assert (
        persisted_intent[
            "proposal"
        ]
        == proposal.model_dump(
            mode="json"
        )
    )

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
                "RRQ-000001"
            ),
            expected_task_id=(
                "task-1"
            ),
            committed_at=_COMMITTED_AT,
        )
    )

    assert (
        application
        .transaction
        .committed
    )

    persisted_commit = json.loads(
        repair_plan_application_commit_path(
            task_directory,
            repair_request_id=(
                "RRQ-000001"
            ),
        )
        .read_text(
            encoding="utf-8"
        )
    )

    assert (
        persisted_commit[
            "repair_request_id"
        ]
        == "RRQ-000001"
    )

    assert (
        persisted_commit[
            "base_plan_revision"
        ]
        == 1
    )

    assert (
        persisted_commit[
            "resulting_plan_revision"
        ]
        == 2
    )

    assert (
        persisted_commit[
            "proposal_digest"
        ]
        == repair_plan_proposal_digest(
            proposal
        )
    )

    # The durable digest equals the legacy Development-authored path.
    assert (
        persisted_commit[
            "proposal_digest"
        ]
        == repair_plan_proposal_digest(
            _legacy_equivalent_proposal()
        )
    )


def test_replay_and_reconciliation_behaviour_remains(
    tmp_path: Path,
) -> None:
    """34-35: idempotent replay converges without re-planning."""

    (
        repository_path,
        task_directory,
        state,
        proposal,
    ) = _durable_setup(
        tmp_path
    )

    create_repair_plan_application_intent(
        repository_path=(
            repository_path
        ),
        task_directory=(
            task_directory
        ),
        proposal=proposal,
        created_at=_CREATED_AT,
    )

    first = (
        reconcile_repair_plan_application(
            repository_path=(
                repository_path
            ),
            task_directory=(
                task_directory
            ),
            state=state,
            repair_request_id=(
                "RRQ-000001"
            ),
            expected_task_id=(
                "task-1"
            ),
            committed_at=_COMMITTED_AT,
        )
    )

    assert first.plan_applied

    assert first.commit_created

    assert (
        load_autonomous_plan(
            repository_path,
            expected_task_id=(
                "task-1"
            ),
        )
        == proposal.proposed_plan
    )

    replay = (
        reconcile_repair_plan_application(
            repository_path=(
                repository_path
            ),
            task_directory=(
                task_directory
            ),
            state=state,
            repair_request_id=(
                "RRQ-000001"
            ),
            expected_task_id=(
                "task-1"
            ),
            committed_at=_COMMITTED_AT,
        )
    )

    assert (
        replay
        .transaction
        .committed
    )

    assert replay.plan_reused

    assert replay.state_reused

    assert (
        not replay
        .commit_created
    )


# ══════════════════════════════════════════════════════════════════
# 38. Precise, distinguishable correction feedback
# ══════════════════════════════════════════════════════════════════


def test_failure_levels_are_distinguishable_and_precise() -> None:
    """38: schema, canonicalization, and internal validation stay
    distinct error families with actionable text."""

    assert issubclass(
        RepairPlanSemanticProposalError,
        ValueError,
    )

    assert not issubclass(
        RepairPlanSemanticProposalSchemaError,
        RepairPlanSemanticProposalCanonicalizationError,
    )

    assert not issubclass(
        RepairPlanSemanticProposalCanonicalizationError,
        RepairPlanSemanticProposalSchemaError,
    )

    bad_reference = _semantic_payload()

    bad_reference[
        "proposed_stages"
    ][0]["dependencies"] = [
        "stage-777",
    ]

    with pytest.raises(
        RepairPlanSemanticProposalCanonicalizationError,
    ) as rejection:
        _canonicalize(
            bad_reference
        )

    message = str(
        rejection.value
    )

    assert (
        "proposed stage 1"
        in message
    )

    assert (
        "'stage-777'"
        in message
    )

    assert (
        "does not reference an "
        "existing PLAN stage"
        in message
    )
