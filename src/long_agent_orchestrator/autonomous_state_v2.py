"""自主任务状态 v2：分块 + 以 ``status`` 为判别键的宏状态联合体。

D5 裁决（2026-08-25，见 docs/tasks/architecture_followup_plan.md）：
v2 是**权威持久化格式**——跨字段不变量在唯一的读/写门验证，非法组合
无法落盘；旧 v1 档案零迁移可读。本模块是五步走的**步骤 A：形状冻结**，
只提供模型与无损往返转换器，零运行时变更——``load_autonomous_state`` /
``save_autonomous_state`` 仍按 v1 读写。

设计事实（2.2 侦察，登记 N8）：

- v1 的 ``AutonomousState`` 是 104 个平铺字段，无跨字段约束；
- HUMAN_REQUIRED 的升级载荷（reason/detail/at + 5 个 source 快照）不是
  纯粹的当前态专属字段：``_clear_human_required`` 离开 human_required 时
  只清 reason/detail/at 而保留 source 快照；legacy plan_blocked 检查点
  在 ``status="blocked"`` 下仍携带 ``human_required_reason``（见
  ``human_required_plan_revision_reentry`` 的识别条件）。因此升级载荷在
  v2 中是**持久历史块**而非变体独占载荷；
- 判别联合体当前冻结封闭的六值宏状态词表，并为按状态专属的载荷
  （后续阶段的 waiting/authorization 载荷）预留结构位置。

硬不变量（全部经 producer/固件全量审计证明可证安全；第一条步骤 A
冻结，后两条步骤 D 硬化，证明链见 ``_validate_invariants``）：

1. ``status == "human_required"`` 必须携带结构化 ``reason``；
2. ``verification_recovery_episode_id`` 非 None ⟹
   ``verification_recovery_required`` 为 True；
3. ``pending_human_verification_cycle`` 非 None ⟹
   ``pending_input_type == "requirement_verification"``。
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from long_agent_orchestrator.autonomous_environment_capabilities import (
    EnvironmentCapabilitySnapshot,
)
from long_agent_orchestrator.autonomous_state import (
    DEFAULT_EFFORT,
    SCHEMA_VERSION,
    AutonomousState,
    AutonomousStatus,
    HumanRequiredReason,
    PendingInputType,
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

V2_SCHEMA_VERSION: Literal[2] = 2


class _FrozenBlock(BaseModel):
    """v2 持久块基类：冻结、拒绝未知键。"""

    model_config = ConfigDict(frozen=True, extra="forbid")


# ── 语义块 ──


class TaskIdentityBlock(_FrozenBlock):
    """任务身份：创建后不再变化的事实。"""

    task_id: str
    repository_path: str
    task_description: str
    base_commit: str
    created_at: str


class HumanRequiredEscalationRecord(_FrozenBlock):
    """HUMAN_REQUIRED 升级载荷（持久历史块）。

    仅由 ``enter_human_required``（canonical）与
    ``restore_development_blocked_boundary``（再升级）写入；离开
    human_required 时 reason/detail/at 被清除、source 快照可能被保留
    （``_clear_human_required`` 行为），因此该块独立于当前宏状态存在。
    """

    reason: HumanRequiredReason | None = None
    detail: str | None = None
    at: str | None = None
    source_status: AutonomousStatus | None = None
    source_last_stage_result: str | None = None
    source_handoff_ready: bool | None = None
    source_pending_input_type: PendingInputType | None = None
    source_pending_human_verification_cycle: int | None = None


# ── 宏状态判别联合（封闭六值词表） ──


class RunningLifecycle(_FrozenBlock):
    status: Literal["running"]


class PausedLifecycle(_FrozenBlock):
    status: Literal["paused"]


class CompletedLifecycle(_FrozenBlock):
    status: Literal["completed"]


class BlockedLifecycle(_FrozenBlock):
    status: Literal["blocked"]


class WaitingInputLifecycle(_FrozenBlock):
    status: Literal["waiting_input"]


class HumanRequiredLifecycle(_FrozenBlock):
    status: Literal["human_required"]


LifecycleState = Annotated[
    RunningLifecycle
    | PausedLifecycle
    | CompletedLifecycle
    | BlockedLifecycle
    | WaitingInputLifecycle
    | HumanRequiredLifecycle,
    Field(discriminator="status"),
]


def _lifecycle_for_status(
    status: AutonomousStatus,
) -> (
    RunningLifecycle
    | PausedLifecycle
    | CompletedLifecycle
    | BlockedLifecycle
    | WaitingInputLifecycle
    | HumanRequiredLifecycle
):
    if status == "running":
        return RunningLifecycle(status=status)
    if status == "paused":
        return PausedLifecycle(status=status)
    if status == "completed":
        return CompletedLifecycle(status=status)
    if status == "blocked":
        return BlockedLifecycle(status=status)
    if status == "waiting_input":
        return WaitingInputLifecycle(status=status)
    return HumanRequiredLifecycle(status=status)


# ── 遥测与工作块 ──


class InvocationAccountingBlock(_FrozenBlock):
    """Claude 调用记账与活跃/末次调用遥测。"""

    claude_session_id: str | None = None

    # Backend 持久化身份（A3 追加式，ADR-0001 §2.6）：旧档案缺省
    # backend_id="claude"、contract v0。legacy Claude 字段永久可读。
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
    active_call_sequence: int = 0
    active_call: bool = False
    active_call_kind: str | None = None
    active_call_started_at: str | None = None
    active_call_pid: int | None = None
    active_resume_session_id: str | None = None
    active_claude_executable: str | None = None
    orchestrator_pid: int | None = None

    # 重放身份（A3，ADR-0001 §2.3/§2.7）：稳定 invocation_id +
    # 每次后端执行尝试递增的 attempt_ordinal，尝试启动前持久化。
    active_invocation_id: str | None = None
    active_attempt_ordinal: int = 0

    # 终态投递去重账本（A3；复核修正后为任务生命周期集合）：
    # 已生效的 (invocation_id, attempt_ordinal) 键全集，任意间隔
    # 或重启后的重复投递均拒绝；legacy last_terminal_* 仅为镜像。
    applied_terminal_attempts: list[str] = Field(
        default_factory=list,
    )
    last_terminal_invocation_id: str | None = None
    last_terminal_attempt_ordinal: int | None = None
    terminal_replay_count: int = 0
    last_call_completed_at: str | None = None
    last_call_kind: str | None = None
    last_call_duration_seconds: float | None = None
    last_call_terminal_reason: str | None = None
    last_call_failure_kind: str | None = None
    last_call_subtype: str | None = None
    last_call_num_turns: int | None = None
    last_call_exit_code: int | None = None
    last_call_attempt_count: int = 0
    last_call_retry_count: int = 0
    last_call_retry_exhausted: bool = False
    last_call_retry_delays_seconds: list[float] = Field(
        default_factory=list,
    )
    last_development_session_id: str | None = None
    last_finalizer_session_id: str | None = None
    last_completion_audit_session_id: str | None = None


class StageHandoffBlock(_FrozenBlock):
    """阶段文档交接与 Session 轮换。"""

    stage_count: int = 0
    current_stage_session_id: str | None = None
    handoff_ready: bool = False
    last_stage_result: str | None = None
    continuous_run: bool = False
    recovery_attempted_stage: int | None = None
    interrupted_resume_attempted_stage: int | None = None
    stage_attempt_retry_pending: bool = False


class FailureRecordBlock(_FrozenBlock):
    """当前失败事实（分类投影与恢复的输入）。"""

    failure_kind: str | None = None
    failure_signal_provenance: FailureSignalProvenance | None = None
    last_unhandled_stop: UnhandledStopProvenance | None = None
    last_error: str | None = None


class HumanDecisionBlock(_FrozenBlock):
    """人工决策语义。``pending_*`` 是共享字段：blocked 等态亦合法携带。"""

    pending_input_type: PendingInputType = "stage_decision"
    pending_human_verification_cycle: int | None = None
    last_decision_source: str | None = None


class BoundedAutonomyBlock(_FrozenBlock):
    """Bounded Autonomy 预算与活跃干预指针。"""

    max_audit_repair_rounds: int = 3
    active_operator_intervention_id: str | None = Field(
        default=None,
        pattern=r"^INT-[0-9]{6}$",
    )


class RecoveryBlock(_FrozenBlock):
    """Recovery 与 Verification Recovery 工作指针、无进展保护。"""

    recovery_required: bool = False
    recovery_attempt_count: int = 0
    recovery_attempt_totals_by_stage: dict[str, int] = Field(
        default_factory=dict,
    )
    recovery_last_failure: str | None = None
    verification_recovery_required: bool = False
    verification_recovery_episode_id: str | None = Field(
        default=None,
        pattern=r"^VREC-[0-9a-f]{64}$",
    )
    lifecycle_no_progress_triggered_at: str | None = None
    lifecycle_no_progress_detail: str | None = None


class PlanRuntimeBlock(_FrozenBlock):
    """Claude 自主规划 / docs/agent/PLAN.json 运行时镜像。"""

    plan_required: bool = False
    plan_path: str | None = None
    plan_revision: int = 0
    plan_stage_count: int = 0
    completed_plan_stages: int = 0
    current_plan_stage_id: str | None = None
    current_plan_stage_title: str | None = None
    last_plan_error: str | None = None

    # Planning-only bootstrap / initial PLAN approval gate. Old archives
    # lack these fields and load with the defaults: no approval gate,
    # historical bootstrap semantics preserved.
    initial_plan_approval_required: bool = False
    approved_plan_revision: int | None = Field(default=None, ge=1)
    approved_plan_fingerprint: str | None = Field(
        default=None,
        pattern=r"^sha256:[0-9a-f]{64}$",
    )
    approved_plan_at: str | None = None

    # Bounded automatic structural splitting (Part D): stage ID for which
    # the ONE automatic context-enriched Development retry was authorized.
    context_enriched_retry_stage_id: str | None = None


class ContextGuardBlock(_FrozenBlock):
    """外部上下文容量保护遥测。"""

    context_guard_enabled: bool = False
    context_metrics_file: str | None = None
    context_warning_bytes: int = 400_000
    context_hard_limit_bytes: int = 520_000
    context_window_tokens: int = DEFAULT_CONTEXT_WINDOW_TOKENS
    context_warning_tokens: int = DEFAULT_CONTEXT_WARNING_TOKENS
    context_hard_limit_tokens: int = DEFAULT_CONTEXT_HARD_LIMIT_TOKENS
    context_poll_seconds: float = 2.0
    latest_request_metric_at: str | None = None
    latest_request_model: str | None = None
    latest_request_body_bytes: int | None = None
    latest_request_messages_bytes: int | None = None
    latest_request_tools_bytes: int | None = None
    latest_request_input_tokens: int | None = None
    latest_request_cache_read_input_tokens: int | None = None
    latest_request_cache_creation_input_tokens: int | None = None
    latest_request_total_context_tokens: int | None = None
    last_activity_at: str | None = None
    context_guard_level: str | None = None
    active_context_guard_level: str | None = None
    context_guard_triggered_at: str | None = None
    context_rotation_count: int = 0


class ProgressMonitorBlock(_FrozenBlock):
    """Progress Monitor V1（actor aware forward-progress observation）。"""

    progress_active_actor: str = "NONE"
    progress_sequence: int = 0
    stream_event_sequence: int = 0
    last_progress_at: str | None = None
    last_progress_type: str | None = None
    active_tool_use_ids: list[str] = Field(default_factory=list)
    tool_phase_started_at: str | None = None


class EnvironmentCapabilityBlock(_FrozenBlock):
    """当前环境能力快照。"""

    previous_environment_capabilities: (
        EnvironmentCapabilitySnapshot | None
    ) = None
    environment_capabilities: (
        EnvironmentCapabilitySnapshot | None
    ) = None
    environment_capabilities_updated_at: str | None = None


# ── v2 顶层模型 ──


class AutonomousStateV2(BaseModel):
    """v2 权威持久化状态：分块 + 判别联合 + 跨字段不变量。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal[2] = V2_SCHEMA_VERSION
    identity: TaskIdentityBlock
    lifecycle: LifecycleState
    # 所有块均为必需：v2 文件只出自本系统的写门（总是完整写出），
    # 缺块即损坏，边界验证 fail-closed。
    escalation: HumanRequiredEscalationRecord
    invocation: InvocationAccountingBlock
    handoff: StageHandoffBlock
    failure: FailureRecordBlock
    human_decision: HumanDecisionBlock
    bounded_autonomy: BoundedAutonomyBlock
    recovery: RecoveryBlock
    plan: PlanRuntimeBlock
    context_guard: ContextGuardBlock
    progress: ProgressMonitorBlock
    environment: EnvironmentCapabilityBlock
    updated_at: str

    @model_validator(mode="after")
    def _validate_invariants(self) -> AutonomousStateV2:
        """边界硬不变量（2.2 步骤 D：全部可证安全）。

        每条都经全量 producer/固件审计证明对合法状态恒真：

        1. HUMAN_REQUIRED 必须携带结构化 reason——两个生产 writer
           （``enter_human_required`` /
           ``restore_development_blocked_boundary``）均机械置位；
        2. ``verification_recovery_episode_id`` 非 None ⟹
           ``verification_recovery_required`` 为 True——四处
           producer（autonomous_plan_runtime.py:293-294/639-640/
           679-680/713-714）全部成对写/成对清，无单侧写者；
        3. ``pending_human_verification_cycle`` 非 None ⟹
           ``pending_input_type == "requirement_verification"``——
           唯一非 None producer（task_audit_completion_runtime.py:
           441-446）同置两者；恢复路径只从同一升级前快照成对还原；
           其余写者一律置 None。
        """
        if (
            isinstance(self.lifecycle, HumanRequiredLifecycle)
            and self.escalation.reason is None
        ):
            raise ValueError(
                "status='human_required' requires a structured "
                "escalation reason"
            )

        if (
            self.recovery.verification_recovery_episode_id is not None
            and not self.recovery.verification_recovery_required
        ):
            raise ValueError(
                "verification_recovery_episode_id requires "
                "verification_recovery_required=True"
            )

        if (
            self.human_decision.pending_human_verification_cycle
            is not None
            and self.human_decision.pending_input_type
            != "requirement_verification"
        ):
            raise ValueError(
                "pending_human_verification_cycle requires "
                "pending_input_type='requirement_verification'"
            )

        return self


# ── 无损往返转换器（步骤 A；读/写门接线在步骤 B/C） ──


def state_to_v2(state: AutonomousState) -> AutonomousStateV2:
    """把 v1 内存状态投影为 v2 形状。"""
    return AutonomousStateV2(
        schema_version=V2_SCHEMA_VERSION,
        identity=TaskIdentityBlock(
            task_id=state.task_id,
            repository_path=state.repository_path,
            task_description=state.task_description,
            base_commit=state.base_commit,
            created_at=state.created_at,
        ),
        lifecycle=_lifecycle_for_status(state.status),
        escalation=HumanRequiredEscalationRecord(
            reason=state.human_required_reason,
            detail=state.human_required_detail,
            at=state.human_required_at,
            source_status=state.human_required_source_status,
            source_last_stage_result=(
                state.human_required_source_last_stage_result
            ),
            source_handoff_ready=(
                state.human_required_source_handoff_ready
            ),
            source_pending_input_type=(
                state.human_required_source_pending_input_type
            ),
            source_pending_human_verification_cycle=(
                state
                .human_required_source_pending_human_verification_cycle
            ),
        ),
        invocation=InvocationAccountingBlock(
            claude_session_id=state.claude_session_id,
            backend_id=state.backend_id,
            opaque_session_ref=state.opaque_session_ref,
            backend_contract_version=(
                state.backend_contract_version
            ),
            session_generation=state.session_generation,
            segment_count=state.segment_count,
            max_turns=state.max_turns,
            effort=state.effort,
            budget_usage=state.budget_usage.model_copy(deep=True),
            latest_log_path=state.latest_log_path,
            last_result=state.last_result,
            active_call_sequence=state.active_call_sequence,
            active_call=state.active_call,
            active_call_kind=state.active_call_kind,
            active_call_started_at=state.active_call_started_at,
            active_call_pid=state.active_call_pid,
            active_resume_session_id=state.active_resume_session_id,
            active_claude_executable=state.active_claude_executable,
            orchestrator_pid=state.orchestrator_pid,
            active_invocation_id=state.active_invocation_id,
            active_attempt_ordinal=state.active_attempt_ordinal,
            last_terminal_invocation_id=(
                state.last_terminal_invocation_id
            ),
            last_terminal_attempt_ordinal=(
                state.last_terminal_attempt_ordinal
            ),
            terminal_replay_count=state.terminal_replay_count,
            applied_terminal_attempts=list(
                state.applied_terminal_attempts
            ),
            last_call_completed_at=state.last_call_completed_at,
            last_call_kind=state.last_call_kind,
            last_call_duration_seconds=(
                state.last_call_duration_seconds
            ),
            last_call_terminal_reason=(
                state.last_call_terminal_reason
            ),
            last_call_failure_kind=state.last_call_failure_kind,
            last_call_subtype=state.last_call_subtype,
            last_call_num_turns=state.last_call_num_turns,
            last_call_exit_code=state.last_call_exit_code,
            last_call_attempt_count=state.last_call_attempt_count,
            last_call_retry_count=state.last_call_retry_count,
            last_call_retry_exhausted=(
                state.last_call_retry_exhausted
            ),
            last_call_retry_delays_seconds=list(
                state.last_call_retry_delays_seconds
            ),
            last_development_session_id=(
                state.last_development_session_id
            ),
            last_finalizer_session_id=state.last_finalizer_session_id,
            last_completion_audit_session_id=(
                state.last_completion_audit_session_id
            ),
        ),
        handoff=StageHandoffBlock(
            stage_count=state.stage_count,
            current_stage_session_id=state.current_stage_session_id,
            handoff_ready=state.handoff_ready,
            last_stage_result=state.last_stage_result,
            continuous_run=state.continuous_run,
            recovery_attempted_stage=state.recovery_attempted_stage,
            interrupted_resume_attempted_stage=(
                state.interrupted_resume_attempted_stage
            ),
            stage_attempt_retry_pending=(
                state.stage_attempt_retry_pending
            ),
        ),
        failure=FailureRecordBlock(
            failure_kind=state.failure_kind,
            failure_signal_provenance=(
                state.failure_signal_provenance
            ),
            last_unhandled_stop=state.last_unhandled_stop,
            last_error=state.last_error,
        ),
        human_decision=HumanDecisionBlock(
            pending_input_type=state.pending_input_type,
            pending_human_verification_cycle=(
                state.pending_human_verification_cycle
            ),
            last_decision_source=state.last_decision_source,
        ),
        bounded_autonomy=BoundedAutonomyBlock(
            max_audit_repair_rounds=state.max_audit_repair_rounds,
            active_operator_intervention_id=(
                state.active_operator_intervention_id
            ),
        ),
        recovery=RecoveryBlock(
            recovery_required=state.recovery_required,
            recovery_attempt_count=state.recovery_attempt_count,
            recovery_attempt_totals_by_stage=dict(
                state.recovery_attempt_totals_by_stage
            ),
            recovery_last_failure=state.recovery_last_failure,
            verification_recovery_required=(
                state.verification_recovery_required
            ),
            verification_recovery_episode_id=(
                state.verification_recovery_episode_id
            ),
            lifecycle_no_progress_triggered_at=(
                state.lifecycle_no_progress_triggered_at
            ),
            lifecycle_no_progress_detail=(
                state.lifecycle_no_progress_detail
            ),
        ),
        plan=PlanRuntimeBlock(
            plan_required=state.plan_required,
            plan_path=state.plan_path,
            plan_revision=state.plan_revision,
            plan_stage_count=state.plan_stage_count,
            completed_plan_stages=state.completed_plan_stages,
            current_plan_stage_id=state.current_plan_stage_id,
            current_plan_stage_title=state.current_plan_stage_title,
            last_plan_error=state.last_plan_error,
            initial_plan_approval_required=(
                state.initial_plan_approval_required
            ),
            approved_plan_revision=state.approved_plan_revision,
            approved_plan_fingerprint=(
                state.approved_plan_fingerprint
            ),
            approved_plan_at=state.approved_plan_at,
            context_enriched_retry_stage_id=(
                state.context_enriched_retry_stage_id
            ),
        ),
        context_guard=ContextGuardBlock(
            context_guard_enabled=state.context_guard_enabled,
            context_metrics_file=state.context_metrics_file,
            context_warning_bytes=state.context_warning_bytes,
            context_hard_limit_bytes=state.context_hard_limit_bytes,
            context_window_tokens=state.context_window_tokens,
            context_warning_tokens=state.context_warning_tokens,
            context_hard_limit_tokens=state.context_hard_limit_tokens,
            context_poll_seconds=state.context_poll_seconds,
            latest_request_metric_at=state.latest_request_metric_at,
            latest_request_model=state.latest_request_model,
            latest_request_body_bytes=state.latest_request_body_bytes,
            latest_request_messages_bytes=(
                state.latest_request_messages_bytes
            ),
            latest_request_tools_bytes=(
                state.latest_request_tools_bytes
            ),
            latest_request_input_tokens=(
                state.latest_request_input_tokens
            ),
            latest_request_cache_read_input_tokens=(
                state.latest_request_cache_read_input_tokens
            ),
            latest_request_cache_creation_input_tokens=(
                state.latest_request_cache_creation_input_tokens
            ),
            latest_request_total_context_tokens=(
                state.latest_request_total_context_tokens
            ),
            last_activity_at=state.last_activity_at,
            context_guard_level=state.context_guard_level,
            active_context_guard_level=(
                state.active_context_guard_level
            ),
            context_guard_triggered_at=(
                state.context_guard_triggered_at
            ),
            context_rotation_count=state.context_rotation_count,
        ),
        progress=ProgressMonitorBlock(
            progress_active_actor=state.progress_active_actor,
            progress_sequence=state.progress_sequence,
            stream_event_sequence=state.stream_event_sequence,
            last_progress_at=state.last_progress_at,
            last_progress_type=state.last_progress_type,
            active_tool_use_ids=list(state.active_tool_use_ids),
            tool_phase_started_at=state.tool_phase_started_at,
        ),
        environment=EnvironmentCapabilityBlock(
            previous_environment_capabilities=(
                state.previous_environment_capabilities
            ),
            environment_capabilities=(
                state.environment_capabilities
            ),
            environment_capabilities_updated_at=(
                state.environment_capabilities_updated_at
            ),
        ),
        updated_at=state.updated_at,
    )


def state_from_v2(v2: AutonomousStateV2) -> AutonomousState:
    """把 v2 形状还原为 v1 内存模型（当前运行时模型）。"""
    escalation = v2.escalation

    return AutonomousState(
        schema_version=SCHEMA_VERSION,
        task_id=v2.identity.task_id,
        repository_path=v2.identity.repository_path,
        task_description=v2.identity.task_description,
        base_commit=v2.identity.base_commit,
        created_at=v2.identity.created_at,
        status=v2.lifecycle.status,
        human_required_reason=escalation.reason,
        human_required_detail=escalation.detail,
        human_required_at=escalation.at,
        human_required_source_status=escalation.source_status,
        human_required_source_last_stage_result=(
            escalation.source_last_stage_result
        ),
        human_required_source_handoff_ready=(
            escalation.source_handoff_ready
        ),
        human_required_source_pending_input_type=(
            escalation.source_pending_input_type
        ),
        human_required_source_pending_human_verification_cycle=(
            escalation.source_pending_human_verification_cycle
        ),
        claude_session_id=v2.invocation.claude_session_id,
        backend_id=v2.invocation.backend_id,
        opaque_session_ref=v2.invocation.opaque_session_ref,
        backend_contract_version=(
            v2.invocation.backend_contract_version
        ),
        session_generation=v2.invocation.session_generation,
        segment_count=v2.invocation.segment_count,
        max_turns=v2.invocation.max_turns,
        effort=v2.invocation.effort,
        budget_usage=v2.invocation.budget_usage.model_copy(deep=True),
        latest_log_path=v2.invocation.latest_log_path,
        last_result=v2.invocation.last_result,
        active_call_sequence=v2.invocation.active_call_sequence,
        active_call=v2.invocation.active_call,
        active_call_kind=v2.invocation.active_call_kind,
        active_call_started_at=v2.invocation.active_call_started_at,
        active_call_pid=v2.invocation.active_call_pid,
        active_resume_session_id=(
            v2.invocation.active_resume_session_id
        ),
        active_claude_executable=(
            v2.invocation.active_claude_executable
        ),
        orchestrator_pid=v2.invocation.orchestrator_pid,
        active_invocation_id=v2.invocation.active_invocation_id,
        active_attempt_ordinal=(
            v2.invocation.active_attempt_ordinal
        ),
        last_terminal_invocation_id=(
            v2.invocation.last_terminal_invocation_id
        ),
        last_terminal_attempt_ordinal=(
            v2.invocation.last_terminal_attempt_ordinal
        ),
        terminal_replay_count=(
            v2.invocation.terminal_replay_count
        ),
        applied_terminal_attempts=list(
            v2.invocation.applied_terminal_attempts
        ),
        last_call_completed_at=v2.invocation.last_call_completed_at,
        last_call_kind=v2.invocation.last_call_kind,
        last_call_duration_seconds=(
            v2.invocation.last_call_duration_seconds
        ),
        last_call_terminal_reason=(
            v2.invocation.last_call_terminal_reason
        ),
        last_call_failure_kind=v2.invocation.last_call_failure_kind,
        last_call_subtype=v2.invocation.last_call_subtype,
        last_call_num_turns=v2.invocation.last_call_num_turns,
        last_call_exit_code=v2.invocation.last_call_exit_code,
        last_call_attempt_count=v2.invocation.last_call_attempt_count,
        last_call_retry_count=v2.invocation.last_call_retry_count,
        last_call_retry_exhausted=(
            v2.invocation.last_call_retry_exhausted
        ),
        last_call_retry_delays_seconds=list(
            v2.invocation.last_call_retry_delays_seconds
        ),
        last_development_session_id=(
            v2.invocation.last_development_session_id
        ),
        last_finalizer_session_id=(
            v2.invocation.last_finalizer_session_id
        ),
        last_completion_audit_session_id=(
            v2.invocation.last_completion_audit_session_id
        ),
        stage_count=v2.handoff.stage_count,
        current_stage_session_id=(
            v2.handoff.current_stage_session_id
        ),
        handoff_ready=v2.handoff.handoff_ready,
        last_stage_result=v2.handoff.last_stage_result,
        continuous_run=v2.handoff.continuous_run,
        recovery_attempted_stage=v2.handoff.recovery_attempted_stage,
        interrupted_resume_attempted_stage=(
            v2.handoff.interrupted_resume_attempted_stage
        ),
        stage_attempt_retry_pending=(
            v2.handoff.stage_attempt_retry_pending
        ),
        failure_kind=v2.failure.failure_kind,
        failure_signal_provenance=v2.failure.failure_signal_provenance,
        last_unhandled_stop=v2.failure.last_unhandled_stop,
        last_error=v2.failure.last_error,
        pending_input_type=v2.human_decision.pending_input_type,
        pending_human_verification_cycle=(
            v2.human_decision.pending_human_verification_cycle
        ),
        last_decision_source=v2.human_decision.last_decision_source,
        max_audit_repair_rounds=(
            v2.bounded_autonomy.max_audit_repair_rounds
        ),
        active_operator_intervention_id=(
            v2.bounded_autonomy.active_operator_intervention_id
        ),
        recovery_required=v2.recovery.recovery_required,
        recovery_attempt_count=v2.recovery.recovery_attempt_count,
        recovery_attempt_totals_by_stage=dict(
            v2.recovery.recovery_attempt_totals_by_stage
        ),
        recovery_last_failure=v2.recovery.recovery_last_failure,
        verification_recovery_required=(
            v2.recovery.verification_recovery_required
        ),
        verification_recovery_episode_id=(
            v2.recovery.verification_recovery_episode_id
        ),
        lifecycle_no_progress_triggered_at=(
            v2.recovery.lifecycle_no_progress_triggered_at
        ),
        lifecycle_no_progress_detail=(
            v2.recovery.lifecycle_no_progress_detail
        ),
        plan_required=v2.plan.plan_required,
        plan_path=v2.plan.plan_path,
        plan_revision=v2.plan.plan_revision,
        plan_stage_count=v2.plan.plan_stage_count,
        completed_plan_stages=v2.plan.completed_plan_stages,
        current_plan_stage_id=v2.plan.current_plan_stage_id,
        current_plan_stage_title=v2.plan.current_plan_stage_title,
        last_plan_error=v2.plan.last_plan_error,
        initial_plan_approval_required=(
            v2.plan.initial_plan_approval_required
        ),
        approved_plan_revision=v2.plan.approved_plan_revision,
        approved_plan_fingerprint=(
            v2.plan.approved_plan_fingerprint
        ),
        approved_plan_at=v2.plan.approved_plan_at,
        context_enriched_retry_stage_id=(
            v2.plan.context_enriched_retry_stage_id
        ),
        context_guard_enabled=v2.context_guard.context_guard_enabled,
        context_metrics_file=v2.context_guard.context_metrics_file,
        context_warning_bytes=v2.context_guard.context_warning_bytes,
        context_hard_limit_bytes=(
            v2.context_guard.context_hard_limit_bytes
        ),
        context_window_tokens=v2.context_guard.context_window_tokens,
        context_warning_tokens=v2.context_guard.context_warning_tokens,
        context_hard_limit_tokens=(
            v2.context_guard.context_hard_limit_tokens
        ),
        context_poll_seconds=v2.context_guard.context_poll_seconds,
        latest_request_metric_at=(
            v2.context_guard.latest_request_metric_at
        ),
        latest_request_model=v2.context_guard.latest_request_model,
        latest_request_body_bytes=(
            v2.context_guard.latest_request_body_bytes
        ),
        latest_request_messages_bytes=(
            v2.context_guard.latest_request_messages_bytes
        ),
        latest_request_tools_bytes=(
            v2.context_guard.latest_request_tools_bytes
        ),
        latest_request_input_tokens=(
            v2.context_guard.latest_request_input_tokens
        ),
        latest_request_cache_read_input_tokens=(
            v2.context_guard.latest_request_cache_read_input_tokens
        ),
        latest_request_cache_creation_input_tokens=(
            v2.context_guard.latest_request_cache_creation_input_tokens
        ),
        latest_request_total_context_tokens=(
            v2.context_guard.latest_request_total_context_tokens
        ),
        last_activity_at=v2.context_guard.last_activity_at,
        context_guard_level=v2.context_guard.context_guard_level,
        active_context_guard_level=(
            v2.context_guard.active_context_guard_level
        ),
        context_guard_triggered_at=(
            v2.context_guard.context_guard_triggered_at
        ),
        context_rotation_count=v2.context_guard.context_rotation_count,
        progress_active_actor=v2.progress.progress_active_actor,
        progress_sequence=v2.progress.progress_sequence,
        stream_event_sequence=v2.progress.stream_event_sequence,
        last_progress_at=v2.progress.last_progress_at,
        last_progress_type=v2.progress.last_progress_type,
        active_tool_use_ids=list(v2.progress.active_tool_use_ids),
        tool_phase_started_at=v2.progress.tool_phase_started_at,
        previous_environment_capabilities=(
            v2.environment.previous_environment_capabilities
        ),
        environment_capabilities=(
            v2.environment.environment_capabilities
        ),
        environment_capabilities_updated_at=(
            v2.environment.environment_capabilities_updated_at
        ),
        updated_at=v2.updated_at,
    )


__all__ = [
    "V2_SCHEMA_VERSION",
    "AutonomousStateV2",
    "BoundedAutonomyBlock",
    "BlockedLifecycle",
    "CompletedLifecycle",
    "ContextGuardBlock",
    "EnvironmentCapabilityBlock",
    "FailureRecordBlock",
    "HumanDecisionBlock",
    "HumanRequiredEscalationRecord",
    "HumanRequiredLifecycle",
    "InvocationAccountingBlock",
    "LifecycleState",
    "PausedLifecycle",
    "PlanRuntimeBlock",
    "ProgressMonitorBlock",
    "RecoveryBlock",
    "RunningLifecycle",
    "StageHandoffBlock",
    "TaskIdentityBlock",
    "WaitingInputLifecycle",
    "state_from_v2",
    "state_to_v2",
]
