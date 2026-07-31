import json
from pathlib import Path

from long_agent_orchestrator.autonomous_environment_capabilities import (
    EnvironmentCapabilitySnapshot,
    McpServerCapability,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
    save_autonomous_state,
)


def _base_state_data() -> dict[str, object]:
    return {
        "task_id": "capability-test",
        "repository_path": "/tmp/repository",
        "task_description": "Test capability persistence",
        "base_commit": "abc123",
    }


def test_old_state_without_capability_fields_uses_defaults() -> None:
    state = AutonomousState.model_validate(
        _base_state_data()
    )

    assert (
        state.previous_environment_capabilities
        is None
    )
    assert state.environment_capabilities is None
    assert (
        state.environment_capabilities_updated_at
        is None
    )


def test_capability_snapshot_round_trips_through_state_file(
    tmp_path: Path,
) -> None:
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    snapshot = EnvironmentCapabilitySnapshot(
        probe_status="success",
        mcp_servers={
            "tavily": McpServerCapability(
                status="connected",
                noninteractive_permission="allowed",
            )
        },
    )

    state = AutonomousState(
        **_base_state_data(),
        environment_capabilities=snapshot,
        environment_capabilities_updated_at=(
            "2026-07-31T02:00:00+00:00"
        ),
    )

    save_autonomous_state(
        state,
        task_directory,
    )
    restored = load_autonomous_state(task_directory)

    assert restored is not None
    assert (
        restored.previous_environment_capabilities
        is None
    )
    assert restored.environment_capabilities == snapshot
    assert (
        restored.environment_capabilities_updated_at
        == "2026-07-31T02:00:00+00:00"
    )


def test_load_legacy_json_without_capability_fields(
    tmp_path: Path,
) -> None:
    task_directory = tmp_path / "legacy-task"
    task_directory.mkdir()

    legacy_payload = {
        **_base_state_data(),
        "status": "paused",
        "stage_count": 3,
        "segment_count": 7,
    }

    (
        task_directory / "autonomous-state.json"
    ).write_text(
        json.dumps(
            legacy_payload,
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    restored = load_autonomous_state(task_directory)

    assert restored is not None
    assert restored.status == "paused"
    assert restored.stage_count == 3
    assert restored.segment_count == 7
    assert (
        restored.previous_environment_capabilities
        is None
    )
    assert restored.environment_capabilities is None
    assert (
        restored.environment_capabilities_updated_at
        is None
    )


def test_state_serialization_contains_only_sanitized_snapshot() -> None:
    state = AutonomousState(
        **_base_state_data(),
        environment_capabilities=(
            EnvironmentCapabilitySnapshot(
                probe_status="success",
                mcp_servers={
                    "tavily": McpServerCapability(
                        status="connected",
                        noninteractive_permission="allowed",
                    )
                },
            )
        ),
    )

    snapshot = state.environment_capabilities

    assert snapshot is not None

    serialized = snapshot.model_dump_json()

    assert "tavily" in serialized
    assert "connected" in serialized
    assert "allowed" in serialized
    assert "https://" not in serialized
    assert "secret" not in serialized.casefold()
    assert "authorization" not in serialized.casefold()
    assert "api_key" not in serialized.casefold()
