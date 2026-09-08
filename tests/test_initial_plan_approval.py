"""Initial PLAN approval transaction semantics (Part A).

The approval gate binds the EXACT PLAN revision plus its content
fingerprint, only records/freezes that identity (never invoking
Development), and fails closed on any inconsistency. Revise feedback
re-enters the same planning-only gate; reject blocks. The input type is
human-only: no deadline fallback may resolve it.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanStage,
    PlanExecutionPolicy,
    load_autonomous_plan,
    plan_content_fingerprint,
    save_autonomous_plan,
)
from long_agent_orchestrator.autonomous_plan_bootstrap import (
    BootstrapExecutionPolicyCandidate,
    BootstrapPlanCandidate,
    build_bootstrap_planning_prompt,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
)
from long_agent_orchestrator.human_input import (
    load_pending_human_input,
)
from long_agent_orchestrator.human_input_runtime import (
    HumanResolution,
    save_human_resolution,
)
from long_agent_orchestrator.initial_plan_approval import (
    apply_initial_plan_approval_resolution,
    ensure_plan_approved_for_development,
    initial_plan_approval_request_id,
    prepare_initial_approval_recovery_state,
    publish_initial_plan_approval,
)

_FIXED_NOW = "2026-08-30T00:00:00+00:00"


def _utc_now_iso() -> str:
    return _FIXED_NOW


def _state(
    repository_path: Path,
    *,
    task_id: str = "approval-task",
) -> AutonomousState:
    return AutonomousState(
        task_id=task_id,
        repository_path=str(repository_path),
        task_description="Approval gate test task",
        base_commit="abc123",
        status="paused",
        plan_required=True,
        initial_plan_approval_required=True,
    )


def _plan(
    *,
    task_id: str = "approval-task",
    revision: int = 1,
    title: str = "Foundation",
) -> AutonomousPlanDocument:
    return AutonomousPlanDocument(
        task_id=task_id,
        objective="Implement in bounded stages.",
        revision=revision,
        execution_policy=PlanExecutionPolicy(
            development_max_turns=12,
            rationale="Small bounded stages.",
        ),
        stages=[
            AutonomousPlanStage(
                stage_id="stage-001",
                title=title,
                objective="Implement the foundation.",
                dependencies=[],
                acceptance_criteria=["Foundation complete."],
                verification_commands=["git status --short"],
            ),
            AutonomousPlanStage(
                stage_id="stage-002",
                title="Integration",
                objective="Integrate and verify.",
                dependencies=["stage-001"],
                acceptance_criteria=["Integration complete."],
                verification_commands=["git status --short"],
            ),
        ],
    )


def test_bootstrap_prompt_defines_turn_and_fuse_semantics(
    tmp_path: Path,
) -> None:
    state = _state(tmp_path / "repo")

    prompt = build_bootstrap_planning_prompt(state=state)

    assert "backend-accounted agentic iteration" in prompt
    assert "not one tool call" in prompt
    assert "runaway fuse, not a target" in prompt
    assert "at most three Development attempts" in prompt
    assert "First decompose the task into bounded stages" in prompt
    assert "largest normally sized stage" in prompt
    assert "Do not inflate the fuse" in prompt
    assert "there is no sizing quota" in prompt


def _publish(
    tmp_path: Path,
    *,
    revision: int = 1,
    title: str = "Foundation",
    task_id: str = "approval-task",
) -> tuple[AutonomousState, Path, AutonomousPlanDocument]:
    repository_path = tmp_path / "repo"
    repository_path.mkdir(exist_ok=True)
    task_directory = tmp_path / "state" / "tasks" / task_id
    task_directory.mkdir(parents=True, exist_ok=True)

    state = _state(repository_path, task_id=task_id)
    plan = _plan(task_id=task_id, revision=revision, title=title)
    save_autonomous_plan(repository_path, plan)

    publish_initial_plan_approval(
        state=state,
        task_directory=task_directory,
        plan=plan,
        utc_now_iso=_utc_now_iso,
    )
    return state, task_directory, plan


def _resolution(
    task_directory: Path,
    *,
    message: str,
    task_id: str = "approval-task",
    request_id: str | None = None,
    source: str = "human",
) -> HumanResolution:
    pending = load_pending_human_input(task_directory)
    assert pending is not None
    return HumanResolution(
        schema_version=1,
        task_id=task_id,
        request_id=request_id or pending.request_id,
        question=pending.question,
        recommendation=pending.recommendation,
        fallback=pending.fallback,
        resolution=message,
        source=source,
        resolved_at=_FIXED_NOW,
        input_type="initial_plan_approval",
    )


def test_publish_moves_state_to_durable_approval_wait(
    tmp_path: Path,
) -> None:
    state, task_directory, plan = _publish(tmp_path)

    saved = load_autonomous_state(task_directory)
    assert saved is not None
    assert saved.status == "waiting_input"
    assert saved.pending_input_type == "initial_plan_approval"
    assert saved.approved_plan_revision is None
    assert saved.approved_plan_fingerprint is None
    assert saved.last_stage_result == "initial_plan_pending_approval"
    # The planning session must never be resumable as Development.
    assert saved.claude_session_id is None
    assert saved.current_stage_session_id is None

    pending = load_pending_human_input(task_directory)
    assert pending is not None
    assert pending.input_type == "initial_plan_approval"
    assert pending.deadline is None
    expected_request_id = initial_plan_approval_request_id(
        state.task_id,
        plan.revision,
        plan_content_fingerprint(plan),
    )
    assert pending.request_id == expected_request_id


def test_request_id_is_content_bound_and_idempotent() -> None:
    fingerprint = "sha256:" + "ab" * 32
    first = initial_plan_approval_request_id("task", 1, fingerprint)
    second = initial_plan_approval_request_id("task", 1, fingerprint)
    assert first == second

    bumped_revision = initial_plan_approval_request_id(
        "task",
        2,
        fingerprint,
    )
    other_fingerprint = initial_plan_approval_request_id(
        "task",
        1,
        "sha256:" + "cd" * 32,
    )
    assert bumped_revision != first
    assert other_fingerprint != first


def test_approval_freezes_exact_revision_and_fingerprint(
    tmp_path: Path,
) -> None:
    state, task_directory, plan = _publish(tmp_path)
    resolution = _resolution(task_directory, message="approve")

    result = apply_initial_plan_approval_resolution(
        state=state,
        task_directory=task_directory,
        repository_path=Path(state.repository_path),
        resolution=resolution,
    )

    assert result.action == "approved"
    saved = load_autonomous_state(task_directory)
    assert saved is not None
    assert saved.status == "paused"
    assert saved.last_stage_result == "initial_plan_approved"
    assert saved.approved_plan_revision == plan.revision
    assert saved.approved_plan_fingerprint == plan_content_fingerprint(
        plan
    )
    assert saved.approved_plan_at == _FIXED_NOW
    # Approval only records the decision: Development has not started.
    assert saved.current_plan_stage_id is None
    assert saved.completed_plan_stages == 0
    # The gate and its transaction files are consumed.
    assert load_pending_human_input(task_directory) is None
    assert not (
        task_directory / "initial-plan-approval-request.json"
    ).exists()


def test_plan_revision_changed_after_review_fails_closed(
    tmp_path: Path,
) -> None:
    state, task_directory, _plan_v1 = _publish(tmp_path)
    repository_path = Path(state.repository_path)

    # The PLAN on disk advances to revision 2 after the human reviewed
    # revision 1. Approving the stale request must fail closed.
    save_autonomous_plan(repository_path, _plan(revision=2))

    resolution = _resolution(task_directory, message="approve")
    result = apply_initial_plan_approval_resolution(
        state=state,
        task_directory=task_directory,
        repository_path=repository_path,
        resolution=resolution,
    )

    assert result.action == "blocked"
    assert "changed after review" in (result.message or "")
    saved = load_autonomous_state(task_directory)
    assert saved is not None
    assert saved.status == "blocked"
    assert saved.failure_kind == "initial_plan_approval_blocked"
    assert saved.approved_plan_revision is None
    assert saved.approved_plan_fingerprint is None


def test_plan_content_changed_after_review_fails_closed(
    tmp_path: Path,
) -> None:
    state, task_directory, _plan_v1 = _publish(tmp_path)
    repository_path = Path(state.repository_path)

    # Same revision number, different content: the fingerprint must
    # catch the mutation.
    save_autonomous_plan(
        repository_path,
        _plan(revision=1, title="Renamed behind the reviewer's back"),
    )

    resolution = _resolution(task_directory, message="approve")
    result = apply_initial_plan_approval_resolution(
        state=state,
        task_directory=task_directory,
        repository_path=repository_path,
        resolution=resolution,
    )

    assert result.action == "blocked"
    assert "fingerprint" in (result.message or "")
    saved = load_autonomous_state(task_directory)
    assert saved is not None
    assert saved.status == "blocked"
    assert saved.approved_plan_revision is None


def test_missing_plan_fails_closed(tmp_path: Path) -> None:
    state, task_directory, _plan_doc = _publish(tmp_path)
    repository_path = Path(state.repository_path)
    (repository_path / "docs" / "agent" / "PLAN.json").unlink()

    resolution = _resolution(task_directory, message="approve")
    result = apply_initial_plan_approval_resolution(
        state=state,
        task_directory=task_directory,
        repository_path=repository_path,
        resolution=resolution,
    )

    assert result.action == "blocked"
    saved = load_autonomous_state(task_directory)
    assert saved is not None
    assert saved.status == "blocked"
    assert saved.approved_plan_revision is None


def test_missing_request_artifact_fails_closed(tmp_path: Path) -> None:
    state, task_directory, _plan_doc = _publish(tmp_path)
    resolution = _resolution(task_directory, message="approve")
    (task_directory / "initial-plan-approval-request.json").unlink()

    result = apply_initial_plan_approval_resolution(
        state=state,
        task_directory=task_directory,
        repository_path=Path(state.repository_path),
        resolution=resolution,
    )

    assert result.action == "blocked"
    assert "missing" in (result.message or "")


def test_mismatched_request_id_fails_closed(tmp_path: Path) -> None:
    state, task_directory, _plan_doc = _publish(tmp_path)
    resolution = _resolution(
        task_directory,
        message="approve",
        request_id="initial-plan-approval-stale0000000000",
    )

    result = apply_initial_plan_approval_resolution(
        state=state,
        task_directory=task_directory,
        repository_path=Path(state.repository_path),
        resolution=resolution,
    )

    assert result.action == "blocked"
    assert "request_id" in (result.message or "")


def test_fallback_source_cannot_resolve_approval(
    tmp_path: Path,
) -> None:
    state, task_directory, _plan_doc = _publish(tmp_path)
    resolution = _resolution(
        task_directory,
        message="approve",
        source="fallback",
    )

    result = apply_initial_plan_approval_resolution(
        state=state,
        task_directory=task_directory,
        repository_path=Path(state.repository_path),
        resolution=resolution,
    )

    assert result.action == "blocked"
    assert "fallback" in (result.message or "")
    saved = load_autonomous_state(task_directory)
    assert saved is not None
    assert saved.approved_plan_revision is None


def test_reject_blocks_and_clears_gate(tmp_path: Path) -> None:
    state, task_directory, _plan_doc = _publish(tmp_path)
    # Only the exact rejection token carries reject authority; anything
    # else is revision feedback.
    resolution = _resolution(
        task_directory,
        message="reject",
    )

    result = apply_initial_plan_approval_resolution(
        state=state,
        task_directory=task_directory,
        repository_path=Path(state.repository_path),
        resolution=resolution,
    )

    assert result.action == "rejected"
    saved = load_autonomous_state(task_directory)
    assert saved is not None
    assert saved.status == "blocked"
    assert saved.failure_kind == "initial_plan_rejected"
    assert saved.approved_plan_revision is None
    # Rejection is terminal for the gate: no Development leak path.
    assert saved.current_plan_stage_id is None
    assert load_pending_human_input(task_directory) is None
    assert not (
        task_directory / "initial-plan-approval-request.json"
    ).exists()


def test_ambiguous_messages_never_approve_or_reject(
    tmp_path: Path,
) -> None:
    # Only exact tokens carry approve/reject authority: an ambiguous
    # message must be treated as revision feedback, never as a decision.
    for message in ("approved!", "reject: wrong plan", "yes", "ok"):
        state, task_directory, _plan_doc = _publish(tmp_path)
        resolution = _resolution(task_directory, message=message)

        result = apply_initial_plan_approval_resolution(
            state=state,
            task_directory=task_directory,
            repository_path=Path(state.repository_path),
            resolution=resolution,
        )

        assert result.action == "revision_requested", message
        assert result.revision_feedback == message
        saved = load_autonomous_state(task_directory)
        assert saved is not None
        assert saved.status == "waiting_input"
        assert saved.approved_plan_revision is None


def test_revise_keeps_gate_and_returns_feedback(tmp_path: Path) -> None:
    state, task_directory, _plan_doc = _publish(tmp_path)
    feedback = "Split stage-001 into smaller slices"
    resolution = _resolution(task_directory, message=feedback)

    result = apply_initial_plan_approval_resolution(
        state=state,
        task_directory=task_directory,
        repository_path=Path(state.repository_path),
        resolution=resolution,
    )

    assert result.action == "revision_requested"
    assert result.revision_feedback == feedback
    saved = load_autonomous_state(task_directory)
    assert saved is not None
    # The gate stays armed: the task remains waiting for a NEW proposal
    # through the same planning-only path. No Development can leak.
    assert saved.status == "waiting_input"
    assert saved.pending_input_type == "initial_plan_approval"
    assert saved.approved_plan_revision is None
    assert saved.current_plan_stage_id is None
    pending = load_pending_human_input(task_directory)
    assert pending is not None
    assert pending.input_type == "initial_plan_approval"
    assert (
        task_directory / "initial-plan-approval-request.json"
    ).exists()


def test_wrong_input_type_resolution_is_rejected(
    tmp_path: Path,
) -> None:
    state, task_directory, _plan_doc = _publish(tmp_path)
    resolution = _resolution(task_directory, message="approve")
    resolution = HumanResolution(
        schema_version=1,
        task_id=resolution.task_id,
        request_id=resolution.request_id,
        question=resolution.question,
        recommendation=resolution.recommendation,
        fallback=resolution.fallback,
        resolution="approve",
        source="human",
        resolved_at=_FIXED_NOW,
        input_type="stage_decision",
    )

    with pytest.raises(ValueError):
        apply_initial_plan_approval_resolution(
            state=state,
            task_directory=task_directory,
            repository_path=Path(state.repository_path),
            resolution=resolution,
        )


def test_residual_resolution_routes_recovery_back_to_gate(
    tmp_path: Path,
) -> None:
    state, task_directory, _plan_doc = _publish(tmp_path)
    resolution = _resolution(task_directory, message="approve")
    save_human_resolution(resolution, task_directory)

    # A crash between persisting the resolution and applying it leaves
    # the state waiting. Resume must route back to the gate handler.
    crashed = state.model_copy(deep=True)
    crashed.status = "running"

    prepared = prepare_initial_approval_recovery_state(
        state=crashed,
        task_directory=task_directory,
    )

    assert prepared is not crashed
    assert prepared.status == "waiting_input"
    assert prepared.pending_input_type == "initial_plan_approval"
    assert prepared.handoff_ready is False
    assert prepared.last_stage_result == "initial_plan_pending_approval"
    # The original state object is not mutated.
    assert crashed.status == "running"


def test_ensure_plan_approved_gate_matrix(tmp_path: Path) -> None:
    repository_path = tmp_path / "repo"
    repository_path.mkdir()
    plan = _plan()
    save_autonomous_plan(repository_path, plan)
    reloaded = load_autonomous_plan(repository_path)
    fingerprint = plan_content_fingerprint(reloaded)

    legacy = _state(repository_path)
    legacy.initial_plan_approval_required = False
    assert ensure_plan_approved_for_development(legacy, None) is None

    state = _state(repository_path)

    assert (
        ensure_plan_approved_for_development(state, None) is not None
    )

    state.approved_plan_revision = None
    assert (
        ensure_plan_approved_for_development(state, reloaded)
        is not None
    )

    state.approved_plan_revision = plan.revision + 1
    state.approved_plan_fingerprint = fingerprint
    assert (
        ensure_plan_approved_for_development(state, reloaded)
        is not None
    )

    state.approved_plan_revision = plan.revision
    state.approved_plan_fingerprint = "sha256:" + "ff" * 32
    assert (
        ensure_plan_approved_for_development(state, reloaded)
        is not None
    )

    state.approved_plan_fingerprint = fingerprint
    assert ensure_plan_approved_for_development(state, reloaded) is None


def test_execution_policy_candidate_rejects_invalid_fuses() -> None:
    # development_max_turns must be a positive integer.
    with pytest.raises(ValidationError):
        BootstrapExecutionPolicyCandidate(
            development_max_turns=0,
            rationale="bad",
        )

    # The rationale must not be blank.
    with pytest.raises(ValidationError):
        BootstrapExecutionPolicyCandidate(
            development_max_turns=10,
            rationale="   ",
        )

    # The execution policy itself is REQUIRED in the candidate.
    with pytest.raises(ValidationError):
        BootstrapPlanCandidate.model_validate(
            {
                "objective": "Task",
                "stages": [
                    {
                        "stage_id": "stage-001",
                        "title": "Only",
                        "objective": "Do it",
                        "dependencies": [],
                        "acceptance_criteria": ["Done."],
                        "verification_commands": ["git status"],
                    }
                ],
            }
        )

    # Runtime fields cannot be smuggled into stage candidates.
    with pytest.raises(ValidationError):
        BootstrapPlanCandidate.model_validate(
            {
                "objective": "Task",
                "execution_policy": {
                    "development_max_turns": 10,
                    "rationale": "bounded",
                },
                "stages": [
                    {
                        "stage_id": "stage-001",
                        "title": "Only",
                        "objective": "Do it",
                        "dependencies": [],
                        "acceptance_criteria": ["Done."],
                        "verification_commands": ["git status"],
                        "status": "completed",
                    }
                ],
            }
        )


def test_plan_execution_policy_schema_bounds() -> None:
    with pytest.raises(ValidationError):
        PlanExecutionPolicy(
            development_max_turns=0,
            rationale="bad",
        )

    with pytest.raises(ValidationError):
        PlanExecutionPolicy(
            development_max_turns=5,
            rationale="",
        )

    policy = PlanExecutionPolicy(
        development_max_turns=1,
        rationale="minimal",
    )
    assert policy.development_max_turns == 1


def test_legacy_plan_without_execution_policy_loads(
    tmp_path: Path,
) -> None:
    # Old archives predate execution_policy; loading must keep None and
    # the resume path must keep using state.max_turns for them.
    legacy = {
        "schema_version": 1,
        "task_id": "legacy-task",
        "objective": "Legacy task.",
        "revision": 1,
        "stages": [
            {
                "stage_id": "stage-001",
                "title": "Only",
                "objective": "Do it.",
                "dependencies": [],
                "acceptance_criteria": ["Done."],
                "verification_commands": ["git status --short"],
            }
        ],
    }
    repository_path = tmp_path / "repo"
    (repository_path / "docs" / "agent").mkdir(parents=True)
    (repository_path / "docs" / "agent" / "PLAN.json").write_text(
        json.dumps(legacy),
        encoding="utf-8",
    )

    plan = load_autonomous_plan(
        repository_path,
        expected_task_id="legacy-task",
    )
    assert plan.execution_policy is None
