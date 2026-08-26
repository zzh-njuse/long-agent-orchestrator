"""LangGraph control-step transition history (A1 observability).

One append-only, bounded NDJSON entry is recorded per persisted graph
control step so operators can answer "how did this task get into this
state?" without reconstructing it from scattered state fields.

This artifact is observability-only:

- it is never read by routing, recovery, budget accounting, or any
  other semantic decision;
- write and read failures never interrupt the lifecycle (fail-open);
- per the 3.8 flat-retirement policy it is a mechanical telemetry
  artifact, not part of the authoritative state model or the v2
  semantic blocks.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

GRAPH_TRANSITION_HISTORY_FILENAME = (
    "graph-transition-history.ndjson"
)

# Bounded retention: the history is diagnostic, not an unbounded audit
# log. The recent transitions answer "how did we get here".
DEFAULT_MAX_GRAPH_TRANSITIONS = 500

UtcNowIso = Callable[[], str]


@dataclass(frozen=True, slots=True)
class GraphTransitionRecord:
    """One persisted graph control step."""

    sequence: int
    recorded_at: str
    next_action: str
    loop_directive: str
    stages_started: int
    status_after: str
    duration_seconds: float
    # A4: wall-clock seconds of the executed graph node. None for
    # records written before A4 or when the measurement is absent;
    # ``duration_seconds - node_duration_seconds`` approximates the
    # step's infrastructure overhead (routing, checkpointer rebuild).
    node_duration_seconds: float | None = None


def graph_transition_history_path(
    task_directory: Path,
) -> Path:
    """Return the transition-history artifact path for one task."""

    return (
        task_directory
        / GRAPH_TRANSITION_HISTORY_FILENAME
    )


def _serialize_record(
    record: GraphTransitionRecord,
) -> dict[str, object]:
    return {
        "sequence": record.sequence,
        "recorded_at": record.recorded_at,
        "next_action": record.next_action,
        "loop_directive": record.loop_directive,
        "stages_started": record.stages_started,
        "status_after": record.status_after,
        "duration_seconds": record.duration_seconds,
        "node_duration_seconds": record.node_duration_seconds,
    }


def _parse_record(
    values: object,
) -> GraphTransitionRecord | None:
    """Parse one history line fail-closed; None rejects the line."""

    if not isinstance(values, dict):
        return None

    try:
        sequence = values["sequence"]
        recorded_at = values["recorded_at"]
        next_action = values["next_action"]
        loop_directive = values["loop_directive"]
        stages_started = values["stages_started"]
        status_after = values["status_after"]
        duration_seconds = values["duration_seconds"]
    except KeyError:
        return None

    if (
        not isinstance(sequence, int)
        or isinstance(sequence, bool)
        or sequence < 1
    ):
        return None

    if (
        not isinstance(recorded_at, str)
        or not recorded_at.strip()
    ):
        return None

    if (
        not isinstance(next_action, str)
        or not next_action.strip()
    ):
        return None

    if loop_directive not in ("continue", "break"):
        return None

    if (
        not isinstance(stages_started, int)
        or isinstance(stages_started, bool)
        or stages_started < 0
    ):
        return None

    if (
        not isinstance(status_after, str)
        or not status_after.strip()
    ):
        return None

    if (
        isinstance(duration_seconds, bool)
        or not isinstance(duration_seconds, (int, float))
        or duration_seconds < 0
    ):
        return None

    # A4 evolution: pre-A4 lines legitimately lack the key (None).
    # A present-but-invalid value rejects the whole line fail-closed.
    node_duration_raw = values.get("node_duration_seconds")
    node_duration_seconds: float | None
    if node_duration_raw is None:
        node_duration_seconds = None
    elif (
        isinstance(node_duration_raw, bool)
        or not isinstance(node_duration_raw, (int, float))
        or node_duration_raw < 0
    ):
        return None
    else:
        node_duration_seconds = float(node_duration_raw)

    return GraphTransitionRecord(
        sequence=sequence,
        recorded_at=recorded_at,
        next_action=next_action,
        loop_directive=loop_directive,
        stages_started=stages_started,
        status_after=status_after,
        duration_seconds=float(duration_seconds),
        node_duration_seconds=node_duration_seconds,
    )


def load_graph_transitions(
    task_directory: Path,
) -> list[GraphTransitionRecord]:
    """Load the transition history in chronological order.

    A missing artifact means an empty history. Malformed lines are
    skipped individually; a corrupted artifact never breaks status
    display.
    """

    path = graph_transition_history_path(task_directory)

    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return []

    records: list[GraphTransitionRecord] = []

    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped:
            continue

        try:
            values = json.loads(stripped)
        except json.JSONDecodeError:
            continue

        record = _parse_record(values)
        if record is not None:
            records.append(record)

    return records


def record_graph_transition(
    task_directory: Path,
    *,
    next_action: str,
    loop_directive: str,
    stages_started: int,
    status_after: str,
    duration_seconds: float,
    node_duration_seconds: float | None = None,
    max_transitions: int = DEFAULT_MAX_GRAPH_TRANSITIONS,
    utc_now_iso: UtcNowIso = (
        lambda: datetime.now(UTC).isoformat()
    ),
) -> None:
    """Append one transition, keeping the most recent entries.

    The sequence continues from the last persisted record so resumes
    across processes stay monotonic. Never raises: observability must
    not affect lifecycle liveness or semantics.
    """

    if max_transitions < 1:
        raise ValueError("max_transitions must be >= 1")

    try:
        existing = load_graph_transitions(task_directory)

        sequence = (
            existing[-1].sequence + 1
            if existing
            else 1
        )

        record = GraphTransitionRecord(
            sequence=sequence,
            recorded_at=utc_now_iso(),
            next_action=next_action,
            loop_directive=loop_directive,
            stages_started=stages_started,
            status_after=status_after,
            duration_seconds=(
                round(max(0.0, duration_seconds), 6)
            ),
            node_duration_seconds=(
                None
                if node_duration_seconds is None
                else round(
                    max(0.0, node_duration_seconds), 6
                )
            ),
        )

        kept = [*existing, record][-max_transitions:]

        payload = "".join(
            json.dumps(
                _serialize_record(item),
                ensure_ascii=False,
            )
            + "\n"
            for item in kept
        )

        graph_transition_history_path(
            task_directory
        ).write_text(payload, encoding="utf-8")
    except (OSError, TypeError, ValueError):
        # Fail-open: observability never breaks the lifecycle. The
        # max_transitions guard above already raised before this block.
        return


__all__ = [
    "DEFAULT_MAX_GRAPH_TRANSITIONS",
    "GRAPH_TRANSITION_HISTORY_FILENAME",
    "GraphTransitionRecord",
    "graph_transition_history_path",
    "load_graph_transitions",
    "record_graph_transition",
]
