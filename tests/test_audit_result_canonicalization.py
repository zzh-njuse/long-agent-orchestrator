"""Final Audit Result semantic-proposal canonicalization regression tests.

Covers the real failure classes observed before cycle-009 completed:

- invented descriptive clause identifiers reaching clause_coverage;
- mechanical declaration mistakes (coverage/exclusion Evidence not declared);
- cross-Requirement, unknown, stale, or non-supporting Evidence selections;
- exclusion bookkeeping;
- deterministic ordering;
- derived Check/challenge/precondition identity;
- multi-clause Requirements;
- the REQ-QUALITY-003 shape;
- Round 1 follow-ups: Check derivation from selected Evidence,
  challenge-derived precondition traces, per-Requirement Evidence
  revalidation.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import cast

import pytest

from long_agent_orchestrator.audit_result import (
    AuditResultValidationError,
    CandidateAuditResult,
    validate_candidate_audit_result,
)
from long_agent_orchestrator.audit_result_canonicalization import (
    AuditResultCanonicalizationError,
    SemanticVerdictProposalSchemaError,
    canonicalize_final_verdict,
    parse_semantic_verdict_proposal,
)
from long_agent_orchestrator.phase_b_audit_context import (
    PhaseBAuditContext,
)
from long_agent_orchestrator.requirement_contract_runtime import (
    ParsedRequirement,
)

_REVISION = "REQREV-000001"

_SNAPSHOT = "SNAP-000001"

_CYCLE = 1


def _requirement(
    requirement_id: str = "REQ-001",
    *,
    verification: str = "auto",
    clause_refs: tuple[
        str,
        ...
    ] = ("REQ",),
) -> ParsedRequirement:
    return cast(
        ParsedRequirement,
        SimpleNamespace(
            requirement_id=(
                requirement_id
            ),
            required=True,
            verification=(
                verification
            ),
            clause_refs=(
                clause_refs
            ),
        ),
    )


def _evidence(
    evidence_id: str,
    *,
    result: str = "supports",
    requirement_id: str = "REQ-001",
    producer: str = "task_auditor",
    requirement_revision_id: str = _REVISION,
    project_snapshot_id: str = _SNAPSHOT,
    audit_cycle: int = _CYCLE,
) -> object:
    return SimpleNamespace(
        evidence_id=(
            evidence_id
        ),
        requirement_id=(
            requirement_id
        ),
        requirement_revision_id=(
            requirement_revision_id
        ),
        project_snapshot_id=(
            project_snapshot_id
        ),
        audit_cycle=(
            audit_cycle
        ),
        producer=producer,
        result=result,
    )


def _check(
    check_id: str,
    *,
    role: str = "normal",
    evidence_ids: tuple[
        str,
        ...
    ] = (),
    applies_preconditions: tuple[
        str,
        ...
    ] = (),
    requirement_id: str = "REQ-001",
    disposition: str = "executed",
) -> object:
    return SimpleNamespace(
        check_id=(
            check_id
        ),
        requirement_id=(
            requirement_id
        ),
        disposition=(
            disposition
        ),
        evidence_ids=(
            evidence_ids
        ),
        check_spec=(
            SimpleNamespace(
                role=role,
                applies_preconditions=(
                    applies_preconditions
                ),
            )
        ),
    )


def _context(
    *,
    evidence: tuple[
        object,
        ...
    ] = (),
    checks: tuple[
        object,
        ...
    ] = (),
) -> PhaseBAuditContext:
    """Fake context accepted by both Canonicalizer and strict validator."""

    snapshot = SimpleNamespace(
        model_dump=(
            lambda **_: {
                "schema_version": 1,
                "project_snapshot_id": (
                    _SNAPSHOT
                ),
                "fingerprint": (
                    "sha256:"
                    + "a" * 64
                ),
                "files": [],
            }
        )
    )

    plan = SimpleNamespace(
        model_dump=(
            lambda **_: {
                "schema_version": 1,
                "task_id": "task-1",
                "audit_cycle": (
                    _CYCLE
                ),
            }
        )
    )

    check_ids = tuple(
        cast(
            str,
            check.check_id,
        )
        for check in checks
    )

    return cast(
        PhaseBAuditContext,
        SimpleNamespace(
            task_id="task-1",
            audit_context=(
                SimpleNamespace(
                    audit_cycle=(
                        _CYCLE
                    ),
                    requirement_revision_id=(
                        _REVISION
                    ),
                    project_snapshot_id=(
                        _SNAPSHOT
                    ),
                )
            ),
            frozen_requirements=(
                SimpleNamespace(
                    source_path=(
                        "requirements.md"
                    ),
                    source_role=(
                        "requirement_contract"
                    ),
                    markdown=(
                        "# Authoritative Requirements\n"
                    ),
                ),
            ),
            project_snapshot=(
                snapshot
            ),
            audit_plan=plan,
            evidence=evidence,
            check_results=(
                checks
            ),
            all_check_ids=(
                check_ids
            ),
            finalized_check_ids=(
                check_ids
            ),
        ),
    )


def _support(
    clause_id: str,
    evidence_ids: tuple[
        str,
        ...
    ],
) -> dict[str, object]:
    return {
        "clause_id": (
            clause_id
        ),
        "evidence_ids": (
            list(
                evidence_ids
            )
        ),
    }


def _exclusion(
    evidence_id: str,
    *,
    support: tuple[
        str,
        ...
    ],
    reason_code: str = (
        "verification_error"
    ),
) -> dict[str, object]:
    return {
        "evidence_id": (
            evidence_id
        ),
        "reason_code": (
            reason_code
        ),
        "reason": (
            "A later independent observation "
            "demonstrates the verification "
            "procedure was invalid."
        ),
        "supporting_evidence_ids": (
            list(
                support
            )
        ),
    }


def _proposal(
    *,
    verdict: str = "verified",
    requirement_id: str = "REQ-001",
    verdict_evidence_ids: tuple[
        str,
        ...
    ] = (),
    clause_support: tuple[
        dict[
            str,
            object,
        ],
        ...
    ] = (),
    verification_constraints: dict[
        str,
        object,
    ] | None = None,
    exclusions: tuple[
        dict[
            str,
            object,
        ],
        ...
    ] = (),
    uncertainties: tuple[
        str,
        ...
    ] = (),
) -> dict[str, object]:
    return {
        "schema_version": 1,
        "requirements": {
            requirement_id: {
                "automated_verdict": (
                    verdict
                ),
                "verdict_evidence_ids": (
                    list(
                        verdict_evidence_ids
                    )
                ),
                "clause_support": (
                    list(
                        clause_support
                    )
                ),
                "verification_constraints": (
                    {}
                    if (
                        verification_constraints
                        is None
                    )
                    else (
                        verification_constraints
                    )
                ),
                "evidence_exclusions": (
                    list(
                        exclusions
                    )
                ),
                "material_uncertainties": (
                    list(
                        uncertainties
                    )
                ),
                "rationale": (
                    "Current independent evidence "
                    "covers the Requirement."
                ),
            }
        },
    }


def _canonicalize(
    payload: dict[
        str,
        object,
    ],
    *,
    context: (
        PhaseBAuditContext
        | None
    ) = None,
    requirements: dict[
        str,
        ParsedRequirement,
    ] | None = None,
) -> CandidateAuditResult:
    if context is None:
        context = _context()

    if requirements is None:
        requirements = {
            "REQ-001": (
                _requirement()
            ),
        }

    return (
        canonicalize_final_verdict(
            context=(
                context
            ),
            requirements=(
                requirements
            ),
            proposal=(
                parse_semantic_verdict_proposal(
                    payload
                )
            ),
        )
    )


def _canonicalize_valid(
    payload: dict[
        str,
        object,
    ],
    *,
    context: (
        PhaseBAuditContext
        | None
    ) = None,
    requirements: dict[
        str,
        ParsedRequirement,
    ] | None = None,
):
    if context is None:
        context = _context()

    if requirements is None:
        requirements = {
            "REQ-001": (
                _requirement()
            ),
        }

    candidate = (
        canonicalize_final_verdict(
            context=(
                context
            ),
            requirements=(
                requirements
            ),
            proposal=(
                parse_semantic_verdict_proposal(
                    payload
                )
            ),
        )
    )

    return (
        validate_candidate_audit_result(
            context=(
                context
            ),
            requirements=(
                requirements
            ),
            candidate=(
                candidate
            ),
        )
    )


# ---------------------------------------------------------------
# 1. Invented descriptive clause
# ---------------------------------------------------------------


def test_invented_descriptive_clause_rejected_at_schema(
) -> None:
    payload = _proposal(
        clause_support=(
            _support(
                "three_presets_offered",
                (
                    "EVID-000001",
                ),
            ),
        ),
    )

    with pytest.raises(
        SemanticVerdictProposalSchemaError,
    ):
        parse_semantic_verdict_proposal(
            payload
        )


def test_non_authoritative_clause_rejected_fail_closed(
) -> None:
    """A schema-valid but non-authoritative clause never reaches coverage."""

    context = _context(
        evidence=(
            _evidence(
                "EVID-000001"
            ),
        ),
        checks=(
            _check(
                "CHK-000001",
                evidence_ids=(
                    "EVID-000001",
                ),
            ),
            _check(
                "CHK-000002",
                role="challenge",
                evidence_ids=(
                    "EVID-000001",
                ),
            ),
        ),
    )

    payload = _proposal(
        clause_support=(
            _support(
                "ACC-9",
                (
                    "EVID-000001",
                ),
            ),
        ),
    )

    with pytest.raises(
        AuditResultCanonicalizationError,
        match=(
            "unknown_clause_support"
        ),
    ) as excinfo:
        _canonicalize(
            payload,
            context=(
                context
            ),
        )

    issue_types = tuple(
        issue.type
        for issue in (
            excinfo
            .value
            .issues
        )
    )

    assert (
        "unknown_clause_support"
        in issue_types
    )

    # FAIL CLOSED: no auto-completion of the authoritative REQ coverage
    # and no descriptive key in any compiled clause map.
    assert (
        "missing_clause_coverage"
        in issue_types
    )


def test_precondition_clause_is_not_a_cover_clause(
) -> None:
    """A PRE clause can never pose as positive clause coverage.

    The coarse covers grammar rejects it at the schema layer already; the
    authoritative closed set (shared with the validator through
    ``_authoritative_clause_sets``) then rejects any grammar-valid but
    non-authoritative clause during canonicalization.
    """

    payload = _proposal(
        clause_support=(
            _support(
                "REQ",
                (
                    "EVID-000001",
                ),
            ),
            _support(
                "PRE-1",
                (
                    "EVID-000001",
                ),
            ),
        ),
    )

    with pytest.raises(
        SemanticVerdictProposalSchemaError,
    ):
        parse_semantic_verdict_proposal(
            payload
        )


# ---------------------------------------------------------------
# 2. Current all-REQ happy path
# ---------------------------------------------------------------


def test_all_req_happy_path_canonicalizes_and_passes_validator(
) -> None:
    context = _context(
        evidence=(
            _evidence(
                "EVID-000001"
            ),
            _evidence(
                "EVID-000002"
            ),
        ),
        checks=(
            _check(
                "CHK-000001",
                evidence_ids=(
                    "EVID-000001",
                ),
            ),
            _check(
                "CHK-000002",
                role="challenge",
                evidence_ids=(
                    "EVID-000002",
                ),
            ),
        ),
    )

    candidate = _canonicalize(
        _proposal(
            clause_support=(
                _support(
                    "REQ",
                    (
                        "EVID-000001",
                        "EVID-000002",
                    ),
                ),
            ),
        ),
        context=(
            context
        ),
    )

    compiled = (
        candidate
        .requirements[
            "REQ-001"
        ]
    )

    assert (
        compiled
        .clause_coverage
        == {
            "REQ": (
                "EVID-000001",
                "EVID-000002",
            ),
        }
    )

    assert (
        compiled
        .evidence_ids
        == (
            "EVID-000001",
            "EVID-000002",
        )
    )

    assert (
        compiled
        .check_ids
        == (
            "CHK-000001",
            "CHK-000002",
        )
    )

    assert (
        compiled
        .challenge_check_ids
        == (
            "CHK-000002",
        )
    )

    document = (
        validate_candidate_audit_result(
            context=(
                context
            ),
            requirements={
                "REQ-001": (
                    _requirement()
                ),
            },
            candidate=(
                candidate
            ),
        )
    )

    assert (
        document
        .requirements[
            "REQ-001"
        ]
        .automated_verdict
        == "verified"
    )


# ---------------------------------------------------------------
# 3-10. Invalid Evidence selections fail closed
# ---------------------------------------------------------------


def _verified_context(
    *,
    evidence_result: str,
) -> PhaseBAuditContext:
    return _context(
        evidence=(
            _evidence(
                "EVID-000001"
            ),
            _evidence(
                "EVID-000002",
                result=(
                    evidence_result
                ),
            ),
        ),
        checks=(
            _check(
                "CHK-000001",
                evidence_ids=(
                    "EVID-000001",
                ),
            ),
            _check(
                "CHK-000002",
                role="challenge",
                evidence_ids=(
                    "EVID-000001",
                ),
            ),
        ),
    )


def test_cross_requirement_evidence_rejected(
) -> None:
    context = _context(
        evidence=(
            _evidence(
                "EVID-000001"
            ),
            _evidence(
                "EVID-000002",
                requirement_id=(
                    "REQ-OTHER"
                ),
            ),
        ),
        checks=(
            _check(
                "CHK-000001",
                evidence_ids=(
                    "EVID-000001",
                ),
            ),
        ),
    )

    with pytest.raises(
        AuditResultCanonicalizationError,
        match=(
            "evidence_requirement_mismatch"
        ),
    ):
        _canonicalize(
            _proposal(
                clause_support=(
                    _support(
                        "REQ",
                        (
                            "EVID-000002",
                        ),
                    ),
                ),
            ),
            context=(
                context
            ),
        )


def test_unknown_evidence_rejected(
) -> None:
    context = _verified_context(
        evidence_result=(
            "supports"
        ),
    )

    with pytest.raises(
        AuditResultCanonicalizationError,
        match=(
            "unknown_evidence_reference"
        ),
    ):
        _canonicalize(
            _proposal(
                clause_support=(
                    _support(
                        "REQ",
                        (
                            "EVID-999999",
                        ),
                    ),
                ),
            ),
            context=(
                context
            ),
        )


@pytest.mark.parametrize(
    "result",
    [
        "inconclusive",
        "contradicts",
        "execution_error",
    ],
)
def test_non_supporting_evidence_cannot_be_positive_support(
    result: str,
) -> None:
    context = _verified_context(
        evidence_result=(
            result
        ),
    )

    with pytest.raises(
        AuditResultCanonicalizationError,
        match=(
            "non_supporting_clause_evidence"
        ),
    ):
        _canonicalize(
            _proposal(
                clause_support=(
                    _support(
                        "REQ",
                        (
                            "EVID-000002",
                        ),
                    ),
                ),
            ),
            context=(
                context
            ),
        )


@pytest.mark.parametrize(
    "field_name",
    [
        "requirement_revision_id",
        "project_snapshot_id",
    ],
)
def test_identity_mismatched_evidence_rejected(
    field_name: str,
) -> None:
    stale = _evidence(
        "EVID-000002",
    )

    setattr(
        stale,
        field_name,
        (
            "REQREV-000002"
            if (
                field_name
                == "requirement_revision_id"
            )
            else (
                "SNAP-000002"
            )
        ),
    )

    context = _context(
        evidence=(
            _evidence(
                "EVID-000001"
            ),
            stale,
        ),
        checks=(
            _check(
                "CHK-000001",
                evidence_ids=(
                    "EVID-000001",
                ),
            ),
        ),
    )

    with pytest.raises(
        AuditResultCanonicalizationError,
        match=(
            "stale_evidence_reference"
        ),
    ):
        _canonicalize(
            _proposal(
                clause_support=(
                    _support(
                        "REQ",
                        (
                            "EVID-000002",
                        ),
                    ),
                ),
            ),
            context=(
                context
            ),
        )


def test_audit_cycle_mismatched_evidence_rejected(
) -> None:
    context = _context(
        evidence=(
            _evidence(
                "EVID-000001"
            ),
            _evidence(
                "EVID-000002",
                audit_cycle=2,
            ),
        ),
        checks=(
            _check(
                "CHK-000001",
                evidence_ids=(
                    "EVID-000001",
                ),
            ),
        ),
    )

    with pytest.raises(
        AuditResultCanonicalizationError,
        match=(
            "stale_evidence_reference"
        ),
    ):
        _canonicalize(
            _proposal(
                clause_support=(
                    _support(
                        "REQ",
                        (
                            "EVID-000002",
                        ),
                    ),
                ),
            ),
            context=(
                context
            ),
        )


# ---------------------------------------------------------------
# 11-13. Exclusions
# ---------------------------------------------------------------


def test_exclusion_declares_target_and_support_mechanically(
) -> None:
    """Controller owns the declaration bookkeeping the model previously mistyped."""

    context = _context(
        evidence=(
            _evidence(
                "EVID-000001"
            ),
            _evidence(
                "EVID-000002"
            ),
            _evidence(
                "EVID-000003",
                result=(
                    "contradicts"
                ),
            ),
            _evidence(
                "EVID-000004"
            ),
        ),
        checks=(
            _check(
                "CHK-000001",
                evidence_ids=(
                    "EVID-000001",
                ),
            ),
            _check(
                "CHK-000002",
                role="challenge",
                evidence_ids=(
                    "EVID-000002",
                ),
            ),
        ),
    )

    payload = _proposal(
        clause_support=(
            _support(
                "REQ",
                (
                    "EVID-000001",
                ),
            ),
        ),
        exclusions=(
            _exclusion(
                "EVID-000003",
                support=(
                    "EVID-000004",
                ),
            ),
        ),
    )

    document = _canonicalize_valid(
        payload,
        context=(
            context
        ),
    )

    compiled = (
        document
        .requirements[
            "REQ-001"
        ]
    )

    # Exclusion target and support are declared without any model effort.
    assert (
        "EVID-000003"
        in (
            compiled
            .evidence_ids
        )
    )

    assert (
        "EVID-000004"
        in (
            compiled
            .evidence_ids
        )
    )

    # The excluded contradiction never becomes positive clause support.
    assert (
        "EVID-000003"
        not in (
            compiled
            .clause_coverage[
                "REQ"
            ]
        )
    )

    assert (
        compiled
        .excluded_evidence[
            0
        ]
        .evidence_id
        == "EVID-000003"
    )

    assert (
        compiled
        .automated_verdict
        == "verified"
    )


def test_non_contradicting_exclusion_target_rejected(
) -> None:
    context = _context(
        evidence=(
            _evidence(
                "EVID-000001"
            ),
            _evidence(
                "EVID-000002",
                result=(
                    "inconclusive"
                ),
            ),
        ),
        checks=(
            _check(
                "CHK-000001",
                evidence_ids=(
                    "EVID-000001",
                ),
            ),
        ),
    )

    with pytest.raises(
        AuditResultCanonicalizationError,
        match=(
            "invalid_evidence_exclusion"
        ),
    ):
        _canonicalize(
            _proposal(
                clause_support=(
                    _support(
                        "REQ",
                        (
                            "EVID-000001",
                        ),
                    ),
                ),
                exclusions=(
                    _exclusion(
                        "EVID-000002",
                        support=(
                            "EVID-000001",
                        ),
                    ),
                ),
            ),
            context=(
                context
            ),
        )


def test_unknown_exclusion_target_rejected(
) -> None:
    context = _context(
        evidence=(
            _evidence(
                "EVID-000001"
            ),
        ),
        checks=(
            _check(
                "CHK-000001",
                evidence_ids=(
                    "EVID-000001",
                ),
            ),
        ),
    )

    with pytest.raises(
        AuditResultCanonicalizationError,
        match=(
            "unknown_evidence_reference"
        ),
    ):
        _canonicalize(
            _proposal(
                clause_support=(
                    _support(
                        "REQ",
                        (
                            "EVID-000001",
                        ),
                    ),
                ),
                exclusions=(
                    _exclusion(
                        "EVID-999999",
                        support=(
                            "EVID-000001",
                        ),
                    ),
                ),
            ),
            context=(
                context
            ),
        )


def test_cross_requirement_exclusion_support_rejected(
) -> None:
    context = _context(
        evidence=(
            _evidence(
                "EVID-000001"
            ),
            _evidence(
                "EVID-000002",
                result=(
                    "contradicts"
                ),
            ),
            _evidence(
                "EVID-000003",
                requirement_id=(
                    "REQ-OTHER"
                ),
            ),
        ),
        checks=(
            _check(
                "CHK-000001",
                evidence_ids=(
                    "EVID-000001",
                ),
            ),
        ),
    )

    with pytest.raises(
        AuditResultCanonicalizationError,
        match=(
            "evidence_requirement_mismatch"
        ),
    ):
        _canonicalize(
            _proposal(
                clause_support=(
                    _support(
                        "REQ",
                        (
                            "EVID-000001",
                        ),
                    ),
                ),
                exclusions=(
                    _exclusion(
                        "EVID-000002",
                        support=(
                            "EVID-000003",
                        ),
                    ),
                ),
            ),
            context=(
                context
            ),
        )


def test_duplicate_exclusion_target_rejected_at_schema(
) -> None:
    payload = _proposal(
        exclusions=(
            _exclusion(
                "EVID-000003",
                support=(
                    "EVID-000001",
                ),
            ),
            _exclusion(
                "EVID-000003",
                support=(
                    "EVID-000001",
                ),
                reason_code=(
                    "not_applicable"
                ),
            ),
        ),
    )

    with pytest.raises(
        SemanticVerdictProposalSchemaError,
        match="repeat evidence_id",
    ):
        parse_semantic_verdict_proposal(
            payload
        )


# ---------------------------------------------------------------
# 14. Deterministic ordering / de-duplication
# ---------------------------------------------------------------


def test_same_selections_in_different_order_compile_identically(
) -> None:
    context = _context(
        evidence=(
            _evidence(
                "EVID-000002"
            ),
            _evidence(
                "EVID-000001"
            ),
            _evidence(
                "EVID-000003",
                result=(
                    "contradicts"
                ),
            ),
        ),
        checks=(
            _check(
                "CHK-000002",
                evidence_ids=(
                    "EVID-000002",
                ),
            ),
            _check(
                "CHK-000001",
                evidence_ids=(
                    "EVID-000001",
                ),
            ),
            _check(
                "CHK-000003",
                role="challenge",
                evidence_ids=(
                    "EVID-000002",
                ),
            ),
        ),
    )

    forward = _canonicalize(
        _proposal(
            clause_support=(
                _support(
                    "REQ",
                    (
                        "EVID-000001",
                        "EVID-000002",
                    ),
                ),
            ),
            exclusions=(
                _exclusion(
                    "EVID-000003",
                    support=(
                        "EVID-000002",
                    ),
                ),
            ),
        ),
        context=(
            context
        ),
    )

    backward = _canonicalize(
        _proposal(
            clause_support=(
                _support(
                    "REQ",
                    (
                        "EVID-000002",
                        "EVID-000001",
                    ),
                ),
            ),
            exclusions=(
                _exclusion(
                    "EVID-000003",
                    support=(
                        "EVID-000002",
                    ),
                ),
            ),
        ),
        context=(
            context
        ),
    )

    assert (
        forward
        == backward
    )

    compiled = (
        forward
        .requirements[
            "REQ-001"
        ]
    )

    assert (
        compiled
        .evidence_ids
        == (
            "EVID-000001",
            "EVID-000002",
            "EVID-000003",
        )
    )

    assert (
        compiled
        .check_ids
        == (
            "CHK-000001",
            "CHK-000002",
            "CHK-000003",
        )
    )

    assert (
        compiled
        .clause_coverage[
            "REQ"
        ]
        == (
            "EVID-000001",
            "EVID-000002",
        )
    )


# ---------------------------------------------------------------
# 15-16. Challenge Check derivation
# ---------------------------------------------------------------


def test_only_executed_challenges_are_derived(
) -> None:
    context = _context(
        evidence=(
            _evidence(
                "EVID-000001"
            ),
        ),
        checks=(
            _check(
                "CHK-000001",
                role="challenge",
                evidence_ids=(
                    "EVID-000001",
                ),
            ),
            _check(
                "CHK-000002",
                role="challenge",
                evidence_ids=(),
                disposition=(
                    "redundant"
                ),
            ),
            _check(
                "CHK-000003",
                evidence_ids=(
                    "EVID-000001",
                ),
            ),
        ),
    )

    candidate = _canonicalize(
        _proposal(
            clause_support=(
                _support(
                    "REQ",
                    (
                        "EVID-000001",
                    ),
                ),
            ),
        ),
        context=(
            context
        ),
    )

    compiled = (
        candidate
        .requirements[
            "REQ-001"
        ]
    )

    assert (
        compiled
        .challenge_check_ids
        == (
            "CHK-000001",
        )
    )

    # Non-executed Checks never leak into considered identity.
    assert (
        "CHK-000002"
        not in (
            compiled
            .check_ids
        )
    )

    assert (
        compiled
        .check_ids
        == (
            "CHK-000001",
            "CHK-000003",
        )
    )


def test_missing_executed_challenge_still_rejected_by_validator(
) -> None:
    context = _context(
        evidence=(
            _evidence(
                "EVID-000001"
            ),
        ),
        checks=(
            _check(
                "CHK-000001",
                role="challenge",
                evidence_ids=(),
                disposition=(
                    "superseded"
                ),
            ),
        ),
    )

    candidate = _canonicalize(
        _proposal(
            clause_support=(
                _support(
                    "REQ",
                    (
                        "EVID-000001",
                    ),
                ),
            ),
        ),
        context=(
            context
        ),
    )

    # The Canonicalizer compiled an empty challenge set without guessing;
    # the strict validator remains the authority that rejects it.
    assert (
        candidate
        .requirements[
            "REQ-001"
        ]
        .challenge_check_ids
        == ()
    )

    with pytest.raises(
        AuditResultValidationError,
        match=(
            "missing_executed_challenge"
        ),
    ):
        validate_candidate_audit_result(
            context=(
                context
            ),
            requirements={
                "REQ-001": (
                    _requirement()
                ),
            },
            candidate=(
                candidate
            ),
        )


# ---------------------------------------------------------------
# 17-19. Verdict semantics
# ---------------------------------------------------------------


def test_confirmed_gap_keeps_contradiction_as_verdict_evidence(
) -> None:
    context = _context(
        evidence=(
            _evidence(
                "EVID-000001",
                result=(
                    "contradicts"
                ),
            ),
        ),
        checks=(
            _check(
                "CHK-000001",
                evidence_ids=(
                    "EVID-000001",
                ),
            ),
        ),
    )

    document = _canonicalize_valid(
        _proposal(
            verdict=(
                "confirmed_gap"
            ),
            verdict_evidence_ids=(
                "EVID-000001",
            ),
        ),
        context=(
            context
        ),
    )

    compiled = (
        document
        .requirements[
            "REQ-001"
        ]
    )

    assert (
        compiled
        .automated_verdict
        == "confirmed_gap"
    )

    assert (
        compiled
        .evidence_ids
        == (
            "EVID-000001",
        )
    )

    assert (
        compiled
        .clause_coverage
        == {}
    )


def test_insufficient_evidence_preserves_inconclusive_context(
) -> None:
    context = _context(
        evidence=(
            _evidence(
                "EVID-000001",
                result=(
                    "inconclusive"
                ),
            ),
        ),
        checks=(
            _check(
                "CHK-000001",
                evidence_ids=(
                    "EVID-000001",
                ),
            ),
        ),
    )

    payload = _proposal(
        verdict=(
            "insufficient_evidence"
        ),
        verdict_evidence_ids=(
            "EVID-000001",
        ),
        uncertainties=(
            "Real-system behavior could "
            "not be exercised.",
        ),
    )

    document = _canonicalize_valid(
        payload,
        context=(
            context
        ),
    )

    compiled = (
        document
        .requirements[
            "REQ-001"
        ]
    )

    assert (
        compiled
        .automated_verdict
        == (
            "insufficient_evidence"
        )
    )

    assert (
        compiled
        .evidence_ids
        == (
            "EVID-000001",
        )
    )

    assert (
        compiled
        .material_uncertainties
        == (
            "Real-system behavior could "
            "not be exercised.",
        )
    )


def test_manual_requirement_compiles_not_required_without_artifacts(
) -> None:
    context = _context()

    payload = _proposal(
        verdict=(
            "not_required"
        ),
        uncertainties=(),
    )

    payload[
        "requirements"
    ][
        "REQ-001"
    ][
        "rationale"
    ] = (
        "This Requirement requires "
        "explicit human verification."
    )

    document = _canonicalize_valid(
        payload,
        context=(
            context
        ),
        requirements={
            "REQ-001": (
                _requirement(
                    verification=(
                        "manual"
                    ),
                )
            ),
        },
    )

    compiled = (
        document
        .requirements[
            "REQ-001"
        ]
    )

    assert (
        compiled
        .automated_verdict
        == "not_required"
    )

    assert (
        compiled
        .check_ids
        == ()
    )

    assert (
        compiled
        .evidence_ids
        == ()
    )


def test_manual_requirement_with_artifacts_fails_closed(
) -> None:
    context = _context(
        evidence=(
            _evidence(
                "EVID-000001"
            ),
        ),
    )

    with pytest.raises(
        AuditResultCanonicalizationError,
        match=(
            "manual_verdict_has_automated_artifacts"
        ),
    ):
        _canonicalize(
            _proposal(
                verdict=(
                    "not_required"
                ),
                clause_support=(
                    _support(
                        "REQ",
                        (
                            "EVID-000001",
                        ),
                    ),
                ),
            ),
            context=(
                context
            ),
            requirements={
                "REQ-001": (
                    _requirement(
                        verification=(
                            "manual"
                        ),
                    )
                ),
            },
        )


def test_auto_requirement_cannot_propose_not_required(
) -> None:
    context = _context()

    with pytest.raises(
        AuditResultCanonicalizationError,
        match=(
            "automated_verdict_cannot_be_not_required"
        ),
    ):
        _canonicalize(
            _proposal(
                verdict=(
                    "not_required"
                ),
            ),
            context=(
                context
            ),
        )


def test_missing_and_unknown_requirements_fail_closed(
) -> None:
    context = _context()

    with pytest.raises(
        AuditResultCanonicalizationError,
        match=(
            "missing_requirements"
        ),
    ):
        canonicalize_final_verdict(
            context=(
                context
            ),
            requirements={
                "REQ-001": (
                    _requirement()
                ),
            },
            proposal=(
                parse_semantic_verdict_proposal(
                    {
                        "schema_version": 1,
                        "requirements": {},
                    }
                )
            ),
        )

    with pytest.raises(
        AuditResultCanonicalizationError,
        match=(
            "unknown_requirements"
        ),
    ):
        canonicalize_final_verdict(
            context=(
                context
            ),
            requirements={},
            proposal=(
                parse_semantic_verdict_proposal(
                    _proposal()
                )
            ),
        )


# ---------------------------------------------------------------
# Verification Constraint selections
# ---------------------------------------------------------------


def _constraint_context(
) -> PhaseBAuditContext:
    return _context(
        evidence=(
            _evidence(
                "EVID-000001"
            ),
            _evidence(
                "EVID-000002",
                result=(
                    "contradicts"
                ),
            ),
        ),
        checks=(
            _check(
                "CHK-000001",
                evidence_ids=(
                    "EVID-000001",
                ),
            ),
            _check(
                "CHK-000002",
                role="challenge",
                evidence_ids=(
                    "EVID-000001",
                ),
            ),
        ),
    )


_CONSTRAINT_REQUIREMENTS = {
    "REQ-001": (
        _requirement(
            clause_refs=(
                "REQ",
                "VC-1",
            ),
        )
    ),
}


def test_unknown_verification_constraint_rejected(
) -> None:
    with pytest.raises(
        AuditResultCanonicalizationError,
        match=(
            "unknown_verification_constraint"
        ),
    ):
        _canonicalize(
            _proposal(
                clause_support=(
                    _support(
                        "REQ",
                        (
                            "EVID-000001",
                        ),
                    ),
                ),
                verification_constraints={
                    "VC-9": {
                        "satisfied": True,
                        "evidence_ids": [
                            "EVID-000001",
                        ],
                    }
                },
            ),
            context=(
                _constraint_context()
            ),
            requirements=(
                _CONSTRAINT_REQUIREMENTS
            ),
        )


def test_non_supporting_constraint_evidence_rejected(
) -> None:
    with pytest.raises(
        AuditResultCanonicalizationError,
        match=(
            "non_supporting_constraint_evidence"
        ),
    ):
        _canonicalize(
            _proposal(
                clause_support=(
                    _support(
                        "REQ",
                        (
                            "EVID-000001",
                        ),
                    ),
                ),
                verification_constraints={
                    "VC-1": {
                        "satisfied": True,
                        "evidence_ids": [
                            "EVID-000002",
                        ],
                    }
                },
            ),
            context=(
                _constraint_context()
            ),
            requirements=(
                _CONSTRAINT_REQUIREMENTS
            ),
        )


def test_verified_requires_every_authoritative_constraint(
) -> None:
    with pytest.raises(
        AuditResultCanonicalizationError,
        match=(
            "missing_verification_constraint"
        ),
    ):
        _canonicalize(
            _proposal(
                clause_support=(
                    _support(
                        "REQ",
                        (
                            "EVID-000001",
                        ),
                    ),
                ),
            ),
            context=(
                _constraint_context()
            ),
            requirements=(
                _CONSTRAINT_REQUIREMENTS
            ),
        )

    with pytest.raises(
        AuditResultCanonicalizationError,
        match=(
            "unsatisfied_verification_constraint"
        ),
    ):
        _canonicalize(
            _proposal(
                clause_support=(
                    _support(
                        "REQ",
                        (
                            "EVID-000001",
                        ),
                    ),
                ),
                verification_constraints={
                    "VC-1": {
                        "satisfied": False,
                        "evidence_ids": [],
                    }
                },
            ),
            context=(
                _constraint_context()
            ),
            requirements=(
                _CONSTRAINT_REQUIREMENTS
            ),
        )


def test_satisfied_constraint_happy_path_canonicalizes(
) -> None:
    context = _context(
        evidence=(
            _evidence(
                "EVID-000001"
            ),
        ),
        checks=(
            _check(
                "CHK-000001",
                evidence_ids=(
                    "EVID-000001",
                ),
            ),
            _check(
                "CHK-000002",
                role="challenge",
                evidence_ids=(
                    "EVID-000001",
                ),
            ),
        ),
    )

    document = _canonicalize_valid(
        _proposal(
            clause_support=(
                _support(
                    "REQ",
                    (
                        "EVID-000001",
                    ),
                ),
            ),
            verification_constraints={
                "VC-1": {
                    "satisfied": True,
                    "evidence_ids": [
                        "EVID-000001",
                    ],
                }
            },
        ),
        context=(
            context
        ),
        requirements=(
            _CONSTRAINT_REQUIREMENTS
        ),
    )

    compiled = (
        document
        .requirements[
            "REQ-001"
        ]
    )

    assert (
        compiled
        .verification_constraints[
            "VC-1"
        ]
        .satisfied
        is True
    )

    assert (
        compiled
        .evidence_ids
        == (
            "EVID-000001",
        )
    )


def test_malformed_constraint_key_rejected_at_schema(
) -> None:
    payload = _proposal(
        verification_constraints={
            "constraint_one": {
                "satisfied": True,
                "evidence_ids": [
                    "EVID-000001",
                ],
            }
        },
    )

    with pytest.raises(
        SemanticVerdictProposalSchemaError,
        match="VC-1 format",
    ):
        parse_semantic_verdict_proposal(
            payload
        )


def test_duplicate_clause_support_rejected(
) -> None:
    context = _context(
        evidence=(
            _evidence(
                "EVID-000001"
            ),
        ),
    )

    with pytest.raises(
        AuditResultCanonicalizationError,
        match=(
            "duplicate_clause_support"
        ),
    ):
        _canonicalize(
            _proposal(
                clause_support=(
                    _support(
                        "REQ",
                        (
                            "EVID-000001",
                        ),
                    ),
                    _support(
                        "REQ",
                        (
                            "EVID-000001",
                        ),
                    ),
                ),
            ),
            context=(
                context
            ),
        )


# ---------------------------------------------------------------
# 20. Multi-clause Requirement
# ---------------------------------------------------------------


_MULTI_CLAUSE_REFS = (
    "REQ",
    "ACC-1",
    "ACC-2",
    "FAIL-1",
    "PRE-1",
    "VC-1",
)

_MULTI_CLAUSE_REQUIREMENTS = {
    "REQ-001": (
        _requirement(
            clause_refs=(
                _MULTI_CLAUSE_REFS
            ),
        )
    ),
}


def _multi_clause_context(
) -> PhaseBAuditContext:
    return _context(
        evidence=(
            _evidence(
                "EVID-000001"
            ),
            _evidence(
                "EVID-000002"
            ),
            _evidence(
                "EVID-000003"
            ),
        ),
        checks=(
            _check(
                "CHK-000001",
                evidence_ids=(
                    "EVID-000001",
                ),
                applies_preconditions=(
                    "PRE-1",
                ),
            ),
            _check(
                "CHK-000002",
                role="challenge",
                evidence_ids=(
                    "EVID-000003",
                ),
            ),
        ),
    )


def test_multi_clause_exact_selection_canonicalizes(
) -> None:
    document = _canonicalize_valid(
        _proposal(
            clause_support=(
                _support(
                    "REQ",
                    (
                        "EVID-000001",
                    ),
                ),
                _support(
                    "ACC-1",
                    (
                        "EVID-000001",
                    ),
                ),
                _support(
                    "ACC-2",
                    (
                        "EVID-000002",
                    ),
                ),
                _support(
                    "FAIL-1",
                    (
                        "EVID-000003",
                    ),
                ),
            ),
            verification_constraints={
                "VC-1": {
                    "satisfied": True,
                    "evidence_ids": [
                        "EVID-000001",
                    ],
                }
            },
        ),
        context=(
            _multi_clause_context()
        ),
        requirements=(
            _MULTI_CLAUSE_REQUIREMENTS
        ),
    )

    compiled = (
        document
        .requirements[
            "REQ-001"
        ]
    )

    assert (
        compiled
        .clause_coverage
        == {
            "ACC-1": (
                "EVID-000001",
            ),
            "ACC-2": (
                "EVID-000002",
            ),
            "FAIL-1": (
                "EVID-000003",
            ),
            "REQ": (
                "EVID-000001",
            ),
        }
    )

    # Precondition usage is the derived inverse Check trace.
    assert (
        compiled
        .precondition_usage
        == {
            "PRE-1": (
                "CHK-000001",
            ),
        }
    )


def test_multi_clause_unknown_clause_rejected(
) -> None:
    with pytest.raises(
        AuditResultCanonicalizationError,
        match=(
            "unknown_clause_support"
        ),
    ):
        _canonicalize(
            _proposal(
                clause_support=(
                    _support(
                        "REQ",
                        (
                            "EVID-000001",
                        ),
                    ),
                    _support(
                        "ACC-3",
                        (
                            "EVID-000001",
                        ),
                    ),
                ),
            ),
            context=(
                _multi_clause_context()
            ),
            requirements=(
                _MULTI_CLAUSE_REQUIREMENTS
            ),
        )


def test_multi_clause_missing_verified_coverage_rejected(
) -> None:
    with pytest.raises(
        AuditResultCanonicalizationError,
    ) as excinfo:
        _canonicalize(
            _proposal(
                clause_support=(
                    _support(
                        "REQ",
                        (
                            "EVID-000001",
                        ),
                    ),
                    _support(
                        "ACC-1",
                        (
                            "EVID-000001",
                        ),
                    ),
                ),
            ),
            context=(
                _multi_clause_context()
            ),
            requirements=(
                _MULTI_CLAUSE_REQUIREMENTS
            ),
        )

    missing = tuple(
        issue.artifact_id
        for issue in (
            excinfo
            .value
            .issues
        )
        if (
            issue.type
            == (
                "missing_clause_coverage"
            )
        )
    )

    assert (
        missing
        == (
            "ACC-2",
            "FAIL-1",
        )
    )


# ---------------------------------------------------------------
# 21. REQ-QUALITY-003 shaped regression
# ---------------------------------------------------------------


def test_quality_003_shaped_regression(
) -> None:
    """Old contradiction + inconclusive diagnostic + later full verification.

    Mirrors the real cycle-009 REQ-QUALITY-003 relations with small
    synthetic fixtures: the model only judges, and the Controller compiles
    the exact mechanical protocol the strict validator then accepts.
    """

    quality = "REQ-QUALITY-003"

    context = _context(
        evidence=(
            _evidence(
                "EVID-000724",
                requirement_id=(
                    quality
                ),
                result=(
                    "contradicts"
                ),
            ),
            _evidence(
                "EVID-000730",
                requirement_id=(
                    quality
                ),
                result=(
                    "inconclusive"
                ),
            ),
            _evidence(
                "EVID-000733",
                requirement_id=(
                    quality
                ),
            ),
            _evidence(
                "EVID-000816",
                requirement_id=(
                    quality
                ),
            ),
        ),
        checks=(
            _check(
                "CHK-000073",
                evidence_ids=(
                    "EVID-000733",
                ),
                requirement_id=(
                    quality
                ),
            ),
            _check(
                "CHK-000074",
                role="challenge",
                evidence_ids=(
                    "EVID-000816",
                ),
                requirement_id=(
                    quality
                ),
            ),
        ),
    )

    requirements = {
        quality: (
            _requirement(
                quality,
                clause_refs=(
                    "REQ",
                ),
            )
        ),
    }

    payload = {
        "schema_version": 1,
        "requirements": {
            quality: {
                "automated_verdict": (
                    "verified"
                ),
                "verdict_evidence_ids": [],
                "clause_support": [
                    {
                        "clause_id": "REQ",
                        "evidence_ids": [
                            "EVID-000816",
                            "EVID-000733",
                        ],
                    }
                ],
                "verification_constraints": {},
                "evidence_exclusions": [
                    {
                        "evidence_id": (
                            "EVID-000724"
                        ),
                        "reason_code": (
                            "verification_error"
                        ),
                        "reason": (
                            "The earlier single-command failure "
                            "was a transient test-harness timing "
                            "error, not a product defect."
                        ),
                        "supporting_evidence_ids": [
                            "EVID-000733",
                        ],
                    }
                ],
                "material_uncertainties": [],
                "rationale": (
                    "A later complete verification run and a "
                    "negative-sensitivity probe support the "
                    "verdict; the earlier contradiction is "
                    "attributable to a transient harness flake."
                ),
            }
        },
    }

    document = _canonicalize_valid(
        payload,
        context=(
            context
        ),
        requirements=(
            requirements
        ),
    )

    compiled = (
        document
        .requirements[
            quality
        ]
    )

    assert (
        compiled
        .automated_verdict
        == "verified"
    )

    # Exclusion target is declared mechanically, never as positive support.
    assert (
        compiled
        .evidence_ids
        == (
            "EVID-000724",
            "EVID-000733",
            "EVID-000816",
        )
    )

    assert (
        compiled
        .clause_coverage
        == {
            "REQ": (
                "EVID-000733",
                "EVID-000816",
            ),
        }
    )

    assert (
        compiled
        .challenge_check_ids
        == (
            "CHK-000074",
        )
    )

    assert (
        compiled
        .check_ids
        == (
            "CHK-000073",
            "CHK-000074",
        )
    )

    exclusion = (
        compiled
        .excluded_evidence[
            0
        ]
    )

    assert (
        exclusion
        .evidence_id
        == "EVID-000724"
    )

    assert (
        exclusion
        .reason_code
        == (
            "verification_error"
        )
    )

    assert (
        exclusion
        .supporting_evidence_ids
        == (
            "EVID-000733",
        )
    )


def test_quality_003_without_exclusion_blocked_by_validator(
) -> None:
    """Omitting the exclusion leaves the contradiction unresolved.

    The Canonicalizer must not invent the exclusion; the strict validator
    independently scans authoritative Evidence and rejects.
    """

    quality = "REQ-QUALITY-003"

    context = _context(
        evidence=(
            _evidence(
                "EVID-000724",
                requirement_id=(
                    quality
                ),
                result=(
                    "contradicts"
                ),
            ),
            _evidence(
                "EVID-000733",
                requirement_id=(
                    quality
                ),
            ),
            _evidence(
                "EVID-000816",
                requirement_id=(
                    quality
                ),
            ),
        ),
        checks=(
            _check(
                "CHK-000073",
                evidence_ids=(
                    "EVID-000733",
                ),
                requirement_id=(
                    quality
                ),
            ),
            _check(
                "CHK-000074",
                role="challenge",
                evidence_ids=(
                    "EVID-000816",
                ),
                requirement_id=(
                    quality
                ),
            ),
        ),
    )

    requirements = {
        quality: (
            _requirement(
                quality,
                clause_refs=(
                    "REQ",
                ),
            )
        ),
    }

    payload = {
        "schema_version": 1,
        "requirements": {
            quality: {
                "automated_verdict": (
                    "verified"
                ),
                "verdict_evidence_ids": [],
                "clause_support": [
                    {
                        "clause_id": "REQ",
                        "evidence_ids": [
                            "EVID-000733",
                            "EVID-000816",
                        ],
                    }
                ],
                "verification_constraints": {},
                "evidence_exclusions": [],
                "material_uncertainties": [],
                "rationale": (
                    "Complete verification supports "
                    "the verdict."
                ),
            }
        },
    }

    candidate = _canonicalize(
        payload,
        context=(
            context
        ),
        requirements=(
            requirements
        ),
    )

    with pytest.raises(
        AuditResultValidationError,
        match=(
            "unresolved_contradictory_evidence"
        ),
    ):
        validate_candidate_audit_result(
            context=(
                context
            ),
            requirements=(
                requirements
            ),
            candidate=(
                candidate
            ),
        )


# ---------------------------------------------------------------
# 22-25. Round 1 follow-up regressions
# ---------------------------------------------------------------


def test_unselected_check_evidence_derives_no_check(
) -> None:
    """A normal executed Check is derived only through declared Evidence.

    CHK-000002 executed and carries Evidence, but the proposal selects
    that Evidence nowhere, so the Check is not mechanically derivable.
    """

    context = _context(
        evidence=(
            _evidence(
                "EVID-000001"
            ),
            _evidence(
                "EVID-000002"
            ),
        ),
        checks=(
            _check(
                "CHK-000001",
                evidence_ids=(
                    "EVID-000001",
                ),
            ),
            _check(
                "CHK-000002",
                evidence_ids=(
                    "EVID-000002",
                ),
            ),
        ),
    )

    candidate = _canonicalize(
        _proposal(
            clause_support=(
                _support(
                    "REQ",
                    (
                        "EVID-000001",
                    ),
                ),
            ),
        ),
        context=(
            context
        ),
    )

    compiled = (
        candidate
        .requirements[
            "REQ-001"
        ]
    )

    assert (
        compiled
        .check_ids
        == (
            "CHK-000001",
        )
    )


def test_verdict_evidence_derives_bound_check(
) -> None:
    """verdict_evidence_ids selection derives the Checks bound to it."""

    context = _context(
        evidence=(
            _evidence(
                "EVID-000001"
            ),
            _evidence(
                "EVID-000002"
            ),
        ),
        checks=(
            _check(
                "CHK-000001",
                evidence_ids=(
                    "EVID-000001",
                ),
            ),
            _check(
                "CHK-000002",
                evidence_ids=(
                    "EVID-000002",
                ),
            ),
        ),
    )

    candidate = _canonicalize(
        _proposal(
            clause_support=(
                _support(
                    "REQ",
                    (
                        "EVID-000001",
                    ),
                ),
            ),
            verdict_evidence_ids=(
                "EVID-000002",
            ),
        ),
        context=(
            context
        ),
    )

    compiled = (
        candidate
        .requirements[
            "REQ-001"
        ]
    )

    assert (
        compiled
        .check_ids
        == (
            "CHK-000001",
            "CHK-000002",
        )
    )

    assert (
        compiled
        .evidence_ids
        == (
            "EVID-000001",
            "EVID-000002",
        )
    )


def test_challenge_inclusion_derives_precondition_trace(
) -> None:
    """The executed challenge obligation derives the Check and PRE trace.

    The challenge Check's own Evidence is not selected anywhere, yet the
    executed challenge obligation still derives it, and the canonical
    precondition_usage carries the required inverse trace.
    """

    context = _context(
        evidence=(
            _evidence(
                "EVID-000001"
            ),
            _evidence(
                "EVID-000002"
            ),
        ),
        checks=(
            _check(
                "CHK-000001",
                role="challenge",
                evidence_ids=(
                    "EVID-000002",
                ),
                applies_preconditions=(
                    "PRE-1",
                    "PRE-2",
                ),
            ),
            _check(
                "CHK-000002",
                evidence_ids=(
                    "EVID-000001",
                ),
                applies_preconditions=(
                    "PRE-1",
                ),
            ),
        ),
    )

    candidate = _canonicalize(
        _proposal(
            clause_support=(
                _support(
                    "REQ",
                    (
                        "EVID-000001",
                    ),
                ),
            ),
        ),
        context=(
            context
        ),
    )

    compiled = (
        candidate
        .requirements[
            "REQ-001"
        ]
    )

    assert (
        compiled
        .challenge_check_ids
        == (
            "CHK-000001",
        )
    )

    assert (
        compiled
        .check_ids
        == (
            "CHK-000001",
            "CHK-000002",
        )
    )

    assert (
        compiled
        .precondition_usage
        == {
            "PRE-1": (
                "CHK-000001",
                "CHK-000002",
            ),
            "PRE-2": (
                "CHK-000001",
            ),
        }
    )


def test_cross_requirement_reference_revalidates_and_fails_closed(
) -> None:
    """Evidence validated under its owner is revalidated per Requirement.

    EVID-000001 belongs to REQ-001 and is first validated under REQ-001.
    REQ-002 then references the same Evidence; the Canonicalizer itself
    must reject that second reference without relying on the strict final
    validator backstop.
    """

    context = _context(
        evidence=(
            _evidence(
                "EVID-000001"
            ),
        ),
        checks=(
            _check(
                "CHK-000001",
                evidence_ids=(
                    "EVID-000001",
                ),
            ),
        ),
    )

    def _referencing(
        requirement_id: str,
    ) -> dict[
        str,
        object,
    ]:
        inner = _proposal(
            requirement_id=(
                requirement_id
            ),
            clause_support=(
                _support(
                    "REQ",
                    (
                        "EVID-000001",
                    ),
                ),
            ),
        )

        return (
            inner
            ["requirements"][
                requirement_id
            ]
        )

    with pytest.raises(
        AuditResultCanonicalizationError,
    ) as exc_info:
        _canonicalize(
            {
                "schema_version": 1,
                "requirements": {
                    "REQ-001": (
                        _referencing(
                            "REQ-001"
                        )
                    ),
                    "REQ-002": (
                        _referencing(
                            "REQ-002"
                        )
                    ),
                },
            },
            context=(
                context
            ),
            requirements={
                "REQ-001": (
                    _requirement(
                        "REQ-001"
                    )
                ),
                "REQ-002": (
                    _requirement(
                        "REQ-002"
                    )
                ),
            },
        )

    assert any(
        issue.type
        == (
            "evidence_requirement_mismatch"
        )
        and issue.requirement_id
        == "REQ-002"
        and issue.artifact_id
        == "EVID-000001"
        for issue in (
            exc_info
            .value
            .issues
        )
    )
