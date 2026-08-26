import json
from pathlib import Path

import pytest

from long_agent_orchestrator.context_guard import (
    ContextGuardConfig,
    ContextMetricsMonitor,
    UsageContextMonitor,
    extract_context_usage,
)


def _append_metric(
    path: Path,
    *,
    body: int,
    messages: int = 100,
    tools: int = 50,
    timestamp: str = "2026-07-27T00:00:00Z",
) -> None:
    payload = {
        "timestamp": timestamp,
        "model": "glm-5.2",
        "rawBodyBytes": body,
        "messages": {"totalBytes": messages, "count": 1},
        "tools": {"totalBytes": tools, "count": 2},
    }
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload) + "\n")


def test_config_rejects_inverted_thresholds() -> None:
    with pytest.raises(ValueError, match="warning_bytes"):
        ContextGuardConfig(
            enabled=True,
            metrics_file="/tmp/metrics.ndjson",
            warning_bytes=500,
            hard_limit_bytes=500,
        )


def test_monitor_ignores_historical_records_and_classifies_new_ones(
    tmp_path: Path,
) -> None:
    metrics = tmp_path / "request-metrics.ndjson"
    _append_metric(metrics, body=999_999)

    monitor = ContextMetricsMonitor(
        ContextGuardConfig(
            enabled=True,
            metrics_file=str(metrics),
            warning_bytes=400,
            hard_limit_bytes=500,
        )
    )

    assert monitor.poll() is None

    _append_metric(metrics, body=450, messages=300, tools=120)
    warning = monitor.poll()
    assert warning is not None
    assert warning.level == "warning"
    assert warning.raw_body_bytes == 450
    assert warning.messages_bytes == 300
    assert warning.tools_bytes == 120

    _append_metric(metrics, body=550)
    hard = monitor.poll()
    assert hard is not None
    assert hard.level == "hard_limit"


def test_monitor_waits_for_complete_json_line(tmp_path: Path) -> None:
    metrics = tmp_path / "request-metrics.ndjson"
    metrics.write_text("", encoding="utf-8")
    monitor = ContextMetricsMonitor(
        ContextGuardConfig(
            enabled=True,
            metrics_file=str(metrics),
            warning_bytes=400,
            hard_limit_bytes=500,
        )
    )

    with metrics.open("a", encoding="utf-8") as handle:
        handle.write('{"timestamp":"2026-07-27T00:00:00Z",')
    assert monitor.poll() is None

    with metrics.open("a", encoding="utf-8") as handle:
        handle.write('"rawBodyBytes":100}\n')
    observation = monitor.poll()
    assert observation is not None
    assert observation.level == "normal"
    assert observation.raw_body_bytes == 100


def test_monitor_recovers_after_file_rotation(tmp_path: Path) -> None:
    metrics = tmp_path / "request-metrics.ndjson"
    metrics.write_text("old-data\n", encoding="utf-8")
    monitor = ContextMetricsMonitor(
        ContextGuardConfig(
            enabled=True,
            metrics_file=str(metrics),
            warning_bytes=400,
            hard_limit_bytes=500,
        )
    )

    backup = tmp_path / "request-metrics.ndjson.1"
    metrics.replace(backup)
    metrics.write_text("", encoding="utf-8")
    _append_metric(metrics, body=550)

    observation = monitor.poll()
    assert observation is not None
    assert observation.level == "hard_limit"


def test_config_rejects_inverted_token_thresholds() -> None:
    with pytest.raises(ValueError, match="warning_tokens"):
        ContextGuardConfig(
            enabled=True,
            warning_tokens=500,
            hard_limit_tokens=500,
        )


def test_config_enabled_without_metrics_file_is_allowed() -> None:
    # The usage-based source needs no file; liveness never depends on it.
    config = ContextGuardConfig(enabled=True)
    assert config.metrics_file is None


def test_extract_usage_accepts_assistant_message() -> None:
    snapshot = extract_context_usage(
        {
            "type": "assistant",
            "message": {
                "usage": {
                    "input_tokens": 10,
                    "cache_read_input_tokens": 20,
                    "cache_creation_input_tokens": 30,
                    "output_tokens": 5,
                }
            },
        }
    )
    assert snapshot is not None
    assert snapshot.total_context_tokens == 60


def test_extract_usage_accepts_wrapped_and_flat_message_start() -> None:
    usage = {"input_tokens": 7, "cache_read_input_tokens": 1}
    wrapped = extract_context_usage(
        {"type": "stream_event", "event": {"type": "message_start", "message": {"usage": usage}}}
    )
    flat = extract_context_usage(
        {"type": "message_start", "message": {"usage": usage}}
    )
    assert wrapped is not None
    assert flat is not None
    assert wrapped.total_context_tokens == 8
    assert flat.total_context_tokens == 8


def test_extract_usage_rejects_cumulative_and_invalid_shapes() -> None:
    # ``result`` usage sums a whole run; it is not a context size.
    assert extract_context_usage({"type": "result", "usage": {"input_tokens": 5}}) is None
    assert extract_context_usage({"type": "assistant", "message": {"usage": {}}}) is None
    assert extract_context_usage({"type": "assistant"}) is None
    assert extract_context_usage({"type": "user"}) is None
    assert extract_context_usage(
        {"type": "assistant", "message": {"usage": {"input_tokens": "x"}}}
    ) is None
    assert extract_context_usage(
        {"type": "assistant", "message": {"usage": {"input_tokens": -1}}}
    ) is None
    assert extract_context_usage(None) is None


def _usage_config(
    *,
    warning: int = 100,
    hard: int = 200,
    enabled: bool = True,
) -> ContextGuardConfig:
    return ContextGuardConfig(
        enabled=enabled,
        warning_tokens=warning,
        hard_limit_tokens=hard,
    )


def _assistant_event(input_tokens: int) -> dict[str, object]:
    return {
        "type": "assistant",
        "message": {"usage": {"input_tokens": input_tokens}},
    }


def test_usage_monitor_classifies_levels_and_serves_once() -> None:
    monitor = UsageContextMonitor(
        _usage_config(),
        utc_now_iso=lambda: "2026-08-26T00:00:00Z",
    )

    assert monitor.poll() is None

    assert monitor.observe_usage(_assistant_event(50)) is not None
    observation = monitor.poll()
    assert observation is not None
    assert observation.level == "normal"
    assert observation.total_context_tokens == 50
    assert observation.input_tokens == 50
    assert observation.raw_body_bytes == 0
    assert observation.timestamp == "2026-08-26T00:00:00Z"

    # Served exactly once: no new observation, no repeat.
    assert monitor.poll() is None

    monitor.observe_usage(_assistant_event(150))
    warning = monitor.poll()
    assert warning is not None
    assert warning.level == "warning"

    monitor.observe_usage(_assistant_event(250))
    hard = monitor.poll()
    assert hard is not None
    assert hard.level == "hard_limit"
    assert monitor.latest is hard


def test_usage_monitor_disabled_returns_none() -> None:
    monitor = UsageContextMonitor(_usage_config(enabled=False))
    monitor.observe_usage(_assistant_event(50))
    assert monitor.poll() is None


def test_usage_monitor_ignores_unusable_events() -> None:
    monitor = UsageContextMonitor(_usage_config())
    assert monitor.observe_usage({"type": "result", "usage": {"input_tokens": 9}}) is None
    assert monitor.observe_usage({"type": "user"}) is None
    assert monitor.poll() is None


def test_context_limit_pauses_stage_for_fresh_finalizer() -> None:
    from long_agent_orchestrator.autonomous_state import AutonomousState
    from long_agent_orchestrator.budget import BudgetUsage
    from long_agent_orchestrator.stage_runner import (
        NO_MARKER_RESULT,
        update_state_after_stage,
    )

    state = AutonomousState(
        task_id="guard-state",
        repository_path="/tmp/repo",
        task_description="test",
        base_commit="abc123",
    )

    update_state_after_stage(
        state,
        stage_result=NO_MARKER_RESULT,
        session_id=None,
        is_new_session=True,
        budget_usage=BudgetUsage(),
        log_path=None,
        result_text="",
        failure_kind="context_limit",
        last_error="context too large",
    )

    assert state.status == "paused"
    assert state.last_stage_result == "context_limit"
    assert state.failure_kind is None
    assert state.stage_count == 0
    assert state.segment_count == 1
