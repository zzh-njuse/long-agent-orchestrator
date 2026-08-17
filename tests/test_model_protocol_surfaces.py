"""Provider-facing schema pins for the structured model protocol surfaces.

Covers the audit's schema_version echo cleanup (MB-006 / MB-007 /
MB-008 / MB-009): the provider-facing schemas omit Controller-known
constant echoes, the strict internal Pydantic protocols keep their
exact-match schema_version validators with Controller defaults, and no
mechanical null/anyOf/oneOf/const branch discipline was introduced
merely to remove the echo.
"""

from __future__ import annotations

from typing import Any, cast

from long_agent_orchestrator.audit_plan import (
    SCHEMA_VERSION as AUDIT_PLAN_SCHEMA_VERSION,
)
from long_agent_orchestrator.audit_plan import (
    AuditPlanDocument,
    CandidateAuditPlan,
    candidate_audit_plan_json_schema,
)
from long_agent_orchestrator.audit_result_canonicalization import (
    SEMANTIC_SCHEMA_VERSION,
    SemanticVerdictProposal,
    semantic_verdict_proposal_json_schema,
)
from long_agent_orchestrator.phase_b_protocol import (
    CandidatePhaseBTurn,
    candidate_phase_b_turn_json_schema,
)
from long_agent_orchestrator.plan_revision import (
    CurrentStagePlanRevisionCandidate,
    current_stage_plan_revision_candidate_json_schema,
)


def _properties(
    schema: dict[str, object],
) -> dict[str, Any]:
    properties = schema.get(
        "properties"
    )

    assert isinstance(
        properties,
        dict,
    )

    return cast(
        dict[str, Any],
        properties,
    )


def test_mb006_provider_schema_omits_schema_version() -> None:
    schema = (
        candidate_audit_plan_json_schema()
    )

    properties = _properties(
        schema
    )

    assert set(properties) == {
        "requirements",
    }
    assert (
        "schema_version"
        not in schema.get(
            "required",
            [],
        )
    )
    assert (
        schema[
            "additionalProperties"
        ]
        is False
    )


def test_mb006_internal_default_refills_schema_version() -> None:
    candidate = (
        CandidateAuditPlan
        .model_validate(
            {}
        )
    )

    assert (
        candidate.schema_version
        == AUDIT_PLAN_SCHEMA_VERSION
    )

    persisted_schema = (
        AuditPlanDocument
        .model_json_schema()
    )

    persisted_properties = (
        _properties(
            cast(
                dict[str, object],
                persisted_schema,
            )
        )
    )

    # The internal persisted protocol keeps its schema_version field
    # and validator unchanged.
    assert (
        "schema_version"
        in persisted_properties
    )


def test_mb007_provider_schema_omits_schema_version() -> None:
    schema = (
        candidate_phase_b_turn_json_schema()
    )

    properties = _properties(
        schema
    )

    assert (
        "schema_version"
        not in properties
    )
    assert (
        "schema_version"
        not in schema.get(
            "required",
            [],
        )
    )


def test_mb007_internal_default_refills_schema_version() -> None:
    turn = (
        CandidatePhaseBTurn
        .model_validate(
            {
                "phase_complete": (
                    True
                ),
            }
        )
    )

    assert turn.schema_version == 1


def test_mb008_provider_schema_omits_schema_version() -> None:
    schema = (
        semantic_verdict_proposal_json_schema()
    )

    properties = _properties(
        schema
    )

    assert set(properties) == {
        "requirements",
    }
    assert (
        "schema_version"
        not in schema.get(
            "required",
            [],
        )
    )
    assert (
        schema[
            "additionalProperties"
        ]
        is False
    )


def test_mb008_internal_default_refills_schema_version() -> None:
    proposal = (
        SemanticVerdictProposal
        .model_validate(
            {}
        )
    )

    assert (
        proposal.schema_version
        == SEMANTIC_SCHEMA_VERSION
    )


def test_mb009_provider_schema_never_had_schema_version() -> None:
    schema = (
        current_stage_plan_revision_candidate_json_schema()
    )

    properties = _properties(
        schema
    )

    assert set(properties) == {
        "summary",
        "rationale",
        "title",
        "objective",
        "acceptance_criteria",
        "verification_commands",
        "continuation_slices",
    }
    assert (
        "schema_version"
        not in properties
    )


def test_mb009_candidate_stays_semantics_only() -> None:
    candidate = (
        CurrentStagePlanRevisionCandidate
        .model_validate(
            {
                "summary": "Broaden the step.",
                "rationale": (
                    "The step was too narrow."
                ),
                "title": "Implement the work",
                "objective": (
                    "Complete the feature."
                ),
                "acceptance_criteria": [
                    "Tests pass."
                ],
                "verification_commands": [
                    "uv run pytest"
                ],
            }
        )
    )

    dumped = (
        candidate.model_dump()
    )

    assert (
        "schema_version"
        not in dumped
    )
    assert (
        "request_id"
        not in dumped
    )
    assert (
        "base_revision"
        not in dumped
    )


def test_no_mechanical_null_or_const_branches_introduced() -> None:
    for schema in (
        candidate_audit_plan_json_schema(),
        candidate_phase_b_turn_json_schema(),
        semantic_verdict_proposal_json_schema(),
        current_stage_plan_revision_candidate_json_schema(),
    ):
        assert (
            "anyOf" not in schema
        )
        assert (
            "oneOf" not in schema
        )

        for (
            _name,
            field_schema,
        ) in (
            _properties(
                schema
            ).items()
        ):
            assert isinstance(
                field_schema,
                dict,
            )
            assert (
                "const"
                not in field_schema
            )
            # No required-nullable mechanical fields exist at the
            # provider boundary.
            assert (
                field_schema.get(
                    "type"
                )
                != "null"
            )


def test_semantic_reference_selection_remains_model_owned() -> None:
    # MB-007: selecting existing Controller-provided CHK/EVID/EXEC
    # identities is semantic and stays available to the model.
    phase_b = (
        candidate_phase_b_turn_json_schema()
    )

    definitions = phase_b[
        "$defs"
    ]
    assert isinstance(
        definitions,
        dict,
    )

    proposal = definitions[
        "CandidateCheckResultProposal"
    ]
    assert isinstance(
        proposal,
        dict,
    )

    proposal_properties = (
        _properties(
            cast(
                dict[str, object],
                proposal,
            )
        )
    )

    assert (
        "check_id"
        in proposal_properties
    )
    assert (
        "evidence_ids"
        in proposal_properties
    )
    assert (
        "execution_id"
        in proposal_properties
    )
