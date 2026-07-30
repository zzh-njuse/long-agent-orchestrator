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

from long_agent_orchestrator.autonomous_graph import AutonomousLoopDirective
from long_agent_orchestrator.autonomous_graph_handlers import (
    create_autonomous_runtime_action_handlers,
)
from long_agent_orchestrator.autonomous_graph_store import (
    run_autonomous_graph_control_step,
)
from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanError,
    AutonomousPlanStage,
    all_plan_stages_completed,
    autonomous_plan_path,
    begin_plan_stage,
    bootstrap_plan_contract,
    clear_plan_runtime_snapshot,
    completed_plan_stage_count,
    finish_plan_stage,
    get_plan_stage,
    load_autonomous_plan,
    load_plan_runtime_snapshot,
    next_ready_plan_stage,
    normalize_bootstrap_plan,
    plan_stage_context,
    restore_plan_runtime_snapshot,
    save_autonomous_plan,
    save_plan_runtime_snapshot,
)
from long_agent_orchestrator.autonomous_runtime import (
    AutonomousInvocationContext,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousLockAcquireError,
    AutonomousState,
    acquire_autonomous_lock,
    load_autonomous_state,
    release_autonomous_lock,
    save_autonomous_state,
)
from long_agent_orchestrator.budget import EFFECT_FIRST_LIMITS
from long_agent_orchestrator.budgeted_claude_runner import (
    BudgetedClaudeRunner,
    BudgetedRunResult,
)
from long_agent_orchestrator.context_guard import (
    ContextGuardConfig,
    ContextMetricsMonitor,
)
from long_agent_orchestrator.effort import (
    CLAUDE_EFFORT_LEVELS,
    DEFAULT_CLAUDE_EFFORT,
    ClaudeEffort,
)
from long_agent_orchestrator.handoff_docs import (
    DevDocsSnapshot,
    HandoffValidationError,
    HandoffValidationResult,
    clear_stage_snapshot,
    create_all_dev_docs,
    load_stage_snapshot,
    save_stage_snapshot,
    take_dev_docs_snapshot,
    try_repair_handoff_protocol,
    validate_handoff,
)
from long_agent_orchestrator.human_input import (
    HumanInputLockAcquireError,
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
)
from long_agent_orchestrator.permissions import (
    AUTONOMOUS_ALLOWED_TOOLS,
    AUTONOMOUS_PERMISSION_MODE,
)
from long_agent_orchestrator.plan_revision_resolution import (
    apply_plan_revision_resolution,
    prepare_plan_revision_recovery_state,
)
from long_agent_orchestrator.plan_revision_runtime import (
    process_plan_revision_request,
)
from long_agent_orchestrator.stage_result import (
    StageResultDocument,
    StageResultSnapshot,
    take_stage_result_snapshot,
)
from long_agent_orchestrator.stage_runner import (
    NO_MARKER_RESULT,
    STAGE_COMPLETE_RESULT,
    StageResult,
    completion_audit_prompt,
    new_stage_prompt,
    recovery_prompt,
    resolve_stage_result_from_json,
    stage_guardrails,
    update_state_after_stage,
)
from long_agent_orchestrator.task_launcher import (
    TaskRunResult,
    retry_task,
    run_task,
)
from long_agent_orchestrator.task_runtime import TaskRuntimeContext
from long_agent_orchestrator.task_store import load_task_state
from long_agent_orchestrator.timeouts import (
    IDLE_ACTIVITY_TIMEOUT_SECONDS,
    WRITE_CLAUDE_TIMEOUT_SECONDS,
)
from long_agent_orchestrator.transient_api_retry import (
    is_transient_api_failure,
)
from long_agent_orchestrator.verification import (
    VerificationResultJsonError,
    VerificationResultSchemaError,
    load_verification_result,
    run_verification_commands,
    save_verification_result,
)

_GIT_TIMEOUT_SECONDS = 30
_FINALIZER_MAX_TURNS = 30
_DEFAULT_CONTEXT_WARNING_BYTES = 400_000
_DEFAULT_CONTEXT_HARD_LIMIT_BYTES = 520_000
_DEFAULT_CONTEXT_POLL_SECONDS = 2.0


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
        raise argparse.ArgumentTypeError(
            f"must be a positive integer >= 1, got {value!r}"
        )
    return ivalue


def _positive_float(value: str) -> float:
    """argparse 类型：正浮点数（> 0）。"""
    fvalue = float(value)
    if fvalue <= 0:
        raise argparse.ArgumentTypeError(
            f"must be a positive number > 0, got {value!r}"
        )
    return fvalue


def _default_context_metrics_file() -> Path:
    return (
        Path.home()
        / ".local"
        / "share"
        / "nvidia-model-shim"
        / "request-metrics.ndjson"
    )


def _positive_int_or_none(value: str) -> int | None:
    """argparse 类型：正整数或 'none'/None。

    用于 --max-stages 等可选正整数参数。
    """
    if value.lower() in ("none", "null"):
        return None
    ivalue = int(value)
    if ivalue < 1:
        raise argparse.ArgumentTypeError(
            f"must be a positive integer >= 1, got {value!r}"
        )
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

    runner = BudgetedClaudeRunner(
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


def _print_autonomous_outcome(
    state: AutonomousState,
    *,
    json_output: bool,
    task_directory: Path | None = None,
) -> None:
    """打印自主任务结果。

    当 task_directory 不为 None 且存在 pending-human-input.json 时，
    额外显示人工决策等待信息。
    当状态为 waiting_input 时也显示决策等待信息。
    """
    # 读取 pending 信息
    pending = None
    if task_directory is not None:
        pending = load_pending_human_input(task_directory)

    if json_output:
        payload = state.model_dump(mode="json")
        payload["health"] = _autonomous_health(state)
        payload["active_process_alive"] = _pid_is_alive(state.active_call_pid)
        payload["active_runtime_seconds"] = _active_call_runtime_seconds(state)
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
    print(f"Health: {_autonomous_health(state)}")
    print(f"Stage count: {state.stage_count}")
    print(f"Segments: {state.segment_count}")
    print(f"Call attempts: {state.active_call_sequence}")
    print(f"Generation: {state.session_generation}")
    print(f"Session: {state.claude_session_id or '-'}")
    print(f"Handoff ready: {state.handoff_ready}")
    print(f"Persistent plan: {state.plan_required}")
    if state.plan_required:
        print(
            "Plan progress: "
            f"{state.completed_plan_stages}/{state.plan_stage_count or '-'}"
        )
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
    retry_delays = (
        ", ".join(
            f"{delay:g}"
            for delay in state.last_call_retry_delays_seconds
        )
        or "-"
    )
    print(f"Retry delays: {retry_delays}")

    print(f"Recovery required: {state.recovery_required}")
    print(
        "Recovery attempts: "
        f"{state.recovery_attempt_count}/2"
    )
    print(
        "Recovery last failure: "
        f"{state.recovery_last_failure or '-'}"
    )

    print(f"Context guard: {state.context_guard_enabled}")
    if state.context_guard_enabled:
        print(f"Context metrics: {state.context_metrics_file or '-'}")
        print(
            "Context thresholds: "
            f"warning={state.context_warning_bytes:,} bytes, "
            f"hard={state.context_hard_limit_bytes:,} bytes"
        )
        print(f"Context rotations: {state.context_rotation_count}")
        if state.latest_request_body_bytes is not None:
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
        last_turns = (
            state.last_call_num_turns
            if state.last_call_num_turns is not None
            else "-"
        )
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

    # 决策来源
    if state.last_decision_source is not None:
        print(f"Human decision source: {state.last_decision_source}")


def _autonomous_exit_code(state: AutonomousState) -> int:
    """自主任务的退出码。

    waiting_input 的退出码保持非零，但不能视为 blocked。
    """
    if state.status == "completed":
        return 0
    if state.status == "blocked":
        return 2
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

    create_pending_for_stage(
        task_id=state.task_id,
        task_directory=task_directory,
        stage_number=state.stage_count,
        human_wait_minutes=human_wait_minutes,
        human_request=stage_document.human_request,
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
            stage_document is not None
            and stage_document.human_request is not None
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
    """Mirror concise PLAN.json progress into autonomous-state.json."""

    state.plan_path = str(autonomous_plan_path(repository_path))
    state.plan_revision = plan.revision
    state.plan_stage_count = len(plan.stages)
    state.completed_plan_stages = completed_plan_stage_count(plan)
    state.last_plan_error = None


def _load_current_plan_stage(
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
        _sync_plan_state(state, plan, repository_path)
        return get_plan_stage(plan, state.current_plan_stage_id)
    except (FileNotFoundError, AutonomousPlanError):
        # The bootstrap stage legitimately has no PLAN.json before Claude writes it.
        return None



def _record_external_stage_verification(
    *,
    task_directory: Path,
    repository_path: Path,
    plan_stage: AutonomousPlanStage | None,
) -> None:
    """执行并保存当前 Development Stage 的外部验证报告。"""

    if plan_stage is None:
        return

    result = run_verification_commands(
        stage_id=plan_stage.stage_id,
        commands=plan_stage.verification_commands,
        repository_path=repository_path,
    )
    save_verification_result(task_directory, result)


def _prepare_next_plan_stage(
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

        if state.current_plan_stage_id is not None:
            current = get_plan_stage(plan, state.current_plan_stage_id)
            if current.status == "in_progress":
                _sync_plan_state(state, plan, repository_path)
                state.current_plan_stage_title = current.title
                save_autonomous_state(state, task_directory)
                return current

        selected = next_ready_plan_stage(plan)
        if selected is None:
            _sync_plan_state(state, plan, repository_path)
            state.current_plan_stage_id = None
            state.current_plan_stage_title = None
            if all_plan_stages_completed(plan):
                state.status = "paused"
                state.handoff_ready = False
                state.last_stage_result = "plan_exhausted"
                state.last_plan_error = (
                    "All PLAN.json stages are completed but the task was not "
                    "closed with task_complete; a completion audit is required"
                )
            else:
                state.status = "blocked"
                state.handoff_ready = False
                state.failure_kind = "plan_blocked"
                state.last_stage_result = "plan_blocked"
                state.last_plan_error = (
                    "PLAN.json has no ready pending stage; check dependencies "
                    "and blocked stages"
                )
            state.last_error = state.last_plan_error
            save_autonomous_state(state, task_directory)
            return None

        plan = begin_plan_stage(plan, selected.stage_id)
        save_autonomous_plan(repository_path, plan)
        save_plan_runtime_snapshot(task_directory, plan)
        selected = get_plan_stage(plan, selected.stage_id)
        _sync_plan_state(state, plan, repository_path)
        state.current_plan_stage_id = selected.stage_id
        state.current_plan_stage_title = selected.title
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


def _apply_plan_progress(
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
            raise VerificationResultSchemaError(
                "verification-result.json is missing"
            ) from exc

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
            plan = begin_plan_stage(plan, stage_id)

        plan = finish_plan_stage(
            plan,
            stage_id=stage_id,
            stage_number=stage_document.stage_number,
            summary=stage_document.summary,
            verification_passed=verification_result.passed,
        )
        save_autonomous_plan(repository_path, plan)
        clear_plan_runtime_snapshot(task_directory)
        current = get_plan_stage(plan, stage_id)
        _sync_plan_state(state, plan, repository_path)
        if not verification_result.passed:
            if state.stage_count > 0:
                state.stage_count -= 1

            state.handoff_ready = False
            state.current_plan_stage_id = None
            state.current_plan_stage_title = None

            if current.status == "blocked":
                state.status = "blocked"
                state.failure_kind = "plan_stage_failed"
                state.last_stage_result = "plan_stage_failed"
                state.last_plan_error = (
                    f"{stage_id} failed external verification after "
                    f"{current.attempts} attempts "
                    f"(status={verification_result.status})"
                )
            else:
                state.status = "paused"
                state.failure_kind = None
                state.last_stage_result = (
                    f"verification_{verification_result.status}"
                )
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

        if (
            stage_result.is_stage_complete
            and all_plan_stages_completed(plan)
        ):
            state.status = "paused"
            state.handoff_ready = False
            state.last_stage_result = "plan_exhausted"
            state.last_plan_error = (
                "All PLAN.json stages are complete, but Claude returned "
                "stage_complete instead of task_complete"
            )
            state.last_error = state.last_plan_error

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



def _structured_stage_result_contract(
    repository_path: Path,
    *,
    expected_stage_number: int,
) -> str:
    """构建每次 Claude 调用都必须遵守的结构化结果协议。

    该协议在 _run_single_stage 中统一追加，因此覆盖：
    - autonomous-start 首阶段
    - 正常新阶段
    - max_turns recovery
    - 兼容 resume 路径
    """
    target = (
        repository_path
        / "docs"
        / "agent"
        / "STAGE_RESULT.json"
    )

    return (
        "## Structured Stage Result Protocol (REQUIRED)\n"
        "\n"
        "Before sending your final response for this invocation, you MUST "
        "create or replace the following file:\n"
        f"{target}\n"
        "\n"
        "This JSON file is the authoritative source for stage completion. "
        "A completion marker in your response is not sufficient.\n"
        "\n"
        "Write valid JSON only, without Markdown fences or comments, using "
        "this exact structure:\n"
        "{\n"
        '  "schema_version": 1,\n'
        f'  "stage_number": {expected_stage_number},\n'
        '  "outcome": "stage_complete",\n'
        '  "summary": "Non-empty summary of work completed in this stage",\n'
        '  "verification": {\n'
        '    "passed": true,\n'
        '    "commands": ["actual verification command that was run"]\n'
        "  },\n"
        '  "human_request": null\n'
        "}\n"
        "\n"
        "Rules:\n"
        f"1. stage_number MUST be exactly {expected_stage_number}.\n"
        "2. outcome MUST be either stage_complete or task_complete.\n"
        "3. Use task_complete only when the entire original task is finished "
        "and verified.\n"
        "4. summary MUST be a non-empty string.\n"
        "5. verification.passed MUST reflect the actual verification result.\n"
        "6. verification.commands MUST list the actual commands you ran; "
        "use [] only when no command was applicable.\n"
        "7. human_request MUST be null when no human decision is required.\n"
        "8. When a human decision is required, outcome MUST be "
        "stage_complete and human_request MUST be:\n"
        "{\n"
        '  "question": "Non-empty question",\n'
        '  "recommendation": "Non-empty recommendation",\n'
        '  "fallback": "Non-empty fallback action"\n'
        "}\n"
        "9. task_complete MUST always use human_request: null.\n"
        "10. task_complete MUST use verification.passed: true. A stage with "
        "failing verification may use stage_complete with verification.passed: false.\n"
        "11. You MUST update this file during this invocation even when a "
        "file from an earlier stage already exists.\n"
        "12. Do not add unknown fields.\n"
        "13. Continue updating HANDOFF.md and DECISIONS.md according to the "
        "stage guardrails; those documents remain human-readable handoff "
        "records, but they do not replace this JSON file.\n"
    )


def _resolve_stage_result_after_run(
    *,
    repository_path: Path,
    expected_stage_number: int,
    snapshot: StageResultSnapshot,
    outcome_success: bool,
    failure_kind: str | None,
    error_text: str,
    require_stage_result_update: bool = True,
) -> tuple[
    StageResult,
    StageResultDocument | None,
    str | None,
    str | None,
]:
    """解释一次 Claude 调用后的结构化阶段结果。

    返回：
        (stage_result, stage_document, last_error, effective_failure_kind)

    max_turns / context_limit 的特殊规则：
    - 若本次调用已经创建或更新了合法 STAGE_RESULT.json，接受该结果；
    - 否则保留原失败类型，交给 fresh-session finalizer 处理。

    这样可避免 Claude 已完成并写入结构化结果，却因为在最终回复前
    达到 turn 上限而被迫进行一次无意义 recovery。
    """
    if failure_kind in {"max_turns", "context_limit", "idle_timeout", "timeout"}:
        (
            candidate_result,
            _resolve_error,
            candidate_document,
        ) = resolve_stage_result_from_json(
            repository_path,
            expected_stage_number=expected_stage_number,
            snapshot=snapshot,
            require_update=require_stage_result_update,
        )

        if (
            candidate_result.is_stage_complete
            or candidate_result.is_task_complete
        ):
            return candidate_result, candidate_document, None, None

        return NO_MARKER_RESULT, None, None, failure_kind

    if not outcome_success:
        last_error = error_text[:500] if error_text else None
        return NO_MARKER_RESULT, None, last_error, failure_kind

    stage_result, resolve_error, stage_document = (
        resolve_stage_result_from_json(
            repository_path,
            expected_stage_number=expected_stage_number,
            snapshot=snapshot,
            require_update=require_stage_result_update,
        )
    )

    if stage_result.is_stage_result_invalid:
        return stage_result, None, resolve_error, failure_kind

    return stage_result, stage_document, None, failure_kind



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
    """执行单个 Claude 调用并更新持久化状态。

    ``call_kind`` 用于区分正常开发调用与独立 finalizer。
    调用开始、Claude 子进程 PID、调用结束结果都会立即写入
    autonomous-state.json，因此 ``autonomous-status`` 在长调用期间
    也能显示真实运行状态。

    阶段完成和人工请求的事实来源均为 STAGE_RESULT.json。
    Claude 回复中的 Marker 不参与状态转换。
    """
    task_directory = runtime.task_directory
    repository_path = runtime.repository_path
    claude_executable = runtime.claude_executable
    logs_directory = runtime.logs_directory
    logs_directory.mkdir(parents=True, exist_ok=True)

    runner = BudgetedClaudeRunner(
        working_directory=repository_path,
        run_directory=logs_directory,
        executable=claude_executable,
        limits=EFFECT_FIRST_LIMITS,
    )
    runner.restore_usage(state.budget_usage)

    expected_stage_number = state.stage_count + 1
    stage_result_snapshot = take_stage_result_snapshot(repository_path)
    stage_document: StageResultDocument | None = None

    last_repository_mtime = _repository_latest_mtime(repository_path)

    context_monitor: ContextMetricsMonitor | None = None
    context_guard_error: str | None = None
    if state.context_guard_enabled:
        context_config = ContextGuardConfig(
            enabled=True,
            metrics_file=state.context_metrics_file,
            warning_bytes=state.context_warning_bytes,
            hard_limit_bytes=state.context_hard_limit_bytes,
            poll_seconds=state.context_poll_seconds,
        )
        context_monitor = ContextMetricsMonitor(context_config)

    # 先持久化“调用已开始”，不要等 Claude 返回后才更新 Calls/Session。
    state.status = "running"
    state.failure_kind = None
    state.last_error = None
    state.active_call_sequence += 1
    state.active_call = True
    state.active_call_kind = call_kind
    state.active_call_started_at = _utc_now_iso()
    state.last_activity_at = _utc_now_iso()
    state.active_call_pid = None
    state.active_resume_session_id = resume_session_id
    state.active_claude_executable = claude_executable
    state.orchestrator_pid = os.getpid()
    state.active_context_guard_level = None
    save_autonomous_state(state, task_directory)

    def _process_started(pid: int) -> None:
        state.active_call_pid = pid
        save_autonomous_state(state, task_directory)

    def _process_monitor(_pid: int) -> str | None:
        nonlocal context_guard_error, last_repository_mtime

        observation = (
            context_monitor.poll()
            if context_monitor is not None
            else None
        )

        current_repository_mtime = _repository_latest_mtime(repository_path)
        repository_changed = (
            current_repository_mtime > last_repository_mtime
        )

        if observation is None and not repository_changed:
            idle_seconds = _seconds_since(state.last_activity_at)

            if (
                idle_seconds is not None
                and idle_seconds > IDLE_ACTIVITY_TIMEOUT_SECONDS
            ):
                state.last_error = (
                    "Claude session idle timeout: "
                    f"no activity for {idle_seconds:.0f}s"
                )
                save_autonomous_state(state, task_directory)
                return "idle_timeout"

            return None

        if repository_changed:
            last_repository_mtime = current_repository_mtime

        state.last_activity_at = _utc_now_iso()

        if observation is not None:
            state.latest_request_metric_at = observation.timestamp
            state.latest_request_model = observation.model
            state.latest_request_body_bytes = observation.raw_body_bytes
            state.latest_request_messages_bytes = observation.messages_bytes
            state.latest_request_tools_bytes = observation.tools_bytes
            state.context_guard_level = observation.level
            state.active_context_guard_level = observation.level

            if observation.level == "hard_limit":
                state.context_guard_triggered_at = _utc_now_iso()
                state.context_rotation_count += 1
                context_guard_error = (
                    "Context guard stopped the current Claude session at "
                    f"{observation.raw_body_bytes:,} request bytes "
                    f"(hard limit {state.context_hard_limit_bytes:,}). "
                    "A fresh-session finalizer will inspect and close the stage."
                )
                state.last_error = context_guard_error
                save_autonomous_state(state, task_directory)
                return "context_guard"

        save_autonomous_state(state, task_directory)
        return None

    # 所有调用路径统一追加结构化结果协议。
    effective_prompt = (
        prompt.rstrip()
        + "\n\n"
        + _structured_stage_result_contract(
            repository_path,
            expected_stage_number=expected_stage_number,
        )
    )
    if state.plan_required and state.current_plan_stage_id is not None:
        effective_prompt += (
            "\n\nPersistent plan stage for this invocation: "
            f"{state.current_plan_stage_id}. The STAGE_RESULT summary and "
            "verification must describe this stage only. Do not edit runtime "
            "status fields in PLAN.json; the orchestrator owns them.\n"
        )

    try:
        outcome = runner.run(
            effective_prompt,
            max_turns=max_turns,
            resume_session_id=resume_session_id,
            effort=state.effort,
            permission_mode=AUTONOMOUS_PERMISSION_MODE,
            allowed_tools=AUTONOMOUS_ALLOWED_TOOLS,
            task_id=state.task_id,
            node_name="autonomous",
            timeout_seconds=WRITE_CLAUDE_TIMEOUT_SECONDS,
            metadata={
                "call_kind": call_kind,
                "active_call_sequence": state.active_call_sequence,
                "expected_stage_number": expected_stage_number,
                "resume_session_id": resume_session_id,
            },
            process_started_callback=_process_started,
            process_monitor_callback=(
                _process_monitor if context_monitor is not None else None
            ),
            process_monitor_interval_seconds=state.context_poll_seconds,
        )
    except BaseException as exc:
        # Ctrl+C / 进程级异常也要清理 running 标志，避免留下假运行状态。
        state.active_call = False
        state.active_call_pid = None
        state.active_call_kind = None
        state.active_context_guard_level = None
        state.active_resume_session_id = None
        state.active_claude_executable = None
        state.orchestrator_pid = None
        state.last_call_completed_at = _utc_now_iso()
        state.last_call_kind = call_kind
        if isinstance(exc, KeyboardInterrupt):
            state.status = "paused"
            state.last_stage_result = "interrupted"
            state.last_error = "Claude call interrupted by user"
        else:
            state.status = "blocked"
            state.failure_kind = "process_error"
            state.last_stage_result = "error:process_error"
            state.last_error = f"orchestrator call failed: {exc}"[:500]
        save_autonomous_state(state, task_directory)
        raise

    result_text = outcome.result.result or ""
    failure_kind = outcome.result.failure_kind

    (
        stage_result,
        stage_document,
        last_error,
        effective_failure_kind,
    ) = _resolve_stage_result_after_run(
        repository_path=repository_path,
        expected_stage_number=expected_stage_number,
        snapshot=stage_result_snapshot,
        outcome_success=outcome.success,
        failure_kind=failure_kind,
        error_text=outcome.result.error_text or "",
        require_stage_result_update=require_stage_result_update,
    )

    if (
        effective_failure_kind == "context_limit"
        and context_guard_error is not None
    ):
        last_error = context_guard_error

    update_state_after_stage(
        state,
        stage_result=stage_result,
        session_id=outcome.result.session_id,
        is_new_session=is_new_session,
        budget_usage=outcome.budget_usage,
        log_path=str(outcome.log_path),
        result_text=result_text,
        failure_kind=effective_failure_kind,
        last_error=last_error,
    )

    if outcome.result.session_id is not None:
        if call_kind == "finalizer":
            state.last_finalizer_session_id = outcome.result.session_id
        elif call_kind == "completion_audit":
            state.last_completion_audit_session_id = outcome.result.session_id
        else:
            state.last_development_session_id = outcome.result.session_id

    state.active_call = False
    state.active_call_pid = None
    state.active_call_kind = None
    state.active_context_guard_level = None
    state.active_resume_session_id = None
    state.active_claude_executable = None
    state.orchestrator_pid = None
    state.last_call_completed_at = _utc_now_iso()
    state.last_call_kind = call_kind
    state.last_call_duration_seconds = outcome.result.duration_seconds
    state.last_call_terminal_reason = outcome.result.terminal_reason
    state.last_call_num_turns = outcome.result.num_turns
    state.last_call_exit_code = outcome.result.exit_code
    state.last_call_attempt_count = outcome.attempt_count
    state.last_call_retry_count = outcome.retry_count
    state.last_call_retry_exhausted = outcome.retry_exhausted
    state.last_call_retry_delays_seconds = list(
        outcome.retry_delays_seconds
    )

    # 仅开发调用在瞬时 API 故障重试耗尽且已有 turns 时进入 recovery。
    # finalizer 自己失败时不得再次触发 recovery，避免无限恢复循环。
    if (
        call_kind == "development"
        and outcome.retry_exhausted
        and is_transient_api_failure(outcome.result)
        and (outcome.result.num_turns or 0) > 0
    ):
        state.status = "paused"
        state.handoff_ready = False
        state.last_stage_result = "api_retry_exhausted"
        state.recovery_required = True

    save_autonomous_state(state, task_directory)

    if call_kind == "development":
        _record_external_stage_verification(
            task_directory=task_directory,
            repository_path=repository_path,
            plan_stage=_load_current_plan_stage(
                state=state,
                repository_path=repository_path,
            ),
        )

    return state, stage_result, stage_document, outcome


# ══════════════════════════════════════════════════════════════════
# 异常收尾恢复（最多一次）
# ══════════════════════════════════════════════════════════════════


def _can_attempt_recovery(
    *,
    state: AutonomousState,
    stage_result: StageResult,
    allow_incomplete_result: bool = False,
) -> bool:
    """判断是否可以启动一次独立 finalizer。

    - max_turns、context_limit 或 API 重试耗尽：允许 finalizer；
    - 连续模式下，可为缺失/无效结构化结果或无效 handoff 启动 finalizer；
    - 同一开发阶段最多一次；
    - finalizer 使用全新 session，不要求原 session_id。
    """
    if stage_result.is_valid_completion and state.last_stage_result not in {
        "handoff_invalid",
    }:
        return False

    recoverable = state.last_stage_result in {
        "max_turns",
        "context_limit",
        "idle_timeout",
        "timeout",
        "api_retry_exhausted",
    }

    if allow_incomplete_result and state.last_stage_result in {
        "stage_result_invalid",
        "no_marker",
        "handoff_invalid",
        "plan_invalid",
    }:
        recoverable = True

    if not recoverable:
        return False

    # 同一阶段最多允许有限次数独立 finalizer。
    # 避免 recovery 失败后无限循环，同时保留一次重试机会。
    if (
        state.recovery_attempted_stage == state.stage_count
        and state.recovery_attempt_count >= 2
    ):
        return False

    return True


def _recover_stage_once(
    *,
    state: AutonomousState,
    task_directory: Path,
    repository_path: Path,
    claude_executable: str,
    max_turns: int,
) -> tuple[AutonomousState, StageResultDocument | None]:
    """启动一个全新 Claude session 对当前阶段做独立收尾。

    与旧实现不同，这里绝不传 ``--resume``，避免沿用已经失控、
    达到 turn 上限或上下文膨胀的开发 session。finalizer 只审查现有
    diff、运行验证、更新 handoff 并写入 STAGE_RESULT.json。
    """
    recovering_handoff_only = (
        state.last_stage_result == "handoff_invalid"
    )

    state.recovery_attempted_stage = state.stage_count
    state.recovery_attempt_count += 1
    state.recovery_required = True
    save_autonomous_state(state, task_directory)

    expected_stage_number = state.stage_count + 1
    if state.plan_required:
        try:
            restore_plan_runtime_snapshot(repository_path, task_directory)
        except AutonomousPlanError as exc:
            state.last_plan_error = str(exc)
            state.last_error = f"Persistent plan snapshot error: {exc}"
            save_autonomous_state(state, task_directory)

    current_plan_stage = _load_current_plan_stage(
        state=state,
        repository_path=repository_path,
    )
    interruption_context = (
        f"Reason: {state.last_stage_result}\n"
        f"Duration: {state.last_call_duration_seconds or 0:.1f}s\n"
        f"Previous stage: {state.current_plan_stage_id or 'unknown'}"
    )

    prompt = recovery_prompt(
        repository_path,
        expected_stage_number=expected_stage_number,
        plan_stage=current_plan_stage,
        interruption_context=interruption_context,
        recovery_failure=state.last_error,
        verification_result_path=(
            task_directory / "verification-result.json"
        ),
    )
    if state.plan_required and current_plan_stage is None:
        prompt += (
            "\n\nThe persistent plan is missing or invalid. Reconstruct a truthful "
            "PLAN.json from TASK.md, the current diff, and completed work before "
            "writing STAGE_RESULT.json.\n\n"
            + bootstrap_plan_contract(
                repository_path,
                task_id=state.task_id,
            )
        )

    finalizer_turns = min(max_turns, _FINALIZER_MAX_TURNS)

    (
        state,
        stage_result,
        stage_document,
        outcome,
    ) = _run_single_stage(
        state=state,
        runtime=AutonomousInvocationContext(
            task_directory=task_directory,
            repository_path=repository_path,
            claude_executable=claude_executable,
        ),
        max_turns=finalizer_turns,
        prompt=prompt,
        resume_session_id=None,
        is_new_session=True,
        call_kind="finalizer",
        require_stage_result_update=not recovering_handoff_only,
    )

    if stage_result.is_stage_complete or stage_result.is_task_complete:
        effective_result, validation = _validate_stage_handoff(
            repository_path=repository_path,
            task_directory=task_directory,
            stage_result=stage_result,
        )

        if validation is not None and not validation.passed:
            # update_state_after_stage 已为有效结果增加 stage_count，
            # handoff 验证失败时必须回退到同一未完成阶段。
            state.stage_count = max(0, state.stage_count - 1)
            state.handoff_ready = False
            state.last_stage_result = "handoff_invalid"
            state.last_error = _format_validation_errors(validation)
            state.status = "paused"
            state.claude_session_id = None
            state.current_stage_session_id = None
            save_autonomous_state(state, task_directory)
            return state, None

        if effective_result.is_stage_complete or effective_result.is_task_complete:
            effective_result = _apply_plan_progress(
                state=state,
                repository_path=repository_path,
                task_directory=task_directory,
                stage_result=effective_result,
                stage_document=stage_document,
            )
            if (
                effective_result.is_valid_completion
                and state.last_stage_result != "plan_invalid"
            ):
                clear_stage_snapshot(task_directory)

                # Recovery 已成功完成，清除异常恢复状态。
                state.recovery_required = False
                state.recovery_attempt_count = 0
                state.recovery_last_failure = None
                save_autonomous_state(state, task_directory)

                return state, stage_document

    if state.last_stage_result == "plan_invalid":
        state.status = "paused"
        state.claude_session_id = None
        state.current_stage_session_id = None
        save_autonomous_state(state, task_directory)
        return state, None

    if state.failure_kind is not None:
        state.status = "blocked"
        state.claude_session_id = None
        state.current_stage_session_id = None
        save_autonomous_state(state, task_directory)
        return state, None

    # finalizer 本身未能生成可信交接。不要恢复 finalizer session；
    # 后续人工 resume 将从一个全新 session 重新审查当前仓库。
    state.status = "paused"
    state.handoff_ready = False
    state.last_stage_result = "recovery_incomplete"

    state.recovery_last_failure = (
        outcome.result.terminal_reason
        or outcome.result.subtype
        or "unknown"
    )

    state.claude_session_id = None
    state.current_stage_session_id = None
    save_autonomous_state(state, task_directory)
    return state, None


def _run_completion_audit_once(
    *,
    state: AutonomousState,
    task_directory: Path,
    repository_path: Path,
    claude_executable: str,
    max_turns: int,
    human_wait_minutes: int,
) -> tuple[AutonomousState, StageResultDocument | None]:
    """Run one fresh-session final audit after all planned stages finish."""

    try:
        plan = load_autonomous_plan(
            repository_path,
            expected_task_id=state.task_id,
        )
    except (FileNotFoundError, AutonomousPlanError) as exc:
        state.status = "blocked"
        state.failure_kind = "plan_invalid"
        state.last_stage_result = "plan_invalid"
        state.last_plan_error = str(exc)
        state.last_error = f"Persistent plan error: {exc}"
        save_autonomous_state(state, task_directory)
        return state, None

    if not all_plan_stages_completed(plan):
        state.status = "blocked"
        state.failure_kind = "plan_incomplete"
        state.last_stage_result = "plan_incomplete"
        state.last_plan_error = (
            "Completion audit requested while PLAN.json still has incomplete stages"
        )
        state.last_error = state.last_plan_error
        save_autonomous_state(state, task_directory)
        return state, None

    state.current_plan_stage_id = None
    state.current_plan_stage_title = None
    state.handoff_ready = False
    state.status = "running"
    save_plan_runtime_snapshot(task_directory, plan)
    # Handoff validation requires a pre-call snapshot for the audit just like
    # for a normal development stage.
    _prepare_stage(
        repository_path=repository_path,
        task_directory=task_directory,
        state=state,
    )
    save_autonomous_state(state, task_directory)

    expected_stage_number = state.stage_count + 1
    prompt = completion_audit_prompt(
        repository_path,
        expected_stage_number=expected_stage_number,
    )

    try:
        (
            state,
            stage_result,
            stage_document,
            _outcome,
        ) = _run_single_stage(
            state=state,
            runtime=AutonomousInvocationContext(
                task_directory=task_directory,
                repository_path=repository_path,
                claude_executable=claude_executable,
            ),
            max_turns=min(max_turns, _FINALIZER_MAX_TURNS),
            prompt=prompt,
            resume_session_id=None,
            is_new_session=True,
            call_kind="completion_audit",
        )
    except BaseException:
        # Even Ctrl+C must not leave model-authored PLAN.json changes behind.
        try:
            restore_plan_runtime_snapshot(repository_path, task_directory)
        finally:
            clear_plan_runtime_snapshot(task_directory)
        if state.last_stage_result == "interrupted":
            state.last_stage_result = "plan_exhausted"
            state.last_plan_error = (
                "Completion audit was interrupted; resume to run a fresh audit"
            )
            state.last_error = state.last_plan_error
            save_autonomous_state(state, task_directory)
        raise

    # PLAN.json is immutable during the audit, even if Claude edited it.
    try:
        restore_plan_runtime_snapshot(repository_path, task_directory)
    except (AutonomousPlanError, OSError) as exc:
        state.status = "blocked"
        state.handoff_ready = False
        state.failure_kind = "plan_invalid"
        state.last_stage_result = "plan_invalid"
        state.last_plan_error = str(exc)
        state.last_error = f"Persistent plan snapshot error: {exc}"
        state.claude_session_id = None
        state.current_stage_session_id = None
        save_autonomous_state(state, task_directory)
        return state, None
    finally:
        clear_plan_runtime_snapshot(task_directory)

    if not stage_result.is_valid_completion:
        state.status = "blocked" if state.failure_kind else "paused"
        state.handoff_ready = False
        state.last_stage_result = "plan_exhausted"
        state.last_plan_error = (
            state.last_error
            or "Completion audit did not produce a valid structured result"
        )
        state.last_error = state.last_plan_error
        state.claude_session_id = None
        state.current_stage_session_id = None
        save_autonomous_state(state, task_directory)
        return state, None

    effective_result, validation = _validate_stage_handoff(
        repository_path=repository_path,
        task_directory=task_directory,
        stage_result=stage_result,
    )
    if validation is not None and not validation.passed:
        state.stage_count = max(0, state.stage_count - 1)
        state.status = "paused"
        state.handoff_ready = False
        state.last_stage_result = "plan_exhausted"
        state.last_plan_error = _format_validation_errors(validation)
        state.last_error = state.last_plan_error
        state.claude_session_id = None
        state.current_stage_session_id = None
        save_autonomous_state(state, task_directory)
        return state, None

    clear_stage_snapshot(task_directory)

    if effective_result.is_task_complete:
        state.last_plan_error = None
        state.last_error = None
        save_autonomous_state(state, task_directory)
        return state, stage_document

    if _check_and_create_pending(
        state=state,
        task_directory=task_directory,
        human_wait_minutes=human_wait_minutes,
        stage_document=stage_document,
    ):
        # Preserve where the human request came from. After resolution the
        # orchestrator must rerun a fresh completion audit, not start a new
        # development stage from an already exhausted plan.
        state.last_stage_result = "completion_audit_pending_input"
        save_autonomous_state(state, task_directory)
        return state, stage_document

    # A non-closing audit is not a completed planned stage. Keep the plan
    # exhausted and allow a later resume to run another fresh audit.
    state.stage_count = max(0, state.stage_count - 1)
    state.status = "paused"
    state.handoff_ready = False
    state.last_stage_result = "plan_exhausted"
    state.last_plan_error = (
        "Completion audit did not verify task completion; inspect HANDOFF.md "
        "and resume after correcting the reported issue"
    )
    state.last_error = state.last_plan_error
    state.claude_session_id = None
    state.current_stage_session_id = None
    save_autonomous_state(state, task_directory)
    return state, stage_document


# ══════════════════════════════════════════════════════════════════
# 连续运行循环
# ══════════════════════════════════════════════════════════════════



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
    """Run one normal autonomous development stage."""

    stage_number = state.stage_count + 1
    plan_stage = _prepare_next_plan_stage(
        state=state,
        repository_path=repository_path,
        task_directory=task_directory,
    )

    if state.plan_required and plan_stage is None:
        return state, stages_started, "break"

    prompt = new_stage_prompt(
        repository_path,
        stage_number=stage_number,
        plan_stage=plan_stage,
    )

    _prepare_stage(
        repository_path=repository_path,
        task_directory=task_directory,
        state=state,
    )

    state.recovery_attempted_stage = None

    state, stage_result, stage_document, _outcome = (
        _run_single_stage(
            state=state,
            runtime=AutonomousInvocationContext(
                task_directory=task_directory,
                repository_path=repository_path,
                claude_executable=claude_executable,
            ),
            max_turns=max_turns,
            prompt=prompt,
            resume_session_id=None,
            is_new_session=True,
        )
    )
    stages_started += 1

    effective_result, validation = (
        _validate_stage_handoff(
            repository_path=repository_path,
            task_directory=task_directory,
            stage_result=stage_result,
        )
    )

    if validation is not None and not validation.passed:
        state.handoff_ready = False
        state.last_stage_result = "handoff_invalid"
        state.last_error = _format_validation_errors(
            validation
        )
        state.status = "paused"
        state.stage_count -= 1
        save_autonomous_state(
            state,
            task_directory,
        )

    if validation is not None and validation.passed:
        effective_result = _apply_plan_progress(
            state=state,
            repository_path=repository_path,
            task_directory=task_directory,
            stage_result=effective_result,
            stage_document=stage_document,
        )

        if state.last_stage_result != "plan_invalid":
            clear_stage_snapshot(task_directory)

        post_stage_human_action = (
            _process_post_stage_human_requests(
                state=state,
                task_directory=task_directory,
                repository_path=repository_path,
                human_wait_minutes=human_wait_minutes,
                stage_document=stage_document,
            )
        )

        if post_stage_human_action == "waiting_input":
            return state, stages_started, "continue"

        if post_stage_human_action == "blocked":
            return state, stages_started, "break"

    if effective_result.is_task_complete and state.handoff_ready:
        return state, stages_started, "break"

    if _can_attempt_recovery(
        state=state,
        stage_result=effective_result,
        allow_incomplete_result=True,
    ):
        state, recovery_document = _recover_stage_once(
            state=state,
            task_directory=task_directory,
            repository_path=repository_path,
            claude_executable=claude_executable,
            max_turns=max_turns,
        )

        if (
            state.handoff_ready
            and state.last_stage_result
            in ("stage_complete", "task_complete")
            and _check_and_create_pending(
                state=state,
                task_directory=task_directory,
                human_wait_minutes=human_wait_minutes,
                stage_document=recovery_document,
            )
        ):
            return state, stages_started, "continue"

    return state, stages_started, "continue"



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

    if not _can_attempt_recovery(
        state=state,
        stage_result=NO_MARKER_RESULT,
        allow_incomplete_result=True,
    ):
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

    if (
        state.handoff_ready
        and state.last_stage_result
        in ("stage_complete", "task_complete")
        and _check_and_create_pending(
            state=state,
            task_directory=task_directory,
            human_wait_minutes=human_wait_minutes,
            stage_document=recovery_document,
        )
    ):
        return state, "continue"

    if not state.handoff_ready:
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
) -> AutonomousState:
    """连续运行循环：STAGE_COMPLETE 后自动启动新 session。

    调用方已持有 lock_fd。整个循环期间持续持有锁。
    每个阶段结束后立即保存状态。
    completed 或 blocked 时立即停止。
    达到 max_stages 时保持 paused。

    Args:
        stages_started: 调用方已启动的正常开发阶段数（含首个阶段）。
                        循环在此基础上继续计数。
        human_wait_minutes: 等待人工决策的超时分钟数。
    """
    action_handlers = (
        create_autonomous_runtime_action_handlers(
            task_directory=task_directory,
            repository_path=repository_path,
            waiting_input_handler=handle_waiting_input,
            completion_audit_handler=(
                _run_completion_audit_once
            ),
            development_stage_handler=(
                _run_development_stage_once
            ),
            recovery_handler=_run_recovery_once,
            claude_executable=claude_executable,
            max_turns=max_turns,
            human_wait_minutes=human_wait_minutes,
        )
    )

    while True:
        graph_step = run_autonomous_graph_control_step(
            autonomous_state=state,
            stages_started=stages_started,
            max_stages=max_stages,
            task_directory=task_directory,
            action_handlers=action_handlers,
        )
        state = graph_step.autonomous_state
        stages_started = graph_step.stages_started

        if graph_step.loop_directive == "continue":
            continue

        if graph_step.loop_directive == "break":
            break

        raise RuntimeError(
            "Autonomous Graph returned unsupported "
            "loop directive "
            f"{graph_step.loop_directive!r} "
            f"for action {graph_step.next_action!r}"
        )

    return state


# ══════════════════════════════════════════════════════════════════
# 命令实现
# ══════════════════════════════════════════════════════════════════


def _run_autonomous_start(
    arguments: argparse.Namespace,
) -> int:
    task_id = str(arguments.task_id).strip()
    state_root = Path(arguments.state_root).expanduser().resolve()
    task_directory = _task_directory(state_root, task_id)

    # 检查是否已有自主状态
    existing = load_autonomous_state(task_directory)
    if existing is not None:
        raise ValueError(
            "Autonomous task already exists; use the autonomous-resume command"
        )

    repository_path = Path(arguments.repository).expanduser().resolve()
    base_commit = _validate_repository(repository_path, require_clean=True)

    # --description 与 --task-file 互斥
    description = arguments.description
    task_file = arguments.task_file

    if description is not None and task_file is not None:
        raise ValueError(
            "Cannot specify both --description and --task-file"
        )

    if description is not None:
        task_description = str(description).strip()
    elif task_file is not None:
        task_file_path = Path(task_file).expanduser().resolve()
        if not task_file_path.is_file():
            raise ValueError(f"Task file does not exist: {task_file_path}")
        task_description = task_file_path.read_text(encoding="utf-8").strip()
    else:
        raise ValueError(
            "Must specify either --description or --task-file"
        )

    if not task_description:
        raise ValueError("task description must not be blank")

    claude_executable = _resolve_claude_executable(arguments.claude_executable)
    max_turns = arguments.max_turns
    effort = _resolve_autonomous_effort(
        arguments.effort,
    )

    # --continuous 和 --max-stages
    continuous = getattr(arguments, "continuous", False)
    max_stages = getattr(arguments, "max_stages", 20)
    persistent_plan = getattr(arguments, "persistent_plan", False)

    context_metrics_path = Path(
        arguments.context_metrics_file
    ).expanduser().resolve()
    context_config = ContextGuardConfig(
        enabled=bool(arguments.context_guard),
        metrics_file=str(context_metrics_path),
        warning_bytes=arguments.context_warning_bytes,
        hard_limit_bytes=arguments.context_hard_limit_bytes,
        poll_seconds=arguments.context_poll_seconds,
    )

    # 创建目录和运行上下文
    task_directory.mkdir(parents=True, exist_ok=True)
    logs_directory = task_directory / "logs"
    logs_directory.mkdir(parents=True, exist_ok=True)

    # 获取任务锁
    lock_fd = acquire_autonomous_lock(task_directory)

    try:
        # 创建开发文档：任一已存在时启动失败
        if persistent_plan and autonomous_plan_path(repository_path).exists():
            raise FileExistsError(
                "PLAN.json already exists: "
                f"{autonomous_plan_path(repository_path)}"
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
            plan_required=persistent_plan,
            plan_path=(
                str(autonomous_plan_path(repository_path))
                if persistent_plan
                else None
            ),
            current_plan_stage_id=(
                "stage-001" if persistent_plan else None
            ),
            current_plan_stage_title=(
                "Bootstrap persistent plan and execute stage-001"
                if persistent_plan
                else None
            ),
            context_guard_enabled=context_config.enabled,
            context_metrics_file=context_config.metrics_file,
            context_warning_bytes=context_config.warning_bytes,
            context_hard_limit_bytes=context_config.hard_limit_bytes,
            context_poll_seconds=context_config.poll_seconds,
        )
        save_autonomous_state(initial_state, task_directory)

        # 首个阶段开始：取快照并持久化
        _prepare_stage(
            repository_path=repository_path,
            task_directory=task_directory,
            state=initial_state,
        )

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
        effective_result, validation = _validate_stage_handoff(
            repository_path=repository_path,
            task_directory=task_directory,
            stage_result=stage_result,
        )

        if validation is not None and not validation.passed:
            # 标记存在但验证失败 → 降级
            state.handoff_ready = False
            state.last_stage_result = "handoff_invalid"
            state.last_error = _format_validation_errors(validation)
            state.status = "paused"
            # 回退 stage_count（已由 update_state_after_stage 增加）
            state.stage_count -= 1
            # 保留当前 session_id 以便后续修复交接
            save_autonomous_state(state, task_directory)
        elif validation is not None and validation.passed:
            effective_result = _apply_plan_progress(
                state=state,
                repository_path=repository_path,
                task_directory=task_directory,
                stage_result=effective_result,
                stage_document=stage_document,
            )

            if state.last_stage_result != "plan_invalid":
                clear_stage_snapshot(task_directory)

            # 检查 PLAN 修订请求与普通人工决策。
            human_wait_minutes = getattr(arguments, "human_wait_minutes", 15)
            post_stage_human_action = (
                _process_post_stage_human_requests(
                    state=state,
                    task_directory=task_directory,
                    repository_path=repository_path,
                    human_wait_minutes=human_wait_minutes,
                    stage_document=stage_document,
                )
            )

            if post_stage_human_action == "blocked":
                _print_autonomous_outcome(
                    state,
                    json_output=arguments.json_output,
                    task_directory=task_directory,
                )
                return _autonomous_exit_code(state)

            if post_stage_human_action == "waiting_input":
                # 有人工决策，进入 waiting_input
                if continuous:
                    # continuous 模式下进入 continuous loop 处理
                    state = _continuous_loop(
                        state=state,
                        task_directory=task_directory,
                        repository_path=repository_path,
                        claude_executable=claude_executable,
                        max_turns=max_turns,
                        max_stages=max_stages,
                        lock_fd=lock_fd,
                        stages_started=1,
                        human_wait_minutes=human_wait_minutes,
                    )
                    _print_autonomous_outcome(
                        state,
                        json_output=arguments.json_output,
                        task_directory=task_directory,
                    )
                    return _autonomous_exit_code(state)

                # 非 continuous：直接返回 waiting_input
                _print_autonomous_outcome(
                    state,
                    json_output=arguments.json_output,
                    task_directory=task_directory,
                )
                return _autonomous_exit_code(state)

        # 异常收尾：启动一次独立 fresh-session finalizer
        if _can_attempt_recovery(
            state=state,
            stage_result=effective_result,
            allow_incomplete_result=continuous,
        ):
            state, recovery_document = _recover_stage_once(
                state=state,
                task_directory=task_directory,
                repository_path=repository_path,
                claude_executable=claude_executable,
                max_turns=max_turns,
            )

            # finalizer 成功后检查人工决策
            if (
                state.handoff_ready
                and state.last_stage_result
                in ("stage_complete", "task_complete")
            ):
                human_wait_minutes = getattr(arguments, "human_wait_minutes", 15)
                if _check_and_create_pending(
                    state=state,
                    task_directory=task_directory,
                    human_wait_minutes=human_wait_minutes,
                    stage_document=recovery_document,
                ):
                    # 有人工决策
                    if continuous:
                        state = _continuous_loop(
                            state=state,
                            task_directory=task_directory,
                            repository_path=repository_path,
                            claude_executable=claude_executable,
                            max_turns=max_turns,
                            max_stages=max_stages,
                            lock_fd=lock_fd,
                            stages_started=1,
                            human_wait_minutes=human_wait_minutes,
                        )
                        _print_autonomous_outcome(
                            state,
                            json_output=arguments.json_output,
                            task_directory=task_directory,
                        )
                        return _autonomous_exit_code(state)

                    _print_autonomous_outcome(
                        state,
                        json_output=arguments.json_output,
                        task_directory=task_directory,
                    )
                    return _autonomous_exit_code(state)

        # 连续运行
        # 首个阶段已启动，stages_started = 1
        if continuous and state.status not in ("completed", "blocked"):
            human_wait_minutes = getattr(arguments, "human_wait_minutes", 15)
            state = _continuous_loop(
                state=state,
                task_directory=task_directory,
                repository_path=repository_path,
                claude_executable=claude_executable,
                max_turns=max_turns,
                max_stages=max_stages,
                lock_fd=lock_fd,
                stages_started=1,
                human_wait_minutes=human_wait_minutes,
            )

        _print_autonomous_outcome(
            state,
            json_output=arguments.json_output,
            task_directory=task_directory,
        )

        return _autonomous_exit_code(state)
    finally:
        release_autonomous_lock(lock_fd)


def _run_autonomous_resume(
    arguments: argparse.Namespace,
) -> int:
    task_id = str(arguments.task_id).strip()
    state_root = Path(arguments.state_root).expanduser().resolve()
    task_directory = _task_directory(state_root, task_id)

    existing = load_autonomous_state(task_directory)
    if existing is None:
        raise ValueError(f"Autonomous task does not exist: {task_id}")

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
                "Task is currently running in another process; "
                "cannot resume while it is active"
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

        # A residual plan_revision human-resolution.json is a durable
        # transaction intent. Route it back through waiting_input before
        # any completion audit, recovery, or development-stage decision.
        prepared_state = prepare_plan_revision_recovery_state(
            state=existing,
            task_directory=task_directory,
        )
        if prepared_state != existing:
            existing = prepared_state
            save_autonomous_state(
                existing,
                task_directory,
            )

        claude_executable = _resolve_claude_executable(arguments.claude_executable)
        max_turns = arguments.max_turns
        effort = _resolve_autonomous_effort(
            arguments.effort,
            existing.effort,
        )
        existing.effort = effort

        # --continuous 和 --max-stages
        continuous = getattr(arguments, "continuous", False)
        max_stages = getattr(arguments, "max_stages", 20)
        human_wait_minutes = getattr(arguments, "human_wait_minutes", 15)

        context_enabled = existing.context_guard_enabled
        if arguments.context_guard is not None:
            context_enabled = bool(arguments.context_guard)

        metrics_file = existing.context_metrics_file
        if arguments.context_metrics_file is not None:
            metrics_file = str(
                Path(arguments.context_metrics_file).expanduser().resolve()
            )
        if context_enabled and not metrics_file:
            metrics_file = str(_default_context_metrics_file().resolve())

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
        existing.context_poll_seconds = context_config.poll_seconds
        save_autonomous_state(existing, task_directory)

        # ── 先处理 waiting_input ──
        if existing.status == "waiting_input":
            result = handle_waiting_input(
                task_directory=task_directory,
                repository_path=repository_path,
                continuous=continuous,
            )

            if result.is_corrupted:
                # 无 pending 且无 resolution → 状态损坏
                existing.status = "blocked"
                existing.last_error = (
                    "waiting_input state corrupted: "
                    "no pending and no resolution found"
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
                    existing.last_stage_result
                    == "completion_audit_pending_input"
                )
                resolution = result.resolution
                if resolution is None:
                    raise RuntimeError(
                        "Waiting-input continuation requires a resolution."
                    )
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
                    existing.claude_session_id = None
                    existing.current_stage_session_id = None
                    save_autonomous_state(existing, task_directory)

                    if continuous:
                        state = _continuous_loop(
                            state=existing,
                            task_directory=task_directory,
                            repository_path=repository_path,
                            claude_executable=claude_executable,
                            max_turns=max_turns,
                            max_stages=max_stages,
                            lock_fd=lock_fd,
                            stages_started=0,
                            human_wait_minutes=human_wait_minutes,
                        )
                        _print_autonomous_outcome(
                            state,
                            json_output=arguments.json_output,
                            task_directory=task_directory,
                        )
                        return _autonomous_exit_code(state)

                    _print_autonomous_outcome(
                        existing,
                        json_output=arguments.json_output,
                        task_directory=task_directory,
                    )
                    return _autonomous_exit_code(existing)

                existing.last_decision_source = resolution.source
                existing.status = "paused"
                save_autonomous_state(existing, task_directory)

                # continuous 模式：决策解决后启动全新 session 继续
                if continuous:
                    if resume_completion_audit:
                        existing.handoff_ready = False
                        existing.last_stage_result = "plan_exhausted"
                    else:
                        # 重置 handoff 状态以启动新阶段
                        existing.handoff_ready = True
                        existing.last_stage_result = "stage_complete"
                    existing.claude_session_id = None  # resume_session_id=None
                    # session_generation 不在此处增加；
                    # 只有真正调用新 session 返回新 session_id 时
                    # 由 update_state_after_stage 统一增加。
                    save_autonomous_state(existing, task_directory)

                    # 进入 continuous loop（stages_started=0 因为
                    # 决策解决不消耗阶段额度）
                    state = _continuous_loop(
                        state=existing,
                        task_directory=task_directory,
                        repository_path=repository_path,
                        claude_executable=claude_executable,
                        max_turns=max_turns,
                        max_stages=max_stages,
                        lock_fd=lock_fd,
                        stages_started=0,
                        human_wait_minutes=human_wait_minutes,
                    )
                    _print_autonomous_outcome(
                        state,
                        json_output=arguments.json_output,
                        task_directory=task_directory,
                    )
                    return _autonomous_exit_code(state)

                # 非 continuous 模式：决策解决后，下一次 resume
                # 启动新开发阶段或重新运行 completion audit。
                if resume_completion_audit:
                    existing.handoff_ready = False
                    existing.last_stage_result = "plan_exhausted"
                else:
                    existing.handoff_ready = True
                    existing.last_stage_result = "stage_complete"
                existing.claude_session_id = None
                # session_generation 不在此处增加；
                # 只有真正调用新 session 返回新 session_id 时
                # 由 update_state_after_stage 统一增加。
                # 状态改为 paused，下次 resume 启动新 session
                existing.status = "paused"
                save_autonomous_state(existing, task_directory)
                _print_autonomous_outcome(
                    existing,
                    json_output=arguments.json_output,
                    task_directory=task_directory,
                )
                return _autonomous_exit_code(existing)

            # 不应到达此处
            _print_autonomous_outcome(
                existing,
                json_output=arguments.json_output,
                task_directory=task_directory,
            )
            return _autonomous_exit_code(existing)

        # ── 所有计划阶段已完成：运行独立完成审计 ──
        if (
            existing.plan_required
            and existing.last_stage_result == "plan_exhausted"
        ):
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
            if continuous and state.status == "waiting_input":
                state = _continuous_loop(
                    state=state,
                    task_directory=task_directory,
                    repository_path=repository_path,
                    claude_executable=claude_executable,
                    max_turns=max_turns,
                    max_stages=max_stages,
                    lock_fd=lock_fd,
                    stages_started=0,
                    human_wait_minutes=human_wait_minutes,
                )
            _print_autonomous_outcome(
                state,
                json_output=arguments.json_output,
                task_directory=task_directory,
            )
            return _autonomous_exit_code(state)

        # ── 非 waiting_input：正常 resume 流程 ──
        # 判断是否需要恢复原 session
        resume_session_id = existing.claude_session_id

        # blocked 且无 session_id 时：创建新 session
        if existing.status == "blocked" and existing.claude_session_id is None:
            resume_session_id = None

        # 构建 resume prompt
        # 如果 handoff_ready 且有阶段完成标记，启动新 session
        if existing.handoff_ready and existing.last_stage_result == "stage_complete":
            # 新阶段：全新 session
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
            resume_session_id = None  # 不传 --resume
            is_new_session = True

            # 新阶段开始：取快照并持久化
            _prepare_stage(
                repository_path=repository_path,
                task_directory=task_directory,
                state=existing,
            )

            # 新阶段重置 recovery 标记
            existing.recovery_attempted_stage = None
        else:
            # 旧式 resume 或异常恢复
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
                prompt += (
                    "\n\n"
                    + bootstrap_plan_contract(
                        repository_path,
                        task_id=existing.task_id,
                    )
                )
            is_new_session = resume_session_id is None

        # 更新 continuous_run 标记
        if continuous:
            existing.continuous_run = True

        # 执行阶段
        state, stage_result, stage_document, outcome = _run_single_stage(
            state=existing,
            runtime=AutonomousInvocationContext(
                task_directory=task_directory,
                repository_path=repository_path,
                claude_executable=claude_executable,
            ),
            max_turns=max_turns,
            prompt=prompt,
            resume_session_id=resume_session_id,
            is_new_session=is_new_session,
        )

        # 交接验证：有标记时必须验证
        effective_result, validation = _validate_stage_handoff(
            repository_path=repository_path,
            task_directory=task_directory,
            stage_result=stage_result,
        )

        if validation is not None and not validation.passed:
            # 标记存在但验证失败 → 降级
            state.handoff_ready = False
            state.last_stage_result = "handoff_invalid"
            state.last_error = _format_validation_errors(validation)
            state.status = "paused"
            # 回退 stage_count
            state.stage_count -= 1
            # 保留当前 session_id 以便后续修复交接
            save_autonomous_state(state, task_directory)
        elif validation is not None and validation.passed:
            effective_result = _apply_plan_progress(
                state=state,
                repository_path=repository_path,
                task_directory=task_directory,
                stage_result=effective_result,
                stage_document=stage_document,
            )

            if state.last_stage_result != "plan_invalid":
                clear_stage_snapshot(task_directory)

            # 检查 PLAN 修订请求与普通人工决策。
            post_stage_human_action = (
                _process_post_stage_human_requests(
                    state=state,
                    task_directory=task_directory,
                    repository_path=repository_path,
                    human_wait_minutes=human_wait_minutes,
                    stage_document=stage_document,
                )
            )

            if post_stage_human_action == "blocked":
                _print_autonomous_outcome(
                    state,
                    json_output=arguments.json_output,
                    task_directory=task_directory,
                )
                return _autonomous_exit_code(state)

            if post_stage_human_action == "waiting_input":
                # 有人工决策，进入 waiting_input
                # continuous 模式下进入 continuous loop 处理
                if continuous:
                    state = _continuous_loop(
                        state=state,
                        task_directory=task_directory,
                        repository_path=repository_path,
                        claude_executable=claude_executable,
                        max_turns=max_turns,
                        max_stages=max_stages,
                        lock_fd=lock_fd,
                        stages_started=1,
                        human_wait_minutes=human_wait_minutes,
                    )
                    _print_autonomous_outcome(
                        state,
                        json_output=arguments.json_output,
                        task_directory=task_directory,
                    )
                    return _autonomous_exit_code(state)

                # 非 continuous：直接返回 waiting_input
                _print_autonomous_outcome(
                    state,
                    json_output=arguments.json_output,
                    task_directory=task_directory,
                )
                return _autonomous_exit_code(state)

        # 异常收尾：启动一次独立 fresh-session finalizer
        if _can_attempt_recovery(
            state=state,
            stage_result=effective_result,
            allow_incomplete_result=continuous,
        ):
            state, recovery_document = _recover_stage_once(
                state=state,
                task_directory=task_directory,
                repository_path=repository_path,
                claude_executable=claude_executable,
                max_turns=max_turns,
            )

            # finalizer 成功后检查人工决策
            if (
                state.handoff_ready
                and state.last_stage_result
                in ("stage_complete", "task_complete")
            ):
                if _check_and_create_pending(
                    state=state,
                    task_directory=task_directory,
                    human_wait_minutes=human_wait_minutes,
                    stage_document=recovery_document,
                ):
                    # 有人工决策
                    if continuous:
                        state = _continuous_loop(
                            state=state,
                            task_directory=task_directory,
                            repository_path=repository_path,
                            claude_executable=claude_executable,
                            max_turns=max_turns,
                            max_stages=max_stages,
                            lock_fd=lock_fd,
                            stages_started=1,
                            human_wait_minutes=human_wait_minutes,
                        )
                        _print_autonomous_outcome(
                            state,
                            json_output=arguments.json_output,
                            task_directory=task_directory,
                        )
                        return _autonomous_exit_code(state)

                    _print_autonomous_outcome(
                        state,
                        json_output=arguments.json_output,
                        task_directory=task_directory,
                    )
                    return _autonomous_exit_code(state)

        # 连续运行
        # resume 的首个阶段已启动，stages_started = 1
        if continuous and state.status not in ("completed", "blocked"):
            state = _continuous_loop(
                state=state,
                task_directory=task_directory,
                repository_path=repository_path,
                claude_executable=claude_executable,
                max_turns=max_turns,
                max_stages=max_stages,
                lock_fd=lock_fd,
                stages_started=1,
                human_wait_minutes=human_wait_minutes,
            )

        _print_autonomous_outcome(
            state,
            json_output=arguments.json_output,
            task_directory=task_directory,
        )

        return _autonomous_exit_code(state)
    finally:
        release_autonomous_lock(lock_fd)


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
                "No pending human input for this task. "
                "The task is not waiting for a decision."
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
        help="Enable continuous mode: auto-start new sessions after STAGE_COMPLETE",
    )
    parser.add_argument(
        "--max-stages",
        type=_positive_int,
        default=20,
        help=(
            "Maximum number of new development stages in continuous mode "
            "(default: 20, must be >= 1)"
        ),
    )
    parser.add_argument(
        "--human-wait-minutes",
        type=_positive_int,
        default=15,
        help=(
            "Minutes to wait for human decision before using fallback "
            "(default: 15, must be >= 1)"
        ),
    )


def _resolve_autonomous_effort(
    requested: ClaudeEffort | None,
    persisted: ClaudeEffort = DEFAULT_CLAUDE_EFFORT,
) -> ClaudeEffort:
    """Resolve start/resume effort without hidden defaults."""
    if requested is not None:
        return requested

    return persisted


def _add_context_guard_arguments(
    parser: argparse.ArgumentParser,
    *,
    resume: bool,
) -> None:
    """Add external request-size monitoring options.

    Start commands receive concrete defaults. Resume commands use ``None``
    defaults so persisted task settings remain authoritative unless explicitly
    overridden.
    """
    if resume:
        enabled_group = parser.add_mutually_exclusive_group()
        enabled_group.add_argument(
            "--context-guard",
            action="store_true",
            dest="context_guard",
            default=None,
            help="Enable shim request-size monitoring for this resumed task",
        )
        enabled_group.add_argument(
            "--no-context-guard",
            action="store_false",
            dest="context_guard",
            help="Disable persisted shim request-size monitoring",
        )
        default_metrics: Path | None = None
        default_warning: int | None = None
        default_hard: int | None = None
        default_poll: float | None = None
    else:
        parser.add_argument(
            "--context-guard",
            action="store_true",
            default=False,
            help=(
                "Monitor shim request metrics and rotate to a fresh-session "
                "finalizer before the configured hard request-size limit"
            ),
        )
        default_metrics = _default_context_metrics_file()
        default_warning = _DEFAULT_CONTEXT_WARNING_BYTES
        default_hard = _DEFAULT_CONTEXT_HARD_LIMIT_BYTES
        default_poll = _DEFAULT_CONTEXT_POLL_SECONDS

    parser.add_argument(
        "--context-metrics-file",
        type=Path,
        default=default_metrics,
        help=(
            "Shim NDJSON request metrics file "
            "(default: ~/.local/share/nvidia-model-shim/request-metrics.ndjson)"
        ),
    )
    parser.add_argument(
        "--context-warning-bytes",
        type=_positive_int,
        default=default_warning,
        help=(
            "Request body size that changes health to context_warning "
            f"(start default: {_DEFAULT_CONTEXT_WARNING_BYTES})"
        ),
    )
    parser.add_argument(
        "--context-hard-limit-bytes",
        type=_positive_int,
        default=default_hard,
        help=(
            "Request body size that stops the current session and starts a "
            f"fresh finalizer (start default: {_DEFAULT_CONTEXT_HARD_LIMIT_BYTES})"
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
        help="Start a fully autonomous Claude task",
    )
    _add_lookup_arguments(autonomous_start_parser)
    autonomous_start_parser.add_argument(
        "--repository",
        required=True,
        type=Path,
        help="Clean Git repository to modify",
    )
    autonomous_start_description_group = (
        autonomous_start_parser.add_mutually_exclusive_group(
            required=True,
        )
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
        help="Maximum Claude turns per segment (default: 40, must be >= 1)",
    )
    autonomous_start_parser.add_argument(
        "--effort",
        choices=CLAUDE_EFFORT_LEVELS,
        default=DEFAULT_CLAUDE_EFFORT,
        help=(
            "Claude Code effort level "
            "(default: %(default)s)"
        ),
    )
    autonomous_start_parser.add_argument(
        "--persistent-plan",
        action="store_true",
        default=False,
        help=(
            "Require Claude to create docs/agent/PLAN.json and let the "
            "orchestrator select and track one planned stage per session"
        ),
    )
    _add_continuous_arguments(autonomous_start_parser)
    _add_context_guard_arguments(autonomous_start_parser, resume=False)

    autonomous_resume_parser = commands.add_parser(
        "autonomous-resume",
        help=(
            "Resume a paused, blocked, or stale-running autonomous Claude task"
        ),
    )
    _add_lookup_arguments(autonomous_resume_parser)
    autonomous_resume_parser.add_argument(
        "--claude-executable",
        help="Claude Code executable path or command name",
    )
    autonomous_resume_parser.add_argument(
        "--max-turns",
        type=_positive_int,
        default=40,
        help="Maximum Claude turns per segment (default: 40, must be >= 1)",
    )
    autonomous_resume_parser.add_argument(
        "--effort",
        choices=CLAUDE_EFFORT_LEVELS,
        default=None,
        help=(
            "Override the persisted Claude Code effort "
            "(default: reuse task setting)"
        ),
    )
    _add_continuous_arguments(autonomous_resume_parser)
    _add_context_guard_arguments(autonomous_resume_parser, resume=True)

    autonomous_status_parser = commands.add_parser(
        "autonomous-status",
        help="Show autonomous task status without invoking Claude",
    )
    _add_lookup_arguments(autonomous_status_parser)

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

        if arguments.command == "autonomous-resume":
            return _run_autonomous_resume(arguments)

        if arguments.command == "autonomous-status":
            return _run_autonomous_status(arguments)

        if arguments.command == "autonomous-answer":
            return _run_autonomous_answer(arguments)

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
