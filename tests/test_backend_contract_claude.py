"""Shared Backend contract suite — ``ClaudeBackend`` side (Stage A4).

Drives the real adapter through the identical assertion set in
``tests/backends/contract_common.py`` using a deterministic
sequencing fake-claude and the frozen NDJSON corpus fixtures under
``tests/fixtures/backends/`` (including the Delta Run 2
terminal-rate-limit-beats-incidental-denials precedence case).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from long_agent_orchestrator.backends.claude.backend import ClaudeBackend
from long_agent_orchestrator.harness_backend import (
    ApiRetry,
    HarnessSessionRef,
    InvocationRequest,
    ModelActivity,
    ToolPhase,
    UnsupportedCapability,
    Usage,
    UsageSnapshot,
)
from tests.backends.contract_common import (
    BackendContractCase,
    ContractScenario,
    InFlightScenario,
    assert_backend_contract,
)

_FIXTURES = Path(__file__).parent / "fixtures" / "backends"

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

_TRANSIENT_API_ERROR: dict[str, object] = {
    "is_error": True,
    "terminal_reason": "api_error",
    "subtype": "error_api",
    "num_turns": 0,
    "total_cost_usd": 0.1,
    "usage": {"input_tokens": 100, "output_tokens": 10},
    "errors": ["Temporary upstream API error"],
}

_SUCCESS_PAYLOAD: dict[str, object] = {
    "is_error": False,
    "terminal_reason": "completed",
    "subtype": "success",
    "session_id": "retry-recovered-session",
    "num_turns": 1,
    "total_cost_usd": 0.2,
    "usage": {"input_tokens": 200, "output_tokens": 20},
    "result": "recovered",
}

_CONTINUED_PAYLOAD = json.dumps(
    {
        "is_error": False,
        "terminal_reason": "completed",
        "subtype": "success",
        "session_id": "continued-session",
        "num_turns": 1,
        "total_cost_usd": 0.1,
        "usage": {"input_tokens": 50, "output_tokens": 5},
        "result": "continued",
    }
)

_DRAIN_PAYLOAD = json.dumps(
    {
        "is_error": False,
        "terminal_reason": "completed",
        "session_id": "drain-flushed-session",
        "num_turns": 4,
        "total_cost_usd": 0.4,
        "usage": {"input_tokens": 15, "output_tokens": 5},
    }
)


def _sequencing_script(tmp_path: Path) -> Path:
    """One fake claude serving the suite's scenario order.

    Invocations 1-4 replay the frozen fixtures (fresh success,
    continued success, Run 2 rate-limit precedence, stream
    interruption); 5-6 serve the transient/success retry pair; 7+
    hold in flight and flush the drain payload on SIGTERM.
    """

    counter = tmp_path / "sequence.counter"
    drain_payload = tmp_path / "drain-payload.json"
    drain_payload.write_text(_DRAIN_PAYLOAD, encoding="utf-8")

    script = tmp_path / "claude-contract-sequence.sh"
    script.write_text(
        f"""#!/usr/bin/env bash
COUNT_FILE={str(counter)!r}
if [ -f "$COUNT_FILE" ]; then
  COUNT=$(($(cat "$COUNT_FILE") + 1))
else
  COUNT=1
fi
echo "$COUNT" > "$COUNT_FILE"
case "$COUNT" in
  1) cat '{_FIXTURES / "stream_success.ndjson"}' ;;
  2) printf '%s\\n' '{_CONTINUED_PAYLOAD}' ;;
  3) cat '{_FIXTURES / "stream_rate_limit_modelarts.ndjson"}' ;;
  4) cat '{_FIXTURES / "stream_interrupted_no_result.ndjson"}' ;;
  5) printf '%s\\n' '{json.dumps(_TRANSIENT_API_ERROR)}'; exit 1 ;;
  6) printf '%s\\n' '{json.dumps(_SUCCESS_PAYLOAD)}' ;;
  *)
    trap 'cat {drain_payload}; exit 0' TERM
    sleep 30
    ;;
esac
""",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


def _backend(
    tmp_path: Path,
    executable: Path,
) -> ClaudeBackend:
    repository = tmp_path / "repository"
    repository.mkdir(exist_ok=True)

    return ClaudeBackend(
        working_directory=repository,
        run_directory=tmp_path / "runs",
        executable=str(executable),
        timeout_seconds=10,
    )


def _claude_contract_case(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> BackendContractCase:
    sequencing_backend = _backend(
        tmp_path,
        _sequencing_script(tmp_path),
    )

    # Stripped-capability backend: any execution leaves a marker.
    marker = tmp_path / "stripped-launched.marker"
    stripped_script = tmp_path / "claude-stripped.sh"
    stripped_script.write_text(
        f"#!/usr/bin/env bash\ntouch {marker}\n",
        encoding="utf-8",
    )
    stripped_script.chmod(0o755)

    stripped_backend = _backend(tmp_path, stripped_script)
    monkeypatch.setattr(
        stripped_backend,
        "_capabilities",
        stripped_backend.capabilities.model_copy(
            update={"structured_output": False},
        ),
    )

    return BackendContractCase(
        backend=sequencing_backend,
        provider="claude",
        run_directory=tmp_path / "runs",
        fresh=ContractScenario(
            name="claude:fresh",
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
            name="claude:continued",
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
            name="claude:rate-limit",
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
            expected_events=(
                ModelActivity(activity="requesting"),
                ApiRetry(),
            ),
        ),
        interruption=ContractScenario(
            name="claude:stream-interrupted",
            expected_status="failed",
            expected_failure_kind="invalid_json",
            expected_events=(
                ModelActivity(activity="requesting"),
                ModelActivity(activity="content_delta"),
            ),
        ),
        retry_transient=ContractScenario(
            name="claude:retry-transient",
            expected_status="failed",
            expected_failure_kind="api_error",
        ),
        retry_success=ContractScenario(
            name="claude:retry-success",
            expected_status="completed",
            expected_session_ref="retry-recovered-session",
        ),
        in_flight=InFlightScenario(
            invocation_id="claude-contract-cancel",
            cancel_reason="operator_request",
            flushed_usage=Usage(
                input_tokens=15,
                output_tokens=5,
                cost_usd=0.4,
            ),
            flushed_session_id="drain-flushed-session",
        ),
        stripped_backend=stripped_backend,
        backend_launched=marker.exists,
    )


def test_claude_backend_satisfies_shared_contract(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = _claude_contract_case(tmp_path, monkeypatch)
    assert_backend_contract(case)


def test_claude_continuation_passes_resume_argv(
    tmp_path: Path,
) -> None:
    """Adapter-specific: a prior ref becomes ``--resume <id>``."""

    captured = tmp_path / "args.json"
    payload = json.dumps(
        {
            "is_error": False,
            "terminal_reason": "completed",
            "session_id": "argv-resumed-session",
        }
    )
    script = tmp_path / "claude-resume-echo.sh"
    script.write_text(
        f"""#!/usr/bin/env bash
python3 - "$@" <<'PY'
import json
import sys
from pathlib import Path
Path({str(captured)!r}).write_text(
    json.dumps(sys.argv[1:]),
    encoding="utf-8",
)
print({payload!r})
PY
""",
        encoding="utf-8",
    )
    script.chmod(0o755)

    backend = _backend(tmp_path, script)

    outcome = backend.invoke(
        InvocationRequest(
            invocation_id="argv-check",
            prompt="resume argv check",
            call_kind="development",
            prior_session_ref=HarnessSessionRef(
                backend_id="claude",
                opaque_id="earlier-session",
            ),
        ),
    )

    assert outcome.execution.status == "completed"

    arguments = json.loads(
        captured.read_text(encoding="utf-8")
    )

    assert "--resume" in arguments
    assert (
        arguments[arguments.index("--resume") + 1]
        == "earlier-session"
    )


def test_run2_precedence_fixture_stays_rate_limited(
    tmp_path: Path,
) -> None:
    """Delta Run 2 shape: terminal rate limit beats denial history."""

    source = _FIXTURES / "stream_rate_limit_modelarts.ndjson"
    script = tmp_path / "claude-run2.sh"
    script.write_text(
        f"#!/usr/bin/env bash\ncat '{source}'\n",
        encoding="utf-8",
    )
    script.chmod(0o755)

    backend = _backend(tmp_path, script)

    outcome = backend.invoke(
        InvocationRequest(
            invocation_id="run2-precedence",
            prompt="run2 shape",
            call_kind="development",
            event_observers=(lambda _event: None,),
        ),
    )

    assert outcome.execution.status == "failed"
    failure = outcome.execution.failure
    assert failure is not None
    assert failure.kind == "rate_limited"
    assert failure.provider_code == "modelarts.81101"

    # The incidental Bash denial history is preserved as raw
    # provenance but never overrides the terminal cause.
    assert outcome.execution.raw_payload["raw_response"].get(
        "permission_denials"
    )


def test_api_retry_event_is_extracted_from_fixture(
    tmp_path: Path,
) -> None:
    """The rate-limit fixture's api_retry surfaces as a retry event."""

    source = _FIXTURES / "stream_rate_limit_modelarts.ndjson"
    script = tmp_path / "claude-retry-event.sh"
    script.write_text(
        f"#!/usr/bin/env bash\ncat '{source}'\n",
        encoding="utf-8",
    )
    script.chmod(0o755)

    backend = _backend(tmp_path, script)

    observed: list[object] = []
    outcome = backend.invoke(
        InvocationRequest(
            invocation_id="retry-event",
            prompt="retry event",
            call_kind="development",
            event_observers=(observed.append,),
        ),
    )

    assert outcome.execution.status == "failed"
    assert observed == [
        ModelActivity(activity="requesting"),
        ApiRetry(),
    ]


def test_stripped_capability_raises_pre_invocation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    marker = tmp_path / "capability-marker"
    script = tmp_path / "claude-capability.sh"
    script.write_text(
        f"#!/usr/bin/env bash\ntouch {marker}\n",
        encoding="utf-8",
    )
    script.chmod(0o755)

    backend = _backend(tmp_path, script)
    monkeypatch.setattr(
        backend,
        "_capabilities",
        backend.capabilities.model_copy(
            update={"structured_output": False},
        ),
    )

    with pytest.raises(UnsupportedCapability):
        backend.invoke(
            InvocationRequest(
                invocation_id="capability-refusal",
                prompt="must not launch",
                call_kind="development",
                structured_output_schema={"type": "object"},
            ),
        )

    assert not marker.exists()
