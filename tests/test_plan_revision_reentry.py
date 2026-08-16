"""Re-entry semantics for the HUMAN_REQUIRED(development_blocked) revision workflow.

Revision feedback (or rejection) on a proposal that originated from the
explicit development_blocked workflow must return the task to the same
durable HUMAN_REQUIRED boundary instead of routing it through ordinary
next-ready-stage selection, which can never resume an exhausted stage.
"""

import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanStage,
    load_autonomous_plan,
    save_autonomous_plan,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
    save_autonomous_state,
)
from long_agent_orchestrator.cli import (
    _task_directory,
    main,
)
from long_agent_orchestrator.human_input import (
    load_pending_human_input,
)
from long_agent_orchestrator.human_input_runtime import (
    HumanResolution,
    load_human_resolution,
    save_human_resolution,
)
from long_agent_orchestrator.human_required_plan_revision_reentry import (
    restore_development_blocked_from_legacy_plan_blocked,
)
from long_agent_orchestrator.plan_revision import (
    CurrentStagePlanRevisionCandidate,
    CurrentStagePlanRevisionSlice,
    build_current_stage_plan_revision_request,
    clear_plan_revision_request,
    load_plan_revision_request,
    plan_revision_request_path,
    save_plan_revision_request,
)
from long_agent_orchestrator.plan_revision_audit import (
    PlanRevisionAuditRecord,
    load_plan_revision_audit,
    save_plan_revision_audit,
)
from long_agent_orchestrator.plan_revision_resolution import (
    apply_plan_revision_resolution,
    merge_approved_plan,
)


def _run_git(
    repository: Path,
    *arguments: str,
) -> str:
    completed = subprocess.run(
        ["git", *arguments],
        cwd=repository,
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout.strip()


def _initialize_repository(
    repository: Path,
) -> None:
    repository.mkdir()

    _run_git(repository, "init")
    _run_git(
        repository,
        "config",
        "user.email",
        "test@example.com",
    )
    _run_git(
        repository,
        "config",
        "user.name",
        "Test",
    )

    docs = repository / "docs" / "agent"
    docs.mkdir(parents=True)

    (repository / "README.md").write_text(
        "# test\n",
        encoding="utf-8",
    )
    (docs / "TASK.md").write_text(
        "# Task\n",
        encoding="utf-8",
    )

    _run_git(repository, "add", ".")
    _run_git(
        repository,
        "commit",
        "-m",
        "Initial commit",
    )


def _exhausted_plan(
    *,
    task_id: str = "reentry-task",
) -> AutonomousPlanDocument:
    return AutonomousPlanDocument(
        task_id=task_id,
        objective="Complete the task.",
        revision=1,
        stages=[
            AutonomousPlanStage(
                stage_id="stage-001",
                title="Foundation",
                objective="Complete foundation.",
                acceptance_criteria=["Foundation passes."],
                verification_commands=["pytest foundation"],
                status="completed",
                attempts=1,
                completed_stage_number=1,
                last_summary="Done.",
            ),
            AutonomousPlanStage(
                stage_id="stage-002",
                title="Exhausted integration",
                objective="Repair integration.",
                dependencies=["stage-001"],
                acceptance_criteria=["Integration passes."],
                verification_commands=["pytest integration"],
                status="in_progress",
                attempts=3,
                max_attempts=3,
                last_summary=(
                    "Third bounded Development attempt failed."
                ),
            ),
        ],
    )


def _candidate(
    **overrides: object,
) -> CurrentStagePlanRevisionCandidate:
    payload: dict[str, object] = {
        "summary": "Replace the exhausted stage.",
        "rationale": "Human diagnosis requires a bounded replacement.",
        "title": "Replacement Stage",
        "objective": "Implement the bounded replacement.",
        "acceptance_criteria": ["Replacement passes."],
        "verification_commands": ["pytest replacement"],
    }
    payload.update(overrides)
    return CurrentStagePlanRevisionCandidate.model_validate(
        payload
    )


def _development_blocked_state(
    repository: Path,
    *,
    task_id: str = "reentry-task",
) -> AutonomousState:
    return AutonomousState(
        task_id=task_id,
        repository_path=str(repository),
        task_description="Test task.",
        base_commit="abc123",
        status="human_required",
        plan_required=True,
        plan_revision=1,
        plan_stage_count=2,
        completed_plan_stages=1,
        current_plan_stage_id="stage-002",
        current_plan_stage_title="Exhausted integration",
        stage_count=1,
        handoff_ready=False,
        last_stage_result="human_required",
        human_required_reason="development_blocked",
        human_required_detail=(
            "Stage stage-002 exhausted its Development "
            "attempt budget: 3/3."
        ),
        human_required_at="2026-08-01T09:00:00+00:00",
        stage_attempt_retry_pending=False,
        active_call=False,
    )


def _resolution(
    *,
    request_id: str,
    message: str,
) -> HumanResolution:
    return HumanResolution(
        schema_version=1,
        task_id="reentry-task",
        request_id=request_id,
        question="Approve PLAN revision?",
        recommendation="Review the proposed PLAN.",
        fallback="No automatic fallback.",
        resolution=message,
        source="human",
        resolved_at="2026-08-01T10:00:00+00:00",
        input_type="plan_revision",
    )


def _build_request(
    plan: AutonomousPlanDocument,
    *,
    request_id: str = "human-plan-revision-0001",
    candidate: CurrentStagePlanRevisionCandidate | None = None,
) -> object:
    return build_current_stage_plan_revision_request(
        current_plan=plan,
        requested_by_stage_id="stage-002",
        candidate=candidate or _candidate(),
        request_id=request_id,
        created_at=datetime(
            2026,
            8,
            1,
            9,
            30,
            tzinfo=UTC,
        ),
    )


def _setup_waiting_revision(
    tmp_path: Path,
) -> tuple[
    Path,
    Path,
    AutonomousState,
    AutonomousPlanDocument,
    object,
]:
    repository = tmp_path / "repository"
    _initialize_repository(repository)

    plan = _exhausted_plan()
    save_autonomous_plan(repository, plan)

    state_root = tmp_path / "state"

    task_directory = _task_directory(
        state_root,
        "reentry-task",
    )
    task_directory.mkdir(parents=True)

    state = _development_blocked_state(repository)

    request = _build_request(plan)
    save_plan_revision_request(repository, request)

    return (
        repository,
        state_root,
        task_directory,
        state,
        plan,
        request,
    )


def test_revise_feedback_reenters_human_required(
    tmp_path: Path,
) -> None:
    (
        repository,
        _state_root,
        task_directory,
        state,
        plan,
        request,
    ) = _setup_waiting_revision(tmp_path)

    result = apply_plan_revision_resolution(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        resolution=_resolution(
            request_id=request.request_id,
            message=(
                "Please split the replacement into smaller "
                "verification slices."
            ),
        ),
    )

    assert result.action == "revision_requested"
    assert result.decision == "revise"

    # The authoritative PLAN is unchanged, including the exhausted
    # stage's runtime boundary.
    authoritative = load_autonomous_plan(repository)
    assert authoritative == plan
    assert authoritative.stages[1].status == "in_progress"
    assert authoritative.stages[1].attempts == 3
    assert authoritative.stages[1].max_attempts == 3

    # The old proposal is cleared and audited.
    assert (
        plan_revision_request_path(repository).exists()
        is False
    )
    assert load_human_resolution(task_directory) is None

    audit = load_plan_revision_audit(
        task_directory,
        request.request_id,
    )
    assert audit is not None
    assert audit.decision == "revise"
    assert audit.current_plan == plan

    # The task deterministically returns to the durable boundary.
    assert state.status == "human_required"
    assert state.human_required_reason == "development_blocked"
    assert state.last_stage_result == "human_required"
    assert state.handoff_ready is False
    assert state.pending_input_type == "stage_decision"
    assert state.current_plan_stage_id == "stage-002"
    assert state.current_plan_stage_title == (
        "Exhausted integration"
    )
    assert state.plan_revision == 1
    assert state.plan_stage_count == 2
    assert state.completed_plan_stages == 1
    assert state.failure_kind is None
    assert state.active_call is False

    # The original escalation facts survive the round trip.
    assert state.human_required_detail is not None
    assert "3/3" in state.human_required_detail

    saved = load_autonomous_state(task_directory)
    assert saved == state


def test_reject_reenters_human_required_without_attempt_four(
    tmp_path: Path,
) -> None:
    (
        repository,
        _state_root,
        task_directory,
        state,
        plan,
        request,
    ) = _setup_waiting_revision(tmp_path)

    result = apply_plan_revision_resolution(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        resolution=_resolution(
            request_id=request.request_id,
            message="reject",
        ),
    )

    assert result.action == "rejected"

    authoritative = load_autonomous_plan(repository)
    assert authoritative == plan

    # Rejecting the proposal does not silently authorize Development
    # beyond the exhausted stage budget: the task returns to the same
    # human-required boundary with the spent budget preserved.
    assert state.status == "human_required"
    assert state.human_required_reason == "development_blocked"
    assert state.current_plan_stage_id == "stage-002"
    assert authoritative.stages[1].attempts == 3
    assert authoritative.stages[1].max_attempts == 3


def test_generic_revise_keeps_ordinary_semantics(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()
    task_directory = tmp_path / "state"
    task_directory.mkdir()

    plan = _exhausted_plan()
    save_autonomous_plan(repository, plan)

    # An ordinary development-stage request: the historical shape with
    # default origin.
    ordinary_request = _build_request(
        plan,
        request_id="stage-revision-0001",
    ).model_copy(
        update={"origin": "development_stage"}
    )
    save_plan_revision_request(repository, ordinary_request)

    state = _development_blocked_state(repository)
    state.status = "waiting_input"
    state.pending_input_type = "plan_revision"
    state.last_stage_result = "plan_revision_pending_input"

    result = apply_plan_revision_resolution(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        resolution=_resolution(
            request_id=ordinary_request.request_id,
            message="Revise the acceptance criteria.",
        ),
    )

    assert result.action == "revision_requested"

    # Ordinary requests keep the historical paused / stage_complete shape.
    assert state.status == "paused"
    assert state.last_stage_result == "stage_complete"
    assert state.handoff_ready is True
    assert state.current_plan_stage_id is None


_PLANNER_CANDIDATE: dict[str, object] = {
    "summary": "Replace the exhausted stage.",
    "rationale": "Human diagnosis requires a bounded replacement.",
    "title": "Replacement Stage",
    "objective": "Implement the bounded replacement.",
    "acceptance_criteria": ["Replacement passes."],
    "verification_commands": ["pytest replacement"],
}


def _write_planner_fake(
    path: Path,
    *,
    called: Path,
    candidate_payload: dict[str, object] | None = None,
) -> Path:
    payload = {
        "is_error": False,
        "terminal_reason": "completed",
        "subtype": "success",
        "session_id": "planning-session",
        "num_turns": 1,
        "total_cost_usd": 0.01,
        "usage": {
            "input_tokens": 100,
            "output_tokens": 50,
        },
        "structured_output": (
            candidate_payload or _PLANNER_CANDIDATE
        ),
        "result": "proposal",
        "errors": [],
    }

    script = f"""#!/usr/bin/env python3
import json
from pathlib import Path

Path({str(called)!r}).write_text("called", encoding="utf-8")
print(json.dumps({payload!r}))
"""

    path.write_text(script, encoding="utf-8")
    path.chmod(0o755)
    return path


def _write_development_guard_fake(
    path: Path,
    *,
    called: Path,
) -> Path:
    """A fake that records any model call and returns a hard failure."""

    script = f"""#!/usr/bin/env python3
import json
from pathlib import Path

Path({str(called)!r}).write_text("called", encoding="utf-8")
print(json.dumps({{
    "is_error": True,
    "terminal_reason": "api_error",
    "subtype": "error_api",
    "session_id": None,
    "num_turns": 1,
    "total_cost_usd": 0,
    "usage": {{"input_tokens": 0, "output_tokens": 0}},
    "result": "must not be called",
    "errors": ["must not be called"],
}}))
"""
    path.write_text(script, encoding="utf-8")
    path.chmod(0o755)
    return path


def test_fresh_revise_plan_after_revise_feedback(
    tmp_path: Path,
) -> None:
    (
        repository,
        _state_root,
        task_directory,
        state,
        plan,
        request,
    ) = _setup_waiting_revision(tmp_path)

    result = apply_plan_revision_resolution(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        resolution=_resolution(
            request_id=request.request_id,
            message="Please tighten the verification commands.",
        ),
    )

    assert result.action == "revision_requested"

    planner_called = tmp_path / "planner-called"

    fake = _write_planner_fake(
        tmp_path / "planner.py",
        called=planner_called,
    )

    exit_code = main(
        [
            "autonomous-revise-plan",
            "--task-id",
            "reentry-task",
            "--state-root",
            str(_state_root),
            "--diagnosis",
            "Split the remaining work.",
            "--claude-executable",
            str(fake),
        ]
    )

    # waiting_input is deliberately non-zero.
    assert exit_code == 1
    assert planner_called.exists()

    saved = load_autonomous_state(task_directory)
    assert saved is not None
    assert saved.status == "waiting_input"
    assert saved.pending_input_type == "plan_revision"
    assert saved.last_stage_result == (
        "plan_revision_pending_input"
    )

    new_request = load_plan_revision_request(repository)
    assert new_request is not None
    assert new_request.request_id != request.request_id

    pending = load_pending_human_input(task_directory)
    assert pending is not None
    assert pending.input_type == "plan_revision"

    # Still no PLAN mutation without approval.
    assert load_autonomous_plan(repository) == plan


def test_resume_after_revise_makes_no_development_call(
    tmp_path: Path,
) -> None:
    (
        repository,
        _state_root,
        task_directory,
        state,
        _plan,
        request,
    ) = _setup_waiting_revision(tmp_path)

    result = apply_plan_revision_resolution(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        resolution=_resolution(
            request_id=request.request_id,
            message="Please reconsider the objective.",
        ),
    )

    assert result.action == "revision_requested"

    called = tmp_path / "must-not-call"

    fake = _write_development_guard_fake(
        tmp_path / "guard.py",
        called=called,
    )

    exit_code = main(
        [
            "autonomous-resume",
            "--task-id",
            "reentry-task",
            "--state-root",
            str(_state_root),
            "--claude-executable",
            str(fake),
        ]
    )

    # HUMAN_REQUIRED keeps its dedicated fail-closed exit code and no
    # Development call happens between the revision feedback and the
    # next explicit autonomous-revise-plan request.
    assert exit_code == 3
    assert not called.exists()

    saved = load_autonomous_state(task_directory)
    assert saved is not None
    assert saved.status == "human_required"
    assert saved.human_required_reason == "development_blocked"


def _persist_audit(
    *,
    task_directory: Path,
    request: object,
    plan: AutonomousPlanDocument,
    resolution: HumanResolution,
    decision: str = "revise",
) -> None:
    resulting = plan

    if decision == "approve":
        resulting = merge_approved_plan(
            plan,
            request.proposed_plan,
        )

    save_plan_revision_audit(
        task_directory,
        PlanRevisionAuditRecord(
            request_id=resolution.request_id,
            task_id=plan.task_id,
            decision=decision,
            resolved_at=datetime.fromisoformat(
                resolution.resolved_at
            ),
            human_message=resolution.resolution,
            current_plan=plan,
            request=request,  # type: ignore[arg-type]
            resulting_plan=resulting,
        ),
    )


def test_residual_resolution_is_finalized_before_new_proposal(
    tmp_path: Path,
) -> None:
    """Crash window: boundary restored, transient files not yet cleared."""

    (
        repository,
        _state_root,
        task_directory,
        _state,
        plan,
        request,
    ) = _setup_waiting_revision(tmp_path)

    resolution = _resolution(
        request_id=request.request_id,
        message="Please split the replacement.",
    )

    _persist_audit(
        task_directory=task_directory,
        request=request,
        plan=plan,
        resolution=resolution,
    )

    # Crash: the restored boundary was persisted, but the request and
    # resolution files could not be cleared.
    save_autonomous_state(
        _development_blocked_state(repository),
        task_directory,
    )
    save_human_resolution(resolution, task_directory)

    planner_called = tmp_path / "planner-called"

    fake = _write_planner_fake(
        tmp_path / "planner.py",
        called=planner_called,
    )

    exit_code = main(
        [
            "autonomous-revise-plan",
            "--task-id",
            "reentry-task",
            "--state-root",
            str(_state_root),
            "--diagnosis",
            "Fresh diagnosis after the crash window.",
            "--claude-executable",
            str(fake),
        ]
    )

    assert exit_code == 1

    # The residual transaction was finalized idempotently and replaced
    # by the fresh proposal.
    assert load_human_resolution(task_directory) is None

    new_request = load_plan_revision_request(repository)
    assert new_request is not None
    assert new_request.request_id != request.request_id

    saved = load_autonomous_state(task_directory)
    assert saved is not None
    assert saved.status == "waiting_input"
    assert saved.pending_input_type == "plan_revision"


def _seed_legacy_blocked_shape(
    tmp_path: Path,
    *,
    with_revise_audit: bool = True,
    latest_decision: str = "revise",
    human_required_reason: str | None = "development_blocked",
    incomplete_stages: int = 1,
) -> tuple[Path, Path, Path, AutonomousState]:
    (
        repository,
        state_root,
        task_directory,
        state,
        plan,
        request,
    ) = _setup_waiting_revision(tmp_path)

    if incomplete_stages == 2:
        plan.stages.append(
            AutonomousPlanStage(
                stage_id="stage-003",
                title="Later stage",
                objective="Later work.",
                dependencies=["stage-002"],
                acceptance_criteria=["Later passes."],
                verification_commands=["pytest later"],
            )
        )
        save_autonomous_plan(repository, plan)
        state.plan_stage_count = 3

    if with_revise_audit:
        resolution = _resolution(
            request_id=request.request_id,
            message="Please revise the proposal.",
        )

        _persist_audit(
            task_directory=task_directory,
            request=request,
            plan=plan,
            resolution=resolution,
            decision=latest_decision,
        )

    # The persisted legacy-bug shape: the unchanged PLAN was synced into
    # ordinary runtime state and the following resume found no ready
    # pending stage. The proposal itself was already cleared.
    clear_plan_revision_request(repository)

    state.status = "blocked"
    state.failure_kind = "plan_blocked"
    state.last_stage_result = "plan_blocked"
    state.last_plan_error = (
        "PLAN.json has no ready pending stage; "
        "check dependencies and blocked stages"
    )
    state.last_error = state.last_plan_error
    state.handoff_ready = False
    state.current_plan_stage_id = None
    state.current_plan_stage_title = None
    state.pending_input_type = "stage_decision"
    state.human_required_reason = (  # type: ignore[assignment]
        human_required_reason
    )
    save_autonomous_state(state, task_directory)

    return repository, state_root, task_directory, state


def test_legacy_blocked_checkpoint_is_normalized_and_revised(
    tmp_path: Path,
) -> None:
    repository, state_root, task_directory, _state = (
        _seed_legacy_blocked_shape(tmp_path)
    )

    planner_called = tmp_path / "planner-called"

    fake = _write_planner_fake(
        tmp_path / "planner.py",
        called=planner_called,
    )

    exit_code = main(
        [
            "autonomous-revise-plan",
            "--task-id",
            "reentry-task",
            "--state-root",
            str(state_root),
            "--diagnosis",
            "The final stage needs decomposition.",
            "--claude-executable",
            str(fake),
        ]
    )

    assert exit_code == 1
    assert planner_called.exists()

    saved = load_autonomous_state(task_directory)
    assert saved is not None
    assert saved.status == "waiting_input"
    assert saved.pending_input_type == "plan_revision"
    assert saved.last_stage_result == (
        "plan_revision_pending_input"
    )

    request = load_plan_revision_request(repository)
    assert request is not None
    assert request.base_revision == 1

    pending = load_pending_human_input(task_directory)
    assert pending is not None
    assert pending.input_type == "plan_revision"

    # Normalization performed no PLAN mutation: the authoritative PLAN
    # still proves the exhausted boundary, and only the fresh proposal
    # exists.
    authoritative = load_autonomous_plan(repository)
    assert authoritative.revision == 1
    assert authoritative.stages[1].status == "in_progress"
    assert authoritative.stages[1].attempts == 3


def test_recognizer_restores_boundary_without_durable_writes(
    tmp_path: Path,
) -> None:
    repository, state_root, task_directory, _state = (
        _seed_legacy_blocked_shape(tmp_path)
    )

    plan_before = (
        repository / "docs" / "agent" / "PLAN.json"
    ).read_text(encoding="utf-8")

    state = load_autonomous_state(task_directory)
    assert state is not None

    restored = (
        restore_development_blocked_from_legacy_plan_blocked(
            state,
            task_directory=task_directory,
            repository_path=repository,
        )
    )

    assert restored is not None
    assert restored.status == "human_required"
    assert restored.human_required_reason == "development_blocked"
    assert restored.last_stage_result == "human_required"
    assert restored.current_plan_stage_id == "stage-002"
    assert restored.plan_revision == 1

    # Pure normalization: no PLAN or state persistence happens here.
    assert (
        repository / "docs" / "agent" / "PLAN.json"
    ).read_text(encoding="utf-8") == plan_before
    assert load_autonomous_state(task_directory) == state


@pytest.mark.parametrize(
    "mutation",
    [
        "no_audit",
        "latest_decision_approve",
        "no_human_required_reason",
        "two_incomplete_stages",
        "not_blocked",
        "stage_pointer_survived",
        "unexhausted_stage",
    ],
)
def test_unproven_shapes_fail_closed(
    tmp_path: Path,
    mutation: str,
) -> None:
    kwargs: dict[str, object] = {}

    if mutation == "no_audit":
        kwargs["with_revise_audit"] = False
    elif mutation == "latest_decision_approve":
        kwargs["latest_decision"] = "approve"
    elif mutation == "no_human_required_reason":
        kwargs["human_required_reason"] = None
    elif mutation == "two_incomplete_stages":
        kwargs["incomplete_stages"] = 2

    repository, _state_root, task_directory, _state = (
        _seed_legacy_blocked_shape(tmp_path, **kwargs)
    )

    state = load_autonomous_state(task_directory)
    assert state is not None

    if mutation == "not_blocked":
        state.status = "paused"
        state.failure_kind = None
        state.last_stage_result = "stage_complete"

    if mutation == "stage_pointer_survived":
        state.current_plan_stage_id = "stage-002"

    if mutation == "unexhausted_stage":
        plan = load_autonomous_plan(repository)
        plan.stages[1].attempts = 1
        save_autonomous_plan(repository, plan)

    restored = (
        restore_development_blocked_from_legacy_plan_blocked(
            state,
            task_directory=task_directory,
            repository_path=repository,
        )
    )

    assert restored is None


def test_generic_blocked_plan_blocked_is_rejected_by_cli(
    tmp_path: Path,
) -> None:
    """A generic blocked/plan_blocked task without history proof."""

    repository, state_root, task_directory, _state = (
        _seed_legacy_blocked_shape(
            tmp_path,
            with_revise_audit=False,
            human_required_reason=None,
        )
    )

    called = tmp_path / "must-not-call"

    fake = _write_development_guard_fake(
        tmp_path / "guard.py",
        called=called,
    )

    exit_code = main(
        [
            "autonomous-revise-plan",
            "--task-id",
            "reentry-task",
            "--state-root",
            str(state_root),
            "--diagnosis",
            "Attempt to resume a generic blocked task.",
            "--claude-executable",
            str(fake),
        ]
    )

    assert exit_code == 2
    assert not called.exists()

    saved = load_autonomous_state(task_directory)
    assert saved is not None
    assert saved.status == "blocked"
    assert saved.failure_kind == "plan_blocked"


def test_multi_slice_revise_reenters_boundary_and_keeps_plan(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()
    task_directory = tmp_path / "state"
    task_directory.mkdir()

    plan = _exhausted_plan()
    save_autonomous_plan(repository, plan)

    candidate = _candidate(
        continuation_slices=[
            CurrentStagePlanRevisionSlice(
                title="Continuation B",
                objective="Second bounded slice.",
                acceptance_criteria=["B passes."],
                verification_commands=["pytest b"],
            ),
            CurrentStagePlanRevisionSlice(
                title="Continuation C",
                objective="Third bounded slice.",
                acceptance_criteria=["C passes."],
                verification_commands=["pytest c"],
            ),
        ]
    )

    request = _build_request(
        plan,
        request_id="human-plan-revision-multi",
        candidate=candidate,
    )
    save_plan_revision_request(repository, request)

    state = _development_blocked_state(repository)
    state.status = "waiting_input"
    state.pending_input_type = "plan_revision"
    state.last_stage_result = "plan_revision_pending_input"

    result = apply_plan_revision_resolution(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        resolution=_resolution(
            request_id=request.request_id,
            message="Add one more slice for the harness.",
        ),
    )

    assert result.action == "revision_requested"

    # Human feedback never mutates the authoritative PLAN, even for a
    # multi-slice proposal that would have grown it.
    assert load_autonomous_plan(repository) == plan
    assert state.status == "human_required"
    assert state.current_plan_stage_id == "stage-002"


# ══════════════════════════════════════════════════════════════════
# Non-final multi-slice decomposition over a pristine pending suffix
# ══════════════════════════════════════════════════════════════════


def _non_final_exhausted_plan() -> (
    AutonomousPlanDocument
):
    """stage-002 exhausted in_progress with a pristine pending suffix."""

    return AutonomousPlanDocument(
        task_id="reentry-task",
        objective="Complete the task.",
        revision=1,
        stages=[
            AutonomousPlanStage(
                stage_id="stage-001",
                title="Foundation",
                objective="Complete foundation.",
                acceptance_criteria=["Foundation passes."],
                verification_commands=["pytest foundation"],
                status="completed",
                attempts=1,
                completed_stage_number=1,
                last_summary="Done.",
            ),
            AutonomousPlanStage(
                stage_id="stage-002",
                title="Exhausted integration",
                objective="Repair integration.",
                dependencies=["stage-001"],
                acceptance_criteria=["Integration passes."],
                verification_commands=["pytest integration"],
                status="in_progress",
                attempts=3,
                max_attempts=3,
                last_summary=(
                    "Third bounded Development attempt failed."
                ),
            ),
            AutonomousPlanStage(
                stage_id="stage-003",
                title="Final validation",
                objective="Validate the final product.",
                dependencies=["stage-002"],
                acceptance_criteria=["Final validation passes."],
                verification_commands=["pytest final"],
            ),
        ],
    )


def _setup_non_final_multi_slice_revision(
    tmp_path: Path,
) -> tuple[
    Path,
    Path,
    AutonomousState,
    AutonomousPlanDocument,
    object,
]:
    repository = tmp_path / "repository"
    repository.mkdir()
    task_directory = tmp_path / "state"
    task_directory.mkdir()

    plan = _non_final_exhausted_plan()
    save_autonomous_plan(repository, plan)

    candidate = _candidate(
        continuation_slices=[
            CurrentStagePlanRevisionSlice(
                title="Continuation B",
                objective="Second bounded slice.",
                acceptance_criteria=["B passes."],
                verification_commands=["pytest b"],
            ),
        ]
    )

    request = _build_request(
        plan,
        request_id="human-plan-revision-non-final",
        candidate=candidate,
    )
    save_plan_revision_request(repository, request)

    state = _development_blocked_state(repository)
    state.plan_stage_count = 3
    state.status = "waiting_input"
    state.pending_input_type = "plan_revision"
    state.last_stage_result = "plan_revision_pending_input"

    return (
        repository,
        task_directory,
        state,
        plan,
        request,
    )


def test_non_final_multi_slice_approve_applies_shifted_plan(
    tmp_path: Path,
) -> None:
    (
        repository,
        task_directory,
        state,
        _plan,
        request,
    ) = _setup_non_final_multi_slice_revision(tmp_path)

    result = apply_plan_revision_resolution(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        resolution=_resolution(
            request_id=request.request_id,
            message="approve",
        ),
    )

    assert result.action == "applied"
    assert result.decision == "approve"

    authoritative = load_autonomous_plan(repository)

    # The decomposition is applied as ONE approved revision: 3 -> 4
    # stages, revision increments exactly once.
    assert authoritative.revision == 2
    assert len(authoritative.stages) == 4
    assert [
        stage.stage_id for stage in authoritative.stages
    ] == [
        "stage-001",
        "stage-002",
        "stage-003",
        "stage-004",
    ]

    # Completed prefix history is preserved exactly.
    assert authoritative.stages[0].status == "completed"
    assert authoritative.stages[0].attempts == 1
    assert (
        authoritative.stages[0].completed_stage_number
        == 1
    )

    # Replacement and inserted slices start pending with a fresh budget.
    assert authoritative.stages[1].title == "Replacement Stage"
    assert authoritative.stages[2].title == "Continuation B"
    for index in (1, 2, 3):
        assert authoritative.stages[index].status == "pending"
        assert authoritative.stages[index].attempts == 0
        assert authoritative.stages[index].max_attempts == 3

    # The shifted suffix keeps the original final-validation semantics
    # and waits on the final inserted slice.
    assert authoritative.stages[3].title == "Final validation"
    assert authoritative.stages[3].dependencies == ["stage-003"]
    assert authoritative.stages[3].status == "pending"
    assert authoritative.stages[3].attempts == 0

    # The runtime state converges onto the approved structure.
    assert state.status == "paused"
    assert state.plan_revision == 2
    assert state.plan_stage_count == 4
    assert state.completed_plan_stages == 1
    assert state.pending_input_type == "stage_decision"

    # The resolved transaction is fully consumed.
    assert (
        plan_revision_request_path(repository).exists()
        is False
    )
    assert load_human_resolution(task_directory) is None


def test_non_final_multi_slice_reject_leaves_plan_unchanged(
    tmp_path: Path,
) -> None:
    (
        repository,
        task_directory,
        state,
        plan,
        request,
    ) = _setup_non_final_multi_slice_revision(tmp_path)

    plan_before = (
        repository / "docs" / "agent" / "PLAN.json"
    ).read_text(encoding="utf-8")

    result = apply_plan_revision_resolution(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        resolution=_resolution(
            request_id=request.request_id,
            message="reject",
        ),
    )

    assert result.action == "rejected"

    # Reject leaves the authoritative PLAN byte-for-byte unchanged.
    assert (
        repository / "docs" / "agent" / "PLAN.json"
    ).read_text(encoding="utf-8") == plan_before
    assert load_autonomous_plan(repository) == plan

    # The task returns to the durable exhausted boundary.
    assert state.status == "human_required"
    assert state.human_required_reason == "development_blocked"
    assert state.current_plan_stage_id == "stage-002"
    assert state.plan_revision == 1
    assert state.plan_stage_count == 3

    boundary = load_autonomous_plan(repository)
    assert boundary.stages[1].status == "in_progress"
    assert boundary.stages[1].attempts == 3
    assert boundary.stages[1].max_attempts == 3


def test_non_final_multi_slice_revise_reenters_boundary(
    tmp_path: Path,
) -> None:
    (
        repository,
        task_directory,
        state,
        plan,
        request,
    ) = _setup_non_final_multi_slice_revision(tmp_path)

    result = apply_plan_revision_resolution(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        resolution=_resolution(
            request_id=request.request_id,
            message="Please make slice two narrower.",
        ),
    )

    assert result.action == "revision_requested"

    # Revision feedback never mutates the authoritative PLAN.
    assert load_autonomous_plan(repository) == plan

    # The HUMAN_REQUIRED(development_blocked) boundary is restored for
    # the existing re-entry workflow.
    assert state.status == "human_required"
    assert state.human_required_reason == "development_blocked"
    assert state.last_stage_result == "human_required"
    assert state.current_plan_stage_id == "stage-002"
    assert state.plan_stage_count == 3

    boundary = load_autonomous_plan(repository)
    assert boundary.stages[1].status == "in_progress"
    assert boundary.stages[1].attempts == 3
    assert boundary.stages[1].max_attempts == 3

    audit = load_plan_revision_audit(
        task_directory,
        request.request_id,
    )
    assert audit is not None
    assert audit.decision == "revise"
    assert audit.current_plan == plan
