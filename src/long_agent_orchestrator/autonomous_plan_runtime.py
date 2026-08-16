"""Persistent PLAN runtime owned by the outer orchestrator."""

from pathlib import Path

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanError,
    AutonomousPlanStage,
    all_plan_stages_completed,
    autonomous_plan_path,
    begin_plan_stage,
    clear_plan_runtime_snapshot,
    completed_plan_stage_count,
    finish_plan_stage,
    get_plan_stage,
    load_autonomous_plan,
    load_plan_runtime_snapshot,
    next_ready_plan_stage,
    normalize_bootstrap_plan,
    save_autonomous_plan,
    save_plan_runtime_snapshot,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    save_autonomous_state,
)
from long_agent_orchestrator.stage_attempt_budget import (
    commit_pending_stage_attempt,
    enforce_exhausted_stage_attempt_boundary,
    escalate_stage_development_blocked,
)
from long_agent_orchestrator.stage_result import (
    StageResultDocument,
)
from long_agent_orchestrator.stage_runner import (
    NO_MARKER_RESULT,
    STAGE_COMPLETE_RESULT,
    StageResult,
)
from long_agent_orchestrator.verification import (
    VerificationResultJsonError,
    VerificationResultSchemaError,
    load_verification_result,
)


def sync_plan_state(
    state: AutonomousState,
    plan: AutonomousPlanDocument,
    repository_path: Path,
) -> None:
    """Mirror concise PLAN.json progress into autonomous-state.json."""

    state.plan_path = str(autonomous_plan_path(repository_path))
    state.plan_revision = plan.revision
    state.plan_stage_count = len(plan.stages)
    state.completed_plan_stages = completed_plan_stage_count(plan)
    state.last_plan_error = None


def load_current_plan_stage(
    *,
    state: AutonomousState,
    repository_path: Path,
) -> AutonomousPlanStage | None:
    """Load the current planned stage for prompt/finalizer context."""

    if not state.plan_required or state.current_plan_stage_id is None:
        return None

    try:
        plan = load_autonomous_plan(
            repository_path,
            expected_task_id=state.task_id,
        )
        sync_plan_state(state, plan, repository_path)
        return get_plan_stage(plan, state.current_plan_stage_id)
    except (FileNotFoundError, AutonomousPlanError):
        # The bootstrap stage legitimately has no PLAN.json before Claude writes it.
        return None


def prepare_next_plan_stage(
    *,
    state: AutonomousState,
    repository_path: Path,
    task_directory: Path,
) -> AutonomousPlanStage | None:
    """Select and persist the next ready PLAN.json stage.

    An interrupted/finalizer path may already have one in_progress stage; in
    that case it is returned without consuming another attempt.
    """

    if not state.plan_required:
        return None

    try:
        plan = load_autonomous_plan(
            repository_path,
            expected_task_id=state.task_id,
        )

        current_stage_id = state.current_plan_stage_id
        if current_stage_id is not None:
            current = get_plan_stage(plan, current_stage_id)
            if (
                current.status == "in_progress"
                or (
                    current.status == "blocked"
                    and state.stage_attempt_retry_pending
                )
            ):
                # Same-stage continuation seam. When a retryable
                # same-stage failure was recorded, this commencement
                # commits the next stage-local attempt durably before any
                # model call; replay after a crash sees the cleared
                # marker and never double-counts the attempt.
                #
                # An in-progress stage whose committed Development
                # attempt already terminated (max_turns family) with an
                # exhausted stage-local budget has no attempt N+1 to
                # continue: the Stage Attempt Controller escalates
                # HUMAN_REQUIRED(development_blocked) before any model
                # call. Crash replay of a still-authorized attempt is
                # unaffected — a terminated-result check owns the
                # distinction.
                if enforce_exhausted_stage_attempt_boundary(
                    state,
                    repository_path,
                    task_directory,
                ):
                    return None
                if (
                    not state.stage_attempt_retry_pending
                    and current.attempts
                    >= current.max_attempts
                    and state.handoff_ready
                    and state.last_stage_result
                    in ("stage_complete", "task_complete")
                ):
                    # A durable valid completion result was recorded but
                    # its PLAN progress was never applied (a crash
                    # between the finalizer/development result write and
                    # ``apply_plan_progress``). The stage needs its
                    # completion APPLIED by the existing completion
                    # seams, never another Development invocation — at
                    # an exhausted stage-local budget, returning the
                    # in-progress stage here would run an uncounted
                    # attempt N+1 past the hard boundary.
                    escalate_stage_development_blocked(
                        state,
                        task_directory,
                        stage_id=current.stage_id,
                        attempts_used=current.attempts,
                        max_attempts=current.max_attempts,
                        last_failure=(
                            state.last_error
                            or state.last_stage_result
                        ),
                    )
                    return None
                plan, state = commit_pending_stage_attempt(
                    state=state,
                    plan=plan,
                    stage_id=current_stage_id,
                    repository_path=repository_path,
                    task_directory=task_directory,
                )
                if state.status == "human_required":
                    return None
                current = get_plan_stage(plan, current_stage_id)
                sync_plan_state(state, plan, repository_path)
                state.current_plan_stage_title = current.title
                save_autonomous_state(state, task_directory)
                return current

        selected = next_ready_plan_stage(plan)
        if selected is None:
            sync_plan_state(state, plan, repository_path)
            state.current_plan_stage_id = None
            state.current_plan_stage_title = None
            if all_plan_stages_completed(plan):
                state.status = "paused"
                state.handoff_ready = False
                state.failure_kind = None
                state.last_stage_result = "plan_exhausted"
                state.last_plan_error = None
                state.last_error = None
            else:
                state.status = "blocked"
                state.handoff_ready = False
                state.failure_kind = "plan_blocked"
                state.last_stage_result = "plan_blocked"
                state.last_plan_error = (
                    "PLAN.json has no ready pending stage; check dependencies and blocked stages"
                )
                state.last_error = state.last_plan_error
            save_autonomous_state(state, task_directory)
            return None

        # Hard lifetime budget: PLAN attempts are compared directly.
        # An active Operator Intervention epoch is irrelevant here —
        # stage Development attempts are never epoch-renewable.
        plan = begin_plan_stage(
            plan,
            selected.stage_id,
            attempts_exhausted=(
                selected.attempts
                >= selected.max_attempts
            ),
        )
        save_autonomous_plan(repository_path, plan)
        save_plan_runtime_snapshot(task_directory, plan)
        selected = get_plan_stage(plan, selected.stage_id)
        sync_plan_state(state, plan, repository_path)
        state.current_plan_stage_id = selected.stage_id
        state.current_plan_stage_title = selected.title
        # A new logical stage owns a fresh stage-local attempt budget;
        # drop any stale retry marker from a previous stage identity.
        state.stage_attempt_retry_pending = False
        save_autonomous_state(state, task_directory)
        return selected
    except (FileNotFoundError, AutonomousPlanError) as exc:
        state.status = "blocked"
        state.handoff_ready = False
        state.failure_kind = "plan_invalid"
        state.last_stage_result = "plan_invalid"
        state.last_plan_error = str(exc)
        state.last_error = f"Persistent plan error: {exc}"
        save_autonomous_state(state, task_directory)
        return None


def apply_plan_progress(
    *,
    state: AutonomousState,
    repository_path: Path,
    task_directory: Path,
    stage_result: StageResult,
    stage_document: StageResultDocument | None,
) -> StageResult:
    """Apply a validated STAGE_RESULT.json to the orchestrator-owned plan.

    Returns a possibly downgraded stage result. A premature task_complete is
    converted to stage_complete so continuous mode keeps executing the plan.
    """

    if not state.plan_required or not stage_result.is_valid_completion:
        return stage_result

    if stage_document is None:
        return stage_result

    stage_id = state.current_plan_stage_id or "stage-001"

    try:
        try:
            verification_result = load_verification_result(task_directory)
        except FileNotFoundError as exc:
            raise VerificationResultSchemaError("verification-result.json is missing") from exc

        if verification_result.stage_id != stage_id:
            raise VerificationResultSchemaError(
                "verification-result.json stage_id mismatch: "
                f"expected {stage_id}, got {verification_result.stage_id}"
            )

        plan_snapshot = load_plan_runtime_snapshot(task_directory)
        if plan_snapshot is not None:
            # PLAN.json runtime and future-stage definitions are orchestrator-owned
            # during a development call. Ignore and restore any model edits.
            plan = plan_snapshot
            save_autonomous_plan(repository_path, plan)
        else:
            plan = load_autonomous_plan(
                repository_path,
                expected_task_id=state.task_id,
            )
            # The first call bootstraps the technical decomposition. Runtime
            # status supplied by the model is discarded before progress is applied.
            plan = normalize_bootstrap_plan(plan)
            save_autonomous_plan(repository_path, plan)

        current = get_plan_stage(plan, stage_id)

        # The bootstrap stage exists only after Claude creates PLAN.json.
        if current.status == "pending":
            # Hard lifetime budget: PLAN attempts are compared directly.
            plan = begin_plan_stage(
                plan,
                stage_id,
                attempts_exhausted=(
                    current.attempts
                    >= current.max_attempts
                ),
            )

            current = get_plan_stage(
                plan,
                stage_id,
            )

        # Hard lifetime budget: PLAN attempts are compared directly.
        # An active Operator Intervention epoch is irrelevant here —
        # stage Development attempts are never epoch-renewable.
        current_attempts_used = current.attempts

        plan = finish_plan_stage(
            plan,
            stage_id=stage_id,
            stage_number=stage_document.stage_number,
            summary=stage_document.summary,
            verification_passed=verification_result.passed,
            attempts_exhausted=(
                current_attempts_used
                >= current.max_attempts
            ),
        )
        save_autonomous_plan(repository_path, plan)
        clear_plan_runtime_snapshot(task_directory)
        current = get_plan_stage(plan, stage_id)
        sync_plan_state(state, plan, repository_path)
        if not verification_result.passed:
            if state.stage_count > 0:
                state.stage_count -= 1

            state.handoff_ready = False
            state.current_plan_stage_id = None
            state.current_plan_stage_title = None

            if current.status == "blocked":
                # Stage-local attempt budget exhausted: attempt N was the
                # last permitted attempt and still failed verification.
                # Durable fail closed — no attempt N+1, no further global
                # stage budget consumption.
                state.last_plan_error = (
                    f"{stage_id} failed external verification after "
                    f"{current_attempts_used} attempts "
                    f"(status={verification_result.status})"
                )
                escalate_stage_development_blocked(
                    state,
                    task_directory,
                    stage_id=stage_id,
                    attempts_used=current_attempts_used,
                    max_attempts=current.max_attempts,
                    last_failure=state.last_plan_error,
                )
            else:
                state.status = "paused"
                state.failure_kind = None
                state.last_stage_result = f"verification_{verification_result.status}"
                state.last_plan_error = (
                    f"{stage_id} external verification did not pass "
                    f"(status={verification_result.status}); "
                    "the stage remains pending"
                )

            state.last_error = state.last_plan_error
            save_autonomous_state(state, task_directory)
            return stage_result

        state.current_plan_stage_id = None
        state.current_plan_stage_title = None

        if stage_result.is_task_complete and not all_plan_stages_completed(plan):
            state.status = "paused"
            state.handoff_ready = True
            state.last_stage_result = "stage_complete"
            state.failure_kind = None
            state.last_plan_error = (
                "Claude reported task_complete before all PLAN.json stages "
                "were completed; downgraded to stage_complete"
            )
            state.last_error = state.last_plan_error
            save_autonomous_state(state, task_directory)
            return STAGE_COMPLETE_RESULT

        if stage_result.is_stage_complete and all_plan_stages_completed(plan):
            state.status = "paused"
            state.handoff_ready = False
            state.failure_kind = None
            state.last_stage_result = "plan_exhausted"
            state.last_plan_error = None
            state.last_error = None

        save_autonomous_state(state, task_directory)
        return stage_result
    except (
        VerificationResultJsonError,
        VerificationResultSchemaError,
    ) as exc:
        if state.stage_count > 0:
            state.stage_count -= 1
        state.status = "paused"
        state.handoff_ready = False
        state.failure_kind = "verification_invalid"
        state.last_stage_result = "verification_invalid"
        state.last_error = f"External verification result error: {exc}"
        save_autonomous_state(state, task_directory)
        return stage_result
    except (FileNotFoundError, AutonomousPlanError) as exc:
        # The stage is not accepted until its durable plan contract is valid.
        if state.stage_count > 0:
            state.stage_count -= 1
        state.status = "paused"
        state.handoff_ready = False
        state.failure_kind = None
        state.last_stage_result = "plan_invalid"
        state.last_plan_error = str(exc)
        state.last_error = f"Persistent plan error: {exc}"
        save_autonomous_state(state, task_directory)
        return NO_MARKER_RESULT
