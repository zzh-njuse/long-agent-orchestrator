import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from long_agent_orchestrator.audit_protocol_recovery import (
    recover_audit_protocol_failure_to_fresh_cycle,
)
from long_agent_orchestrator.audit_runtime import (
    stamp_plan_requirement_provenance,
)
from long_agent_orchestrator.autonomous_completion_audit import (
    CompletionAuditService,
)
from long_agent_orchestrator.autonomous_development_stage import (
    DevelopmentStageService,
)
from long_agent_orchestrator.autonomous_graph import AutonomousLoopDirective
from long_agent_orchestrator.autonomous_graph_handlers import (
    create_autonomous_runtime_action_handlers,
)
from long_agent_orchestrator.autonomous_graph_store import (
    AutonomousGraphCheckpointDiagnostics,
    autonomous_graph_database_path,
    inspect_autonomous_graph_checkpoints,
)
from long_agent_orchestrator.autonomous_invocation import (
    AutonomousInvocationService,
)
from long_agent_orchestrator.autonomous_lifecycle import (
    run_autonomous_lifecycle,
)
from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanError,
    AutonomousPlanStage,
    autonomous_plan_path,
    bootstrap_plan_contract,
    completed_plan_stage_count,
    get_plan_stage,
    load_autonomous_plan,
    plan_stage_context,
    save_autonomous_plan,
)
from long_agent_orchestrator.autonomous_plan_bootstrap import (
    BootstrapPlanningError,
    BootstrapPlanningService,
)
from long_agent_orchestrator.autonomous_plan_runtime import (
    apply_plan_progress as apply_plan_progress_runtime,
)
from long_agent_orchestrator.autonomous_plan_runtime import (
    load_current_plan_stage as load_current_plan_stage_runtime,
)
from long_agent_orchestrator.autonomous_plan_runtime import (
    prepare_next_plan_stage as prepare_next_plan_stage_runtime,
)
from long_agent_orchestrator.autonomous_plan_runtime import (
    sync_plan_state as sync_plan_state_runtime,
)
from long_agent_orchestrator.autonomous_recovery import (
    RecoveryService,
    can_attempt_recovery,
    retire_exhausted_recovery_epoch,
)
from long_agent_orchestrator.autonomous_routing import (
    decide_autonomous_next_action,
)
from long_agent_orchestrator.autonomous_runtime import (
    AutonomousInvocationContext,
)
from long_agent_orchestrator.autonomous_stage_execution import (
    StageExecutionService,
)
from long_agent_orchestrator.autonomous_stage_execution import (
    _resolve_stage_result_after_run as _resolve_stage_result_after_run,
)
from long_agent_orchestrator.autonomous_stage_execution import (
    _structured_stage_result_contract as _structured_stage_result_contract,
)
from long_agent_orchestrator.autonomous_stage_outcome import (
    StageOutcomeProcessor,
)
from long_agent_orchestrator.autonomous_state import (
    DEFAULT_MAX_AUDIT_REPAIR_ROUNDS,
    AutonomousLockAcquireError,
    AutonomousState,
    acquire_autonomous_lock,
    clear_durable_session_identity,
    effective_resume_session_id,
    load_autonomous_state,
    release_autonomous_lock,
    save_autonomous_state,
)
from long_agent_orchestrator.backend_invoker import (
    BackendInvoker,
    BudgetedRunResult,
)
from long_agent_orchestrator.backends.registry import (
    DEFAULT_BACKEND_EFFORT,
    default_backend_effort_levels,
)
from long_agent_orchestrator.backends.resume_guard import (
    ensure_backend_resume_compatibility,
)
from long_agent_orchestrator.budget import EFFECT_FIRST_LIMITS
from long_agent_orchestrator.context_guard import (
    DEFAULT_CONTEXT_HARD_LIMIT_TOKENS,
    DEFAULT_CONTEXT_WARNING_TOKENS,
    DEFAULT_CONTEXT_WINDOW_TOKENS,
    ContextGuardConfig,
)
from long_agent_orchestrator.failure_classification import (
    FailureClassification,
    FailureSignalSnapshot,
    classify_failure,
)
from long_agent_orchestrator.failure_provenance import (
    FailureSignalProvenance,
)
from long_agent_orchestrator.graph_transition_history import (
    GraphTransitionRecord,
    load_graph_transitions,
)
from long_agent_orchestrator.handoff_docs import (
    DevDocsSnapshot,
    HandoffValidationError,
    HandoffValidationResult,
    create_all_dev_docs,
    load_stage_snapshot,
    save_stage_snapshot,
    take_dev_docs_snapshot,
    try_repair_handoff_protocol,
    validate_handoff,
)
from long_agent_orchestrator.human_authorization import (
    HumanAuthorizationError,
    load_human_authorization_request,
)
from long_agent_orchestrator.human_input import (
    HumanInputLockAcquireError,
    PendingHumanInput,
    acquire_human_input_lock,
    load_human_response,
    load_pending_human_input,
    make_human_response,
    release_human_input_lock,
    save_human_response,
)
from long_agent_orchestrator.human_input_runtime import (
    create_pending_for_stage,
    handle_waiting_input,
    load_human_resolution,
)
from long_agent_orchestrator.human_recovery_status import (
    HumanRecoveryStatus,
    build_human_recovery_status,
)
from long_agent_orchestrator.human_request_semantics import (
    project_human_request,
)
from long_agent_orchestrator.human_required_escalation import (
    enter_human_required,
)
from long_agent_orchestrator.human_required_plan_revision_planning import (
    HumanRequiredPlanRevisionPlanningService,
)
from long_agent_orchestrator.human_required_plan_revision_reentry import (
    restore_development_blocked_from_legacy_plan_blocked,
)
from long_agent_orchestrator.human_required_plan_revision_runtime import (
    publish_human_required_plan_revision_request,
)
from long_agent_orchestrator.human_verification_request import (
    load_human_verification_request,
)
from long_agent_orchestrator.human_verification_response import (
    HumanVerificationResponseDocument,
    HumanVerificationResponseEntry,
    HumanVerificationResponseStatus,
    human_verification_response_path,
    load_human_verification_response,
    load_human_verification_submissions,
    merged_submission_entries,
    persist_human_verification_response,
)
from long_agent_orchestrator.human_verification_runtime import (
    handle_human_verification_waiting_input,
)
from long_agent_orchestrator.initial_plan_approval import (
    apply_initial_plan_approval_resolution,
    ensure_plan_approved_for_development,
    prepare_initial_approval_recovery_state,
    publish_initial_plan_approval,
)
from long_agent_orchestrator.operator_intervention_epoch_budget import (
    recovery_usage_in_epoch,
)
from long_agent_orchestrator.phase_a_planning_service import (
    PhaseAPlanningService,
)
from long_agent_orchestrator.phase_b_auditor_turn_service import (
    PhaseBAuditorTurnService,
)
from long_agent_orchestrator.phase_b_final_verdict_service import (
    PhaseBFinalVerdictService,
)
from long_agent_orchestrator.phase_b_orchestration_service import (
    PhaseBOrchestrationService,
)
from long_agent_orchestrator.plan_recovery import (
    reconcile_plan_state,
    recover_plan,
    resolve_blocked_graph,
)
from long_agent_orchestrator.plan_revision_resolution import (
    apply_plan_revision_resolution,
    prepare_plan_revision_recovery_state,
)
from long_agent_orchestrator.plan_revision_runtime import (
    process_plan_revision_request,
)
from long_agent_orchestrator.plan_stage_split import (
    apply_structural_stage_split,
    is_automatic_stage_split_trigger_result,
)
from long_agent_orchestrator.recovery_action_eligibility import (
    evaluate_recovery_actions_deep,
)
from long_agent_orchestrator.recovery_action_registry import (
    RecoveryActionId,
)
from long_agent_orchestrator.repair_budget import (
    RepairBudgetError,
    current_repair_round,
    validate_max_audit_repair_rounds,
)
from long_agent_orchestrator.repair_orchestration import (
    RepairOrchestrationService,
)
from long_agent_orchestrator.repair_planning_invocation import (
    RepairPlanningService,
)
from long_agent_orchestrator.repair_runtime_service import (
    RepairRuntimeService,
)
from long_agent_orchestrator.requirement_authority_repair import (
    repair_requirement_authority,
)
from long_agent_orchestrator.requirement_bootstrap import (
    RequirementBootstrapError,
    bootstrap_authoritative_requirement_revision,
)
from long_agent_orchestrator.requirement_revision_apply import (
    apply_requirement_revision,
)
from long_agent_orchestrator.requirement_source_authority import (
    enforce_requirement_source_authority,
)
from long_agent_orchestrator.requirement_state import (
    RequirementStateSchemaError,
    load_requirement_state,
    requirement_state_path,
)
from long_agent_orchestrator.stage_attempt_budget import (
    SAME_STAGE_RETRY_RESULTS,
    current_stage_attempt_context,
    development_commencement_authorized,
    enforce_exhausted_stage_attempt_boundary,
    is_same_stage_retry_result,
    recovery_exhaustion_development_remaining,
    uncommitted_development_continuation,
)
from long_agent_orchestrator.stage_result import StageResultDocument
from long_agent_orchestrator.stage_runner import (
    NO_MARKER_RESULT,
    StageResult,
    new_stage_prompt,
    stage_guardrails,
)
from long_agent_orchestrator.stage_split_proposer import (
    StageSplitProposerError,
    StageSplitProposerService,
)
from long_agent_orchestrator.structured_finalizer import (
    StructuredFinalizerService,
)
from long_agent_orchestrator.task_audit_completion_runtime import (
    TaskAuditCompletionRuntimeService,
)
from long_agent_orchestrator.task_audit_coordinator import (
    TaskAuditCoordinator,
)
from long_agent_orchestrator.task_launcher import (
    TaskRunResult,
    retry_task,
    run_task,
)
from long_agent_orchestrator.task_runtime import TaskRuntimeContext
from long_agent_orchestrator.task_store import load_task_state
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
    preflight_verification_commands,
    run_verification_commands,
    save_verification_preflight_failure,
    save_verification_result,
    verification_preflight_failure_path,
    verification_result_path,
)
from long_agent_orchestrator.verification_definition_admission import (
    escalate_verification_definition_invalid,
    preflight_plan_verification_definitions,
)
from long_agent_orchestrator.verification_failure_diagnoser import (
    SemanticVerificationFailureDiagnoser,
    VerificationFailureDiagnoserService,
)
from long_agent_orchestrator.verification_recovery_reconstruction import (
    repair_verification_recovery_state,
)
from long_agent_orchestrator.verification_revision import (
    apply_verification_revision,
    propose_verification_revision,
)
from long_agent_orchestrator.vnext_control_flow import (
    completion_audit_permits_continuation,
    persist_authoritative_completion_state,
    resolve_requirement_verification_waiting,
)

_GIT_TIMEOUT_SECONDS = 30
_FINALIZER_MAX_TURNS = 30
_TASK_AUDIT_PHASE_B_MAX_INTERACTIONS = 64
_DEFAULT_CONTEXT_WARNING_BYTES = 400_000
_DEFAULT_CONTEXT_HARD_LIMIT_BYTES = 520_000
_DEFAULT_CONTEXT_POLL_SECONDS = 2.0
# Same-stage retry results are owned by the stage-local attempt budget
# policy (stage_attempt_budget). Development entries carrying one of
# these results re-run the CURRENT logical stage: they consume a
# stage-local attempt (bounded) but never a global max_stages slot.
_VERIFICATION_RETRY_RESULTS = SAME_STAGE_RETRY_RESULTS

# Explicit re-verification may also retry after handoff validation
# failed, for example when a previous reverify attempt lacked the
# pre-finalizer stage snapshot. This MUST remain separate from the
# ordinary autonomous-resume Development retry routing.
_REVERIFY_ELIGIBLE_RESULTS = (
    _VERIFICATION_RETRY_RESULTS
    | frozenset({"handoff_invalid"})
)


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _pid_is_alive(pid: int | None) -> bool:
    if pid is None or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _active_call_runtime_seconds(state: AutonomousState) -> float | None:
    if not state.active_call_started_at:
        return None
    try:
        started = datetime.fromisoformat(state.active_call_started_at)
    except ValueError:
        return None
    if started.tzinfo is None:
        started = started.replace(tzinfo=UTC)
    return max(0.0, (datetime.now(UTC) - started).total_seconds())


def _seconds_since(timestamp: str | None) -> float | None:
    """Return seconds elapsed since an ISO timestamp."""
    if not timestamp:
        return None

    parsed = datetime.fromisoformat(timestamp)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)

    return max(0.0, (datetime.now(UTC) - parsed).total_seconds())


def _autonomous_health(state: AutonomousState) -> str:
    if state.status != "running":
        return state.status
    if not state.active_call:
        return "running_state_without_active_call"
    if state.active_call_pid is None:
        return "starting_claude"
    if _pid_is_alive(state.active_call_pid):
        if state.active_context_guard_level == "hard_limit":
            return "context_rotating"
        if state.active_context_guard_level == "warning":
            return "context_warning"
        return "active"
    return "stale_running_process"


def _positive_int(value: str) -> int:
    """argparse 类型：正整数（>= 1）。"""
    ivalue = int(value)
    if ivalue < 1:
        raise argparse.ArgumentTypeError(f"must be a positive integer >= 1, got {value!r}")
    return ivalue


def _positive_float(value: str) -> float:
    """argparse 类型：正浮点数（> 0）。"""
    fvalue = float(value)
    if fvalue <= 0:
        raise argparse.ArgumentTypeError(f"must be a positive number > 0, got {value!r}")
    return fvalue


def _positive_int_or_none(value: str) -> int | None:
    """argparse 类型：正整数或 'none'/None。

    用于 --max-stages 等可选正整数参数。
    """
    if value.lower() in ("none", "null"):
        return None
    ivalue = int(value)
    if ivalue < 1:
        raise argparse.ArgumentTypeError(f"must be a positive integer >= 1, got {value!r}")
    return ivalue


def _default_state_root() -> Path:
    configured_root = os.environ.get("LONG_AGENT_STATE_ROOT")

    if configured_root:
        return Path(configured_root).expanduser()

    return Path.home() / ".local" / "state" / "long-agent-orchestrator"


def _task_directory(
    state_root: Path,
    task_id: str,
) -> Path:
    normalized_task_id = task_id.strip()

    if not normalized_task_id:
        raise ValueError("task_id must not be blank")

    slug = re.sub(
        r"[^A-Za-z0-9._-]+",
        "-",
        normalized_task_id,
    )
    slug = slug.strip(".-_")[:32] or "task"

    digest = hashlib.sha256(normalized_task_id.encode("utf-8")).hexdigest()[:12]

    return state_root / "tasks" / f"{slug}-{digest}"


def _run_git(
    repository_path: Path,
    *arguments: str,
) -> str:
    environment = os.environ.copy()
    environment["GIT_TERMINAL_PROMPT"] = "0"

    completed = subprocess.run(
        ["git", *arguments],
        cwd=repository_path,
        check=False,
        capture_output=True,
        text=True,
        timeout=_GIT_TIMEOUT_SECONDS,
        env=environment,
    )

    if completed.returncode != 0:
        error_text = (
            completed.stderr.strip()
            or completed.stdout.strip()
            or f"Git exited with code {completed.returncode}"
        )
        raise RuntimeError(f"git {' '.join(arguments)} failed: {error_text}")

    return completed.stdout.strip()


def _validate_repository(
    repository_path: Path,
    *,
    require_clean: bool,
) -> str:
    if not repository_path.is_dir():
        raise ValueError(f"Repository path does not exist: {repository_path}")

    is_inside_work_tree = _run_git(
        repository_path,
        "rev-parse",
        "--is-inside-work-tree",
    )

    if is_inside_work_tree != "true":
        raise ValueError(f"Path is not a Git repository: {repository_path}")

    if require_clean:
        status = _run_git(
            repository_path,
            "status",
            "--porcelain=v1",
            "--untracked-files=all",
        )

        if status:
            raise ValueError("A new task requires a clean Git working tree")

    return _run_git(
        repository_path,
        "rev-parse",
        "HEAD",
    )


def _resolve_claude_executable(
    requested: str | None,
) -> str:
    if requested:
        requested_path = Path(requested).expanduser()

        if requested_path.is_file():
            return str(requested_path.resolve())

        resolved_requested = shutil.which(requested)

        if resolved_requested:
            return resolved_requested

        raise RuntimeError(f"Claude executable was not found: {requested}")

    resolved = shutil.which("claude")

    if resolved:
        return resolved

    fallback = Path.home() / ".local" / "bin" / "claude"

    if fallback.is_file():
        return str(fallback)

    raise RuntimeError("Claude Code executable was not found")


def _create_runtime_context(
    *,
    repository_path: Path,
    task_directory: Path,
    claude_executable: str,
) -> TaskRuntimeContext:
    logs_directory = task_directory / "logs"
    logs_directory.mkdir(
        parents=True,
        exist_ok=True,
    )

    runner = BackendInvoker(
        working_directory=repository_path,
        run_directory=logs_directory,
        executable=claude_executable,
        limits=EFFECT_FIRST_LIMITS,
    )

    return TaskRuntimeContext(runner=runner)


def _summary_payload(
    outcome: TaskRunResult,
    *,
    database_path: Path,
    logs_directory: Path,
) -> dict[str, object]:
    state = outcome.state

    return {
        "task_id": state["task_id"],
        "resumed": outcome.resumed,
        "invoked": outcome.invoked,
        "phase": state["phase"],
        "run_status": state["run_status"],
        "failure_kind": state["failure_kind"],
        "last_error": state["last_error"],
        "blocked_from_phase": state["blocked_from_phase"],
        "current_step_index": state["current_step_index"],
        "plan_steps": len(state["plan"]),
        "checkpoint_commit": state["checkpoint_commit"],
        "claude_session_id": state["claude_session_id"],
        "session_generation": state["session_generation"],
        "budget_usage": state["budget_usage"],
        "database_path": str(database_path),
        "logs_directory": str(logs_directory),
    }


def _print_outcome(
    outcome: TaskRunResult,
    *,
    database_path: Path,
    logs_directory: Path,
    json_output: bool,
) -> None:
    payload = _summary_payload(
        outcome,
        database_path=database_path,
        logs_directory=logs_directory,
    )

    if json_output:
        print(
            json.dumps(
                payload,
                ensure_ascii=False,
                indent=2,
            )
        )
        return

    budget_usage = outcome.state["budget_usage"]

    print(f"Task: {outcome.state['task_id']}")
    print(f"Phase: {outcome.state['phase']}")
    print(f"Status: {outcome.state['run_status']}")

    if outcome.state["blocked_from_phase"] is not None:
        print(f"Blocked from: {outcome.state['blocked_from_phase']}")

    print(f"Resumed: {outcome.resumed}")
    print(f"Invoked: {outcome.invoked}")
    print(f"Model calls: {budget_usage['calls']}")
    print(f"Total tokens: {budget_usage['total_tokens']}")
    print(f"Checkpoint commit: {outcome.state['checkpoint_commit'] or '-'}")
    print(f"Database: {database_path}")
    print(f"Logs: {logs_directory}")

    if outcome.state["last_error"]:
        print(
            f"Error: {outcome.state['last_error']}",
            file=sys.stderr,
        )


def _exit_code(outcome: TaskRunResult) -> int:
    if outcome.state["phase"] == "done":
        return 0

    if outcome.state["phase"] == "blocked":
        return 2

    return 1


def _autonomous_start_prompt(
    task_description: str,
    repository_path: Path,
    *,
    task_id: str | None = None,
    persistent_plan: bool = False,
) -> str:
    """构建自主模式初始 Prompt。

    完整任务描述已经持久化到 docs/agent/TASK.md。
    为避免大型任务在首轮 API 请求中重复占用上下文，
    此处只发送任务文件路径和阶段规则，不嵌入全文。

    task_description 参数为兼容现有调用接口而保留。
    """
    task_path = repository_path / "docs" / "agent" / "TASK.md"
    plan_contract = ""
    if persistent_plan:
        if task_id is None:
            raise ValueError("task_id is required when persistent_plan is enabled")
        plan_contract = (
            "\n"
            + bootstrap_plan_contract(
                repository_path,
                task_id=task_id,
            )
            + "\n"
        )

    return (
        "You are starting an autonomous long-running development task.\n"
        "\n"
        "## Authoritative Task Specification\n"
        "The complete task specification is stored in:\n"
        f"{task_path}\n"
        "\n"
        "Read that file first. Then read the repository documents and files "
        "referenced by it. Do not expect the complete task description to be "
        "repeated in this API prompt.\n"
        "\n"
        "## Repository\n"
        f"Working directory: {repository_path}\n"
        "\n"
        "## Instructions\n"
        "1. Read TASK.md and all requirements it references.\n"
        "2. Inspect the existing repository before choosing an implementation.\n"
        "3. Plan and execute at most one coherent development stage in this "
        "Claude session.\n"
        "4. Edit code, add tests, and run relevant verification.\n"
        "5. Update HANDOFF.md and append to DECISIONS.md when appropriate.\n"
        "6. Do NOT execute git commit, git reset, or git clean.\n"
        "7. Do not invent external facts or product data that the task requires "
        "you to verify.\n"
        "\n"
        f"{stage_guardrails()}"
        f"{plan_contract}"
        "\n"
        "For compatibility, when the current stage is complete but the "
        "overall task is not complete, include the STAGE_COMPLETE marker "
        "in the final response. The marker is informational only and does "
        "not control task state.\n"
        "The outer orchestrator will append the mandatory structured "
        "STAGE_RESULT.json contract to this prompt.\n"
    )


def _autonomous_resume_prompt(
    task_description: str,
    repository_path: Path,
    segment_count: int,
) -> str:
    """构建旧式自主恢复 Prompt，不重复嵌入完整任务描述。

    task_description 参数为兼容现有调用接口而保留。
    """
    task_path = repository_path / "docs" / "agent" / "TASK.md"
    handoff_path = repository_path / "docs" / "agent" / "HANDOFF.md"
    decisions_path = repository_path / "docs" / "agent" / "DECISIONS.md"

    return (
        "You are resuming an autonomous long-running development task.\n"
        "\n"
        "## Authoritative Files\n"
        f"Task: {task_path}\n"
        f"Handoff: {handoff_path}\n"
        f"Decisions: {decisions_path}\n"
        "\n"
        "Read these files and inspect the current repository state before "
        "continuing. Do not restart the task from scratch.\n"
        "\n"
        "## Repository\n"
        f"Working directory: {repository_path}\n"
        "\n"
        "## Instructions\n"
        "1. Continue from the persisted repository and handoff state.\n"
        "2. Execute at most one coherent development stage in this session.\n"
        "3. Run relevant verification.\n"
        "4. Update the handoff documents before ending the stage.\n"
        "5. Do NOT execute git commit, git reset, or git clean.\n"
        "\n"
        f"This is segment #{segment_count + 1} of the current task.\n"
        "\n"
        f"{stage_guardrails()}"
        "\n"
        "The outer orchestrator will append the mandatory structured "
        "STAGE_RESULT.json contract to this prompt.\n"
    )


def _safe_current_repair_round(
    state: AutonomousState,
    task_directory: Path | None,
) -> int | None:
    """尽力读取已消耗的 repair round 数；不可读时返回 None。

    status 渲染不允许因为 repair request 目录缺失或损坏而失败。
    """
    if task_directory is None:
        return None

    try:
        return current_repair_round(
            task_directory=task_directory,
            expected_task_id=state.task_id,
        )
    except Exception:
        return None


def _recovery_attempts_display(
    state: AutonomousState,
    task_directory: Path | None,
) -> int:
    """Effective bounded Recovery-chain usage behind the status line.

    Mirrors the enforcement authority (``can_attempt_recovery``): the
    active LOCAL chain while no Autonomy Epoch is active, and the
    epoch-window usage from the canonical budget module while one is
    (an intervention can reauthorize recovery past a locally exhausted
    chain, so only the epoch view is the true bounded usage then). The
    raw local counter is never mixed with the monotonic per-stage
    history — a retired chain over historical totals must display its
    own 0..2 usage, never a cumulative value such as 9.

    Fail-soft like ``_safe_current_repair_round``: unreadable epoch
    accounting falls back to the local-chain view instead of failing
    status rendering.
    """
    if task_directory is not None:
        try:
            return recovery_usage_in_epoch(
                task_directory=task_directory,
                state=state,
            )
        except Exception:
            pass

    if state.recovery_attempted_stage == state.stage_count:
        return state.recovery_attempt_count
    return 0


def _human_verification_progress(
    task_directory: Path,
    *,
    cycle: int,
    task_id: str,
) -> dict[str, object] | None:
    """Best-effort incremental Human Verification progress.

    Pure observability: strictly read-only (no self-healing writes), and
    any artifact problem returns None instead of failing the status
    command.
    """

    try:
        request = (
            load_human_verification_request(
                task_directory=(
                    task_directory
                ),
                audit_cycle=(
                    cycle
                ),
                expected_task_id=(
                    task_id
                ),
            )
        )

        submissions = (
            load_human_verification_submissions(
                task_directory=(
                    task_directory
                ),
                audit_cycle=(
                    cycle
                ),
                expected_task_id=(
                    task_id
                ),
            )
        )

        if submissions:
            entries = (
                merged_submission_entries(
                    submissions
                )
            )
        elif (
            human_verification_response_path(
                task_directory,
                audit_cycle=(
                    cycle
                ),
            ).is_file()
        ):
            entries = (
                load_human_verification_response(
                    task_directory=(
                        task_directory
                    ),
                    audit_cycle=(
                        cycle
                    ),
                    expected_task_id=(
                        task_id
                    ),
                ).responses
            )
        else:
            entries = ()
    except (
        RuntimeError,
        ValueError,
        OSError,
    ):
        return None

    decided: dict[
        str,
        str,
    ] = {
        item.requirement_id: (
            item.status
        )
        for item in entries
    }

    expected_ids = frozenset(
        item.requirement_id
        for item in (
            request.requirements
        )
    )

    return {
        "request_id": (
            request.request_id
        ),
        "verified": sum(
            1
            for status in (
                decided.values()
            )
            if status == "verified"
        ),
        "rejected": sum(
            1
            for status in (
                decided.values()
            )
            if status == "rejected"
        ),
        "deferred": sum(
            1
            for status in (
                decided.values()
            )
            if status == "deferred"
        ),
        "pending": len(
            expected_ids
            - decided.keys()
        ),
    }


def _status_failure_snapshot(
    state: AutonomousState,
    *,
    task_directory: Path | None,
) -> FailureSignalSnapshot:
    """Collect explicit current facts for the read-only status projection."""

    preflight_failure_category = None
    verification_status = None
    verification_artifact_error = None
    audit_verdict = None
    human_verification_status = None
    requirement_state_artifact_error = None

    if task_directory is not None:
        preflight_path = verification_preflight_failure_path(task_directory)
        if preflight_path.is_file():
            try:
                preflight_failure = load_verification_preflight_failure(
                    task_directory
                )
            except (
                VerificationPreflightJsonError,
                VerificationPreflightSchemaError,
                OSError,
            ):
                verification_artifact_error = "preflight_artifact_invalid"
            else:
                if preflight_failure is not None:
                    preflight_failure_category = preflight_failure.category
        else:
            result_path = verification_result_path(task_directory)
            if result_path.is_file():
                try:
                    verification_result = load_verification_result(
                        task_directory
                    )
                except FileNotFoundError:
                    pass
                except (
                    VerificationResultJsonError,
                    VerificationResultSchemaError,
                    OSError,
                ):
                    verification_artifact_error = (
                        "verification_result_artifact_invalid"
                    )
                else:
                    verification_status = verification_result.status

        current_requirement_state_path = requirement_state_path(
            task_directory
        )
        if current_requirement_state_path.is_file():
            try:
                requirement_state = load_requirement_state(
                    task_directory=task_directory
                )
            except (
                RequirementStateSchemaError,
                OSError,
            ):
                requirement_state_artifact_error = (
                    "requirement_state_invalid"
                )
            else:
                automated_statuses = {
                    entry.automated_status
                    for entry in requirement_state.requirements.values()
                }
                human_statuses = {
                    entry.human_status
                    for entry in requirement_state.requirements.values()
                }
                if "confirmed_gap" in automated_statuses:
                    audit_verdict = "confirmed_gap"
                elif "insufficient_evidence" in automated_statuses:
                    audit_verdict = "insufficient_evidence"
                if "rejected" in human_statuses:
                    human_verification_status = "rejected"

    provenance = state.failure_signal_provenance
    return FailureSignalSnapshot(
        failure_kind=state.failure_kind,
        last_stage_result=state.last_stage_result,
        human_required_reason=state.human_required_reason,
        status=state.status,
        pending_input_type=state.pending_input_type,
        preflight_failure_category=preflight_failure_category,
        verification_status=verification_status,
        audit_verdict=audit_verdict,
        human_verification_status=human_verification_status,
        verification_artifact_error=verification_artifact_error,
        requirement_state_artifact_error=requirement_state_artifact_error,
        failure_provenance_signal=(
            provenance.signal if provenance is not None else None
        ),
        failure_provenance_producer_domain=(
            provenance.producer_domain if provenance is not None else None
        ),
        failure_provenance_cause=(
            provenance.cause if provenance is not None else None
        ),
    )


def _status_human_recovery_view(
    state: AutonomousState,
    *,
    task_directory: Path | None,
    failure: FailureClassification | None,
    pending: PendingHumanInput | None,
    audit_repair_round: int | None,
    warnings: list[str],
) -> HumanRecoveryStatus:
    authorization = None
    stage_attempts = None
    stage_limit = None

    if task_directory is not None:
        try:
            authorization = load_human_authorization_request(task_directory)
        except HumanAuthorizationError:
            warnings.append("human_authorization_request_invalid")

    if state.plan_required and state.current_plan_stage_id is not None:
        try:
            plan = load_autonomous_plan(
                Path(state.repository_path).expanduser().resolve(),
                expected_task_id=state.task_id,
            )
            stage = next(
                item
                for item in plan.stages
                if item.stage_id == state.current_plan_stage_id
            )
        except (OSError, ValueError, StopIteration):
            warnings.append("current_plan_stage_budget_unavailable")
        else:
            stage_attempts = stage.attempts
            stage_limit = stage.max_attempts

    request = project_human_request(
        state,
        pending=pending,
        authorization=authorization,
    )
    # F1: admissibility comes from the same full artifact-aware
    # validator the command entry points use. Fail soft: an evaluator
    # crash downgrades to no advertised actions with a warning, never
    # a fabricated advertisement.
    deep_eligibility = None
    try:
        deep_eligibility = evaluate_recovery_actions_deep(
            state=state,
            task_directory=(
                task_directory
                if task_directory is not None
                else Path(state.repository_path)
            ),
            repository_path=Path(
                state.repository_path
            ).expanduser().resolve(),
        )
    except Exception:
        warnings.append("recovery_action_eligibility_unavailable")
    return build_human_recovery_status(
        state,
        failure=failure,
        request=request,
        audit_repair_round=audit_repair_round,
        stage_development_attempts=stage_attempts,
        stage_development_limit=stage_limit,
        observability_warnings=tuple(warnings),
        deep_eligibility=deep_eligibility,
    )


# A1 observability: status displays the most recent graph control-step
# transitions; the full bounded history stays in the task artifact.
_STATUS_GRAPH_TRANSITION_LIMIT = 20


def _graph_transition_payload(
    record: GraphTransitionRecord,
) -> dict[str, object]:
    """Project one transition record for the status JSON payload."""

    return {
        "sequence": record.sequence,
        "recorded_at": record.recorded_at,
        "next_action": record.next_action,
        "loop_directive": record.loop_directive,
        "stages_started": record.stages_started,
        "status_after": record.status_after,
        "duration_seconds": record.duration_seconds,
        "node_duration_seconds": record.node_duration_seconds,
    }


def _print_autonomous_outcome(
    state: AutonomousState,
    *,
    json_output: bool,
    task_directory: Path | None = None,
    include_failure_classification: bool = False,
) -> None:
    """打印自主任务结果。

    当 task_directory 不为 None 且存在 pending-human-input.json 时，
    额外显示人工决策等待信息。
    当状态为 waiting_input 时也显示决策等待信息。
    当状态为 human_required 时显示结构化 reason（权威）与 detail。
    当等待 requirement_verification 时显示增量 Human Verification 进度。
    """
    failure_classification = None
    if include_failure_classification:
        # Phase A observation only: current authoritative facts are projected
        # for rendering and never passed to routing or budget accounting.
        failure_classification = classify_failure(
            _status_failure_snapshot(
                state,
                task_directory=task_directory,
            )
        )

    observability_warnings: list[str] = []
    pending = None
    if task_directory is not None:
        try:
            pending = load_pending_human_input(task_directory)
        except (OSError, ValueError):
            if not include_failure_classification:
                raise
            observability_warnings.append("pending_human_input_invalid")

    repair_round_used = _safe_current_repair_round(
        state,
        task_directory,
    )

    human_recovery = None
    if include_failure_classification:
        human_recovery = _status_human_recovery_view(
            state,
            task_directory=task_directory,
            failure=failure_classification,
            pending=pending,
            audit_repair_round=repair_round_used,
            warnings=observability_warnings,
        )

    human_verification = None
    if (
        task_directory is not None
        and state.status
        == "waiting_input"
        and state.pending_input_type
        == "requirement_verification"
        and state
        .pending_human_verification_cycle
        is not None
    ):
        human_verification = (
            _human_verification_progress(
                task_directory,
                cycle=(
                    state
                    .pending_human_verification_cycle
                ),
                task_id=(
                    state.task_id
                ),
            )
        )

    if json_output:
        payload = state.model_dump(mode="json")
        if include_failure_classification:
            payload["failure_classification"] = (
                None
                if failure_classification is None
                else {
                    "failure_class": (
                        failure_classification.failure_class
                    ),
                    "confidence": (
                        failure_classification.confidence
                    ),
                    "ambiguous": (
                        failure_classification.ambiguous
                    ),
                    "reason": (
                        failure_classification.reason
                    ),
                    "signals": [
                        {
                            "name": signal.name,
                            "value": signal.value,
                        }
                        for signal in (
                            failure_classification.signals
                        )
                    ],
                }
            )
        if human_recovery is not None:
            payload["human_recovery"] = human_recovery.model_dump(mode="json")
        payload["health"] = _autonomous_health(state)
        payload["active_process_alive"] = _pid_is_alive(state.active_call_pid)
        payload["active_runtime_seconds"] = _active_call_runtime_seconds(state)
        if repair_round_used is not None:
            payload["current_repair_round"] = repair_round_used
        if human_verification is not None:
            payload["human_verification"] = (
                human_verification
            )
        if pending is not None:
            payload["waiting_for_input"] = True
            payload["waiting_input_type"] = pending.input_type
            payload["question"] = pending.question
            payload["recommendation"] = pending.recommendation
            payload["fallback"] = pending.fallback
            payload["deadline"] = pending.deadline
            payload["request_id"] = pending.request_id
        if state.last_decision_source is not None:
            payload["last_decision_source"] = state.last_decision_source
        if task_directory is not None:
            transitions = load_graph_transitions(task_directory)
            payload["graph_transitions"] = [
                _graph_transition_payload(record)
                for record in (
                    transitions[
                        -_STATUS_GRAPH_TRANSITION_LIMIT:
                    ]
                )
            ]
            payload["graph_transitions_total"] = (
                len(transitions)
            )
        print(
            json.dumps(
                payload,
                ensure_ascii=False,
                indent=2,
            )
        )
        return

    print(f"Task: {state.task_id}")
    print(f"Status: {state.status}")
    if include_failure_classification:
        if failure_classification is None:
            print("Failure class: -")
        else:
            print(
                "Failure class: "
                f"{failure_classification.failure_class}"
            )
            print(
                "Failure classification confidence: "
                f"{failure_classification.confidence}"
            )
            print(
                "Failure classification ambiguous: "
                f"{failure_classification.ambiguous}"
            )
            print(
                "Failure classification reason: "
                f"{failure_classification.reason}"
            )
            signals = ", ".join(
                f"{signal.name}={signal.value}"
                for signal in failure_classification.signals
            )
            print(
                "Failure classification signals: "
                f"{signals or '-'}"
            )
    if human_recovery is not None:
        budgets = human_recovery.relevant_budget_state
        stage_budget = "-"
        if budgets.stage_development_attempts is not None:
            stage_budget = (
                f"{budgets.stage_development_attempts}/"
                f"{budgets.stage_development_limit}"
            )
        audit_round = (
            "-"
            if budgets.audit_repair_round is None
            else str(budgets.audit_repair_round)
        )
        actions = ", ".join(human_recovery.allowed_human_actions) or "-"
        print(f"Why stopped: {human_recovery.why_stopped}")
        print(
            "Human request semantic: "
            f"{human_recovery.human_request_semantic}"
        )
        print(f"Human protocol: {human_recovery.human_protocol}")
        print(f"Allowed human actions: {actions}")
        print(f"Recommended action: {human_recovery.recommended_action}")
        print(f"Recovery authority: {human_recovery.recovery_authority}")
        provenance = human_recovery.failure_provenance
        if provenance is not None:
            provenance_text = (
                f"signal={provenance.signal}; "
                f"producer={provenance.producer_domain}; "
                f"cause={provenance.cause}"
            )
            if provenance.stage_id is not None:
                provenance_text += (
                    f"; stage={provenance.stage_id}; "
                    f"attempts={provenance.attempts_used}/"
                    f"{provenance.max_attempts}"
                )
            print(f"Failure provenance: {provenance_text}")
        if human_recovery.admissible_recovery_actions:
            for action in (
                human_recovery.admissible_recovery_actions
            ):
                print(
                    "Admissible recovery action: "
                    f"{action.action_id} "
                    f"({action.disposition}); entry: "
                    f"{action.entry_point}; root artifact: "
                    f"{action.root_artifact}"
                )
        else:
            print("Admissible recovery actions: -")
        for action_id, reasons in (
            human_recovery.inadmissible_recovery_actions
        ):
            print(
                "Inadmissible action: "
                f"{action_id} — {'; '.join(reasons)}"
            )
        print(
            "Relevant budgets: "
            f"stage={stage_budget}; "
            f"audit={audit_round}/{budgets.audit_repair_limit}; "
            f"recovery={budgets.local_recovery_attempts}/"
            f"{budgets.local_recovery_limit}; "
            f"global_calls={budgets.global_calls}"
        )
        print("Recovery recommendation advisory only: True")
        if human_recovery.observability_warnings:
            print(
                "Observability warnings: "
                + ", ".join(human_recovery.observability_warnings)
            )

    if state.status == "human_required":
        print(
            "Human required reason: "
            f"{state.human_required_reason or 'unknown'}"
        )
        if state.human_required_detail is not None:
            print(
                "Human required detail: "
                f"{state.human_required_detail}"
            )
        if state.human_required_at is not None:
            print(f"Human required at: {state.human_required_at}")
    if repair_round_used is not None:
        print(
            "Audit repair rounds: "
            f"{repair_round_used}/"
            f"{state.max_audit_repair_rounds}"
        )
    print(f"Health: {_autonomous_health(state)}")
    print(f"Stage count: {state.stage_count}")
    print(f"Segments: {state.segment_count}")
    print(f"Call attempts: {state.active_call_sequence}")
    print(f"Generation: {state.session_generation}")
    print(f"Session: {state.claude_session_id or '-'}")
    print(f"Handoff ready: {state.handoff_ready}")
    print(f"Persistent plan: {state.plan_required}")
    if state.plan_required:
        print(f"Plan progress: {state.completed_plan_stages}/{state.plan_stage_count or '-'}")
        print(f"Plan revision: {state.plan_revision or '-'}")
        print(f"Plan stage: {state.current_plan_stage_id or '-'}")
        if state.current_plan_stage_title:
            print(f"Plan stage title: {state.current_plan_stage_title}")
    print(f"Max turns: {state.max_turns}")
    print(f"Effort: {state.effort}")
    print(f"Calls: {state.budget_usage.calls}")
    print(f"Total tokens: {state.budget_usage.total_tokens}")
    print(f"Cost: ${state.budget_usage.cost_usd:.4f}")
    print(f"API attempts: {state.last_call_attempt_count}")
    print(f"API retries: {state.last_call_retry_count}")
    print(f"Retry exhausted: {state.last_call_retry_exhausted}")
    retry_delays = ", ".join(f"{delay:g}" for delay in state.last_call_retry_delays_seconds) or "-"
    print(f"Retry delays: {retry_delays}")

    print(f"Recovery required: {state.recovery_required}")
    print(
        "Recovery attempts: "
        f"{_recovery_attempts_display(state, task_directory)}/2"
    )
    print(f"Recovery last failure: {state.recovery_last_failure or '-'}")

    print(f"Context guard: {state.context_guard_enabled}")
    if state.context_guard_enabled:
        if state.context_metrics_file:
            print(f"Context source: metrics file {state.context_metrics_file}")
            print(
                "Context thresholds: "
                f"warning={state.context_warning_bytes:,} bytes, "
                f"hard={state.context_hard_limit_bytes:,} bytes"
            )
        else:
            print("Context source: model usage (provider-agnostic)")
            print(
                "Context thresholds: "
                f"warning={state.context_warning_tokens:,} tokens, "
                f"hard={state.context_hard_limit_tokens:,} tokens "
                f"(window={state.context_window_tokens:,})"
            )
        print(f"Context rotations: {state.context_rotation_count}")
        if state.latest_request_total_context_tokens is not None:
            print(
                "Latest request: "
                f"{state.latest_request_total_context_tokens:,} context tokens "
                f"({state.context_guard_level or 'normal'})"
            )
            print(f"Latest request at: {state.latest_request_metric_at or '-'}")
        elif state.latest_request_body_bytes is not None:
            print(
                "Latest request: "
                f"{state.latest_request_body_bytes:,} bytes "
                f"({state.context_guard_level or 'normal'})"
            )
            print(f"Latest request at: {state.latest_request_metric_at or '-'}")
            print(f"Latest request model: {state.latest_request_model or '-'}")

    if state.active_call:
        runtime = _active_call_runtime_seconds(state)
        print(f"Active call: {state.active_call_kind or 'unknown'}")
        print(f"Active PID: {state.active_call_pid or '-'}")
        print(f"Active process alive: {_pid_is_alive(state.active_call_pid)}")
        print(f"Active since: {state.active_call_started_at or '-'}")
        if runtime is not None:
            print(f"Active runtime: {runtime:.1f}s")
        print(f"Resume session: {state.active_resume_session_id or '-'}")
    elif state.last_call_completed_at:
        print(f"Last call completed: {state.last_call_completed_at}")
        if state.last_call_duration_seconds is not None:
            print(f"Last call duration: {state.last_call_duration_seconds:.1f}s")
        print(f"Last terminal reason: {state.last_call_terminal_reason or '-'}")
        last_turns = state.last_call_num_turns if state.last_call_num_turns is not None else "-"
        print(f"Last turns: {last_turns}")

    if state.latest_log_path:
        print(f"Log: {state.latest_log_path}")

    if state.last_stage_result:
        print(f"Last stage: {state.last_stage_result}")

    if state.failure_kind:
        print(f"Failure: {state.failure_kind}")

    if state.last_plan_error:
        print(f"Plan error: {state.last_plan_error}", file=sys.stderr)

    if state.last_error:
        print(f"Error: {state.last_error}", file=sys.stderr)

    # 人工决策等待信息
    if pending is not None:
        print("Waiting for input: True")
        print(f"Input type: {pending.input_type}")
        print(f"Question: {pending.question}")
        print(f"Recommendation: {pending.recommendation}")
        print(f"Fallback: {pending.fallback}")
        print(f"Deadline: {pending.deadline or '-'}")
        print(f"Request ID: {pending.request_id}")

    # 增量 Human Verification 进度
    if human_verification is not None:
        print("Human Verification:")
        print(
            "Request: "
            f"{human_verification['request_id']}"
        )
        print(
            "Verified: "
            f"{human_verification['verified']}"
        )
        print(
            "Rejected: "
            f"{human_verification['rejected']}"
        )
        print(
            "Deferred: "
            f"{human_verification['deferred']}"
        )
        print(
            "Pending: "
            f"{human_verification['pending']}"
        )

    # 决策来源
    if state.last_decision_source is not None:
        print(f"Human decision source: {state.last_decision_source}")

    # 图控制步转移历史（A1 可观测性）
    if task_directory is not None:
        transitions = load_graph_transitions(task_directory)
        if transitions:
            print("Graph transitions:")
            for record in (
                transitions[-_STATUS_GRAPH_TRANSITION_LIMIT:]
            ):
                node_seconds = (
                    "n/a"
                    if record.node_duration_seconds is None
                    else f"{record.node_duration_seconds:.2f}s"
                )
                print(
                    f"  #{record.sequence} "
                    f"{record.next_action} -> "
                    f"{record.loop_directive} "
                    f"(status={record.status_after}, "
                    f"stages={record.stages_started}, "
                    f"step={record.duration_seconds:.2f}s, "
                    f"node={node_seconds})"
                )


def _autonomous_exit_code(state: AutonomousState) -> int:
    """自主任务的退出码。

    waiting_input 的退出码保持非零，但不能视为 blocked。
    human_required 使用独立退出码 3：它不是任务失败（blocked=2），
    而是自治预算耗尽/协议失败后的结构化人工升级，需要人工接管。
    """
    if state.status == "completed":
        return 0
    if state.status == "blocked":
        return 2
    if state.status == "human_required":
        return 3  # 结构化人工升级，区别于 blocked
    if state.status == "waiting_input":
        return 1  # 非零但不等于 blocked
    return 1


# ══════════════════════════════════════════════════════════════════
# 阶段交接验证
# ══════════════════════════════════════════════════════════════════


def _validate_stage_handoff(
    *,
    repository_path: Path,
    task_directory: Path,
    stage_result: StageResult,
) -> tuple[StageResult, HandoffValidationResult | None]:
    """结构化结果声明阶段完成时验证交接文档。

    只有结构化结果为 STAGE_COMPLETE 或 TASK_COMPLETE 时才验证。
    验证使用 handoff_docs.validate_handoff()，不在 cli.py 复制逻辑。

    Returns:
        (effective_stage_result, validation_result)
        - 结构化阶段结果无效时返回原始 stage_result 和 None
        - 结构化结果声明阶段完成且验证通过时返回原始 stage_result 和验证结果
        - 结构化结果有效但交接文档验证失败时返回 NO_MARKER_RESULT 和验证结果
    """
    if not (stage_result.is_stage_complete or stage_result.is_task_complete):
        return stage_result, None

    # 结构化结果声明阶段完成，执行交接验证
    snapshot = load_stage_snapshot(task_directory)
    if snapshot is None:
        # 快照丢失 → 无法验证 → 标记无效
        validation = HandoffValidationResult(
            passed=False,
            errors=[
                _make_validation_error(
                    "snapshot_missing",
                    "Stage snapshot not found; cannot validate handoff.",
                )
            ],
        )
        return NO_MARKER_RESULT, validation

    stage_completed = True
    validation = validate_handoff(
        repository_path,
        snapshot,
        stage_completed=stage_completed,
    )

    if validation.passed:
        return stage_result, validation

    repair = try_repair_handoff_protocol(
        repository_path,
        snapshot,
        validation,
        stage_completed=stage_completed,
    )

    if repair.status == "repaired":
        return stage_result, repair.validation

    # 结构化结果有效但交接文档仍无效 → 降级为 no_marker。
    # Repair either did not apply or restored the original file.
    return NO_MARKER_RESULT, validation


def _make_validation_error(
    rule: str,
    message: str,
) -> HandoffValidationError:
    """创建 HandoffValidationError。"""
    return HandoffValidationError(rule=rule, message=message)


def _format_validation_errors(
    validation: HandoffValidationResult,
) -> str:
    """将验证错误格式化为简洁可读字符串。"""
    parts = []
    for error in validation.errors:
        parts.append(f"{error.rule}: {error.message}")
    return "; ".join(parts)


# ══════════════════════════════════════════════════════════════════
# 阶段准备
# ══════════════════════════════════════════════════════════════════


def _check_and_create_pending(
    *,
    state: AutonomousState,
    task_directory: Path,
    human_wait_minutes: int,
    stage_document: StageResultDocument | None,
) -> bool:
    """根据结构化阶段结果创建人工决策 pending。

    ``STAGE_RESULT.json.human_request`` 是唯一事实来源。
    HANDOFF.md 的 Human decision 章节仅保留为人类可读信息，
    不参与是否进入 waiting_input 的状态判断。

    Returns:
        True — 有人工请求，已进入 waiting_input
        False — 无人工请求，保持现有行为
    """
    if stage_document is None or stage_document.human_request is None:
        return False

    # 两种形态都进入同一 waiting_input 接缝（2.4 Step B，D2 裁决）：
    # 旧三字段形态行为逐字节不变；typed 形态由
    # create_pending_for_stage 的 Controller 验证缝重新校验注册表
    # 成员资格，并携带 typed 载荷与 CONTROLLER_SEPARATED 权威标记。
    human_request = stage_document.human_request
    create_pending_for_stage(
        task_id=state.task_id,
        task_directory=task_directory,
        stage_number=state.stage_count,
        human_wait_minutes=human_wait_minutes,
        human_request=human_request,
    )

    state.status = "waiting_input"
    state.pending_input_type = "stage_decision"
    state.handoff_ready = True
    save_autonomous_state(state, task_directory)

    return True


def _process_post_stage_human_requests(
    *,
    state: AutonomousState,
    task_directory: Path,
    repository_path: Path,
    human_wait_minutes: int,
    stage_document: StageResultDocument | None,
) -> str:
    """Process structured post-stage human requests in strict priority order.

    Returns:
        ``none`` — no unresolved human request;
        ``waiting_input`` — a pending request was created;
        ``blocked`` — the request combination or revision file was invalid.

    PLAN revisions are checked even when external verification failed and
    ``handoff_ready`` is false. This allows a failed stage to request a
    legitimate change to the authoritative PLAN instead of entering an
    automatic retry loop forever.
    """

    revision_result = process_plan_revision_request(
        state=state,
        task_directory=task_directory,
        repository_path=repository_path,
        has_stage_human_request=(
            stage_document is not None and stage_document.human_request is not None
        ),
    )

    if revision_result.action == "blocked":
        return "blocked"

    if revision_result.action == "human_review":
        return "waiting_input"

    if state.handoff_ready and _check_and_create_pending(
        state=state,
        task_directory=task_directory,
        human_wait_minutes=human_wait_minutes,
        stage_document=stage_document,
    ):
        return "waiting_input"

    return "none"


def _sync_plan_state(
    state: AutonomousState,
    plan: AutonomousPlanDocument,
    repository_path: Path,
) -> None:
    """兼容入口：同步 PLAN 运行状态。"""
    sync_plan_state_runtime(
        state,
        plan,
        repository_path,
    )


def _load_current_plan_stage(
    *,
    state: AutonomousState,
    repository_path: Path,
) -> AutonomousPlanStage | None:
    """兼容入口：读取当前 PLAN stage。"""
    return load_current_plan_stage_runtime(
        state=state,
        repository_path=repository_path,
    )


def _record_external_stage_verification(
    *,
    task_directory: Path,
    repository_path: Path,
    plan_stage: AutonomousPlanStage | None,
) -> None:
    """执行并保存当前 Development Stage 的外部验证报告。

    Verification Preflight 先于执行：验证定义里任何执行前即可确定
    的问题（命令策略违规、契约错误、确定性环境前提缺失）在执行
    开始前被结构化拒绝。预检失败时不执行验证器、不写
    verification-result.json（不产生误导性执行证据，也不把产品
    标记为验证失败），只保存结构化预检失败记录，交由现有修正机制
    （重试上下文 / PLAN 修订）重新生成或修正验证定义。
    """

    if plan_stage is None:
        return

    preflight_failure = preflight_verification_commands(
        stage_id=plan_stage.stage_id,
        commands=plan_stage.verification_commands,
        repository_path=repository_path,
    )

    if preflight_failure is not None:
        save_verification_preflight_failure(
            task_directory,
            preflight_failure,
        )
        return

    result = run_verification_commands(
        stage_id=plan_stage.stage_id,
        commands=plan_stage.verification_commands,
        repository_path=repository_path,
    )
    save_verification_result(task_directory, result)

    # 验证定义已成功进入执行，清理上一次预检失败遗留的过期记录。
    verification_preflight_failure_path(task_directory).unlink(
        missing_ok=True,
    )


def _normalize_human_diagnosis(
    value: str | None,
) -> str | None:
    """Normalize optional non-authoritative human retry guidance."""

    if value is None:
        return None

    normalized = value.strip()
    if not normalized:
        raise ValueError(
            "--human-diagnosis must not be blank"
        )

    return normalized


def _failure_evidence_tail(
    value: str,
    *,
    limit: int = 1200,
) -> str:
    """Bound verifier evidence injected into retry prompts."""

    normalized = value.strip()
    if not normalized:
        return "(none)"

    if len(normalized) <= limit:
        return normalized

    return (
        "...[truncated; showing final evidence]...\n"
        + normalized[-limit:]
    )


_RETRY_GIT_TIMEOUT_SECONDS = 30
_RETRY_DIFF_STAT_MAX_LINES = 40
_RETRY_STATUS_MAX_LINES = 40


def _retry_git_output(
    repository_path: Path,
    arguments: Sequence[str],
) -> str | None:
    """Run a bounded read-only git command; None on any failure."""

    try:
        completed = subprocess.run(
            ["git", *arguments],
            cwd=repository_path,
            check=False,
            capture_output=True,
            text=True,
            timeout=_RETRY_GIT_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError):
        return None

    if completed.returncode != 0:
        return None

    return completed.stdout


def _retry_bound_lines(value: str, *, limit: int) -> str:
    lines = value.splitlines()
    if len(lines) <= limit:
        return value
    return "\n".join(lines[:limit]) + (
        f"\n...[truncated; {len(lines) - limit} more lines]"
    )


def _retry_changed_files_section(
    repository_path: Path | None,
) -> str:
    """Bounded changed-file/diff summary for a same-stage retry.

    Mechanical read-only git facts only (working-tree status + diff
    stat). Never injects unbounded log content. Returns "" when the
    repository is unavailable or git inspection fails.
    """

    if repository_path is None:
        return ""

    status = _retry_git_output(
        repository_path,
        ["status", "--porcelain"],
    )
    diff_stat = _retry_git_output(
        repository_path,
        ["diff", "--stat", "HEAD"],
    )

    if status is None and diff_stat is None:
        return ""

    parts = [
        "",
        "## Changed Files Since Last Commit (prior attempt progress)",
        "",
        (
            "These are the uncommitted working-tree changes the prior "
            "attempt left behind. Preserve work that already passed; "
            "do not discard it blindly."
        ),
    ]

    if status is not None:
        bounded_status = _retry_bound_lines(
            status.strip(),
            limit=_RETRY_STATUS_MAX_LINES,
        )
        parts.extend(
            [
                "",
                "Working-tree status:",
                bounded_status or "(clean)",
            ]
        )

    if diff_stat is not None:
        bounded_diff = _retry_bound_lines(
            diff_stat.strip(),
            limit=_RETRY_DIFF_STAT_MAX_LINES,
        )
        parts.extend(
            [
                "",
                "Diff stat:",
                bounded_diff or "(no tracked changes)",
            ]
        )

    return "\n".join(parts)


def _retry_log_reference_section(
    state: AutonomousState,
) -> str:
    """Bounded pointer to the prior attempt's log — never the log itself."""

    if not state.latest_log_path:
        return ""

    return "\n".join(
        [
            "",
            "## Prior Attempt Log Reference",
            "",
            (
                "The previous attempt's full transcript is on disk at "
                "the path below. Read it only if you need more detail; "
                "it is NOT injected here to keep this context bounded."
            ),
            state.latest_log_path,
        ]
    )


def _human_diagnosis_section(
    human_diagnosis: str | None,
) -> str:
    if human_diagnosis is None:
        return ""

    return (
        "## Optional Human Diagnosis (NON-AUTHORITATIVE)\n"
        "\n"
        "The following is a human hypothesis or debugging hint. "
        "It is NOT authoritative evidence and MUST NOT override "
        "the repository, external verifier, PLAN acceptance "
        "criteria, or your own technical inspection.\n"
        "\n"
        f"{human_diagnosis}\n"
        "\n"
        "Verify this diagnosis yourself before acting on it."
    )


def _build_retry_failure_context(
    *,
    state: AutonomousState,
    task_directory: Path,
    expected_stage_id: str,
    human_diagnosis: str | None,
    plan_stage: AutonomousPlanStage | None = None,
    repository_path: Path | None = None,
) -> str:
    """Build evidence-backed context for a failed PLAN-stage retry.

    The context carries the termination reason, the hard stage-attempt
    accounting, bounded prior-progress facts (changed files / diff stat),
    the authoritative external verification evidence when present, and a
    pointer to the prior attempt's log. It never injects unbounded log
    content.
    """

    parts = [
        "## Previous Stage Failure Context",
        "",
        (
            "This is a retry of the CURRENT persistent-plan stage. "
            "Preserve work that already passed. Focus development on "
            "the evidence-backed acceptance gaps below and do not "
            "expand into future PLAN stages. Fix the failed acceptance "
            "or verification evidence; do not re-plan the whole task."
        ),
        "",
        f"Retry reason: {state.last_stage_result or 'unknown'}",
    ]

    if plan_stage is not None:
        parts.extend(
            [
                "",
                current_stage_attempt_context(
                    plan_stage,
                ),
            ]
        )

    changed_files = _retry_changed_files_section(repository_path)
    if changed_files:
        parts.append(changed_files)

    log_reference = _retry_log_reference_section(state)
    if log_reference:
        parts.append(log_reference)

    if state.last_error:
        parts.extend(
            [
                "",
                "Controller/finalizer diagnosis:",
                state.last_error,
            ]
        )

    try:
        verification = load_verification_result(
            task_directory
        )
    except FileNotFoundError:
        verification_report_unavailable = True
        parts.extend(
            [
                "",
                "## External Verification Evidence",
                "",
                "No persisted verification-result.json is available.",
            ]
        )
    except (
        VerificationResultJsonError,
        VerificationResultSchemaError,
    ) as exc:
        verification_report_unavailable = True
        parts.extend(
            [
                "",
                "## External Verification Evidence",
                "",
                (
                    "The persisted verification report is invalid: "
                    f"{exc}"
                ),
            ]
        )
    else:
        verification_report_unavailable = False
        parts.extend(
            [
                "",
                "## Authoritative External Verification",
                "",
                (
                    "The persisted external verifier is authoritative "
                    "for test status."
                ),
                f"Report stage: {verification.stage_id}",
                f"Expected retry stage: {expected_stage_id}",
                f"Overall status: {verification.status}",
                f"Overall passed: {verification.passed}",
            ]
        )

        if verification.error:
            parts.extend(
                [
                    "",
                    f"Verifier error: {verification.error}",
                ]
            )

        for index, command in enumerate(
            verification.commands,
            start=1,
        ):
            parts.extend(
                [
                    "",
                    (
                        f"### Verification command {index}: "
                        f"{command.command}"
                    ),
                    f"Status: {command.status}",
                    f"Exit code: {command.exit_code}",
                ]
            )

            if not command.success:
                parts.extend(
                    [
                        "stdout evidence:",
                        _failure_evidence_tail(
                            command.stdout_tail
                        ),
                        "stderr evidence:",
                        _failure_evidence_tail(
                            command.stderr_tail
                        ),
                    ]
                )

    if verification_report_unavailable:
        preflight_failure = (
            load_verification_preflight_failure(
                task_directory
            )
        )

        if preflight_failure is not None:
            command_line = (
                f"Command {preflight_failure.command_index}: "
                f"{preflight_failure.command}"
                if preflight_failure.command is not None
                else "Command: (whole verification definition)"
            )

            parts.extend(
                [
                    "",
                    (
                        "## Verification Preflight Failure "
                        "(verifier problem, not a product failure)"
                    ),
                    "",
                    (
                        "The stage's verification definition was "
                        "rejected BEFORE execution by deterministic "
                        "preflight. No verification command ran, so "
                        "the missing report above is expected."
                    ),
                    f"Stage: {preflight_failure.stage_id}",
                    (
                        "Category: "
                        f"{preflight_failure.category}"
                    ),
                    command_line,
                    f"Reason: {preflight_failure.reason}",
                    "",
                    (
                        "The verification definition itself must be "
                        "corrected (for example, request a PLAN "
                        "revision with fixed verification_commands "
                        "that avoid shell operators and blocked "
                        "executables). Do not treat the product as "
                        "failing verification because of this."
                    ),
                ]
            )

    human_section = _human_diagnosis_section(
        human_diagnosis
    )
    if human_section:
        parts.extend(["", human_section])

    return "\n".join(parts)


def _run_reverify_current_stage_once(
    *,
    state: AutonomousState,
    task_directory: Path,
    repository_path: Path,
    claude_executable: str,
    max_turns: int,
    human_diagnosis: str | None,
) -> tuple[
    AutonomousState,
    StageResultDocument | None,
]:
    """Re-run verifier then finalize without a development Claude call."""

    if not state.plan_required:
        raise ValueError(
            "--reverify-current-stage requires a persistent PLAN"
        )

    if state.last_stage_result not in _REVERIFY_ELIGIBLE_RESULTS:
        raise ValueError(
            "--reverify-current-stage is only valid after "
            "a failed current-stage verification, finalizer "
            "acceptance decision, or handoff validation"
        )

    plan_stage = _load_current_plan_stage(
        state=state,
        repository_path=repository_path,
    )

    if plan_stage is None:
        raise ValueError(
            "--reverify-current-stage requires a current PLAN stage"
        )

    if plan_stage.status != "in_progress":
        raise ValueError(
            "--reverify-current-stage requires the current PLAN "
            "stage to be in_progress"
        )

    # Development stages normally create this snapshot before Claude runs.
    # Re-verification intentionally skips Development Claude, but the
    # structured finalizer still writes controller-owned handoff artifacts
    # whose protocol validation requires a pre-finalizer docs snapshot.
    _prepare_stage(
        repository_path=repository_path,
        task_directory=task_directory,
        state=state,
    )

    _record_external_stage_verification(
        task_directory=task_directory,
        repository_path=repository_path,
        plan_stage=plan_stage,
    )

    interruption_context = (
        "Reason: explicit --reverify-current-stage after "
        "out-of-band repository edits.\n"
        "The Development Claude step was intentionally skipped. "
        "Use the newly generated external verification report "
        "as the sole authority for test status."
    )

    human_section = _human_diagnosis_section(
        human_diagnosis
    )
    if human_section:
        interruption_context += (
            "\n\n" + human_section
        )

    service = _create_recovery_service(
        task_directory=task_directory,
        repository_path=repository_path,
        claude_executable=claude_executable,
    )

    return service.finalize_current_plan_stage_once(
        state=state,
        max_turns=max_turns,
        interruption_context=interruption_context,
    )


def _prepare_next_plan_stage(
    *,
    state: AutonomousState,
    repository_path: Path,
    task_directory: Path,
) -> AutonomousPlanStage | None:
    """兼容入口：选择并持久化下一个 PLAN stage。"""
    return prepare_next_plan_stage_runtime(
        state=state,
        repository_path=repository_path,
        task_directory=task_directory,
    )


def _create_verification_failure_diagnoser(
    runtime: AutonomousInvocationContext,
) -> VerificationFailureDiagnoserService:
    """构造受约束语义诊断器：机械只读、封闭模式、失败闭合。"""
    return VerificationFailureDiagnoserService(
        invocation=AutonomousInvocationService(
            runtime=runtime,
            utc_now_iso=_utc_now_iso,
            seconds_since=_seconds_since,
            repository_latest_mtime=(
                _repository_latest_mtime
            ),
        ),
    )


def _apply_plan_progress(
    *,
    state: AutonomousState,
    repository_path: Path,
    task_directory: Path,
    stage_result: StageResult,
    stage_document: StageResultDocument | None,
    semantic_diagnoser: SemanticVerificationFailureDiagnoser | None = None,
) -> StageResult:
    """兼容入口：将验证结果应用到 PLAN。"""
    return apply_plan_progress_runtime(
        state=state,
        repository_path=repository_path,
        task_directory=task_directory,
        stage_result=stage_result,
        stage_document=stage_document,
        semantic_diagnoser=semantic_diagnoser,
    )


def _prepare_stage(
    *,
    repository_path: Path,
    task_directory: Path,
    state: AutonomousState,
) -> DevDocsSnapshot:
    """阶段开始前的准备：取文档快照并持久化。

    每个正常开发阶段开始前调用。
    """
    snapshot = take_dev_docs_snapshot(repository_path)
    save_stage_snapshot(snapshot, task_directory)
    return snapshot


# ══════════════════════════════════════════════════════════════════
# 单阶段执行
# ══════════════════════════════════════════════════════════════════


def _repository_latest_mtime(repository_path: Path) -> float:
    """Return latest modification time of meaningful project files."""
    latest = 0.0

    targets = [
        repository_path / "src",
        repository_path / "docs",
        repository_path / "scripts",
        repository_path / "package.json",
        repository_path / "pyproject.toml",
    ]

    for target in targets:
        if not target.exists():
            continue

        if target.is_file():
            latest = max(latest, target.stat().st_mtime)
            continue

        for path in target.rglob("*"):
            if path.is_file():
                latest = max(latest, path.stat().st_mtime)

    return latest


def _run_single_stage(
    *,
    state: AutonomousState,
    runtime: AutonomousInvocationContext,
    max_turns: int,
    prompt: str,
    resume_session_id: str | None = None,
    is_new_session: bool = False,
    call_kind: str = "development",
    require_stage_result_update: bool = True,
) -> tuple[
    AutonomousState,
    StageResult,
    StageResultDocument | None,
    BudgetedRunResult,
]:
    """兼容入口：委托 StageExecutionService 执行单次调用。"""

    def _development_completed(
        updated_state: AutonomousState,
    ) -> None:
        _record_external_stage_verification(
            task_directory=runtime.task_directory,
            repository_path=runtime.repository_path,
            plan_stage=_load_current_plan_stage(
                state=updated_state,
                repository_path=runtime.repository_path,
            ),
        )

    service = StageExecutionService(
        runtime=runtime,
        utc_now_iso=_utc_now_iso,
        seconds_since=_seconds_since,
        repository_latest_mtime=_repository_latest_mtime,
        development_completed=_development_completed,
    )

    return service.run(
        state=state,
        max_turns=max_turns,
        prompt=prompt,
        resume_session_id=resume_session_id,
        is_new_session=is_new_session,
        call_kind=call_kind,
        require_stage_result_update=require_stage_result_update,
    )


def _run_bootstrap_planning(
    *,
    state: AutonomousState,
    task_directory: Path,
    repository_path: Path,
    claude_executable: str,
    revision_feedback: str | None = None,
) -> AutonomousState:
    """Run one planning-only bootstrap round and publish the approval gate.

    On success the Controller (never the model) validates, normalizes and
    persists PLAN.json, stamps requirement provenance, applies the
    canonical no-execution admission, syncs the state and publishes the
    durable ``initial_plan_approval`` waiting state. The returned state is
    ``waiting_input`` — Development never starts here, not even under
    ``--continuous``.

    Any planning failure (context, invocation, protocol or repository
    side-effect) fails closed to ``blocked``.
    """

    runtime = AutonomousInvocationContext(
        task_directory=task_directory,
        repository_path=repository_path,
        claude_executable=claude_executable,
    )
    invocation = AutonomousInvocationService(
        runtime=runtime,
        utc_now_iso=_utc_now_iso,
        seconds_since=_seconds_since,
        repository_latest_mtime=_repository_latest_mtime,
    )
    service = BootstrapPlanningService(invocation=invocation)

    current_plan: AutonomousPlanDocument | None = None
    if revision_feedback is not None:
        try:
            current_plan = load_autonomous_plan(
                repository_path,
                expected_task_id=state.task_id,
            )
        except (
            FileNotFoundError,
            AutonomousPlanError,
        ) as exc:
            declare_terminal_producer(
                "cli._run_bootstrap_planning"
                "#previous_plan_unloadable"
            )
            state.status = "blocked"
            state.handoff_ready = False
            state.failure_kind = "plan_bootstrap_failed"
            state.last_stage_result = "plan_bootstrap_failed"
            state.last_plan_error = str(exc)
            state.last_error = (
                "Planning-only bootstrap cannot load the previous "
                f"PLAN for revision: {exc}"
            )
            save_autonomous_state(state, task_directory)
            return state

    try:
        result = service.run(
            state=state,
            revision_feedback=revision_feedback,
            current_plan=current_plan,
        )
    except BootstrapPlanningError as exc:
        declare_terminal_producer(
            "cli._run_bootstrap_planning#planning_failed"
        )
        state.status = "blocked"
        state.handoff_ready = False
        state.failure_kind = "plan_bootstrap_failed"
        state.last_stage_result = "plan_bootstrap_failed"
        state.last_plan_error = str(exc)
        state.last_error = f"Planning-only bootstrap failed: {exc}"
        save_autonomous_state(state, task_directory)
        return state

    plan = stamp_plan_requirement_provenance(
        result.plan,
        task_directory=task_directory,
    )
    save_autonomous_plan(repository_path, plan)

    # Initial PLAN acceptance: the whole model-authored decomposition
    # passes the canonical no-execution admission before it becomes
    # authoritative for execution.
    admission_failure = preflight_plan_verification_definitions(
        plan,
        repository_path=repository_path,
    )
    if admission_failure is not None:
        escalate_verification_definition_invalid(
            result.state,
            task_directory,
            failure=admission_failure,
            plan_revision=plan.revision,
            admission_scope="bootstrap_acceptance",
        )
        return result.state

    sync_plan_state_runtime(result.state, plan, repository_path)
    result.state.current_plan_stage_id = None
    result.state.current_plan_stage_title = None

    publish_initial_plan_approval(
        state=result.state,
        task_directory=task_directory,
        plan=plan,
        utc_now_iso=_utc_now_iso,
    )
    return result.state


# ══════════════════════════════════════════════════════════════════
# 异常收尾恢复（最多一次）
# ══════════════════════════════════════════════════════════════════


def _create_recovery_service(
    *,
    task_directory: Path,
    repository_path: Path,
    claude_executable: str,
) -> RecoveryService:
    """构造绑定到当前自主任务的 RecoveryService。"""
    runtime = AutonomousInvocationContext(
        task_directory=task_directory,
        repository_path=repository_path,
        claude_executable=claude_executable,
    )

    stage_execution = StageExecutionService(
        runtime=runtime,
        utc_now_iso=_utc_now_iso,
        seconds_since=_seconds_since,
        repository_latest_mtime=_repository_latest_mtime,
        development_completed=None,
    )

    def load_current_plan_stage(
        state: AutonomousState,
        target_repository: Path,
    ) -> AutonomousPlanStage | None:
        return _load_current_plan_stage(
            state=state,
            repository_path=target_repository,
        )

    def validate_stage_handoff_callback(
        target_repository: Path,
        target_task_directory: Path,
        stage_result: StageResult,
    ) -> tuple[
        StageResult,
        HandoffValidationResult | None,
    ]:
        return _validate_stage_handoff(
            repository_path=target_repository,
            task_directory=target_task_directory,
            stage_result=stage_result,
        )

    diagnoser = _create_verification_failure_diagnoser(runtime)

    def apply_plan_progress_callback(
        state: AutonomousState,
        target_repository: Path,
        target_task_directory: Path,
        stage_result: StageResult,
        stage_document: StageResultDocument | None,
    ) -> StageResult:
        return _apply_plan_progress(
            state=state,
            repository_path=target_repository,
            task_directory=target_task_directory,
            stage_result=stage_result,
            stage_document=stage_document,
            semantic_diagnoser=diagnoser.diagnose,
        )

    return RecoveryService(
        runtime=runtime,
        stage_execution=stage_execution,
        load_current_plan_stage=(load_current_plan_stage),
        validate_stage_handoff=(validate_stage_handoff_callback),
        format_validation_errors=(_format_validation_errors),
        apply_plan_progress=(apply_plan_progress_callback),
        finalizer_max_turns=_FINALIZER_MAX_TURNS,
        structured_finalizer=StructuredFinalizerService(
            runtime=runtime,
            stage_execution=stage_execution,
        ),
        utc_now_iso=_utc_now_iso,
    )


def _can_attempt_recovery(
    *,
    state: AutonomousState,
    stage_result: StageResult,
    allow_incomplete_result: bool = False,
    task_directory: Path | None = None,
) -> bool:
    """兼容入口：委托恢复资格策略判断。"""
    return can_attempt_recovery(
        state=state,
        stage_result=stage_result,
        allow_incomplete_result=(allow_incomplete_result),
        task_directory=task_directory,
    )


def _recover_stage_once(
    *,
    state: AutonomousState,
    task_directory: Path,
    repository_path: Path,
    claude_executable: str,
    max_turns: int,
) -> tuple[
    AutonomousState,
    StageResultDocument | None,
]:
    """兼容入口：委托 RecoveryService 执行恢复。"""
    service = _create_recovery_service(
        task_directory=task_directory,
        repository_path=repository_path,
        claude_executable=claude_executable,
    )
    return service.recover_stage_once(
        state=state,
        max_turns=max_turns,
    )


def _create_completion_audit_service(
    *,
    task_directory: Path,
    repository_path: Path,
    claude_executable: str,
) -> CompletionAuditService:
    """构造绑定到当前任务的 CompletionAuditService。"""
    runtime = AutonomousInvocationContext(
        task_directory=task_directory,
        repository_path=repository_path,
        claude_executable=claude_executable,
    )

    stage_execution = StageExecutionService(
        runtime=runtime,
        utc_now_iso=_utc_now_iso,
        seconds_since=_seconds_since,
        repository_latest_mtime=(_repository_latest_mtime),
        development_completed=None,
    )

    def validate_stage_handoff_callback(
        target_repository: Path,
        target_task_directory: Path,
        stage_result: StageResult,
    ) -> tuple[
        StageResult,
        HandoffValidationResult | None,
    ]:
        return _validate_stage_handoff(
            repository_path=target_repository,
            task_directory=target_task_directory,
            stage_result=stage_result,
        )

    def create_pending_callback(
        target_state: AutonomousState,
        target_task_directory: Path,
        target_human_wait_minutes: int,
        stage_document: StageResultDocument | None,
    ) -> bool:
        return _check_and_create_pending(
            state=target_state,
            task_directory=target_task_directory,
            human_wait_minutes=(target_human_wait_minutes),
            stage_document=stage_document,
        )

    return CompletionAuditService(
        runtime=runtime,
        stage_execution=stage_execution,
        validate_stage_handoff=(validate_stage_handoff_callback),
        format_validation_errors=(_format_validation_errors),
        create_pending=create_pending_callback,
        finalizer_max_turns=_FINALIZER_MAX_TURNS,
    )


def _create_task_audit_completion_runtime_service(
    *,
    task_directory: Path,
    repository_path: Path,
    claude_executable: str,
) -> TaskAuditCompletionRuntimeService:
    """Construct the vNext Task Audit completion runtime."""

    runtime = AutonomousInvocationContext(
        task_directory=task_directory,
        repository_path=repository_path,
        claude_executable=claude_executable,
    )

    invocation = AutonomousInvocationService(
        runtime=runtime,
        utc_now_iso=_utc_now_iso,
        seconds_since=_seconds_since,
        repository_latest_mtime=(
            _repository_latest_mtime
        ),
    )

    coordinator = TaskAuditCoordinator(
        runtime=runtime,
        phase_a=PhaseAPlanningService(
            invocation=invocation,
        ),
        phase_b=PhaseBOrchestrationService(
            auditor_turn_service=(
                PhaseBAuditorTurnService(
                    invocation=invocation,
                )
            ),
        ),
        final_verdict=(
            PhaseBFinalVerdictService(
                invocation=invocation,
            )
        ),
    )

    repair_runtime = RepairRuntimeService(
        orchestration=(
            RepairOrchestrationService(
                planning=(
                    RepairPlanningService(
                        invocation=invocation,
                    )
                ),
            )
        ),
    )

    return TaskAuditCompletionRuntimeService(
        coordinator=coordinator,
        repair_runtime=repair_runtime,
    )


def _run_completion_audit_once(
    *,
    state: AutonomousState,
    task_directory: Path,
    repository_path: Path,
    claude_executable: str,
    max_turns: int,
    human_wait_minutes: int,
) -> tuple[
    AutonomousState,
    StageResultDocument | None,
]:
    """Run vNext Task Audit or delegate explicitly to legacy completion."""

    # vNext Requirement source authority boundary: both entry paths
    # (explicit autonomous-resume and the continuous graph) reach Task
    # Audit / completion auditing through this single function. No Auditor
    # or Completion invocation may start while the authoritative
    # Requirement sources drifted from the active revision.
    audit_fail_closed = (
        enforce_requirement_source_authority(
            state,
            task_directory,
            repository_path=repository_path,
        )
    )
    if audit_fail_closed is not None:
        return audit_fail_closed, None

    task_audit = (
        _create_task_audit_completion_runtime_service(
            task_directory=task_directory,
            repository_path=repository_path,
            claude_executable=(
                claude_executable
            ),
        )
    )

    task_audit_result = (
        task_audit.run(
            state=state,
            model_max_turns=max_turns,
            phase_b_max_interactions=(
                _TASK_AUDIT_PHASE_B_MAX_INTERACTIONS
            ),
        )
    )

    if not task_audit_result.is_legacy:
        return (
            task_audit_result.state,
            None,
        )

    legacy = (
        _create_completion_audit_service(
            task_directory=task_directory,
            repository_path=repository_path,
            claude_executable=(
                claude_executable
            ),
        )
    )

    return legacy.run_once(
        state=(
            task_audit_result.state
        ),
        max_turns=max_turns,
        human_wait_minutes=(
            human_wait_minutes
        ),
    )


# ══════════════════════════════════════════════════════════════════
# 连续运行循环
# ══════════════════════════════════════════════════════════════════


def _create_stage_outcome_processor(
    *,
    task_directory: Path,
    repository_path: Path,
    claude_executable: str,
) -> StageOutcomeProcessor:
    """构造共享的 development 调用后处理器。"""
    runtime = AutonomousInvocationContext(
        task_directory=task_directory,
        repository_path=repository_path,
        claude_executable=claude_executable,
    )

    def validate_stage_handoff_callback(
        target_repository: Path,
        target_task_directory: Path,
        stage_result: StageResult,
    ) -> tuple[
        StageResult,
        HandoffValidationResult | None,
    ]:
        return _validate_stage_handoff(
            repository_path=target_repository,
            task_directory=target_task_directory,
            stage_result=stage_result,
        )

    diagnoser = _create_verification_failure_diagnoser(runtime)

    def apply_plan_progress_callback(
        target_state: AutonomousState,
        target_repository: Path,
        target_task_directory: Path,
        stage_result: StageResult,
        stage_document: StageResultDocument | None,
    ) -> StageResult:
        return _apply_plan_progress(
            state=target_state,
            repository_path=target_repository,
            task_directory=target_task_directory,
            stage_result=stage_result,
            stage_document=stage_document,
            semantic_diagnoser=diagnoser.diagnose,
        )

    def process_human_requests_callback(
        target_state: AutonomousState,
        target_task_directory: Path,
        target_repository: Path,
        target_human_wait_minutes: int,
        stage_document: StageResultDocument | None,
    ) -> str:
        return _process_post_stage_human_requests(
            state=target_state,
            task_directory=target_task_directory,
            repository_path=target_repository,
            human_wait_minutes=(target_human_wait_minutes),
            stage_document=stage_document,
        )

    def can_attempt_recovery_callback(
        target_state: AutonomousState,
        stage_result: StageResult,
        allow_incomplete_result: bool,
    ) -> bool:
        return _can_attempt_recovery(
            state=target_state,
            stage_result=stage_result,
            allow_incomplete_result=(allow_incomplete_result),
            task_directory=task_directory,
        )

    def recover_stage_once_callback(
        target_state: AutonomousState,
        target_max_turns: int,
    ) -> tuple[
        AutonomousState,
        StageResultDocument | None,
    ]:
        return _recover_stage_once(
            state=target_state,
            task_directory=task_directory,
            repository_path=repository_path,
            claude_executable=claude_executable,
            max_turns=target_max_turns,
        )

    def create_pending_callback(
        target_state: AutonomousState,
        target_task_directory: Path,
        target_human_wait_minutes: int,
        stage_document: StageResultDocument | None,
    ) -> bool:
        return _check_and_create_pending(
            state=target_state,
            task_directory=target_task_directory,
            human_wait_minutes=(target_human_wait_minutes),
            stage_document=stage_document,
        )

    return StageOutcomeProcessor(
        runtime=runtime,
        validate_stage_handoff=(validate_stage_handoff_callback),
        format_validation_errors=(_format_validation_errors),
        apply_plan_progress=(apply_plan_progress_callback),
        process_post_stage_human_requests=(process_human_requests_callback),
        can_attempt_recovery=(can_attempt_recovery_callback),
        recover_stage_once=(recover_stage_once_callback),
        create_pending=create_pending_callback,
    )


def _create_development_stage_service(
    *,
    task_directory: Path,
    repository_path: Path,
    claude_executable: str,
) -> DevelopmentStageService:
    """构造绑定到当前任务的 DevelopmentStageService。"""
    runtime = AutonomousInvocationContext(
        task_directory=task_directory,
        repository_path=repository_path,
        claude_executable=claude_executable,
    )

    def development_completed(
        updated_state: AutonomousState,
    ) -> None:
        _record_external_stage_verification(
            task_directory=task_directory,
            repository_path=repository_path,
            plan_stage=_load_current_plan_stage(
                state=updated_state,
                repository_path=repository_path,
            ),
        )

    stage_execution = StageExecutionService(
        runtime=runtime,
        utc_now_iso=_utc_now_iso,
        seconds_since=_seconds_since,
        repository_latest_mtime=(_repository_latest_mtime),
        development_completed=development_completed,
    )

    def prepare_next_plan_stage_callback(
        target_state: AutonomousState,
        target_repository: Path,
        target_task_directory: Path,
    ) -> AutonomousPlanStage | None:
        return _prepare_next_plan_stage(
            state=target_state,
            repository_path=target_repository,
            task_directory=target_task_directory,
        )

    def prepare_stage_callback(
        target_repository: Path,
        target_task_directory: Path,
        target_state: AutonomousState,
    ) -> None:
        _prepare_stage(
            repository_path=target_repository,
            task_directory=target_task_directory,
            state=target_state,
        )

    def build_retry_context_callback(
        *,
        state: AutonomousState,
        task_directory: Path,
        plan_stage: AutonomousPlanStage,
    ) -> str:
        return _build_retry_failure_context(
            state=state,
            task_directory=task_directory,
            expected_stage_id=plan_stage.stage_id,
            human_diagnosis=None,
            plan_stage=plan_stage,
            repository_path=repository_path,
        )

    return DevelopmentStageService(
        runtime=runtime,
        stage_execution=stage_execution,
        outcome_processor=(
            _create_stage_outcome_processor(
                task_directory=task_directory,
                repository_path=repository_path,
                claude_executable=claude_executable,
            )
        ),
        prepare_next_plan_stage=(prepare_next_plan_stage_callback),
        prepare_stage=prepare_stage_callback,
        build_retry_context=(build_retry_context_callback),
    )


def _run_development_stage_once(
    *,
    state: AutonomousState,
    stages_started: int,
    task_directory: Path,
    repository_path: Path,
    claude_executable: str,
    max_turns: int,
    human_wait_minutes: int,
) -> tuple[
    AutonomousState,
    int,
    AutonomousLoopDirective,
]:
    """兼容入口：委托 DevelopmentStageService 执行阶段。"""
    service = _create_development_stage_service(
        task_directory=task_directory,
        repository_path=repository_path,
        claude_executable=claude_executable,
    )

    return service.run_once(
        state=state,
        stages_started=stages_started,
        max_turns=max_turns,
        human_wait_minutes=human_wait_minutes,
    )


def _escalate_stage_split_failed(
    *,
    target: AutonomousState,
    source: AutonomousState,
    task_directory: Path,
    stage_id: str,
    attempts_used: int,
    max_attempts: int,
    detail: str,
) -> bool:
    """Fail closed to the existing HUMAN_REQUIRED(development_blocked)
    boundary when a bounded automatic structural split cannot be applied.

    Derives the escalation from ``source`` (which may carry fresh model
    invocation accounting) and mirrors every field onto the caller's live
    ``target`` state, then persists. Returns ``False`` so callers return it
    directly and break the lifecycle loop. The split NEVER writes a blocked
    state of its own and NEVER starts Development.
    """

    escalated = enter_human_required(
        source,
        reason="development_blocked",
        detail=detail,
    )
    escalated.failure_signal_provenance = FailureSignalProvenance(
        signal="development_blocked",
        producer_domain="plan_stage_split",
        cause="automatic_split_unavailable",
        stage_id=stage_id,
        attempts_used=attempts_used,
        max_attempts=max_attempts,
    )

    for field_name in AutonomousState.model_fields:
        setattr(
            target,
            field_name,
            getattr(escalated, field_name),
        )

    save_autonomous_state(
        target,
        task_directory,
    )

    return False


def _attempt_automatic_stage_split(
    *,
    state: AutonomousState,
    task_directory: Path,
    repository_path: Path,
    claude_executable: str,
) -> bool:
    """Bounded automatic structural split after repeated max-turn exhaustion.

    Runs ONLY after the single authorized context-enriched Development
    retry for the current logical stage has itself terminated with
    exactly ``max_turns`` and spent its bounded recovery. A fresh-session,
    read-only proposer produces a structured split candidate; the
    Controller stamps its identity/lineage and applies it through
    ``plan_stage_split.apply_structural_stage_split``, which re-proves
    eligibility from durable facts (verbatim source-coverage preservation,
    canonical admission of any focused commands, loop and lifetime bounds,
    capacity, approval re-stamp).

    The proposer has no Development authority: on ANY failure — an
    unloadable PLAN, a missing/non-in-progress source stage, a proposer
    invocation or protocol error, or a deterministically rejected proposal
    (semantic edit, stale lineage, split-loop bound) — the task escalates
    the existing HUMAN_REQUIRED(development_blocked) boundary instead of
    starting Development.

    Returns ``True`` when a split was applied (state already mirrors the
    approved-revision continuation shape) and the caller must continue the
    lifecycle loop; ``False`` after escalating.
    """

    stage_id = state.current_plan_stage_id

    try:
        plan = load_autonomous_plan(
            repository_path,
            expected_task_id=state.task_id,
        )
    except (FileNotFoundError, AutonomousPlanError) as exc:
        return _escalate_stage_split_failed(
            target=state,
            source=state,
            task_directory=task_directory,
            stage_id=stage_id or "stage-000",
            attempts_used=0,
            max_attempts=1,
            detail=(
                "Automatic structural split cannot load the "
                f"authoritative PLAN: {exc}"
            ),
        )

    if stage_id is None:
        return _escalate_stage_split_failed(
            target=state,
            source=state,
            task_directory=task_directory,
            stage_id="stage-000",
            attempts_used=0,
            max_attempts=1,
            detail=(
                "Automatic structural split requires a current "
                "in-progress PLAN stage"
            ),
        )

    try:
        source_stage = get_plan_stage(plan, stage_id)
    except AutonomousPlanError as exc:
        return _escalate_stage_split_failed(
            target=state,
            source=state,
            task_directory=task_directory,
            stage_id=stage_id,
            attempts_used=0,
            max_attempts=1,
            detail=(
                f"Automatic structural split cannot resolve source "
                f"stage {stage_id}: {exc}"
            ),
        )

    attempts_used = source_stage.attempts
    max_attempts = source_stage.max_attempts

    runtime = AutonomousInvocationContext(
        task_directory=task_directory,
        repository_path=repository_path,
        claude_executable=claude_executable,
    )
    invocation = AutonomousInvocationService(
        runtime=runtime,
        utc_now_iso=_utc_now_iso,
        seconds_since=_seconds_since,
        repository_latest_mtime=_repository_latest_mtime,
    )
    proposer = StageSplitProposerService(invocation=invocation)

    try:
        proposal_result = proposer.run(
            state=state,
            plan=plan,
            source_stage=source_stage,
        )
    except StageSplitProposerError as exc:
        return _escalate_stage_split_failed(
            target=state,
            source=state,
            task_directory=task_directory,
            stage_id=stage_id,
            attempts_used=attempts_used,
            max_attempts=max_attempts,
            detail=(
                f"Automatic structural split proposer failed for "
                f"{stage_id}: {exc}"
            ),
        )

    application = apply_structural_stage_split(
        state=proposal_result.state,
        repository_path=repository_path,
        task_directory=task_directory,
        proposal=proposal_result.proposal,
    )

    if application.action == "applied":
        # apply_structural_stage_split mutated proposal_result.state into
        # the approved-revision continuation shape and persisted it; mirror
        # it onto the caller's live state so the lifecycle loop continues
        # from the fresh slice-1 incarnation.
        for field_name in AutonomousState.model_fields:
            setattr(
                state,
                field_name,
                getattr(proposal_result.state, field_name),
            )
        return True

    return _escalate_stage_split_failed(
        target=state,
        source=proposal_result.state,
        task_directory=task_directory,
        stage_id=stage_id,
        attempts_used=attempts_used,
        max_attempts=max_attempts,
        detail=(
            f"Automatic structural split for {stage_id} was rejected by "
            "deterministic validation: "
            + "; ".join(application.reasons)
        ),
    )


def _continue_development_after_recovery_exhaustion(
    *,
    state: AutonomousState,
    task_directory: Path,
    repository_path: Path,
    claude_executable: str,
) -> bool:
    """Round 2 reroute: recovery exhaustion is not an operator boundary.

    Recovery exhaustion means the recovery strategy for the failed
    Development attempt is spent — not that the logical Stage exhausted
    its Development budget. When the Stage Attempt Controller's
    canonical predicate ``recovery_exhaustion_development_remaining``
    confirms a current in-progress logical Stage over a terminated
    recoverable Development attempt with remaining stage-local budget,
    this seam:

    - retires the exhausted recovery epoch (single canonical reset;
      the durable per-stage monotonic recovery history stays intact),
    - authorizes the next Development attempt through the EXISTING
      stage-attempt-budget authority (``stage_attempt_retry_pending``,
      committed and counted by ``commit_pending_stage_attempt`` at the
      next development commencement — never incremented here),

    so the SAME autonomous lifecycle invocation continues into attempt
    N+1 without a manual autonomous-resume. Every other shape — no
    current logical stage, non-retryable unavailable-recovery reason,
    a non-continuable macro state (blocked / human_required /
    waiting_input / completed), exhausted Development budget
    (HUMAN_REQUIRED development_blocked), requirement drift — keeps
    its existing boundary.

    Part D: the reroute authorizes exactly ONE context-enriched
    Development retry per logical stage, durably keyed by stage ID in
    ``context_enriched_retry_stage_id``. When recovery exhausts AGAIN on
    the SAME stage (the authorized retry itself terminated with exactly
    ``max_turns``), the lifecycle routes to the bounded automatic
    structural split path instead of a second reroute.

    Returns ``True`` when the reroute (or an applied split) was applied
    and the caller must continue the lifecycle loop.
    """

    # Only continuable macro states reroute. A recovery attempt that
    # ended ``blocked`` (nonrecoverable failure kind) or any other
    # terminal/operator state keeps its unconditional stop — the
    # reroute must never stamp a Development authorization onto a task
    # that routing would stop anyway.
    if state.status not in ("paused", "running"):
        return False

    if not recovery_exhaustion_development_remaining(
        state,
        repository_path,
        task_directory,
    ):
        return False

    current_stage_id = state.current_plan_stage_id

    # The single context-enriched retry for this logical stage was already
    # authorized (and has itself terminated and spent its recovery): route
    # to the bounded structural split path only for another exact max_turns.
    # Other terminated-attempt results retain the existing generic retry
    # path, bounded by the stage's hard Development-attempt budget; they
    # are not evidence that the stage is oversized.
    if (
        state.plan_required
        and current_stage_id is not None
        and state.context_enriched_retry_stage_id == current_stage_id
        and is_automatic_stage_split_trigger_result(
            state.last_stage_result
        )
    ):
        return _attempt_automatic_stage_split(
            state=state,
            task_directory=task_directory,
            repository_path=repository_path,
            claude_executable=claude_executable,
        )

    retire_exhausted_recovery_epoch(state)

    state.stage_attempt_retry_pending = True

    # Only exact max_turns starts the ONE context-enriched retry -> split
    # chain. Generic terminated failures still receive their historical
    # bounded retry, but can never stamp split eligibility.
    if (
        state.plan_required
        and current_stage_id is not None
        and is_automatic_stage_split_trigger_result(
            state.last_stage_result
        )
    ):
        state.context_enriched_retry_stage_id = current_stage_id

    save_autonomous_state(
        state,
        task_directory,
    )

    return True


def _resume_routes_attempt_commencement(
    *,
    state: AutonomousState,
    task_directory: Path,
    repository_path: Path,
    max_stages: int,
) -> bool:
    """Must this legacy resume route Development through the Controller?

    The legacy direct invocation below predates stage-local attempt
    accounting: for a persistent PLAN stage whose committed Development
    attempt already terminated (``max_turns`` family /
    ``structured_finalizer_invalid``), it would start attempt N+1
    WITHOUT committing it — live R2 lost exactly one Development
    attempt that way (stage-031 completed at the stale 1/3 because the
    completion path restored the pre-call plan snapshot of attempt 1).

    The Stage Attempt Controller, not this branch, owns attempt
    authorization. Delegate to the routing-driven lifecycle — the same
    delegation the exhausted budget already uses — exactly when the
    state still lacks a committed attempt for its next Development
    invocation (``uncommitted_development_continuation``) AND routing
    mechanically knows the continuation:

    - ``run_development_stage``: a pending ``stage_attempt_retry_pending``
      marker whose commencement seam commits the attempt durably
      before the model call;
    - ``run_recovery``: bounded recovery runs first, the
      recovery-exhaustion reroute authorizes the next attempt at
      exhaustion, and the exhausted Development budget escalates the
      existing HUMAN_REQUIRED(development_blocked) authority.

    Every other legacy shape keeps the historical direct invocation:
    crash replay of a still-in-flight committed attempt
    (``interrupted``), the committed-attempt crash window (retired
    recovery epoch with a cleared marker — replay continues the
    already-committed attempt without a second increment), routing
    boundaries the lifecycle would only stop on, blocked states, and
    no-PLAN tasks.
    """

    if state.status != "paused":
        return False

    if not uncommitted_development_continuation(
        state,
        repository_path,
        task_directory,
    ):
        return False

    return decide_autonomous_next_action(
        state,
        stages_started=0,
        max_stages=max_stages,
    ) in ("run_recovery", "run_development_stage")


def _run_recovery_once(
    *,
    state: AutonomousState,
    task_directory: Path,
    repository_path: Path,
    claude_executable: str,
    max_turns: int,
    human_wait_minutes: int,
) -> tuple[
    AutonomousState,
    AutonomousLoopDirective,
]:
    """Run one autonomous finalizer recovery attempt."""

    # vNext Requirement source authority boundary: recovery is a model
    # continuation seam of the continuous graph and must fail closed on
    # Requirement source drift like every other continuation path.
    recovery_fail_closed = (
        enforce_requirement_source_authority(
            state,
            task_directory,
            repository_path=repository_path,
        )
    )
    if recovery_fail_closed is not None:
        return recovery_fail_closed, "break"

    if not _can_attempt_recovery(
        state=state,
        stage_result=NO_MARKER_RESULT,
        allow_incomplete_result=True,
        task_directory=task_directory,
    ):
        # Recovery is unavailable, but a retryable Development failure
        # (max_turns family) whose stage-local attempt budget is also
        # exhausted must reach the existing terminal authority — the
        # Stage Attempt Controller owns whether another Development
        # execution may begin — instead of pausing silently.
        if enforce_exhausted_stage_attempt_boundary(
            state,
            repository_path,
            task_directory,
        ):
            return state, "break"

        # Recovery exhaustion alone is not an operator boundary: with
        # remaining canonical Development budget the SAME invocation
        # reroutes into the next authorized Development attempt
        # instead of returning to the operator for a manual resume.
        if _continue_development_after_recovery_exhaustion(
            state=state,
            task_directory=task_directory,
            repository_path=repository_path,
            claude_executable=claude_executable,
        ):
            return state, "continue"

        state.status = "paused"
        save_autonomous_state(
            state,
            task_directory,
        )
        return state, "break"

    state, recovery_document = _recover_stage_once(
        state=state,
        task_directory=task_directory,
        repository_path=repository_path,
        claude_executable=claude_executable,
        max_turns=max_turns,
    )

    # An exhausted stage-local Development budget escalates
    # HUMAN_REQUIRED(development_blocked) durably during failure
    # recording inside recovery. The recovery seam must preserve that
    # macro state instead of downgrading it to paused.
    if state.status == "human_required":
        return state, "break"

    if (
        state.handoff_ready
        and state.last_stage_result in ("stage_complete", "task_complete")
        and _check_and_create_pending(
            state=state,
            task_directory=task_directory,
            human_wait_minutes=human_wait_minutes,
            stage_document=recovery_document,
        )
    ):
        return state, "continue"

    if not state.handoff_ready:
        # A rejected structured-finalizer result — including a finalizer
        # call whose bounded inner StructuredOutput retries exhausted —
        # is a recoverable finalizer-protocol failure. While the bounded
        # recovery budget remains, the SAME invocation continues into
        # the next recovery attempt instead of returning to the
        # operator; the existing eligibility policy alone decides when
        # that budget is exhausted.
        if (
            state.last_stage_result
            == "structured_finalizer_invalid"
            and _can_attempt_recovery(
                state=state,
                stage_result=NO_MARKER_RESULT,
                allow_incomplete_result=True,
                task_directory=task_directory,
            )
        ):
            return state, "continue"

        # Once that budget IS exhausted, recovery exhaustion is still
        # not an operator boundary: with remaining canonical Development
        # budget the SAME invocation reroutes into the next authorized
        # Development attempt.
        if _continue_development_after_recovery_exhaustion(
            state=state,
            task_directory=task_directory,
            repository_path=repository_path,
            claude_executable=claude_executable,
        ):
            return state, "continue"

        state.status = "paused"
        save_autonomous_state(
            state,
            task_directory,
        )
        return state, "break"

    return state, "continue"


def _continuous_loop(
    *,
    state: AutonomousState,
    task_directory: Path,
    repository_path: Path,
    claude_executable: str,
    max_turns: int,
    max_stages: int,
    lock_fd: int,
    stages_started: int,
    human_wait_minutes: int = 15,
    wait_for_human_input: bool = True,
    development_max_turns: int | None = None,
) -> AutonomousState:
    """自治生命周期循环（Round 2 起，也是默认 resume/start 的续跑循环）。

    调用方已持有 lock_fd。整个循环期间持续持有锁。
    每个阶段结束后立即保存状态。

    循环由 deterministic 路由策略驱动（见 autonomous_lifecycle 与
    autonomous_routing）：只要下一个安全动作已被 Controller 机械可知
    （下一阶段 / Completion Audit / Repair 阶段 / 有预算的 recovery），
    就在同一 invocation 内继续；只有真正的 operator boundary 才停止
    （human input、硬预算、blocked、completed、no-progress guard）。

    Args:
        stages_started: 调用方已启动的正常开发阶段数（含首个阶段）。
                        循环在此基础上继续计数。
        human_wait_minutes: 等待人工决策的超时分钟数。
        wait_for_human_input: True 时未决人工输入按历史 --continuous
                        语义内联等待到 deadline 并采用 fallback；
                        False 时未决人工输入是 TRUE operator boundary，
                        立即停止并返回 operator。
    """
    action_handlers = create_autonomous_runtime_action_handlers(
        task_directory=task_directory,
        repository_path=repository_path,
        waiting_input_handler=handle_waiting_input,
        completion_audit_handler=(_run_completion_audit_once),
        development_stage_handler=(_run_development_stage_once),
        recovery_handler=_run_recovery_once,
        claude_executable=claude_executable,
        max_turns=max_turns,
        development_max_turns=development_max_turns,
        human_wait_minutes=human_wait_minutes,
        wait_for_human_input=(wait_for_human_input),
    )

    lifecycle_result = run_autonomous_lifecycle(
        state=state,
        task_directory=task_directory,
        stages_started=stages_started,
        max_stages=max_stages,
        action_handlers=action_handlers,
    )

    return lifecycle_result.state


# ══════════════════════════════════════════════════════════════════
# 命令实现
# ══════════════════════════════════════════════════════════════════


def _continue_autonomous_lifecycle(
    *,
    state: AutonomousState,
    task_directory: Path,
    repository_path: Path,
    claude_executable: str,
    max_turns: int,
    max_stages: int,
    lock_fd: int,
    stages_started: int,
    human_wait_minutes: int,
    wait_for_human_input: bool,
    development_max_turns: int | None = None,
) -> AutonomousState:
    """Round 2 lifecycle tail shared by autonomous-start / autonomous-resume.

    After the invocation's first durable action, deterministic continuation
    is no longer optional: as long as the Controller mechanically knows the
    next safe action (next stage, Completion Audit after plan exhaustion,
    committed repair stages, budgeted recovery), the same invocation keeps
    executing it. Only a TRUE operator boundary ends the process —
    terminal macro states return unchanged; everything else is drained by
    the routing-driven lifecycle loop (which itself stops on human input
    per ``wait_for_human_input``, hard budgets, blocked states, or the
    no-progress guard).

    A successful internal transition (``stage_complete``,
    ``plan_exhausted``) therefore never ends the top-level process by
    itself.
    """

    if state.status in ("completed", "blocked", "human_required"):
        return state

    return _continuous_loop(
        state=state,
        task_directory=task_directory,
        repository_path=repository_path,
        claude_executable=claude_executable,
        max_turns=max_turns,
        max_stages=max_stages,
        lock_fd=lock_fd,
        stages_started=stages_started,
        human_wait_minutes=human_wait_minutes,
        wait_for_human_input=(wait_for_human_input),
        development_max_turns=development_max_turns,
    )


def _run_autonomous_start(
    arguments: argparse.Namespace,
) -> int:
    task_id = str(arguments.task_id).strip()
    state_root = Path(arguments.state_root).expanduser().resolve()
    task_directory = _task_directory(state_root, task_id)

    # 检查是否已有自主状态
    existing = load_autonomous_state(task_directory)
    if existing is not None:
        raise ValueError("Autonomous task already exists; use the autonomous-resume command")

    repository_path = Path(arguments.repository).expanduser().resolve()
    base_commit = _validate_repository(repository_path, require_clean=True)

    # --description 与 --task-file 互斥
    description = arguments.description
    task_file = arguments.task_file

    if description is not None and task_file is not None:
        raise ValueError("Cannot specify both --description and --task-file")

    if description is not None:
        task_description = str(description).strip()
    elif task_file is not None:
        task_file_path = Path(task_file).expanduser().resolve()
        if not task_file_path.is_file():
            raise ValueError(f"Task file does not exist: {task_file_path}")
        task_description = task_file_path.read_text(encoding="utf-8").strip()
    else:
        raise ValueError("Must specify either --description or --task-file")

    if not task_description:
        raise ValueError("task description must not be blank")

    claude_executable = _resolve_claude_executable(arguments.claude_executable)
    max_turns = arguments.max_turns
    effort = _resolve_autonomous_effort(
        arguments.effort,
    )

    # Controller-owned 自治 repair 硬上限：仅在任务创建时写入并持久化。
    # autonomous-resume 没有对应参数，因此任何后续 CLI 调用都无法提升
    # 已有任务的 budget。
    try:
        max_audit_repair_rounds = validate_max_audit_repair_rounds(
            getattr(
                arguments,
                "max_audit_repair_rounds",
                DEFAULT_MAX_AUDIT_REPAIR_ROUNDS,
            ),
        )
    except RepairBudgetError as exc:
        raise ValueError(f"--max-audit-repair-rounds invalid: {exc}") from exc

    # --continuous 和 --max-stages
    continuous = getattr(arguments, "continuous", False)
    max_stages = getattr(arguments, "max_stages", 20)
    human_wait_minutes = getattr(
        arguments,
        "human_wait_minutes",
        15,
    )
    persistent_plan = getattr(arguments, "persistent_plan", False)

    # vNext authoritative-requirement start: one or more repository-relative
    # Requirement Markdown files explicitly supplied by the human operator.
    # This is the only production path that creates and activates a
    # Requirement Revision, and it mechanically implies a persistent PLAN.
    requirement_files: tuple[str, ...] = tuple(
        str(item).strip()
        for item in (getattr(arguments, "requirement_files", None) or [])
        if str(item).strip()
    )
    requirement_references: tuple[str, ...] = tuple(
        str(item).strip()
        for item in (getattr(arguments, "requirement_references", None) or [])
        if str(item).strip()
    )
    vnext_requirement_start = bool(requirement_files)
    if vnext_requirement_start:
        persistent_plan = True

    # Authoritative references are binding supporting specification for a
    # vNext Requirement Revision; they can never activate Requirement
    # authority on their own. Fail clearly before any Development.
    if requirement_references and not vnext_requirement_start:
        raise ValueError(
            "--requirement-reference requires at least one "
            "--requirement-file: authoritative references alone cannot "
            "activate vNext Requirement authority"
        )

    context_metrics_file: str | None = None
    if arguments.context_metrics_file is not None:
        context_metrics_file = str(
            Path(arguments.context_metrics_file).expanduser().resolve()
        )
    context_config = ContextGuardConfig(
        enabled=bool(arguments.context_guard),
        metrics_file=context_metrics_file,
        warning_bytes=arguments.context_warning_bytes,
        hard_limit_bytes=arguments.context_hard_limit_bytes,
        context_window_tokens=arguments.context_window_tokens,
        warning_tokens=arguments.context_warning_tokens,
        hard_limit_tokens=arguments.context_hard_limit_tokens,
        poll_seconds=arguments.context_poll_seconds,
    )

    # 创建目录和运行上下文
    task_directory.mkdir(parents=True, exist_ok=True)
    logs_directory = task_directory / "logs"
    logs_directory.mkdir(parents=True, exist_ok=True)

    # 获取任务锁
    lock_fd = acquire_autonomous_lock(task_directory)

    try:
        # vNext bootstrap must fail closed before Development: validate the
        # authoritative Requirement Contract, freeze an immutable revision
        # and explicitly activate it, bound to this task_directory. Any
        # failure stops the start before dev docs or a Claude invocation.
        if vnext_requirement_start:
            try:
                bootstrap_authoritative_requirement_revision(
                    repository_path=repository_path,
                    task_directory=task_directory,
                    requirement_paths=[
                        Path(item) for item in requirement_files
                    ],
                    reference_paths=[
                        Path(item) for item in requirement_references
                    ],
                )
            except RequirementBootstrapError as exc:
                raise ValueError(
                    "vNext authoritative-requirement bootstrap failed: "
                    f"{exc}"
                ) from exc

        # 创建开发文档：任一已存在时启动失败
        if persistent_plan and autonomous_plan_path(repository_path).exists():
            raise FileExistsError(
                f"PLAN.json already exists: {autonomous_plan_path(repository_path)}"
            )

        create_all_dev_docs(
            repository_path,
            task_description=task_description,
            repository_path_str=str(repository_path),
            base_commit=base_commit,
        )

        # 保存初始状态
        initial_state = AutonomousState(
            task_id=task_id,
            repository_path=str(repository_path),
            task_description=task_description,
            base_commit=base_commit,
            max_turns=max_turns,
            effort=effort,
            continuous_run=continuous,
            stage_count=0,
            max_audit_repair_rounds=(
                max_audit_repair_rounds
            ),
            plan_required=persistent_plan,
            plan_path=(str(autonomous_plan_path(repository_path)) if persistent_plan else None),
            # Planning-only bootstrap lifecycle: no stage exists until an
            # explicit human approval freezes the PLAN and a later resume
            # begins stage-001. Development is gated on approval.
            current_plan_stage_id=None,
            current_plan_stage_title=None,
            initial_plan_approval_required=persistent_plan,
            context_guard_enabled=context_config.enabled,
            context_metrics_file=context_config.metrics_file,
            context_warning_bytes=context_config.warning_bytes,
            context_hard_limit_bytes=context_config.hard_limit_bytes,
            context_window_tokens=context_config.context_window_tokens,
            context_warning_tokens=context_config.warning_tokens,
            context_hard_limit_tokens=context_config.hard_limit_tokens,
            context_poll_seconds=context_config.poll_seconds,
        )
        save_autonomous_state(initial_state, task_directory)

        # vNext Requirement source authority boundary: the bootstrap just
        # froze and activated the revision, so this check mechanically
        # passes for a clean start; it still guards the seam uniformly and
        # fails closed against any concurrent/external source mutation
        # before the first Development invocation.
        start_fail_closed = (
            enforce_requirement_source_authority(
                initial_state,
                task_directory,
                repository_path=repository_path,
            )
        )
        if start_fail_closed is not None:
            _print_autonomous_outcome(
                start_fail_closed,
                json_output=arguments.json_output,
                task_directory=task_directory,
            )
            return _autonomous_exit_code(start_fail_closed)

        # 首个阶段开始：取快照并持久化
        _prepare_stage(
            repository_path=repository_path,
            task_directory=task_directory,
            state=initial_state,
        )

        if persistent_plan:
            # Planning-only bootstrap lifecycle (Part A): ONE read-only
            # planning invocation proposes the PLAN; the Controller
            # validates and persists it; the task then stops in the
            # durable initial_plan_approval gate. Development NEVER
            # starts here — even with --continuous — until an explicit
            # human approval and a later explicit resume.
            state = _run_bootstrap_planning(
                state=initial_state,
                task_directory=task_directory,
                repository_path=repository_path,
                claude_executable=claude_executable,
            )
            _print_autonomous_outcome(
                state,
                json_output=arguments.json_output,
                task_directory=task_directory,
            )
            return _autonomous_exit_code(state)

        # 构建初始 prompt
        prompt = _autonomous_start_prompt(
            task_description,
            repository_path,
            task_id=task_id,
            persistent_plan=persistent_plan,
        )

        # 执行第一个阶段
        state, stage_result, stage_document, outcome = _run_single_stage(
            state=initial_state,
            runtime=AutonomousInvocationContext(
                task_directory=task_directory,
                repository_path=repository_path,
                claude_executable=claude_executable,
            ),
            max_turns=max_turns,
            prompt=prompt,
            is_new_session=True,
        )

        # 交接验证：有标记时必须验证
        outcome_processor = _create_stage_outcome_processor(
            task_directory=task_directory,
            repository_path=repository_path,
            claude_executable=claude_executable,
        )

        processed = outcome_processor.process(
            state=state,
            stage_result=stage_result,
            stage_document=stage_document,
            max_turns=max_turns,
            human_wait_minutes=human_wait_minutes,
            # Round 2: bounded finalizer recovery of incomplete results is
            # deterministic continuation policy, not a --continuous
            # extra. The stage-local recovery budget still bounds it.
            allow_incomplete_result=True,
        )
        state = processed.state

        if processed.action == "human_required":
            # HUMAN_REQUIRED（含 Requirement source drift）：不得进入
            # continuous loop，直接以结构化升级状态结束本次启动。
            _print_autonomous_outcome(
                state,
                json_output=arguments.json_output,
                task_directory=task_directory,
            )
            return _autonomous_exit_code(state)

        if processed.action == "blocked":
            _print_autonomous_outcome(
                state,
                json_output=arguments.json_output,
                task_directory=task_directory,
            )
            return _autonomous_exit_code(state)

        # Round 2 lifecycle contract: 继续跑完所有 deterministic 阶段边界
        # 直到真正的 operator boundary。未决人工输入在非
        # wait_for_human_input 模式下由 lifecycle 循环立即停下并交还
        # operator；wait_for_human_input 模式沿历史 --continuous 语义
        # 内联等待。
        state = _continue_autonomous_lifecycle(
            state=state,
            task_directory=task_directory,
            repository_path=repository_path,
            claude_executable=claude_executable,
            max_turns=max_turns,
            max_stages=max_stages,
            lock_fd=lock_fd,
            stages_started=1,
            human_wait_minutes=human_wait_minutes,
            wait_for_human_input=continuous,
        )

        _print_autonomous_outcome(
            state,
            json_output=arguments.json_output,
            task_directory=task_directory,
        )

        return _autonomous_exit_code(state)
    finally:
        release_autonomous_lock(lock_fd)



def _validate_plan_state_progress_consistency(
    *,
    state: AutonomousState,
    repository_path: Path,
) -> None:
    """Reject persistent-plan resume when state and PLAN progress disagree.

    ``autonomous-state.json`` and ``PLAN.json`` intentionally mirror concise
    progress. Resume must never silently choose one as authoritative when they
    disagree, because synchronizing from a reset PLAN can restart an old task
    from stage-001.
    """

    if not state.plan_required:
        return

    plan_path = autonomous_plan_path(repository_path)

    # PLAN.json is legitimately absent during the initial bootstrap attempt.
    # Preserve that existing recovery behavior.
    if not plan_path.is_file():
        return

    plan = load_autonomous_plan(
        repository_path,
        expected_task_id=state.task_id,
    )
    plan_stage_count = len(plan.stages)
    plan_completed = completed_plan_stage_count(plan)

    if (
        state.plan_stage_count == plan_stage_count
        and state.completed_plan_stages == plan_completed
    ):
        return

    raise ValueError(
        "PLAN/state progress mismatch: "
        f"state completed={state.completed_plan_stages}/"
        f"{state.plan_stage_count}; "
        f"PLAN completed={plan_completed}/{plan_stage_count}. "
        "Refusing autonomous-resume before state synchronization "
        "or Claude invocation."
    )


def _should_resume_interrupted_plan_session(
    state: AutonomousState,
) -> bool:
    """Return whether the same interrupted PLAN session should be resumed.

    A progress/execution timeout remains a real failure and the Claude process
    stays terminated. This only decides whether a later autonomous-resume
    should start a new process with ``--resume`` so the unfinished stage can
    reuse its conversation context.

    Each PLAN stage gets at most one such timeout-session recovery.  The
    historical ``idle_timeout`` stays readable for backward compatibility.
    """

    current_stage_number = state.stage_count + 1

    return (
        state.status == "blocked"
        and state.failure_kind in {
            "idle_timeout",
            "model_progress_timeout",
            "tool_execution_timeout",
            "timeout",
        }
        and (
            effective_resume_session_id(state)
            is not None
        )
        and (
            state.interrupted_resume_attempted_stage
            != current_stage_number
        )
    )


def _run_autonomous_resume(
    arguments: argparse.Namespace,
) -> int:
    task_id = str(arguments.task_id).strip()
    state_root = Path(arguments.state_root).expanduser().resolve()
    task_directory = _task_directory(state_root, task_id)

    existing = load_autonomous_state(task_directory)
    if existing is None:
        raise ValueError(f"Autonomous task does not exist: {task_id}")

    # A3 backend resume guard (ADR-0001 §2.6): an incompatible
    # persisted backend identity fails closed before any state write,
    # lock mutation, or invocation — the state file stays byte-identical.
    ensure_backend_resume_compatibility(
        backend_id=existing.backend_id,
        backend_contract_version=(
            existing.backend_contract_version
        ),
    )

    # HUMAN_REQUIRED fail closed：autonomous-resume 不得自动继续
    # Development / Audit / Repair。当前版本不提供“解决
    # HUMAN_REQUIRED”的自动恢复协议；需要显式的人工动作。
    #
    # 退出码必须与 continuous graph 的 stop 语义一致：human_required 使用
    # 独立退出码 3（docs/task-audit-runtime-foundation.md Part VIII），区别
    # 于 blocked=2 与 waiting_input=1。这里不得抛普通 ValueError（会被
    # main() 归一成 2），否则入口不同导致同一 durable 状态呈现不同的
    # fail-closed 语义。
    if existing.status == "human_required":
        _print_autonomous_outcome(
            existing,
            json_output=arguments.json_output,
            task_directory=task_directory,
        )
        print(
            "long-agent: Cannot resume task in status 'human_required': the "
            "autonomous loop has escalated to HUMAN_REQUIRED with "
            "reason '"
            + str(existing.human_required_reason or "unknown")
            + "'. Autonomous continuation is not permitted; explicit "
            "human action is required (no automatic recovery protocol "
            "exists in this version).",
            file=sys.stderr,
        )
        return _autonomous_exit_code(existing)

    if existing.status not in ("paused", "running", "blocked", "waiting_input"):
        raise ValueError(
            f"Cannot resume task in status '{existing.status}'; "
            "only paused, blocked, waiting_input, or (stale) running "
            "tasks can be resumed"
        )

    # 对 running 状态：尝试获取锁以判断是否为残留
    if existing.status == "running":
        try:
            lock_fd = acquire_autonomous_lock(task_directory)
        except AutonomousLockAcquireError:
            raise ValueError(
                "Task is currently running in another process; cannot resume while it is active"
            ) from None
    else:
        lock_fd = acquire_autonomous_lock(task_directory)

    try:
        if existing.status == "running":
            if _pid_is_alive(existing.active_call_pid):
                raise ValueError(
                    "Task state lock is free, but the recorded Claude process "
                    f"is still alive (PID {existing.active_call_pid}); stop that "
                    "process before resuming"
                )

            # 锁可获取且记录的进程已不存在：清理残留运行标志。
            existing.active_call = False
            existing.active_call_pid = None
            existing.active_call_kind = None
            existing.active_context_guard_level = None
            existing.active_resume_session_id = None
            existing.active_claude_executable = None
            existing.orchestrator_pid = None
            existing.status = "paused"
            save_autonomous_state(existing, task_directory)

        repository_path = Path(existing.repository_path).expanduser().resolve()
        _validate_repository(repository_path, require_clean=False)

        # vNext Requirement source authority boundary: every explicit
        # autonomous-resume is a Controller continuation. Before ANY
        # waiting-input resolution, completion audit, recovery, repair
        # continuation, or Development stage, the authoritative Requirement
        # sources must still exactly match the explicitly active revision.
        # Drift fails closed as durable HUMAN_REQUIRED
        # (requirement_revision_required); a malformed active pointer /
        # broken revision keeps the Phase 1 blocked semantics. Legacy tasks
        # (no active revision) pass mechanically.
        resume_fail_closed = (
            enforce_requirement_source_authority(
                existing,
                task_directory,
                repository_path=repository_path,
            )
        )
        if resume_fail_closed is not None:
            _print_autonomous_outcome(
                resume_fail_closed,
                json_output=arguments.json_output,
                task_directory=task_directory,
            )
            return _autonomous_exit_code(resume_fail_closed)

        # A residual plan_revision human-resolution.json is a durable
        # transaction intent. Route it back through waiting_input before
        # any completion audit, recovery, or development-stage decision.
        prepared_state = prepare_plan_revision_recovery_state(
            state=existing,
            task_directory=task_directory,
        )
        prepared_state = prepare_initial_approval_recovery_state(
            state=prepared_state,
            task_directory=task_directory,
        )
        if prepared_state != existing:
            existing = prepared_state
            save_autonomous_state(
                existing,
                task_directory,
            )

        # An interrupted PLAN revision is a durable transaction. During that
        # narrow recovery window, state may still mirror the pre-revision PLAN
        # while PLAN.json already contains the proposed structure. Let the
        # revision resolver finish first; every ordinary resume is checked now.
        resolving_plan_revision = (
            existing.status == "waiting_input"
            and existing.pending_input_type == "plan_revision"
        )
        if not resolving_plan_revision:
            _validate_plan_state_progress_consistency(
                state=existing,
                repository_path=repository_path,
            )

        claude_executable = _resolve_claude_executable(arguments.claude_executable)
        max_turns = (
            existing.max_turns
            if arguments.max_turns is None
            else arguments.max_turns
        )
        existing.max_turns = max_turns

        # Unified PLAN-level Development fuse (Part C): when the
        # persistent PLAN carries the human-approved execution_policy,
        # its development_max_turns governs every normal Development
        # invocation and same-stage retry. Legacy archives without the
        # field keep their persisted state.max_turns fuse. An explicit
        # --max-turns stays the narrow operator override path — it is
        # explicit, so an ordinary resume never silently replaces the
        # approved policy. Planning, Finalizer and Audit calls keep
        # their own Controller-owned budgets and never read this value.
        development_max_turns = max_turns
        if arguments.max_turns is None and existing.plan_required:
            try:
                _policy_plan = load_autonomous_plan(
                    repository_path,
                    expected_task_id=existing.task_id,
                )
            except (FileNotFoundError, AutonomousPlanError):
                _policy_plan = None
            if (
                _policy_plan is not None
                and _policy_plan.execution_policy is not None
            ):
                development_max_turns = (
                    _policy_plan
                    .execution_policy
                    .development_max_turns
                )

        effort = _resolve_autonomous_effort(
            arguments.effort,
            existing.effort,
        )
        existing.effort = effort

        # --continuous 和 --max-stages
        continuous = getattr(arguments, "continuous", False)
        max_stages = getattr(arguments, "max_stages", 20)
        human_wait_minutes = getattr(arguments, "human_wait_minutes", 15)
        human_diagnosis = _normalize_human_diagnosis(
            getattr(arguments, "human_diagnosis", None)
        )
        reverify_current_stage = bool(
            getattr(arguments, "reverify_current_stage", False)
        )

        retrying_failed_stage = (
            existing.plan_required
            and existing.last_stage_result
            in _VERIFICATION_RETRY_RESULTS
        )

        if (
            human_diagnosis is not None
            and not retrying_failed_stage
            and not reverify_current_stage
        ):
            raise ValueError(
                "--human-diagnosis is only valid when retrying "
                "a failed current PLAN stage"
            )

        context_enabled = existing.context_guard_enabled
        if arguments.context_guard is not None:
            context_enabled = bool(arguments.context_guard)

        # No metrics file means the provider-agnostic usage-based source;
        # the shim default is no longer silently substituted (3.6 ruling).
        metrics_file = existing.context_metrics_file
        if arguments.context_metrics_file is not None:
            metrics_file = str(Path(arguments.context_metrics_file).expanduser().resolve())

        context_config = ContextGuardConfig(
            enabled=context_enabled,
            metrics_file=metrics_file,
            warning_bytes=(
                arguments.context_warning_bytes
                if arguments.context_warning_bytes is not None
                else existing.context_warning_bytes
            ),
            hard_limit_bytes=(
                arguments.context_hard_limit_bytes
                if arguments.context_hard_limit_bytes is not None
                else existing.context_hard_limit_bytes
            ),
            context_window_tokens=(
                arguments.context_window_tokens
                if arguments.context_window_tokens is not None
                else existing.context_window_tokens
            ),
            warning_tokens=(
                arguments.context_warning_tokens
                if arguments.context_warning_tokens is not None
                else existing.context_warning_tokens
            ),
            hard_limit_tokens=(
                arguments.context_hard_limit_tokens
                if arguments.context_hard_limit_tokens is not None
                else existing.context_hard_limit_tokens
            ),
            poll_seconds=(
                arguments.context_poll_seconds
                if arguments.context_poll_seconds is not None
                else existing.context_poll_seconds
            ),
        )
        existing.context_guard_enabled = context_config.enabled
        existing.context_metrics_file = context_config.metrics_file
        existing.context_warning_bytes = context_config.warning_bytes
        existing.context_hard_limit_bytes = context_config.hard_limit_bytes
        existing.context_window_tokens = context_config.context_window_tokens
        existing.context_warning_tokens = context_config.warning_tokens
        existing.context_hard_limit_tokens = context_config.hard_limit_tokens
        existing.context_poll_seconds = context_config.poll_seconds
        save_autonomous_state(existing, task_directory)

        # Explicit human/out-of-band repair path:
        # verifier -> structured finalizer -> PLAN progress.
        # No Development Claude call is performed.
        if reverify_current_stage:
            if existing.status == "waiting_input":
                raise ValueError(
                    "--reverify-current-stage cannot run while "
                    "human input is pending"
                )

            state, reverify_document = (
                _run_reverify_current_stage_once(
                    state=existing,
                    task_directory=task_directory,
                    repository_path=repository_path,
                    claude_executable=claude_executable,
                    max_turns=max_turns,
                    human_diagnosis=human_diagnosis,
                )
            )

            if (
                state.handoff_ready
                and state.last_stage_result
                in ("stage_complete", "task_complete")
            ):
                _check_and_create_pending(
                    state=state,
                    task_directory=task_directory,
                    human_wait_minutes=human_wait_minutes,
                    stage_document=reverify_document,
                )

            _print_autonomous_outcome(
                state,
                json_output=arguments.json_output,
                task_directory=task_directory,
            )
            return _autonomous_exit_code(state)

        # ── Requirement Verification waiting（专用 HVRQ 语义）──
        # 合法的 requirement_verification waiting 绝不能进入 generic
        # handle_waiting_input：后者只认识 pending-human-input.json，会把
        # 合法 HVRQ 等待判成 corrupted/blocked，或误用无关的 Development
        # 人工回答。这里复用与 continuous graph 完全相同的统一 Controller
        # transition：
        #   waiting  -> 保持合法等待（不 blocked、不 corrupted、不伪造回答）
        #   blocked  -> 结构化失败（缺少 audit cycle / response 应用失败）
        #   resolved -> Human Evidence 已应用、Requirement State 已更新，
        #               状态转入 plan_exhausted，随后走 completion audit
        #               re-audit（与 continuous 路径等价）。
        if (
            existing.status == "waiting_input"
            and existing.pending_input_type == "requirement_verification"
        ):
            verification_resolution = (
                resolve_requirement_verification_waiting(
                    existing,
                    task_directory=task_directory,
                    waiting_handler=(
                        handle_human_verification_waiting_input
                    ),
                )
            )

            if verification_resolution.action == "waiting":
                # 尚未提交 autonomous-verify response：保持合法等待。
                _print_autonomous_outcome(
                    verification_resolution.state,
                    json_output=arguments.json_output,
                    task_directory=task_directory,
                )
                return _autonomous_exit_code(
                    verification_resolution.state
                )

            existing = verification_resolution.state

            if verification_resolution.action == "blocked":
                _print_autonomous_outcome(
                    existing,
                    json_output=arguments.json_output,
                    task_directory=task_directory,
                )
                return _autonomous_exit_code(existing)

            # resolved：state 已持久化为 paused + plan_exhausted。
            # 不返回：继续向下进入 completion audit seam 进行 re-audit，
            # 与 continuous graph 的 continue -> run_completion_audit 等价。

        # ── 先处理 waiting_input ──
        if existing.status == "waiting_input":
            result = handle_waiting_input(
                task_directory=task_directory,
                repository_path=repository_path,
                continuous=continuous,
            )

            if result.is_corrupted:
                # 无 pending 且无 resolution → 状态损坏
                declare_terminal_producer(
                    "cli._run_autonomous_resume"
                    "#waiting_input_corrupted"
                )
                existing.status = "blocked"
                existing.last_error = (
                    "waiting_input state corrupted: no pending and no resolution found"
                )
                save_autonomous_state(existing, task_directory)
                _print_autonomous_outcome(
                    existing,
                    json_output=arguments.json_output,
                    task_directory=task_directory,
                )
                return _autonomous_exit_code(existing)

            if result.should_return:
                # 非 continuous 模式，deadline 未到期且无回答
                # 保持 waiting_input，不调用 Claude
                _print_autonomous_outcome(
                    existing,
                    json_output=arguments.json_output,
                    task_directory=task_directory,
                )
                return _autonomous_exit_code(existing)

            if result.should_continue:
                # 决策已解决
                # 不增加 segment_count 或 stage_count
                resume_completion_audit = (
                    existing.last_stage_result == "completion_audit_pending_input"
                )
                resolution = result.resolution
                if resolution is None:
                    raise RuntimeError("Waiting-input continuation requires a resolution.")
                if resolution.input_type == "plan_revision":
                    existing.last_decision_source = resolution.source

                    plan_resolution = apply_plan_revision_resolution(
                        state=existing,
                        task_directory=task_directory,
                        repository_path=repository_path,
                        resolution=resolution,
                    )

                    if plan_resolution.action == "blocked":
                        _print_autonomous_outcome(
                            existing,
                            json_output=arguments.json_output,
                            task_directory=task_directory,
                        )
                        return _autonomous_exit_code(existing)

                    # PLAN 审批不恢复旧 Claude session。
                    clear_durable_session_identity(existing)
                    existing.current_stage_session_id = None
                    save_autonomous_state(existing, task_directory)

                    # The approved/rejected revision must leave PLAN and
                    # state synchronized before any new Claude stage starts.
                    _validate_plan_state_progress_consistency(
                        state=existing,
                        repository_path=repository_path,
                    )

                    # Round 2 lifecycle contract: an applied PLAN revision
                    # is a resolved operator decision, not a stopping
                    # point. Continue deterministic execution (the loop
                    # stops by itself at the next true boundary).
                    state = _continue_autonomous_lifecycle(
                        state=existing,
                        task_directory=task_directory,
                        repository_path=repository_path,
                        claude_executable=claude_executable,
                        max_turns=max_turns,
                        development_max_turns=development_max_turns,
                        max_stages=max_stages,
                        lock_fd=lock_fd,
                        # 决策解决不消耗阶段额度
                        stages_started=0,
                        human_wait_minutes=human_wait_minutes,
                        wait_for_human_input=continuous,
                    )
                    _print_autonomous_outcome(
                        state,
                        json_output=arguments.json_output,
                        task_directory=task_directory,
                    )
                    return _autonomous_exit_code(state)

                if resolution.input_type == "initial_plan_approval":
                    existing.last_decision_source = resolution.source

                    approval_resolution = (
                        apply_initial_plan_approval_resolution(
                            state=existing,
                            task_directory=task_directory,
                            repository_path=repository_path,
                            resolution=resolution,
                        )
                    )

                    if approval_resolution.action == "blocked":
                        _print_autonomous_outcome(
                            existing,
                            json_output=arguments.json_output,
                            task_directory=task_directory,
                        )
                        return _autonomous_exit_code(existing)

                    if (
                        approval_resolution.action
                        == "revision_requested"
                    ):
                        # Revision feedback re-enters the SAME
                        # planning-only gate: one fresh read-only
                        # planning invocation, Controller persists
                        # revision N+1, gate republished. Development
                        # never starts from a revision decision.
                        state = _run_bootstrap_planning(
                            state=existing,
                            task_directory=task_directory,
                            repository_path=repository_path,
                            claude_executable=claude_executable,
                            revision_feedback=(
                                approval_resolution.revision_feedback
                            ),
                        )
                        _print_autonomous_outcome(
                            state,
                            json_output=arguments.json_output,
                            task_directory=task_directory,
                        )
                        return _autonomous_exit_code(state)

                    # Approved: the frozen PLAN identity is recorded on
                    # the state. Approval only records/freezes — it
                    # NEVER invokes Development. stage-001 begins on a
                    # later explicit resume.
                    _print_autonomous_outcome(
                        existing,
                        json_output=arguments.json_output,
                        task_directory=task_directory,
                    )
                    return _autonomous_exit_code(existing)

                existing.last_decision_source = resolution.source
                existing.status = "paused"

                # 决策解决后启动全新 session 继续（Round 2 起
                # 非 --continuous 的 resume 同样继续，而不是把
                # stage_complete 交还给 operator 再 resume 一次）。
                if resume_completion_audit:
                    existing.handoff_ready = False
                    existing.last_stage_result = "plan_exhausted"
                else:
                    # 重置 handoff 状态以启动新阶段
                    existing.handoff_ready = True
                    existing.last_stage_result = "stage_complete"
                # resume_session_id=None（两个会话身份一并清空）
                clear_durable_session_identity(existing)
                # session_generation 不在此处增加；
                # 只有真正调用新 session 返回新 session_id 时
                # 由 update_state_after_stage 统一增加。
                save_autonomous_state(existing, task_directory)

                # 进入 lifecycle 循环（stages_started=0 因为
                # 决策解决不消耗阶段额度）
                state = _continue_autonomous_lifecycle(
                    state=existing,
                    task_directory=task_directory,
                    repository_path=repository_path,
                    claude_executable=claude_executable,
                    max_turns=max_turns,
                    development_max_turns=development_max_turns,
                    max_stages=max_stages,
                    lock_fd=lock_fd,
                    stages_started=0,
                    human_wait_minutes=human_wait_minutes,
                    wait_for_human_input=continuous,
                )
                _print_autonomous_outcome(
                    state,
                    json_output=arguments.json_output,
                    task_directory=task_directory,
                )
                return _autonomous_exit_code(state)

            # 不应到达此处
            _print_autonomous_outcome(
                existing,
                json_output=arguments.json_output,
                task_directory=task_directory,
            )
            return _autonomous_exit_code(existing)

        # ── 所有计划阶段已完成：运行独立完成审计 ──
        if existing.plan_required and existing.last_stage_result == "plan_exhausted":
            if continuous:
                existing.continuous_run = True
            state, _audit_document = _run_completion_audit_once(
                state=existing,
                task_directory=task_directory,
                repository_path=repository_path,
                claude_executable=claude_executable,
                max_turns=max_turns,
                human_wait_minutes=human_wait_minutes,
            )
            # Completion Authority / Requirement Verification waiting /
            # HUMAN_REQUIRED 的权威结果必须在这里 durable 持久化，语义与
            # continuous graph 的 run_completion_audit 节点完全一致。缺少
            # 这一步时，non-continuous 入口只返回结果但不保存 state：
            # complete 会在下一次 resume 丢失，requirement_verification
            # waiting 会退回 plan_exhausted 并重复 bootstrap audit cycle。
            # repair 结果已由 route_committed_repair_plan 持久化，
            # HUMAN_REQUIRED 已由 escalate_to_human_required 持久化；此调用
            # 对它们是幂等的。
            persist_authoritative_completion_state(
                state,
                task_directory,
            )
            # Round 2 lifecycle contract: 审计结果能否继续由与 continuous
            # graph run_completion_audit 节点完全相同的共享 Controller
            # 谓词决定（completion_audit_permits_continuation）：
            # - Requirement Verification waiting -> lifecycle 循环内解决；
            # - 已提交的 repair PLAN（paused+handoff_ready+stage_complete）
            #   -> 直接继续执行 repair 阶段，不再需要 operator 再 resume；
            # - legacy/inconclusive 审计（plan_exhausted、无下一动作）
            #   -> 停止交还 operator（保持既有语义）。
            if completion_audit_permits_continuation(state):
                state = _continue_autonomous_lifecycle(
                    state=state,
                    task_directory=task_directory,
                    repository_path=repository_path,
                    claude_executable=claude_executable,
                    max_turns=max_turns,
                    development_max_turns=development_max_turns,
                    max_stages=max_stages,
                    lock_fd=lock_fd,
                    # 审计不消耗阶段额度
                    stages_started=0,
                    human_wait_minutes=human_wait_minutes,
                    wait_for_human_input=continuous,
                )
            _print_autonomous_outcome(
                state,
                json_output=arguments.json_output,
                task_directory=task_directory,
            )
            return _autonomous_exit_code(state)

        # ── 非 waiting_input：正常 resume 流程 ──
        # 判断是否需要恢复原 session（规范 resume 身份：opaque ref
        # 优先，legacy Claude 字段仅作旧档案回退）
        resume_session_id = effective_resume_session_id(existing)

        # blocked 且无可恢复 session 时：创建新 session
        if (
            existing.status == "blocked"
            and resume_session_id is None
        ):
            resume_session_id = None

        # 构建 resume prompt。
        #
        # 正常阶段完成后进入下一 PLAN stage；外部验证未通过后的
        # 人工 resume 则重新开始同一 pending stage。两种情况都必须：
        # - 重新选择并持久化 PLAN stage；
        # - 创建新的 PLAN 和开发文档快照；
        # - 使用全新 Claude session；
        # - 在调用完成后重新运行本轮外部验证。
        verification_retry_results = (
            _VERIFICATION_RETRY_RESULTS
        )
        # Initial commencement after approval: a planning-only-bootstrap
        # task with an approved PLAN identity and no stage ever started
        # begins stage-001 through the normal commencement seam (fresh
        # session, stage snapshot, attempt accounting) on an explicit
        # resume.
        initial_stage_commencement = (
            existing.status == "paused"
            and existing.plan_required
            and existing.initial_plan_approval_required
            and existing.approved_plan_revision is not None
            and existing.current_plan_stage_id is None
            and existing.completed_plan_stages == 0
        )
        starts_fresh_plan_stage = (
            existing.handoff_ready and existing.last_stage_result == "stage_complete"
        ) or (existing.plan_required and existing.last_stage_result in verification_retry_results)
        starts_fresh_plan_stage = (
            starts_fresh_plan_stage or initial_stage_commencement
        )

        if starts_fresh_plan_stage:
            # 下一阶段或同一阶段重试：全新 session
            stage_number = existing.stage_count + 1
            plan_stage = _prepare_next_plan_stage(
                state=existing,
                repository_path=repository_path,
                task_directory=task_directory,
            )
            if existing.plan_required and plan_stage is None:
                _print_autonomous_outcome(
                    existing,
                    json_output=arguments.json_output,
                    task_directory=task_directory,
                )
                return _autonomous_exit_code(existing)

            prompt = new_stage_prompt(
                repository_path,
                stage_number=stage_number,
                plan_stage=plan_stage,
            )

            if (
                existing.plan_required
                and existing.last_stage_result
                in _VERIFICATION_RETRY_RESULTS
                and plan_stage is not None
            ):
                prompt += (
                    "\n\n"
                    + _build_retry_failure_context(
                        state=existing,
                        task_directory=task_directory,
                        expected_stage_id=plan_stage.stage_id,
                        human_diagnosis=human_diagnosis,
                        plan_stage=plan_stage,
                        repository_path=repository_path,
                    )
                )

            if _should_resume_interrupted_plan_session(existing):
                # Start a new OS process but restore the interrupted Claude
                # conversation. This does not revive the process/tool that
                # timed out.
                resume_session_id = effective_resume_session_id(
                    existing
                )
                is_new_session = False
                existing.interrupted_resume_attempted_stage = (
                    stage_number
                )
            else:
                resume_session_id = None
                is_new_session = True

            # 新阶段或同一阶段重试开始：取快照并持久化
            _prepare_stage(
                repository_path=repository_path,
                task_directory=task_directory,
                state=existing,
            )

            # 全新开发尝试重置旧 recovery/session 关联标记。
            existing.recovery_attempted_stage = None
            existing.current_stage_session_id = None
        else:
            # 旧式 resume 或异常恢复
            # Initial PLAN approval gate: this direct continuation path
            # bypasses prepare_next_plan_stage, so the approval binding
            # is enforced here too. Legacy archives pass mechanically.
            if existing.plan_required:
                try:
                    gate_plan = load_autonomous_plan(
                        repository_path,
                        expected_task_id=existing.task_id,
                    )
                except (FileNotFoundError, AutonomousPlanError):
                    gate_plan = None
                gate_failure = ensure_plan_approved_for_development(
                    existing,
                    gate_plan,
                )
                if gate_failure is not None:
                    declare_terminal_producer(
                        "cli._run_autonomous_resume"
                        "#initial_plan_not_approved"
                    )
                    existing.status = "blocked"
                    existing.handoff_ready = False
                    existing.failure_kind = "initial_plan_not_approved"
                    existing.last_stage_result = (
                        "initial_plan_not_approved"
                    )
                    existing.last_plan_error = gate_failure
                    existing.last_error = gate_failure
                    save_autonomous_state(existing, task_directory)
                    _print_autonomous_outcome(
                        existing,
                        json_output=arguments.json_output,
                        task_directory=task_directory,
                    )
                    return _autonomous_exit_code(existing)

            if (
                existing.plan_required
                and (
                    not development_commencement_authorized(
                        existing,
                        repository_path,
                        task_directory,
                    )
                    or _resume_routes_attempt_commencement(
                        state=existing,
                        task_directory=task_directory,
                        repository_path=repository_path,
                        max_stages=max_stages,
                    )
                )
            ):
                # The current logical stage exhausted its stage-local
                # Development budget and the committed attempt already
                # terminated (max_turns family): a direct Development
                # call here would be an uncounted attempt N+1 past the
                # persisted PLAN budget. Delegate to the routing-driven
                # lifecycle instead — bounded recovery while its budget
                # remains, otherwise the Stage Attempt Controller's
                # existing HUMAN_REQUIRED(development_blocked) authority.
                #
                # The same delegation owns every Development
                # continuation that no commencement seam has committed
                # yet (live R2: recovery exhausted at 1/3 — the direct
                # call completed the stage while PLAN still said 1/3):
                # the lifecycle runs bounded recovery first, reroutes
                # recovery exhaustion into the next authorized attempt
                # (stage_attempt_retry_pending ->
                # commit_pending_stage_attempt, durably BEFORE the
                # model call), and never starts an uncounted attempt.
                state = _continue_autonomous_lifecycle(
                    state=existing,
                    task_directory=task_directory,
                    repository_path=repository_path,
                    claude_executable=claude_executable,
                    max_turns=max_turns,
                    development_max_turns=development_max_turns,
                    max_stages=max_stages,
                    lock_fd=lock_fd,
                    # 未授权边界不消耗阶段额度。
                    stages_started=0,
                    human_wait_minutes=human_wait_minutes,
                    wait_for_human_input=continuous,
                )
                _print_autonomous_outcome(
                    state,
                    json_output=arguments.json_output,
                    task_directory=task_directory,
                )
                return _autonomous_exit_code(state)
            prompt = _autonomous_resume_prompt(
                existing.task_description,
                repository_path,
                existing.segment_count,
            )
            current_plan_stage = _load_current_plan_stage(
                state=existing,
                repository_path=repository_path,
            )
            if current_plan_stage is not None:
                prompt += "\n\n" + plan_stage_context(current_plan_stage)
            elif existing.plan_required:
                prompt += "\n\n" + bootstrap_plan_contract(
                    repository_path,
                    task_id=existing.task_id,
                )
            is_new_session = resume_session_id is None

        # 更新 continuous_run 标记
        if continuous:
            existing.continuous_run = True

        # LOGICAL_STAGE != DEVELOPMENT_ATTEMPT：本次 resume 调用若是同一
        # logical stage 的重试，则不消耗 global max_stages 额度。必须在
        # 调用改写 last_stage_result 之前捕获入口结果。
        resume_entry_stage_result = existing.last_stage_result
        resume_stage_budget_consumed = (
            0
            if is_same_stage_retry_result(
                resume_entry_stage_result
            )
            else 1
        )

        # 执行阶段
        state, stage_result, stage_document, outcome = _run_single_stage(
            state=existing,
            runtime=AutonomousInvocationContext(
                task_directory=task_directory,
                repository_path=repository_path,
                claude_executable=claude_executable,
            ),
            max_turns=development_max_turns,
            prompt=prompt,
            resume_session_id=resume_session_id,
            is_new_session=is_new_session,
        )

        # 交接验证：有标记时必须验证
        outcome_processor = _create_stage_outcome_processor(
            task_directory=task_directory,
            repository_path=repository_path,
            claude_executable=claude_executable,
        )

        processed = outcome_processor.process(
            state=state,
            stage_result=stage_result,
            stage_document=stage_document,
            max_turns=max_turns,
            human_wait_minutes=human_wait_minutes,
            # Round 2: bounded finalizer recovery of incomplete results is
            # deterministic continuation policy, not a --continuous extra.
            # The stage-local recovery budget still bounds it.
            allow_incomplete_result=True,
        )
        state = processed.state

        if processed.action == "human_required":
            # HUMAN_REQUIRED（含 Requirement source drift）：不得进入
            # continuous loop，直接以结构化升级状态结束本次 resume。
            _print_autonomous_outcome(
                state,
                json_output=arguments.json_output,
                task_directory=task_directory,
            )
            return _autonomous_exit_code(state)

        if processed.action == "blocked":
            _print_autonomous_outcome(
                state,
                json_output=arguments.json_output,
                task_directory=task_directory,
            )
            return _autonomous_exit_code(state)

        # Round 2 lifecycle contract: 一次 resume 在首个阶段之后继续执行
        # 所有机械可知的下一步（下一阶段 / 审计 / repair / 有预算的
        # recovery），直到真正的 operator boundary。waiting_input 交给
        # lifecycle 循环的等待策略处理（wait_for_human_input=False 时立即
        # 停止并交还 operator，保持默认 resume 的人工决策语义）。
        state = _continue_autonomous_lifecycle(
            state=state,
            task_directory=task_directory,
            repository_path=repository_path,
            claude_executable=claude_executable,
            max_turns=max_turns,
            development_max_turns=development_max_turns,
            max_stages=max_stages,
            lock_fd=lock_fd,
            stages_started=(
                resume_stage_budget_consumed
            ),
            human_wait_minutes=human_wait_minutes,
            wait_for_human_input=continuous,
        )

        _print_autonomous_outcome(
            state,
            json_output=arguments.json_output,
            task_directory=task_directory,
        )

        return _autonomous_exit_code(state)
    finally:
        release_autonomous_lock(lock_fd)


def _run_autonomous_fresh_audit(
    arguments: argparse.Namespace,
) -> int:
    """Explicitly recover audit_protocol_failed into a fresh Audit Cycle."""

    task_id = str(
        arguments.task_id
    ).strip()

    state_root = (
        Path(
            arguments.state_root
        )
        .expanduser()
        .resolve()
    )

    task_directory = _task_directory(
        state_root,
        task_id,
    )

    if not task_directory.is_dir():
        raise ValueError(
            "Autonomous task does not exist: "
            f"{task_id}"
        )

    lock_fd = acquire_autonomous_lock(
        task_directory
    )

    try:
        existing = load_autonomous_state(
            task_directory
        )

        if existing is None:
            raise ValueError(
                "Autonomous task does not exist: "
                f"{task_id}"
            )

        if existing.status != "human_required":
            raise ValueError(
                "autonomous-fresh-audit requires "
                "status='human_required'"
            )

        if (
            existing.human_required_reason
            != "audit_protocol_failed"
        ):
            raise ValueError(
                "autonomous-fresh-audit only supports "
                "HUMAN_REQUIRED(audit_protocol_failed)"
            )

        repository_path = (
            Path(
                existing.repository_path
            )
            .expanduser()
            .resolve()
        )

        _validate_repository(
            repository_path,
            require_clean=False,
        )

        authority_failure = (
            enforce_requirement_source_authority(
                existing,
                task_directory,
                repository_path=(
                    repository_path
                ),
            )
        )

        if authority_failure is not None:
            _print_autonomous_outcome(
                authority_failure,
                json_output=(
                    arguments.json_output
                ),
                task_directory=(
                    task_directory
                ),
            )
            return _autonomous_exit_code(
                authority_failure
            )

        result = (
            recover_audit_protocol_failure_to_fresh_cycle(
                state=existing,
                repository_path=(
                    repository_path
                ),
                task_directory=(
                    task_directory
                ),
            )
        )

        if arguments.json_output:
            print(
                json.dumps(
                    {
                        "recovery": (
                            "fresh_audit_cycle"
                        ),
                        "source_audit_cycle": (
                            result
                            .source_audit_cycle
                        ),
                        "audit_cycle": (
                            result.audit_cycle
                        ),
                        "requirement_revision_id": (
                            result
                            .requirement_revision_id
                        ),
                        "project_snapshot_id": (
                            result
                            .project_snapshot_id
                        ),
                        "resumed_recovery": (
                            result
                            .resumed_recovery
                        ),
                        "status": (
                            result.state.status
                        ),
                        "last_stage_result": (
                            result
                            .state
                            .last_stage_result
                        ),
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            print(
                "Fresh Audit Cycle prepared: "
                f"cycle-{result.audit_cycle:03d} "
                f"{result.requirement_revision_id} "
                f"{result.project_snapshot_id}"
            )
            print(
                "Run autonomous-resume to start "
                "the fresh audit."
            )

        return 0
    finally:
        release_autonomous_lock(
            lock_fd
        )


def _run_autonomous_apply_requirements(
    arguments: argparse.Namespace,
) -> int:
    """Apply one explicit, complete Requirement source set (D3).

    专用人工授权缝：仅在
    HUMAN_REQUIRED(requirement_revision_required) 下可用。人显式供应
    完整新源集（与 bootstrap 同形、允许增删路径），Controller 冻结新
    revision、原子翻 active.json、写独立 apply 记录、恢复升级前路由
    态；不跑模型、不改 PLAN、不自动继续，由人显式
    autonomous-resume。proposal 仅作历史证据保留。
    """

    task_id = str(arguments.task_id).strip()
    if not task_id:
        raise ValueError("--task-id must not be blank")

    requirement_files = tuple(
        str(item).strip()
        for item in (arguments.requirement_files or ())
        if str(item).strip()
    )
    if not requirement_files:
        raise ValueError(
            "at least one --requirement-file is required"
        )
    reference_files = tuple(
        str(item).strip()
        for item in (arguments.requirement_references or ())
        if str(item).strip()
    )

    state_root = (
        Path(arguments.state_root).expanduser().resolve()
    )
    task_directory = _task_directory(
        state_root,
        task_id,
    )

    if not task_directory.is_dir():
        raise ValueError(
            "Autonomous task does not exist: "
            f"{task_id}"
        )

    lock_fd = acquire_autonomous_lock(
        task_directory
    )

    try:
        existing = load_autonomous_state(
            task_directory
        )

        if existing is None:
            raise ValueError(
                "Autonomous task does not exist: "
                f"{task_id}"
            )

        if existing.status != "human_required":
            raise ValueError(
                "autonomous-apply-requirements requires "
                "status='human_required'"
            )

        if (
            existing.human_required_reason
            != "requirement_revision_required"
        ):
            raise ValueError(
                "autonomous-apply-requirements only supports "
                "HUMAN_REQUIRED(requirement_revision_required)"
            )

        repository_path = (
            Path(
                existing.repository_path
            )
            .expanduser()
            .resolve()
        )

        # Drift is expected here: the human edited Requirement sources.
        # The repository only needs to exist and be a work tree; the new
        # revision freezes exactly the bytes the human supplies.
        _validate_repository(
            repository_path,
            require_clean=False,
        )

        result = apply_requirement_revision(
            state=existing,
            repository_path=repository_path,
            task_directory=task_directory,
            requirement_paths=requirement_files,
            reference_paths=reference_files,
        )

        if arguments.json_output:
            print(
                json.dumps(
                    {
                        "recovery": (
                            "requirement_revision_applied"
                        ),
                        "base_requirement_revision_id": (
                            result
                            .record
                            .base_requirement_revision_id
                        ),
                        "requirement_revision_id": (
                            result
                            .record
                            .requirement_revision_id
                        ),
                        "requirement_set_fingerprint": (
                            result
                            .record
                            .requirement_set_fingerprint
                        ),
                        "requirement_paths": list(
                            result.record.requirement_paths
                        ),
                        "reference_paths": list(
                            result.record.reference_paths
                        ),
                        "authorization_request_id": (
                            result
                            .record
                            .authorization_request_id
                        ),
                        "status": (
                            result.state.status
                        ),
                        "last_stage_result": (
                            result
                            .state
                            .last_stage_result
                        ),
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            print(
                "Requirement Revision applied: "
                f"{result.record.base_requirement_revision_id} -> "
                f"{result.record.requirement_revision_id}"
            )
            print(
                "Run autonomous-resume to continue."
            )

        return 0
    finally:
        release_autonomous_lock(
            lock_fd
        )



def _run_autonomous_intervene(
    arguments: argparse.Namespace,
) -> int:
    """Record and activate one generic Operator Intervention.

    This command performs no model invocation. Autonomous work continues
    only through a later ordinary autonomous-resume.
    """

    from long_agent_orchestrator.operator_intervention_runtime import (
        activate_operator_intervention,
    )

    task_id = str(
        arguments.task_id
    ).strip()

    message = str(
        arguments.message
    )

    if not message.strip():
        raise ValueError(
            "--message must not be blank"
        )

    state_root = (
        Path(
            arguments.state_root
        )
        .expanduser()
        .resolve()
    )

    task_directory = _task_directory(
        state_root,
        task_id,
    )

    if not task_directory.is_dir():
        raise ValueError(
            "Autonomous task does not exist: "
            f"{task_id}"
        )

    lock_fd = acquire_autonomous_lock(
        task_directory
    )

    try:
        existing = load_autonomous_state(
            task_directory
        )

        if existing is None:
            raise ValueError(
                "Autonomous task does not exist: "
                f"{task_id}"
            )

        # A3 backend resume guard (ADR-0001 §2.6): an intervention on a
        # state written by an incompatible backend fails closed before
        # any artifact write; the state file stays byte-identical.
        ensure_backend_resume_compatibility(
            backend_id=existing.backend_id,
            backend_contract_version=(
                existing.backend_contract_version
            ),
        )

        source_state = existing.model_copy(
            deep=True
        )

        working_state = existing

        if existing.status == "running":
            if _pid_is_alive(
                existing.active_call_pid
            ):
                raise ValueError(
                    "Task is still running; "
                    "Operator Intervention cannot "
                    "preempt a live autonomous process"
                )

            # Do not persist this normalization yet. If intervention
            # crashes before its artifacts are durable, the original
            # stale-running state remains available for an exact retry.
            working_state = existing.model_copy(
                deep=True
            )
            working_state.active_call = False
            working_state.active_call_pid = None
            working_state.active_call_kind = None
            working_state.active_context_guard_level = (
                None
            )
            working_state.active_resume_session_id = (
                None
            )
            working_state.active_claude_executable = (
                None
            )
            working_state.orchestrator_pid = None
            working_state.status = "paused"

        repository_path = (
            Path(
                working_state.repository_path
            )
            .expanduser()
            .resolve()
        )

        _validate_repository(
            repository_path,
            require_clean=False,
        )

        authority_failure = (
            enforce_requirement_source_authority(
                working_state,
                task_directory,
                repository_path=(
                    repository_path
                ),
            )
        )

        if authority_failure is not None:
            _print_autonomous_outcome(
                authority_failure,
                json_output=(
                    arguments.json_output
                ),
                task_directory=task_directory,
            )
            return _autonomous_exit_code(
                authority_failure
            )

        result = (
            activate_operator_intervention(
                task_directory=task_directory,
                state=working_state,
                intent_source_state=(
                    source_state
                ),
                repository_path=(
                    repository_path
                ),
                operator_message=message,
            )
        )

        if arguments.json_output:
            print(
                json.dumps(
                    {
                        "task_id": task_id,
                        "intervention_id": (
                            result
                            .intent
                            .intervention_id
                        ),
                        "recovery_anchor": (
                            result
                            .recovery_anchor
                            .kind
                        ),
                        "recovery_identities": (
                            result
                            .recovery_anchor
                            .identities
                        ),
                        "resumed_activation": (
                            result
                            .resumed_activation
                        ),
                        "status": (
                            result.state.status
                        ),
                        "last_stage_result": (
                            result
                            .state
                            .last_stage_result
                        ),
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            print(
                "Operator Intervention activated: "
                f"{result.intent.intervention_id}"
            )
            print(
                "Recovery Anchor: "
                f"{result.recovery_anchor.kind}"
            )
            print(
                "No model call was made. "
                "Run autonomous-resume to continue."
            )

        return 0

    finally:
        release_autonomous_lock(
            lock_fd
        )

def _run_autonomous_revise_plan(
    arguments: argparse.Namespace,
) -> int:
    """Explicit human PLAN-revision proposal after Development exhaustion.

    This command is deliberately separate from autonomous-resume:

        HUMAN_REQUIRED(development_blocked)
            -> explicit human diagnosis
            -> fresh read-only Planning invocation
            -> Controller publication
            -> waiting_input(plan_revision)

    It never approves or applies the proposed PLAN and never performs
    Development.
    """

    task_id = str(
        arguments.task_id
    ).strip()

    diagnosis = str(
        arguments.diagnosis
    ).strip()

    if not diagnosis:
        raise ValueError(
            "diagnosis must not be empty"
        )

    state_root = (
        Path(
            arguments.state_root
        )
        .expanduser()
        .resolve()
    )

    task_directory = _task_directory(
        state_root,
        task_id,
    )

    if not task_directory.is_dir():
        raise ValueError(
            "Autonomous task does not exist: "
            f"{task_id}"
        )

    # This command performs a model invocation and then a Controller state
    # transition. It therefore owns the same task-level serialization boundary
    # as autonomous-resume, unlike autonomous-answer which only writes a human
    # response through its independent small lock.
    lock_fd = acquire_autonomous_lock(
        task_directory
    )

    try:
        existing = load_autonomous_state(
            task_directory
        )

        if existing is None:
            raise ValueError(
                "Autonomous task does not exist: "
                f"{task_id}"
            )

        repository_path = (
            Path(
                existing.repository_path
            )
            .expanduser()
            .resolve()
        )

        _validate_repository(
            repository_path,
            require_clean=False,
        )

        # Legacy compatibility for the pre-re-entry bug: a human answered a
        # development_blocked-origin proposal with revision feedback, the
        # unchanged PLAN was synchronized into ordinary runtime state, and
        # the following resume left the task blocked/plan_blocked with no
        # current stage. Mechanically prove that exact durable shape and
        # normalize it back to the HUMAN_REQUIRED(development_blocked)
        # boundary before the eligibility gate below. Generic blocked or
        # plan_blocked states are never recognized (the recognizer fails
        # closed and returns None).
        if existing.status != "human_required":
            restored = (
                restore_development_blocked_from_legacy_plan_blocked(
                    existing,
                    task_directory=(
                        task_directory
                    ),
                    repository_path=(
                        repository_path
                    ),
                )
            )

            if restored is not None:
                for field_name in (
                    AutonomousState
                    .model_fields
                ):
                    setattr(
                        existing,
                        field_name,
                        getattr(
                            restored,
                            field_name,
                        ),
                    )

                save_autonomous_state(
                    existing,
                    task_directory,
                )

        # Keep the ordinary autonomous-resume HUMAN_REQUIRED barrier intact.
        # This explicit command is the only bounded entry added for the
        # development_blocked case; the Planning Service performs the detailed
        # eligibility checks before any model call.
        if existing.status != "human_required":
            raise ValueError(
                "autonomous-revise-plan requires "
                "status='human_required'"
            )

        if (
            existing.human_required_reason
            != "development_blocked"
        ):
            raise ValueError(
                "autonomous-revise-plan only supports "
                "HUMAN_REQUIRED(development_blocked)"
            )

        # This explicit Controller entry point is an authoritative continuation
        # boundary just like autonomous-resume. Requirement drift therefore
        # receives the existing durable fail-closed transition before the
        # legacy normalization, any residual transaction finalization, and
        # any Planning model invocation.
        authority_failure = (
            enforce_requirement_source_authority(
                existing,
                task_directory,
                repository_path=(
                    repository_path
                ),
            )
        )

        if authority_failure is not None:
            _print_autonomous_outcome(
                authority_failure,
                json_output=(
                    arguments.json_output
                ),
                task_directory=(
                    task_directory
                ),
            )
            return _autonomous_exit_code(
                authority_failure
            )

        # Crash-window durability: restoring the HUMAN_REQUIRED boundary
        # after reject/revise persists the state before the transient
        # transaction files are cleared. If that clearing could not
        # complete, the residual resolution is still an idempotent,
        # audit-backed transaction: finalize it before proposing a fresh
        # revision so no unresolved artifacts block the new proposal.
        try:
            residual_resolution = (
                load_human_resolution(
                    task_directory
                )
            )
        except (OSError, ValueError) as exc:
            raise ValueError(
                "cannot inspect residual PLAN "
                "revision resolution: "
                f"{exc}"
            ) from exc

        if (
            residual_resolution is not None
            and residual_resolution.input_type
            == "plan_revision"
            and residual_resolution.task_id
            == existing.task_id
        ):
            residual_result = (
                apply_plan_revision_resolution(
                    state=existing,
                    task_directory=(
                        task_directory
                    ),
                    repository_path=(
                        repository_path
                    ),
                    resolution=(
                        residual_resolution
                    ),
                )
            )

            reloaded = (
                load_autonomous_state(
                    task_directory
                )
            )

            final_after_residual = (
                reloaded
                if reloaded is not None
                else existing
            )

            if (
                residual_result.action
                == "blocked"
                or final_after_residual.status
                != "human_required"
                or final_after_residual
                .human_required_reason
                != "development_blocked"
            ):
                _print_autonomous_outcome(
                    final_after_residual,
                    json_output=(
                        arguments.json_output
                    ),
                    task_directory=(
                        task_directory
                    ),
                )
                return _autonomous_exit_code(
                    final_after_residual
                )

            existing = final_after_residual

        claude_executable = (
            _resolve_claude_executable(
                arguments.claude_executable
            )
        )

        max_turns = int(
            arguments.max_turns
        )

        effort = (
            _resolve_autonomous_effort(
                arguments.effort,
                existing.effort,
            )
        )

        # The planning invocation reads effort from the durable autonomous
        # state exactly like the other stage-neutral invocation services.
        existing.effort = effort

        runtime = AutonomousInvocationContext(
            task_directory=task_directory,
            repository_path=repository_path,
            claude_executable=(
                claude_executable
            ),
        )

        invocation = (
            AutonomousInvocationService(
                runtime=runtime,
                utc_now_iso=_utc_now_iso,
                seconds_since=_seconds_since,
                repository_latest_mtime=(
                    _repository_latest_mtime
                ),
            )
        )

        planning = (
            HumanRequiredPlanRevisionPlanningService(
                invocation=invocation
            )
        )

        proposal = planning.run(
            state=existing,
            diagnosis=diagnosis,
            max_turns=max_turns,
        )

        publish_human_required_plan_revision_request(
            state=proposal.state,
            task_directory=task_directory,
            repository_path=repository_path,
            request=proposal.request,
        )

        # PLAN revision runtime mutates and persists the supplied
        # AutonomousState in place. Its result describes the publication
        # action and intentionally does not own a second state object.
        final_state = proposal.state

        _print_autonomous_outcome(
            final_state,
            json_output=(
                arguments.json_output
            ),
            task_directory=task_directory,
        )

        return _autonomous_exit_code(
            final_state
        )
    finally:
        release_autonomous_lock(
            lock_fd
        )


def _run_autonomous_revise_verification(
    arguments: argparse.Namespace,
) -> int:
    """Repair an invalid current-stage verification definition (R1).

    Two phases under the task lock:

    - default (propose): validate eligibility and durable
      definition-failure evidence, preflight the candidate commands,
      and persist one immutable proposal for human review;
    - ``--approve --proposal-id``: apply the explicitly approved
      proposal — bounded single-field PLAN revision, immutable audit,
      obsolete-boundary clear, and resume at verification (never
      Development).
    """

    task_id = str(arguments.task_id).strip()
    if not task_id:
        raise ValueError("--task-id must not be blank")

    state_root = (
        Path(arguments.state_root).expanduser().resolve()
    )
    task_directory = _task_directory(
        state_root,
        task_id,
    )

    if not task_directory.is_dir():
        raise ValueError(
            "Autonomous task does not exist: "
            f"{task_id}"
        )

    lock_fd = acquire_autonomous_lock(
        task_directory
    )

    try:
        existing = load_autonomous_state(
            task_directory
        )

        if existing is None:
            raise ValueError(
                "Autonomous task does not exist: "
                f"{task_id}"
            )

        repository_path = (
            Path(
                existing.repository_path
            )
            .expanduser()
            .resolve()
        )

        _validate_repository(
            repository_path,
            require_clean=False,
        )

        # F1: the command entry point consults the exact shared deep
        # validator the status projection uses.
        eligibility = evaluate_recovery_actions_deep(
            state=existing,
            task_directory=task_directory,
            repository_path=repository_path,
        )
        if "revise-verification-definition" not in (
            eligibility.admissible_actions
        ):
            raise ValueError(
                "autonomous-revise-verification is not admissible: "
                + "; ".join(
                    eligibility.rejection_reasons(
                        "revise-verification-definition"
                    )
                )
            )

        if arguments.approve:
            proposal_id = str(
                arguments.proposal_id or ""
            ).strip()
            if not proposal_id:
                raise ValueError(
                    "--approve requires --proposal-id"
                )

            result = apply_verification_revision(
                state=existing,
                task_directory=task_directory,
                repository_path=repository_path,
                proposal_id=proposal_id,
            )

            if arguments.json_output:
                print(
                    json.dumps(
                        {
                            "recovery": (
                                "verification_revision_applied"
                            ),
                            "proposal_id": (
                                result.record.proposal_id
                            ),
                            "base_revision": (
                                result.record.base_revision
                            ),
                            "resulting_revision": (
                                result.record.resulting_revision
                            ),
                            "stage_id": (
                                result.record.stage_id
                            ),
                            "resume_mode": (
                                result.record.resume_mode
                            ),
                            "verification_status": (
                                result.verification_status
                            ),
                            "replayed": result.replayed,
                            "status": existing.status,
                        }
                    )
                )
            else:
                print(
                    f"Applied verification revision "
                    f"{result.record.proposal_id}: PLAN revision "
                    f"{result.record.base_revision} -> "
                    f"{result.record.resulting_revision} for "
                    f"{result.record.stage_id}; resume mode: "
                    f"{result.record.resume_mode}."
                )
                if (
                    result.verification_status
                    is not None
                ):
                    print(
                        "Verification executed once with status: "
                        f"{result.verification_status}."
                    )
                if result.record.resume_mode == (
                    "development_continuation"
                ):
                    print(
                        "Run autonomous-resume to continue the "
                        "repaired stage."
                    )

            _print_autonomous_outcome(
                existing,
                json_output=(
                    arguments.json_output
                ),
                task_directory=task_directory,
            )
            return _autonomous_exit_code(
                existing
            )

        commands = [
            str(item)
            for item in (arguments.commands or ())
        ]
        justification = str(
            arguments.justification or ""
        )

        proposal = propose_verification_revision(
            state=existing,
            task_directory=task_directory,
            repository_path=repository_path,
            proposed_commands=commands,
            justification=justification,
        )

        if arguments.json_output:
            print(
                json.dumps(
                    {
                        "recovery": (
                            "verification_revision_proposed"
                        ),
                        "proposal_id": (
                            proposal.proposal_id
                        ),
                        "task_id": proposal.task_id,
                        "base_revision": (
                            proposal.base_revision
                        ),
                        "stage_id": proposal.stage_id,
                        "current_commands": list(
                            proposal.current_commands
                        ),
                        "proposed_commands": list(
                            proposal.proposed_commands
                        ),
                        "evidence_source": (
                            proposal.evidence_source
                        ),
                        "evidence_reference": (
                            proposal.evidence_reference
                        ),
                        "status": existing.status,
                    }
                )
            )
        else:
            print(
                f"Proposed verification revision "
                f"{proposal.proposal_id} for "
                f"{proposal.stage_id} (PLAN revision "
                f"{proposal.base_revision})."
            )
            print(
                "Review the proposal, then apply it explicitly "
                "with --approve --proposal-id "
                f"{proposal.proposal_id}."
            )

        return 0
    finally:
        release_autonomous_lock(
            lock_fd
        )


def _run_autonomous_repair_verification_recovery(
    arguments: argparse.Namespace,
) -> int:
    """Reconstruct one invalid verification recovery state (R2).

    Mechanically converges
    HUMAN_REQUIRED(verification_recovery_state_invalid) from durable
    PLAN, preflight/result, attempt, and replay evidence; repeated
    repair is idempotent; contradictory evidence persists a structured
    human-choice request and keeps the hard stop.
    """

    task_id = str(arguments.task_id).strip()
    if not task_id:
        raise ValueError("--task-id must not be blank")

    state_root = (
        Path(arguments.state_root).expanduser().resolve()
    )
    task_directory = _task_directory(
        state_root,
        task_id,
    )

    if not task_directory.is_dir():
        raise ValueError(
            "Autonomous task does not exist: "
            f"{task_id}"
        )

    lock_fd = acquire_autonomous_lock(
        task_directory
    )

    try:
        existing = load_autonomous_state(
            task_directory
        )

        if existing is None:
            raise ValueError(
                "Autonomous task does not exist: "
                f"{task_id}"
            )

        repository_path = (
            Path(
                existing.repository_path
            )
            .expanduser()
            .resolve()
        )

        _validate_repository(
            repository_path,
            require_clean=False,
        )

        # F1: shared deep validator gate.
        eligibility = evaluate_recovery_actions_deep(
            state=existing,
            task_directory=task_directory,
            repository_path=repository_path,
        )
        if "repair-verification-recovery-state" not in (
            eligibility.admissible_actions
        ):
            raise ValueError(
                "autonomous-repair-verification-recovery is not "
                "admissible: "
                + "; ".join(
                    eligibility.rejection_reasons(
                        "repair-verification-recovery-state"
                    )
                )
            )

        result = repair_verification_recovery_state(
            state=existing,
            task_directory=task_directory,
            repository_path=repository_path,
        )

        if arguments.json_output:
            print(
                json.dumps(
                    {
                        "recovery": (
                            "verification_recovery_state_repaired"
                        ),
                        "diagnosis": (
                            result.record.diagnosis
                        ),
                        "repair_id": result.record.repair_id,
                        "stage_id": result.record.stage_id,
                        "plan_revision": (
                            result.record.plan_revision
                        ),
                        "actions": list(
                            result.record.actions
                        ),
                        "verification_status": (
                            result.record.verification_status
                        ),
                        "choice_required": (
                            result.choice_required
                        ),
                        "replayed": result.replayed,
                        "status": existing.status,
                        "human_required_reason": (
                            existing.human_required_reason
                        ),
                    }
                )
            )
        else:
            print(
                f"Verification recovery state repair "
                f"({result.record.diagnosis}): "
                f"{'; '.join(result.record.actions)}"
            )
            if result.choice_required:
                print(
                    "Contradictory evidence requires a structured "
                    "human choice; see "
                    "verification-recovery-choice-request.json."
                )
            else:
                print(
                    "Run autonomous-resume to continue the task."
                )

        _print_autonomous_outcome(
            existing,
            json_output=(
                arguments.json_output
            ),
            task_directory=task_directory,
        )
        return _autonomous_exit_code(
            existing
        )
    finally:
        release_autonomous_lock(
            lock_fd
        )


def _run_plan_recovery_command(
    arguments: argparse.Namespace,
    *,
    mode: str,
) -> int:
    """Shared driver for the R3 PLAN recovery commands."""

    task_id = str(arguments.task_id).strip()
    if not task_id:
        raise ValueError("--task-id must not be blank")

    state_root = (
        Path(arguments.state_root).expanduser().resolve()
    )
    task_directory = _task_directory(
        state_root,
        task_id,
    )

    if not task_directory.is_dir():
        raise ValueError(
            "Autonomous task does not exist: "
            f"{task_id}"
        )

    lock_fd = acquire_autonomous_lock(
        task_directory
    )

    try:
        existing = load_autonomous_state(
            task_directory
        )

        if existing is None:
            raise ValueError(
                "Autonomous task does not exist: "
                f"{task_id}"
            )

        repository_path = (
            Path(
                existing.repository_path
            )
            .expanduser()
            .resolve()
        )

        _validate_repository(
            repository_path,
            require_clean=False,
        )

        # F1: shared deep validator gate; the PLAN-health split
        # decides which of the two operations is admissible.
        eligibility = evaluate_recovery_actions_deep(
            state=existing,
            task_directory=task_directory,
            repository_path=repository_path,
        )
        if mode == "reconcile-plan-state":
            mode_action_id: RecoveryActionId = (
                "reconcile-plan-state"
            )
        else:
            mode_action_id = "recover-plan"
        if mode_action_id not in (
            eligibility.admissible_actions
        ):
            candidate_admission = None
            if (
                mode == "recover-plan"
                and existing.status == "blocked"
                and (
                    arguments.plan_file is not None
                    or arguments.approve
                )
            ):
                # C1: the no-candidate projection cannot see
                # --plan-file; re-evaluate the request-aware
                # admission service with the supplied candidate
                # context before rejecting. Only the source-admission
                # domain (blocked with an invalid PLAN document) may
                # pass this way — recover_plan re-validates
                # everything under the task lock.
                from long_agent_orchestrator.plan_recovery import (
                    evaluate_plan_recovery_sources,
                    plan_health,
                )

                health, _doc, _reason = plan_health(
                    repository_path,
                    expected_task_id=existing.task_id,
                )
                if health != "valid":
                    candidate_admission = (
                        evaluate_plan_recovery_sources(
                            state=existing,
                            task_directory=task_directory,
                            repository_path=repository_path,
                            candidate_path=(
                                None
                                if arguments.plan_file is None
                                else Path(
                                    arguments.plan_file
                                )
                                .expanduser()
                                .resolve()
                            ),
                            approve_candidate=bool(
                                arguments.approve
                            ),
                        )
                    )
            if (
                candidate_admission is None
                or candidate_admission.admitted is None
            ):
                if candidate_admission is not None:
                    raise ValueError(
                        "autonomous-recover-plan is not "
                        "admissible: "
                        + "; ".join(
                            candidate_admission.source_failures
                        )
                    )
                raise ValueError(
                    f"autonomous-{mode} is not admissible: "
                    + "; ".join(
                        eligibility.rejection_reasons(
                            mode_action_id
                        )
                    )
                )

        if mode == "recover-plan":
            result = recover_plan(
                state=existing,
                task_directory=task_directory,
                repository_path=repository_path,
                candidate_path=(
                    None
                    if arguments.plan_file is None
                    else Path(
                        arguments.plan_file
                    ).expanduser().resolve()
                ),
                approve_candidate=bool(
                    arguments.approve
                ),
            )
        elif mode == "reconcile-plan-state":
            result = reconcile_plan_state(
                state=existing,
                task_directory=task_directory,
                repository_path=repository_path,
            )
        else:
            result = resolve_blocked_graph(
                state=existing,
                task_directory=task_directory,
                repository_path=repository_path,
            )

        if arguments.json_output:
            print(
                json.dumps(
                    {
                        "recovery": f"plan_{mode.replace('-', '_')}",
                        "operation": (
                            result.record.operation
                        ),
                        "outcome": result.record.outcome,
                        "authority_facts": list(
                            result.record.authority_facts
                        ),
                        "choice_required": (
                            result.choice_required
                        ),
                        "status": existing.status,
                        "detail": result.detail,
                    }
                )
            )
        else:
            print(
                f"{mode}: {result.record.outcome} — "
                f"{result.detail}"
            )
            if result.choice_required:
                print(
                    "A structured human choice is required; see "
                    "plan-recovery-choice-request.json."
                )
            else:
                print(
                    "Run autonomous-resume to continue the task."
                )

        _print_autonomous_outcome(
            existing,
            json_output=(
                arguments.json_output
            ),
            task_directory=task_directory,
        )
        return _autonomous_exit_code(
            existing
        )
    finally:
        release_autonomous_lock(
            lock_fd
        )


def _run_autonomous_repair_requirement_authority(
    arguments: argparse.Namespace,
) -> int:
    """Repair a corrupt Requirement authority (R4).

    Explicit path for blocked(requirement_revision_invalid):
    rebuild the active pointer from a human-selected validated frozen
    revision (--revision), or freeze and activate a complete new
    revision from an explicitly supplied human source set
    (--requirement-file/--requirement-reference with --approve).
    Damaged authority is preserved as evidence; Requirement truth is
    never inferred; PLAN compatibility is checked, never gated.
    """

    task_id = str(arguments.task_id).strip()
    if not task_id:
        raise ValueError("--task-id must not be blank")

    state_root = (
        Path(arguments.state_root).expanduser().resolve()
    )
    task_directory = _task_directory(
        state_root,
        task_id,
    )

    if not task_directory.is_dir():
        raise ValueError(
            "Autonomous task does not exist: "
            f"{task_id}"
        )

    lock_fd = acquire_autonomous_lock(
        task_directory
    )

    try:
        existing = load_autonomous_state(
            task_directory
        )

        if existing is None:
            raise ValueError(
                "Autonomous task does not exist: "
                f"{task_id}"
            )

        repository_path = (
            Path(
                existing.repository_path
            )
            .expanduser()
            .resolve()
        )

        _validate_repository(
            repository_path,
            require_clean=False,
        )

        # F1: shared deep validator gate.
        eligibility = evaluate_recovery_actions_deep(
            state=existing,
            task_directory=task_directory,
            repository_path=repository_path,
        )
        if "repair-requirement-authority" not in (
            eligibility.admissible_actions
        ):
            raise ValueError(
                "autonomous-repair-requirement-authority is not "
                "admissible: "
                + "; ".join(
                    eligibility.rejection_reasons(
                        "repair-requirement-authority"
                    )
                )
            )

        requirement_files = tuple(
            Path(str(item).strip())
            for item in (
                arguments.requirement_files or ()
            )
            if str(item).strip()
        )
        reference_files = tuple(
            Path(str(item).strip())
            for item in (
                arguments.requirement_references or ()
            )
            if str(item).strip()
        )

        result = repair_requirement_authority(
            state=existing,
            task_directory=task_directory,
            repository_path=repository_path,
            target_revision=(
                None
                if arguments.revision is None
                else str(arguments.revision).strip()
                or None
            ),
            requirement_paths=requirement_files,
            reference_paths=reference_files,
            approve_new_revision=bool(arguments.approve),
        )

        if arguments.json_output:
            print(
                json.dumps(
                    {
                        "recovery": (
                            "requirement_authority_repaired"
                        ),
                        "damage": result.record.damage,
                        "action": result.record.action,
                        "target_requirement_revision_id": (
                            result
                            .record
                            .target_requirement_revision_id
                        ),
                        "evidence_preserved": list(
                            result.record.evidence_preserved
                        ),
                        "compatibility_facts": list(
                            result.record.compatibility_facts
                        ),
                        "status": existing.status,
                        "detail": result.detail,
                    }
                )
            )
        else:
            print(
                f"Requirement authority repair "
                f"({result.record.damage} -> "
                f"{result.record.action}): {result.detail}"
            )

        _print_autonomous_outcome(
            existing,
            json_output=(
                arguments.json_output
            ),
            task_directory=task_directory,
        )
        return _autonomous_exit_code(
            existing
        )
    finally:
        release_autonomous_lock(
            lock_fd
        )


def _run_autonomous_status(
    arguments: argparse.Namespace,
) -> int:
    task_id = str(arguments.task_id).strip()
    state_root = Path(arguments.state_root).expanduser().resolve()
    task_directory = _task_directory(state_root, task_id)

    existing = load_autonomous_state(task_directory)
    if existing is None:
        raise ValueError(f"Autonomous task does not exist: {task_id}")

    _print_autonomous_outcome(
        existing,
        json_output=arguments.json_output,
        task_directory=task_directory,
        include_failure_classification=True,
    )

    return 0


def _print_autonomous_graph_diagnostics(
    *,
    task_id: str,
    task_directory: Path,
    authoritative_status: str,
    diagnostics: AutonomousGraphCheckpointDiagnostics,
    json_output: bool,
) -> None:
    """打印 checkpoint 只读诊断（A3 可观测性）。

    一致性结论仅为提示：checkpoint 是诊断证据，
    ``autonomous-state.json`` 才是任务权威（Phase 3E）。
    """

    latest = diagnostics.latest
    database_path = autonomous_graph_database_path(task_directory)

    consistent: bool | None = (
        None
        if latest is None
        else (
            latest["autonomous_state"].status
            == authoritative_status
        )
    )

    if json_output:
        payload: dict[str, object] = {
            "task_id": task_id,
            "database_path": str(database_path),
            "database_exists": diagnostics.database_exists,
            "checkpoint_count": diagnostics.checkpoint_count,
            "latest_checkpoint": (
                None
                if latest is None
                else {
                    "status": (
                        latest["autonomous_state"].status
                    ),
                    "next_action": latest["next_action"],
                    "reached_node": latest["reached_node"],
                    "loop_directive": latest["loop_directive"],
                    "stages_started": latest["stages_started"],
                }
            ),
            "authoritative_status": authoritative_status,
            "checkpoint_matches_authority": consistent,
        }
        print(
            json.dumps(
                payload,
                ensure_ascii=False,
                indent=2,
                default=str,
            )
        )
        return

    print(f"Autonomous graph diagnostics: {task_id}")
    print(
        "Checkpoint database: "
        f"{database_path} "
        f"({'exists' if diagnostics.database_exists else 'missing'})"
    )
    print(
        f"Checkpoint count: {diagnostics.checkpoint_count}"
    )

    if latest is None:
        print("Latest checkpoint: none")
    else:
        print(
            "Latest checkpoint: "
            f"status={latest['autonomous_state'].status}, "
            f"next_action={latest['next_action']}, "
            f"reached_node={latest['reached_node']}, "
            f"loop_directive={latest['loop_directive']}, "
            f"stages_started={latest['stages_started']}"
        )

    print(
        f"Authoritative state status: {authoritative_status}"
    )

    if consistent is None:
        print("Consistency: no checkpoint to compare")
    elif consistent:
        print(
            "Consistency: checkpoint status matches "
            "authoritative state"
        )
    else:
        print(
            "Consistency: checkpoint status differs from "
            "authoritative state (advisory only; checkpoints "
            "are diagnostic evidence, autonomous-state.json "
            "is the task authority)"
        )


def _run_autonomous_graph_status(
    arguments: argparse.Namespace,
) -> int:
    """autonomous-graph-status 命令：checkpoint 只读诊断（A3）。

    不获取任何锁、不写任何工件、不调用 Claude、不影响路由：
    checkpoint 是诊断证据（Phase 3E），权威永远是
    ``autonomous-state.json``。
    """

    task_id = str(arguments.task_id).strip()
    state_root = Path(arguments.state_root).expanduser().resolve()
    task_directory = _task_directory(state_root, task_id)

    authoritative = load_autonomous_state(task_directory)
    if authoritative is None:
        raise ValueError(
            f"Autonomous task does not exist: {task_id}"
        )

    diagnostics = inspect_autonomous_graph_checkpoints(
        task_id=task_id,
        database_path=autonomous_graph_database_path(
            task_directory
        ),
    )

    _print_autonomous_graph_diagnostics(
        task_id=task_id,
        task_directory=task_directory,
        authoritative_status=authoritative.status,
        diagnostics=diagnostics,
        json_output=arguments.json_output,
    )

    return 0


def _run_autonomous_answer(
    arguments: argparse.Namespace,
) -> int:
    """autonomous-answer 命令：提交人工回答。

    不获取主 autonomous.lock（主任务进程可能正持锁等待回答）。
    使用独立的 human-input.lock 保护 pending/response 操作。
    不修改目标仓库代码、不调用 Claude、不修改 budget usage。
    """
    task_id = str(arguments.task_id).strip()
    state_root = Path(arguments.state_root).expanduser().resolve()
    task_directory = _task_directory(state_root, task_id)
    message = str(arguments.message).strip()

    if not message:
        raise ValueError("message must not be empty")

    # 获取独立小锁
    lock_fd = acquire_human_input_lock(task_directory)

    try:
        # 读取当前 pending
        pending = load_pending_human_input(task_directory)
        if pending is None:
            raise ValueError(
                "No pending human input for this task. The task is not waiting for a decision."
            )

        # 封闭集答案约束（2.4 Step C，D2 裁决）：typed 决策的回答必须
        # 恰好命名一个选项 id。闭合选项集是"所有答案保持用户自有语义"
        # 的权威证明，集外自由文本不可采纳；在提交点即时拒绝，让操作者
        # 当场看到合法选项。
        typed = pending.typed_decision
        if typed is not None:
            valid_ids = tuple(option.id for option in typed.options)
            if message not in valid_ids:
                raise ValueError(
                    "This decision only accepts one of its closed option "
                    f"ids: {', '.join(valid_ids)}. "
                    f"Got {message!r}."
                )

        # 检查是否已有未消费 response
        existing_response = load_human_response(task_directory)
        overwrite = existing_response is not None

        # 创建匹配当前 pending 的 response
        response = make_human_response(
            request_id=pending.request_id,
            task_id=pending.task_id,
            message=message,
        )
        save_human_response(response, task_directory)

        if overwrite:
            print("Answer updated (previous unconsumed response replaced).")
        else:
            print("Answer submitted.")

        return 0
    finally:
        release_human_input_lock(lock_fd)


def _parse_requirement_assignments(
    values: list[str],
    *,
    option_name: str,
) -> dict[str, str]:
    """Parse repeated REQUIREMENT_ID=value CLI assignments."""

    result: dict[str, str] = {}

    for raw in values:
        requirement_id, separator, value = (
            raw.partition("=")
        )

        requirement_id = (
            requirement_id.strip()
        )
        value = value.strip()

        if (
            not separator
            or not requirement_id
            or not value
        ):
            raise ValueError(
                f"{option_name} must use "
                "REQUIREMENT_ID=value syntax; "
                f"got {raw!r}"
            )

        if requirement_id in result:
            raise ValueError(
                f"{option_name} contains duplicate "
                "Requirement ID: "
                f"{requirement_id}"
            )

        result[requirement_id] = value

    return result


def _print_human_verification_progress(
    response: HumanVerificationResponseDocument,
    *,
    expected_ids: frozenset[str],
) -> None:
    """Print incremental Human Verification progress for one HVRQ."""

    decided: dict[
        str,
        str,
    ] = {
        item.requirement_id: (
            item.status
        )
        for item in (
            response.responses
        )
    }

    verified = sum(
        1
        for status in (
            decided.values()
        )
        if status == "verified"
    )

    rejected = sum(
        1
        for status in (
            decided.values()
        )
        if status == "rejected"
    )

    deferred = sum(
        1
        for status in (
            decided.values()
        )
        if status == "deferred"
    )

    pending = len(
        expected_ids
        - decided.keys()
    )

    print(
        f"Request: "
        f"{response.request_id}"
    )

    print(
        f"Verified: {verified}"
    )

    print(
        f"Rejected: {rejected}"
    )

    print(
        f"Deferred: {deferred}"
    )

    print(
        f"Pending: {pending}"
    )


def _run_autonomous_verify(
    arguments: argparse.Namespace,
) -> int:
    """Submit one incremental Human Requirement verification response.

    This command is deliberately separate from autonomous-answer.

    It does not use pending-human-input.json, HumanResolution, DECISIONS.md,
    or HANDOFF.md. It only records the audit-bound Human Verification
    submission for the active HVRQ.

    The submission may decide any non-empty subset of the HVRQ
    Requirements; omitted Requirements remain unresolved. Each submitted
    Requirement must carry a matching --summary; summaries are never
    required for omitted Requirements.

    The task-level autonomous lock serializes this write against
    autonomous-resume.
    """

    task_id = str(
        arguments.task_id
    ).strip()

    state_root = (
        Path(
            arguments.state_root
        )
        .expanduser()
        .resolve()
    )

    task_directory = _task_directory(
        state_root,
        task_id,
    )

    if not task_directory.is_dir():
        raise ValueError(
            f"Autonomous task does not exist: "
            f"{task_id}"
        )

    raw_decisions = (
        _parse_requirement_assignments(
            list(arguments.decision),
            option_name="--decision",
        )
    )

    summaries = (
        _parse_requirement_assignments(
            list(arguments.summary),
            option_name="--summary",
        )
    )

    allowed_statuses: dict[
        str,
        HumanVerificationResponseStatus,
    ] = {
        "verified": "verified",
        "rejected": "rejected",
        "deferred": "deferred",
    }

    decisions: dict[
        str,
        HumanVerificationResponseStatus,
    ] = {}

    for (
        requirement_id,
        raw_status,
    ) in raw_decisions.items():
        status = (
            allowed_statuses.get(
                raw_status.lower()
            )
        )

        if status is None:
            raise ValueError(
                "--decision status must be "
                "'verified', 'rejected', or "
                f"'deferred' for "
                f"{requirement_id}; "
                f"got {raw_status!r}"
            )

        decisions[
            requirement_id
        ] = status

    lock_fd = acquire_autonomous_lock(
        task_directory
    )

    try:
        state = load_autonomous_state(
            task_directory
        )

        if state is None:
            raise ValueError(
                "Autonomous task state does "
                "not exist"
            )

        if state.task_id != task_id:
            raise ValueError(
                "Autonomous task state task_id "
                "does not match requested task"
            )

        if (
            state.status
            != "waiting_input"
            or state.pending_input_type
            != "requirement_verification"
        ):
            raise ValueError(
                "Task is not waiting for final "
                "Human Requirement verification"
            )

        audit_cycle = (
            state
            .pending_human_verification_cycle
        )

        if audit_cycle is None:
            raise ValueError(
                "Human Requirement verification "
                "waiting state has no exact "
                "Audit Cycle"
            )

        request = (
            load_human_verification_request(
                task_directory=(
                    task_directory
                ),
                audit_cycle=(
                    audit_cycle
                ),
                expected_task_id=(
                    task_id
                ),
            )
        )

        expected_ids = frozenset(
            item.requirement_id
            for item in (
                request.requirements
            )
        )

        decision_ids = frozenset(
            decisions
        )

        summary_ids = frozenset(
            summaries
        )

        unknown_ids = (
            decision_ids
            - expected_ids
        )

        if unknown_ids:
            raise ValueError(
                "--decision contains unknown "
                "HVRQ Requirement IDs; request "
                f"has {sorted(expected_ids)}, "
                f"got {sorted(unknown_ids)}"
            )

        missing_summaries = (
            decision_ids
            - summary_ids
        )

        if missing_summaries:
            raise ValueError(
                "--summary must be provided "
                "for every submitted "
                "Requirement; missing "
                f"{sorted(missing_summaries)}"
            )

        extra_summaries = (
            summary_ids
            - decision_ids
        )

        if extra_summaries:
            raise ValueError(
                "--summary must not contain "
                "Requirements without a "
                "--decision; got "
                f"{sorted(extra_summaries)}"
            )

        entries = tuple(
            HumanVerificationResponseEntry(
                requirement_id=(
                    requirement_id
                ),
                status=(
                    decisions[
                        requirement_id
                    ]
                ),
                summary=(
                    summaries[
                        requirement_id
                    ]
                ),
            )
            for requirement_id in (
                sorted(
                    decision_ids
                )
            )
        )

        response_path = (
            human_verification_response_path(
                task_directory,
                audit_cycle=(
                    audit_cycle
                ),
            )
        )

        existing = None

        if response_path.is_file():
            existing = (
                load_human_verification_response(
                    task_directory=(
                        task_directory
                    ),
                    audit_cycle=(
                        audit_cycle
                    ),
                    expected_task_id=(
                        task_id
                    ),
                )
            )

        if existing is not None:
            already_recorded = {
                item.requirement_id: item
                for item in (
                    existing.responses
                )
            }

            for entry in entries:
                recorded = (
                    already_recorded.get(
                        entry
                        .requirement_id
                    )
                )

                if recorded is None:
                    continue

                if (
                    recorded.status
                    != entry.status
                    or recorded.summary
                    != entry.summary
                ):
                    raise ValueError(
                        "Requirement "
                        f"{entry.requirement_id} "
                        "already has the recorded "
                        f"human decision "
                        f"'{recorded.status}' "
                        "and cannot be silently "
                        "rewritten to "
                        f"'{entry.status}'"
                    )

            if all(
                entry.requirement_id
                in already_recorded
                for entry in entries
            ):
                print(
                    "Human verification "
                    "submission already "
                    "recorded."
                )

                _print_human_verification_progress(
                    existing,
                    expected_ids=(
                        expected_ids
                    ),
                )

                return 0

        document = (
            HumanVerificationResponseDocument(
                request_id=(
                    request.request_id
                ),
                task_id=(
                    request.task_id
                ),
                audit_cycle=(
                    request.audit_cycle
                ),
                requirement_revision_id=(
                    request
                    .requirement_revision_id
                ),
                project_snapshot_id=(
                    request
                    .project_snapshot_id
                ),
                responses=entries,
                created_at=(
                    _utc_now_iso()
                ),
            )
        )

        cumulative = (
            persist_human_verification_response(
                task_directory=(
                    task_directory
                ),
                document=document,
            )
        )

        print(
            "Human verification submission "
            "recorded."
        )

        _print_human_verification_progress(
            cumulative,
            expected_ids=(
                expected_ids
            ),
        )

        print(
            "Run autonomous-resume to apply "
            "Human Evidence and continue "
            "through Verified Gate."
        )

        return 0

    finally:
        release_autonomous_lock(
            lock_fd
        )


def _run_start(
    arguments: argparse.Namespace,
) -> int:
    task_id = str(arguments.task_id).strip()
    state_root = Path(arguments.state_root).expanduser().resolve()
    task_directory = _task_directory(
        state_root,
        task_id,
    )
    database_path = task_directory / "checkpoints.sqlite3"

    persisted_state = load_task_state(
        task_id=task_id,
        database_path=database_path,
    )

    if persisted_state is not None:
        raise ValueError("Task already exists; use the resume command")

    repository_path = Path(arguments.repository).expanduser().resolve()

    base_commit = _validate_repository(
        repository_path,
        require_clean=True,
    )

    task_description = str(arguments.description).strip()

    if not task_description:
        raise ValueError("task description must not be blank")

    claude_executable = _resolve_claude_executable(arguments.claude_executable)

    task_directory.mkdir(
        parents=True,
        exist_ok=True,
    )

    runtime_context = _create_runtime_context(
        repository_path=repository_path,
        task_directory=task_directory,
        claude_executable=claude_executable,
    )

    outcome = run_task(
        task_id=task_id,
        database_path=database_path,
        runtime_context=runtime_context,
        repository_path=str(repository_path),
        task_description=task_description,
        base_commit=base_commit,
        recursion_limit=arguments.recursion_limit,
    )

    _print_outcome(
        outcome,
        database_path=database_path,
        logs_directory=task_directory / "logs",
        json_output=arguments.json_output,
    )

    return _exit_code(outcome)


def _run_resume(
    arguments: argparse.Namespace,
) -> int:
    task_id = str(arguments.task_id).strip()
    state_root = Path(arguments.state_root).expanduser().resolve()
    task_directory = _task_directory(
        state_root,
        task_id,
    )
    database_path = task_directory / "checkpoints.sqlite3"

    persisted_state = load_task_state(
        task_id=task_id,
        database_path=database_path,
    )

    if persisted_state is None:
        raise ValueError(f"Task does not exist: {task_id}")

    repository_path = Path(persisted_state["repository_path"]).expanduser().resolve()

    _validate_repository(
        repository_path,
        require_clean=False,
    )

    claude_executable = _resolve_claude_executable(arguments.claude_executable)

    runtime_context = _create_runtime_context(
        repository_path=repository_path,
        task_directory=task_directory,
        claude_executable=claude_executable,
    )

    outcome = run_task(
        task_id=task_id,
        database_path=database_path,
        runtime_context=runtime_context,
        recursion_limit=arguments.recursion_limit,
    )

    _print_outcome(
        outcome,
        database_path=database_path,
        logs_directory=task_directory / "logs",
        json_output=arguments.json_output,
    )

    return _exit_code(outcome)


def _run_status(
    arguments: argparse.Namespace,
) -> int:
    task_id = str(arguments.task_id).strip()
    state_root = Path(arguments.state_root).expanduser().resolve()
    task_directory = _task_directory(
        state_root,
        task_id,
    )
    database_path = task_directory / "checkpoints.sqlite3"

    persisted_state = load_task_state(
        task_id=task_id,
        database_path=database_path,
    )

    if persisted_state is None:
        raise ValueError(f"Task does not exist: {task_id}")

    outcome = TaskRunResult(
        state=persisted_state,
        resumed=True,
        invoked=False,
    )

    _print_outcome(
        outcome,
        database_path=database_path,
        logs_directory=task_directory / "logs",
        json_output=arguments.json_output,
    )

    return 0


def _run_retry(
    arguments: argparse.Namespace,
) -> int:
    task_id = str(arguments.task_id).strip()
    state_root = Path(arguments.state_root).expanduser().resolve()
    task_directory = _task_directory(
        state_root,
        task_id,
    )
    database_path = task_directory / "checkpoints.sqlite3"

    persisted_state = load_task_state(
        task_id=task_id,
        database_path=database_path,
    )

    if persisted_state is None:
        raise ValueError(f"Task does not exist: {task_id}")

    repository_path = Path(persisted_state["repository_path"]).expanduser().resolve()

    _validate_repository(
        repository_path,
        require_clean=False,
    )

    claude_executable = _resolve_claude_executable(arguments.claude_executable)

    runtime_context = _create_runtime_context(
        repository_path=repository_path,
        task_directory=task_directory,
        claude_executable=claude_executable,
    )

    outcome = retry_task(
        task_id=task_id,
        database_path=database_path,
        runtime_context=runtime_context,
        recursion_limit=arguments.recursion_limit,
    )

    _print_outcome(
        outcome,
        database_path=database_path,
        logs_directory=task_directory / "logs",
        json_output=arguments.json_output,
    )

    return _exit_code(outcome)


def _add_lookup_arguments(
    parser: argparse.ArgumentParser,
) -> None:
    parser.add_argument(
        "--task-id",
        required=True,
        help="Persistent task identifier",
    )
    parser.add_argument(
        "--state-root",
        type=Path,
        default=_default_state_root(),
        help=("Directory containing task databases and logs (default: %(default)s)"),
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="Print the final task summary as JSON",
    )


def _add_common_arguments(
    parser: argparse.ArgumentParser,
) -> None:
    _add_lookup_arguments(parser)
    parser.add_argument(
        "--claude-executable",
        help="Claude Code executable path or command name",
    )
    parser.add_argument(
        "--recursion-limit",
        type=int,
        default=100,
        help="Maximum LangGraph node transitions",
    )


def _add_continuous_arguments(
    parser: argparse.ArgumentParser,
) -> None:
    """Add continuous-run, stage-limit, and human-wait options."""
    parser.add_argument(
        "--continuous",
        action="store_true",
        default=False,
        help=(
            "Wait inline (up to --human-wait-minutes) for unresolved human "
            "decisions and apply the fallback at the deadline. Multi-phase "
            "lifecycle continuation (Stage -> Stage, plan exhaustion -> "
            "Completion Audit, Audit -> Repair, bounded recovery) is always "
            "on; see docs/autonomous-lifecycle.md"
        ),
    )
    parser.add_argument(
        "--max-stages",
        type=_positive_int,
        default=20,
        help=(
            "Maximum number of DISTINCT logical development stages that "
            "may be started in continuous mode. Re-development attempts "
            "of the same logical PLAN stage (bounded by the stage-local "
            "attempt budget) never consume this budget. "
            "(default: 20, must be >= 1)"
        ),
    )
    parser.add_argument(
        "--human-wait-minutes",
        type=_positive_int,
        default=15,
        help=(
            "Minutes to wait for human decision before using fallback (default: 15, must be >= 1)"
        ),
    )


def _resolve_autonomous_effort(
    requested: str | None,
    persisted: str = DEFAULT_BACKEND_EFFORT,
) -> str:
    """Resolve start/resume effort without hidden defaults."""
    if requested is not None:
        return requested

    return persisted


def _add_context_guard_arguments(
    parser: argparse.ArgumentParser,
    *,
    resume: bool,
) -> None:
    """Add context-size monitoring options.

    Start commands receive concrete defaults. Resume commands use ``None``
    defaults so persisted task settings remain authoritative unless explicitly
    overridden.

    The default observation source is provider-agnostic: model usage carried
    on the Claude stream (token thresholds).  ``--context-metrics-file``
    opts a task into the external shim NDJSON source (byte thresholds)
    instead.
    """
    if resume:
        enabled_group = parser.add_mutually_exclusive_group()
        enabled_group.add_argument(
            "--context-guard",
            action="store_true",
            dest="context_guard",
            default=None,
            help="Enable context-size monitoring for this resumed task",
        )
        enabled_group.add_argument(
            "--no-context-guard",
            action="store_false",
            dest="context_guard",
            help="Disable persisted context-size monitoring",
        )
        default_metrics: Path | None = None
        default_warning: int | None = None
        default_hard: int | None = None
        default_window_tokens: int | None = None
        default_warning_tokens: int | None = None
        default_hard_tokens: int | None = None
        default_poll: float | None = None
    else:
        parser.add_argument(
            "--context-guard",
            action="store_true",
            default=False,
            help=(
                "Monitor request context size and rotate to a fresh-session "
                "finalizer before the configured hard limit"
            ),
        )
        default_metrics = None
        default_warning = _DEFAULT_CONTEXT_WARNING_BYTES
        default_hard = _DEFAULT_CONTEXT_HARD_LIMIT_BYTES
        default_window_tokens = DEFAULT_CONTEXT_WINDOW_TOKENS
        default_warning_tokens = DEFAULT_CONTEXT_WARNING_TOKENS
        default_hard_tokens = DEFAULT_CONTEXT_HARD_LIMIT_TOKENS
        default_poll = _DEFAULT_CONTEXT_POLL_SECONDS

    parser.add_argument(
        "--context-metrics-file",
        type=Path,
        default=default_metrics,
        help=(
            "Opt-in external shim NDJSON request metrics file (byte "
            "thresholds). When omitted, monitoring uses provider-reported "
            "model usage from the Claude stream (token thresholds)"
        ),
    )
    parser.add_argument(
        "--context-warning-bytes",
        type=_positive_int,
        default=default_warning,
        help=(
            "Shim-source request body size that changes health to "
            f"context_warning (start default: {_DEFAULT_CONTEXT_WARNING_BYTES})"
        ),
    )
    parser.add_argument(
        "--context-hard-limit-bytes",
        type=_positive_int,
        default=default_hard,
        help=(
            "Shim-source request body size that stops the current session "
            "and starts a fresh finalizer "
            f"(start default: {_DEFAULT_CONTEXT_HARD_LIMIT_BYTES})"
        ),
    )
    parser.add_argument(
        "--context-window-tokens",
        type=_positive_int,
        default=default_window_tokens,
        help=(
            "Model context window the token thresholds are sized against "
            f"(start default: {DEFAULT_CONTEXT_WINDOW_TOKENS})"
        ),
    )
    parser.add_argument(
        "--context-warning-tokens",
        type=_positive_int,
        default=default_warning_tokens,
        help=(
            "Per-request context tokens (input + cache read + cache "
            "creation) that change health to context_warning "
            f"(start default: {DEFAULT_CONTEXT_WARNING_TOKENS} = 70%% of "
            f"{DEFAULT_CONTEXT_WINDOW_TOKENS})"
        ),
    )
    parser.add_argument(
        "--context-hard-limit-tokens",
        type=_positive_int,
        default=default_hard_tokens,
        help=(
            "Per-request context tokens that stop the current session and "
            "start a fresh finalizer "
            f"(start default: {DEFAULT_CONTEXT_HARD_LIMIT_TOKENS} = 85%% of "
            f"{DEFAULT_CONTEXT_WINDOW_TOKENS})"
        ),
    )
    parser.add_argument(
        "--context-poll-seconds",
        type=_positive_float,
        default=default_poll,
        help=(
            "Metrics polling interval while Claude is running "
            f"(start default: {_DEFAULT_CONTEXT_POLL_SECONDS})"
        ),
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="long-agent",
        description=("Run or resume a persistent Claude Code task"),
    )

    commands = parser.add_subparsers(
        dest="command",
        required=True,
    )

    start_parser = commands.add_parser(
        "start",
        help="Create and run a new task",
    )
    _add_common_arguments(start_parser)
    start_parser.add_argument(
        "--repository",
        required=True,
        type=Path,
        help="Clean Git repository to modify",
    )
    start_parser.add_argument(
        "--description",
        required=True,
        help="Programming task description",
    )

    resume_parser = commands.add_parser(
        "resume",
        help="Resume an existing task",
    )
    _add_common_arguments(resume_parser)

    status_parser = commands.add_parser(
        "status",
        help="Show a persisted task without running it",
    )
    _add_lookup_arguments(status_parser)

    retry_parser = commands.add_parser(
        "retry",
        help="Retry a safely retryable blocked task",
    )
    _add_common_arguments(retry_parser)

    # ── Autonomous mode commands ──
    autonomous_start_parser = commands.add_parser(
        "autonomous-start",
        help=(
            "Start a fully autonomous Claude task "
            "(legacy start by default; add --requirement-file for a "
            "vNext authoritative-requirement start)"
        ),
        description=(
            "Start a fully autonomous Claude task. "
            "Without --requirement-file this is a legacy start: a "
            "task_complete STAGE_RESULT may close the whole task. "
            "With one or more --requirement-file arguments this is a "
            "vNext authoritative-requirement start: the Controller "
            "validates the Requirement Contract, freezes an immutable "
            "Requirement Revision and explicitly activates it before "
            "Development begins; development task_complete then only "
            "requests the Controller completion audit, and final "
            "completion is granted exclusively by the Controller "
            "Completion Authority. Optional --requirement-reference "
            "arguments add authoritative reference sources (binding "
            "supporting specification) to the same frozen revision; they "
            "never create tracked Requirements and require at least one "
            "--requirement-file."
        ),
    )
    _add_lookup_arguments(autonomous_start_parser)
    autonomous_start_parser.add_argument(
        "--repository",
        required=True,
        type=Path,
        help="Clean Git repository to modify",
    )
    autonomous_start_parser.add_argument(
        "--requirement-file",
        action="append",
        dest="requirement_files",
        metavar="REPO_RELATIVE_PATH",
        default=None,
        help=(
            "Authoritative Requirement CONTRACT Markdown file, relative to "
            "the repository root. Must satisfy the strict Requirement "
            "Contract ('### <ID> — <Title>' blocks with Required / "
            "Verification / Requirement fields); its Requirement IDs are "
            "parsed, tracked, and verified one by one. Repeatable; at least "
            "one contract file declares a vNext authoritative-requirement "
            "start. The Controller validates, freezes and explicitly "
            "activates the revision before Development; failure stops the "
            "start before any Claude invocation. Implies --persistent-plan. "
            "Without this argument the task keeps legacy completion "
            "semantics. Distinct from --requirement-reference, which is a "
            "supporting specification and never creates Requirements."
        ),
    )
    autonomous_start_parser.add_argument(
        "--requirement-reference",
        action="append",
        dest="requirement_references",
        metavar="REPO_RELATIVE_PATH",
        default=None,
        help=(
            "Authoritative REFERENCE Markdown file, relative to the "
            "repository root. Repeatable. A reference is a binding "
            "supporting specification (for example a UI spec or acceptance "
            "note): it is frozen, hashed, and drift-protected exactly like "
            "a Requirement Contract, and it is supplied to the Auditor as "
            "authoritative interpretation/acceptance context. It is NOT a "
            "Requirement Contract: ordinary Markdown headings are legal, no "
            "Requirement blocks are required, and it can never create a "
            "Requirement ID or change Required/Verification authority. "
            "Requires at least one --requirement-file; supplying references "
            "without a Requirement Contract is an explicit error."
        ),
    )
    autonomous_start_description_group = autonomous_start_parser.add_mutually_exclusive_group(
        required=True,
    )
    autonomous_start_description_group.add_argument(
        "--description",
        help="Programming task description",
    )
    autonomous_start_description_group.add_argument(
        "--task-file",
        help="Path to a file containing the task description",
    )
    autonomous_start_parser.add_argument(
        "--claude-executable",
        help="Claude Code executable path or command name",
    )
    autonomous_start_parser.add_argument(
        "--max-turns",
        type=_positive_int,
        default=40,
        help=(
            "Legacy Development fuse and fallback for tasks without an "
            "approved PLAN execution_policy (default: 40, must be >= 1). "
            "A new persistent PLAN proposes its own reviewed Development "
            "fuse; use autonomous-resume --max-turns for an explicit override"
        ),
    )
    autonomous_start_parser.add_argument(
        "--effort",
        choices=default_backend_effort_levels(),
        default=DEFAULT_BACKEND_EFFORT,
        help=("Claude Code effort level (default: %(default)s)"),
    )
    autonomous_start_parser.add_argument(
        "--max-audit-repair-rounds",
        type=_positive_int,
        default=DEFAULT_MAX_AUDIT_REPAIR_ROUNDS,
        help=(
            "Controller-owned hard limit on autonomous Audit -> Repair "
            "rounds for vNext tasks (default: %(default)s, must be >= 1). "
            "The value is persisted at task creation; autonomous-resume "
            "cannot raise it, and models cannot modify it. When the limit "
            "is reached with Required blockers, the task escalates to "
            "HUMAN_REQUIRED(repair_limit_reached)."
        ),
    )
    autonomous_start_parser.add_argument(
        "--persistent-plan",
        action="store_true",
        default=False,
        help=(
            "Run a read-only planning invocation that proposes "
            "docs/agent/PLAN.json and its Development fuse, then stop at "
            "blocking human approval before any implementation stage"
        ),
    )
    _add_continuous_arguments(autonomous_start_parser)
    _add_context_guard_arguments(autonomous_start_parser, resume=False)

    autonomous_intervene_parser = commands.add_parser(
        "autonomous-intervene",
        help=(
            "Record free-form human guidance and "
            "authorize safe workflow continuation"
        ),
    )
    _add_lookup_arguments(
        autonomous_intervene_parser
    )
    autonomous_intervene_parser.add_argument(
        "--message",
        required=True,
        help=(
            "Free-form human guidance preserved "
            "verbatim for the next autonomy epoch"
        ),
    )

    autonomous_fresh_audit_parser = commands.add_parser(
        "autonomous-fresh-audit",
        help=(
            "Explicitly replace "
            "HUMAN_REQUIRED(audit_protocol_failed) "
            "with a fresh vNext Audit Cycle"
        ),
    )
    _add_lookup_arguments(
        autonomous_fresh_audit_parser
    )

    autonomous_apply_requirements_parser = commands.add_parser(
        "autonomous-apply-requirements",
        help=(
            "Explicitly apply a human-supplied complete Requirement "
            "source set while stopped at "
            "HUMAN_REQUIRED(requirement_revision_required)"
        ),
    )
    _add_lookup_arguments(
        autonomous_apply_requirements_parser
    )
    autonomous_apply_requirements_parser.add_argument(
        "--requirement-file",
        action="append",
        dest="requirement_files",
        metavar="REPO_RELATIVE_PATH",
        default=None,
        help=(
            "Authoritative Requirement CONTRACT Markdown file, relative "
            "to the repository root; repeatable; at least one is "
            "required. The supplied set is the complete new authoritative "
            "source set (paths may be added or removed relative to the "
            "previous revision). Same contract rules as "
            "autonomous-start --requirement-file."
        ),
    )
    autonomous_apply_requirements_parser.add_argument(
        "--requirement-reference",
        action="append",
        dest="requirement_references",
        metavar="REPO_RELATIVE_PATH",
        default=None,
        help=(
            "Authoritative REFERENCE Markdown file, relative to the "
            "repository root; repeatable; optional. Same semantics as "
            "autonomous-start --requirement-reference."
        ),
    )

    autonomous_resume_parser = commands.add_parser(
        "autonomous-resume",
        help=("Resume a paused, blocked, or stale-running autonomous Claude task"),
    )
    _add_lookup_arguments(autonomous_resume_parser)
    autonomous_resume_parser.add_argument(
        "--claude-executable",
        help="Claude Code executable path or command name",
    )
    autonomous_resume_parser.add_argument(
        "--max-turns",
        type=_positive_int,
        default=None,
        help=(
            "Override the persisted maximum Claude turns per segment "
            "(default: reuse task setting, must be >= 1)"
        ),
    )
    autonomous_resume_parser.add_argument(
        "--effort",
        choices=default_backend_effort_levels(),
        default=None,
        help=(
            "Override the persisted Claude Code effort "
            "(default: reuse task setting)"
        ),
    )
    autonomous_resume_parser.add_argument(
        "--human-diagnosis",
        default=None,
        help=(
            "Optional non-authoritative human diagnosis supplied "
            "to a failed current-stage retry"
        ),
    )
    autonomous_resume_parser.add_argument(
        "--reverify-current-stage",
        action="store_true",
        default=False,
        help=(
            "Re-run the current PLAN stage verifier and structured "
            "finalizer without running Development Claude"
        ),
    )
    _add_continuous_arguments(autonomous_resume_parser)
    _add_context_guard_arguments(autonomous_resume_parser, resume=True)

    autonomous_revise_plan_parser = commands.add_parser(
        "autonomous-revise-plan",
        help=(
            "Explicitly request a read-only PLAN revision proposal after "
            "HUMAN_REQUIRED(development_blocked)"
        ),
        description=(
            "Use an explicit human diagnosis to request a fresh read-only "
            "Planning proposal for the exhausted current PLAN stage. The "
            "Controller publishes the proposal for human review but does not "
            "approve it, apply PLAN.json, or run Development."
        ),
    )
    _add_lookup_arguments(
        autonomous_revise_plan_parser
    )
    autonomous_revise_plan_parser.add_argument(
        "--diagnosis",
        required=True,
        help=(
            "Explicit human diagnosis explaining why the exhausted current "
            "stage should be semantically revised"
        ),
    )
    autonomous_revise_plan_parser.add_argument(
        "--claude-executable",
        help=(
            "Claude Code executable path or command name"
        ),
    )
    autonomous_revise_plan_parser.add_argument(
        "--max-turns",
        type=_positive_int,
        default=40,
        help=(
            "Maximum turns for the read-only Planning invocation "
            "(default: 40, must be >= 1)"
        ),
    )
    autonomous_revise_plan_parser.add_argument(
        "--effort",
        choices=default_backend_effort_levels(),
        default=None,
        help=(
            "Override the persisted Claude Code effort for this Planning "
            "invocation (default: reuse task setting)"
        ),
    )

    autonomous_status_parser = commands.add_parser(
        "autonomous-status",
        help="Show autonomous task status without invoking Claude",
    )
    _add_lookup_arguments(autonomous_status_parser)

    autonomous_revise_verification_parser = (
        commands.add_parser(
            "autonomous-revise-verification",
            help=(
                "Repair an invalid current-stage verification "
                "definition after "
                "HUMAN_REQUIRED(verification_infrastructure_unresolved)"
            ),
            description=(
                "Two-phase human-approved repair of the authoritative "
                "verification definition. Default: validate durable "
                "definition-failure evidence, preflight the candidate "
                "commands, and persist one immutable proposal. With "
                "--approve --proposal-id: apply the approved proposal "
                "as a bounded single-field PLAN revision (only the "
                "bound stage's verification_commands change; history "
                "and attempts are preserved), clear only the obsolete "
                "boundary, and resume at verification — never "
                "Development."
            ),
        )
    )
    _add_lookup_arguments(
        autonomous_revise_verification_parser
    )
    autonomous_revise_verification_parser.add_argument(
        "--command",
        dest="commands",
        action="append",
        default=None,
        metavar="COMMAND",
        help=(
            "Candidate verification command for the bound stage. "
            "Repeatable; at least one is required in the propose "
            "phase. Must pass the canonical no-execution preflight "
            "(no shell operators, no blocked executables, allowed "
            "git subcommands only)."
        ),
    )
    autonomous_revise_verification_parser.add_argument(
        "--justification",
        default=None,
        help=(
            "Explicit human justification for the new verification "
            "definition (required in the propose phase)"
        ),
    )
    autonomous_revise_verification_parser.add_argument(
        "--approve",
        action="store_true",
        default=False,
        help=(
            "Apply the explicitly approved proposal named by "
            "--proposal-id instead of proposing"
        ),
    )
    autonomous_revise_verification_parser.add_argument(
        "--proposal-id",
        default=None,
        help=(
            "The VREV-… proposal id to apply (required with "
            "--approve)"
        ),
    )

    autonomous_repair_verification_recovery_parser = (
        commands.add_parser(
            "autonomous-repair-verification-recovery",
            help=(
                "Mechanically reconstruct "
                "HUMAN_REQUIRED(verification_recovery_state_invalid) "
                "from durable evidence"
            ),
            description=(
                "Reconstruct the invalid verification recovery state "
                "using only durable PLAN, preflight/result, attempt, "
                "and replay evidence: apply a trusted terminal result, "
                "safely rerun a launched attempt through the bounded "
                "recovery budget, release stale or orphaned pointers, "
                "reclassify provable definition failures, and report "
                "already-applied replays. Contradictory evidence "
                "persists a structured human-choice request and keeps "
                "the hard stop. Repeated repair is idempotent."
            ),
        )
    )
    _add_lookup_arguments(
        autonomous_repair_verification_recovery_parser
    )

    reconcile_plan_parser = commands.add_parser(
        "autonomous-reconcile-plan-state",
        help=(
            "Reconcile valid PLAN/state mirrors that disagree, "
            "deriving authority field-by-field from durable evidence"
        ),
        description=(
            "Reconcile a valid PLAN.json and autonomous-state.json "
            "that disagree: the immutable plan-revision history owns "
            "the document, the PLAN owns progress mirrors, the "
            "attempt/replay ledger owns attempt lower bounds, and "
            "Controller routing rules own continuation facts. "
            "Conflicting credible histories fail closed to a "
            "structured human choice."
        ),
    )
    _add_lookup_arguments(reconcile_plan_parser)

    recover_plan_parser = commands.add_parser(
        "autonomous-recover-plan",
        help=(
            "Recover a missing, unparsable, or schema-invalid PLAN "
            "from validated durable sources"
        ),
        description=(
            "Recover the authoritative PLAN.json in preference "
            "order: the validated pre-call runtime snapshot, the "
            "newest validated immutable prior revision (plan "
            "revision audit or repair application intent), or a "
            "bounded human-approved complete candidate supplied via "
            "--plan-file and applied only with --approve. The "
            "recovered document preserves its source's runtime "
            "history; state mirrors are re-derived mechanically. "
            "With no mechanical source, a structured human choice "
            "is required. The command also resolves a blocked "
            "graph diagnosis when the PLAN is valid but has no "
            "ready stage."
        ),
    )
    _add_lookup_arguments(recover_plan_parser)
    recover_plan_parser.add_argument(
        "--plan-file",
        default=None,
        help=(
            "Path to a complete candidate PLAN.json document "
            "(strict schema; task_id must match)"
        ),
    )
    recover_plan_parser.add_argument(
        "--approve",
        action="store_true",
        default=False,
        help=(
            "Explicitly approve applying the human-supplied "
            "candidate when no mechanical recovery source exists"
        ),
    )

    repair_requirement_authority_parser = (
        commands.add_parser(
            "autonomous-repair-requirement-authority",
            help=(
                "Repair a corrupt Requirement authority "
                "(pointer or frozen revision) from validated "
                "frozen evidence only"
            ),
            description=(
                "Explicit repair path for "
                "blocked(requirement_revision_invalid): rebuild "
                "requirements/active.json from a human-selected "
                "validated frozen revision (--revision REQREV-NNNNNN, "
                "also serving as an explicit rollback), or freeze and "
                "activate a complete new revision from an explicitly "
                "supplied human source set (--requirement-file, "
                "repo-relative, plus optional --requirement-reference, "
                "applied only with --approve). Damaged authority is "
                "preserved as evidence; Requirement truth is never "
                "inferred from product code, model prose, PLAN, or a "
                "partial manifest; PLAN compatibility is checked after "
                "the change (provenance only, never a gate)."
            ),
        )
    )
    _add_lookup_arguments(
        repair_requirement_authority_parser
    )
    repair_requirement_authority_parser.add_argument(
        "--revision",
        default=None,
        help=(
            "Validated frozen revision id to rebuild the active "
            "pointer from (REQREV-NNNNNN)"
        ),
    )
    repair_requirement_authority_parser.add_argument(
        "--requirement-file",
        action="append",
        dest="requirement_files",
        metavar="REPO_RELATIVE_PATH",
        default=None,
        help=(
            "Authoritative Requirement CONTRACT Markdown file, "
            "relative to the repository root (repeatable; used only "
            "with --approve to freeze a complete new revision)"
        ),
    )
    repair_requirement_authority_parser.add_argument(
        "--requirement-reference",
        action="append",
        dest="requirement_references",
        metavar="REPO_RELATIVE_PATH",
        default=None,
        help=(
            "Authoritative reference source, relative to the "
            "repository root (repeatable)"
        ),
    )
    repair_requirement_authority_parser.add_argument(
        "--approve",
        action="store_true",
        default=False,
        help=(
            "Explicitly approve freezing and activating the new "
            "revision from the supplied source set"
        ),
    )

    autonomous_graph_status_parser = commands.add_parser(
        "autonomous-graph-status",
        help=(
            "Show read-only LangGraph checkpoint "
            "diagnostics for an autonomous task"
        ),
    )
    _add_lookup_arguments(autonomous_graph_status_parser)

    autonomous_answer_parser = commands.add_parser(
        "autonomous-answer",
        help="Submit a human answer to a pending decision",
    )
    autonomous_answer_parser.add_argument(
        "--task-id",
        required=True,
        help="Persistent task identifier",
    )
    autonomous_answer_parser.add_argument(
        "--state-root",
        type=Path,
        default=_default_state_root(),
        help=("Directory containing task databases and logs (default: %(default)s)"),
    )
    autonomous_answer_parser.add_argument(
        "--message",
        required=True,
        help="Human answer message",
    )

    autonomous_verify_parser = commands.add_parser(
        "autonomous-verify",
        help=(
            "Submit Human Requirement "
            "verification decisions for the "
            "active HVRQ"
        ),
    )
    autonomous_verify_parser.add_argument(
        "--task-id",
        required=True,
        help="Persistent task identifier",
    )
    autonomous_verify_parser.add_argument(
        "--state-root",
        type=Path,
        default=_default_state_root(),
        help=(
            "Directory containing autonomous "
            "task state (default: %(default)s)"
        ),
    )
    autonomous_verify_parser.add_argument(
        "--decision",
        action="append",
        required=True,
        metavar="REQUIREMENT_ID=STATUS",
        help=(
            "Human verdict for one HVRQ "
            "Requirement; STATUS is verified, "
            "rejected, or deferred. May be "
            "repeated for one or more "
            "Requirements; the submission "
            "does not have to cover the "
            "whole HVRQ, and omitted "
            "Requirements remain unresolved."
        ),
    )
    autonomous_verify_parser.add_argument(
        "--summary",
        action="append",
        required=True,
        metavar="REQUIREMENT_ID=TEXT",
        help=(
            "Human verification summary for "
            "one Requirement included in this "
            "submission; each submitted "
            "--decision must have exactly one "
            "matching --summary. Summaries "
            "are not required for omitted "
            "Requirements."
        ),
    )

    return parser


def main(
    argv: Sequence[str] | None = None,
) -> int:
    parser = build_parser()
    arguments = parser.parse_args(argv)

    try:
        recursion_limit = getattr(
            arguments,
            "recursion_limit",
            None,
        )

        if recursion_limit is not None and recursion_limit <= 0:
            raise ValueError("recursion-limit must be greater than zero")

        if arguments.command == "start":
            return _run_start(arguments)

        if arguments.command == "resume":
            return _run_resume(arguments)

        if arguments.command == "status":
            return _run_status(arguments)

        if arguments.command == "retry":
            return _run_retry(arguments)

        if arguments.command == "autonomous-start":
            return _run_autonomous_start(arguments)

        if arguments.command == "autonomous-intervene":
            return _run_autonomous_intervene(arguments)

        if arguments.command == "autonomous-fresh-audit":
            return _run_autonomous_fresh_audit(arguments)

        if arguments.command == "autonomous-apply-requirements":
            return _run_autonomous_apply_requirements(arguments)

        if arguments.command == "autonomous-resume":
            return _run_autonomous_resume(arguments)

        if arguments.command == "autonomous-revise-plan":
            return _run_autonomous_revise_plan(arguments)

        if (
            arguments.command
            == "autonomous-revise-verification"
        ):
            return _run_autonomous_revise_verification(
                arguments
            )

        if (
            arguments.command
            == "autonomous-repair-verification-recovery"
        ):
            return (
                _run_autonomous_repair_verification_recovery(
                    arguments
                )
            )

        if (
            arguments.command
            == "autonomous-reconcile-plan-state"
        ):
            return _run_plan_recovery_command(
                arguments,
                mode="reconcile-plan-state",
            )

        if arguments.command == "autonomous-recover-plan":
            return _run_plan_recovery_command(
                arguments,
                mode="recover-plan",
            )

        if (
            arguments.command
            == "autonomous-repair-requirement-authority"
        ):
            return (
                _run_autonomous_repair_requirement_authority(
                    arguments
                )
            )

        if arguments.command == "autonomous-status":
            return _run_autonomous_status(arguments)

        if arguments.command == "autonomous-graph-status":
            return _run_autonomous_graph_status(arguments)

        if arguments.command == "autonomous-answer":
            return _run_autonomous_answer(arguments)

        if arguments.command == "autonomous-verify":
            return _run_autonomous_verify(arguments)

        raise RuntimeError(f"Unsupported command: {arguments.command}")
    except (
        OSError,
        RuntimeError,
        ValueError,
        HumanInputLockAcquireError,
    ) as exc:
        print(
            f"long-agent: {exc}",
            file=sys.stderr,
        )
        return 2
