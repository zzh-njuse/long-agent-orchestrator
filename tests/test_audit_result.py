"""Controller Verified-Gate validation tests for whole-cycle Audit Result."""

from __future__ import annotations

from types import SimpleNamespace
from typing import cast

import pytest

import long_agent_orchestrator.audit_result as audit_result
from long_agent_orchestrator.audit_result import (
    AuditResultValidationError,
    parse_candidate_audit_result,
    validate_candidate_audit_result,
)
from long_agent_orchestrator.phase_b_audit_context import (
    PhaseBAuditContext,
)
from long_agent_orchestrator.requirement_contract_runtime import (
    ParsedRequirement,
)


def _requirement(
    *,
    verification: str = "auto",
) -> ParsedRequirement:
    return cast(
        ParsedRequirement,
        SimpleNamespace(
            requirement_id="REQ-001",
            required=True,
            verification=verification,
        ),
    )


def _evidence(
    evidence_id: str,
    *,
    result: str = "supports",
    producer: str = "task_auditor",
) -> object:
    return SimpleNamespace(
        evidence_id=evidence_id,
        audit_cycle=1,
        requirement_id="REQ-001",
        requirement_revision_id=(
            "REQREV-000001"
        ),
        project_snapshot_id=(
            "SNAP-000001"
        ),
        producer=producer,
        result=result,
    )


def _check(
    check_id: str,
    *,
    role: str,
    evidence_ids: tuple[str, ...],
    disposition: str = "executed",
) -> object:
    return SimpleNamespace(
        check_id=check_id,
        requirement_id="REQ-001",
        disposition=disposition,
        evidence_ids=evidence_ids,
        check_spec=SimpleNamespace(
            role=role,
            applies_preconditions=(
                "PRE-1",
            ),
            verification_constraints=(
                "VC-1",
            ),
        ),
    )


def _context(
    *,
    evidence: tuple[
        object,
        ...
    ] | None = None,
    checks: tuple[
        object,
        ...
    ] | None = None,
    all_check_ids: tuple[
        str,
        ...
    ] = (
        "CHK-000001",
        "CHK-000002",
    ),
    finalized_check_ids: tuple[
        str,
        ...
    ] | None = None,
) -> PhaseBAuditContext:
    if evidence is None:
        evidence = (
            _evidence(
                "EVID-000001"
            ),
            _evidence(
                "EVID-000002"
            ),
        )

    if checks is None:
        checks = (
            _check(
                "CHK-000001",
                role="normal",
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
        )

    if finalized_check_ids is None:
        finalized_check_ids = (
            all_check_ids
        )

    snapshot = SimpleNamespace(
        model_dump=(
            lambda **_: {
                "schema_version": 1,
                "project_snapshot_id": (
                    "SNAP-000001"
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
                "audit_cycle": 1,
            }
        )
    )

    return cast(
        PhaseBAuditContext,
        SimpleNamespace(
            task_id="task-1",
            audit_context=(
                SimpleNamespace(
                    audit_cycle=1,
                    requirement_revision_id=(
                        "REQREV-000001"
                    ),
                    project_snapshot_id=(
                        "SNAP-000001"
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
            check_results=checks,
            all_check_ids=(
                all_check_ids
            ),
            finalized_check_ids=(
                finalized_check_ids
            ),
        ),
    )


def _verified_payload(
) -> dict[str, object]:
    return {
        "schema_version": 1,
        "requirements": {
            "REQ-001": {
                "automated_verdict": (
                    "verified"
                ),
                "check_ids": [
                    "CHK-000001",
                    "CHK-000002",
                ],
                "evidence_ids": [
                    "EVID-000001",
                    "EVID-000002",
                ],
                "clause_coverage": {
                    "REQ": [
                        "EVID-000001",
                    ],
                    "ACC-1": [
                        "EVID-000001",
                    ],
                    "FAIL-1": [
                        "EVID-000002",
                    ],
                },
                "precondition_usage": {
                    "PRE-1": [
                        "CHK-000001",
                        "CHK-000002",
                    ],
                },
                "verification_constraints": {
                    "VC-1": {
                        "satisfied": True,
                        "evidence_ids": [
                            "EVID-000001",
                        ],
                    }
                },
                "challenge_check_ids": [
                    "CHK-000002",
                ],
                "excluded_evidence": [],
                "material_uncertainties": [],
                "rationale": (
                    "Current independent evidence "
                    "covers the Requirement."
                ),
            }
        },
    }


@pytest.fixture(
    autouse=True,
)
def _clause_sets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        audit_result,
        "_authoritative_clause_sets",
        lambda requirement: (
            frozenset(
                {
                    "REQ",
                    "ACC-1",
                    "FAIL-1",
                }
            ),
            frozenset(
                {
                    "PRE-1",
                }
            ),
            frozenset(
                {
                    "VC-1",
                }
            ),
        ),
    )


def _validate(
    payload: dict[
        str,
        object,
    ],
    *,
    context: (
        PhaseBAuditContext | None
    ) = None,
    verification: str = "auto",
):
    candidate = (
        parse_candidate_audit_result(
            payload
        )
    )

    return (
        validate_candidate_audit_result(
            context=(
                _context()
                if context is None
                else context
            ),
            requirements={
                "REQ-001": (
                    _requirement(
                        verification=(
                            verification
                        )
                    )
                )
            },
            candidate=candidate,
        )
    )


def test_verified_candidate_passes_mechanical_gate(
) -> None:
    document = _validate(
        _verified_payload()
    )

    assert (
        document.task_id
        == "task-1"
    )

    assert (
        document.requirements[
            "REQ-001"
        ].automated_verdict
        == "verified"
    )

    assert (
        document.audit_input_fingerprint
        .startswith(
            "sha256:"
        )
    )

    assert (
        len(
            document
            .audit_input_fingerprint
        )
        == 71
    )

    assert (
        document.audit_plan_fingerprint
        .startswith(
            "sha256:"
        )
    )


def test_missing_requirement_is_rejected(
) -> None:
    payload = {
        "schema_version": 1,
        "requirements": {},
    }

    with pytest.raises(
        AuditResultValidationError,
        match="missing_requirements",
    ):
        _validate(
            payload
        )


def test_unfinalized_check_blocks_audit_result(
) -> None:
    context = _context(
        finalized_check_ids=(
            "CHK-000001",
        )
    )

    with pytest.raises(
        AuditResultValidationError,
        match="unfinalized_checks",
    ):
        _validate(
            _verified_payload(),
            context=context,
        )


def test_verified_requires_full_normative_clause_coverage(
) -> None:
    payload = _verified_payload()

    requirement = cast(
        dict[str, object],
        cast(
            dict[str, object],
            payload[
                "requirements"
            ],
        )[
            "REQ-001"
        ],
    )

    coverage = cast(
        dict[str, object],
        requirement[
            "clause_coverage"
        ],
    )

    coverage.pop(
        "FAIL-1"
    )

    with pytest.raises(
        AuditResultValidationError,
        match="missing_clause_coverage",
    ):
        _validate(
            payload
        )


def test_verified_requires_executed_challenge(
) -> None:
    context = _context(
        checks=(
            _check(
                "CHK-000001",
                role="normal",
                evidence_ids=(
                    "EVID-000001",
                ),
            ),
            _check(
                "CHK-000002",
                role="normal",
                evidence_ids=(
                    "EVID-000002",
                ),
            ),
        )
    )

    with pytest.raises(
        AuditResultValidationError,
        match="invalid_challenge_check",
    ):
        _validate(
            _verified_payload(),
            context=context,
        )


def test_verified_requires_task_auditor_evidence(
) -> None:
    context = _context(
        evidence=(
            _evidence(
                "EVID-000001",
                producer=(
                    "external_verifier"
                ),
            ),
            _evidence(
                "EVID-000002",
                producer=(
                    "development_agent"
                ),
            ),
        )
    )

    with pytest.raises(
        AuditResultValidationError,
        match="missing_task_auditor_evidence",
    ):
        _validate(
            _verified_payload(),
            context=context,
        )


def test_verified_rejects_unsatisfied_verification_constraint(
) -> None:
    payload = _verified_payload()

    requirement = cast(
        dict[str, object],
        cast(
            dict[str, object],
            payload[
                "requirements"
            ],
        )[
            "REQ-001"
        ],
    )

    requirement[
        "verification_constraints"
    ] = {
        "VC-1": {
            "satisfied": False,
            "evidence_ids": [],
        }
    }

    with pytest.raises(
        AuditResultValidationError,
        match="unsatisfied_verification_constraint",
    ):
        _validate(
            payload
        )


def test_unresolved_contradiction_blocks_verified(
) -> None:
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
                result="contradicts",
            ),
        )
    )

    with pytest.raises(
        AuditResultValidationError,
        match="unresolved_contradictory_evidence",
    ):
        _validate(
            _verified_payload(),
            context=context,
        )


def test_supported_explicit_exclusion_can_resolve_contradiction(
) -> None:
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
                result="contradicts",
            ),
            _evidence(
                "EVID-000004",
                result="supports",
            ),
        )
    )

    payload = _verified_payload()

    requirement = cast(
        dict[str, object],
        cast(
            dict[str, object],
            payload[
                "requirements"
            ],
        )[
            "REQ-001"
        ],
    )

    evidence_ids = cast(
        list[str],
        requirement[
            "evidence_ids"
        ],
    )

    evidence_ids.extend(
        [
            "EVID-000003",
            "EVID-000004",
        ]
    )

    requirement[
        "excluded_evidence"
    ] = [
        {
            "evidence_id": (
                "EVID-000003"
            ),
            "reason_code": (
                "verification_error"
            ),
            "reason": (
                "A later independent observation "
                "demonstrates the verification "
                "procedure was invalid."
            ),
            "supporting_evidence_ids": [
                "EVID-000004",
            ],
        }
    ]

    document = _validate(
        payload,
        context=context,
    )

    assert (
        document.requirements[
            "REQ-001"
        ].automated_verdict
        == "verified"
    )


def test_material_uncertainty_blocks_verified(
) -> None:
    payload = _verified_payload()

    requirement = cast(
        dict[str, object],
        cast(
            dict[str, object],
            payload[
                "requirements"
            ],
        )[
            "REQ-001"
        ],
    )

    requirement[
        "material_uncertainties"
    ] = [
        (
            "Real-system behavior could "
            "not be exercised."
        )
    ]

    with pytest.raises(
        AuditResultValidationError,
        match=(
            "material_uncertainty_blocks_verified"
        ),
    ):
        _validate(
            payload
        )


def test_confirmed_gap_requires_declared_contradiction(
) -> None:
    payload = {
        "schema_version": 1,
        "requirements": {
            "REQ-001": {
                "automated_verdict": (
                    "confirmed_gap"
                ),
                "check_ids": [
                    "CHK-000001",
                ],
                "evidence_ids": [
                    "EVID-000001",
                ],
                "clause_coverage": {},
                "precondition_usage": {
                    "PRE-1": [
                        "CHK-000001",
                    ]
                },
                "verification_constraints": {},
                "challenge_check_ids": [],
                "excluded_evidence": [],
                "material_uncertainties": [],
                "rationale": (
                    "The implementation does "
                    "not satisfy the Requirement."
                ),
            }
        },
    }

    with pytest.raises(
        AuditResultValidationError,
        match=(
            "confirmed_gap_requires_contradiction"
        ),
    ):
        _validate(
            payload
        )


def test_confirmed_gap_accepts_current_contradictory_evidence(
) -> None:
    context = _context(
        evidence=(
            _evidence(
                "EVID-000001",
                result="contradicts",
            ),
            _evidence(
                "EVID-000002",
            ),
        )
    )

    payload = {
        "schema_version": 1,
        "requirements": {
            "REQ-001": {
                "automated_verdict": (
                    "confirmed_gap"
                ),
                "check_ids": [
                    "CHK-000001",
                ],
                "evidence_ids": [
                    "EVID-000001",
                ],
                "clause_coverage": {},
                "precondition_usage": {
                    "PRE-1": [
                        "CHK-000001",
                    ]
                },
                "verification_constraints": {},
                "challenge_check_ids": [],
                "excluded_evidence": [],
                "material_uncertainties": [],
                "rationale": (
                    "Current evidence directly "
                    "contradicts the Requirement."
                ),
            }
        },
    }

    document = _validate(
        payload,
        context=context,
    )

    assert (
        document.requirements[
            "REQ-001"
        ].automated_verdict
        == "confirmed_gap"
    )


def test_manual_requirement_requires_not_required_without_automated_artifacts(
) -> None:
    payload = {
        "schema_version": 1,
        "requirements": {
            "REQ-001": {
                "automated_verdict": (
                    "not_required"
                ),
                "check_ids": [],
                "evidence_ids": [],
                "clause_coverage": {},
                "precondition_usage": {},
                "verification_constraints": {},
                "challenge_check_ids": [],
                "excluded_evidence": [],
                "material_uncertainties": [],
                "rationale": (
                    "This Requirement requires "
                    "explicit human verification."
                ),
            }
        },
    }

    context = _context(
        evidence=(),
        checks=(),
        all_check_ids=(),
        finalized_check_ids=(),
    )

    document = _validate(
        payload,
        context=context,
        verification="manual",
    )

    assert (
        document.requirements[
            "REQ-001"
        ].automated_verdict
        == "not_required"
    )


def test_auto_requirement_rejects_not_required(
) -> None:
    payload = {
        "schema_version": 1,
        "requirements": {
            "REQ-001": {
                "automated_verdict": (
                    "not_required"
                ),
                "check_ids": [],
                "evidence_ids": [],
                "clause_coverage": {},
                "precondition_usage": {},
                "verification_constraints": {},
                "challenge_check_ids": [],
                "excluded_evidence": [],
                "material_uncertainties": [],
                "rationale": (
                    "Incorrect candidate verdict."
                ),
            }
        },
    }

    context = _context(
        evidence=(),
        checks=(),
        all_check_ids=(),
        finalized_check_ids=(),
    )

    with pytest.raises(
        AuditResultValidationError,
        match=(
            "automated_verdict_cannot_be_not_required"
        ),
    ):
        _validate(
            payload,
            context=context,
        )


def test_candidate_schema_rejects_unknown_fields(
) -> None:
    payload = _verified_payload()

    payload[
        "task_id"
    ] = "model-must-not-own-this"

    with pytest.raises(
        audit_result.AuditResultSchemaError,
    ):
        parse_candidate_audit_result(
            payload
        )
