"""Incremental Human Verification protocol regression coverage.

Covers the required incremental Human Verification semantics:

- partial submissions (any non-empty subset of the active HVRQ);
- the ``deferred`` Human Requirement decision;
- durable incremental progress across submissions and restarts;
- append-only submission history with fail-closed conflict handling;
- rejection routing into the existing Requirement/Repair authority;
- no reuse of Human Verification decisions across Audit Cycles;
- legacy complete single-shot compatibility.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

import long_agent_orchestrator.cli as cli
import long_agent_orchestrator.repair_request as repair_request_module
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
    save_autonomous_state,
)
from long_agent_orchestrator.evidence_store import (
    list_evidence,
)
from long_agent_orchestrator.human_verification_application import (
    apply_human_verification_response,
)
from long_agent_orchestrator.human_verification_request import (
    create_human_verification_request,
    load_human_verification_request,
)
from long_agent_orchestrator.human_verification_response import (
    HumanVerificationResponseDocument,
    HumanVerificationResponseEntry,
    HumanVerificationSubmissionDocument,
    load_human_verification_response,
    load_human_verification_submissions,
    persist_human_verification_response,
    reconcile_human_verification_response,
)
from long_agent_orchestrator.human_verification_runtime import (
    HumanVerificationWaitingResult,
    handle_human_verification_waiting_input,
)
from long_agent_orchestrator.repair_budget import (
    repair_budget_exhausted,
)
from long_agent_orchestrator.repair_request import (
    create_repair_request,
    list_repair_requests,
)
from long_agent_orchestrator.requirement_state import (
    RequirementStateDocument,
    RequirementStateEntry,
    load_requirement_state,
    required_blocking_requirement_ids,
    required_pending_requirement_ids,
    save_requirement_state,
)
from long_agent_orchestrator.task_audit_runtime_decision import (
    TaskAuditRuntimeDecision,
)

_REQREV = "REQREV-000001"
_SNAP = "SNAP-000001"
_REQUIREMENT_IDS = (
    "REQ-UI-001",
    "REQ-UI-002",
    "REQ-UI-003",
)


# ══════════════════════════════════════════════════════════════════
# Shared builders
# ══════════════════════════════════════════════════════════════════


def _requirement_state(
    *,
    audit_cycle: int = 1,
    project_snapshot_id: str = _SNAP,
    requirement_ids: tuple[str, ...] = _REQUIREMENT_IDS,
) -> RequirementStateDocument:
    return RequirementStateDocument(
        schema_version=1,
        requirement_revision_id=_REQREV,
        project_snapshot_id=project_snapshot_id,
        audit_cycle=audit_cycle,
        requirements={
            requirement_id: RequirementStateEntry(
                requirement_id=requirement_id,
                required=True,
                verification="manual",
                automated_status="not_required",
                human_status="pending",
                final_status="pending",
            )
            for requirement_id in requirement_ids
        },
    )


def _waiting_state(
    *,
    audit_cycle: int = 1,
    max_audit_repair_rounds: int = 3,
) -> AutonomousState:
    return AutonomousState(
        task_id="task-1",
        repository_path="/tmp/repo",
        task_description=(
            "incremental human verification"
        ),
        base_commit="abc123",
        status="waiting_input",
        plan_required=True,
        handoff_ready=False,
        last_stage_result=(
            "human_verification_pending_input"
        ),
        pending_input_type=(
            "requirement_verification"
        ),
        pending_human_verification_cycle=(
            audit_cycle
        ),
        max_audit_repair_rounds=(
            max_audit_repair_rounds
        ),
    )


def _setup_task(
    tmp_path: Path,
    *,
    audit_cycle: int = 1,
    max_audit_repair_rounds: int = 3,
    project_snapshot_id: str = _SNAP,
    requirement_ids: tuple[str, ...] = _REQUIREMENT_IDS,
) -> tuple[Path, Path]:
    """Create one durable waiting task with a real HVRQ."""

    state_root = tmp_path / "state"

    task_directory = cli._task_directory(
        state_root,
        "task-1",
    )

    task_directory.mkdir(parents=True)

    save_autonomous_state(
        _waiting_state(
            audit_cycle=audit_cycle,
            max_audit_repair_rounds=(
                max_audit_repair_rounds
            ),
        ),
        task_directory,
    )

    cycle_directory = (
        task_directory
        / "audit"
        / f"cycle-{audit_cycle:03d}"
    )

    cycle_directory.mkdir(parents=True)

    save_requirement_state(
        task_directory=task_directory,
        state=_requirement_state(
            audit_cycle=audit_cycle,
            project_snapshot_id=(
                project_snapshot_id
            ),
            requirement_ids=requirement_ids,
        ),
    )

    decision = TaskAuditRuntimeDecision(
        action="human_required",
        task_id="task-1",
        audit_cycle=audit_cycle,
        requirement_revision_id=_REQREV,
        project_snapshot_id=(
            project_snapshot_id
        ),
        blocking_requirement_ids=(),
        pending_requirement_ids=(
            requirement_ids
        ),
    )

    create_human_verification_request(
        task_directory=task_directory,
        decision=decision,
        now_fn=lambda: (
            "2026-08-19T09:00:00+00:00"
        ),
    )

    return state_root, task_directory


def _verify_argv(
    state_root: Path,
    decisions: dict[str, str],
    summaries: dict[str, str],
) -> list[str]:
    argv = [
        "autonomous-verify",
        "--task-id",
        "task-1",
        "--state-root",
        str(state_root),
    ]

    for requirement_id, status in (
        decisions.items()
    ):
        argv.extend(
            [
                "--decision",
                f"{requirement_id}={status}",
            ]
        )

    for requirement_id, summary in (
        summaries.items()
    ):
        argv.extend(
            [
                "--summary",
                f"{requirement_id}={summary}",
            ]
        )

    return argv


def _submit(
    state_root: Path,
    submissions: dict[str, tuple[str, str]],
) -> int:
    """Submit one partial verification through the real CLI."""

    decisions = {
        requirement_id: status
        for requirement_id, (status, _summary) in (
            submissions.items()
        )
    }

    summaries = {
        requirement_id: summary
        for requirement_id, (_status, summary) in (
            submissions.items()
        )
    }

    return cli.main(
        _verify_argv(
            state_root,
            decisions,
            summaries,
        )
    )


def _submit_at_artifact_layer(
    task_directory: Path,
    submissions: dict[str, tuple[str, str]],
) -> None:
    """Persist one partial submission directly at the artifact layer."""

    request = load_human_verification_request(
        task_directory=task_directory,
        audit_cycle=1,
        expected_task_id="task-1",
    )

    entries = tuple(
        HumanVerificationResponseEntry(
            requirement_id=requirement_id,
            status=status,
            summary=summary,
        )
        for requirement_id, (status, summary) in (
            sorted(submissions.items())
        )
    )

    persist_human_verification_response(
        task_directory=task_directory,
        document=HumanVerificationResponseDocument(
            schema_version=1,
            request_id=request.request_id,
            task_id=request.task_id,
            audit_cycle=request.audit_cycle,
            requirement_revision_id=(
                request.requirement_revision_id
            ),
            project_snapshot_id=(
                request.project_snapshot_id
            ),
            responses=entries,
            created_at=(
                "2026-08-19T10:00:00+00:00"
            ),
        ),
    )


def _resume_argv(state_root: Path) -> list[str]:
    return [
        "autonomous-resume",
        "--task-id",
        "task-1",
        "--state-root",
        str(state_root),
    ]


def _patch_resume_preconditions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Let resume reach the waiting/completion seams without a real repo."""

    monkeypatch.setattr(
        cli,
        "_validate_repository",
        lambda *_args, **_kwargs: "abc123",
    )

    monkeypatch.setattr(
        cli,
        "_validate_plan_state_progress_consistency",
        lambda **_kwargs: None,
    )

    monkeypatch.setattr(
        cli,
        "_resolve_claude_executable",
        lambda *_args: "fake-claude",
    )


def _forbid_generic_waiting_handler(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fail the test if the generic Development handler is ever reached."""

    def forbidden_generic_handler(
        **_kwargs: object,
    ) -> object:
        raise AssertionError(
            "generic handle_waiting_input must "
            "not receive requirement_verification"
        )

    monkeypatch.setattr(
        cli,
        "handle_waiting_input",
        forbidden_generic_handler,
    )


class _ScriptedCompletionAudit:
    """Fake _run_completion_audit_once returning a scripted state."""

    def __init__(
        self,
        *,
        result_state_factory: object,
    ) -> None:
        self.result_state_factory = (
            result_state_factory
        )

        self.calls: list[AutonomousState] = []

    def __call__(
        self,
        *,
        state: AutonomousState,
        task_directory: Path,
        repository_path: Path,
        claude_executable: str,
        max_turns: int,
        human_wait_minutes: int,
    ) -> tuple[AutonomousState, None]:
        self.calls.append(
            state.model_copy(deep=True)
        )

        return (
            self.result_state_factory(state),
            None,
        )


def _completed_from(
    state: AutonomousState,
) -> AutonomousState:
    completed = state.model_copy(
        deep=True
    )

    completed.status = "completed"
    completed.handoff_ready = True
    completed.last_stage_result = (
        "task_complete"
    )

    return completed


def _load_response(
    task_directory: Path,
) -> HumanVerificationResponseDocument:
    return load_human_verification_response(
        task_directory=task_directory,
        audit_cycle=1,
        expected_task_id="task-1",
    )


def _waiting(
    task_directory: Path,
) -> HumanVerificationWaitingResult:
    return handle_human_verification_waiting_input(
        task_directory=task_directory,
        task_id="task-1",
        audit_cycle=1,
    )


def _requirement_state_loaded(
    task_directory: Path,
) -> RequirementStateDocument:
    return load_requirement_state(
        task_directory=task_directory
    )


def _submissions(
    task_directory: Path,
) -> tuple[HumanVerificationSubmissionDocument, ...]:
    return load_human_verification_submissions(
        task_directory=task_directory,
        audit_cycle=1,
        expected_task_id="task-1",
    )


# ══════════════════════════════════════════════════════════════════
# TEST 1 — partial submission of exactly one verified Requirement
# ══════════════════════════════════════════════════════════════════


def test_partial_single_verified_submission_is_accepted(
    tmp_path: Path,
) -> None:
    state_root, task_directory = _setup_task(
        tmp_path
    )

    exit_code = _submit(
        state_root,
        {
            "REQ-UI-001": (
                "verified",
                "Checked the layout manually.",
            ),
        },
    )

    assert exit_code == 0

    response = _load_response(
        task_directory
    )

    assert tuple(
        (item.requirement_id, item.status)
        for item in response.responses
    ) == (
        ("REQ-UI-001", "verified"),
    )


# ══════════════════════════════════════════════════════════════════
# TEST 2 — omitted Requirements stay unresolved; task keeps waiting
# ══════════════════════════════════════════════════════════════════


def test_omitted_requirements_remain_unresolved_and_task_waits(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_root, task_directory = _setup_task(
        tmp_path
    )

    _submit(
        state_root,
        {
            "REQ-UI-001": (
                "verified",
                "Checked the layout manually.",
            ),
        },
    )

    _patch_resume_preconditions(
        monkeypatch
    )

    _forbid_generic_waiting_handler(
        monkeypatch
    )

    exit_code = cli.main(
        _resume_argv(state_root)
    )

    assert exit_code == 1

    reloaded = load_autonomous_state(
        task_directory
    )

    assert reloaded is not None
    assert reloaded.status == "waiting_input"

    assert (
        reloaded.pending_input_type
        == "requirement_verification"
    )

    assert (
        reloaded
        .pending_human_verification_cycle
        == 1
    )

    state = _requirement_state_loaded(
        task_directory
    )

    assert (
        state.requirements[
            "REQ-UI-001"
        ].human_status
        == "verified"
    )

    for requirement_id in (
        "REQ-UI-002",
        "REQ-UI-003",
    ):
        assert (
            state.requirements[
                requirement_id
            ].human_status
            == "pending"
        )

        assert (
            state.requirements[
                requirement_id
            ].final_status
            == "pending"
        )


# ══════════════════════════════════════════════════════════════════
# TEST 3 — a later process/resume sees the prior partial decision
# ══════════════════════════════════════════════════════════════════


def test_restart_sees_previously_submitted_partial_decision(
    tmp_path: Path,
) -> None:
    state_root, task_directory = _setup_task(
        tmp_path
    )

    _submit(
        state_root,
        {
            "REQ-UI-001": (
                "verified",
                "Checked the layout manually.",
            ),
        },
    )

    # A brand-new process derives everything from durable artifacts.
    reconciled = (
        reconcile_human_verification_response(
            task_directory=task_directory,
            audit_cycle=1,
            expected_task_id="task-1",
        )
    )

    assert reconciled is not None

    assert tuple(
        item.requirement_id
        for item in reconciled.responses
    ) == (
        "REQ-UI-001",
    )

    submissions = _submissions(
        task_directory
    )

    assert len(submissions) == 1
    assert submissions[0].submission_seq == 1

    result = _waiting(task_directory)

    assert result.action == "waiting"
    assert result.application is not None

    state = _requirement_state_loaded(
        task_directory
    )

    assert (
        state.requirements[
            "REQ-UI-001"
        ].human_status
        == "verified"
    )


# ══════════════════════════════════════════════════════════════════
# TEST 4 — later incremental verified submission is accepted
# ══════════════════════════════════════════════════════════════════


def test_later_incremental_verified_submission_is_accepted(
    tmp_path: Path,
) -> None:
    state_root, task_directory = _setup_task(
        tmp_path
    )

    _submit(
        state_root,
        {
            "REQ-UI-001": (
                "verified",
                "Checked the layout manually.",
            ),
        },
    )

    _waiting(task_directory)

    exit_code = _submit(
        state_root,
        {
            "REQ-UI-002": (
                "verified",
                "Checked the toolbar too.",
            ),
        },
    )

    assert exit_code == 0

    response = _load_response(
        task_directory
    )

    assert tuple(
        (item.requirement_id, item.status)
        for item in response.responses
    ) == (
        ("REQ-UI-001", "verified"),
        ("REQ-UI-002", "verified"),
    )

    assert len(_submissions(task_directory)) == 2

    # Not yet applied by any resume.
    state = _requirement_state_loaded(
        task_directory
    )

    assert (
        state.requirements[
            "REQ-UI-002"
        ].human_status
        == "pending"
    )

    _waiting(task_directory)

    state = _requirement_state_loaded(
        task_directory
    )

    assert (
        state.requirements[
            "REQ-UI-001"
        ].human_status
        == "verified"
    )

    assert (
        state.requirements[
            "REQ-UI-002"
        ].human_status
        == "verified"
    )


# ══════════════════════════════════════════════════════════════════
# TEST 5 — all Requirements verified across submissions resolve
# ══════════════════════════════════════════════════════════════════


def test_all_verified_across_submissions_resolves_and_completes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_root, task_directory = _setup_task(
        tmp_path
    )

    _submit(
        state_root,
        {
            "REQ-UI-001": (
                "verified",
                "Layout OK.",
            ),
        },
    )

    result_1 = _waiting(
        task_directory
    )

    assert result_1.action == "waiting"

    _submit(
        state_root,
        {
            "REQ-UI-002": (
                "verified",
                "Toolbar OK.",
            ),
            "REQ-UI-003": (
                "verified",
                "Dialog OK.",
            ),
        },
    )

    result_2 = _waiting(
        task_directory
    )

    assert result_2.action == "resolved"
    assert result_2.should_continue is True

    # The full explicit-resume flow completes through the normal
    # completion authority.
    _patch_resume_preconditions(
        monkeypatch
    )

    audit = _ScriptedCompletionAudit(
        result_state_factory=_completed_from,
    )

    monkeypatch.setattr(
        cli,
        "_run_completion_audit_once",
        audit,
    )

    exit_code = cli.main(
        _resume_argv(state_root)
    )

    assert exit_code == 0

    reloaded = load_autonomous_state(
        task_directory
    )

    assert reloaded is not None
    assert reloaded.status == "completed"

    assert (
        reloaded.last_stage_result
        == "task_complete"
    )

    evidence = list_evidence(
        task_directory=task_directory,
        audit_cycle=1,
    )

    assert len(evidence) == 3

    assert all(
        item.result == "supports"
        for item in evidence
    )


# ══════════════════════════════════════════════════════════════════
# TEST 6 — deferred is durable, satisfies nothing, triggers nothing
# ══════════════════════════════════════════════════════════════════


def test_deferred_is_durable_and_satisfies_nothing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_root, task_directory = _setup_task(
        tmp_path
    )

    exit_code = _submit(
        state_root,
        {
            "REQ-UI-001": (
                "deferred",
                "Upstream layout blocker "
                "prevents reliable checking.",
            ),
        },
    )

    assert exit_code == 0

    response = _load_response(
        task_directory
    )

    assert (
        response.responses[0].status
        == "deferred"
    )

    submissions = _submissions(
        task_directory
    )

    assert (
        submissions[0].responses[0].status
        == "deferred"
    )

    result = _waiting(task_directory)

    assert result.action == "waiting"

    # Deferred creates neither positive nor negative Human Evidence.
    assert (
        list_evidence(
            task_directory=task_directory,
            audit_cycle=1,
        )
        == ()
    )

    state = _requirement_state_loaded(
        task_directory
    )

    assert (
        state.requirements[
            "REQ-UI-001"
        ].human_status
        == "pending"
    )

    assert (
        state.requirements[
            "REQ-UI-001"
        ].final_status
        == "pending"
    )

    # The task keeps waiting on the dedicated seam.
    _patch_resume_preconditions(
        monkeypatch
    )

    _forbid_generic_waiting_handler(
        monkeypatch
    )

    resume_code = cli.main(
        _resume_argv(state_root)
    )

    assert resume_code == 1

    reloaded = load_autonomous_state(
        task_directory
    )

    assert reloaded is not None
    assert reloaded.status == "waiting_input"

    assert (
        reloaded.pending_input_type
        == "requirement_verification"
    )


# ══════════════════════════════════════════════════════════════════
# TEST 7 — partial submission with a rejection is accepted
# ══════════════════════════════════════════════════════════════════


def test_partial_rejection_submission_is_accepted(
    tmp_path: Path,
) -> None:
    state_root, task_directory = _setup_task(
        tmp_path
    )

    exit_code = _submit(
        state_root,
        {
            "REQ-UI-002": (
                "rejected",
                "Chest Rig layout is "
                "visibly incorrect.",
            ),
        },
    )

    assert exit_code == 0

    response = _load_response(
        task_directory
    )

    assert tuple(
        (item.requirement_id, item.status)
        for item in response.responses
    ) == (
        ("REQ-UI-002", "rejected"),
    )


# ══════════════════════════════════════════════════════════════════
# TEST 8 — rejection prevents completion and routes to Repair
# ══════════════════════════════════════════════════════════════════


def test_rejection_prevents_completion_and_routes_to_repair(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_root, task_directory = _setup_task(
        tmp_path
    )

    _submit(
        state_root,
        {
            "REQ-UI-002": (
                "rejected",
                "Chest Rig layout is "
                "visibly incorrect.",
            ),
        },
    )

    result = _waiting(task_directory)

    assert result.action == "resolved"

    state = _requirement_state_loaded(
        task_directory
    )

    assert (
        state.requirements[
            "REQ-UI-002"
        ].human_status
        == "rejected"
    )

    assert (
        state.requirements[
            "REQ-UI-002"
        ].final_status
        == "blocked"
    )

    # The human rejection produced real negative Human Evidence and a
    # durable application commit: the exact facts the existing
    # human_rejected Repair blocker bridge requires.
    application = (
        apply_human_verification_response(
            task_directory=task_directory,
            audit_cycle=1,
            expected_task_id="task-1",
        )
    )

    assert application.commit is not None

    rejected_entries = tuple(
        item
        for item in (
            application.commit.requirements
        )
        if (
            item.requirement_id
            == "REQ-UI-002"
        )
    )

    assert len(rejected_entries) == 1

    assert (
        rejected_entries[0].status
        == "rejected"
    )

    evidence = list_evidence(
        task_directory=task_directory,
        audit_cycle=1,
    )

    assert len(evidence) == 1
    assert evidence[0].result == "contradicts"

    # The Verified Gate is blocked by the rejected Requirement, so the
    # normal completion-audit/Repair authority takes over on resume.
    _patch_resume_preconditions(
        monkeypatch
    )

    audit = _ScriptedCompletionAudit(
        result_state_factory=(
            lambda state: (
                state.model_copy(
                    deep=True
                )
            )
        ),
    )

    monkeypatch.setattr(
        cli,
        "_run_completion_audit_once",
        audit,
    )

    exit_code = cli.main(
        _resume_argv(state_root)
    )

    assert exit_code != 0
    assert len(audit.calls) == 1

    reaudit_input = audit.calls[0]

    assert reaudit_input.status == "paused"

    assert (
        reaudit_input.last_stage_result
        == "plan_exhausted"
    )

    reloaded = load_autonomous_state(
        task_directory
    )

    assert reloaded is not None
    assert reloaded.status != "completed"


# ══════════════════════════════════════════════════════════════════
# TEST 9 — a rejected partial never classifies omitted Requirements
# ══════════════════════════════════════════════════════════════════


def test_rejected_partial_does_not_classify_omitted_requirements(
    tmp_path: Path,
) -> None:
    state_root, task_directory = _setup_task(
        tmp_path
    )

    _submit(
        state_root,
        {
            "REQ-UI-002": (
                "rejected",
                "Chest Rig layout is "
                "visibly incorrect.",
            ),
        },
    )

    _waiting(task_directory)

    state = _requirement_state_loaded(
        task_directory
    )

    for requirement_id in (
        "REQ-UI-001",
        "REQ-UI-003",
    ):
        assert (
            state.requirements[
                requirement_id
            ].human_status
            == "pending"
        )

        assert (
            state.requirements[
                requirement_id
            ].final_status
            == "pending"
        )

    response = _load_response(
        task_directory
    )

    assert (
        set(
            item.requirement_id
            for item in response.responses
        )
        == {"REQ-UI-002"}
    )

    # Only the rejection produced Evidence.
    assert (
        len(
            list_evidence(
                task_directory=task_directory,
                audit_cycle=1,
            )
        )
        == 1
    )


# ══════════════════════════════════════════════════════════════════
# TEST 10 — identical duplicate submission is idempotent
# ══════════════════════════════════════════════════════════════════


def test_identical_duplicate_submission_is_idempotent(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    state_root, task_directory = _setup_task(
        tmp_path
    )

    submission = {
        "REQ-UI-001": (
            "verified",
            "Checked the layout manually.",
        ),
    }

    assert _submit(state_root, submission) == 0

    before = _load_response(
        task_directory
    )

    exit_code = _submit(
        state_root,
        submission,
    )

    assert exit_code == 0

    captured = capsys.readouterr()

    assert (
        "already recorded"
        in captured.out
    )

    after = _load_response(
        task_directory
    )

    assert after == before

    assert len(_submissions(task_directory)) == 1


# ══════════════════════════════════════════════════════════════════
# TEST 11 — conflicting resubmission fails closed
# ══════════════════════════════════════════════════════════════════


def test_conflicting_resubmission_fails_closed(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    state_root, task_directory = _setup_task(
        tmp_path
    )

    _submit(
        state_root,
        {
            "REQ-UI-001": (
                "verified",
                "Checked the layout manually.",
            ),
        },
    )

    before = _load_response(
        task_directory
    )

    exit_code = _submit(
        state_root,
        {
            "REQ-UI-001": (
                "rejected",
                "On second thought it is wrong.",
            ),
        },
    )

    assert exit_code == 2

    captured = capsys.readouterr()

    assert (
        "cannot be silently rewritten"
        in captured.err
    )

    after = _load_response(
        task_directory
    )

    assert after == before

    state = _requirement_state_loaded(
        task_directory
    )

    assert (
        state.requirements[
            "REQ-UI-001"
        ].human_status
        == "pending"
    )


# ══════════════════════════════════════════════════════════════════
# TEST 12 — CLI rejects unknown Requirement ID
# ══════════════════════════════════════════════════════════════════


def test_cli_rejects_unknown_requirement_id(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    state_root, _task_directory = _setup_task(
        tmp_path
    )

    exit_code = _submit(
        state_root,
        {
            "REQ-NOPE": (
                "verified",
                "Not in this HVRQ.",
            ),
        },
    )

    assert exit_code == 2

    captured = capsys.readouterr()

    assert "unknown" in captured.err


# ══════════════════════════════════════════════════════════════════
# TEST 13 — CLI rejects unsupported status
# ══════════════════════════════════════════════════════════════════


def test_cli_rejects_unsupported_status(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    state_root, _task_directory = _setup_task(
        tmp_path
    )

    exit_code = _submit(
        state_root,
        {
            "REQ-UI-001": (
                "maybe",
                "Unclear verdict.",
            ),
        },
    )

    assert exit_code == 2

    captured = capsys.readouterr()

    assert "verified" in captured.err
    assert "deferred" in captured.err


# ══════════════════════════════════════════════════════════════════
# TEST 14 — CLI requires a summary for each submitted Requirement
# ══════════════════════════════════════════════════════════════════


def test_cli_requires_summary_for_each_submitted_requirement(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    state_root, _task_directory = _setup_task(
        tmp_path
    )

    # A summary exists, but for a different Requirement: the submitted
    # Requirement itself is missing its matching summary.
    argv = _verify_argv(
        state_root,
        decisions={
            "REQ-UI-001": "verified",
        },
        summaries={
            "REQ-UI-002": "Toolbar OK.",
        },
    )

    exit_code = cli.main(argv)

    assert exit_code == 2

    captured = capsys.readouterr()

    assert "--summary" in captured.err

    assert "REQ-UI-001" in captured.err


# ══════════════════════════════════════════════════════════════════
# TEST 15 — CLI does not require decisions/summaries for omitted
#           Requirements
# ══════════════════════════════════════════════════════════════════


def test_cli_does_not_require_answers_for_omitted_requirements(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    state_root, _task_directory = _setup_task(
        tmp_path
    )

    # One Requirement of three, with exactly its own summary.
    exit_code = _submit(
        state_root,
        {
            "REQ-UI-003": (
                "verified",
                "Dialog OK.",
            ),
        },
    )

    assert exit_code == 0

    # A summary without a decision for the same Requirement is
    # still rejected.
    argv = _verify_argv(
        state_root,
        decisions={
            "REQ-UI-001": "verified",
        },
        summaries={
            "REQ-UI-001": "Layout OK.",
            "REQ-UI-002": "Toolbar OK.",
        },
    )

    exit_code = cli.main(argv)

    assert exit_code == 2

    captured = capsys.readouterr()

    assert (
        "without a --decision"
        in captured.err
    )


# ══════════════════════════════════════════════════════════════════
# TEST 16 — resume with partial progress never enters generic
#           Development human-input handling
# ══════════════════════════════════════════════════════════════════


def test_resume_partial_verification_stays_on_dedicated_path(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_root, task_directory = _setup_task(
        tmp_path
    )

    _submit(
        state_root,
        {
            "REQ-UI-001": (
                "verified",
                "Layout OK.",
            ),
            "REQ-UI-002": (
                "deferred",
                "Waiting on the layout fix.",
            ),
        },
    )

    _patch_resume_preconditions(
        monkeypatch
    )

    _forbid_generic_waiting_handler(
        monkeypatch
    )

    exit_code = cli.main(
        _resume_argv(state_root)
    )

    assert exit_code == 1

    reloaded = load_autonomous_state(
        task_directory
    )

    assert reloaded is not None
    assert reloaded.status == "waiting_input"

    assert (
        reloaded.pending_input_type
        == "requirement_verification"
    )

    assert (
        reloaded
        .pending_human_verification_cycle
        == 1
    )

    assert reloaded.last_error is None

    # No generic Development pending artifact exists.
    assert not (
        task_directory
        / "pending-human-input.json"
    ).exists()


# ══════════════════════════════════════════════════════════════════
# TEST 17 — crash/restart between submissions preserves identity
# ══════════════════════════════════════════════════════════════════


def test_crash_restart_between_submissions_preserves_progress(
    tmp_path: Path,
) -> None:
    state_root, task_directory = _setup_task(
        tmp_path
    )

    _submit(
        state_root,
        {
            "REQ-UI-001": (
                "verified",
                "Layout OK.",
            ),
        },
    )

    # Simulate a hard restart: nothing survives except durable state.
    request = load_human_verification_request(
        task_directory=task_directory,
        audit_cycle=1,
        expected_task_id="task-1",
    )

    assert request.request_id == "HVRQ-000001"
    assert (
        request.requirement_revision_id
        == _REQREV
    )

    assert (
        request.project_snapshot_id
        == _SNAP
    )

    reconciled = (
        reconcile_human_verification_response(
            task_directory=task_directory,
            audit_cycle=1,
            expected_task_id="task-1",
        )
    )

    assert reconciled is not None

    assert tuple(
        item.requirement_id
        for item in reconciled.responses
    ) == (
        "REQ-UI-001",
    )

    # The next incremental submission still works and accumulates.
    exit_code = _submit(
        state_root,
        {
            "REQ-UI-002": (
                "verified",
                "Toolbar OK.",
            ),
        },
    )

    assert exit_code == 0

    response = _load_response(
        task_directory
    )

    assert tuple(
        item.requirement_id
        for item in response.responses
    ) == (
        "REQ-UI-001",
        "REQ-UI-002",
    )


# ══════════════════════════════════════════════════════════════════
# TEST 17b — crash between the ledger write and response.json write
# ══════════════════════════════════════════════════════════════════


def test_ledger_survives_lost_response_json_write(
    tmp_path: Path,
) -> None:
    """The ledger is authoritative when response.json lags behind."""

    state_root, task_directory = _setup_task(
        tmp_path
    )

    _submit(
        state_root,
        {
            "REQ-UI-001": (
                "verified",
                "Layout OK.",
            ),
        },
    )

    # Simulate a crash after the ledger append but before the
    # response.json write.
    response_path = (
        task_directory
        / "audit"
        / "cycle-001"
        / "human-verification"
        / "response.json"
    )

    response_path.unlink()

    reconciled = (
        reconcile_human_verification_response(
            task_directory=task_directory,
            audit_cycle=1,
            expected_task_id="task-1",
        )
    )

    assert reconciled is not None

    assert tuple(
        item.requirement_id
        for item in reconciled.responses
    ) == (
        "REQ-UI-001",
    )

    assert response_path.is_file()

    result = _waiting(task_directory)

    assert result.action == "waiting"

    state = _requirement_state_loaded(
        task_directory
    )

    assert (
        state.requirements[
            "REQ-UI-001"
        ].human_status
        == "verified"
    )


# ══════════════════════════════════════════════════════════════════
# TEST 18 — rejection with exhausted repair budget obeys bounded
#           autonomy
# ══════════════════════════════════════════════════════════════════


def _install_scripted_repair_context(
    monkeypatch: pytest.MonkeyPatch,
    task_directory: Path,
) -> None:
    """Make create_repair_request valid against the scripted cycle."""

    result_entry = SimpleNamespace(
        automated_verdict="confirmed_gap",
        check_ids=("CHK-000001",),
        evidence_ids=("EVID-000001",),
    )

    monkeypatch.setattr(
        repair_request_module,
        "load_audit_result",
        lambda **_kwargs: SimpleNamespace(
            requirement_revision_id=_REQREV,
            project_snapshot_id=_SNAP,
            requirements={
                "REQ-UI-001": result_entry,
            },
        ),
    )

    monkeypatch.setattr(
        repair_request_module,
        "load_requirement_state",
        lambda **_kwargs: SimpleNamespace(
            requirement_revision_id=_REQREV,
            project_snapshot_id=_SNAP,
            audit_cycle=1,
            requirements={
                "REQ-UI-001": SimpleNamespace(
                    automated_status=(
                        "confirmed_gap"
                    ),
                    human_status=(
                        "not_required"
                    ),
                ),
            },
        ),
    )

    monkeypatch.setattr(
        repair_request_module,
        "required_blocking_requirement_ids",
        lambda _state: ("REQ-UI-001",),
    )

    monkeypatch.setattr(
        repair_request_module,
        "audit_result_path",
        lambda *_args, **kwargs: (
            task_directory
            / "audit"
            / f"cycle-{kwargs['audit_cycle']:03d}"
            / "audit-result.json"
        ),
    )


def test_rejection_with_exhausted_repair_budget_keeps_bounded_autonomy(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_root, task_directory = _setup_task(
        tmp_path,
        max_audit_repair_rounds=1,
    )

    # One durable repair round already exists: the real budget is
    # exhausted before the human rejection arrives.
    _install_scripted_repair_context(
        monkeypatch,
        task_directory,
    )

    decision = TaskAuditRuntimeDecision(
        action="repair_required",
        task_id="task-1",
        audit_cycle=1,
        requirement_revision_id=_REQREV,
        project_snapshot_id=_SNAP,
        blocking_requirement_ids=(
            "REQ-UI-001",
        ),
        pending_requirement_ids=(),
    )

    create_repair_request(
        task_directory=task_directory,
        decision=decision,
    )

    assert (
        repair_budget_exhausted(
            task_directory=task_directory,
            expected_task_id="task-1",
            max_audit_repair_rounds=1,
        )
        is True
    )

    _submit(
        state_root,
        {
            "REQ-UI-002": (
                "rejected",
                "Chest Rig layout is "
                "visibly incorrect.",
            ),
        },
    )

    _patch_resume_preconditions(
        monkeypatch
    )

    audit = _ScriptedCompletionAudit(
        result_state_factory=(
            lambda state: state.model_copy(
                update={
                    "status": (
                        "human_required"
                    ),
                    "human_required_reason": (
                        "repair_limit_reached"
                    ),
                }
            )
        ),
    )

    monkeypatch.setattr(
        cli,
        "_run_completion_audit_once",
        audit,
    )

    exit_code = cli.main(
        _resume_argv(state_root)
    )

    # HUMAN_REQUIRED semantics keep their dedicated exit code.
    assert exit_code == 3

    # The rejection resolution did not renew or extend repair
    # authority: the durable budget facts are unchanged.
    assert (
        len(
            list_repair_requests(
                task_directory=task_directory,
                expected_task_id="task-1",
            )
        )
        == 1
    )

    reloaded = load_autonomous_state(
        task_directory
    )

    assert reloaded is not None

    assert (
        reloaded.max_audit_repair_rounds
        == 1
    )

    assert (
        repair_budget_exhausted(
            task_directory=task_directory,
            expected_task_id="task-1",
            max_audit_repair_rounds=(
                reloaded
                .max_audit_repair_rounds
            ),
        )
        is True
    )


# ══════════════════════════════════════════════════════════════════
# TEST 19 — no decision reuse across a new Snapshot / new HVRQ
# ══════════════════════════════════════════════════════════════════


def test_no_decision_reuse_across_new_snapshot_hvrq(
    tmp_path: Path,
) -> None:
    state_root, task_directory = _setup_task(
        tmp_path
    )

    _submit(
        state_root,
        {
            "REQ-UI-001": (
                "verified",
                "Layout OK.",
            ),
        },
    )

    _waiting(task_directory)

    # A repaired/new snapshot starts a fresh Audit Cycle with fresh
    # Requirement State and a brand-new HVRQ.
    (
        task_directory
        / "audit"
        / "cycle-002"
    ).mkdir(parents=True)

    save_requirement_state(
        task_directory=task_directory,
        state=_requirement_state(
            audit_cycle=2,
            project_snapshot_id="SNAP-000002",
        ),
    )

    decision = TaskAuditRuntimeDecision(
        action="human_required",
        task_id="task-1",
        audit_cycle=2,
        requirement_revision_id=_REQREV,
        project_snapshot_id="SNAP-000002",
        blocking_requirement_ids=(),
        pending_requirement_ids=(
            _REQUIREMENT_IDS
        ),
    )

    second_request = (
        create_human_verification_request(
            task_directory=task_directory,
            decision=decision,
            now_fn=lambda: (
                "2026-08-19T12:00:00+00:00"
            ),
        )
    )

    assert (
        second_request.request_id
        == "HVRQ-000002"
    )

    # The new HVRQ sees no inherited human decisions.
    assert (
        reconcile_human_verification_response(
            task_directory=task_directory,
            audit_cycle=2,
            expected_task_id="task-1",
        )
        is None
    )

    result = (
        handle_human_verification_waiting_input(
            task_directory=task_directory,
            task_id="task-1",
            audit_cycle=2,
        )
    )

    assert result.action == "waiting"

    state = _requirement_state_loaded(
        task_directory
    )

    for requirement_id in (
        _REQUIREMENT_IDS
    ):
        assert (
            state.requirements[
                requirement_id
            ].human_status
            == "pending"
        )

    # Cycle 1 evidence stays bound to its own cycle/snapshot.
    cycle_1_evidence = list_evidence(
        task_directory=task_directory,
        audit_cycle=1,
    )

    assert all(
        item.project_snapshot_id == _SNAP
        for item in cycle_1_evidence
    )

    assert (
        list_evidence(
            task_directory=task_directory,
            audit_cycle=2,
        )
        == ()
    )


# ══════════════════════════════════════════════════════════════════
# TEST 20 — legacy complete single-shot submission compatibility
# ══════════════════════════════════════════════════════════════════


def test_legacy_complete_single_shot_submission_remains_compatible(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    state_root, task_directory = _setup_task(
        tmp_path
    )

    exit_code = _submit(
        state_root,
        {
            "REQ-UI-001": (
                "verified",
                "Layout OK.",
            ),
            "REQ-UI-002": (
                "verified",
                "Toolbar OK.",
            ),
            "REQ-UI-003": (
                "verified",
                "Dialog OK.",
            ),
        },
    )

    assert exit_code == 0

    result = _waiting(task_directory)

    assert result.action == "resolved"
    assert result.application is not None

    assert (
        result.application.commit_created
        is True
    )

    state = _requirement_state_loaded(
        task_directory
    )

    assert all(
        state.requirements[
            requirement_id
        ].final_status
        == "verified"
        for requirement_id in (
            _REQUIREMENT_IDS
        )
    )

    _patch_resume_preconditions(
        monkeypatch
    )

    audit = _ScriptedCompletionAudit(
        result_state_factory=_completed_from,
    )

    monkeypatch.setattr(
        cli,
        "_run_completion_audit_once",
        audit,
    )

    exit_code = cli.main(
        _resume_argv(state_root)
    )

    assert exit_code == 0

    reloaded = load_autonomous_state(
        task_directory
    )

    assert reloaded is not None
    assert reloaded.status == "completed"


# ══════════════════════════════════════════════════════════════════
# Bonus — the mechanical gate predicate after a partial rejection
# ══════════════════════════════════════════════════════════════════


def test_gate_predicates_after_incremental_rejection(
    tmp_path: Path,
) -> None:
    """The blocking/pending predicates the Verified Gate owns."""

    _state_root, task_directory = _setup_task(
        tmp_path
    )

    _submit_at_artifact_layer(
        task_directory,
        {
            "REQ-UI-002": (
                "rejected",
                "Chest Rig layout is "
                "visibly incorrect.",
            ),
        },
    )

    _waiting(task_directory)

    state = _requirement_state_loaded(
        task_directory
    )

    assert (
        required_blocking_requirement_ids(
            state
        )
        == ("REQ-UI-002",)
    )

    assert (
        required_pending_requirement_ids(
            state
        )
        == (
            "REQ-UI-001",
            "REQ-UI-003",
        )
    )
