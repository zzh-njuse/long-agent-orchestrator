"""A1: LangGraph control-step transition history artifact tests."""

from __future__ import annotations

import json
from pathlib import Path

from long_agent_orchestrator.autonomous_state import AutonomousState
from long_agent_orchestrator.cli import (
    _print_autonomous_outcome,
)
from long_agent_orchestrator.graph_transition_history import (
    GRAPH_TRANSITION_HISTORY_FILENAME,
    GraphTransitionRecord,
    graph_transition_history_path,
    load_graph_transitions,
    record_graph_transition,
)


def _record(
    task_directory: Path,
    *,
    action: str = "run_development_stage",
    directive: str = "continue",
    stages: int = 1,
    status: str = "running",
    duration: float = 1.5,
    node_duration: float | None = None,
    at: str = "2026-08-26T00:00:00+00:00",
) -> None:
    record_graph_transition(
        task_directory,
        next_action=action,
        loop_directive=directive,
        stages_started=stages,
        status_after=status,
        duration_seconds=duration,
        node_duration_seconds=node_duration,
        utc_now_iso=lambda: at,
    )


def test_record_and_load_round_trip(tmp_path: Path) -> None:
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    _record(task_directory, stages=1, status="running")
    _record(
        task_directory,
        action="stop",
        directive="break",
        stages=2,
        status="paused",
        duration=0.25,
        node_duration=0.2,
        at="2026-08-26T00:01:00+00:00",
    )

    records = load_graph_transitions(task_directory)

    assert [record.sequence for record in records] == [1, 2]
    first, second = records

    assert first.next_action == "run_development_stage"
    assert first.loop_directive == "continue"
    assert first.stages_started == 1
    assert first.status_after == "running"
    assert first.duration_seconds == 1.5
    assert first.recorded_at == "2026-08-26T00:00:00+00:00"
    assert first.node_duration_seconds is None

    assert second.next_action == "stop"
    assert second.loop_directive == "break"
    assert second.status_after == "paused"
    assert second.duration_seconds == 0.25
    assert second.node_duration_seconds == 0.2


def test_load_missing_file_returns_empty(tmp_path: Path) -> None:
    assert load_graph_transitions(tmp_path / "missing") == []


def test_bounded_retention_trims_oldest(tmp_path: Path) -> None:
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    for index in range(5):
        record_graph_transition(
            task_directory,
            next_action="run_development_stage",
            loop_directive="continue",
            stages_started=index,
            status_after="running",
            duration_seconds=1.0,
            max_transitions=3,
            utc_now_iso=lambda: "2026-08-26T00:00:00+00:00",
        )

    records = load_graph_transitions(task_directory)

    assert [record.sequence for record in records] == [3, 4, 5]
    assert [record.stages_started for record in records] == [2, 3, 4]


def test_sequence_continues_from_last_persisted_record(
    tmp_path: Path,
) -> None:
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    _record(task_directory, stages=1)
    _record(task_directory, stages=2)

    # Simulate a fresh process: reload then record again.
    records = load_graph_transitions(task_directory)
    assert records[-1].sequence == 2

    _record(task_directory, stages=3)

    records = load_graph_transitions(task_directory)
    assert [record.sequence for record in records] == [1, 2, 3]


def test_load_skips_malformed_lines(tmp_path: Path) -> None:
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    _record(task_directory)

    path = graph_transition_history_path(task_directory)
    first_line = path.read_text(encoding="utf-8").strip()

    valid_line = json.dumps(
        {
            "sequence": 2,
            "recorded_at": "2026-08-26T00:01:00+00:00",
            "next_action": "stop",
            "loop_directive": "break",
            "stages_started": 1,
            "status_after": "paused",
            "duration_seconds": 0.5,
        }
    )

    path.write_text(
        "\n".join(
            [
                "not json at all",
                '{"sequence": 99}',
                json.dumps(
                    {
                        "sequence": True,
                        "recorded_at": "x",
                        "next_action": "stop",
                        "loop_directive": "break",
                        "stages_started": 0,
                        "status_after": "paused",
                        "duration_seconds": 0.1,
                    }
                ),
                json.dumps(
                    {
                        "sequence": 3,
                        "recorded_at": "x",
                        "next_action": "stop",
                        "loop_directive": "sideways",
                        "stages_started": 0,
                        "status_after": "paused",
                        "duration_seconds": 0.1,
                    }
                ),
                first_line,
                valid_line,
                "",
            ]
        ),
        encoding="utf-8",
    )

    records = load_graph_transitions(task_directory)

    assert [record.sequence for record in records] == [1, 2]


def test_record_is_fail_open_on_unwritable_path(
    tmp_path: Path,
) -> None:
    # A regular file where the task directory should be makes both the
    # read and the write paths raise OSError; recording must not raise.
    blocked = tmp_path / "blocked"
    blocked.write_text("not a directory", encoding="utf-8")

    record_graph_transition(
        blocked,
        next_action="stop",
        loop_directive="break",
        stages_started=0,
        status_after="paused",
        duration_seconds=0.1,
    )

    assert load_graph_transitions(blocked) == []


def test_record_rejects_nonpositive_bound(tmp_path: Path) -> None:
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    try:
        record_graph_transition(
            task_directory,
            next_action="stop",
            loop_directive="break",
            stages_started=0,
            status_after="paused",
            duration_seconds=0.1,
            max_transitions=0,
        )
    except ValueError:
        pass
    else:
        raise AssertionError("max_transitions=0 must raise")

    # The rejected record must not have been persisted.
    assert load_graph_transitions(task_directory) == []


def test_negative_duration_is_clamped(tmp_path: Path) -> None:
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    _record(task_directory, duration=-3.0, node_duration=-1.0)

    records = load_graph_transitions(task_directory)
    assert records[0].duration_seconds == 0.0
    assert records[0].node_duration_seconds == 0.0


def test_legacy_lines_without_node_duration_parses(
    tmp_path: Path,
) -> None:
    """A4 evolution: pre-A4 artifacts lack the key and stay readable."""

    task_directory = tmp_path / "task"
    task_directory.mkdir()

    graph_transition_history_path(task_directory).write_text(
        json.dumps(
            {
                "sequence": 1,
                "recorded_at": "2026-08-26T00:00:00+00:00",
                "next_action": "stop",
                "loop_directive": "break",
                "stages_started": 0,
                "status_after": "paused",
                "duration_seconds": 0.5,
            }
        )
        + "\n",
        encoding="utf-8",
    )

    records = load_graph_transitions(task_directory)

    assert [record.sequence for record in records] == [1]
    assert records[0].node_duration_seconds is None


def test_invalid_node_duration_rejects_line(
    tmp_path: Path,
) -> None:
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    graph_transition_history_path(task_directory).write_text(
        json.dumps(
            {
                "sequence": 1,
                "recorded_at": "2026-08-26T00:00:00+00:00",
                "next_action": "stop",
                "loop_directive": "break",
                "stages_started": 0,
                "status_after": "paused",
                "duration_seconds": 0.5,
                "node_duration_seconds": "fast",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    assert load_graph_transitions(task_directory) == []


def test_artifact_name_and_record_shape_are_stable() -> None:
    assert (
        GRAPH_TRANSITION_HISTORY_FILENAME
        == "graph-transition-history.ndjson"
    )

    record = GraphTransitionRecord(
        sequence=1,
        recorded_at="2026-08-26T00:00:00+00:00",
        next_action="stop",
        loop_directive="break",
        stages_started=0,
        status_after="paused",
        duration_seconds=0.0,
    )
    assert record.loop_directive == "break"


def _status_state(**updates: object) -> AutonomousState:
    return AutonomousState(
        task_id="transition-status",
        repository_path="/missing/repository",
        task_description="transition history status",
        base_commit="abc123",
        **updates,  # type: ignore[arg-type]
    )


def test_status_text_displays_recent_transitions(
    tmp_path: Path,
    capsys,
) -> None:
    _record(tmp_path, stages=1, status="running")
    _record(
        tmp_path,
        action="stop",
        directive="break",
        stages=1,
        status="paused",
    )

    _print_autonomous_outcome(
        _status_state(status="paused"),
        json_output=False,
        task_directory=tmp_path,
    )

    output = capsys.readouterr().out
    assert "Graph transitions:" in output
    assert "#1 run_development_stage -> continue" in output
    assert "#2 stop -> break" in output
    assert (
        "(status=paused, stages=1, step=1.50s, node=n/a)"
        in output
    )


def test_status_json_includes_transition_payload(
    tmp_path: Path,
    capsys,
) -> None:
    _record(tmp_path, stages=1, status="running")
    _record(
        tmp_path,
        action="stop",
        directive="break",
        stages=1,
        status="paused",
    )

    _print_autonomous_outcome(
        _status_state(status="paused"),
        json_output=True,
        task_directory=tmp_path,
    )

    payload = json.loads(capsys.readouterr().out)
    assert payload["graph_transitions_total"] == 2
    transitions = payload["graph_transitions"]
    assert [item["sequence"] for item in transitions] == [1, 2]
    assert transitions[1]["next_action"] == "stop"
    assert transitions[1]["loop_directive"] == "break"
    assert transitions[1]["status_after"] == "paused"
    assert transitions[1]["stages_started"] == 1
    assert transitions[1]["duration_seconds"] == 1.5
    assert transitions[1]["recorded_at"] == "2026-08-26T00:00:00+00:00"
    assert transitions[1]["node_duration_seconds"] is None
