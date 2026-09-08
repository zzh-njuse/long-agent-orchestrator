"""Stage-local Development attempt budget + same-stage retry semantics.

Core invariant (Phase 3D):

    LOGICAL_STAGE != DEVELOPMENT_ATTEMPT

One logical PLAN stage may require several Development attempts
(Stage-008 attempt 1 / attempt 2 / attempt 3 still belong to one logical
stage). Therefore:

- the global ``max_stages`` budget counts only DISTINCT logical stages
  started in a continuous run; same-stage re-development never consumes
  a global stage slot;
- every logical PLAN stage owns a durable, Controller-owned stage-local
  attempt budget persisted in PLAN.json (``attempts`` / ``max_attempts``,
  design default 3 — docs/agent/PROTOCOL.md). It is a HARD LIFETIME
  budget for one logical PLAN-stage incarnation:

    0 <= attempts <= max_attempts

  must always hold in Controller-written PLAN state, so a persisted
  ``attempts > max_attempts`` (for example a completed 4/3 stage) is
  never produced by Controller code;
- when the stage-local budget is exhausted the Controller escalates
  ``HUMAN_REQUIRED(reason=development_blocked)`` instead of starting
  attempt N+1 or silently consuming global budget. This holds at every
  seam: a terminated Development attempt (``max_turns`` family) whose
  bounded recovery is unavailable escalates through
  ``enforce_exhausted_stage_attempt_boundary``, and no commencement
  seam may run Development once
  ``development_commencement_authorized`` answers False;
- exhaustion guards Development COMMENCEMENT only. It never suppresses
  the FINALIZATION of an already-committed attempt: a Development
  invocation that consumed the final legal attempt still owns its
  ordinary read-only Structured Finalizer window, measured by THAT
  attempt's local recovery chain (``recovery_local_chain_usage``),
  never by the finalizers that closed earlier attempts of the same
  stage. The finalizer may complete the stage at exactly
  ``max_attempts`` (``completed 3/3``); it may never start attempt
  N+1, so ``attempts`` never exceeds ``max_attempts``;
- an Operator Intervention / Autonomy Epoch NEVER renews this budget.
  Stage Development attempts are not an epoch-renewable counter: a
  ``stage_recovery`` anchor reauthorizes only the bounded
  Recovery/finalizer window for the failure point, and operator
  guidance is non-authoritative by construction. The only supported
  ways to obtain more Development on an exhausted logical stage are
  (1) the existing explicit human-approved PLAN revision and (2) the
  bounded automatic structural split
  (``plan_stage_split.apply_structural_stage_split``); both replace
  the failed stage with fresh incarnations reset to ``attempts = 0``
  and neither ever persists ``attempts > max_attempts``;
- exhausted bounded recovery alone is NOT that boundary: while the
  stage-local Development budget remains,
  ``recovery_exhaustion_development_remaining`` authorizes rerouting
  the SAME lifecycle invocation into the next Development attempt
  through the ``stage_attempt_retry_pending`` ->
  ``commit_pending_stage_attempt`` seam (Round 2 lifecycle contract).

What consumes a stage attempt (and what does not):

A. Development attempt — one real Worker development invocation for the
   current logical stage. Exactly one attempt is committed per such
   invocation, durably BEFORE the model call starts.
B. API / transient retries inside one invocation — never consume an
   attempt; they are internal to one logical invocation.
C. Structured-finalizer protocol handling — the finalizer call itself is
   not a development attempt. Its acceptance-incomplete verdict records a
   retryable same-stage failure; the NEXT development commencement
   commits the next attempt.
D. Recovery finalizers (max_turns / crash / idle timeout) — not a
   development attempt; they finalize, they do not develop.
E. Task Audit Repair — never touches the stage attempt budget, and stage
   retries never increment ``repair_round``. Repair-PLAN stages start
   with their own fresh budget.

Durability / replay safety:

- verification-failed retries commit their attempt through the existing
  ``pending -> in_progress`` transition (``begin_plan_stage``), which is
  idempotent under replay because an already-``in_progress`` stage is
  continued without consuming another attempt;
- acceptance-incomplete retries set ``stage_attempt_retry_pending`` when
  the failure is recorded; the next development commencement for the same
  logical stage commits the attempt and clears the marker. A crash after
  the commit replays into the cleared-marker path, so the same physical
  attempt is never counted twice;
- terminated attempts (``max_turns`` family) never carry the marker, so
  EVERY development commencement for them — including a legacy direct
  ``autonomous-resume`` invocation — must route through a commencement
  seam (``begin_plan_stage`` or the recovery-exhaustion reroute's
  marker -> ``commit_pending_stage_attempt`` chain) before its model
  call; ``uncommitted_development_continuation`` names that obligation,
  while the retired-epoch/cleared-marker crash window keeps replaying
  the already-committed attempt without a second increment.
"""

from pathlib import Path

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanError,
    AutonomousPlanSchemaError,
    AutonomousPlanStage,
    get_plan_stage,
    load_autonomous_plan,
    load_plan_runtime_snapshot,
    normalize_bootstrap_plan,
    save_autonomous_plan,
    save_plan_runtime_snapshot,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    save_autonomous_state,
)
from long_agent_orchestrator.failure_provenance import (
    FailureSignalProvenance,
)
from long_agent_orchestrator.human_required_escalation import (
    enter_human_required,
)

# Stage results that route back into Development of the SAME logical
# stage. These are re-development attempts, never new logical stages, so
# they must not consume the global ``max_stages`` budget.
SAME_STAGE_RETRY_RESULTS: frozenset[str] = frozenset(
    {
        "verification_failed",
        "verification_timeout",
        "verification_setup_error",
        "verification_rejected",
        "finalizer_stage_acceptance_incomplete",
        # legacy persisted state
        "finalizer_development_required",
    }
)

# Stage results that TERMINATE the committed Development attempt without
# authorizing the next one — the retryable ``max_turns`` failure family
# that routes into bounded finalizer recovery. Unlike
# SAME_STAGE_RETRY_RESULTS these failures are recorded without the
# retry-pending marker: the committed attempt is already spent, so a
# later Development execution for the same logical stage would be an
# uncounted attempt N+1. Once the stage-local budget is exhausted, the
# existing HUMAN_REQUIRED(development_blocked) authority — not another
# Development invocation — owns the boundary.
TERMINATED_DEVELOPMENT_ATTEMPT_RESULTS: frozenset[str] = frozenset(
    {
        "max_turns",
        "context_limit",
        "idle_timeout",
        "model_progress_timeout",
        "tool_execution_timeout",
        "timeout",
        "api_retry_exhausted",
        "no_marker",
        "recovery_incomplete",
        "structured_finalizer_invalid",
    }
)


def is_same_stage_retry_result(
    last_stage_result: str | None,
) -> bool:
    """True when the recorded result re-routes to the same logical stage."""
    return last_stage_result in SAME_STAGE_RETRY_RESULTS


def is_terminated_development_attempt_result(
    last_stage_result: str | None,
) -> bool:
    """True when the recorded result ended the committed attempt.

    Such a result leaves no pending retry commit: only the bounded
    recovery budget (a finalizer, never Development) or a freshly
    authorized attempt may continue the stage.
    """
    return (
        last_stage_result
        in TERMINATED_DEVELOPMENT_ATTEMPT_RESULTS
    )


def stage_attempts_exhausted_detail(
    *,
    stage_id: str,
    attempts_used: int,
    max_attempts: int,
    last_failure: str | None,
) -> str:
    """Structured HUMAN_REQUIRED detail for an exhausted stage budget."""
    failure = (last_failure or "unknown").strip() or "unknown"
    return (
        f"Stage {stage_id} exhausted its stage-local Development "
        f"attempt budget: {attempts_used}/{max_attempts} attempts "
        f"used. Last failure: {failure}"
    )


def escalate_stage_development_blocked(
    state: AutonomousState,
    task_directory: Path,
    *,
    stage_id: str,
    attempts_used: int,
    max_attempts: int,
    last_failure: str | None,
) -> None:
    """Durable fail-closed escalation for an exhausted stage budget.

    Mutates ``state`` in place and persists it, so callers that pass
    their live state object (plan runtime / recovery seams) observe the
    HUMAN_REQUIRED macro state immediately.
    """
    escalated = enter_human_required(
        state,
        reason="development_blocked",
        detail=stage_attempts_exhausted_detail(
            stage_id=stage_id,
            attempts_used=attempts_used,
            max_attempts=max_attempts,
            last_failure=last_failure,
        ),
    )

    escalated.failure_signal_provenance = FailureSignalProvenance(
        signal="development_blocked",
        producer_domain="stage_attempt_budget",
        cause="stage_attempt_exhausted",
        stage_id=stage_id,
        attempts_used=attempts_used,
        max_attempts=max_attempts,
    )

    for field_name in AutonomousState.model_fields:
        setattr(
            state,
            field_name,
            getattr(escalated, field_name),
        )

    save_autonomous_state(
        state,
        task_directory,
    )


def _normalize_bootstrap_plan_for_budget(
    state: AutonomousState,
    plan: AutonomousPlanDocument,
    repository_path: Path,
    task_directory: Path,
) -> AutonomousPlanDocument:
    """Establish Controller-owned budget state during bootstrap.

    The bootstrap development attempt runs before any orchestrator-owned
    PLAN snapshot exists, so PLAN.json may still carry model-authored
    runtime values when the first retryable failure is recorded. Discard
    them, commit the bootstrap attempt for the current stage, and persist
    the pre-retry snapshot exactly like later stages do.
    """
    normalized = normalize_bootstrap_plan(plan)

    bootstrap_stage_id = (
        state.current_plan_stage_id or "stage-001"
    )

    updated = normalized.model_copy(deep=True)
    bootstrap_stage = get_plan_stage(
        updated,
        bootstrap_stage_id,
    )
    bootstrap_stage.status = "in_progress"
    bootstrap_stage.attempts = 1

    validated = AutonomousPlanDocument.model_validate(
        updated.model_dump(mode="json")
    )
    save_autonomous_plan(repository_path, validated)
    save_plan_runtime_snapshot(task_directory, validated)
    return validated


def record_retryable_stage_attempt_failure(
    state: AutonomousState,
    repository_path: Path,
    task_directory: Path,
) -> AutonomousState:
    """Record a retryable same-stage Development failure.

    Called at the durable failure-recording seam (structured finalizer
    ``current_stage_acceptance_incomplete``), exactly once per recorded
    failure. When the stage-local budget still has room, the next
    development commencement is authorized via
    ``stage_attempt_retry_pending``; when it is exhausted the task
    escalates to HUMAN_REQUIRED(development_blocked) and no attempt N+1
    may start.

    Mutates and returns ``state``.
    """
    if not state.plan_required:
        return state

    try:
        plan = load_autonomous_plan(
            repository_path,
            expected_task_id=state.task_id,
        )
    except (FileNotFoundError, AutonomousPlanError):
        # Missing/invalid PLAN is handled by the existing plan_invalid /
        # plan_blocked seams; the budget has nothing to count yet.
        return state

    if load_plan_runtime_snapshot(task_directory) is None:
        try:
            plan = _normalize_bootstrap_plan_for_budget(
                state,
                plan,
                repository_path,
                task_directory,
            )
        except (
            AutonomousPlanError,
            ValueError,
        ):
            return state

    stage_id = state.current_plan_stage_id or "stage-001"
    try:
        stage = get_plan_stage(plan, stage_id)
    except AutonomousPlanSchemaError:
        return state

    # Hard lifetime budget: PLAN attempts are compared directly, never
    # through Autonomy Epoch arithmetic.
    attempts_used = stage.attempts

    if attempts_used >= stage.max_attempts:
        escalate_stage_development_blocked(
            state,
            task_directory,
            stage_id=stage.stage_id,
            attempts_used=attempts_used,
            max_attempts=stage.max_attempts,
            last_failure=(
                state.last_error or state.last_stage_result
            ),
        )
        return state

    state.stage_attempt_retry_pending = True
    return state


def commit_pending_stage_attempt(
    *,
    state: AutonomousState,
    plan: AutonomousPlanDocument,
    stage_id: str,
    repository_path: Path,
    task_directory: Path,
) -> tuple[
    AutonomousPlanDocument,
    AutonomousState,
]:
    """Commit the next attempt for an in-progress logical stage.

    Called at the same-stage continuation seam
    (``prepare_next_plan_stage``) before any model invocation. When
    ``stage_attempt_retry_pending`` is set, the recorded retryable
    failure becomes a committed attempt: PLAN ``attempts`` is durably
    incremented and the marker is cleared. Replaying after a crash sees a
    cleared marker and continues the already-committed attempt without
    double-counting. When the budget is already exhausted the task
    escalates fail closed instead of starting attempt N+1 — the refusal
    is the authoritative commencement boundary, so an increment past
    ``max_attempts`` can never be persisted (not even by an Operator
    Intervention epoch, which never renews Development attempts).
    """
    if not state.stage_attempt_retry_pending:
        return plan, state

    stage = get_plan_stage(plan, stage_id)

    # Hard lifetime budget: PLAN attempts are compared directly, never
    # through Autonomy Epoch arithmetic.
    attempts_used = stage.attempts

    if attempts_used >= stage.max_attempts:
        escalate_stage_development_blocked(
            state,
            task_directory,
            stage_id=stage.stage_id,
            attempts_used=attempts_used,
            max_attempts=stage.max_attempts,
            last_failure=(
                state.last_error or state.last_stage_result
            ),
        )
        return plan, state

    updated = plan.model_copy(deep=True)
    pending_stage = get_plan_stage(updated, stage_id)

    if pending_stage.status == "blocked":
        pending_stage.status = "in_progress"
    elif pending_stage.status != "in_progress":
        raise AutonomousPlanSchemaError(
            f"cannot commit retry for {stage_id}: "
            f"status is {pending_stage.status}"
        )

    pending_stage.attempts += 1
    validated = AutonomousPlanDocument.model_validate(
        updated.model_dump(mode="json")
    )
    save_autonomous_plan(repository_path, validated)
    # The pre-call snapshot must carry the committed attempt too:
    # apply_plan_progress restores it before progress is applied, and
    # recovery restores it before a finalizer runs.
    save_plan_runtime_snapshot(task_directory, validated)

    state.stage_attempt_retry_pending = False
    save_autonomous_state(state, task_directory)

    return validated, state


def _terminated_attempt_shape(
    state: AutonomousState,
    repository_path: Path,
    task_directory: Path,
) -> tuple[str, int, int] | None:
    """Return ``(stage_id, attempts_used, max_attempts)`` for the
    in-progress terminated-attempt continuation shape, otherwise ``None``.

    The shape holds when the task owns a persistent PLAN whose current
    stage is ``in_progress`` and the recorded ``last_stage_result``
    terminated the committed Development attempt (``max_turns`` family)
    without authorizing the next one. Budget exhaustion is deliberately
    NOT part of the shape: callers compose it with their own boundary
    policy (escalation, reroute) so the attempt-budget interpretation
    stays defined exactly once.
    """

    if not state.plan_required:
        return None

    # A pending retry commit owns attempt authorization (and its own
    # exhaustion check) at ``commit_pending_stage_attempt``.
    if state.stage_attempt_retry_pending:
        return None

    # Same-stage-retry results never terminate the committed attempt:
    # their replay semantics (including crash replay after the commit)
    # belong to the retry-pending seam above.
    if not is_terminated_development_attempt_result(
        state.last_stage_result
    ):
        return None

    stage_id = state.current_plan_stage_id
    if stage_id is None:
        # Without a current in-progress identity, the next commencement
        # goes through ``begin_plan_stage``, which already enforces the
        # budget for pending stages.
        return None

    try:
        plan = load_autonomous_plan(
            repository_path,
            expected_task_id=state.task_id,
        )
        stage = get_plan_stage(plan, stage_id)
    except (FileNotFoundError, AutonomousPlanError):
        # Missing/invalid PLAN is owned by the plan_invalid seams.
        return None

    if stage.status != "in_progress":
        # Only the in-progress continuation shape can bypass the
        # ``begin_plan_stage`` attempt accounting.
        return None

    # Hard lifetime budget: PLAN attempts are compared directly, never
    # through Autonomy Epoch arithmetic.
    return stage.stage_id, stage.attempts, stage.max_attempts


def _terminated_attempt_exhaustion(
    state: AutonomousState,
    repository_path: Path,
    task_directory: Path,
) -> tuple[str, int, int] | None:
    """Return ``(stage_id, attempts_used, max_attempts)`` when the
    in-progress stage's Development budget is exhausted over a
    terminated attempt, otherwise ``None``.

    Internal shape shared by the commencement predicate and the
    escalation seam so the boundary is defined exactly once.
    """

    shape = _terminated_attempt_shape(
        state,
        repository_path,
        task_directory,
    )

    if shape is None:
        return None

    _stage_id, attempts_used, max_attempts = shape

    if attempts_used < max_attempts:
        return None

    return shape


def development_commencement_authorized(
    state: AutonomousState,
    repository_path: Path,
    task_directory: Path,
) -> bool:
    """Stage Attempt Controller predicate: may Development begin now?

    Answers ``False`` only when every durable fact is already known
    that another Development execution for the current logical stage
    would be an uncounted attempt past the stage-local budget:

    - the task owns a persistent PLAN whose current stage is
      ``in_progress`` (the same-stage continuation shape);
    - the recorded ``last_stage_result`` terminated the committed
      Development attempt without authorizing another one (the
      ``max_turns`` family);
    - the stage-local attempt budget is exhausted. The budget is the
      hard PLAN lifetime count, so an active Operator Intervention
      epoch never changes this answer.

    Everything else stays authorized: crash replay of an in-flight
    committed attempt, attempts still remaining (the existing
    commencement seams commit them), retry-pending failures (the commit
    seam owns them), pending stages (``begin_plan_stage`` owns them),
    and legacy no-PLAN tasks.
    """

    return (
        _terminated_attempt_exhaustion(
            state,
            repository_path,
            task_directory,
        )
        is None
    )


def enforce_exhausted_stage_attempt_boundary(
    state: AutonomousState,
    repository_path: Path,
    task_directory: Path,
) -> bool:
    """Durable fail-closed escalation at a continuation seam.

    Recovery-unavailable and development-commencement seams call this
    when a retryable Development failure (``max_turns`` family) cannot
    continue bounded recovery. When no Development authorization
    remains for the current logical stage it escalates the existing
    ``HUMAN_REQUIRED(development_blocked)`` authority durably and
    returns ``True``; otherwise it is a no-op returning ``False`` and
    the caller keeps its existing policy (bounded recovery, next
    attempt, pause).
    """

    exhaustion = _terminated_attempt_exhaustion(
        state,
        repository_path,
        task_directory,
    )

    if exhaustion is None:
        return False

    stage_id, attempts_used, max_attempts = exhaustion

    escalate_stage_development_blocked(
        state,
        task_directory,
        stage_id=stage_id,
        attempts_used=attempts_used,
        max_attempts=max_attempts,
        last_failure=(
            state.last_error or state.last_stage_result
        ),
    )

    return True


def recovery_exhaustion_development_remaining(
    state: AutonomousState,
    repository_path: Path,
    task_directory: Path,
) -> bool:
    """May recovery exhaustion reroute into the next Development attempt?

    Recovery exhaustion is NOT an operator boundary: it means the
    recovery strategy for the failed Development attempt is exhausted,
    not that the logical Stage has exhausted its Development budget.
    The lifecycle may therefore continue the SAME invocation into
    attempt N+1 exactly when every durable fact below holds:

    - a current logical Stage exists (persistent PLAN, current stage
      ``in_progress``);
    - the recorded ``last_stage_result`` terminated the committed
      Development attempt (the retryable ``max_turns`` family — every
      other non-retryable reason for unavailable recovery fails closed
      to its existing boundary);
    - canonical Development budget remains (``attempts_used <
      max_attempts`` in the hard PLAN lifetime count — never an
      Autonomy Epoch-renewed window, which does not exist for stage
      Development attempts).

    Callers that answer True must retire the exhausted recovery epoch
    and authorize the attempt through the existing
    ``stage_attempt_retry_pending`` -> ``commit_pending_stage_attempt``
    seam, never by directly incrementing PLAN attempts.
    """

    shape = _terminated_attempt_shape(
        state,
        repository_path,
        task_directory,
    )

    if shape is None:
        return False

    _stage_id, attempts_used, max_attempts = shape

    return attempts_used < max_attempts


def _recovery_epoch_live(
    state: AutonomousState,
) -> bool:
    """True while the current logical stage owns an open recovery chain.

    ``retire_exhausted_recovery_epoch`` (and every accepted
    finalization) clears ``recovery_required`` together with the local
    chain fields while preserving the monotonic per-stage totals, so a
    RETIRED epoch is distinguishable from a live one — including after
    a crash — by these local fields alone.
    """

    return (
        state.recovery_required
        or state.recovery_attempt_count > 0
        or state.recovery_attempted_stage is not None
    )


def uncommitted_development_continuation(
    state: AutonomousState,
    repository_path: Path,
    task_directory: Path,
) -> bool:
    """Would the next Development invocation lack a committed attempt?

    Answers ``True`` for exactly the durable shapes whose next
    Development model call for the current logical PLAN stage would be
    attempt N+1 over an already-terminated attempt N that NO
    commencement seam has committed yet:

    - ``stage_attempt_retry_pending`` is set: the Controller authorized
      exactly one next attempt (a recorded retryable failure, or the
      recovery-exhaustion reroute) and ``commit_pending_stage_attempt``
      has not committed it — including a crash between the marker
      write and the commit;
    - the terminated-attempt continuation shape holds while the
      same-stage recovery epoch is still LIVE: the failure is
      recorded, but neither bounded recovery, the recovery-exhaustion
      reroute, nor the exhausted-budget escalation has processed it,
      so nothing has authorized attempt N+1.

    Answers ``False`` for the committed-attempt crash window — the
    same shape over a RETIRED recovery epoch with a cleared marker —
    because there attempt N+1 is already durably committed and a
    replay must continue it without a second increment
    (``commit_pending_stage_attempt`` crash-replay contract). Crash
    replay of a still-in-flight committed attempt (non-terminated
    results such as ``interrupted``) and legacy no-PLAN tasks are
    likewise not attempt N+1 commencements.
    """

    if not state.plan_required:
        return False

    if state.stage_attempt_retry_pending:
        return True

    if not is_terminated_development_attempt_result(
        state.last_stage_result
    ):
        return False

    if _terminated_attempt_shape(
        state,
        repository_path,
        task_directory,
    ) is None:
        return False

    return _recovery_epoch_live(state)


def current_stage_attempt_context(
    stage: AutonomousPlanStage,
) -> str:
    """Render the hard lifetime retry accounting for prompts.

    Stage Development attempts have no Autonomy Epoch semantics: PLAN
    ``attempts`` is the authoritative lifetime count bounded by
    ``max_attempts``, so a retry prompt can only ever describe
    ``N of max`` — never an epoch-renewed "1 of 3" over a historical 4.
    """

    return (
        f"Stage attempt: {stage.attempts} of "
        f"{stage.max_attempts} for {stage.stage_id}."
    )


__all__ = [
    "SAME_STAGE_RETRY_RESULTS",
    "TERMINATED_DEVELOPMENT_ATTEMPT_RESULTS",
    "commit_pending_stage_attempt",
    "current_stage_attempt_context",
    "development_commencement_authorized",
    "enforce_exhausted_stage_attempt_boundary",
    "escalate_stage_development_blocked",
    "is_same_stage_retry_result",
    "is_terminated_development_attempt_result",
    "record_retryable_stage_attempt_failure",
    "recovery_exhaustion_development_remaining",
    "stage_attempts_exhausted_detail",
    "uncommitted_development_continuation",
]
