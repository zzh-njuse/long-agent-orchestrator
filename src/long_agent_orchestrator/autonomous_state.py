"""自主长程运行模式的状态模型与持久化。"""

import fcntl
import json
import os
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, get_args

from pydantic import BaseModel, Field

from long_agent_orchestrator.autonomous_environment_capabilities import (
    EnvironmentCapabilitySnapshot,
)
from long_agent_orchestrator.budget import BudgetUsage
from long_agent_orchestrator.context_guard import (
    DEFAULT_CONTEXT_HARD_LIMIT_TOKENS,
    DEFAULT_CONTEXT_WARNING_TOKENS,
    DEFAULT_CONTEXT_WINDOW_TOKENS,
)
from long_agent_orchestrator.failure_provenance import (
    FailureSignalProvenance,
    UnhandledStopProvenance,
)

# Effort is an opaque provider option on the neutral port (ADR-0001
# §2.5): core persists and transports it without interpreting it. The
# default mirrors the sole real backend's declared default; membership
# in the backend's effort vocabulary is validated by the backend's
# request-gated capability check, pre-invocation.
DEFAULT_EFFORT = "max"

AutonomousStatus = Literal[
    "running",
    "paused",
    "completed",
    "blocked",
    "waiting_input",
    "human_required",
]
PendingInputType = Literal[
    "stage_decision",
    "plan_revision",
    "requirement_verification",
    "initial_plan_approval",
]

# HUMAN_REQUIRED 是 Controller 宏状态：自治循环无法在有限预算内可靠
# 继续，需要人工接管/处理系统级阻塞。它不是任务失败（blocked），不是
# TASK_COMPLETE，也不是 Requirement Verification 的 waiting_input。
# reason code 集合来自 docs/audit-repair-loop.md Part VIII §43。
HumanRequiredReason = Literal[
    "repair_limit_reached",
    "audit_protocol_failed",
    "verification_environment_unavailable",
    "verification_infrastructure_unresolved",
    "verification_recovery_state_invalid",
    "requirement_revision_required",
    "human_decision_required",
    "development_blocked",
]

# 供运行期动态校验 reason code（Literal 本身只在类型层生效）。
HUMAN_REQUIRED_REASON_VALUES: frozenset[str] = (
    frozenset(get_args(HumanRequiredReason))
)

# Controller-owned 自治 Audit -> Repair -> Re-Audit 硬上限的默认值。
# 设计文档（docs/audit-repair-loop.md §37）有意不固定默认值；该值是
# 实现裁决。语义：max_audit_repair_rounds = N 允许最多 N 个真实
# Development repair rounds；第 N+1 次审计仍存在阻塞时进入
# HUMAN_REQUIRED(repair_limit_reached)。
DEFAULT_MAX_AUDIT_REPAIR_ROUNDS = 3

SCHEMA_VERSION = 1

# v2 权威持久格式版本号（形状冻结于 autonomous_state_v2.py）。此处
# 不顶层导入该模块——它反向依赖本模块，顶层导入会成环；读门在函数内
# 局部导入（2.2 步骤 B）。
_V2_SCHEMA_VERSION = 2

TASK_COMPLETE_MARKER = "<LONG_AGENT_TASK_COMPLETE>"
STAGE_COMPLETE_MARKER = "<LONG_AGENT_STAGE_COMPLETE>"


class AutonomousState(BaseModel):
    """自主长程运行任务的持久化状态。"""

    schema_version: int = SCHEMA_VERSION
    task_id: str
    repository_path: str
    task_description: str
    base_commit: str
    status: AutonomousStatus = "running"
    claude_session_id: str | None = None

    # ── Backend 持久化身份（A3，追加式；ADR-0001 §2.6）──
    # 旧档案缺少这三个字段时默认 backend_id="claude"、contract v0——
    # 唯一曾写入这些字段的后端。Claude-named legacy 字段永久可读，
    # ClaudeBackend 将其解释为自己的 opaque ref；新字段并行写入。
    backend_id: str = "claude"
    opaque_session_ref: str | None = None
    backend_contract_version: int = Field(default=0, ge=0)
    session_generation: int = 0
    segment_count: int = 0
    max_turns: int = 40
    effort: str = DEFAULT_EFFORT
    budget_usage: BudgetUsage = Field(default_factory=BudgetUsage)
    latest_log_path: str | None = None
    last_result: str | None = None
    failure_kind: str | None = None
    failure_signal_provenance: FailureSignalProvenance | None = None
    last_unhandled_stop: UnhandledStopProvenance | None = None
    last_error: str | None = None
    created_at: str = Field(
        default_factory=lambda: datetime.now(UTC).isoformat(),
    )
    updated_at: str = Field(
        default_factory=lambda: datetime.now(UTC).isoformat(),
    )

    # ── 阶段文档交接与新 Session 轮换 ──
    stage_count: int = 0
    current_stage_session_id: str | None = None
    handoff_ready: bool = False
    last_stage_result: str | None = None
    continuous_run: bool = False
    recovery_attempted_stage: int | None = None

    # 同一未完成阶段因 idle/overall timeout 被中断后，最多自动沿用一次
    # 原 Claude session。若恢复后的同一阶段再次超时，后续人工 resume
    # 会使用 fresh session，避免反复恢复一个可能已经异常的上下文。
    interrupted_resume_attempted_stage: int | None = None

    # ── 人工决策 ──
    # 旧状态缺少此字段时按现有 stage_decision 语义读取。
    pending_input_type: PendingInputType = "stage_decision"
    pending_human_verification_cycle: int | None = None
    last_decision_source: str | None = None  # "human" 或 "fallback"

    # ── Bounded Autonomy / 结构化人工升级 ──
    # Controller-owned 自治 repair 硬上限。仅在 autonomous-start 创建
    # 任务时写入并持久化；resume 不得通过新的 CLI 值提升已有任务的
    # budget，模型更无权修改。旧任务缺少此字段时读取默认值。
    max_audit_repair_rounds: int = DEFAULT_MAX_AUDIT_REPAIR_ROUNDS

    # status == "human_required" 时必须携带结构化 reason（权威）以及
    # 可选的人类可读 detail。resume/reload 后保持不变。
    human_required_reason: HumanRequiredReason | None = None
    human_required_detail: str | None = None
    human_required_at: str | None = None

    # Controller routing facts captured immediately before the first
    # transition into HUMAN_REQUIRED. They preserve the workflow
    # continuation point without classifying the concrete failure.
    human_required_source_status: AutonomousStatus | None = None
    human_required_source_last_stage_result: str | None = None
    human_required_source_handoff_ready: bool | None = None
    human_required_source_pending_input_type: PendingInputType | None = None
    human_required_source_pending_human_verification_cycle: int | None = None

    # Runtime pointer to the Controller-owned intervention currently
    # authorizing the next bounded autonomy epoch. Historical authority
    # remains in immutable operator-interventions/INT-* artifacts.
    active_operator_intervention_id: str | None = Field(
        default=None,
        pattern=r"^INT-[0-9]{6}$",
    )

    # ── 运行中可观测性 ──
    # active_call_sequence 统计已经开始的 Claude CLI 调用。它会在调用前
    # 立即增加，因此运行中的 status 不再长期显示 Calls: 0。
    active_call_sequence: int = 0
    active_call: bool = False
    active_call_kind: str | None = None
    active_call_started_at: str | None = None
    active_call_pid: int | None = None
    active_resume_session_id: str | None = None
    active_claude_executable: str | None = None
    orchestrator_pid: int | None = None

    # 一次逻辑调用的重放身份（A3，ADR-0001 §2.3/§2.7）：稳定
    # invocation_id 跨重试复用，每次后端执行尝试自 1 递增
    # attempt_ordinal；二者在尝试启动前持久化（扩展
    # active_call_sequence/active_call_kind 语义）。
    active_invocation_id: str | None = None
    active_attempt_ordinal: int = 0

    last_call_completed_at: str | None = None
    last_call_kind: str | None = None
    last_call_duration_seconds: float | None = None
    last_call_terminal_reason: str | None = None
    last_call_failure_kind: str | None = None
    last_call_subtype: str | None = None
    last_call_num_turns: int | None = None
    last_call_exit_code: int | None = None

    # 终态投递的去重账本（A3；复核修正后为任务生命周期集合）：
    # 同一 (invocation_id, attempt_ordinal) 的终态在任务生命周期内
    # 只生效一次——不止相邻重复，任意间隔与重启后的重复投递同样
    # 拒绝。legacy last_terminal_* 字段保留为兼容镜像，不再是去重
    # 权威；terminal_replay_count 记录被拒绝的重复投递次数。
    applied_terminal_attempts: list[str] = Field(
        default_factory=list,
    )
    last_terminal_invocation_id: str | None = None
    last_terminal_attempt_ordinal: int | None = None
    terminal_replay_count: int = 0

    # 一次逻辑调用内部的瞬时 API 重试情况。
    last_call_attempt_count: int = 0
    last_call_retry_count: int = 0
    last_call_retry_exhausted: bool = False
    last_call_retry_delays_seconds: list[float] = Field(
        default_factory=list,
    )

    # 区分正常开发 session 与独立 finalizer session，便于诊断。
    last_development_session_id: str | None = None
    last_finalizer_session_id: str | None = None
    last_completion_audit_session_id: str | None = None

    # ── 当前环境能力 ──
    # 每次 Claude 调用前探测 MCP 等外部能力，并将经过脱敏的最新
    # 快照持久化。旧状态缺少这些字段时默认视为尚未探测。
    previous_environment_capabilities: (
        EnvironmentCapabilitySnapshot | None
    ) = None
    environment_capabilities: (
        EnvironmentCapabilitySnapshot | None
    ) = None
    environment_capabilities_updated_at: str | None = None

    # ── Recovery 状态 ──
    # 用于异常终止后的 finalizer 恢复流程。
    # recovery_attempt_count 记录的是“当前活跃本地 Recovery 链”的用量：
    # 每个失败的 Development attempt 最多 2 次 Recovery；链在耗尽退休
    # （retire_exhausted_recovery_epoch）、被接受的收尾或新 Development
    # attempt 开始时重置，因此它绝不是整个逻辑 Stage 的生命周期累计值。
    recovery_required: bool = False
    recovery_attempt_count: int = 0

    # Historical Recovery accounting. Unlike recovery_attempt_count,
    # these per-logical-stage totals are monotonic and never reset.
    # They provide durable accounting for Operator Intervention epochs
    # without changing legacy local Recovery semantics.
    recovery_attempt_totals_by_stage: dict[str, int] = Field(
        default_factory=dict
    )

    recovery_last_failure: str | None = None

    # Dedicated Verification Recovery is authoritative in
    # verification-recovery.json. These fields are only a durable workflow
    # pointer used to prevent resume/intervention from starting Development
    # while verification-only work is pending or terminal.
    verification_recovery_required: bool = False
    verification_recovery_episode_id: str | None = Field(
        default=None,
        pattern=r"^VREC-[0-9a-f]{64}$",
    )

    # ── Lifecycle no-progress guard（Round 2）──
    # 连续 max_no_progress_steps 个控制步内 durable 语义状态完全没有变化时，
    # 自治生命周期循环显式停止并记录原因。它是 runaway 保护的最后防线：
    # 正常的每个控制步都会改变下列之一（stage/plan/recovery/audit 进度），
    # 因此该字段为 None 表示从未触发。非 None 时由 operator 检查后处理。
    lifecycle_no_progress_triggered_at: str | None = None
    lifecycle_no_progress_detail: str | None = None

    # ── 外部上下文容量保护 ──
    # 这些字段只观察请求尺寸（默认来自模型 usage 流，可选来自外部
    # shim 的 metrics 文件），不修改 Claude Code 的系统 prompt、工具
    # 或内部上下文管理。达到 hard limit 时终止当前 CLI 调用并交给
    # fresh-session finalizer 收尾。
    context_guard_enabled: bool = False
    context_metrics_file: str | None = None
    context_warning_bytes: int = 400_000
    context_hard_limit_bytes: int = 520_000
    # Token thresholds for the provider-agnostic usage-based source
    # (3.6 generalization, 2026-08-26 ruling): percentages of a
    # configurable context window — default window 200k, warning 70%
    # (140k), hard 85% (170k).
    context_window_tokens: int = DEFAULT_CONTEXT_WINDOW_TOKENS
    context_warning_tokens: int = DEFAULT_CONTEXT_WARNING_TOKENS
    context_hard_limit_tokens: int = DEFAULT_CONTEXT_HARD_LIMIT_TOKENS
    context_poll_seconds: float = 2.0
    latest_request_metric_at: str | None = None
    latest_request_model: str | None = None
    latest_request_body_bytes: int | None = None
    latest_request_messages_bytes: int | None = None
    latest_request_tools_bytes: int | None = None
    # Token-based telemetry from the usage-based source.
    latest_request_input_tokens: int | None = None
    latest_request_cache_read_input_tokens: int | None = None
    latest_request_cache_creation_input_tokens: int | None = None
    latest_request_total_context_tokens: int | None = None
    # Updated whenever the active Claude session shows signs of progress.
    last_activity_at: str | None = None
    context_guard_level: str | None = None
    active_context_guard_level: str | None = None
    context_guard_triggered_at: str | None = None
    context_rotation_count: int = 0

    # ── Progress Monitor V1 (actor-aware forward-progress observation) ──
    # Real-time trusted progress telemetry. These fields replace the historical
    # repository-mtime idle heuristic. Old states without them load with the
    # deterministic defaults below. Only allowlisted trusted events advance
    # ``progress_sequence`` / ``last_progress_at``; ``stream_event_sequence``
    # counts every parsed stream event (observability only).
    progress_active_actor: str = "NONE"  # NONE / MODEL / TOOL
    progress_sequence: int = 0
    stream_event_sequence: int = 0
    last_progress_at: str | None = None
    last_progress_type: str | None = None
    active_tool_use_ids: list[str] = Field(default_factory=list)
    tool_phase_started_at: str | None = None

    # ── Claude 自主规划 / docs/agent/PLAN.json ──
    # 仅在 autonomous-start 显式传入 --persistent-plan 时启用。旧任务
    # 默认关闭，以保持向后兼容；一旦启用，resume 会沿用持久化设置。
    #
    # Stage-local Development attempt budget bookkeeping:
    # stage_attempt_retry_pending 由 Controller 在记录“允许 same-stage
    # redevelopment 的失败”（结构化 finalizer acceptance incomplete）时
    # 置位。同一 logical PLAN stage 的下一次 Development 启动会提交下一个
    # attempt（PLAN.json attempts += 1）并清除该标记；标记未置位时
    # crash/resume/replay 继续当前 attempt，绝不重复计数。
    stage_attempt_retry_pending: bool = False

    # Bounded automatic structural splitting (Part D): the ONE automatic
    # context-enriched Development retry authorized after a max_turns-family
    # termination is keyed by PLAN stage ID. The recovery-exhaustion reroute
    # stamps the current stage ID when it authorizes that single retry; a
    # later recovery exhaustion over the SAME stage ID routes into the
    # bounded structural split path instead of a second reroute. A fresh
    # logical stage implicitly supersedes the marker; fresh incarnations
    # that KEEP a stage ID (human-approved PLAN revision, structural
    # split) clear it explicitly at their state-sync seams.
    context_enriched_retry_stage_id: str | None = None

    plan_required: bool = False
    plan_path: str | None = None
    plan_revision: int = 0
    plan_stage_count: int = 0
    completed_plan_stages: int = 0
    current_plan_stage_id: str | None = None
    current_plan_stage_title: str | None = None
    last_plan_error: str | None = None

    # ── Planning-only bootstrap / initial PLAN approval gate ──
    # New persistent tasks (autonomous-start --persistent-plan under the
    # planning-only bootstrap lifecycle) set initial_plan_approval_required.
    # Development may never commence for such a task until an explicit
    # human approval binds one exact PLAN revision + content fingerprint:
    #
    # - approved_plan_revision / approved_plan_fingerprint record the
    #   frozen, human-approved PLAN identity. They are written ONLY by the
    #   approval transaction (never by planning, recovery, splits, or
    #   resume) and never authorize a model call by themselves.
    # - approved_plan_at mirrors the human resolution timestamp.
    #
    # Old archives lack these fields (defaults below): they keep their
    # historical bootstrap semantics and their persisted max_turns fuse.
    initial_plan_approval_required: bool = False
    approved_plan_revision: int | None = Field(default=None, ge=1)
    approved_plan_fingerprint: str | None = Field(
        default=None,
        pattern=r"^sha256:[0-9a-f]{64}$",
    )
    approved_plan_at: str | None = None


# ── 中性会话身份辅助（复核修正 F3，ADR-0001 §2.6）──


def effective_resume_session_id(
    state: AutonomousState,
) -> str | None:
    """当前 Backend 路径的规范 resume 身份。

    ``(backend_id, opaque_session_ref, backend_contract_version)`` 是
    规范持续身份；此函数解析其中的 opaque 引用：已有 opaque ref 时
    必须使用它（legacy Claude 字段只是兼容镜像），旧档案没有
    opaque ref 时按 Claude/v0 默认回退到 ``claude_session_id``。
    backend_id 与合同版本由 resume guard 校验。
    """

    if state.opaque_session_ref:
        return state.opaque_session_ref

    return state.claude_session_id


def set_durable_session_identity(
    state: AutonomousState,
    session_id: str | None,
) -> None:
    """一致地写入两个会话身份（opaque 为规范，Claude 为镜像）。"""

    state.claude_session_id = session_id
    state.opaque_session_ref = session_id


def clear_durable_session_identity(state: AutonomousState) -> None:
    """一致地清空两个会话身份，防止轮换/重置后残留可 resume 的引用。"""

    state.claude_session_id = None
    state.opaque_session_ref = None


def _state_file_path(task_directory: Path) -> Path:
    """返回 autonomous-state.json 的路径。"""
    return task_directory / "autonomous-state.json"


def load_autonomous_state(
    task_directory: Path,
) -> AutonomousState | None:
    """从磁盘读取自主任务状态。文件不存在时返回 None。

    双格式读门（D5，2.2 步骤 B）：

    - ``schema_version == 1``（含缺省的旧档案）按 v1 读取，行为逐字节
      不变——旧档案/旧 checkpoint 零迁移（boundary §6 规则一）；
    - ``schema_version == 2`` 经 ``AutonomousStateV2`` 边界验证
      （跨字段不变量，fail-closed）后还原为当前内存模型；
    - 未知版本号拒绝读取（fail-closed），绝不静默按旧形状解释。

    向后兼容：旧 autonomous-state.json 缺少新字段时仍能正常读取。
    """
    path = _state_file_path(task_directory)

    if not path.is_file():
        return None

    text = path.read_text(encoding="utf-8")
    data = json.loads(text)

    schema_version = data.get("schema_version", SCHEMA_VERSION)

    if schema_version == _V2_SCHEMA_VERSION:
        # 局部导入：autonomous_state_v2 反向依赖本模块，顶层导入会成环。
        from long_agent_orchestrator.autonomous_state_v2 import (
            AutonomousStateV2,
            state_from_v2,
        )

        return state_from_v2(AutonomousStateV2.model_validate(data))

    if schema_version != SCHEMA_VERSION:
        raise ValueError(
            "unknown autonomous state schema_version: "
            f"{schema_version!r}"
        )

    # 向后兼容：补全新字段默认值
    if "last_decision_source" not in data:
        data["last_decision_source"] = None

    return AutonomousState.model_validate(data)


def save_autonomous_state(
    state: AutonomousState,
    task_directory: Path,
) -> Path:
    """原子写入自主任务状态到 autonomous-state.json。

    写门（D5，2.2 步骤 C）：落盘前把 v1 内存状态投影为 v2 权威持久
    格式并在边界验证跨字段不变量——非法组合（如 HUMAN_REQUIRED 缺
    结构化 reason）无法落盘。读门同时接受 v1 与 v2，旧档案零迁移。

    通过临时文件 + os.replace 实现原子写入，避免中途崩溃导致文件损坏。
    """
    # 局部导入：autonomous_state_v2 反向依赖本模块，顶层导入会成环。
    from long_agent_orchestrator.autonomous_state_v2 import (
        state_to_v2,
    )

    state.updated_at = datetime.now(UTC).isoformat()

    target = _state_file_path(task_directory)
    payload = state_to_v2(state).model_dump(mode="json")
    encoded = json.dumps(payload, ensure_ascii=False, indent=2)

    fd, tmp_path = tempfile.mkstemp(
        dir=task_directory,
        prefix=".autonomous-state-",
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(encoded)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, str(target))
    except BaseException:
        # 清理临时文件
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise

    return target


# ── 任务级文件锁 ──


def _lock_file_path(task_directory: Path) -> Path:
    """返回 autonomous.lock 的路径。"""
    return task_directory / "autonomous.lock"


class AutonomousLockAcquireError(RuntimeError):
    """无法获取自主任务锁（另一个进程正在运行）。"""


def acquire_autonomous_lock(
    task_directory: Path,
) -> int:
    """尝试获取任务级非阻塞文件锁。

    Returns:
        锁文件的文件描述符 (fd)，调用方必须保持其存活，
        最终调用 release_autonomous_lock(fd) 释放。

    Raises:
        AutonomousLockAcquireError: 另一个进程已持有锁。
    """
    lock_path = _lock_file_path(task_directory)
    task_directory.mkdir(parents=True, exist_ok=True)

    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o644)

    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        raise AutonomousLockAcquireError(
            "Another autonomous-start or autonomous-resume process is already "
            "running for this task (lock held)."
        ) from None

    return fd


def release_autonomous_lock(fd: int) -> None:
    """释放由 acquire_autonomous_lock 获取的文件锁。"""
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


# ── 严格完成标记检测 ──


# 编译一次：匹配独立一行的 <LONG_AGENT_TASK_COMPLETE>，前后允许空白字符
_COMPLETE_LINE_RE = re.compile(
    r"^[ \t]*" + re.escape(TASK_COMPLETE_MARKER) + r"[ \t]*$",
    re.MULTILINE,
)

# 匹配独立一行的 <LONG_AGENT_STAGE_COMPLETE>，前后允许空白字符
_STAGE_COMPLETE_LINE_RE = re.compile(
    r"^[ \t]*" + re.escape(STAGE_COMPLETE_MARKER) + r"[ \t]*$",
    re.MULTILINE,
)


def is_task_complete(result_text: str) -> bool:
    """判断结果文本是否包含独立一行的完成标记。

    标记必须作为独立一行输出，前后允许空白字符。
    仅在文本中提及但未作为独立行输出，不算完成。
    """
    return bool(_COMPLETE_LINE_RE.search(result_text))


def is_stage_complete(result_text: str) -> bool:
    """判断结果文本是否包含独立一行的阶段完成标记。

    标记必须作为独立一行输出，前后允许空白字符。
    TASK_COMPLETE 优先级高于 STAGE_COMPLETE。
    """
    # TASK_COMPLETE 优先
    if is_task_complete(result_text):
        return False
    return bool(_STAGE_COMPLETE_LINE_RE.search(result_text))
