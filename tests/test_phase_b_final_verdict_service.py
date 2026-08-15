"""Fresh final Task Auditor verdict service tests."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

import long_agent_orchestrator.phase_b_final_verdict_service as final_service
from long_agent_orchestrator.audit_result import (
    AuditResultDocument,
    AuditResultSchemaError,
    AuditResultValidationError,
    AuditResultValidationIssue,
    CandidateAuditResult,
    CandidateRequirementAuditResult,
)
from long_agent_orchestrator.audit_result_canonicalization import (
    AuditResultCanonicalizationError,
    parse_semantic_verdict_proposal,
)
from long_agent_orchestrator.audit_result_persistence import (
    AuditResultApplyResult,
)
from long_agent_orchestrator.autonomous_invocation import (
    AutonomousInvocationService,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.phase_b_final_verdict_service import (
    PhaseBFinalVerdictBindingError,
    PhaseBFinalVerdictInvocationError,
    PhaseBFinalVerdictPrerequisiteError,
    PhaseBFinalVerdictProtocolError,
    PhaseBFinalVerdictService,
)
from long_agent_orchestrator.phase_b_orchestration_service import (
    PhaseBOrchestrationRunResult,
)


def _state() -> AutonomousState:
    return cast(
        AutonomousState,
        SimpleNamespace(
            task_id="task-1",
        ),
    )


def _terminal_orchestration(
    *,
    phase_complete: bool = True,
) -> PhaseBOrchestrationRunResult:
    return cast(
        PhaseBOrchestrationRunResult,
        SimpleNamespace(
            state=_state(),
            phase_complete_requested=(
                phase_complete
            ),
            interaction_count=1,
            recovered_transaction_ids=(),
            committed_transaction_ids=(
                "PBTXN-000001",
            ),
            final_turn=(
                SimpleNamespace(
                    phase_complete=(
                        phase_complete
                    ),
                )
            ),
        ),
    )


def _context(
    *,
    outstanding: tuple[
        str,
        ...
    ] = (),
) -> object:
    return SimpleNamespace(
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
        outstanding_check_ids=(
            outstanding
        ),
        finalized_check_ids=(
            (
                "CHK-000001",
            )
            if not outstanding
            else ()
        ),
        frozen_requirements=(),
        project_snapshot=(
            SimpleNamespace()
        ),
        audit_plan=(
            SimpleNamespace()
        ),
        added_checks=(),
        evidence=(),
        check_results=(),
        executions=(),
    )


def _profile(
    tmp_path: Path,
    *,
    snapshot_id: str = (
        "SNAP-000001"
    ),
) -> object:
    product_view_path = (
        tmp_path
        / "phase-b-product-view"
    )

    product_view_path.mkdir(
        parents=True,
        exist_ok=True,
    )

    return SimpleNamespace(
        project_snapshot_id=(
            snapshot_id
        ),
        product_view=(
            SimpleNamespace(
                path=(
                    product_view_path
                )
            )
        ),
        permission_mode="default",
        allowed_tools=(
            (
                "Read",
                "Glob",
                "Grep",
            )
        ),
        available_tools=(
            (
                "Read",
                "Glob",
                "Grep",
            )
        ),
        safe_mode=True,
        additional_directories=(
            (
                product_view_path,
            )
        ),
        include_environment_capabilities=False,
        working_directory=(
            tmp_path
            / "isolated"
        ),
    )


def _candidate_payload(
) -> dict[str, object]:
    """Auditor semantic verdict proposal consumed by the new pipeline."""

    return {
        "schema_version": 1,
        "requirements": {
            "REQ-001": {
                "automated_verdict": (
                    "insufficient_evidence"
                ),
                "verdict_evidence_ids": [],
                "clause_support": [],
                "verification_constraints": {},
                "evidence_exclusions": [],
                "material_uncertainties": [
                    "Verification is incomplete."
                ],
                "rationale": (
                    "Current Evidence cannot "
                    "satisfy the Verified Gate."
                ),
            }
        },
    }


def _candidate(
) -> CandidateAuditResult:
    """Expected Controller-compiled canonical candidate."""

    return CandidateAuditResult(
        requirements={
            "REQ-001": (
                CandidateRequirementAuditResult(
                    automated_verdict=(
                        "insufficient_evidence"
                    ),
                    material_uncertainties=(
                        "Verification is incomplete.",
                    ),
                    rationale=(
                        "Current Evidence cannot "
                        "satisfy the Verified Gate."
                    ),
                )
            ),
        },
    )


def _authoritative_result(
) -> AuditResultDocument:
    return AuditResultDocument(
        schema_version=1,
        task_id="task-1",
        audit_cycle=1,
        requirement_revision_id=(
            "REQREV-000001"
        ),
        project_snapshot_id=(
            "SNAP-000001"
        ),
        audit_input_fingerprint=(
            "sha256:"
            + "a" * 64
        ),
        audit_plan_fingerprint=(
            "sha256:"
            + "b" * 64
        ),
        requirements={
            "REQ-001": (
                CandidateRequirementAuditResult(
                    automated_verdict=(
                        "insufficient_evidence"
                    ),
                    material_uncertainties=(
                        "Verification is incomplete.",
                    ),
                    rationale=(
                        "Current Evidence cannot "
                        "satisfy the Verified Gate."
                    ),
                )
            )
        },
    )


def _application(
    result: AuditResultDocument,
    tmp_path: Path,
) -> AuditResultApplyResult:
    return cast(
        AuditResultApplyResult,
        SimpleNamespace(
            audit_result=result,
            requirement_state=(
                SimpleNamespace()
            ),
            audit_result_path=(
                tmp_path
                / "audit-result.json"
            ),
            audit_result_created=True,
            requirement_state_changed=True,
        ),
    )


class _FakeInvocation:
    def __init__(
        self,
        *,
        tmp_path: Path,
        structured_output: (
            object | None
        ) = None,
        success: bool = True,
        terminal_reason: str | None = None,
        failure_kind: str | None = None,
    ) -> None:
        self.runtime = (
            SimpleNamespace(
                task_directory=(
                    tmp_path
                    / "task"
                ),
                repository_path=(
                    tmp_path
                    / "repo"
                ),
            )
        )

        self.structured_output = (
            structured_output
        )

        self.success = success
        self.terminal_reason = terminal_reason
        self.failure_kind = failure_kind
        self.calls: list[
            dict[str, object]
        ] = []

    def run(
        self,
        **kwargs: object,
    ) -> object:
        self.calls.append(
            dict(
                kwargs
            )
        )

        return SimpleNamespace(
            state=(
                kwargs[
                    "state"
                ]
            ),
            outcome=(
                SimpleNamespace(
                    result=(
                        SimpleNamespace(
                            success=(
                                self.success
                            ),
                            terminal_reason=(
                                None
                                if self.success
                                else (
                                    self.terminal_reason
                                    or "failed"
                                )
                            ),
                            failure_kind=self.failure_kind,
                            structured_output=(
                                self.structured_output
                            ),
                        )
                    )
                )
            ),
        )


def _service(
    fake: _FakeInvocation,
) -> PhaseBFinalVerdictService:
    return PhaseBFinalVerdictService(
        invocation=cast(
            AutonomousInvocationService,
            fake,
        )
    )


def _install_success_dependencies(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    snapshot_id: str = (
        "SNAP-000001"
    ),
    outstanding: tuple[
        str,
        ...
    ] = (),
) -> tuple[
    list[str],
    AuditResultDocument,
]:
    events: list[
        str
    ] = []

    context = _context(
        outstanding=outstanding
    )

    monkeypatch.setattr(
        final_service,
        "build_phase_b_audit_context",
        lambda **_: context,
    )

    monkeypatch.setattr(
        final_service,
        "parse_frozen_requirement_revision",
        lambda **_: {
            "REQ-001": (
                SimpleNamespace(
                    requirement_id=(
                        "REQ-001"
                    ),
                    required=True,
                    verification=(
                        "auto"
                    ),
                    clause_refs=(),
                )
            )
        },
    )

    monkeypatch.setattr(
        final_service,
        "build_phase_b_invocation_profile",
        lambda **_: (
            _profile(
                tmp_path,
                snapshot_id=(
                    snapshot_id
                ),
            )
        ),
    )

    monkeypatch.setattr(
        final_service,
        "build_phase_b_final_verdict_prompt",
        lambda **_: (
            "FINAL VERDICT PROMPT"
        ),
    )

    monkeypatch.setattr(
        final_service,
        "cleanup_phase_b_product_view",
        lambda **_: (
            events.append(
                "cleanup"
            )
        ),
    )

    result = (
        _authoritative_result()
    )

    def validate(
        **kwargs: object,
    ) -> AuditResultDocument:
        events.append(
            "validate"
        )

        assert (
            kwargs[
                "candidate"
            ]
            == _candidate()
        )

        return result

    monkeypatch.setattr(
        final_service,
        "validate_candidate_audit_result",
        validate,
    )

    def persist(
        **kwargs: object,
    ) -> AuditResultApplyResult:
        events.append(
            "persist"
        )

        assert (
            kwargs[
                "result"
            ]
            == result
        )

        return _application(
            result,
            tmp_path,
        )

    monkeypatch.setattr(
        final_service,
        "persist_audit_result_and_apply_requirement_state",
        persist,
    )

    return (
        events,
        result,
    )


def test_final_verdict_uses_fresh_snapshot_only_invocation_and_applies_result(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    fake = _FakeInvocation(
        tmp_path=tmp_path,
        structured_output=(
            _candidate_payload()
        ),
    )

    (
        events,
        expected_result,
    ) = _install_success_dependencies(
        monkeypatch,
        tmp_path,
    )

    result = _service(
        fake
    ).run(
        orchestration=(
            _terminal_orchestration()
        ),
        audit_cycle=1,
        max_turns=7,
    )

    assert (
        result.audit_result
        == expected_result
    )

    assert (
        result.candidate_result
        == _candidate()
    )

    assert (
        result.semantic_proposal
        == parse_semantic_verdict_proposal(
            _candidate_payload()
        )
    )

    assert events == [
        "validate",
        "persist",
        "cleanup",
    ]

    assert (
        len(
            fake.calls
        )
        == 1
    )

    call = fake.calls[
        0
    ]

    assert (
        call[
            "call_kind"
        ]
        == "task_audit_phase_b_final_verdict"
    )

    assert (
        call[
            "node_name"
        ]
        == "task_audit_phase_b_final_verdict"
    )

    assert (
        call[
            "resume_session_id"
        ]
        is None
    )

    assert (
        call[
            "max_turns"
        ]
        == 7
    )

    assert (
        call[
            "safe_mode"
        ]
        is True
    )

    assert (
        call[
            "allowed_tools"
        ]
        == (
            "Read",
            "Glob",
            "Grep",
        )
    )

    assert (
        call[
            "include_environment_capabilities"
        ]
        is False
    )

    assert (
        call[
            "prompt"
        ]
        == "FINAL VERDICT PROMPT"
    )

    schema = cast(
        dict[str, object],
        call[
            "json_schema"
        ],
    )

    assert (
        schema[
            "title"
        ]
        == "SemanticVerdictProposal"
    )


def test_nonterminal_phase_b_is_rejected_before_model_work(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    fake = _FakeInvocation(
        tmp_path=tmp_path,
        structured_output=(
            _candidate_payload()
        ),
    )

    called = False

    def context(
        **_: object,
    ) -> object:
        nonlocal called
        called = True
        return _context()

    monkeypatch.setattr(
        final_service,
        "build_phase_b_audit_context",
        context,
    )

    with pytest.raises(
        PhaseBFinalVerdictPrerequisiteError,
        match="terminal Phase B turn",
    ):
        _service(
            fake
        ).run(
            orchestration=(
                _terminal_orchestration(
                    phase_complete=False
                )
            ),
            audit_cycle=1,
            max_turns=5,
        )

    assert called is False
    assert fake.calls == []


def test_outstanding_check_rejects_before_product_view_and_model(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    fake = _FakeInvocation(
        tmp_path=tmp_path,
        structured_output=(
            _candidate_payload()
        ),
    )

    monkeypatch.setattr(
        final_service,
        "build_phase_b_audit_context",
        lambda **_: (
            _context(
                outstanding=(
                    "CHK-000009",
                )
            )
        ),
    )

    profile_called = False

    def profile(
        **_: object,
    ) -> object:
        nonlocal profile_called
        profile_called = True
        return _profile(
            tmp_path
        )

    monkeypatch.setattr(
        final_service,
        "build_phase_b_invocation_profile",
        profile,
    )

    with pytest.raises(
        PhaseBFinalVerdictPrerequisiteError,
        match="CHK-000009",
    ):
        _service(
            fake
        ).run(
            orchestration=(
                _terminal_orchestration()
            ),
            audit_cycle=1,
            max_turns=5,
        )

    assert (
        profile_called
        is False
    )

    assert fake.calls == []


def test_snapshot_binding_mismatch_fails_before_model_and_cleans(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    fake = _FakeInvocation(
        tmp_path=tmp_path,
        structured_output=(
            _candidate_payload()
        ),
    )

    (
        events,
        _,
    ) = _install_success_dependencies(
        monkeypatch,
        tmp_path,
        snapshot_id=(
            "SNAP-000099"
        ),
    )

    with pytest.raises(
        PhaseBFinalVerdictBindingError,
        match="Project Snapshot",
    ):
        _service(
            fake
        ).run(
            orchestration=(
                _terminal_orchestration()
            ),
            audit_cycle=1,
            max_turns=5,
        )

    assert fake.calls == []

    assert events == [
        "cleanup",
    ]


def test_model_failure_cleans_without_validation_or_persistence(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    fake = _FakeInvocation(
        tmp_path=tmp_path,
        structured_output=None,
        success=False,
    )

    (
        events,
        _,
    ) = _install_success_dependencies(
        monkeypatch,
        tmp_path,
    )

    with pytest.raises(
        PhaseBFinalVerdictInvocationError,
        match="did not complete successfully",
    ):
        _service(
            fake
        ).run(
            orchestration=(
                _terminal_orchestration()
            ),
            audit_cycle=1,
            max_turns=5,
        )

    assert events == [
        "cleanup",
    ]


def test_model_context_limit_failure_reports_failure_kind_first(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    fake = _FakeInvocation(
        tmp_path=tmp_path,
        structured_output=None,
        success=False,
        terminal_reason="api_error",
        failure_kind="context_limit",
    )
    _install_success_dependencies(
        monkeypatch,
        tmp_path,
    )
    with pytest.raises(
        PhaseBFinalVerdictInvocationError,
        match=(
            r"context_limit \(terminal_reason=api_error\)"
        ),
    ):
        _service(
            fake
        ).run(
            orchestration=(
                _terminal_orchestration()
            ),
            audit_cycle=1,
            max_turns=5,
        )


def test_missing_structured_output_cleans_without_application(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    fake = _FakeInvocation(
        tmp_path=tmp_path,
        structured_output=None,
        success=True,
    )

    (
        events,
        _,
    ) = _install_success_dependencies(
        monkeypatch,
        tmp_path,
    )

    with pytest.raises(
        PhaseBFinalVerdictProtocolError,
        match="without structured_output",
    ):
        _service(
            fake
        ).run(
            orchestration=(
                _terminal_orchestration()
            ),
            audit_cycle=1,
            max_turns=5,
        )

    assert events == [
        "cleanup",
    ]


def test_invalid_candidate_protocol_cleans_without_application(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    fake = _FakeInvocation(
        tmp_path=tmp_path,
        structured_output={
            "unexpected": True,
        },
    )

    (
        events,
        _,
    ) = _install_success_dependencies(
        monkeypatch,
        tmp_path,
    )

    with pytest.raises(
        AuditResultSchemaError,
    ):
        _service(
            fake
        ).run(
            orchestration=(
                _terminal_orchestration()
            ),
            audit_cycle=1,
            max_turns=5,
        )

    assert events == [
        "cleanup",
    ]


def test_controller_validation_failure_cleans_and_does_not_persist(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    fake = _FakeInvocation(
        tmp_path=tmp_path,
        structured_output=(
            _candidate_payload()
        ),
    )

    events: list[
        str
    ] = []

    context = _context()

    monkeypatch.setattr(
        final_service,
        "build_phase_b_audit_context",
        lambda **_: context,
    )

    monkeypatch.setattr(
        final_service,
        "parse_frozen_requirement_revision",
        lambda **_: {
            "REQ-001": (
                SimpleNamespace(
                    requirement_id=(
                        "REQ-001"
                    ),
                    required=True,
                    verification=(
                        "auto"
                    ),
                    clause_refs=(),
                )
            )
        },
    )

    monkeypatch.setattr(
        final_service,
        "build_phase_b_invocation_profile",
        lambda **_: (
            _profile(
                tmp_path
            )
        ),
    )

    monkeypatch.setattr(
        final_service,
        "build_phase_b_final_verdict_prompt",
        lambda **_: (
            "FINAL"
        ),
    )

    monkeypatch.setattr(
        final_service,
        "cleanup_phase_b_product_view",
        lambda **_: (
            events.append(
                "cleanup"
            )
        ),
    )

    def reject(
        **_: object,
    ) -> object:
        events.append(
            "validate"
        )

        raise AuditResultValidationError(
            (
                AuditResultValidationIssue(
                    type="mechanical_gate_failed",
                    requirement_id=(
                        "REQ-001"
                    ),
                ),
            )
        )

    monkeypatch.setattr(
        final_service,
        "validate_candidate_audit_result",
        reject,
    )

    monkeypatch.setattr(
        final_service,
        "persist_audit_result_and_apply_requirement_state",
        lambda **_: (
            events.append(
                "PERSIST_MUST_NOT_RUN"
            )
        ),
    )

    with pytest.raises(
        AuditResultValidationError,
        match="mechanical_gate_failed",
    ):
        _service(
            fake
        ).run(
            orchestration=(
                _terminal_orchestration()
            ),
            audit_cycle=1,
            max_turns=5,
        )

    assert events == [
        "validate",
        "cleanup",
    ]


@pytest.mark.parametrize(
    "value",
    [
        0,
        -1,
        True,
    ],
)
def test_max_turns_must_be_positive_integer(
    tmp_path: Path,
    value: object,
) -> None:
    fake = _FakeInvocation(
        tmp_path=tmp_path,
        structured_output=(
            _candidate_payload()
        ),
    )

    with pytest.raises(
        ValueError,
        match="positive integer",
    ):
        _service(
            fake
        ).run(
            orchestration=(
                _terminal_orchestration()
            ),
            audit_cycle=1,
            max_turns=cast(
                int,
                value,
            ),
        )


def test_invalid_semantic_selection_cleans_without_validation_or_persistence(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A fail-closed canonicalization rejection never reaches persistence."""

    fake = _FakeInvocation(
        tmp_path=tmp_path,
        structured_output={
            "schema_version": 1,
            "requirements": {
                "REQ-001": {
                    "automated_verdict": (
                        "verified"
                    ),
                    "verdict_evidence_ids": [
                        "EVID-999999",
                    ],
                    "clause_support": [],
                    "verification_constraints": {},
                    "evidence_exclusions": [],
                    "material_uncertainties": [],
                    "rationale": (
                        "Unknown Evidence selection."
                    ),
                }
            },
        },
    )

    (
        events,
        _,
    ) = _install_success_dependencies(
        monkeypatch,
        tmp_path,
    )

    with pytest.raises(
        AuditResultCanonicalizationError,
        match=(
            "unknown_evidence_reference"
        ),
    ):
        _service(
            fake
        ).run(
            orchestration=(
                _terminal_orchestration()
            ),
            audit_cycle=1,
            max_turns=5,
        )

    assert events == [
        "cleanup",
    ]
