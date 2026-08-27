"""Stage A1 tests: neutral harness backend port types (ADR-0001).

Pins the frozen shapes of ``harness_backend.py`` and the mechanical
``FailureKind`` relocation from ``claude_runner.py``. The classification
oracle itself is ``tests/test_failure_classification.py`` running
unmodified.
"""

from __future__ import annotations

import inspect
from dataclasses import FrozenInstanceError
from pathlib import Path
from typing import Any, get_args

import pytest
from pydantic import ValidationError

from long_agent_orchestrator.backends.claude.process import (
    FailureKind as RunnerFailureKind,
)
from long_agent_orchestrator.budget import BudgetUsage
from long_agent_orchestrator.harness_backend import (
    ApiRetry,
    ArtifactRef,
    BackendCapabilities,
    BackendCompatibilityError,
    BackendEvent,
    BackendFailure,
    CancellationResult,
    CancellationState,
    EventObserver,
    ExecutionOutcome,
    ExecutionStatus,
    FailureKind,
    HarnessBackend,
    HarnessSessionRef,
    InvocationOutcome,
    InvocationRequest,
    ModelActivity,
    ModelActivityKind,
    ProviderOption,
    ToolPermissionPolicy,
    ToolPhase,
    ToolPhaseKind,
    UnsupportedCapability,
    Usage,
    UsageSnapshot,
)

_FAILURE_KIND_VALUES = (
    "timeout",
    "max_turns",
    "budget_exhausted",
    "api_quota_exhausted",
    "api_subscription_invalid",
    "api_account_frozen",
    "api_account_blocked",
    "rate_limited",
    "api_error",
    "invalid_json",
    "permission_denied",
    "process_error",
    "context_limit",
    "idle_timeout",
    "model_progress_timeout",
    "tool_execution_timeout",
    "unknown",
)

_DECLARED_NOTHING = BackendCapabilities()

_ALL_DECLARED = BackendCapabilities(
    session_resume=True,
    structured_output=True,
    stream_events=True,
    provider_options=("effort",),
    effort_levels=("low", "medium", "high", "xhigh", "max"),
    permission_modes=("default", "acceptEdits", "plan", "bypassPermissions"),
    tool_controls=True,
    safe_mode=True,
)
# environment_probe stays False: it is the sole optional observation.

_FROZEN_VALUE_OBJECTS = [
    pytest.param(
        lambda: BackendCapabilities(session_resume=True),
        "session_resume",
        False,
        id="backend-capabilities",
    ),
    pytest.param(
        lambda: HarnessSessionRef(backend_id="claude", opaque_id="s1"),
        "opaque_id",
        "s2",
        id="harness-session-ref",
    ),
    pytest.param(
        lambda: ProviderOption(name="effort", value="max"),
        "value",
        "low",
        id="provider-option",
    ),
    pytest.param(
        lambda: ToolPermissionPolicy(permission_mode="acceptEdits"),
        "safe_mode",
        True,
        id="tool-permission-policy",
    ),
    pytest.param(
        lambda: UsageSnapshot(input_tokens=12),
        "input_tokens",
        0,
        id="usage-snapshot",
    ),
    pytest.param(
        lambda: ModelActivity(activity="requesting"),
        "activity",
        "content_delta",
        id="model-activity",
    ),
    pytest.param(
        lambda: ToolPhase(phase="started", tool_use_id="t1"),
        "tool_use_id",
        None,
        id="tool-phase",
    ),
    pytest.param(ApiRetry, "kind", "other", id="api-retry"),
    pytest.param(
        lambda: Usage(input_tokens=1),
        "input_tokens",
        2,
        id="usage",
    ),
    pytest.param(
        lambda: ArtifactRef(log_path=Path("logs/run.json")),
        "events_path",
        Path("logs/run.events.ndjson"),
        id="artifact-ref",
    ),
    pytest.param(
        lambda: BackendFailure(kind="api_error", provider="claude"),
        "retryable",
        True,
        id="backend-failure",
    ),
    pytest.param(
        lambda: ExecutionOutcome(status="completed", usage=Usage()),
        "num_turns",
        3,
        id="execution-outcome",
    ),
    pytest.param(
        lambda: InvocationOutcome(
            execution=ExecutionOutcome(status="completed", usage=Usage()),
        ),
        "session_ref",
        None,
        id="invocation-outcome",
    ),
    pytest.param(
        lambda: CancellationResult(
            invocation_id="inv-0001",
            state="terminated",
            reason="operator intervention",
        ),
        "reason",
        "other",
        id="cancellation-result",
    ),
]

_PYDANTIC_VALUE_OBJECTS = [
    BackendCapabilities,
    HarnessSessionRef,
    ProviderOption,
    ToolPermissionPolicy,
    UsageSnapshot,
    ModelActivity,
    ToolPhase,
    ApiRetry,
    Usage,
    ArtifactRef,
    BackendFailure,
    ExecutionOutcome,
    InvocationOutcome,
    CancellationResult,
]


def _session_ref() -> HarnessSessionRef:
    return HarnessSessionRef(backend_id="claude", opaque_id="session-1")


def _request(**overrides: Any) -> InvocationRequest:
    values: dict[str, Any] = {
        "invocation_id": "inv-0001",
        "prompt": "continue the task",
        "call_kind": "development",
    }
    values.update(overrides)
    return InvocationRequest(**values)


def _observer(event: BackendEvent) -> None:
    raise NotImplementedError("observers are not invoked by type tests")


class _FakeBackend:
    """Minimal synchronous port implementation for structural checks."""

    @property
    def backend_id(self) -> str:
        return "fake"

    @property
    def capabilities(self) -> BackendCapabilities:
        return _ALL_DECLARED

    def invoke(self, request: InvocationRequest) -> InvocationOutcome:
        raise NotImplementedError("type test only")

    def cancel(self, invocation_id: str, *, reason: str) -> CancellationResult:
        return CancellationResult(
            invocation_id=invocation_id,
            state="terminated",
            reason=reason,
        )


# ── FailureKind relocation ──


def test_failure_kind_vocabulary_is_exact_and_unchanged() -> None:
    assert get_args(FailureKind) == _FAILURE_KIND_VALUES


def test_failure_kind_relocation_preserves_identity() -> None:
    assert RunnerFailureKind is FailureKind
    assert get_args(RunnerFailureKind) == get_args(FailureKind)


# ── Closed vocabularies ──


def test_execution_status_is_exactly_the_three_terminal_values() -> None:
    assert get_args(ExecutionStatus) == ("completed", "failed", "cancelled")
    assert "unsupported" not in get_args(ExecutionStatus)


def test_call_kind_is_an_extensible_controller_owned_role() -> None:
    autonomous_roles = ("development", "finalizer", "completion_audit")
    legacy_roles = ("plan_task", "review_step")
    for role in (*autonomous_roles, *legacy_roles):
        request = _request(call_kind=role)
        assert request.call_kind == role
    with pytest.raises(ValueError):
        _request(call_kind="   ")


@pytest.mark.parametrize(
    "overrides",
    [
        {"invocation_id": ""},
        {"invocation_id": "   "},
        {"prompt": ""},
        {"prompt": "   "},
        {"call_kind": ""},
        {"call_kind": "   "},
        {"attempt_ordinal": 0},
        {"attempt_ordinal": -1},
        {"max_turns": 0},
        {"max_turns": -3},
        {"timeout_seconds": 0.0},
        {"timeout_seconds": -1.0},
        {"process_monitor_interval_seconds": 0.0},
        {"process_monitor_interval_seconds": -0.5},
    ],
)
def test_invocation_request_fails_closed_on_malformed_inputs(
    overrides: dict[str, Any],
) -> None:
    with pytest.raises(ValueError):
        _request(**overrides)


def test_invocation_request_defaults_preserve_watchdog_timing() -> None:
    request = _request()
    assert request.attempt_ordinal == 1
    assert request.max_turns == 5
    assert request.timeout_seconds is None
    assert request.process_monitor_interval_seconds == 1.0
    assert request.task_id is None
    assert request.operation_name is None
    assert request.metadata is None


def test_retry_attempts_share_invocation_id_and_increment_ordinal() -> None:
    first = _request()
    second = _request(attempt_ordinal=2)
    third = _request(attempt_ordinal=3, prior_session_ref=_session_ref())
    assert first.attempt_ordinal == 1
    assert second.invocation_id == first.invocation_id
    assert second.attempt_ordinal == 2
    assert third.attempt_ordinal == 3


def test_request_carries_neutral_artifact_log_context() -> None:
    request = _request(
        task_id="task-0007",
        operation_name="stage-development",
        metadata={"run": "42"},
    )
    assert request.task_id == "task-0007"
    assert request.operation_name == "stage-development"
    assert request.metadata == {"run": "42"}


def test_event_vocabularies_are_closed() -> None:
    assert get_args(ModelActivityKind) == (
        "requesting",
        "message_started",
        "content_delta",
        "tool_call_emitted",
        "tool_input_delta",
    )
    assert get_args(ToolPhaseKind) == ("started", "completed", "result")
    assert set(get_args(BackendEvent)) == {
        UsageSnapshot,
        ModelActivity,
        ToolPhase,
        ApiRetry,
    }


def test_event_kind_tags_are_distinct_and_closed() -> None:
    assert UsageSnapshot(input_tokens=1).kind == "usage_snapshot"
    assert ModelActivity(activity="requesting").kind == "model_activity"
    assert ToolPhase(phase="result").kind == "tool_phase"
    assert ApiRetry().kind == "api_retry"


def test_cancellation_state_is_exactly_three_reports() -> None:
    assert get_args(CancellationState) == (
        "terminated",
        "unknown_invocation",
        "already_terminal",
    )


# ── Frozen shapes ──


@pytest.mark.parametrize(("factory", "field", "value"), _FROZEN_VALUE_OBJECTS)
def test_value_objects_are_immutable(
    factory: Any,
    field: str,
    value: Any,
) -> None:
    obj = factory()
    with pytest.raises(ValidationError):
        setattr(obj, field, value)


@pytest.mark.parametrize("model", _PYDANTIC_VALUE_OBJECTS)
def test_value_objects_reject_unknown_fields(model: Any) -> None:
    with pytest.raises(ValidationError, match="Extra inputs"):
        model(unknown_field=1)


def test_invocation_request_is_frozen_and_rejects_unknown_fields() -> None:
    request = _request()
    with pytest.raises(FrozenInstanceError):
        request.prompt = "changed"
    with pytest.raises(TypeError):
        _request(unknown_field=1)


def test_session_ref_is_opaque_identity_only() -> None:
    assert set(HarnessSessionRef.model_fields) == {"backend_id", "opaque_id"}
    claude_ref = HarnessSessionRef(backend_id="claude", opaque_id="abc")
    other_ref = HarnessSessionRef(backend_id="other-harness", opaque_id="xyz")
    assert claude_ref.backend_id == "claude"
    assert other_ref.backend_id == "other-harness"


# ── Request-gated capabilities (ADR-0001 §2.2) ──


def test_fresh_invocation_does_not_require_session_resume() -> None:
    request = _request()
    assert _DECLARED_NOTHING.unsupported_capabilities(request) == ()
    _DECLARED_NOTHING.ensure_request_supported(request)


def test_continuation_requires_session_resume() -> None:
    request = _request(prior_session_ref=_session_ref())
    assert _DECLARED_NOTHING.unsupported_capabilities(request) == (
        "session_resume",
    )
    with pytest.raises(UnsupportedCapability) as excinfo:
        _DECLARED_NOTHING.ensure_request_supported(request)
    assert excinfo.value.missing_capabilities == ("session_resume",)
    assert "session_resume" in str(excinfo.value)


def test_structured_output_schema_gates_structured_output() -> None:
    request = _request(structured_output_schema={"type": "object"})
    assert _DECLARED_NOTHING.unsupported_capabilities(request) == (
        "structured_output",
    )
    _ALL_DECLARED.ensure_request_supported(request)


def test_registered_observers_gate_stream_events() -> None:
    assert _DECLARED_NOTHING.unsupported_capabilities(
        _request(event_observers=()),
    ) == ()
    request = _request(event_observers=(_observer,))
    assert _DECLARED_NOTHING.unsupported_capabilities(request) == (
        "stream_events",
    )
    _ALL_DECLARED.ensure_request_supported(request)


def test_provider_option_names_must_be_declared() -> None:
    undeclared = _request(
        provider_options=(ProviderOption(name="future-knob", value="1"),),
    )
    assert _DECLARED_NOTHING.unsupported_capabilities(undeclared) == (
        "provider_options",
    )
    assert _ALL_DECLARED.unsupported_capabilities(undeclared) == (
        "provider_options",
    )


def test_effort_option_additionally_requires_level_membership() -> None:
    declared_value = _request(
        provider_options=(ProviderOption(name="effort", value="max"),),
    )
    assert _ALL_DECLARED.unsupported_capabilities(declared_value) == ()

    bad_value = _request(
        provider_options=(ProviderOption(name="effort", value="turbo"),),
    )
    assert _ALL_DECLARED.unsupported_capabilities(bad_value) == (
        "effort_levels",
    )

    # Name and value can both be missing against an empty declaration.
    both_missing = _request(
        provider_options=(ProviderOption(name="effort", value="turbo"),),
    )
    assert _DECLARED_NOTHING.unsupported_capabilities(both_missing) == (
        "provider_options",
        "effort_levels",
    )


def test_tool_lists_require_tool_controls_capability() -> None:
    allowed = _request(
        tool_policy=ToolPermissionPolicy(allowed_tools=("Read",)),
    )
    assert _DECLARED_NOTHING.unsupported_capabilities(allowed) == (
        "tool_controls",
    )
    _ALL_DECLARED.ensure_request_supported(allowed)

    # Any non-None available_tools requires tool_controls, even empty.
    available_empty = _request(
        tool_policy=ToolPermissionPolicy(available_tools=()),
    )
    assert _DECLARED_NOTHING.unsupported_capabilities(available_empty) == (
        "tool_controls",
    )

    no_tool_lists = _request(
        tool_policy=ToolPermissionPolicy(available_tools=None),
    )
    assert _DECLARED_NOTHING.unsupported_capabilities(no_tool_lists) == ()


def test_tool_policy_gates_permission_mode_and_safe_mode() -> None:
    with_mode = _request(
        tool_policy=ToolPermissionPolicy(permission_mode="bypassPermissions"),
    )
    assert _DECLARED_NOTHING.unsupported_capabilities(with_mode) == (
        "permission_modes",
    )
    _ALL_DECLARED.ensure_request_supported(with_mode)

    with_safe_mode = _request(
        tool_policy=ToolPermissionPolicy(safe_mode=True),
    )
    assert _DECLARED_NOTHING.unsupported_capabilities(with_safe_mode) == (
        "safe_mode",
    )

    assert _DECLARED_NOTHING.unsupported_capabilities(_request()) == ()


def test_environment_probe_is_never_required_by_any_request() -> None:
    every_feature = _request(
        prior_session_ref=_session_ref(),
        structured_output_schema={"type": "object"},
        provider_options=(ProviderOption(name="effort", value="max"),),
        tool_policy=ToolPermissionPolicy(
            permission_mode="acceptEdits",
            allowed_tools=("Read",),
            safe_mode=True,
        ),
        event_observers=(_observer,),
    )
    assert _ALL_DECLARED.environment_probe is False
    assert _ALL_DECLARED.unsupported_capabilities(every_feature) == ()

    # A backend declaring nothing reports every used capability missing,
    # in the ADR §2.2 order, and never environment_probe.
    missing = _DECLARED_NOTHING.unsupported_capabilities(every_feature)
    assert missing == (
        "session_resume",
        "structured_output",
        "stream_events",
        "provider_options",
        "effort_levels",
        "permission_modes",
        "tool_controls",
        "safe_mode",
    )
    assert "environment_probe" not in missing


# ── Usage versus the cumulative budget ledger ──


def test_usage_is_immutable_and_distinct_from_budget_usage() -> None:
    attempt = Usage(input_tokens=10, output_tokens=5, runtime_seconds=1.5)
    with pytest.raises(ValidationError):
        attempt.input_tokens = 11
    assert "calls" not in Usage.model_fields
    assert Usage is not BudgetUsage

    # BudgetUsage stays the cumulative, mutable, Controller-owned ledger.
    ledger = BudgetUsage()
    assert "calls" in BudgetUsage.model_fields
    ledger.calls = 3
    assert ledger.calls == 3


# ── Pre-invocation exceptions ──


def test_pre_invocation_exceptions_are_runtime_errors() -> None:
    assert issubclass(UnsupportedCapability, RuntimeError)
    assert issubclass(BackendCompatibilityError, RuntimeError)
    error = UnsupportedCapability(("session_resume", "stream_events"))
    assert error.missing_capabilities == ("session_resume", "stream_events")
    assert "session_resume" in str(error)
    assert "stream_events" in str(error)


# ── The synchronous port ──


def test_harness_backend_protocol_is_synchronous() -> None:
    assert not inspect.iscoroutinefunction(HarnessBackend.invoke)
    assert not inspect.iscoroutinefunction(HarnessBackend.cancel)
    fake = _FakeBackend()
    assert isinstance(fake, HarnessBackend)
    assert not inspect.iscoroutinefunction(fake.invoke)
    assert not inspect.iscoroutinefunction(fake.cancel)


def test_harness_backend_operations_are_exactly_invoke_and_cancel() -> None:
    public_callables = {
        name
        for name in dir(HarnessBackend)
        if not name.startswith("_") and callable(getattr(HarnessBackend, name))
    }
    assert public_callables == {"invoke", "cancel"}
    assert isinstance(HarnessBackend.backend_id, property)
    assert isinstance(HarnessBackend.capabilities, property)


def test_cancel_takes_reason_keyword_only_and_reports_state() -> None:
    signature = inspect.signature(HarnessBackend.cancel)
    parameters = signature.parameters
    assert list(parameters) == ["self", "invocation_id", "reason"]
    assert parameters["reason"].kind is inspect.Parameter.KEYWORD_ONLY
    fake = _FakeBackend()
    result = fake.cancel("inv-0001", reason="operator intervention")
    assert result.state == "terminated"
    assert result.reason == "operator intervention"
    with pytest.raises(TypeError):
        fake.cancel("inv-0001", "positional reason")


def test_cancellation_result_reports_last_known_state() -> None:
    for state in get_args(CancellationState):
        result = CancellationResult(
            invocation_id="inv-0001",
            state=state,
            reason="idle timeout",
        )
        assert result.state == state
        assert result.reason == "idle timeout"


def test_event_observer_protocol_accepts_plain_functions() -> None:
    assert isinstance(_observer, EventObserver)
    request = _request(event_observers=(_observer,))
    assert request.event_observers == (_observer,)


def test_invocation_outcome_carries_optional_session_ref() -> None:
    execution = ExecutionOutcome(status="completed", usage=Usage())
    fresh = InvocationOutcome(execution=execution)
    assert fresh.session_ref is None
    continued = InvocationOutcome(
        execution=execution,
        session_ref=_session_ref(),
    )
    assert continued.session_ref == _session_ref()


def test_backend_failure_provider_is_a_neutral_string() -> None:
    failure = BackendFailure(
        kind="rate_limited",
        provider="claude",
        provider_code="modelarts.81101",
        retryable=True,
    )
    assert failure.provider == "claude"
    assert failure.provider_code == "modelarts.81101"
    assert failure.retryable is True
    with pytest.raises(ValidationError):
        BackendFailure(kind="unknown", provider="")
