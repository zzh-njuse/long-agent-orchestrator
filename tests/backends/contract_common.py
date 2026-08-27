"""The shared Backend contract assertion set (Stage A4).

``assert_backend_contract`` runs the identical port-level assertions
against any backend: fresh and continuing invocations, incremental
event order and completeness, failure normalization with provider
provenance, usage accounting with every real attempt counted, artifact
handles, idempotent cancellation with SIGTERM-drain evidence, replay
deduplication, and pre-invocation ``UnsupportedCapability`` with no
launch, state mutation, usage, or outcome.

Per-backend test modules build a :class:`BackendContractCase` (fake
scripts for ``ClaudeBackend``, deterministic scripts for
``ScriptedBackend``) and delegate here — the assertions themselves are
single-sourced.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from long_agent_orchestrator.autonomous_invocation import (
    apply_invocation_terminal,
)
from long_agent_orchestrator.autonomous_state import AutonomousState
from long_agent_orchestrator.backend_invoker import BackendInvoker
from long_agent_orchestrator.budget import BudgetLimits
from long_agent_orchestrator.harness_backend import (
    BackendEvent,
    ExecutionStatus,
    FailureKind,
    HarnessBackend,
    HarnessSessionRef,
    InvocationRequest,
    UnsupportedCapability,
    Usage,
)


@dataclass(frozen=True)
class ContractScenario:
    """Expected port behavior for one scripted invocation."""

    name: str
    expected_status: ExecutionStatus
    expected_failure_kind: FailureKind | None = None
    expected_provider_code: str | None = None
    expected_terminal_reason: str | None = None
    expected_session_ref: str | None = None
    expected_usage: Usage = field(default_factory=Usage)
    expected_num_turns: int | None = None
    expected_result: str | None = None
    expected_events: tuple[BackendEvent, ...] = ()


@dataclass(frozen=True)
class InFlightScenario:
    """One cancellable in-flight invocation (drain evidence)."""

    invocation_id: str
    cancel_reason: str
    flushed_usage: Usage
    flushed_session_id: str


@dataclass(frozen=True)
class BackendContractCase:
    """Everything the shared suite drives through one backend."""

    backend: HarnessBackend
    provider: str
    run_directory: Path
    fresh: ContractScenario
    continued: ContractScenario
    failure: ContractScenario
    interruption: ContractScenario
    retry_transient: ContractScenario
    retry_success: ContractScenario
    in_flight: InFlightScenario
    stripped_backend: HarnessBackend
    backend_launched: Callable[[], bool]


def _request(
    invocation_id: str,
    **overrides: Any,
) -> InvocationRequest:
    values: dict[str, Any] = {
        "invocation_id": invocation_id,
        "prompt": "contract prompt",
        "call_kind": "development",
        "max_turns": 3,
    }
    values.update(overrides)
    return InvocationRequest(**values)


def _usage_facts(usage: Usage) -> tuple[Any, ...]:
    """Comparable usage facts (runtime is wall-clock, not scripted)."""

    return (
        usage.input_tokens,
        usage.output_tokens,
        usage.cache_read_input_tokens,
        usage.cache_creation_input_tokens,
        usage.cost_usd or 0.0,
    )


def _assert_scenario(
    backend: HarnessBackend,
    provider: str,
    scenario: ContractScenario,
    *,
    invocation_id: str,
    prior_session_ref: HarnessSessionRef | None = None,
) -> HarnessSessionRef | None:
    observed: list[BackendEvent] = []

    request = _request(
        invocation_id,
        prior_session_ref=prior_session_ref,
        event_observers=(observed.append,),
    )

    outcome = backend.invoke(request)
    execution = outcome.execution

    assert execution.status == scenario.expected_status, (
        f"{scenario.name}: status {execution.status}"
    )

    if scenario.expected_failure_kind is None:
        assert execution.failure is None, scenario.name
    else:
        failure = execution.failure
        assert failure is not None, scenario.name
        assert failure.kind == scenario.expected_failure_kind, (
            f"{scenario.name}: kind {failure.kind}"
        )
        assert failure.provider == provider, scenario.name
        if scenario.expected_provider_code is not None:
            assert (
                failure.provider_code
                == scenario.expected_provider_code
            ), (
                f"{scenario.name}: provider_code "
                f"{failure.provider_code}"
            )
        if scenario.expected_terminal_reason is not None:
            assert (
                failure.terminal_reason
                == scenario.expected_terminal_reason
            ), scenario.name

    if scenario.expected_session_ref is None:
        assert outcome.session_ref is None, scenario.name
    else:
        assert outcome.session_ref is not None, scenario.name
        assert (
            outcome.session_ref.backend_id == provider
        ), scenario.name
        assert (
            outcome.session_ref.opaque_id
            == scenario.expected_session_ref
        ), scenario.name

    assert _usage_facts(execution.usage) == _usage_facts(
        scenario.expected_usage,
    ), scenario.name
    assert execution.num_turns == scenario.expected_num_turns, (
        scenario.name
    )

    payload = execution.raw_payload
    assert payload.get("result") == scenario.expected_result, (
        scenario.name
    )

    assert observed == list(scenario.expected_events), scenario.name

    artifacts = execution.artifacts
    assert artifacts is not None, scenario.name
    assert artifacts.log_path.exists(), scenario.name
    if scenario.expected_events:
        assert artifacts.events_path is not None, scenario.name
        assert artifacts.events_path.exists(), scenario.name

    return outcome.session_ref


def assert_backend_contract(
    case: BackendContractCase,
) -> None:
    """Run the full shared contract suite against one backend."""

    backend = case.backend

    assert backend.backend_id == case.provider

    # ── Fresh invoke, then continuation with the prior ref ──

    fresh_ref = _assert_scenario(
        backend,
        case.provider,
        case.fresh,
        invocation_id="contract-fresh-1",
    )

    assert fresh_ref is not None, "fresh invoke must create a session"

    _assert_scenario(
        backend,
        case.provider,
        case.continued,
        invocation_id="contract-continue-1",
        prior_session_ref=fresh_ref,
    )

    # ── Failure normalization with provider provenance ──

    _assert_scenario(
        backend,
        case.provider,
        case.failure,
        invocation_id="contract-failure-1",
    )

    # ── Stream interruption stays a distinct failure kind ──

    _assert_scenario(
        backend,
        case.provider,
        case.interruption,
        invocation_id="contract-interruption-1",
    )

    # ── Usage accounting: every real attempt counted, retries
    #    Controller-owned; duplicate terminal delivery deduped ──

    invoker = BackendInvoker(
        run_directory=case.run_directory,
        limits=BudgetLimits(max_total_tokens=1_000_000),
        sleep_fn=lambda _seconds: None,
        backend=backend,
    )

    outcome = invoker.run(
        "Contract transient retry pair.",
        call_kind="development",
    )

    assert outcome.success is True
    assert outcome.attempt_count == 2
    assert outcome.retry_count == 1
    assert outcome.invocation_id
    assert outcome.budget_usage.calls == 2
    assert len(outcome.log_paths) == 2

    state = AutonomousState(
        task_id="contract-replay",
        repository_path="/tmp/repository",
        task_description="Contract replay ledger.",
        base_commit="abc123",
        status="running",
    )

    first = apply_invocation_terminal(
        state,
        outcome=outcome,
        call_kind="development",
        utc_now_iso=lambda: "2026-08-27T00:00:01+00:00",
    )
    duplicate = apply_invocation_terminal(
        state,
        outcome=outcome,
        call_kind="development",
        utc_now_iso=lambda: "2026-08-27T00:00:02+00:00",
    )

    assert first is True
    assert duplicate is False
    assert state.segment_count == 1
    assert state.budget_usage.calls == 2
    assert state.terminal_replay_count == 1

    # ── Cancellation: idempotent, observable, drain-preserving ──

    unknown = backend.cancel(
        "contract-never-started",
        reason=case.in_flight.cancel_reason,
    )
    assert unknown.state == "unknown_invocation"

    outcome_holder: dict[str, Any] = {}

    # Deterministic synchronization: cancel only after the backend
    # reported the invocation start — never a scheduling race.
    started = threading.Event()

    def _run_in_flight() -> None:
        request = _request(
            case.in_flight.invocation_id,
            process_monitor_interval_seconds=0.05,
            process_started_callback=(
                lambda _pid: started.set()
            ),
        )
        outcome_holder["outcome"] = backend.invoke(request)

    thread = threading.Thread(target=_run_in_flight)
    thread.start()

    assert started.wait(timeout=10)

    first_cancel = backend.cancel(
        case.in_flight.invocation_id,
        reason=case.in_flight.cancel_reason,
    )
    assert first_cancel.state == "terminated"
    assert first_cancel.reason == case.in_flight.cancel_reason

    second_cancel = backend.cancel(
        case.in_flight.invocation_id,
        reason="second_request",
    )
    assert second_cancel.state == "terminated"
    assert second_cancel.reason == case.in_flight.cancel_reason

    thread.join(timeout=15)
    assert not thread.is_alive()

    # Explicit port cancellation owns the terminal status: the
    # outcome is ``cancelled``, never ``failed`` (ADR-0001 §2.3).
    cancelled = outcome_holder["outcome"]
    assert cancelled.execution.status == "cancelled"

    cancelled_failure = cancelled.execution.failure
    assert cancelled_failure is not None
    assert (
        cancelled_failure.terminal_reason
        == case.in_flight.cancel_reason
    )

    # SIGTERM-drain evidence: the flushed final result keeps its usage
    # and session metadata while the reason owns the terminal status.
    assert _usage_facts(cancelled.execution.usage) == _usage_facts(
        case.in_flight.flushed_usage,
    )
    assert cancelled.session_ref is not None
    assert (
        cancelled.session_ref.opaque_id
        == case.in_flight.flushed_session_id
    )

    finished_cancel = backend.cancel(
        case.in_flight.invocation_id,
        reason="late_request",
    )
    assert finished_cancel.state == "already_terminal"

    # ── Unsupported capability: pre-invocation, nothing launched ──

    launched_before = case.backend_launched()

    try:
        case.stripped_backend.invoke(
            _request(
                "contract-unsupported-1",
                structured_output_schema={"type": "object"},
            ),
        )
    except UnsupportedCapability:
        pass
    else:
        raise AssertionError(
            "structured-output request on a backend without the "
            "capability must fail closed pre-invocation"
        )

    assert case.backend_launched() == launched_before
