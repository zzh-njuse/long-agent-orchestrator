"""2.2 步骤 A：v2 形状冻结钉死测试。

钉死三件事：

1. 形状——顶层块集合、每个块的字段集合、六值判别联合的词表；
2. 归属——v1 的每个字段在 v2 中的落点（块 + 字段名）；
3. 无损——v1↔v2 往返转换器对全部合法组合逐字段还原。

步骤 A 不接线：运行时读/写门仍是 v1（见 autonomous_state.py）。
"""

import json

import pytest
from pydantic import ValidationError

from long_agent_orchestrator.autonomous_environment_capabilities import (
    EnvironmentCapabilitySnapshot,
    McpServerCapability,
)
from long_agent_orchestrator.autonomous_state import (
    SCHEMA_VERSION,
    AutonomousState,
)
from long_agent_orchestrator.autonomous_state_v2 import (
    V2_SCHEMA_VERSION,
    AutonomousStateV2,
    BlockedLifecycle,
    BoundedAutonomyBlock,
    CompletedLifecycle,
    ContextGuardBlock,
    EnvironmentCapabilityBlock,
    FailureRecordBlock,
    HumanDecisionBlock,
    HumanRequiredEscalationRecord,
    HumanRequiredLifecycle,
    InvocationAccountingBlock,
    PausedLifecycle,
    PlanRuntimeBlock,
    ProgressMonitorBlock,
    RecoveryBlock,
    RunningLifecycle,
    StageHandoffBlock,
    TaskIdentityBlock,
    WaitingInputLifecycle,
    state_from_v2,
    state_to_v2,
)
from long_agent_orchestrator.budget import BudgetUsage
from long_agent_orchestrator.failure_provenance import (
    FailureSignalProvenance,
    UnhandledStopProvenance,
)
from long_agent_orchestrator.human_required_escalation import (
    enter_human_required,
)

# ── 语料：每个 v1 字段至少在一个状态中取非默认值 ──


def _base_state(**overrides: object) -> AutonomousState:
    defaults: dict[str, object] = {
        "task_id": "task-v2",
        "repository_path": "/srv/repo",
        "task_description": "v2 shape coverage",
        "base_commit": "base-commit-1",
        "created_at": "2026-08-25T00:00:00+00:00",
        "updated_at": "2026-08-25T03:00:00+00:00",
    }
    defaults.update(overrides)
    return AutonomousState(**defaults)  # type: ignore[arg-type]


def _human_required_full() -> AutonomousState:
    return _base_state(
        task_id="task-v2-hr",
        status="human_required",
        claude_session_id="sess-hr",
        session_generation=3,
        segment_count=2,
        max_turns=77,
        budget_usage=BudgetUsage(
            calls=4,
            cost_usd=0.75,
            input_tokens=80,
            output_tokens=40,
            runtime_seconds=5.5,
        ),
        latest_log_path="/logs/hr.log",
        last_result="partial output",
        failure_kind="api_error",
        failure_signal_provenance=FailureSignalProvenance(
            signal="process_error",
            producer_domain="stage_runner",
            cause="exit_nonzero",
            call_kind="development",
            stage_id="stage-001",
            attempts_used=2,
            max_attempts=3,
        ),
        last_unhandled_stop=UnhandledStopProvenance(
            status="blocked",
            last_stage_result="verification_failed",
            failure_kind="api_error",
            handoff_ready=False,
            plan_required=True,
            stage_attempt_retry_pending=False,
            stages_started=4,
            max_stages=30,
        ),
        last_error="boom",
        stage_count=4,
        current_stage_session_id="stage-sess",
        last_stage_result="human_required",
        continuous_run=True,
        recovery_attempted_stage=2,
        interrupted_resume_attempted_stage=3,
        max_audit_repair_rounds=3,
        human_required_reason="repair_limit_reached",
        human_required_detail=(
            "Repair budget exhausted after 3 rounds"
        ),
        human_required_at="2026-08-25T02:00:00+00:00",
        human_required_source_status="blocked",
        human_required_source_last_stage_result=(
            "verification_failed"
        ),
        human_required_source_handoff_ready=True,
        human_required_source_pending_input_type=(
            "requirement_verification"
        ),
        human_required_source_pending_human_verification_cycle=4,
        active_call_sequence=9,
        active_call=True,
        active_call_kind="development",
        active_call_started_at="2026-08-25T01:55:00+00:00",
        active_call_pid=4242,
        active_resume_session_id="resume-sess",
        active_claude_executable="/usr/local/bin/claude",
        # A3 additive backend identity: exercised with a non-default
        # (non-claude) writer purely to pin neutral round-trip
        # transport; production states written by this runtime carry
        # backend_id="claude" / contract 0.
        backend_id="codex",
        opaque_session_ref="codex-sess-77",
        backend_contract_version=1,
        active_invocation_id="inv-aa11bb22cc33",
        active_attempt_ordinal=2,
        applied_terminal_attempts=[
            "inv-99887766ff#1",
            "inv-aa11bb22cc33#2",
        ],
        last_terminal_invocation_id="inv-99887766ff",
        last_terminal_attempt_ordinal=1,
        terminal_replay_count=1,
        orchestrator_pid=4000,
        last_call_completed_at="2026-08-25T01:50:00+00:00",
        last_call_kind="finalizer",
        last_call_duration_seconds=12.5,
        last_call_terminal_reason="completed",
        last_call_failure_kind="api_error",
        last_call_subtype="overloaded",
        last_call_num_turns=11,
        last_call_exit_code=1,
        last_call_attempt_count=3,
        last_call_retry_count=2,
        last_call_retry_exhausted=True,
        last_call_retry_delays_seconds=[1.0, 2.5],
        last_development_session_id="dev-sess",
        last_finalizer_session_id="fin-sess",
        last_completion_audit_session_id="audit-sess",
        recovery_required=True,
        recovery_attempt_count=1,
        recovery_attempt_totals_by_stage={"stage-001": 2},
        recovery_last_failure="finalizer failed",
        verification_recovery_required=True,
        verification_recovery_episode_id="VREC-" + "ab" * 32,
        lifecycle_no_progress_triggered_at=(
            "2026-08-25T01:00:00+00:00"
        ),
        lifecycle_no_progress_detail=(
            "no durable change for 6 steps"
        ),
    )


def _waiting_input_rich() -> AutonomousState:
    return _base_state(
        task_id="task-v2-waiting",
        status="waiting_input",
        effort="low",
        pending_input_type="requirement_verification",
        pending_human_verification_cycle=2,
        last_decision_source="human",
        max_audit_repair_rounds=5,
        active_operator_intervention_id="INT-000042",
        previous_environment_capabilities=(
            EnvironmentCapabilitySnapshot(
                probe_status="success",
                mcp_servers={
                    "fs": McpServerCapability(status="connected"),
                },
            )
        ),
        environment_capabilities=EnvironmentCapabilitySnapshot(
            probe_status="failed",
        ),
        environment_capabilities_updated_at=(
            "2026-08-25T01:30:00+00:00"
        ),
        context_guard_enabled=True,
        context_metrics_file="/tmp/metrics.jsonl",
        context_warning_bytes=300_000,
        context_hard_limit_bytes=450_000,
        context_window_tokens=128_000,
        context_warning_tokens=90_000,
        context_hard_limit_tokens=110_000,
        context_poll_seconds=1.5,
        latest_request_metric_at="2026-08-25T01:40:00+00:00",
        latest_request_model="claude-test",
        latest_request_body_bytes=512_000,
        latest_request_messages_bytes=400_000,
        latest_request_tools_bytes=30_000,
        latest_request_input_tokens=10_000,
        latest_request_cache_read_input_tokens=80_000,
        latest_request_cache_creation_input_tokens=5_000,
        latest_request_total_context_tokens=95_000,
        last_activity_at="2026-08-25T01:41:00+00:00",
        context_guard_level="warning",
        active_context_guard_level="warning",
        context_guard_triggered_at="2026-08-25T01:42:00+00:00",
        context_rotation_count=2,
        progress_active_actor="TOOL",
        progress_sequence=7,
        stream_event_sequence=99,
        last_progress_at="2026-08-25T01:41:30+00:00",
        last_progress_type="tool_use",
        active_tool_use_ids=["toolu_01abc"],
        tool_phase_started_at="2026-08-25T01:41:10+00:00",
        plan_required=True,
        plan_path="docs/agent/PLAN.json",
        plan_revision=2,
        plan_stage_count=6,
        completed_plan_stages=3,
        current_plan_stage_id="stage-004",
        current_plan_stage_title="Implement verification",
        last_plan_error="stage failed",
        initial_plan_approval_required=True,
        approved_plan_revision=2,
        approved_plan_fingerprint="sha256:" + "ab" * 32,
        approved_plan_at="2026-08-25T01:35:00+00:00",
    )


def _blocked_legacy_with_reason() -> AutonomousState:
    """pre-re-entry bug 检查点：blocked 但保留 development_blocked 权威。"""
    return _base_state(
        task_id="task-v2-legacy",
        status="blocked",
        failure_kind="plan_blocked",
        last_stage_result="plan_blocked",
        handoff_ready=True,
        stage_attempt_retry_pending=True,
        human_required_reason="development_blocked",
        human_required_detail="Exhausted stage budget",
        human_required_at="2026-08-25T00:30:00+00:00",
        human_required_source_status="blocked",
        human_required_source_last_stage_result="plan_blocked",
        human_required_source_handoff_ready=False,
        human_required_source_pending_input_type="plan_revision",
        plan_required=True,
        plan_revision=3,
        plan_stage_count=5,
        completed_plan_stages=4,
        current_plan_stage_title="Exhausted stage",
        context_enriched_retry_stage_id="stage-005",
    )


def _paused_with_escalation_residue() -> AutonomousState:
    """`_clear_human_required` 形状：reason 已清、source 快照残留。"""
    return _base_state(
        task_id="task-v2-residue",
        status="paused",
        last_stage_result="plan_exhausted",
        pending_input_type="plan_revision",
        human_required_source_status="waiting_input",
        human_required_source_last_stage_result=(
            "verification_failed"
        ),
        human_required_source_handoff_ready=False,
        human_required_source_pending_input_type="stage_decision",
        human_required_source_pending_human_verification_cycle=1,
    )


CORPUS: dict[str, object] = {
    "default": _base_state(),
    "human_required_full": _human_required_full(),
    "waiting_input_rich": _waiting_input_rich(),
    "blocked_legacy_with_reason": _blocked_legacy_with_reason(),
    "paused_with_escalation_residue": (
        _paused_with_escalation_residue()
    ),
}


# ── v1 字段 → v2 落点登记表（归属钉死） ──

V1_FIELD_HOMES: dict[str, tuple[str, str]] = {
    "schema_version": ("<transformed>", "schema_version"),
    # identity
    "task_id": ("identity", "task_id"),
    "repository_path": ("identity", "repository_path"),
    "task_description": ("identity", "task_description"),
    "base_commit": ("identity", "base_commit"),
    "created_at": ("identity", "created_at"),
    # lifecycle（判别联合）
    "status": ("lifecycle", "status"),
    # escalation 持久历史块
    "human_required_reason": ("escalation", "reason"),
    "human_required_detail": ("escalation", "detail"),
    "human_required_at": ("escalation", "at"),
    "human_required_source_status": ("escalation", "source_status"),
    "human_required_source_last_stage_result": (
        "escalation",
        "source_last_stage_result",
    ),
    "human_required_source_handoff_ready": (
        "escalation",
        "source_handoff_ready",
    ),
    "human_required_source_pending_input_type": (
        "escalation",
        "source_pending_input_type",
    ),
    "human_required_source_pending_human_verification_cycle": (
        "escalation",
        "source_pending_human_verification_cycle",
    ),
    # invocation
    "claude_session_id": ("invocation", "claude_session_id"),
    "backend_id": ("invocation", "backend_id"),
    "opaque_session_ref": ("invocation", "opaque_session_ref"),
    "backend_contract_version": (
        "invocation",
        "backend_contract_version",
    ),
    "session_generation": ("invocation", "session_generation"),
    "segment_count": ("invocation", "segment_count"),
    "max_turns": ("invocation", "max_turns"),
    "effort": ("invocation", "effort"),
    "budget_usage": ("invocation", "budget_usage"),
    "latest_log_path": ("invocation", "latest_log_path"),
    "last_result": ("invocation", "last_result"),
    "active_call_sequence": ("invocation", "active_call_sequence"),
    "active_call": ("invocation", "active_call"),
    "active_call_kind": ("invocation", "active_call_kind"),
    "active_call_started_at": ("invocation", "active_call_started_at"),
    "active_call_pid": ("invocation", "active_call_pid"),
    "active_resume_session_id": (
        "invocation",
        "active_resume_session_id",
    ),
    "active_claude_executable": (
        "invocation",
        "active_claude_executable",
    ),
    "orchestrator_pid": ("invocation", "orchestrator_pid"),
    "active_invocation_id": (
        "invocation",
        "active_invocation_id",
    ),
    "active_attempt_ordinal": (
        "invocation",
        "active_attempt_ordinal",
    ),
    "applied_terminal_attempts": (
        "invocation",
        "applied_terminal_attempts",
    ),
    "last_terminal_invocation_id": (
        "invocation",
        "last_terminal_invocation_id",
    ),
    "last_terminal_attempt_ordinal": (
        "invocation",
        "last_terminal_attempt_ordinal",
    ),
    "terminal_replay_count": (
        "invocation",
        "terminal_replay_count",
    ),
    "last_call_completed_at": (
        "invocation",
        "last_call_completed_at",
    ),
    "last_call_kind": ("invocation", "last_call_kind"),
    "last_call_duration_seconds": (
        "invocation",
        "last_call_duration_seconds",
    ),
    "last_call_terminal_reason": (
        "invocation",
        "last_call_terminal_reason",
    ),
    "last_call_failure_kind": (
        "invocation",
        "last_call_failure_kind",
    ),
    "last_call_subtype": ("invocation", "last_call_subtype"),
    "last_call_num_turns": ("invocation", "last_call_num_turns"),
    "last_call_exit_code": ("invocation", "last_call_exit_code"),
    "last_call_attempt_count": (
        "invocation",
        "last_call_attempt_count",
    ),
    "last_call_retry_count": ("invocation", "last_call_retry_count"),
    "last_call_retry_exhausted": (
        "invocation",
        "last_call_retry_exhausted",
    ),
    "last_call_retry_delays_seconds": (
        "invocation",
        "last_call_retry_delays_seconds",
    ),
    "last_development_session_id": (
        "invocation",
        "last_development_session_id",
    ),
    "last_finalizer_session_id": (
        "invocation",
        "last_finalizer_session_id",
    ),
    "last_completion_audit_session_id": (
        "invocation",
        "last_completion_audit_session_id",
    ),
    # handoff
    "stage_count": ("handoff", "stage_count"),
    "current_stage_session_id": (
        "handoff",
        "current_stage_session_id",
    ),
    "handoff_ready": ("handoff", "handoff_ready"),
    "last_stage_result": ("handoff", "last_stage_result"),
    "continuous_run": ("handoff", "continuous_run"),
    "recovery_attempted_stage": (
        "handoff",
        "recovery_attempted_stage",
    ),
    "interrupted_resume_attempted_stage": (
        "handoff",
        "interrupted_resume_attempted_stage",
    ),
    "stage_attempt_retry_pending": (
        "handoff",
        "stage_attempt_retry_pending",
    ),
    # failure
    "failure_kind": ("failure", "failure_kind"),
    "failure_signal_provenance": (
        "failure",
        "failure_signal_provenance",
    ),
    "last_unhandled_stop": ("failure", "last_unhandled_stop"),
    "last_error": ("failure", "last_error"),
    # human decision（共享：blocked 等态亦合法携带）
    "pending_input_type": ("human_decision", "pending_input_type"),
    "pending_human_verification_cycle": (
        "human_decision",
        "pending_human_verification_cycle",
    ),
    "last_decision_source": (
        "human_decision",
        "last_decision_source",
    ),
    # bounded autonomy
    "max_audit_repair_rounds": (
        "bounded_autonomy",
        "max_audit_repair_rounds",
    ),
    "active_operator_intervention_id": (
        "bounded_autonomy",
        "active_operator_intervention_id",
    ),
    # recovery
    "recovery_required": ("recovery", "recovery_required"),
    "recovery_attempt_count": (
        "recovery",
        "recovery_attempt_count",
    ),
    "recovery_attempt_totals_by_stage": (
        "recovery",
        "recovery_attempt_totals_by_stage",
    ),
    "recovery_last_failure": ("recovery", "recovery_last_failure"),
    "verification_recovery_required": (
        "recovery",
        "verification_recovery_required",
    ),
    "verification_recovery_episode_id": (
        "recovery",
        "verification_recovery_episode_id",
    ),
    "lifecycle_no_progress_triggered_at": (
        "recovery",
        "lifecycle_no_progress_triggered_at",
    ),
    "lifecycle_no_progress_detail": (
        "recovery",
        "lifecycle_no_progress_detail",
    ),
    # plan runtime
    "plan_required": ("plan", "plan_required"),
    "plan_path": ("plan", "plan_path"),
    "plan_revision": ("plan", "plan_revision"),
    "plan_stage_count": ("plan", "plan_stage_count"),
    "completed_plan_stages": ("plan", "completed_plan_stages"),
    "current_plan_stage_id": ("plan", "current_plan_stage_id"),
    "current_plan_stage_title": ("plan", "current_plan_stage_title"),
    "last_plan_error": ("plan", "last_plan_error"),
    "initial_plan_approval_required": (
        "plan",
        "initial_plan_approval_required",
    ),
    "approved_plan_revision": ("plan", "approved_plan_revision"),
    "approved_plan_fingerprint": ("plan", "approved_plan_fingerprint"),
    "approved_plan_at": ("plan", "approved_plan_at"),
    "context_enriched_retry_stage_id": (
        "plan",
        "context_enriched_retry_stage_id",
    ),
    # context guard
    "context_guard_enabled": (
        "context_guard",
        "context_guard_enabled",
    ),
    "context_metrics_file": (
        "context_guard",
        "context_metrics_file",
    ),
    "context_warning_bytes": (
        "context_guard",
        "context_warning_bytes",
    ),
    "context_hard_limit_bytes": (
        "context_guard",
        "context_hard_limit_bytes",
    ),
    "context_window_tokens": (
        "context_guard",
        "context_window_tokens",
    ),
    "context_warning_tokens": (
        "context_guard",
        "context_warning_tokens",
    ),
    "context_hard_limit_tokens": (
        "context_guard",
        "context_hard_limit_tokens",
    ),
    "context_poll_seconds": (
        "context_guard",
        "context_poll_seconds",
    ),
    "latest_request_metric_at": (
        "context_guard",
        "latest_request_metric_at",
    ),
    "latest_request_model": (
        "context_guard",
        "latest_request_model",
    ),
    "latest_request_body_bytes": (
        "context_guard",
        "latest_request_body_bytes",
    ),
    "latest_request_messages_bytes": (
        "context_guard",
        "latest_request_messages_bytes",
    ),
    "latest_request_tools_bytes": (
        "context_guard",
        "latest_request_tools_bytes",
    ),
    "latest_request_input_tokens": (
        "context_guard",
        "latest_request_input_tokens",
    ),
    "latest_request_cache_read_input_tokens": (
        "context_guard",
        "latest_request_cache_read_input_tokens",
    ),
    "latest_request_cache_creation_input_tokens": (
        "context_guard",
        "latest_request_cache_creation_input_tokens",
    ),
    "latest_request_total_context_tokens": (
        "context_guard",
        "latest_request_total_context_tokens",
    ),
    "last_activity_at": ("context_guard", "last_activity_at"),
    "context_guard_level": ("context_guard", "context_guard_level"),
    "active_context_guard_level": (
        "context_guard",
        "active_context_guard_level",
    ),
    "context_guard_triggered_at": (
        "context_guard",
        "context_guard_triggered_at",
    ),
    "context_rotation_count": (
        "context_guard",
        "context_rotation_count",
    ),
    # progress monitor
    "progress_active_actor": (
        "progress",
        "progress_active_actor",
    ),
    "progress_sequence": ("progress", "progress_sequence"),
    "stream_event_sequence": ("progress", "stream_event_sequence"),
    "last_progress_at": ("progress", "last_progress_at"),
    "last_progress_type": ("progress", "last_progress_type"),
    "active_tool_use_ids": ("progress", "active_tool_use_ids"),
    "tool_phase_started_at": ("progress", "tool_phase_started_at"),
    # environment capabilities
    "previous_environment_capabilities": (
        "environment",
        "previous_environment_capabilities",
    ),
    "environment_capabilities": (
        "environment",
        "environment_capabilities",
    ),
    "environment_capabilities_updated_at": (
        "environment",
        "environment_capabilities_updated_at",
    ),
    # 顶层
    "updated_at": ("<top>", "updated_at"),
}

BLOCK_MODELS: dict[str, type] = {
    "identity": TaskIdentityBlock,
    "escalation": HumanRequiredEscalationRecord,
    "invocation": InvocationAccountingBlock,
    "handoff": StageHandoffBlock,
    "failure": FailureRecordBlock,
    "human_decision": HumanDecisionBlock,
    "bounded_autonomy": BoundedAutonomyBlock,
    "recovery": RecoveryBlock,
    "plan": PlanRuntimeBlock,
    "context_guard": ContextGuardBlock,
    "progress": ProgressMonitorBlock,
    "environment": EnvironmentCapabilityBlock,
}


# ── 形状钉死 ──


def test_top_level_shape_is_frozen() -> None:
    assert set(AutonomousStateV2.model_fields) == {
        "schema_version",
        "identity",
        "lifecycle",
        "escalation",
        "invocation",
        "handoff",
        "failure",
        "human_decision",
        "bounded_autonomy",
        "recovery",
        "plan",
        "context_guard",
        "progress",
        "environment",
        "updated_at",
    }


def test_block_field_sets_are_frozen() -> None:
    expected: dict[str, set[str]] = {
        "identity": {
            "task_id",
            "repository_path",
            "task_description",
            "base_commit",
            "created_at",
        },
        "escalation": {
            "reason",
            "detail",
            "at",
            "source_status",
            "source_last_stage_result",
            "source_handoff_ready",
            "source_pending_input_type",
            "source_pending_human_verification_cycle",
        },
        "invocation": {
            "claude_session_id",
            "backend_id",
            "opaque_session_ref",
            "backend_contract_version",
            "session_generation",
            "segment_count",
            "max_turns",
            "effort",
            "budget_usage",
            "latest_log_path",
            "last_result",
            "active_call_sequence",
            "active_call",
            "active_call_kind",
            "active_call_started_at",
            "active_call_pid",
            "active_resume_session_id",
            "active_claude_executable",
            "orchestrator_pid",
            "last_call_completed_at",
            "last_call_kind",
            "last_call_duration_seconds",
            "last_call_terminal_reason",
            "last_call_failure_kind",
            "last_call_subtype",
            "last_call_num_turns",
            "last_call_exit_code",
            "last_call_attempt_count",
            "last_call_retry_count",
            "last_call_retry_exhausted",
            "last_call_retry_delays_seconds",
            "last_development_session_id",
            "last_finalizer_session_id",
            "last_completion_audit_session_id",
            "active_invocation_id",
            "active_attempt_ordinal",
            "applied_terminal_attempts",
            "last_terminal_invocation_id",
            "last_terminal_attempt_ordinal",
            "terminal_replay_count",
        },
        "handoff": {
            "stage_count",
            "current_stage_session_id",
            "handoff_ready",
            "last_stage_result",
            "continuous_run",
            "recovery_attempted_stage",
            "interrupted_resume_attempted_stage",
            "stage_attempt_retry_pending",
        },
        "failure": {
            "failure_kind",
            "failure_signal_provenance",
            "last_unhandled_stop",
            "last_error",
        },
        "human_decision": {
            "pending_input_type",
            "pending_human_verification_cycle",
            "last_decision_source",
        },
        "bounded_autonomy": {
            "max_audit_repair_rounds",
            "active_operator_intervention_id",
        },
        "recovery": {
            "recovery_required",
            "recovery_attempt_count",
            "recovery_attempt_totals_by_stage",
            "recovery_last_failure",
            "verification_recovery_required",
            "verification_recovery_episode_id",
            "lifecycle_no_progress_triggered_at",
            "lifecycle_no_progress_detail",
        },
        "plan": {
            "plan_required",
            "plan_path",
            "plan_revision",
            "plan_stage_count",
            "completed_plan_stages",
            "current_plan_stage_id",
            "current_plan_stage_title",
            "last_plan_error",
            "initial_plan_approval_required",
            "approved_plan_revision",
            "approved_plan_fingerprint",
            "approved_plan_at",
            "context_enriched_retry_stage_id",
        },
        "context_guard": {
            "context_guard_enabled",
            "context_metrics_file",
            "context_warning_bytes",
            "context_hard_limit_bytes",
            # 3.6 generalization (2026-08-26): provider-agnostic
            # token thresholds for the usage-based source.
            "context_window_tokens",
            "context_warning_tokens",
            "context_hard_limit_tokens",
            "context_poll_seconds",
            "latest_request_metric_at",
            "latest_request_model",
            "latest_request_body_bytes",
            "latest_request_messages_bytes",
            "latest_request_tools_bytes",
            # Token telemetry from the usage-based source.
            "latest_request_input_tokens",
            "latest_request_cache_read_input_tokens",
            "latest_request_cache_creation_input_tokens",
            "latest_request_total_context_tokens",
            "last_activity_at",
            "context_guard_level",
            "active_context_guard_level",
            "context_guard_triggered_at",
            "context_rotation_count",
        },
        "progress": {
            "progress_active_actor",
            "progress_sequence",
            "stream_event_sequence",
            "last_progress_at",
            "last_progress_type",
            "active_tool_use_ids",
            "tool_phase_started_at",
        },
        "environment": {
            "previous_environment_capabilities",
            "environment_capabilities",
            "environment_capabilities_updated_at",
        },
    }

    assert set(BLOCK_MODELS) == set(expected)
    for name, model in BLOCK_MODELS.items():
        assert set(model.model_fields) == expected[name]


def test_field_homes_cover_every_v1_field_exactly_once() -> None:
    assert set(V1_FIELD_HOMES) == set(AutonomousState.model_fields)

    homes = [
        home
        for name, home in V1_FIELD_HOMES.items()
        if home[0] not in {"<transformed>", "<top>", "lifecycle"}
    ]
    assert len(homes) == len(set(homes)), "duplicate v2 home"

    for v1_name, (block, v2_name) in V1_FIELD_HOMES.items():
        if block in {"<transformed>", "<top>", "lifecycle"}:
            continue
        assert v2_name in BLOCK_MODELS[block].model_fields, (
            f"{v1_name} maps to missing field {block}.{v2_name}"
        )


# ── 判别联合 ──


@pytest.mark.parametrize(
    ("status", "variant"),
    [
        ("running", RunningLifecycle),
        ("paused", PausedLifecycle),
        ("completed", CompletedLifecycle),
        ("blocked", BlockedLifecycle),
        ("waiting_input", WaitingInputLifecycle),
        ("human_required", HumanRequiredLifecycle),
    ],
)
def test_lifecycle_variant_matches_status(
    status: str,
    variant: type,
) -> None:
    overrides: dict[str, object] = {"status": status}
    if status == "human_required":
        overrides["human_required_reason"] = "development_blocked"
        overrides["human_required_at"] = "2026-08-25T00:00:00+00:00"
    state = _base_state(**overrides)

    v2 = state_to_v2(state)

    assert isinstance(v2.lifecycle, variant)
    assert v2.lifecycle.status == status
    assert state_from_v2(v2).status == status


def test_unknown_lifecycle_status_is_rejected() -> None:
    payload = state_to_v2(_base_state()).model_dump(mode="json")
    payload["lifecycle"] = {"status": "exploded"}

    with pytest.raises(ValidationError):
        AutonomousStateV2.model_validate(payload)


# ── 跨字段不变量 ──


def test_human_required_requires_structured_reason() -> None:
    v2 = state_to_v2(
        _base_state(
            status="human_required",
            human_required_reason="development_blocked",
            human_required_at="2026-08-25T00:00:00+00:00",
        )
    )
    payload = v2.model_dump(mode="json")
    payload["escalation"]["reason"] = None

    with pytest.raises(ValidationError, match="structured"):
        AutonomousStateV2.model_validate(payload)


def test_non_human_required_accepts_empty_escalation() -> None:
    v2 = state_to_v2(_base_state(status="paused"))

    assert v2.escalation == HumanRequiredEscalationRecord()


def test_episode_id_requires_verification_recovery_flag() -> None:
    """步骤 D 不变量 2：四处 producer 成对写/成对清，可证安全。"""
    v2 = state_to_v2(
        _base_state(
            verification_recovery_required=True,
            verification_recovery_episode_id="VREC-" + "ab" * 32,
        )
    )
    payload = v2.model_dump(mode="json")
    payload["recovery"]["verification_recovery_required"] = False

    with pytest.raises(
        ValidationError,
        match="verification_recovery_required",
    ):
        AutonomousStateV2.model_validate(payload)


def test_flag_without_episode_is_accepted() -> None:
    """反向不成立是合法的：producer 可以先置位后补 episode。"""
    v2 = state_to_v2(
        _base_state(verification_recovery_required=True)
    )

    assert v2.recovery.verification_recovery_episode_id is None


def test_verification_cycle_requires_requirement_verification() -> None:
    """步骤 D 不变量 3：唯一非 None producer 同置两者，可证安全。"""
    v2 = state_to_v2(
        _base_state(
            status="waiting_input",
            pending_input_type="requirement_verification",
            pending_human_verification_cycle=2,
        )
    )
    payload = v2.model_dump(mode="json")
    payload["human_decision"]["pending_input_type"] = (
        "stage_decision"
    )

    with pytest.raises(
        ValidationError,
        match="pending_input_type",
    ):
        AutonomousStateV2.model_validate(payload)


# ── 严格性与冻结 ──


def test_extra_keys_are_rejected_at_top_and_block_level() -> None:
    payload = state_to_v2(_base_state()).model_dump(mode="json")

    payload["intruder"] = True
    with pytest.raises(ValidationError):
        AutonomousStateV2.model_validate(payload)

    payload = state_to_v2(_base_state()).model_dump(mode="json")
    payload["identity"]["intruder"] = True
    with pytest.raises(ValidationError):
        AutonomousStateV2.model_validate(payload)


def test_v2_models_are_frozen() -> None:
    v2 = state_to_v2(_base_state())

    with pytest.raises(ValidationError):
        v2.updated_at = "2030-01-01T00:00:00+00:00"

    with pytest.raises(ValidationError):
        v2.identity.task_id = "other"


# ── 无损往返 ──


@pytest.mark.parametrize("name", sorted(CORPUS))
def test_round_trip_is_lossless(name: str) -> None:
    state = CORPUS[name]
    assert isinstance(state, AutonomousState)

    v2 = state_to_v2(state)
    restored = state_from_v2(v2)

    assert restored == state
    assert restored.schema_version == SCHEMA_VERSION


def test_json_round_trip_preserves_v2() -> None:
    for name in sorted(CORPUS):
        state = CORPUS[name]
        assert isinstance(state, AutonomousState)
        v2 = state_to_v2(state)

        encoded = json.dumps(v2.model_dump(mode="json"))
        revalidated = AutonomousStateV2.model_validate_json(encoded)

        assert revalidated == v2
        assert revalidated.schema_version == V2_SCHEMA_VERSION


def test_production_escalation_writer_round_trips() -> None:
    """canonical writer（enter_human_required）产物直接往返。"""
    base = _base_state(status="blocked", failure_kind="api_error")
    escalated = enter_human_required(
        base,
        reason="repair_limit_reached",
        detail="budget exhausted",
    )

    restored = state_from_v2(state_to_v2(escalated))

    assert restored == escalated
    assert isinstance(
        state_to_v2(escalated).lifecycle,
        HumanRequiredLifecycle,
    )
    assert (
        state_to_v2(escalated).escalation.reason
        == "repair_limit_reached"
    )


def test_corpus_covers_every_field_with_non_default_value() -> None:
    """每个 v1 字段至少在一个语料状态中偏离默认值。

    与无损往返组合：任何字段被转换器丢弃都会在某个语料状态上
    破坏往返相等。
    """
    reference = AutonomousState(
        task_id="t",
        repository_path="r",
        task_description="d",
        base_commit="b",
    )
    reference_dump = reference.model_dump(mode="json")

    for field_name in AutonomousState.model_fields:
        if field_name in {
            "schema_version",  # v1 恒为 1，由形状测试钉死
            "task_id",
            "repository_path",
            "task_description",
            "base_commit",
        }:
            continue
        default_value = reference_dump[field_name]
        assert any(
            state.model_dump(mode="json")[field_name]
            != default_value
            for state in CORPUS.values()
            if isinstance(state, AutonomousState)
        ), f"no corpus state exercises {field_name}"
