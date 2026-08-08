"""Progress Monitor V1: classifier + actor-aware watchdog unit tests.

These tests drive a deterministic fake clock so 30/60-minute timeout policies
are verified without any real waiting.  They cover task sections B (classifier),
C (model watchdog) and D (tool actor behavior).
"""

from __future__ import annotations

from long_agent_orchestrator.progress_monitor import (
    RuntimeProgressState,
    classify_stream_event,
)

MODEL_TIMEOUT = 1800.0
TOOL_TIMEOUT = 3600.0


class FakeClock:
    def __init__(self, start: float = 0.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _make_progress(clock: FakeClock) -> RuntimeProgressState:
    def iso() -> str:
        return f"1970-01-01T00:00:{clock.now:09.3f}Z"

    return RuntimeProgressState(utc_now_iso=iso, clock=clock)


def _evaluate(progress: RuntimeProgressState) -> str | None:
    return progress.evaluate_timeouts(
        model_progress_timeout_seconds=MODEL_TIMEOUT,
        tool_execution_timeout_seconds=TOOL_TIMEOUT,
    )


# ── Stream event builders ──


def requesting() -> dict:
    return {"type": "system", "subtype": "status", "status": "requesting"}


def message_start() -> dict:
    return {"type": "stream_event", "event": {"type": "message_start"}}


def thinking_delta(text: str = "…") -> dict:
    return {
        "type": "stream_event",
        "event": {
            "type": "content_block_delta",
            "delta": {"type": "thinking_delta", "thinking": text},
        },
    }


def text_delta(text: str = "…") -> dict:
    return {
        "type": "stream_event",
        "event": {
            "type": "content_block_delta",
            "delta": {"type": "text_delta", "text": text},
        },
    }


def tool_use_start(tool_use_id: str = "toolu_1", name: str = "Bash") -> dict:
    return {
        "type": "stream_event",
        "event": {
            "type": "content_block_start",
            "content_block": {"type": "tool_use", "id": tool_use_id, "name": name},
        },
    }


def input_json_delta() -> dict:
    return {
        "type": "stream_event",
        "event": {
            "type": "content_block_delta",
            "delta": {"type": "input_json_delta", "partial_json": "{}"},
        },
    }


def task_started(tool_use_id: str = "toolu_1", tool_name: str = "Bash") -> dict:
    return {
        "type": "system",
        "subtype": "task_started",
        "tool_use_id": tool_use_id,
        "tool_name": tool_name,
    }


def task_completed(tool_use_id: str = "toolu_1") -> dict:
    return {
        "type": "system",
        "subtype": "task_notification",
        "tool_use_id": tool_use_id,
        "status": "completed",
    }


def tool_result(tool_use_id: str = "toolu_1") -> dict:
    return {
        "type": "user",
        "message": {
            "content": [
                {"type": "tool_result", "tool_use_id": tool_use_id, "content": "ok"}
            ]
        },
    }


def api_retry() -> dict:
    return {"type": "system", "subtype": "api_retry"}


# ══════════════════════════════════════════════════════════════════
# B. Progress classifier
# ══════════════════════════════════════════════════════════════════


def test_classifier_maps_each_allowlisted_signal() -> None:
    assert classify_stream_event(requesting()) == "MODEL_REQUESTING"
    assert classify_stream_event(message_start()) == "MODEL_MESSAGE_STARTED"
    assert classify_stream_event(thinking_delta()) == "MODEL_CONTENT_DELTA"
    assert classify_stream_event(text_delta()) == "MODEL_CONTENT_DELTA"
    assert classify_stream_event(tool_use_start()) == "TOOL_CALL_EMITTED"
    assert classify_stream_event(input_json_delta()) == "TOOL_INPUT_DELTA"
    assert classify_stream_event(task_started()) == "TOOL_STARTED"
    assert classify_stream_event(task_completed()) == "TOOL_COMPLETED"
    assert classify_stream_event(tool_result()) == "TOOL_RESULT"
    assert classify_stream_event(api_retry()) == "API_RETRY"


def test_each_allowlisted_signal_refreshes_progress() -> None:
    clock = FakeClock()
    progress = _make_progress(clock)

    events = [
        requesting(),
        message_start(),
        thinking_delta(),
        text_delta(),
        tool_use_start(),
        input_json_delta(),
        task_started(),
        task_completed(),
        tool_result(),
        api_retry(),
    ]

    for event in events:
        clock.advance(1)
        before = progress.progress_sequence
        observed = progress.observe_stream_event(event)
        assert observed is not None
        assert progress.progress_sequence == before + 1
        assert progress.last_progress_type == observed
        assert progress.last_progress_at is not None

    assert progress.progress_sequence == len(events)


def test_unknown_stream_event_does_not_refresh_progress() -> None:
    clock = FakeClock()
    progress = _make_progress(clock)
    progress.mark_invocation_started()
    baseline = progress.progress_sequence
    baseline_at = progress.last_progress_at

    unknown = {"type": "system", "subtype": "some_future_event", "foo": 1}
    clock.advance(5)
    observed = progress.observe_stream_event(unknown)

    assert observed is None
    assert progress.progress_sequence == baseline
    assert progress.last_progress_at == baseline_at
    # Stream sequence still advances (observability only); the invocation
    # anchor is not itself a stream event.
    assert progress.stream_event_sequence == 1


def test_repeated_identical_provider_metric_does_not_refresh() -> None:
    clock = FakeClock()
    progress = _make_progress(clock)
    progress.mark_invocation_started()

    assert progress.observe_request_sent("sig-1") is True
    sequence_after_first = progress.progress_sequence

    clock.advance(5)
    assert progress.observe_request_sent("sig-1") is False
    assert progress.progress_sequence == sequence_after_first

    # A genuinely new metric does refresh.
    assert progress.observe_request_sent("sig-2") is True
    assert progress.progress_sequence == sequence_after_first + 1

    # No signature (unavailable metric) never refreshes.
    assert progress.observe_request_sent(None) is False


def test_stream_event_sequence_independent_of_progress_sequence() -> None:
    clock = FakeClock()
    progress = _make_progress(clock)

    # 3 trusted events + 2 unknown events.
    progress.observe_stream_event(requesting())
    progress.observe_stream_event({"type": "mystery"})
    progress.observe_stream_event(text_delta())
    progress.observe_stream_event({"type": "another_mystery"})
    progress.observe_stream_event(message_start())

    assert progress.stream_event_sequence == 5
    assert progress.progress_sequence == 3


# ══════════════════════════════════════════════════════════════════
# C. Model watchdog
# ══════════════════════════════════════════════════════════════════


def test_thinking_delta_keeps_long_invocation_alive() -> None:
    clock = FakeClock()
    progress = _make_progress(clock)
    progress.mark_invocation_started()

    # Total elapsed > 30 minutes, but continuous trusted progress.
    for _ in range(4):
        clock.advance(1200)  # 20 minutes between deltas
        progress.observe_stream_event(thinking_delta())
        assert _evaluate(progress) is None

    assert clock.now > MODEL_TIMEOUT
    assert _evaluate(progress) is None


def test_text_delta_keeps_invocation_alive() -> None:
    clock = FakeClock()
    progress = _make_progress(clock)
    progress.mark_invocation_started()

    for _ in range(4):
        clock.advance(1200)
        progress.observe_stream_event(text_delta())
        assert _evaluate(progress) is None

    assert clock.now > MODEL_TIMEOUT
    assert _evaluate(progress) is None


def test_tool_call_generation_keeps_model_alive() -> None:
    clock = FakeClock()
    progress = _make_progress(clock)
    progress.mark_invocation_started()

    for _ in range(4):
        clock.advance(1200)
        progress.observe_stream_event(tool_use_start())
        progress.observe_stream_event(input_json_delta())
        assert _evaluate(progress) is None
        assert progress.active_actor == "MODEL"

    assert clock.now > MODEL_TIMEOUT


def test_api_retry_keeps_model_alive() -> None:
    clock = FakeClock()
    progress = _make_progress(clock)
    progress.mark_invocation_started()

    clock.advance(1700)
    progress.observe_stream_event(api_retry())
    clock.advance(1700)
    assert _evaluate(progress) is None


def test_genuine_model_silence_triggers_model_progress_timeout() -> None:
    clock = FakeClock()
    progress = _make_progress(clock)
    progress.mark_invocation_started()

    clock.advance(1860)  # 31 minutes of silence
    assert _evaluate(progress) == "model_progress_timeout"


def test_pid_alive_does_not_prevent_model_timeout() -> None:
    # The watchdog never receives or consults a PID; it is driven purely by
    # trusted forward progress. A live process with no progress still times out.
    clock = FakeClock()
    progress = _make_progress(clock)
    progress.mark_invocation_started()

    clock.advance(MODEL_TIMEOUT + 60)
    assert _evaluate(progress) == "model_progress_timeout"


# ══════════════════════════════════════════════════════════════════
# D. Tool actor behavior
# ══════════════════════════════════════════════════════════════════


def test_task_started_sets_tool_actor_and_phase() -> None:
    clock = FakeClock()
    progress = _make_progress(clock)
    progress.mark_invocation_started()

    progress.observe_stream_event(task_started("toolu_9", "Bash"))

    assert progress.active_actor == "TOOL"
    assert "toolu_9" in progress.active_tool_ids
    assert progress.active_tool_ids["toolu_9"] == "Bash"
    assert progress.tool_phase_started_at is not None


def test_tool_call_emission_is_not_tool_started() -> None:
    clock = FakeClock()
    progress = _make_progress(clock)
    progress.mark_invocation_started()

    # content_block_start(tool_use) proves call generation, not execution.
    progress.observe_stream_event(tool_use_start("toolu_9", "Bash"))

    assert progress.active_actor == "MODEL"
    assert "toolu_9" not in progress.active_tool_ids
    assert progress.tool_phase_started_at is None


def test_model_timeout_cannot_fire_while_tool_active() -> None:
    clock = FakeClock()
    progress = _make_progress(clock)
    progress.mark_invocation_started()

    progress.observe_stream_event(task_started())

    # Far beyond the model timeout, but inside the absolute tool budget.
    clock.advance(MODEL_TIMEOUT + 200)
    assert progress.active_actor == "TOOL"
    assert _evaluate(progress) is None


def test_tool_returning_within_budget_does_not_timeout() -> None:
    clock = FakeClock()
    progress = _make_progress(clock)
    progress.mark_invocation_started()

    progress.observe_stream_event(task_started())
    clock.advance(2400)  # 40 logical minutes
    assert _evaluate(progress) is None

    progress.observe_stream_event(tool_result())
    assert progress.active_actor == "MODEL"
    assert progress.active_tool_ids == {}
    assert progress.tool_phase_started_at is None


def test_tool_exceeding_budget_triggers_tool_execution_timeout() -> None:
    clock = FakeClock()
    progress = _make_progress(clock)
    progress.mark_invocation_started()

    progress.observe_stream_event(task_started())
    clock.advance(TOOL_TIMEOUT + 60)  # 61 logical minutes
    assert _evaluate(progress) == "tool_execution_timeout"


def test_repository_change_does_not_reset_tool_deadline() -> None:
    clock = FakeClock()
    progress = _make_progress(clock)
    progress.mark_invocation_started()

    progress.observe_stream_event(task_started())
    clock.advance(3000)  # 50 minutes into the tool phase
    progress.observe_repository_changed()  # trusted, but not a tool reset

    # If the repository change had reset the deadline, this would not fire until
    # 3000 + 3600. It fires at 3600 from tool-phase start instead.
    clock.advance(660)
    assert _evaluate(progress) == "tool_execution_timeout"


def test_tool_result_closes_lifecycle_and_model_resumes() -> None:
    clock = FakeClock()
    progress = _make_progress(clock)
    progress.mark_invocation_started()

    progress.observe_stream_event(task_started())
    assert progress.active_actor == "TOOL"

    progress.observe_stream_event(tool_result())
    assert progress.active_actor == "MODEL"

    progress.observe_stream_event(requesting())
    assert progress.active_actor == "MODEL"
    progress.observe_stream_event(message_start())
    assert progress.active_actor == "MODEL"


def test_parallel_tools_share_deterministic_phase_deadline() -> None:
    clock = FakeClock()
    progress = _make_progress(clock)
    progress.mark_invocation_started()

    progress.observe_stream_event(task_started("toolu_1", "Bash"))
    clock.advance(600)
    progress.observe_stream_event(task_started("toolu_2", "Edit"))

    assert progress.active_actor == "TOOL"
    assert set(progress.active_tool_ids) == {"toolu_1", "toolu_2"}

    # Closing one tool leaves the phase active while another is outstanding.
    progress.observe_stream_event(tool_result("toolu_1"))
    assert progress.active_actor == "TOOL"
    assert progress.tool_phase_started_at is not None

    # Phase deadline is anchored to the FIRST tool start (t=0), so 3660 total
    # logical minutes exceeds the shared budget even though toolu_2 started later.
    clock.advance(TOOL_TIMEOUT - 600 + 60)
    assert _evaluate(progress) == "tool_execution_timeout"


def test_invocation_finished_clears_actor() -> None:
    clock = FakeClock()
    progress = _make_progress(clock)
    progress.mark_invocation_started()
    progress.observe_stream_event(task_started())

    progress.mark_invocation_finished()

    assert progress.active_actor == "NONE"
    assert progress.active_tool_ids == {}
    assert _evaluate(progress) is None
