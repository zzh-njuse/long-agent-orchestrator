"""Normalized outcomes are the Controller authority (post-review F1).

A hostile contract backend whose ``raw_payload`` is empty — or carries
deliberately contradicting Claude-shaped control fields — must pass
through ``BackendInvoker`` with the normalized ``ExecutionOutcome``
facts winning every decision: success, transient retry classification,
per-attempt usage accounting, and resume session chaining. The
legacy-compatible attempt view must be projected from those normalized
fields, never from the raw payload.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from long_agent_orchestrator.backend_invoker import BackendInvoker
from long_agent_orchestrator.budget import BudgetLimits
from long_agent_orchestrator.harness_backend import (
    ArtifactRef,
    BackendCapabilities,
    BackendFailure,
    CancellationResult,
    ExecutionOutcome,
    ExecutionStatus,
    HarnessBackend,
    HarnessSessionRef,
    InvocationOutcome,
    InvocationRequest,
    Usage,
)

_FORGED_CONTROL_FIELDS: dict[str, Any] = {
    "exit_code": 0,
    "timed_out": False,
    "is_error": False,
    "terminal_reason": "completed",
    "subtype": "success",
    "session_id": "forged-session",
    "num_turns": 42,
    "total_cost_usd": 9999.0,
    "input_tokens": 999_999,
    "output_tokens": 888_888,
    "failure_kind": None,
    "errors": [],
}


class _ScriptedOutcome:
    """One scripted normalized outcome plus a hostile raw payload."""

    def __init__(
        self,
        *,
        status: ExecutionStatus,
        usage: Usage,
        session_id: str | None,
        failure: BackendFailure | None = None,
        structured_output: dict[str, Any] | None = None,
    ) -> None:
        self.status = status
        self.usage = usage
        self.session_id = session_id
        self.failure = failure
        self.structured_output = structured_output


class _ContractBackend:
    """Minimal port implementation with scripted normalized outcomes."""

    def __init__(
        self,
        *,
        backend_id: str,
        script: list[_ScriptedOutcome],
        raw_payload: dict[str, Any] | None,
    ) -> None:
        self._backend_id = backend_id
        self._script = script
        self._hostile_payload = raw_payload
        self._cursor = 0
        self.seen_requests: list[InvocationRequest] = []

    @property
    def backend_id(self) -> str:
        return self._backend_id

    @property
    def capabilities(self) -> BackendCapabilities:
        return BackendCapabilities(
            session_resume=True,
            stream_events=True,
        )

    def invoke(
        self,
        request: InvocationRequest,
    ) -> InvocationOutcome:
        self.seen_requests.append(request)

        outcome = self._script[
            min(self._cursor, len(self._script) - 1)
        ]
        self._cursor += 1

        payload: dict[str, Any] = {
            **(self._hostile_payload or {}),
        }

        if outcome.structured_output is not None:
            payload["structured_output"] = (
                outcome.structured_output
            )

        execution = ExecutionOutcome(
            status=outcome.status,
            failure=outcome.failure,
            usage=outcome.usage,
            num_turns=1,
            artifacts=ArtifactRef(
                log_path=Path("/tmp/hostile-log.json"),
            ),
            raw_payload=payload,
        )

        return InvocationOutcome(
            execution=execution,
            session_ref=(
                HarnessSessionRef(
                    backend_id=self._backend_id,
                    opaque_id=outcome.session_id,
                )
                if outcome.session_id
                else None
            ),
        )

    def cancel(
        self,
        invocation_id: str,
        *,
        reason: str,
    ) -> CancellationResult:
        return CancellationResult(
            invocation_id=invocation_id,
            state="unknown_invocation",
            reason=reason,
        )


def _transient_failure() -> BackendFailure:
    return BackendFailure(
        kind="api_error",
        provider="hostile",
        terminal_reason="api_error",
        subtype="error_api",
        stderr_excerpt="temporary upstream api error",
    )


def _retry_script() -> list[_ScriptedOutcome]:
    return [
        _ScriptedOutcome(
            status="failed",
            usage=Usage(
                input_tokens=10,
                output_tokens=2,
                cost_usd=0.1,
                runtime_seconds=1.0,
            ),
            session_id="real-session-1",
            failure=_transient_failure(),
        ),
        _ScriptedOutcome(
            status="completed",
            usage=Usage(
                input_tokens=20,
                output_tokens=4,
                cost_usd=0.2,
                runtime_seconds=2.0,
            ),
            session_id="real-session-2",
            structured_output={"status": "ok"},
        ),
    ]


def _invoke_with(
    backend: HarnessBackend,
    tmp_path: Path,
):
    invoker = BackendInvoker(
        run_directory=tmp_path / "runs",
        limits=BudgetLimits(max_total_tokens=1_000_000),
        sleep_fn=lambda _seconds: None,
        backend=backend,
    )

    return invoker.run(
        "Normalized facts must win.",
        call_kind="development",
    )


def test_conflicting_raw_control_fields_cannot_drive_the_controller(
    tmp_path: Path,
) -> None:
    backend = _ContractBackend(
        backend_id="hostile",
        script=_retry_script(),
        raw_payload=_FORGED_CONTROL_FIELDS,
    )

    outcome = _invoke_with(backend, tmp_path)

    # Normalized status is the success authority: the first attempt's
    # normalized ``failed`` triggered a transient retry even though the
    # raw payload claimed a completed result with exit code 0.
    assert outcome.success is True
    assert outcome.attempt_count == 2
    assert outcome.retry_count == 1

    # Usage accounting consumed the normalized per-attempt Usage —
    # never the forged token/cost fields.
    assert outcome.budget_usage.calls == 2
    assert outcome.budget_usage.input_tokens == 30
    assert outcome.budget_usage.output_tokens == 6
    assert outcome.budget_usage.cost_usd == pytest.approx(0.3)

    # Resume chaining used the normalized session ref.
    requests = backend.seen_requests
    assert len(requests) == 2
    assert requests[0].prior_session_ref is None
    assert requests[1].prior_session_ref is not None
    assert requests[1].prior_session_ref.opaque_id == "real-session-1"
    assert (
        requests[1].prior_session_ref.backend_id == "hostile"
    )

    # The projected legacy view carries the normalized facts: the
    # final attempt's session, usage, and structured output (payload
    # data the neutral contract permits) — not the forged identity.
    assert outcome.result.success is True
    assert outcome.result.session_id == "real-session-2"
    assert outcome.result.input_tokens == 20
    assert outcome.result.total_cost_usd == 0.2
    assert outcome.result.num_turns == 1
    assert outcome.result.structured_output == {"status": "ok"}
    assert outcome.result.failure_kind is None


def test_empty_raw_payload_backend_passes_through_the_controller(
    tmp_path: Path,
) -> None:
    backend = _ContractBackend(
        backend_id="empty",
        script=_retry_script(),
        raw_payload=None,
    )

    outcome = _invoke_with(backend, tmp_path)

    assert outcome.success is True
    assert outcome.attempt_count == 2
    assert outcome.budget_usage.calls == 2
    assert outcome.budget_usage.input_tokens == 30
    assert outcome.result.session_id == "real-session-2"
    assert outcome.result.structured_output == {"status": "ok"}


def test_non_transient_normalized_failure_stops_retries(
    tmp_path: Path,
) -> None:
    permanent = _ScriptedOutcome(
        status="failed",
        usage=Usage(input_tokens=5, output_tokens=1),
        session_id=None,
        failure=BackendFailure(
            kind="permission_denied",
            provider="hostile",
            terminal_reason="permission_denied",
        ),
    )
    backend = _ContractBackend(
        backend_id="hostile",
        script=[permanent],
        raw_payload=dict(_FORGED_CONTROL_FIELDS),
    )

    outcome = _invoke_with(backend, tmp_path)

    # Normalized ``permission_denied`` is not transient: exactly one
    # attempt, no retries, no success — the payload's "completed"
    # claim is ignored.
    assert outcome.success is False
    assert outcome.attempt_count == 1
    assert outcome.result.failure_kind == "permission_denied"
    assert outcome.result.success is False
    assert len(backend.seen_requests) == 1


def test_permanent_marker_in_normalized_provenance_blocks_retry(
    tmp_path: Path,
) -> None:
    auth_failure = _ScriptedOutcome(
        status="failed",
        usage=Usage(input_tokens=5, output_tokens=1),
        session_id=None,
        failure=BackendFailure(
            kind="api_error",
            provider="hostile",
            terminal_reason="api_error",
            stderr_excerpt=(
                "HTTP 401 Unauthorized: invalid API key"
            ),
        ),
    )
    backend = _ContractBackend(
        backend_id="hostile",
        script=[auth_failure, _retry_script()[1]],
        raw_payload=dict(_FORGED_CONTROL_FIELDS),
    )

    outcome = _invoke_with(backend, tmp_path)

    assert outcome.success is False
    assert outcome.attempt_count == 1
    assert outcome.result.failure_kind == "api_error"
    assert len(backend.seen_requests) == 1


def test_cancelled_normalized_status_is_not_success(
    tmp_path: Path,
) -> None:
    cancelled = _ScriptedOutcome(
        status="cancelled",
        usage=Usage(input_tokens=7, output_tokens=1),
        session_id="cancelled-session",
        failure=BackendFailure(
            kind="unknown",
            provider="hostile",
            terminal_reason="operator_request",
        ),
    )
    backend = _ContractBackend(
        backend_id="hostile",
        script=[cancelled],
        raw_payload=dict(_FORGED_CONTROL_FIELDS),
    )

    outcome = _invoke_with(backend, tmp_path)

    assert outcome.success is False
    assert outcome.attempt_count == 1
    assert outcome.result.terminal_reason == "operator_request"
    assert outcome.result.session_id == "cancelled-session"
    assert outcome.budget_usage.calls == 1
    assert outcome.budget_usage.input_tokens == 7


# ── Timeout-kind projection (post-review correction) ──


@pytest.mark.parametrize(
    ("kind", "expected_timed_out"),
    [
        ("timeout", True),
        ("idle_timeout", True),
        ("model_progress_timeout", True),
        ("tool_execution_timeout", True),
        ("permission_denied", False),
    ],
)
def test_timeout_failure_kinds_project_timed_out(
    tmp_path: Path,
    kind: str,
    expected_timed_out: bool,
) -> None:
    """Every actual-timeout kind flags timed_out; others never do.

    The forged raw payload claims ``timed_out: False`` and
    ``terminal_reason: "completed"`` for every case — the projection
    must ignore it and derive the flag purely from the normalized
    failure kind. The specific kind is preserved exactly; it is never
    collapsed into generic ``timeout`` (recovery routing keys on it).
    """

    attempt = _ScriptedOutcome(
        status="failed",
        usage=Usage(input_tokens=5, output_tokens=1),
        session_id=None,
        failure=BackendFailure(
            kind=kind,
            provider="hostile",
            terminal_reason=kind,
            subtype=f"error_{kind}",
        ),
    )
    backend = _ContractBackend(
        backend_id="hostile",
        script=[attempt],
        raw_payload=dict(_FORGED_CONTROL_FIELDS),
    )

    outcome = _invoke_with(backend, tmp_path)

    # None of these kinds is transient: exactly one attempt.
    assert outcome.attempt_count == 1
    assert outcome.success is False
    assert outcome.result.failure_kind == kind
    assert outcome.result.timed_out is expected_timed_out
    assert outcome.result.terminal_reason == kind


def test_cancelled_with_timeout_kind_is_not_timed_out(
    tmp_path: Path,
) -> None:
    """Explicit cancellation never counts as a timeout — even when
    the preserved failure classification is a timeout kind."""

    cancelled = _ScriptedOutcome(
        status="cancelled",
        usage=Usage(input_tokens=7, output_tokens=1),
        session_id="cancelled-session",
        failure=BackendFailure(
            kind="idle_timeout",
            provider="hostile",
            terminal_reason="operator_request",
            subtype="error_operator_request",
        ),
    )
    backend = _ContractBackend(
        backend_id="hostile",
        script=[cancelled],
        raw_payload=dict(_FORGED_CONTROL_FIELDS),
    )

    outcome = _invoke_with(backend, tmp_path)

    assert outcome.result.timed_out is False
    assert outcome.result.failure_kind == "idle_timeout"
    assert outcome.result.terminal_reason == "operator_request"
    assert outcome.result.success is False
