"""Final-verdict prompt contract tests for the semantic proposal boundary."""

from __future__ import annotations

from types import SimpleNamespace
from typing import cast

from long_agent_orchestrator.phase_b_audit_context import (
    PhaseBAuditContext,
)
from long_agent_orchestrator.phase_b_final_verdict_prompt import (
    build_phase_b_final_verdict_prompt,
)
from long_agent_orchestrator.requirement_contract_runtime import (
    ParsedRequirement,
)


class _Dumpable:
    def __init__(
        self,
        payload: object,
    ) -> None:
        self.payload = payload

    def model_dump(
        self,
        *,
        mode: str,
    ) -> object:
        assert mode == "json"

        return (
            self.payload
        )


def _requirement(
    clause_refs: tuple[
        str,
        ...
    ],
) -> ParsedRequirement:
    return cast(
        ParsedRequirement,
        SimpleNamespace(
            requirement_id=(
                "REQ-001"
            ),
            required=True,
            verification="auto",
            clause_refs=(
                clause_refs
            ),
        ),
    )


def _evidence(
    evidence_id: str,
    *,
    result: str,
) -> object:
    payload = {
        "evidence_id": (
            evidence_id
        ),
        "requirement_id": (
            "REQ-001"
        ),
        "result": result,
        "summary": (
            "Synthetic summary."
        ),
    }

    return SimpleNamespace(
        evidence_id=(
            evidence_id
        ),
        requirement_id=(
            "REQ-001"
        ),
        result=result,
        model_dump=(
            lambda **_: (
                dict(
                    payload
                )
            )
        ),
    )


def _check(
    check_id: str,
    *,
    role: str,
) -> object:
    payload = {
        "check_id": (
            check_id
        ),
        "requirement_id": (
            "REQ-001"
        ),
        "disposition": (
            "executed"
        ),
        "check_spec": {
            "role": role,
        },
    }

    return SimpleNamespace(
        check_id=(
            check_id
        ),
        requirement_id=(
            "REQ-001"
        ),
        disposition=(
            "executed"
        ),
        check_spec=(
            SimpleNamespace(
                role=role,
            )
        ),
        model_dump=(
            lambda **_: (
                dict(
                    payload
                )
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
            frozen_requirements=(),
            project_snapshot=(
                snapshot
            ),
            audit_plan=(
                _Dumpable({})
            ),
            added_checks=(),
            evidence=evidence,
            check_results=(
                checks
            ),
            executions=(),
        ),
    )


def test_prompt_states_closed_identifier_contract_and_digest(
) -> None:
    prompt = (
        build_phase_b_final_verdict_prompt(
            context=(
                _context(
                    evidence=(
                        _evidence(
                            "EVID-000001",
                            result=(
                                "supports"
                            ),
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
                            role=(
                                "normal"
                            ),
                        ),
                        _check(
                            "CHK-000002",
                            role=(
                                "challenge"
                            ),
                        ),
                    ),
                )
            ),
            requirements={
                "REQ-001": (
                    _requirement(
                        (
                            "REQ",
                            "ACC-1",
                            "PRE-1",
                            "VC-1",
                        )
                    )
                ),
            },
        )
    )

    # Closed authoritative identity sets are shown per Requirement.
    assert (
        '"requirement_id": "REQ-001"'
        in prompt
    )

    assert (
        '"allowed_clause_ids": ['
        in prompt
    )

    assert (
        '"ACC-1"'
        in prompt
    )

    assert (
        '"allowed_precondition_ids": ['
        in prompt
    )

    assert (
        '"allowed_verification_constraint_ids": ['
        in prompt
    )

    assert (
        '"supports": ['
        in prompt
    )

    assert (
        '"contradicts": ['
        in prompt
    )

    assert (
        '"EVID-000002"'
        in prompt
    )

    # Identifier discipline is explicit.
    assert (
        "Never invent an identifier"
        in prompt
    )

    assert (
        "closed authoritative values"
        in prompt
    )

    # The worked example demonstrates the semantic proposal only.
    assert (
        "verdict_evidence_ids"
        in prompt
    )

    assert (
        "evidence_exclusions"
        in prompt
    )


def test_prompt_teaches_controller_owned_mechanics(
) -> None:
    prompt = (
        build_phase_b_final_verdict_prompt(
            context=(
                _context()
            ),
            requirements={},
        )
    )

    # The Controller compiles these; the model must not retype them.
    assert (
        "Never retype these"
        in prompt
    )

    assert (
        "challenge_check_ids"
        in prompt
    )

    assert (
        "precondition_usage"
        in prompt
    )


def test_prompt_correction_section_targets_semantic_proposal(
) -> None:
    prompt = (
        build_phase_b_final_verdict_prompt(
            context=(
                _context()
            ),
            requirements={},
            protocol_correction_feedback=(
                "- type: unknown_clause_support"
            ),
        )
    )

    assert (
        "semantic verdict proposal was rejected"
        in prompt
    )

    assert (
        "unknown_clause_support"
        in prompt
    )


def test_prompt_rejects_blank_correction_feedback(
) -> None:
    import pytest

    with pytest.raises(
        ValueError,
        match="blank",
    ):
        build_phase_b_final_verdict_prompt(
            context=(
                _context()
            ),
            requirements={},
            protocol_correction_feedback=(
                "   "
            ),
        )
