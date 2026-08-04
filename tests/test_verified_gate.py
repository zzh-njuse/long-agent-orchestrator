"""Controller task-level Verified Gate tests."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Literal, cast

import pytest

import long_agent_orchestrator.verified_gate as gate
from long_agent_orchestrator.audit_result import (
    AuditResultDocument,
    CandidateRequirementAuditResult,
)
from long_agent_orchestrator.requirement_contract_runtime import (
    ParsedRequirement,
)
from long_agent_orchestrator.requirement_state import (
    RequirementStateDocument,
    RequirementStateEntry,
    calculate_final_status,
)
from long_agent_orchestrator.verified_gate import (
    VerifiedGateConsistencyError,
    VerifiedGateContextError,
    VerifiedGateNotApplicableError,
    evaluate_verified_gate,
)


def _requirement(
    requirement_id: str,
    *,
    required: bool,
    verification: Literal[
        "auto",
        "manual",
        "hybrid",
    ],
) -> ParsedRequirement:
    return cast(
        ParsedRequirement,
        SimpleNamespace(
            requirement_id=(
                requirement_id
            ),
            required=required,
            verification=verification,
        ),
    )


def _state_entry(
    requirement_id: str,
    *,
    required: bool,
    verification: Literal[
        "auto",
        "manual",
        "hybrid",
    ],
    automated_status: Literal[
        "pending",
        "verified",
        "confirmed_gap",
        "insufficient_evidence",
        "not_required",
    ],
    human_status: Literal[
        "pending",
        "verified",
        "rejected",
        "not_required",
    ],
) -> RequirementStateEntry:
    return RequirementStateEntry(
        requirement_id=(
            requirement_id
        ),
        required=required,
        verification=verification,
        automated_status=(
            automated_status
        ),
        human_status=(
            human_status
        ),
        final_status=(
            calculate_final_status(
                verification=verification,
                automated_status=(
                    automated_status
                ),
                human_status=(
                    human_status
                ),
            )
        ),
    )


def _state(
    entries: tuple[
        RequirementStateEntry,
        ...
    ],
    *,
    revision: str = (
        "REQREV-000001"
    ),
    snapshot: str = (
        "SNAP-000001"
    ),
    audit_cycle: int = 1,
) -> RequirementStateDocument:
    return RequirementStateDocument(
        schema_version=1,
        requirement_revision_id=(
            revision
        ),
        project_snapshot_id=(
            snapshot
        ),
        audit_cycle=(
            audit_cycle
        ),
        requirements={
            entry.requirement_id: entry
            for entry in sorted(
                entries,
                key=lambda item: (
                    item.requirement_id
                ),
            )
        },
    )


def _audit_result(
    verdicts: dict[
        str,
        Literal[
            "verified",
            "confirmed_gap",
            "insufficient_evidence",
            "not_required",
        ],
    ],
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
            requirement_id: (
                CandidateRequirementAuditResult(
                    automated_verdict=(
                        verdict
                    ),
                    rationale=(
                        "Authoritative final "
                        "Task Auditor verdict."
                    ),
                )
            )
            for (
                requirement_id,
                verdict,
            ) in sorted(
                verdicts.items()
            )
        },
    )


def _context() -> object:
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
    )


def _install(
    monkeypatch: pytest.MonkeyPatch,
    *,
    requirements: dict[
        str,
        ParsedRequirement,
    ],
    result: AuditResultDocument,
    state: RequirementStateDocument,
    active_revision: str = (
        "REQREV-000001"
    ),
    context: object | None = None,
) -> list[str]:
    events: list[
        str
    ] = []

    monkeypatch.setattr(
        gate,
        "load_active_requirement_revision",
        lambda **_: (
            (
                SimpleNamespace(
                    requirement_revision_id=(
                        active_revision
                    )
                ),
                SimpleNamespace(),
            )
        ),
    )

    def build_context(
        **_: object,
    ) -> object:
        events.append(
            "context"
        )

        return (
            _context()
            if context is None
            else context
        )

    monkeypatch.setattr(
        gate,
        "build_phase_b_audit_context",
        build_context,
    )

    monkeypatch.setattr(
        gate,
        "parse_frozen_requirement_revision",
        lambda **_: (
            requirements
        ),
    )

    monkeypatch.setattr(
        gate,
        "load_audit_result",
        lambda **_: result,
    )

    def revalidate(
        **kwargs: object,
    ) -> AuditResultDocument:
        events.append(
            "revalidate"
        )

        candidate = kwargs[
            "candidate"
        ]

        assert (
            candidate.requirements
            == result.requirements
        )

        return result

    monkeypatch.setattr(
        gate,
        "validate_candidate_audit_result",
        revalidate,
    )

    monkeypatch.setattr(
        gate,
        "load_requirement_state",
        lambda **_: state,
    )

    return events


def test_all_required_verified_allows_completion(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    requirements = {
        "REQ-001": (
            _requirement(
                "REQ-001",
                required=True,
                verification="auto",
            )
        ),
        "REQ-002": (
            _requirement(
                "REQ-002",
                required=True,
                verification="hybrid",
            )
        ),
    }

    result = _audit_result(
        {
            "REQ-001": "verified",
            "REQ-002": "verified",
        }
    )

    state = _state(
        (
            _state_entry(
                "REQ-001",
                required=True,
                verification="auto",
                automated_status=(
                    "verified"
                ),
                human_status=(
                    "not_required"
                ),
            ),
            _state_entry(
                "REQ-002",
                required=True,
                verification="hybrid",
                automated_status=(
                    "verified"
                ),
                human_status=(
                    "verified"
                ),
            ),
        )
    )

    events = _install(
        monkeypatch,
        requirements=requirements,
        result=result,
        state=state,
    )

    decision = (
        evaluate_verified_gate(
            repository_path=(
                tmp_path
                / "repo"
            ),
            task_directory=(
                tmp_path
                / "task"
            ),
            audit_cycle=1,
            expected_task_id=(
                "task-1"
            ),
        )
    )

    assert (
        decision.status
        == "allowed"
    )

    assert (
        decision.completion_allowed
        is True
    )

    assert (
        decision.blocking_requirement_ids
        == ()
    )

    assert (
        decision.pending_requirement_ids
        == ()
    )

    assert events == [
        "context",
        "revalidate",
    ]


def test_blocked_required_requirement_has_precedence_over_pending(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    requirements = {
        "REQ-001": (
            _requirement(
                "REQ-001",
                required=True,
                verification="auto",
            )
        ),
        "REQ-002": (
            _requirement(
                "REQ-002",
                required=True,
                verification="manual",
            )
        ),
    }

    result = _audit_result(
        {
            "REQ-001": (
                "confirmed_gap"
            ),
            "REQ-002": (
                "not_required"
            ),
        }
    )

    state = _state(
        (
            _state_entry(
                "REQ-001",
                required=True,
                verification="auto",
                automated_status=(
                    "confirmed_gap"
                ),
                human_status=(
                    "not_required"
                ),
            ),
            _state_entry(
                "REQ-002",
                required=True,
                verification="manual",
                automated_status=(
                    "not_required"
                ),
                human_status=(
                    "pending"
                ),
            ),
        )
    )

    _install(
        monkeypatch,
        requirements=requirements,
        result=result,
        state=state,
    )

    decision = (
        evaluate_verified_gate(
            repository_path=(
                tmp_path
            ),
            task_directory=(
                tmp_path
            ),
            audit_cycle=1,
            expected_task_id="task-1",
        )
    )

    assert (
        decision.status
        == "blocked"
    )

    assert (
        decision.completion_allowed
        is False
    )

    assert (
        decision.blocking_requirement_ids
        == (
            "REQ-001",
        )
    )

    assert (
        decision.pending_requirement_ids
        == (
            "REQ-002",
        )
    )


def test_pending_human_requirement_produces_pending_gate(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    requirements = {
        "REQ-001": (
            _requirement(
                "REQ-001",
                required=True,
                verification="hybrid",
            )
        )
    }

    result = _audit_result(
        {
            "REQ-001": "verified",
        }
    )

    state = _state(
        (
            _state_entry(
                "REQ-001",
                required=True,
                verification="hybrid",
                automated_status=(
                    "verified"
                ),
                human_status=(
                    "pending"
                ),
            ),
        )
    )

    _install(
        monkeypatch,
        requirements=requirements,
        result=result,
        state=state,
    )

    decision = (
        evaluate_verified_gate(
            repository_path=tmp_path,
            task_directory=tmp_path,
            audit_cycle=1,
            expected_task_id="task-1",
        )
    )

    assert (
        decision.status
        == "pending"
    )

    assert (
        decision.pending_requirement_ids
        == (
            "REQ-001",
        )
    )


def test_optional_blocker_does_not_block_task_completion(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    requirements = {
        "REQ-001": (
            _requirement(
                "REQ-001",
                required=True,
                verification="auto",
            )
        ),
        "REQ-002": (
            _requirement(
                "REQ-002",
                required=False,
                verification="auto",
            )
        ),
    }

    result = _audit_result(
        {
            "REQ-001": "verified",
            "REQ-002": (
                "confirmed_gap"
            ),
        }
    )

    state = _state(
        (
            _state_entry(
                "REQ-001",
                required=True,
                verification="auto",
                automated_status=(
                    "verified"
                ),
                human_status=(
                    "not_required"
                ),
            ),
            _state_entry(
                "REQ-002",
                required=False,
                verification="auto",
                automated_status=(
                    "confirmed_gap"
                ),
                human_status=(
                    "not_required"
                ),
            ),
        )
    )

    _install(
        monkeypatch,
        requirements=requirements,
        result=result,
        state=state,
    )

    decision = (
        evaluate_verified_gate(
            repository_path=tmp_path,
            task_directory=tmp_path,
            audit_cycle=1,
            expected_task_id="task-1",
        )
    )

    assert (
        decision.status
        == "allowed"
    )

    assert (
        decision.blocking_requirement_ids
        == ()
    )


def test_no_active_revision_is_not_vnext_gate(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(
        gate,
        "load_active_requirement_revision",
        lambda **_: None,
    )

    context_called = False

    def context(
        **_: object,
    ) -> object:
        nonlocal context_called
        context_called = True
        return _context()

    monkeypatch.setattr(
        gate,
        "build_phase_b_audit_context",
        context,
    )

    with pytest.raises(
        VerifiedGateNotApplicableError,
        match="active",
    ):
        evaluate_verified_gate(
            repository_path=tmp_path,
            task_directory=tmp_path,
            audit_cycle=1,
            expected_task_id="task-1",
        )

    assert (
        context_called
        is False
    )


def test_active_revision_must_match_audited_revision(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    requirements = {
        "REQ-001": (
            _requirement(
                "REQ-001",
                required=True,
                verification="auto",
            )
        )
    }

    result = _audit_result(
        {
            "REQ-001": "verified",
        }
    )

    state = _state(
        (
            _state_entry(
                "REQ-001",
                required=True,
                verification="auto",
                automated_status=(
                    "verified"
                ),
                human_status=(
                    "not_required"
                ),
            ),
        )
    )

    events = _install(
        monkeypatch,
        requirements=requirements,
        result=result,
        state=state,
        active_revision=(
            "REQREV-000002"
        ),
    )

    with pytest.raises(
        VerifiedGateContextError,
        match="active Requirement Revision",
    ):
        evaluate_verified_gate(
            repository_path=tmp_path,
            task_directory=tmp_path,
            audit_cycle=1,
            expected_task_id="task-1",
        )

    assert events == [
        "context",
    ]


def test_persisted_result_must_equal_revalidated_result(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    requirements = {
        "REQ-001": (
            _requirement(
                "REQ-001",
                required=True,
                verification="auto",
            )
        )
    }

    persisted = _audit_result(
        {
            "REQ-001": "verified",
        }
    )

    state = _state(
        (
            _state_entry(
                "REQ-001",
                required=True,
                verification="auto",
                automated_status=(
                    "verified"
                ),
                human_status=(
                    "not_required"
                ),
            ),
        )
    )

    _install(
        monkeypatch,
        requirements=requirements,
        result=persisted,
        state=state,
    )

    different = persisted.model_copy(
        update={
            "audit_plan_fingerprint": (
                "sha256:"
                + "c" * 64
            )
        }
    )

    monkeypatch.setattr(
        gate,
        "validate_candidate_audit_result",
        lambda **_: different,
    )

    with pytest.raises(
        VerifiedGateConsistencyError,
        match="revalidated",
    ):
        evaluate_verified_gate(
            repository_path=tmp_path,
            task_directory=tmp_path,
            audit_cycle=1,
            expected_task_id="task-1",
        )


def test_requirement_state_identity_must_match_current_audit(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    requirements = {
        "REQ-001": (
            _requirement(
                "REQ-001",
                required=True,
                verification="auto",
            )
        )
    }

    result = _audit_result(
        {
            "REQ-001": "verified",
        }
    )

    state = _state(
        (
            _state_entry(
                "REQ-001",
                required=True,
                verification="auto",
                automated_status=(
                    "verified"
                ),
                human_status=(
                    "not_required"
                ),
            ),
        ),
        snapshot="SNAP-000099",
    )

    _install(
        monkeypatch,
        requirements=requirements,
        result=result,
        state=state,
    )

    with pytest.raises(
        VerifiedGateContextError,
        match="Requirement State",
    ):
        evaluate_verified_gate(
            repository_path=tmp_path,
            task_directory=tmp_path,
            audit_cycle=1,
            expected_task_id="task-1",
        )


def test_requirement_sets_must_match(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    requirements = {
        "REQ-001": (
            _requirement(
                "REQ-001",
                required=True,
                verification="auto",
            )
        ),
        "REQ-002": (
            _requirement(
                "REQ-002",
                required=False,
                verification="auto",
            )
        ),
    }

    result = _audit_result(
        {
            "REQ-001": "verified",
        }
    )

    state = _state(
        (
            _state_entry(
                "REQ-001",
                required=True,
                verification="auto",
                automated_status=(
                    "verified"
                ),
                human_status=(
                    "not_required"
                ),
            ),
        )
    )

    _install(
        monkeypatch,
        requirements=requirements,
        result=result,
        state=state,
    )

    with pytest.raises(
        VerifiedGateConsistencyError,
        match="same Requirement set",
    ):
        evaluate_verified_gate(
            repository_path=tmp_path,
            task_directory=tmp_path,
            audit_cycle=1,
            expected_task_id="task-1",
        )


def test_state_required_flag_must_match_frozen_requirement(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    requirements = {
        "REQ-001": (
            _requirement(
                "REQ-001",
                required=True,
                verification="auto",
            )
        )
    }

    result = _audit_result(
        {
            "REQ-001": (
                "confirmed_gap"
            ),
        }
    )

    state = _state(
        (
            _state_entry(
                "REQ-001",
                required=False,
                verification="auto",
                automated_status=(
                    "confirmed_gap"
                ),
                human_status=(
                    "not_required"
                ),
            ),
        )
    )

    _install(
        monkeypatch,
        requirements=requirements,
        result=result,
        state=state,
    )

    with pytest.raises(
        VerifiedGateConsistencyError,
        match="required flag",
    ):
        evaluate_verified_gate(
            repository_path=tmp_path,
            task_directory=tmp_path,
            audit_cycle=1,
            expected_task_id="task-1",
        )


def test_state_verification_mode_must_match_frozen_requirement(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    requirements = {
        "REQ-001": (
            _requirement(
                "REQ-001",
                required=True,
                verification="hybrid",
            )
        )
    }

    result = _audit_result(
        {
            "REQ-001": "verified",
        }
    )

    state = _state(
        (
            _state_entry(
                "REQ-001",
                required=True,
                verification="auto",
                automated_status=(
                    "verified"
                ),
                human_status=(
                    "not_required"
                ),
            ),
        )
    )

    _install(
        monkeypatch,
        requirements=requirements,
        result=result,
        state=state,
    )

    with pytest.raises(
        VerifiedGateConsistencyError,
        match="verification mode",
    ):
        evaluate_verified_gate(
            repository_path=tmp_path,
            task_directory=tmp_path,
            audit_cycle=1,
            expected_task_id="task-1",
        )


def test_mutable_automated_status_cannot_diverge_from_audit_result(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    requirements = {
        "REQ-001": (
            _requirement(
                "REQ-001",
                required=True,
                verification="auto",
            )
        )
    }

    result = _audit_result(
        {
            "REQ-001": (
                "confirmed_gap"
            ),
        }
    )

    state = _state(
        (
            _state_entry(
                "REQ-001",
                required=True,
                verification="auto",
                automated_status=(
                    "verified"
                ),
                human_status=(
                    "not_required"
                ),
            ),
        )
    )

    _install(
        monkeypatch,
        requirements=requirements,
        result=result,
        state=state,
    )

    with pytest.raises(
        VerifiedGateConsistencyError,
        match="automated status",
    ):
        evaluate_verified_gate(
            repository_path=tmp_path,
            task_directory=tmp_path,
            audit_cycle=1,
            expected_task_id="task-1",
        )


@pytest.mark.parametrize(
    "audit_cycle",
    [
        0,
        -1,
        True,
    ],
)
def test_audit_cycle_must_be_positive_integer(
    tmp_path: Path,
    audit_cycle: object,
) -> None:
    with pytest.raises(
        ValueError,
        match="positive integer",
    ):
        evaluate_verified_gate(
            repository_path=tmp_path,
            task_directory=tmp_path,
            audit_cycle=cast(
                int,
                audit_cycle,
            ),
            expected_task_id="task-1",
        )
