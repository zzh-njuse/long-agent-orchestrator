"""Shared Backend contract suite — ``ScriptedBackend`` side (Stage A4).

Runs the identical assertion set from
``tests/backends/contract_common.py`` against the offline deterministic
backend. Passing validates the port contract offline, with no real
model tokens and no cross-Harness compatibility claim.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from long_agent_orchestrator.backends.scripted import (
    ScriptedAttempt,
    ScriptedBackend,
    ScriptedFailure,
)
from long_agent_orchestrator.harness_backend import (
    ApiRetry,
    BackendCapabilities,
    ModelActivity,
    ToolPhase,
    Usage,
    UsageSnapshot,
)
from tests.backends.contract_common import (
    BackendContractCase,
    ContractScenario,
    InFlightScenario,
    assert_backend_contract,
)

_SUCCESS_EVENTS = (
    ModelActivity(activity="requesting"),
    ModelActivity(activity="message_started"),
    UsageSnapshot(
        input_tokens=120,
        cache_read_input_tokens=30,
        cache_creation_input_tokens=10,
    ),
    ModelActivity(activity="content_delta"),
    ToolPhase(phase="started", tool_use_id="toolu_c1"),
    ToolPhase(phase="result", tool_use_id="toolu_c1"),
)

_FAILURE_EVENTS = (
    ModelActivity(activity="requesting"),
    ApiRetry(),
)

_INTERRUPTION_EVENTS = (
    ModelActivity(activity="requesting"),
    ModelActivity(activity="content_delta"),
)


def _scripted_case(
    tmp_path: Path,
) -> BackendContractCase:
    script = [
        # 1: fresh success (mirrors stream_success.ndjson).
        ScriptedAttempt(
            status="completed",
            events=_SUCCESS_EVENTS,
            usage=Usage(
                input_tokens=120,
                output_tokens=40,
                cache_read_input_tokens=30,
                cache_creation_input_tokens=10,
                cost_usd=0.3,
                runtime_seconds=12.0,
            ),
            num_turns=2,
            session_id="contract-session",
            result="contract-done",
            terminal_reason="completed",
        ),
        # 2: continuation success.
        ScriptedAttempt(
            status="completed",
            usage=Usage(
                input_tokens=50,
                output_tokens=5,
                cost_usd=0.1,
            ),
            num_turns=1,
            session_id="continued-session",
            result="continued",
            terminal_reason="completed",
        ),
        # 3: rate-limited failure with ModelArts provenance (the Run 2
        # terminal-cause-over-denial shape).
        ScriptedAttempt(
            status="failed",
            events=_FAILURE_EVENTS,
            failure=ScriptedFailure(
                kind="rate_limited",
                terminal_reason="api_error",
                subtype="error_during_execution",
                provider_code="modelarts.81101",
                stderr_excerpt=(
                    "modelarts.81101 request rate limited"
                ),
            ),
            usage=Usage(
                input_tokens=60,
                output_tokens=15,
                cost_usd=0.1,
            ),
            num_turns=3,
            result="Request failed",
            terminal_reason="api_error",
            subtype="error_during_execution",
        ),
        # 4: stream interruption stays a distinct kind.
        ScriptedAttempt(
            status="failed",
            events=_INTERRUPTION_EVENTS,
            failure=ScriptedFailure(
                kind="invalid_json",
                terminal_reason="invalid_json",
                subtype="error_invalid_json",
                stderr_excerpt=(
                    "stream ended without a result event"
                ),
            ),
            terminal_reason="invalid_json",
            subtype="error_invalid_json",
        ),
        # 5-6: transient/success retry pair (Controller-owned retry).
        ScriptedAttempt(
            status="failed",
            failure=ScriptedFailure(
                kind="api_error",
                terminal_reason="api_error",
                subtype="error_api",
                stderr_excerpt=(
                    "temporary upstream api error"
                ),
            ),
            usage=Usage(
                input_tokens=100,
                output_tokens=10,
                cost_usd=0.1,
            ),
            terminal_reason="api_error",
            subtype="error_api",
        ),
        ScriptedAttempt(
            status="completed",
            usage=Usage(
                input_tokens=200,
                output_tokens=20,
                cost_usd=0.2,
            ),
            num_turns=1,
            session_id="retry-recovered-session",
            result="recovered",
            terminal_reason="completed",
        ),
        # 7+: in-flight cancellation with the drain shape.
        ScriptedAttempt(
            status="failed",
            failure=ScriptedFailure(kind="unknown"),
            usage=Usage(
                input_tokens=15,
                output_tokens=5,
                cost_usd=0.4,
            ),
            num_turns=4,
            session_id="drain-flushed-session",
            delay_seconds=30.0,
            delay_poll_seconds=0.01,
        ),
    ]

    backend = ScriptedBackend(
        script=script,
        run_directory=tmp_path / "runs",
    )

    stripped = ScriptedBackend(
        script=script,
        run_directory=tmp_path / "runs-stripped",
        capabilities=BackendCapabilities(
            session_resume=True,
            stream_events=True,
            provider_options=("effort",),
        ),
    )

    return BackendContractCase(
        backend=backend,
        provider="scripted",
        run_directory=tmp_path / "runs",
        fresh=ContractScenario(
            name="scripted:fresh",
            expected_status="completed",
            expected_session_ref="contract-session",
            expected_usage=Usage(
                input_tokens=120,
                output_tokens=40,
                cache_read_input_tokens=30,
                cache_creation_input_tokens=10,
                cost_usd=0.3,
            ),
            expected_num_turns=2,
            expected_result="contract-done",
            expected_events=_SUCCESS_EVENTS,
        ),
        continued=ContractScenario(
            name="scripted:continued",
            expected_status="completed",
            expected_session_ref="continued-session",
            expected_usage=Usage(
                input_tokens=50,
                output_tokens=5,
                cost_usd=0.1,
            ),
            expected_num_turns=1,
            expected_result="continued",
            expected_events=(),
        ),
        failure=ContractScenario(
            name="scripted:rate-limit",
            expected_status="failed",
            expected_failure_kind="rate_limited",
            expected_provider_code="modelarts.81101",
            expected_terminal_reason="api_error",
            expected_usage=Usage(
                input_tokens=60,
                output_tokens=15,
                cost_usd=0.1,
            ),
            expected_num_turns=3,
            expected_result="Request failed",
            expected_events=_FAILURE_EVENTS,
        ),
        interruption=ContractScenario(
            name="scripted:stream-interrupted",
            expected_status="failed",
            expected_failure_kind="invalid_json",
            expected_events=_INTERRUPTION_EVENTS,
        ),
        retry_transient=ContractScenario(
            name="scripted:retry-transient",
            expected_status="failed",
            expected_failure_kind="api_error",
        ),
        retry_success=ContractScenario(
            name="scripted:retry-success",
            expected_status="completed",
            expected_session_ref="retry-recovered-session",
        ),
        in_flight=InFlightScenario(
            invocation_id="scripted-contract-cancel",
            cancel_reason="operator_request",
            flushed_usage=Usage(
                input_tokens=15,
                output_tokens=5,
                cost_usd=0.4,
            ),
            flushed_session_id="drain-flushed-session",
        ),
        stripped_backend=stripped,
        backend_launched=lambda: stripped.consumed_attempts > 0,
    )


def test_scripted_backend_satisfies_shared_contract(
    tmp_path: Path,
) -> None:
    assert_backend_contract(_scripted_case(tmp_path))


def test_scripted_backend_repeats_last_attempt_deterministically(
    tmp_path: Path,
) -> None:
    from long_agent_orchestrator.harness_backend import (
        InvocationRequest,
    )

    backend = ScriptedBackend(
        script=[
            ScriptedAttempt(
                status="completed",
                session_id="repeat-session",
                terminal_reason="completed",
            ),
        ],
        run_directory=tmp_path / "runs",
    )

    first = backend.invoke(
        InvocationRequest(
            invocation_id="repeat-1",
            prompt="repeat",
            call_kind="development",
        ),
    )
    second = backend.invoke(
        InvocationRequest(
            invocation_id="repeat-2",
            prompt="repeat",
            call_kind="development",
        ),
    )

    assert backend.consumed_attempts == 2
    assert first.session_ref is not None
    assert second.session_ref is not None
    assert (
        first.session_ref.opaque_id
        == second.session_ref.opaque_id
        == "repeat-session"
    )


def test_scripted_backend_declares_no_environment_probe(
    tmp_path: Path,
) -> None:
    backend = ScriptedBackend(
        script=[ScriptedAttempt()],
        run_directory=tmp_path / "runs",
    )

    assert backend.capabilities.environment_probe is False


def test_scripted_backend_requires_script(
    tmp_path: Path,
) -> None:
    with pytest.raises(ValueError):
        ScriptedBackend(
            script=[],
            run_directory=tmp_path / "runs",
        )


def test_finished_invocation_bookkeeping_is_bounded(
    tmp_path: Path,
) -> None:
    """Retention window keeps late-cancel observability, not a leak."""

    from long_agent_orchestrator.backends.scripted import (
        FINISHED_INVOCATION_RETENTION,
    )
    from long_agent_orchestrator.harness_backend import (
        InvocationRequest,
    )

    backend = ScriptedBackend(
        script=[ScriptedAttempt(terminal_reason="completed")],
        run_directory=tmp_path / "runs",
    )

    total = FINISHED_INVOCATION_RETENTION + 20

    for index in range(total):
        backend.invoke(
            InvocationRequest(
                invocation_id=f"bounded-{index}",
                prompt="bounded",
                call_kind="development",
            ),
        )

    assert backend.consumed_attempts == total

    # Recent invocations keep their observable late-cancel reporting.
    recent = backend.cancel(
        f"bounded-{total - 1}",
        reason="late",
    )
    assert recent.state == "already_terminal"

    # Invocations evicted beyond the retention window are unknown —
    # bounded memory, never an unbounded finished-entry leak.
    evicted = backend.cancel(
        "bounded-0",
        reason="late",
    )
    assert evicted.state == "unknown_invocation"
