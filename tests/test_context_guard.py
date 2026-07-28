import json
from pathlib import Path

import pytest

from long_agent_orchestrator.context_guard import (
    ContextGuardConfig,
    ContextMetricsMonitor,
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
