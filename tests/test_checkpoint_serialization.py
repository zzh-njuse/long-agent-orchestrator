"""Phase 3E: durable checkpoint serialization safety and restart parity.

LangGraph's default serializer is permissive: it revives arbitrary
constructor envelopes from checkpoint payloads and only warns about
unregistered types ("Deserializing unregistered type ..."). These tests pin
the centralized safe configuration instead:

- explicit allowlist of the orchestrator types that really enter checkpoints;
- unknown/custom types fail closed (no dynamic reconstruction);
- malformed or truncated payloads fail with structured errors;
- a real process/saver restart restores the semantic next action;
- the checkpoint never overrides Controller task authority.

The library reports unregistered types through logging plus serde events, not
through the Python ``warnings`` module. Warning-as-error promotion therefore
attaches to both channels (``register_serde_event_listener`` plus a logging
handler); relying on the serde event channel is immune to the library's
per-process log deduplication.
"""

import logging
import sqlite3
import warnings
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar, cast

import ormsgpack
import pytest
from langgraph.checkpoint.serde.event_hooks import (
    register_serde_event_listener,
)
from langgraph.checkpoint.serde.jsonplus import (
    EXT_PYDANTIC_V2,
    JsonPlusSerializer,
)
from langgraph.checkpoint.sqlite import SqliteSaver
from pydantic import ValidationError

from long_agent_orchestrator.autonomous_environment_capabilities import (
    EnvironmentCapabilitySnapshot,
    McpServerCapability,
)
from long_agent_orchestrator.autonomous_graph import (
    build_autonomous_graph,
    create_autonomous_graph_state,
)
from long_agent_orchestrator.autonomous_graph_store import (
    _validated_graph_state,
    load_autonomous_graph_state,
    make_autonomous_graph_config,
    run_autonomous_graph_control_step,
    run_autonomous_graph_once,
)
from long_agent_orchestrator.autonomous_routing import (
    decide_autonomous_next_action,
)
from long_agent_orchestrator.autonomous_state import AutonomousState
from long_agent_orchestrator.budget import BudgetUsage
from long_agent_orchestrator.checkpoint_serialization import (
    CHECKPOINT_SERIALIZER_ALLOWLIST,
    make_checkpoint_serializer,
    open_checkpoint_saver,
)

_UNREGISTERED_EVENT = "msgpack_unregistered_allowed"
_BLOCKED_EVENT = "msgpack_blocked"
_UNREGISTERED_LOG_PREFIX = "Deserializing unregistered type"


class CheckpointSerializationWarningError(AssertionError):
    """Raised when a serializer warning is promoted to an error."""


@dataclass
class _SerdeWarningGuard:
    """Recorded serde events and serde log records for one test scope."""

    events: list[dict[str, Any]] = field(default_factory=list)
    log_records: list[str] = field(default_factory=list)

    def unregistered_events(self) -> list[dict[str, Any]]:
        return [
            event
            for event in self.events
            if event.get("kind") == _UNREGISTERED_EVENT
        ]

    def blocked_events(self) -> list[dict[str, Any]]:
        return [
            event
            for event in self.events
            if event.get("kind") == _BLOCKED_EVENT
        ]

    def unregistered_log_warnings(self) -> list[str]:
        return [
            message
            for message in self.log_records
            if message.startswith(_UNREGISTERED_LOG_PREFIX)
        ]

    def assert_clean(self) -> None:
        assert self.unregistered_events() == [], (
            "checkpoint deserialization revived unregistered types: "
            f"{self.unregistered_events()!r}"
        )
        assert self.unregistered_log_warnings() == [], (
            "checkpoint deserialization logged unregistered-type warnings: "
            f"{self.unregistered_log_warnings()!r}"
        )


class _RecordingLogHandler(logging.Handler):
    def __init__(self, sink: list[str]) -> None:
        super().__init__()
        self._sink = sink

    def emit(self, record: logging.LogRecord) -> None:
        self._sink.append(record.getMessage())


@contextmanager
def _serde_warning_guard(
    *,
    fail_on_warning: bool = False,
) -> Iterator[_SerdeWarningGuard]:
    """Capture serde events and serde logger warnings.

    With ``fail_on_warning=True`` any unregistered-type deserialization is
    promoted to a test error at scope exit.
    """

    guard = _SerdeWarningGuard()
    unregister = register_serde_event_listener(guard.events.append)

    serde_logger = logging.getLogger("langgraph.checkpoint.serde.jsonplus")
    handler = _RecordingLogHandler(guard.log_records)
    previous_level = serde_logger.level
    serde_logger.setLevel(logging.WARNING)
    serde_logger.addHandler(handler)

    try:
        yield guard
    finally:
        unregister()
        serde_logger.removeHandler(handler)
        serde_logger.setLevel(previous_level)
        if fail_on_warning:
            offending = guard.unregistered_events()
            if offending:
                raise CheckpointSerializationWarningError(
                    "unregistered checkpoint type revived without "
                    f"explicit registration: {offending!r}"
                )


def _state(
    *,
    task_id: str = "checkpoint-serialization-task",
    **updates: Any,
) -> AutonomousState:
    values: dict[str, Any] = {
        "task_id": task_id,
        "repository_path": "/tmp/repository",
        "task_description": "Implement the requested change",
        "base_commit": "abc123",
        "status": "paused",
        "handoff_ready": True,
        "last_stage_result": "stage_complete",
    }
    values.update(updates)
    return AutonomousState.model_validate(values)


def _database_path(tmp_path: Path) -> Path:
    return tmp_path / "autonomous-graph.sqlite3"


def _run_and_load(
    tmp_path: Path,
    state: AutonomousState,
    *,
    stages_started: int = 1,
    max_stages: int = 5,
) -> tuple[Any, AutonomousState]:
    """Checkpoint with one saver instance, reload with a fresh one."""

    database_path = _database_path(tmp_path)

    result = run_autonomous_graph_once(
        autonomous_state=state,
        stages_started=stages_started,
        max_stages=max_stages,
        database_path=database_path,
    )

    loaded = load_autonomous_graph_state(
        task_id=state.task_id,
        database_path=database_path,
    )

    assert loaded is not None
    return result, loaded["autonomous_state"]


# ── TEST 1 ──────────────────────────────────────────────────────────────


def test_real_checkpoint_round_trip_emits_no_unregistered_warning(
    tmp_path: Path,
) -> None:
    state = _state(status="running")

    with _serde_warning_guard() as guard:
        result, loaded = _run_and_load(tmp_path, state)

    guard.assert_clean()
    assert result["next_action"] is not None
    assert loaded.model_dump(mode="json") == state.model_dump(mode="json")


# ── TEST 2 ──────────────────────────────────────────────────────────────


def test_new_saver_instance_reads_existing_checkpoint(
    tmp_path: Path,
) -> None:
    database_path = _database_path(tmp_path)
    state = _state(status="waiting_input")
    config = make_autonomous_graph_config(task_id=state.task_id)

    # Instance A: create and persist the checkpoint, then destroy the saver.
    with open_checkpoint_saver(database_path) as first_saver:
        first_graph = build_autonomous_graph().compile(
            checkpointer=first_saver,
        )
        first_result = first_graph.invoke(
            create_autonomous_graph_state(
                autonomous_state=state,
                stages_started=1,
                max_stages=5,
            ),
            config=config,
        )

    # Instance B: a brand-new saver/service over the same database.
    with open_checkpoint_saver(database_path) as second_saver:
        second_graph = build_autonomous_graph().compile(
            checkpointer=second_saver,
        )
        snapshot = second_graph.get_state(config)

    restored = _validated_graph_state(snapshot.values)

    assert restored["autonomous_state"].model_dump(
        mode="json",
    ) == first_result["autonomous_state"].model_dump(mode="json")
    assert restored["next_action"] == first_result["next_action"]
    assert restored["reached_node"] == first_result["reached_node"]


# ── TEST 3 ──────────────────────────────────────────────────────────────


def test_autonomous_state_round_trip_preserves_fields(
    tmp_path: Path,
) -> None:
    state = _state(
        status="running",
        claude_session_id="session-123",
        session_generation=2,
        segment_count=3,
        max_turns=25,
        effort="high",
        stage_count=2,
        continuous_run=True,
        recovery_attempted_stage=1,
        interrupted_resume_attempted_stage=1,
        active_call_sequence=4,
        last_call_retry_delays_seconds=[1.5, 3.0],
        plan_required=True,
        plan_revision=1,
        plan_stage_count=3,
        completed_plan_stages=1,
        current_plan_stage_id="stage-2",
        current_plan_stage_title="Implement feature",
        max_audit_repair_rounds=2,
    )

    _, loaded = _run_and_load(tmp_path, state)

    assert loaded.model_dump(mode="json") == state.model_dump(mode="json")


# ── TEST 4 ──────────────────────────────────────────────────────────────


def test_human_required_fields_round_trip(tmp_path: Path) -> None:
    state = _state(
        status="human_required",
        human_required_reason="repair_limit_reached",
        human_required_detail="repair attempts exhausted",
        human_required_at="2026-08-06T00:00:00+00:00",
    )

    result, loaded = _run_and_load(tmp_path, state)

    assert loaded.status == "human_required"
    assert loaded.human_required_reason == "repair_limit_reached"
    assert loaded.human_required_detail == "repair attempts exhausted"
    assert loaded.human_required_at == "2026-08-06T00:00:00+00:00"
    # HUMAN_REQUIRED stop semantics survive the restart.
    assert result["next_action"] == "stop"
    assert result["loop_directive"] == "break"


# ── TEST 5 ──────────────────────────────────────────────────────────────


def test_requirement_verification_waiting_fields_round_trip(
    tmp_path: Path,
) -> None:
    state = _state(
        status="waiting_input",
        pending_input_type="requirement_verification",
        pending_human_verification_cycle=2,
        last_decision_source=None,
    )

    result, loaded = _run_and_load(tmp_path, state)

    assert loaded.status == "waiting_input"
    assert loaded.pending_input_type == "requirement_verification"
    assert loaded.pending_human_verification_cycle == 2
    assert result["next_action"] == "handle_waiting_input"


# ── TEST 6 ──────────────────────────────────────────────────────────────


def test_stage_attempt_retry_pending_round_trip(tmp_path: Path) -> None:
    state = _state(
        status="running",
        stage_attempt_retry_pending=True,
        last_stage_result="finalizer_stage_acceptance_incomplete",
        handoff_ready=False,
    )

    _, loaded = _run_and_load(tmp_path, state)

    assert loaded.stage_attempt_retry_pending is True
    assert (
        loaded.last_stage_result
        == "finalizer_stage_acceptance_incomplete"
    )


# ── TEST 7 ──────────────────────────────────────────────────────────────


def test_budget_usage_round_trips_inside_autonomous_state(
    tmp_path: Path,
) -> None:
    """BudgetUsage data round-trips; it never needs its own registration.

    Finding (Phase 3E): ``BudgetUsage`` is persisted as a plain dictionary
    inside the ``AutonomousState`` envelope (``model_dump()`` flattens nested
    Pydantic models). Scanning real checkpoint bytes shows no standalone
    ``long_agent_orchestrator.budget`` envelope, so registering it would be a
    FALSE POSITIVE that only widens the deserialization surface.
    """

    state = _state(
        status="running",
        budget_usage=BudgetUsage(
            calls=7,
            cost_usd=3.25,
            input_tokens=12_000,
            output_tokens=4_500,
            runtime_seconds=90.5,
        ),
    )

    serializer = make_checkpoint_serializer()
    _, payload = serializer.dumps_typed({"autonomous_state": state})
    assert b"long_agent_orchestrator.budget" not in payload

    _, loaded = _run_and_load(tmp_path, state)

    assert loaded.budget_usage == state.budget_usage
    assert loaded.budget_usage.total_tokens == 16_500


# ── TEST 8 ──────────────────────────────────────────────────────────────


def test_environment_capabilities_round_trip_inside_autonomous_state(
    tmp_path: Path,
) -> None:
    """Capability snapshots round-trip without standalone registration.

    Finding (Phase 3E): ``EnvironmentCapabilitySnapshot`` and
    ``McpServerCapability`` only ever appear as nested dictionaries inside
    the ``AutonomousState`` envelope, so they are FALSE POSITIVES for the
    serializer allowlist.
    """

    state = _state(
        status="running",
        environment_capabilities=EnvironmentCapabilitySnapshot(
            probe_status="success",
            mcp_servers={
                "tavily": McpServerCapability(
                    status="connected",
                    noninteractive_permission="allowed",
                ),
                "browser": McpServerCapability(status="needs_auth"),
            },
        ),
        previous_environment_capabilities=EnvironmentCapabilitySnapshot(
            probe_status="timeout",
        ),
        environment_capabilities_updated_at="2026-08-06T01:02:03+00:00",
    )

    serializer = make_checkpoint_serializer()
    _, payload = serializer.dumps_typed({"autonomous_state": state})
    assert (
        b"long_agent_orchestrator.autonomous_environment_capabilities"
        not in payload
    )

    _, loaded = _run_and_load(tmp_path, state)

    assert loaded.environment_capabilities is not None
    assert loaded.environment_capabilities.mcp_servers[
        "tavily"
    ].status == "connected"
    assert loaded.environment_capabilities.mcp_servers[
        "browser"
    ].status == "needs_auth"
    assert loaded.previous_environment_capabilities is not None
    assert loaded.previous_environment_capabilities.probe_status == "timeout"


# ── TEST 9 ──────────────────────────────────────────────────────────────


@dataclass
class _UnregisteredCustomType:
    """A custom type that must never be revived from a checkpoint."""

    marker: str = "hostile"

    constructions: ClassVar[int] = 0

    def __post_init__(self) -> None:
        _UnregisteredCustomType.constructions += 1


def test_unknown_custom_type_fails_closed() -> None:
    serializer = make_checkpoint_serializer()
    source_value = _UnregisteredCustomType(marker="hostile-payload")
    # Only constructions performed by the deserializer count.
    _UnregisteredCustomType.constructions = 0

    with _serde_warning_guard() as guard:
        type_tag, payload = serializer.dumps_typed({"value": source_value})
        restored = serializer.loads_typed((type_tag, payload))

    # Fail closed: no import-by-typename, no constructor dispatch.
    assert not isinstance(restored["value"], _UnregisteredCustomType)
    assert _UnregisteredCustomType.constructions == 0
    assert [
        (event["module"], event["name"])
        for event in guard.blocked_events()
    ] == [
        (
            "tests.test_checkpoint_serialization",
            "_UnregisteredCustomType",
        ),
    ]
    assert guard.unregistered_events() == []


def test_allowlist_is_explicit_exact_and_minimal() -> None:
    expected = {
        (
            "long_agent_orchestrator.autonomous_state",
            "AutonomousState",
        ),
    }

    assert set(CHECKPOINT_SERIALIZER_ALLOWLIST) == expected

    for module, name in CHECKPOINT_SERIALIZER_ALLOWLIST:
        # Exact symbols only: no wildcards, no module prefixes, no
        # automatic long_agent_orchestrator.* import.
        assert module.startswith("long_agent_orchestrator.")
        assert "*" not in module
        assert "*" not in name
        assert not module.endswith(".")
        assert name

    serializer = make_checkpoint_serializer()
    assert serializer.pickle_fallback is False
    allowed = cast("set[tuple[str, ...]]", serializer._allowed_msgpack_modules)
    assert isinstance(allowed, set)
    assert set(allowed) == expected


# ── TEST 10 ─────────────────────────────────────────────────────────────


def _pydantic_envelope_payload(kwargs: dict[str, Any]) -> bytes:
    envelope = (
        "long_agent_orchestrator.autonomous_state",
        "AutonomousState",
        kwargs,
        "model_validate_json",
    )

    return ormsgpack.packb(
        {
            "autonomous_state": ormsgpack.Ext(
                EXT_PYDANTIC_V2,
                ormsgpack.packb(envelope),
            ),
        },
    )


def test_truncated_checkpoint_payload_fails_closed(
    tmp_path: Path,
) -> None:
    database_path = _database_path(tmp_path)
    state = _state(status="running")

    run_autonomous_graph_once(
        autonomous_state=state,
        stages_started=1,
        max_stages=5,
        database_path=database_path,
    )

    connection = sqlite3.connect(str(database_path))

    try:
        row = connection.execute(
            "SELECT checkpoint_id, checkpoint FROM checkpoints "
            "ORDER BY checkpoint_id DESC LIMIT 1",
        ).fetchone()
        assert row is not None
        checkpoint_id, blob = row

        connection.execute(
            "UPDATE checkpoints SET checkpoint = ? WHERE checkpoint_id = ?",
            (blob[:10], checkpoint_id),
        )
        connection.commit()
    finally:
        connection.close()

    # Any structured failure is acceptable here: the contract is that a
    # truncated payload never masquerades as a successful partial restore.
    with pytest.raises(Exception) as excinfo:
        load_autonomous_graph_state(
            task_id=state.task_id,
            database_path=database_path,
        )

    assert excinfo.value is not None


def test_unknown_type_marker_fails_closed() -> None:
    serializer = make_checkpoint_serializer()
    envelope = (
        "long_agent_orchestrator.nonexistent_module",
        "GhostType",
        {"marker": "hostile"},
        "model_validate_json",
    )

    payload = ormsgpack.packb(
        {
            "value": ormsgpack.Ext(
                EXT_PYDANTIC_V2,
                ormsgpack.packb(envelope),
            ),
        },
    )

    with _serde_warning_guard() as guard:
        restored = serializer.loads_typed(("msgpack", payload))

    # Blocked envelopes degrade to their raw payload data: the ghost class
    # is never imported or constructed.
    assert type(restored["value"]).__name__ != "GhostType"
    assert isinstance(restored["value"], dict)
    assert (
        "long_agent_orchestrator.nonexistent_module",
        "GhostType",
    ) in {
        (event["module"], event["name"])
        for event in guard.blocked_events()
    }


def test_invalid_model_data_fails_closed_at_boundary() -> None:
    serializer = make_checkpoint_serializer()
    payload = _pydantic_envelope_payload(
        {
            "task_id": "task-invalid",
            "repository_path": "/tmp/repository",
            "task_description": "Invalid nested data",
            "base_commit": "abc123",
            "budget_usage": "not-a-budget-model",
        },
    )

    with warnings.catch_warnings():
        # The unvalidated ``model_construct`` fallback emits an expected
        # Pydantic serialization warning while being re-dumped below; the
        # assertion is that the boundary rejects the state, not the warning.
        warnings.simplefilter("ignore", UserWarning)
        raw = serializer.loads_typed(("msgpack", payload))

        values = {
            "autonomous_state": raw["autonomous_state"],
            "stages_started": 0,
            "max_stages": 1,
            "next_action": None,
            "reached_node": None,
            "loop_directive": "break",
        }

        with pytest.raises(ValidationError):
            _validated_graph_state(values)


# ── TEST 11 ─────────────────────────────────────────────────────────────


def test_unregistered_warning_is_promoted_to_error_and_clean_path_passes(
    tmp_path: Path,
) -> None:
    # Normal checkpoints pass the warning-as-error guard.
    with _serde_warning_guard(fail_on_warning=True):
        _run_and_load(tmp_path, _state(status="running"))

    # A permissive (pre-Phase-3E style) deserialization of the same payload
    # revives the type without registration and must fail the guard.
    serializer = make_checkpoint_serializer()
    type_tag, payload = serializer.dumps_typed(
        {"autonomous_state": _state(status="running")},
    )

    permissive = JsonPlusSerializer()

    with pytest.raises(
        CheckpointSerializationWarningError,
        match="unregistered checkpoint type",
    ):
        with _serde_warning_guard(fail_on_warning=True):
            permissive.loads_typed((type_tag, payload))


# ── TEST 12 ─────────────────────────────────────────────────────────────


def test_legacy_pre_phase3e_checkpoint_database_still_loads(
    tmp_path: Path,
) -> None:
    """A checkpoint written by the pre-3E wiring loads with the new saver.

    Pre-Phase-3E production used ``SqliteSaver.from_conn_string`` whose
    default serde is the permissive ``JsonPlusSerializer()``; reproducing
    that writer here produces exactly the historical payload shape.
    """

    database_path = _database_path(tmp_path)
    state = _state(
        status="human_required",
        human_required_reason="development_blocked",
        human_required_detail="cannot continue",
    )
    config = make_autonomous_graph_config(task_id=state.task_id)

    connection = sqlite3.connect(
        str(database_path),
        check_same_thread=False,
    )

    try:
        legacy_saver = SqliteSaver(connection)
        legacy_serde = legacy_saver.serde
        assert isinstance(legacy_serde, JsonPlusSerializer)
        assert legacy_serde._allowed_msgpack_modules is True

        legacy_graph = build_autonomous_graph().compile(
            checkpointer=legacy_saver,
        )
        legacy_graph.invoke(
            create_autonomous_graph_state(
                autonomous_state=state,
                stages_started=1,
                max_stages=5,
            ),
            config=config,
        )
    finally:
        connection.close()

    with _serde_warning_guard() as guard:
        loaded = load_autonomous_graph_state(
            task_id=state.task_id,
            database_path=database_path,
        )

    guard.assert_clean()
    assert loaded is not None
    assert loaded["autonomous_state"].model_dump(
        mode="json",
    ) == state.model_dump(mode="json")


def test_legacy_envelope_missing_new_fields_loads_with_defaults() -> None:
    """Old serializer representations without newer fields stay loadable."""

    legacy_kwargs = {
        "task_id": "task-legacy-shape",
        "repository_path": "/tmp/repository",
        "task_description": "Legacy checkpoint shape",
        "base_commit": "abc123",
        "status": "running",
        # Phase 2/3-era fields intentionally absent.
    }

    serializer = make_checkpoint_serializer()
    payload = _pydantic_envelope_payload(legacy_kwargs)

    restored = serializer.loads_typed(("msgpack", payload))
    state = restored["autonomous_state"]

    assert isinstance(state, AutonomousState)
    assert state.stage_attempt_retry_pending is False
    assert state.human_required_reason is None
    assert state.max_audit_repair_rounds == 3
    assert state.budget_usage == BudgetUsage()
    assert state.environment_capabilities is None
    assert state.pending_input_type == "stage_decision"


# ── TEST 13 ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("updates", "stages_started", "max_stages", "expected_action"),
    [
        ({"status": "waiting_input"}, 1, 5, "handle_waiting_input"),
        (
            {
                "status": "human_required",
                "human_required_reason": "human_decision_required",
            },
            1,
            5,
            "stop",
        ),
        ({"status": "completed"}, 1, 5, "stop"),
        (
            {
                "status": "running",
                "handoff_ready": True,
                "last_stage_result": "stage_complete",
            },
            1,
            5,
            "run_development_stage",
        ),
        (
            {
                "status": "running",
                "handoff_ready": False,
                "last_stage_result": None,
            },
            5,
            5,
            "pause_max_stages",
        ),
        (
            {
                "status": "running",
                "handoff_ready": False,
                "last_stage_result": "finalizer_stage_acceptance_incomplete",
            },
            1,
            5,
            "run_development_stage",
        ),
    ],
)
def test_restored_checkpoint_routes_to_same_semantic_next_action(
    tmp_path: Path,
    updates: dict[str, Any],
    stages_started: int,
    max_stages: int,
    expected_action: str,
) -> None:
    state = _state(**updates)
    database_path = _database_path(tmp_path)

    with _serde_warning_guard() as guard:
        result = run_autonomous_graph_once(
            autonomous_state=state,
            stages_started=stages_started,
            max_stages=max_stages,
            database_path=database_path,
        )

        loaded = load_autonomous_graph_state(
            task_id=state.task_id,
            database_path=database_path,
        )

    guard.assert_clean()
    assert result["next_action"] == expected_action
    assert loaded is not None

    restored_action = decide_autonomous_next_action(
        loaded["autonomous_state"],
        stages_started=loaded["stages_started"],
        max_stages=loaded["max_stages"],
    )

    assert restored_action == expected_action


# ── TEST 14 ─────────────────────────────────────────────────────────────


def test_checkpoint_cannot_override_controller_task_authority(
    tmp_path: Path,
) -> None:
    """Checkpoint content never supersedes autonomous-state.json authority.

    The Controller feeds each control step with the authoritative
    ``AutonomousState`` (what ``autonomous-state.json`` holds); the durable
    checkpoint only records graph execution. A checkpoint that contains a
    different status must not change the semantic next action.
    """

    checkpoint_only_state = _state(
        task_id="authority-task",
        status="completed",
        handoff_ready=False,
        last_stage_result=None,
    )

    # Instance A persists a checkpoint whose content says "completed"/stop.
    first = run_autonomous_graph_control_step(
        autonomous_state=checkpoint_only_state,
        stages_started=1,
        max_stages=5,
        task_directory=tmp_path,
    )
    assert first.next_action == "stop"

    persisted = load_autonomous_graph_state(
        task_id="authority-task",
        database_path=tmp_path / "autonomous-graph.sqlite3",
    )
    assert persisted is not None
    assert persisted["autonomous_state"].status == "completed"

    # The authoritative durable state says the task is still mid-flight.
    authoritative_state = _state(
        task_id="authority-task",
        status="running",
        handoff_ready=True,
        last_stage_result="stage_complete",
    )

    second = run_autonomous_graph_control_step(
        autonomous_state=authoritative_state,
        stages_started=1,
        max_stages=5,
        task_directory=tmp_path,
    )

    # The checkpoint's "completed" content must NOT win: the authoritative
    # input alone decides the next action.
    assert second.next_action == "run_development_stage"
    assert second.autonomous_state.status == "running"


# ── TEST 15 ─────────────────────────────────────────────────────────────


def test_all_production_saver_sites_use_the_unified_factory() -> None:
    source_root = Path(__file__).resolve().parents[1] / "src"

    offenders: list[str] = []

    for path in sorted(source_root.rglob("*.py")):
        text = path.read_text(encoding="utf-8")

        if path.name == "checkpoint_serialization.py":
            # The factory module is the single allowed construction site.
            continue

        if (
            "SqliteSaver.from_conn_string" in text
            or "SqliteSaver(" in text
            or "JsonPlusSerializer(" in text
        ):
            offenders.append(str(path))

    assert offenders == [], (
        "checkpoint savers/serializers must be constructed through "
        "checkpoint_serialization.open_checkpoint_saver / "
        f"make_checkpoint_serializer only; offenders: {offenders!r}"
    )


def test_production_and_test_savers_share_safe_serializer(
    tmp_path: Path,
) -> None:
    """Every saver produced by the factory rejects unregistered types."""

    with open_checkpoint_saver(tmp_path / "db.sqlite3") as saver:
        serde = saver.serde
        assert isinstance(serde, JsonPlusSerializer)
        assert serde.pickle_fallback is False

        allowed = cast(
            "set[tuple[str, ...]]",
            serde._allowed_msgpack_modules,
        )
        assert isinstance(allowed, set)
        assert set(allowed) == set(CHECKPOINT_SERIALIZER_ALLOWLIST)
