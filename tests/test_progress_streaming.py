"""Progress Monitor V1: real-time stream-json parsing + regression tests.

Covers task section A (stream parsing produces the same normalized
``ClaudeRunResult`` semantics and preserves API failure precedence) and section
G (the synthetic Run-2 false-idle regression).
"""

from __future__ import annotations

import json
from pathlib import Path

from long_agent_orchestrator.backends.claude.logged_claude_runner import (
    LoggedClaudeRunner,
)
from long_agent_orchestrator.backends.claude.process import ClaudeRunner
from long_agent_orchestrator.progress_monitor import RuntimeProgressState

MODEL_TIMEOUT = 1800.0
TOOL_TIMEOUT = 3600.0


def _write_stream_script(
    tmp_path: Path,
    events: list[dict],
    *,
    exit_code: int = 0,
) -> Path:
    ndjson = tmp_path / "stream.ndjson"
    ndjson.write_text(
        "\n".join(json.dumps(event) for event in events) + "\n",
        encoding="utf-8",
    )
    script = tmp_path / "fake-claude.sh"
    script.write_text(
        f"#!/usr/bin/env bash\ncat '{ndjson}'\nexit {exit_code}\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


def _result_event(**overrides: object) -> dict:
    event: dict = {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "session_id": "stream-session",
        "num_turns": 3,
        "total_cost_usd": 0.5,
        "usage": {
            "input_tokens": 100,
            "output_tokens": 50,
            "cache_read_input_tokens": 7,
            "cache_creation_input_tokens": 3,
        },
        "result": "done",
    }
    event.update(overrides)
    return event


# ══════════════════════════════════════════════════════════════════
# A. Stream parsing → normalized ClaudeRunResult
# ══════════════════════════════════════════════════════════════════


def test_successful_stream_normalizes_final_result(tmp_path: Path) -> None:
    script = _write_stream_script(
        tmp_path,
        [
            {"type": "system", "subtype": "status", "status": "requesting"},
            {"type": "stream_event", "event": {"type": "message_start"}},
            {
                "type": "stream_event",
                "event": {
                    "type": "content_block_delta",
                    "delta": {"type": "thinking_delta", "thinking": "x"},
                },
            },
            _result_event(),
        ],
    )

    runner = ClaudeRunner(
        working_directory=tmp_path,
        executable=str(script),
        timeout_seconds=10,
    )

    seen: list[dict] = []
    events_path = tmp_path / "run.events.ndjson"
    result = runner.run(
        "stream prompt",
        stream_events=True,
        stream_event_callback=seen.append,
        event_log_path=events_path,
    )

    assert result.success is True
    assert result.failure_kind is None
    assert result.terminal_reason == "completed"
    assert result.session_id == "stream-session"
    assert result.num_turns == 3
    assert result.input_tokens == 100
    assert result.output_tokens == 50
    assert result.cache_read_input_tokens == 7
    assert result.cache_creation_input_tokens == 3
    assert result.total_cost_usd == 0.5
    assert result.result == "done"

    # Non-result events were observed; the result event itself is not progress.
    assert [event.get("type") for event in seen] == [
        "system",
        "stream_event",
        "stream_event",
    ]

    # Raw NDJSON evidence is retained for post-hoc watchdog diagnosis.
    assert events_path.exists()
    raw_lines = events_path.read_text(encoding="utf-8").splitlines()
    assert len(raw_lines) == 4
    assert json.loads(raw_lines[-1])["type"] == "result"


def test_stream_final_api_error_rate_limit_beats_denials(tmp_path: Path) -> None:
    script = _write_stream_script(
        tmp_path,
        [
            _result_event(
                subtype="error_during_execution",
                is_error=True,
                errors=["Too many requests."],
                permission_denials=[{"tool_name": "Bash"}],
                result="Request failed",
            ),
        ],
        exit_code=1,
    )

    runner = ClaudeRunner(
        working_directory=tmp_path,
        executable=str(script),
        timeout_seconds=10,
    )
    result = runner.run("prompt", stream_events=True)

    assert result.success is False
    # Terminal API failure keeps precedence over incidental denial history.
    assert result.failure_kind == "rate_limited"


def test_stream_final_generic_api_error_beats_denials(tmp_path: Path) -> None:
    script = _write_stream_script(
        tmp_path,
        [
            _result_event(
                subtype="error_during_execution",
                is_error=True,
                errors=["Internal server error"],
                permission_denials=[{"tool_name": "Bash"}],
                result="Request failed",
            ),
        ],
        exit_code=1,
    )

    runner = ClaudeRunner(
        working_directory=tmp_path,
        executable=str(script),
        timeout_seconds=10,
    )
    result = runner.run("prompt", stream_events=True)

    assert result.success is False
    assert result.failure_kind == "api_error"


def test_stream_max_turns_result_is_classified(tmp_path: Path) -> None:
    script = _write_stream_script(
        tmp_path,
        [
            _result_event(
                subtype="error_max_turns",
                is_error=True,
                result="Reached max turns",
            ),
        ],
    )

    runner = ClaudeRunner(
        working_directory=tmp_path,
        executable=str(script),
        timeout_seconds=10,
    )
    result = runner.run("prompt", stream_events=True)

    assert result.failure_kind == "max_turns"


def test_logged_runner_pairs_json_and_events_logs(tmp_path: Path) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    run_directory = tmp_path / "logs"

    script = _write_stream_script(
        tmp_path,
        [
            {"type": "system", "subtype": "status", "status": "requesting"},
            _result_event(),
        ],
    )

    runner = LoggedClaudeRunner(
        working_directory=tmp_path,
        run_directory=run_directory,
        executable=str(script),
        timeout_seconds=10,
    )
    result, log_path = runner.run("prompt", stream_events=True)

    assert result.success is True
    assert log_path.suffix == ".json"

    events_path = log_path.with_name(
        log_path.stem + ".events.ndjson"
    )
    assert events_path.exists()
    assert json.loads(
        events_path.read_text(encoding="utf-8").splitlines()[-1]
    )["type"] == "result"


# ══════════════════════════════════════════════════════════════════
# G. Regression: synthetic equivalent of the real Run-2 false-idle kill
# ══════════════════════════════════════════════════════════════════


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def test_run2_shape_no_timeout_while_stream_progress_continues() -> None:
    """An active 77-turn invocation must not be killed as idle.

    The real Run-2 invocation ran ~77 turns for well over 1800 seconds while
    request metrics were unavailable and the repository was not continuously
    modified; the old repository-mtime watchdog killed it at ~1801s.  With
    real-time trusted stream progress the same shape must never time out.
    """

    clock = _Clock()
    progress = RuntimeProgressState(
        utc_now_iso=lambda: "1970-01-01T00:00:00Z",
        clock=clock,
    )
    progress.mark_invocation_started()

    turns = 77
    for turn in range(turns):
        progress.observe_stream_event(
            {"type": "system", "subtype": "status", "status": "requesting"}
        )
        progress.observe_stream_event(
            {"type": "stream_event", "event": {"type": "message_start"}}
        )
        for _ in range(3):
            clock.advance(5)
            progress.observe_stream_event(
                {
                    "type": "stream_event",
                    "event": {
                        "type": "content_block_delta",
                        "delta": {"type": "thinking_delta", "thinking": "…"},
                    },
                }
            )

        tool_id = f"toolu_{turn}"
        progress.observe_stream_event(
            {
                "type": "stream_event",
                "event": {
                    "type": "content_block_start",
                    "content_block": {
                        "type": "tool_use",
                        "id": tool_id,
                        "name": "Bash",
                    },
                },
            }
        )
        progress.observe_stream_event(
            {"type": "system", "subtype": "task_started", "tool_use_id": tool_id}
        )
        clock.advance(15)
        progress.observe_stream_event(
            {
                "type": "user",
                "message": {
                    "content": [
                        {"type": "tool_result", "tool_use_id": tool_id}
                    ]
                },
            }
        )

        assert (
            progress.evaluate_timeouts(
                model_progress_timeout_seconds=MODEL_TIMEOUT,
                tool_execution_timeout_seconds=TOOL_TIMEOUT,
            )
            is None
        )

    # The invocation logically outlived the old 1800s idle window.
    assert clock.now > 1800
    # Dozens of turns produced substantial stream/progress activity.
    assert progress.stream_event_sequence > turns * 5
    assert progress.progress_sequence > turns * 5


def test_run2_shape_silence_after_progress_still_times_out() -> None:
    """Progress keeps the call alive, but genuine silence still terminates it."""

    clock = _Clock()
    progress = RuntimeProgressState(
        utc_now_iso=lambda: "1970-01-01T00:00:00Z",
        clock=clock,
    )
    progress.mark_invocation_started()

    for _ in range(3):
        clock.advance(500)
        progress.observe_stream_event(
            {
                "type": "stream_event",
                "event": {
                    "type": "content_block_delta",
                    "delta": {"type": "text_delta", "text": "…"},
                },
            }
        )
        assert (
            progress.evaluate_timeouts(
                model_progress_timeout_seconds=MODEL_TIMEOUT,
                tool_execution_timeout_seconds=TOOL_TIMEOUT,
            )
            is None
        )

    # Now the model goes silent for longer than the model progress budget.
    clock.advance(MODEL_TIMEOUT + 60)
    assert (
        progress.evaluate_timeouts(
            model_progress_timeout_seconds=MODEL_TIMEOUT,
            tool_execution_timeout_seconds=TOOL_TIMEOUT,
        )
        == "model_progress_timeout"
    )
