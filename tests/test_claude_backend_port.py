"""Port-level contract smoke for ``ClaudeBackend`` (Stage A2).

Drives the adapter through the neutral ``HarnessBackend`` port on fake
Claude scripts: fresh and continuing invokes, normalized incremental
events, failure provenance, per-attempt ``attempt_ordinal`` threading
through the Controller-side invoker, pre-invocation capability
refusal, and invocation-scoped idempotent cancellation.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

import pytest

from long_agent_orchestrator.backend_invoker import BackendInvoker
from long_agent_orchestrator.backends.claude.backend import ClaudeBackend
from long_agent_orchestrator.backends.registry import (
    DEFAULT_BACKEND_ID,
    resolve_backend,
)
from long_agent_orchestrator.budget import BudgetLimits
from long_agent_orchestrator.harness_backend import (
    ApiRetry,
    BackendCapabilities,
    BackendEvent,
    HarnessBackend,
    HarnessSessionRef,
    InvocationRequest,
    ModelActivity,
    ToolPhase,
    UnsupportedCapability,
    UsageSnapshot,
)


def _write_script(
    path: Path,
    body: str,
) -> Path:
    path.write_text(
        f"#!/usr/bin/env bash\n{body}",
        encoding="utf-8",
    )
    path.chmod(0o755)
    return path


def _success_script(tmp_path: Path) -> Path:
    return _write_script(
        tmp_path / "fake-claude.sh",
        """cat <<'JSON'
{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "port-session",
  "num_turns": 2,
  "total_cost_usd": 0.3,
  "usage": {"input_tokens": 40, "output_tokens": 8},
  "structured_output": {"status": "ok"},
  "result": "port-done"
}
JSON
""",
    )


def _stream_script(
    tmp_path: Path,
    events: list[dict[str, Any]],
) -> Path:
    ndjson = tmp_path / "stream.ndjson"
    ndjson.write_text(
        "\n".join(json.dumps(event) for event in events) + "\n",
        encoding="utf-8",
    )
    return _write_script(
        tmp_path / "fake-claude-stream.sh",
        f"cat '{ndjson}'\n",
    )


def _backend(
    tmp_path: Path,
    executable: Path,
) -> ClaudeBackend:
    return ClaudeBackend(
        working_directory=tmp_path,
        run_directory=tmp_path / "runs",
        executable=str(executable),
        timeout_seconds=10,
    )


def _request(
    prompt: str = "port prompt",
    **overrides: Any,
) -> InvocationRequest:
    values: dict[str, Any] = {
        "invocation_id": "port-invocation-1",
        "prompt": prompt,
        "call_kind": "development",
        "max_turns": 3,
    }
    values.update(overrides)
    return InvocationRequest(**values)


def test_registry_resolves_claude_backend(
    tmp_path: Path,
) -> None:
    executable = _success_script(tmp_path)

    backend = resolve_backend(
        DEFAULT_BACKEND_ID,
        working_directory=tmp_path,
        run_directory=tmp_path / "runs",
        executable=str(executable),
    )

    assert isinstance(backend, ClaudeBackend)
    assert backend.backend_id == "claude"

    capabilities = backend.capabilities

    assert capabilities.session_resume is True
    assert capabilities.structured_output is True
    assert capabilities.stream_events is True
    assert capabilities.environment_probe is True
    assert capabilities.safe_mode is True
    assert capabilities.tool_controls is True
    assert "effort" in capabilities.provider_options
    assert "max" in capabilities.effort_levels
    assert "default" in capabilities.permission_modes


def test_invoke_fresh_maps_outcome_and_artifacts(
    tmp_path: Path,
) -> None:
    executable = _success_script(tmp_path)
    backend = _backend(tmp_path, executable)

    outcome = backend.invoke(_request())

    assert outcome.execution.status == "completed"
    assert outcome.execution.failure is None
    assert outcome.session_ref == HarnessSessionRef(
        backend_id="claude",
        opaque_id="port-session",
    )
    assert outcome.execution.usage.input_tokens == 40
    assert outcome.execution.usage.output_tokens == 8
    assert outcome.execution.usage.cost_usd == 0.3
    assert outcome.execution.num_turns == 2

    artifacts = outcome.execution.artifacts
    assert artifacts is not None
    assert artifacts.log_path.exists()
    assert artifacts.events_path is None

    payload = outcome.execution.raw_payload
    assert payload["result"] == "port-done"
    assert payload["structured_output"] == {"status": "ok"}


def test_invoke_with_prior_ref_resumes_session(
    tmp_path: Path,
) -> None:
    captured = tmp_path / "args.json"
    executable = _write_script(
        tmp_path / "fake-claude.sh",
        f"""python3 - "$@" <<'PY'
import json
import sys
from pathlib import Path
Path({str(captured)!r}).write_text(
    json.dumps(sys.argv[1:]),
    encoding="utf-8",
)
print(json.dumps({{
    "is_error": False,
    "terminal_reason": "completed",
    "session_id": "resumed-session",
}}))
PY
""",
    )
    backend = _backend(tmp_path, executable)

    outcome = backend.invoke(
        _request(
            prior_session_ref=HarnessSessionRef(
                backend_id="claude",
                opaque_id="earlier-session",
            ),
        ),
    )

    assert outcome.execution.status == "completed"
    assert outcome.session_ref is not None
    assert outcome.session_ref.opaque_id == "resumed-session"

    arguments = json.loads(
        captured.read_text(encoding="utf-8")
    )

    assert "--resume" in arguments
    assert (
        arguments[arguments.index("--resume") + 1]
        == "earlier-session"
    )


def test_invoke_emits_normalized_events_in_order(
    tmp_path: Path,
) -> None:
    executable = _stream_script(
        tmp_path,
        [
            {
                "type": "system",
                "subtype": "status",
                "status": "requesting",
            },
            {
                "type": "stream_event",
                "event": {
                    "type": "message_start",
                    "message": {
                        "usage": {
                            "input_tokens": 120,
                            "cache_read_input_tokens": 30,
                        },
                    },
                },
            },
            {
                "type": "stream_event",
                "event": {
                    "type": "content_block_delta",
                    "delta": {"type": "text_delta", "text": "x"},
                },
            },
            {
                "type": "system",
                "subtype": "task_started",
                "tool_use_id": "toolu_1",
            },
            {
                "type": "system",
                "subtype": "api_retry",
            },
            {
                "type": "user",
                "message": {
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "toolu_1",
                        }
                    ]
                },
            },
            {
                "type": "result",
                "is_error": False,
                "terminal_reason": "completed",
                "session_id": "stream-session",
                "result": "done",
            },
        ],
    )
    backend = _backend(tmp_path, executable)

    observed: list[BackendEvent] = []
    outcome = backend.invoke(
        _request(event_observers=(observed.append,)),
    )

    assert outcome.execution.status == "completed"

    assert observed == [
        ModelActivity(activity="requesting"),
        ModelActivity(activity="message_started"),
        UsageSnapshot(
            input_tokens=120,
            cache_read_input_tokens=30,
        ),
        ModelActivity(activity="content_delta"),
        ToolPhase(phase="started", tool_use_id="toolu_1"),
        ApiRetry(),
        ToolPhase(phase="result", tool_use_id="toolu_1"),
    ]

    artifacts = outcome.execution.artifacts
    assert artifacts is not None
    assert artifacts.events_path is not None
    assert artifacts.events_path.exists()


def test_invoke_normalizes_rate_limit_failure_provenance(
    tmp_path: Path,
) -> None:
    executable = _write_script(
        tmp_path / "fake-claude.sh",
        """cat <<'JSON'
{
  "is_error": true,
  "terminal_reason": "api_error",
  "subtype": "error_api",
  "errors": ["modelarts.81101 request rate limited"]
}
JSON
exit 1
""",
    )
    backend = _backend(tmp_path, executable)

    outcome = backend.invoke(_request())

    assert outcome.execution.status == "failed"

    failure = outcome.execution.failure
    assert failure is not None
    assert failure.kind == "rate_limited"
    assert failure.provider == "claude"
    assert failure.provider_code == "modelarts.81101"
    assert failure.terminal_reason == "api_error"
    assert failure.subtype == "error_api"
    assert (
        failure.stderr_excerpt is not None
        and "modelarts.81101" in failure.stderr_excerpt
    )


def test_missing_capability_fails_closed_before_invocation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    marker = tmp_path / "claude-was-started"
    executable = _write_script(
        tmp_path / "fake-claude.sh",
        f"touch {marker}\n",
    )
    backend = _backend(tmp_path, executable)

    stripped = BackendCapabilities()
    assert stripped.structured_output is False
    monkeypatch.setattr(
        backend,
        "_capabilities",
        stripped,
    )

    with pytest.raises(UnsupportedCapability):
        backend.invoke(
            _request(
                structured_output_schema={"type": "object"},
            ),
        )

    assert not marker.exists()


def test_invoker_threads_stable_invocation_id_and_attempt_ordinals(
    tmp_path: Path,
) -> None:
    counter = tmp_path / "counter"
    captured = tmp_path / "attempts.jsonl"
    attempts = [
        {
            "is_error": True,
            "terminal_reason": "api_error",
            "subtype": "error_api",
            "errors": ["Temporary upstream failure"],
        },
        {
            "is_error": False,
            "terminal_reason": "completed",
            "session_id": "retry-session",
        },
    ]
    executable = _write_script(
        tmp_path / "fake-claude.sh",
        f"""python3 - "$@" <<'PY'
import json
import sys
from pathlib import Path

counter = Path({str(counter)!r})
captured = Path({str(captured)!r})
attempts = {attempts!r}

count = (
    int(counter.read_text(encoding="utf-8")) + 1
    if counter.exists()
    else 1
)
counter.write_text(str(count), encoding="utf-8")

with captured.open("a", encoding="utf-8") as handle:
    handle.write(json.dumps(sys.argv[1:]) + "\\n")

payload = attempts[min(count - 1, len(attempts) - 1)]
print(json.dumps(payload))
raise SystemExit(1 if payload.get("is_error", True) else 0)
PY
""",
    )

    requests: list[InvocationRequest] = []
    inner = _backend(tmp_path, executable)

    class RecordingBackend(HarnessBackend):
        """Delegates to the real adapter while recording requests."""

        @property
        def backend_id(self) -> str:
            return inner.backend_id

        @property
        def capabilities(self) -> BackendCapabilities:
            return inner.capabilities

        def invoke(
            self,
            request: InvocationRequest,
        ) -> Any:
            requests.append(request)
            return inner.invoke(request)

        def cancel(
            self,
            invocation_id: str,
            *,
            reason: str,
        ) -> Any:
            return inner.cancel(invocation_id, reason=reason)

    invoker = BackendInvoker(
        run_directory=tmp_path / "runs",
        limits=BudgetLimits(max_total_tokens=1_000_000),
        sleep_fn=lambda _seconds: None,
        backend=RecordingBackend(),
    )

    outcome = invoker.run(
        "Retry once on transient failure.",
        call_kind="development",
    )

    assert outcome.success is True
    assert outcome.attempt_count == 2

    assert [r.attempt_ordinal for r in requests] == [1, 2]
    assert len({r.invocation_id for r in requests}) == 1
    assert requests[1].prior_session_ref is None


def test_cancel_is_idempotent_and_scoped_to_active_invocation(
    tmp_path: Path,
) -> None:
    executable = _write_script(
        tmp_path / "fake-claude.sh",
        "sleep 30\n",
    )
    backend = _backend(tmp_path, executable)

    unknown = backend.cancel(
        "missing-invocation",
        reason="operator_request",
    )
    assert unknown.state == "unknown_invocation"

    outcome_holder: dict[str, Any] = {}

    # Deterministic synchronization: cancel only after the process
    # has actually started, never relying on thread scheduling.
    started = threading.Event()

    def _run_invoke() -> None:
        outcome_holder["outcome"] = backend.invoke(
            _request(
                invocation_id="cancel-target",
                process_monitor_interval_seconds=0.05,
                process_started_callback=(
                    lambda _pid: started.set()
                ),
            ),
        )

    thread = threading.Thread(target=_run_invoke)
    thread.start()

    assert started.wait(timeout=10)

    first = backend.cancel(
        "cancel-target",
        reason="operator_request",
    )
    assert first.state == "terminated"
    assert first.reason == "operator_request"

    second = backend.cancel(
        "cancel-target",
        reason="second_request",
    )
    assert second.state == "terminated"
    assert second.reason == "operator_request"

    thread.join(timeout=15)
    assert not thread.is_alive()

    # Explicit port cancellation owns the terminal status: the
    # normalized outcome is ``cancelled``, never ``failed``.
    outcome = outcome_holder["outcome"]
    assert outcome.execution.status == "cancelled"

    failure = outcome.execution.failure
    assert failure is not None
    assert failure.terminal_reason == "operator_request"
    assert failure.subtype == "error_operator_request"

    after = backend.cancel(
        "cancel-target",
        reason="late_request",
    )
    assert after.state == "already_terminal"
    assert after.reason == "late_request"


def test_cancel_flushed_result_keeps_session_metadata(
    tmp_path: Path,
) -> None:
    flushed = json.dumps(
        {
            "is_error": False,
            "terminal_reason": "completed",
            "session_id": "flushed-session",
            "num_turns": 4,
            "usage": {
                "input_tokens": 15,
                "output_tokens": 5,
            },
        }
    )
    payload = tmp_path / "flushed-payload.json"
    payload.write_text(flushed, encoding="utf-8")
    script = tmp_path / "flushing-claude.sh"
    script.write_text(
        "#!/usr/bin/env bash\n"
        f"trap 'cat {payload}; exit 0' TERM\n"
        "sleep 30\n",
        encoding="utf-8",
    )
    script.chmod(0o755)

    backend = ClaudeBackend(
        working_directory=tmp_path,
        run_directory=tmp_path / "runs",
        executable=str(script),
        timeout_seconds=10,
    )

    outcome_holder: dict[str, Any] = {}

    started = threading.Event()

    def _run_invoke() -> None:
        outcome_holder["outcome"] = backend.invoke(
            _request(
                invocation_id="flush-target",
                process_monitor_interval_seconds=0.05,
                process_started_callback=(
                    lambda _pid: started.set()
                ),
            ),
        )

    thread = threading.Thread(target=_run_invoke)
    thread.start()

    assert started.wait(timeout=10)

    result = backend.cancel(
        "flush-target",
        reason="context_rotation",
    )
    assert result.state == "terminated"

    thread.join(timeout=15)
    assert not thread.is_alive()

    outcome = outcome_holder["outcome"]

    # ``cancelled`` owns the terminal status; the SIGTERM-drained
    # final result's session and usage metadata survive.
    assert outcome.execution.status == "cancelled"
    assert outcome.session_ref is not None
    assert outcome.session_ref.opaque_id == "flushed-session"
    assert outcome.execution.usage.input_tokens == 15

    failure = outcome.execution.failure
    assert failure is not None
    assert failure.terminal_reason == "context_rotation"
