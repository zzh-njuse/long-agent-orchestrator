"""Persistent PLAN runtime owned by the outer orchestrator."""

from pathlib import Path

from long_agent_orchestrator.audit_runtime import (
    stamp_plan_requirement_provenance,
)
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
    HumanRequiredReason,
    save_autonomous_state,
)
from long_agent_orchestrator.failure_provenance import (
    FailureSignalProvenance,
)
from long_agent_orchestrator.human_required_escalation import (
    enter_human_required,
)
from long_agent_orchestrator.initial_plan_approval import (
    ensure_plan_approved_for_development,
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
from long_agent_orchestrator.terminal_producer import (
    declare_terminal_producer,
)
from long_agent_orchestrator.verification import (
    VerificationPreflightJsonError,
    VerificationPreflightSchemaError,
    VerificationResultJsonError,
    VerificationResultSchemaError,
    load_verification_preflight_failure,
    load_verification_result,
)
from long_agent_orchestrator.verification_definition_admission import (
    escalate_verification_definition_invalid,
    preflight_plan_verification_definitions,
)
from long_agent_orchestrator.verification_failure_diagnoser import (
    SemanticVerificationFailureDiagnoser,
    VerificationFailureDiagnosisRequest,
)
from long_agent_orchestrator.verification_failure_diagnosis import (
    MAX_VERIFICATION_FAILURE_DIAGNOSES,
    VerificationFailureAttribution,
    VerificationFailureControllerDecision,
    VerificationFailureDiagnosisError,
    VerificationFailureDiagnosticEvidence,
    build_verification_failure_diagnosis_identity,
    load_verification_failure_diagnoses,
    map_verification_failure_diagnosis,
    record_verification_failure_diagnosis,
)
from long_agent_orchestrator.verification_recovery import (
    VerificationRecoveryError,
    VerificationRecoveryStageResultKind,
    build_verification_recovery_identity,
    create_verification_recovery_episode,
    is_recoverable_verification_infrastructure,
    load_verification_recovery_episode,
    run_bounded_verification_recovery,
    verification_definition_digest,
    verification_result_digest,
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

        # Initial PLAN approval gate: new persistent tasks may not
        # commence or continue ANY Development attempt until an explicit
        # human approval binds the exact PLAN revision + fingerprint.
        # Legacy archives (gate not required) pass unchanged.
        approval_failure = ensure_plan_approved_for_development(
            state,
            plan,
        )
        if approval_failure is not None:
            declare_terminal_producer(
                "autonomous_plan_runtime"
                ".prepare_next_plan_stage#initial_plan_not_approved"
            )
            state.status = "blocked"
            state.handoff_ready = False
            state.failure_kind = "initial_plan_not_approved"
            state.last_stage_result = "initial_plan_not_approved"
            state.last_plan_error = approval_failure
            state.last_error = approval_failure
            save_autonomous_state(state, task_directory)
            return None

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
                # Canonical no-execution admission: the continuation
                # attempt is committed only under a definition the
                # command-policy authority accepts.
                admission_failure = preflight_plan_verification_definitions(
                    plan,
                    repository_path=repository_path,
                    stage_id=current_stage_id,
                )
                if admission_failure is not None:
                    escalate_verification_definition_invalid(
                        state,
                        task_directory,
                        failure=admission_failure,
                        plan_revision=plan.revision,
                        admission_scope="stage_commencement",
                    )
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
        if selected is not None:
            # Canonical no-execution admission BEFORE the attempt is
            # committed: an invalid definition never consumes a
            # Development attempt.
            admission_failure = preflight_plan_verification_definitions(
                plan,
                repository_path=repository_path,
                stage_id=selected.stage_id,
            )
            if admission_failure is not None:
                escalate_verification_definition_invalid(
                    state,
                    task_directory,
                    failure=admission_failure,
                    plan_revision=plan.revision,
                    admission_scope="stage_commencement",
                )
                return None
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
                declare_terminal_producer(
                    "autonomous_plan_runtime"
                    ".prepare_next_plan_stage#plan_blocked"
                )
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
        declare_terminal_producer(
            "autonomous_plan_runtime"
            ".prepare_next_plan_stage#plan_invalid"
        )
        state.status = "blocked"
        state.handoff_ready = False
        state.failure_kind = "plan_invalid"
        state.last_stage_result = "plan_invalid"
        state.last_plan_error = str(exc)
        state.last_error = f"Persistent plan error: {exc}"
        save_autonomous_state(state, task_directory)
        return None


def _escalate_verification_recovery(
    *,
    state: AutonomousState,
    task_directory: Path,
    reason: HumanRequiredReason,
    result_marker: str,
    detail: str,
    episode_id: str | None,
) -> None:
    """Preserve the PLAN attempt and durably stop at verification."""

    state.status = "paused"
    state.handoff_ready = False
    state.failure_kind = (
        "verification_invalid"
        if reason == "verification_recovery_state_invalid"
        else None
    )
    state.failure_signal_provenance = None
    state.last_stage_result = result_marker
    state.last_plan_error = detail
    state.last_error = detail
    state.verification_recovery_required = True
    state.verification_recovery_episode_id = episode_id

    escalated = enter_human_required(
        state,
        reason=reason,
        detail=detail,
    )
    for field_name in AutonomousState.model_fields:
        setattr(
            state,
            field_name,
            getattr(escalated, field_name),
        )
    save_autonomous_state(state, task_directory)


def _stage_result_kind(
    stage_result: StageResult,
) -> VerificationRecoveryStageResultKind:
    if stage_result.is_task_complete:
        return "task_complete"
    return "stage_complete"

# Controller-authored rationales for the unresolved attribution. The first is
# the historical wording and remains byte-identical whenever no semantic
# diagnostician is connected; the second records that a constrained
# diagnostician was attempted but produced no acceptable attribution. Both
# are Controller prose: model output never authors an unresolved record.
_UNRESOLVED_NO_DIAGNOSER_RATIONALE = (
    "Executed verifier facts establish failure but do not safely "
    "distinguish product behavior from verifier design."
)
_UNRESOLVED_DIAGNOSER_FAIL_CLOSED_RATIONALE = (
    "A constrained semantic diagnostician was attempted but produced no "
    "acceptable attribution; the executed failure remains unresolved."
)


def _diagnose_executed_verification_failure(
    *,
    state: AutonomousState,
    task_directory: Path,
    plan: AutonomousPlanDocument,
    current: AutonomousPlanStage,
    development_attempt: int,
    verification_result: object,
    semantic_diagnoser: SemanticVerificationFailureDiagnoser | None = None,
) -> VerificationFailureControllerDecision:
    """Record bounded facts and let the Controller map the diagnosis.

    A connected constrained semantic diagnostician may supply the
    attribution; every refusal, failure, or invalid proposal fails closed to
    UNRESOLVED, and only the Controller mapping selects a disposition. A
    separately validated diagnosis already persisted for the exact source
    result is reused idempotently and never re-diagnosed. Without a
    diagnostician the behavior is byte-identical to the UNRESOLVED-only
    runtime.
    """

    from long_agent_orchestrator.verification import VerificationRunResult

    if not isinstance(verification_result, VerificationRunResult):
        raise VerificationFailureDiagnosisError(
            "verification diagnosis requires a typed run result"
        )
    identity = build_verification_failure_diagnosis_identity(
        task_id=state.task_id,
        plan_revision=plan.revision,
        stage_id=current.stage_id,
        development_attempt=development_attempt,
        commands=current.verification_commands,
        source_result=verification_result,
    )

    # Idempotent reuse before spending any diagnosis invocation: the exact
    # same executed failure is never diagnosed twice. Contract conflicts
    # surface here exactly as they would at record time.
    scoped = [
        item
        for item in load_verification_failure_diagnoses(
            task_directory
        ).diagnoses
        if (
            item.identity.task_id,
            item.identity.plan_revision,
            item.identity.stage_id,
        )
        == (
            identity.task_id,
            identity.plan_revision,
            identity.stage_id,
        )
    ]
    for item in scoped:
        if (
            item.identity.source_result_digest
            == identity.source_result_digest
        ):
            if item.identity != identity:
                raise VerificationFailureDiagnosisError(
                    "source result digest conflicts with diagnosis "
                    "identity"
                )
            return map_verification_failure_diagnosis(item)

    evidence = tuple(
        VerificationFailureDiagnosticEvidence(
            kind="command_result",
            reference=f"verification-result.json#commands/{index}",
            summary=(
                f"status={command.status}; exit_code={command.exit_code}; "
                f"executed_command={command.executed_command[:500]}"
            )[:1000],
        )
        for index, command in enumerate(verification_result.commands[:20])
    )

    attribution: VerificationFailureAttribution = "UNRESOLVED"
    rationale = _UNRESOLVED_NO_DIAGNOSER_RATIONALE
    if (
        semantic_diagnoser is not None
        and len(scoped) < MAX_VERIFICATION_FAILURE_DIAGNOSES
    ):
        try:
            proposal = semantic_diagnoser(
                VerificationFailureDiagnosisRequest(
                    state=state,
                    plan_revision=plan.revision,
                    stage=current,
                    development_attempt=development_attempt,
                    verification_result=verification_result,
                )
            )
        except Exception:
            proposal = None
        if proposal is None:
            rationale = _UNRESOLVED_DIAGNOSER_FAIL_CLOSED_RATIONALE
        else:
            attribution = proposal.attribution
            rationale = proposal.rationale

    diagnosis = record_verification_failure_diagnosis(
        task_directory=task_directory,
        identity=identity,
        attribution=attribution,
        evidence=evidence,
        rationale=rationale,
    )
    return map_verification_failure_diagnosis(diagnosis)


def _escalate_verification_failure_diagnosis(
    *,
    state: AutonomousState,
    task_directory: Path,
    reason: HumanRequiredReason,
    detail: str,
    provenance: FailureSignalProvenance | None = None,
) -> None:
    """Durable Failure Escalation at the diagnosis authority boundary.

    Mirrors `_escalate_verification_recovery`: record the
    verification-local facts first so the HUMAN_REQUIRED source
    snapshot preserves them, then enter the durable HUMAN_REQUIRED
    macro-state and persist atomically. An exhausted or invalid
    diagnosis is a Failure Escalation, never a retryable
    `verification_failed` signal and never a Human Decision. A
    development_blocked escalation carries a ``FailureSignalProvenance``
    so the ambiguous signal keeps its producer and cause facts for
    classification and recovery consumption.
    """

    state.status = "paused"
    state.handoff_ready = False
    state.failure_kind = None
    state.last_stage_result = "verification_failed"
    state.last_plan_error = detail
    state.last_error = detail

    escalated = enter_human_required(
        state,
        reason=reason,
        detail=detail,
    )
    if provenance is not None:
        escalated.failure_signal_provenance = provenance
    for field_name in AutonomousState.model_fields:
        setattr(
            state,
            field_name,
            getattr(escalated, field_name),
        )
    save_autonomous_state(state, task_directory)

def apply_plan_progress(
    *,
    state: AutonomousState,
    repository_path: Path,
    task_directory: Path,
    stage_result: StageResult,
    stage_document: StageResultDocument | None,
    semantic_diagnoser: SemanticVerificationFailureDiagnoser | None = None,
) -> StageResult:
    """Apply a validated STAGE_RESULT.json to the orchestrator-owned plan.

    Returns a possibly downgraded stage result. A premature task_complete is
    converted to stage_complete so continuous mode keeps executing the plan.

    ``semantic_diagnoser`` optionally connects the constrained semantic
    diagnostician for executed verification failures. When omitted, the
    diagnosis seam keeps its historical UNRESOLVED-only behavior
    byte-identically.
    """

    if not state.plan_required or not stage_result.is_valid_completion:
        return stage_result

    if stage_document is None:
        return stage_result

    stage_id = state.current_plan_stage_id or "stage-001"

    try:
        preflight_failure = load_verification_preflight_failure(
            task_directory
        )
        if (
            preflight_failure is not None
            and preflight_failure.stage_id == stage_id
        ):
            detail = (
                f"{stage_id} verification preflight failed "
                f"({preflight_failure.category}): "
                f"{preflight_failure.reason}"
            )
            _escalate_verification_recovery(
                state=state,
                task_directory=task_directory,
                reason="verification_infrastructure_unresolved",
                result_marker="verification_preflight_failed",
                detail=detail,
                episode_id=state.verification_recovery_episode_id,
            )
            return stage_result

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
            # The snapshot-less bootstrap acceptance path belongs to
            # legacy archives where the model authored PLAN.json inside
            # the Development call. Under the planning-only bootstrap
            # lifecycle the Controller persists the approved PLAN and
            # its runtime snapshot BEFORE any Development attempt, so
            # reaching this branch with an approval-required task is a
            # protocol violation and fails closed.
            if state.initial_plan_approval_required:
                declare_terminal_producer(
                    "autonomous_plan_runtime"
                    ".apply_plan_progress#unapproved_bootstrap"
                )
                state.status = "blocked"
                state.handoff_ready = False
                state.failure_kind = "initial_plan_not_approved"
                state.last_stage_result = "unapproved_bootstrap"
                state.last_plan_error = (
                    "persistent PLAN has no approved Controller "
                    "snapshot; model-authored bootstrap acceptance is "
                    "not permitted for approval-required tasks"
                )
                state.last_error = state.last_plan_error
                save_autonomous_state(state, task_directory)
                return stage_result

            plan = load_autonomous_plan(
                repository_path,
                expected_task_id=state.task_id,
            )
            # The first call bootstraps the technical decomposition. Runtime
            # status supplied by the model is discarded before progress is applied.
            plan = normalize_bootstrap_plan(plan)
            # D3 sub-ruling 4: stamp the active Requirement Revision as
            # pure provenance before the PLAN revision is materialized.
            plan = stamp_plan_requirement_provenance(
                plan,
                task_directory=task_directory,
            )
            save_autonomous_plan(repository_path, plan)
            # Initial PLAN acceptance: the whole model-authored
            # decomposition passes the canonical no-execution
            # admission before any of its definitions become
            # authoritative for execution.
            admission_failure = preflight_plan_verification_definitions(
                plan,
                repository_path=repository_path,
            )
            if admission_failure is not None:
                escalate_verification_definition_invalid(
                    state,
                    task_directory,
                    failure=admission_failure,
                    plan_revision=plan.revision,
                    admission_scope="bootstrap_acceptance",
                )
                return stage_result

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

        recovery_episode = None
        if state.verification_recovery_required:
            episode_id = state.verification_recovery_episode_id
            if episode_id is None:
                raise VerificationRecoveryError(
                    "verification recovery pointer has no episode ID"
                )
            recovery_episode = load_verification_recovery_episode(
                task_directory,
                episode_id,
            )
            identity = recovery_episode.identity
            expected_definition_digest = (
                verification_definition_digest(
                    current.verification_commands
                )
            )
            if (
                identity.task_id != state.task_id
                or identity.plan_revision != plan.revision
                or identity.stage_id != stage_id
                or identity.development_attempt
                != current_attempts_used
                or identity.verification_definition_digest
                != expected_definition_digest
                or recovery_episode.stage_result_kind
                != _stage_result_kind(stage_result)
            ):
                raise VerificationRecoveryError(
                    "verification recovery identity does not match "
                    "the current PLAN attempt"
                )

            if recovery_episode.status == "resolved":
                if (
                    verification_result.status
                    not in {"passed", "failed"}
                    or not recovery_episode.attempts
                    or recovery_episode.attempts[-1].outcome
                    != "resolved"
                    or recovery_episode.attempts[-1].result_digest
                    != verification_result_digest(
                        verification_result
                    )
                ):
                    raise VerificationRecoveryError(
                        "resolved verification recovery does not "
                        "match verification-result.json"
                    )
                state.verification_recovery_required = False
                state.verification_recovery_episode_id = None
            elif recovery_episode.status in {
                "no_progress",
                "exhausted",
                "unrepairable",
            }:
                detail = (
                    f"{stage_id} verification recovery stopped "
                    f"(status={recovery_episode.status}, "
                    f"reason={recovery_episode.terminal_reason})"
                )
                _escalate_verification_recovery(
                    state=state,
                    task_directory=task_directory,
                    reason="verification_infrastructure_unresolved",
                    result_marker="verification_recovery_unresolved",
                    detail=detail,
                    episode_id=recovery_episode.episode_id,
                )
                return stage_result

        elif is_recoverable_verification_infrastructure(
            verification_result
        ):
            identity = build_verification_recovery_identity(
                task_id=state.task_id,
                plan_revision=plan.revision,
                stage_id=stage_id,
                development_attempt=current_attempts_used,
                commands=current.verification_commands,
                source_result=verification_result,
            )
            recovery_episode = create_verification_recovery_episode(
                task_directory=task_directory,
                identity=identity,
                source_result=verification_result,
                commands=current.verification_commands,
                stage_result_kind=_stage_result_kind(stage_result),
            )
            state.verification_recovery_required = True
            state.verification_recovery_episode_id = (
                recovery_episode.episode_id
            )
            save_autonomous_state(state, task_directory)

        if (
            recovery_episode is not None
            and recovery_episode.status in {"pending", "running"}
        ):
            recovery_outcome = run_bounded_verification_recovery(
                task_directory=task_directory,
                episode_id=recovery_episode.episode_id,
                commands=current.verification_commands,
                repository_path=repository_path,
            )
            if recovery_outcome.result is None:
                terminal = recovery_outcome.episode
                detail = (
                    f"{stage_id} verification recovery stopped "
                    f"(status={terminal.status}, "
                    f"reason={terminal.terminal_reason})"
                )
                _escalate_verification_recovery(
                    state=state,
                    task_directory=task_directory,
                    reason="verification_infrastructure_unresolved",
                    result_marker="verification_recovery_unresolved",
                    detail=detail,
                    episode_id=terminal.episode_id,
                )
                return stage_result

            verification_result = recovery_outcome.result
            state.verification_recovery_required = False
            state.verification_recovery_episode_id = None

        diagnosis_decision = None
        if verification_result.status == "failed":
            diagnosis_decision = _diagnose_executed_verification_failure(
                state=state,
                task_directory=task_directory,
                plan=plan,
                current=current,
                development_attempt=current_attempts_used,
                verification_result=verification_result,
                semantic_diagnoser=semantic_diagnoser,
            )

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

            if (
                diagnosis_decision is not None
                and diagnosis_decision.disposition == "VERIFICATION_REPAIR"
            ):
                _escalate_verification_failure_diagnosis(
                    state=state,
                    task_directory=task_directory,
                    reason="verification_infrastructure_unresolved",
                    detail=(
                        f"{stage_id} diagnosis attributed the executed failure "
                        "to verification infrastructure, but no validated "
                        "verifier repair is available"
                    ),
                )
                return stage_result

            if (
                diagnosis_decision is not None
                and diagnosis_decision.disposition == "FAILURE_ESCALATION"
            ):
                _escalate_verification_failure_diagnosis(
                    state=state,
                    task_directory=task_directory,
                    reason="development_blocked",
                    detail=(
                        f"{stage_id} verification failure attribution remains "
                        "unresolved after the fixed diagnosis bound; this is "
                        "a failure escalation, not a human decision"
                    ),
                    provenance=FailureSignalProvenance(
                        signal="development_blocked",
                        producer_domain=(
                            "verification_failure_diagnosis"
                        ),
                        cause="diagnosis_exhausted",
                        stage_id=stage_id,
                        attempts_used=current_attempts_used,
                        max_attempts=current.max_attempts,
                    ),
                )
                return stage_result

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
        VerificationPreflightJsonError,
        VerificationPreflightSchemaError,
    ) as exc:
        detail = (
            "Verification preflight artifact is invalid: "
            f"{exc}"
        )
        _escalate_verification_recovery(
            state=state,
            task_directory=task_directory,
            reason="verification_recovery_state_invalid",
            result_marker="verification_recovery_state_invalid",
            detail=detail,
            episode_id=state.verification_recovery_episode_id,
        )
        return stage_result
    except VerificationRecoveryError as exc:
        detail = (
            "Verification recovery state is invalid: "
            f"{exc}"
        )
        _escalate_verification_recovery(
            state=state,
            task_directory=task_directory,
            reason="verification_recovery_state_invalid",
            result_marker="verification_recovery_state_invalid",
            detail=detail,
            episode_id=state.verification_recovery_episode_id,
        )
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
    except VerificationFailureDiagnosisError as exc:
        if state.stage_count > 0:
            state.stage_count -= 1
        _escalate_verification_failure_diagnosis(
            state=state,
            task_directory=task_directory,
            reason="development_blocked",
            detail=(
                "Verification failure diagnosis could not be validated: "
                f"{exc}; autonomous continuation is prohibited"
            )[:500],
            provenance=FailureSignalProvenance(
                signal="development_blocked",
                producer_domain=(
                    "verification_failure_diagnosis"
                ),
                cause="diagnosis_history_invalid",
                stage_id=stage_id,
                attempts_used=current_attempts_used,
                max_attempts=current.max_attempts,
            ),
        )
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
