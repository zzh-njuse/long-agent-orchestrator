"""2.2 步骤 B/C：读/写门钉死测试。

``load_autonomous_state`` 接受 v1（零迁移）与 v2（边界验证、
fail-closed），拒绝未知版本号；``save_autonomous_state`` 输出
经验证的 v2 权威持久格式，非法组合无法落盘。
"""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from long_agent_orchestrator.autonomous_state import (
    SCHEMA_VERSION,
    AutonomousState,
    load_autonomous_state,
    save_autonomous_state,
)
from long_agent_orchestrator.autonomous_state_v2 import (
    state_to_v2,
)


def _base_state(**overrides: object) -> AutonomousState:
    defaults: dict[str, object] = {
        "task_id": "task-loader",
        "repository_path": "/srv/repo",
        "task_description": "loader gate coverage",
        "base_commit": "base-commit-1",
        "created_at": "2026-08-25T00:00:00+00:00",
        "updated_at": "2026-08-25T03:00:00+00:00",
    }
    defaults.update(overrides)
    return AutonomousState(**defaults)  # type: ignore[arg-type]


def _write_v2(
    task_directory: Path,
    state: AutonomousState,
) -> None:
    payload = state_to_v2(state).model_dump(mode="json")
    path = task_directory / "autonomous-state.json"
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


# ── v2 读入 ──


def test_load_accepts_v2_and_restores_in_memory_model(
    tmp_path: Path,
) -> None:
    state = _base_state(
        status="human_required",
        human_required_reason="repair_limit_reached",
        human_required_detail="budget exhausted",
        human_required_at="2026-08-25T02:00:00+00:00",
        human_required_source_status="blocked",
        human_required_source_last_stage_result=(
            "verification_failed"
        ),
        human_required_source_handoff_ready=True,
        human_required_source_pending_input_type=(
            "requirement_verification"
        ),
        human_required_source_pending_human_verification_cycle=4,
        failure_kind="api_error",
        recovery_required=True,
        plan_required=True,
        plan_path="docs/agent/PLAN.json",
        plan_revision=2,
    )
    _write_v2(tmp_path, state)

    loaded = load_autonomous_state(tmp_path)

    assert loaded == state
    assert loaded is not None
    assert loaded.schema_version == SCHEMA_VERSION


def test_load_v2_round_trips_default_state(
    tmp_path: Path,
) -> None:
    state = _base_state()
    _write_v2(tmp_path, state)

    loaded = load_autonomous_state(tmp_path)

    assert loaded == state


# ── 写门契约（步骤 C：写门输出 v2）与 v1 读入不变 ──


def test_save_emits_validated_v2_and_reads_back_equal(
    tmp_path: Path,
) -> None:
    state = _base_state(status="paused", failure_kind="api_error")
    save_autonomous_state(state, tmp_path)

    on_disk = json.loads(
        (tmp_path / "autonomous-state.json").read_text(
            encoding="utf-8"
        )
    )
    assert on_disk["schema_version"] == 2
    assert on_disk["lifecycle"]["status"] == "paused"
    assert on_disk["failure"]["failure_kind"] == "api_error"

    loaded = load_autonomous_state(tmp_path)

    assert loaded == state
    assert loaded.schema_version == SCHEMA_VERSION


def test_save_refuses_human_required_without_reason(
    tmp_path: Path,
) -> None:
    """边界验证：非法组合无法落盘（fail-closed）。"""
    state = _base_state()
    state.status = "human_required"  # 绕过 canonical writer 的裸构造

    with pytest.raises(ValidationError, match="structured"):
        save_autonomous_state(state, tmp_path)

    assert not (tmp_path / "autonomous-state.json").exists()


def test_load_legacy_payload_without_schema_version(
    tmp_path: Path,
) -> None:
    payload = _base_state().model_dump(mode="json")
    del payload["schema_version"]
    del payload["last_decision_source"]
    (tmp_path / "autonomous-state.json").write_text(
        json.dumps(payload),
        encoding="utf-8",
    )

    loaded = load_autonomous_state(tmp_path)

    assert loaded is not None
    assert loaded.last_decision_source is None
    assert loaded.task_id == "task-loader"


# ── fail-closed ──


def test_load_v2_rejects_human_required_without_reason(
    tmp_path: Path,
) -> None:
    state = _base_state(
        status="human_required",
        human_required_reason="development_blocked",
        human_required_at="2026-08-25T02:00:00+00:00",
    )
    payload = state_to_v2(state).model_dump(mode="json")
    payload["escalation"]["reason"] = None
    (tmp_path / "autonomous-state.json").write_text(
        json.dumps(payload),
        encoding="utf-8",
    )

    with pytest.raises(ValidationError, match="structured"):
        load_autonomous_state(tmp_path)


def test_load_v2_rejects_unknown_keys(tmp_path: Path) -> None:
    payload = state_to_v2(_base_state()).model_dump(mode="json")
    payload["intruder"] = True
    (tmp_path / "autonomous-state.json").write_text(
        json.dumps(payload),
        encoding="utf-8",
    )

    with pytest.raises(ValidationError):
        load_autonomous_state(tmp_path)


def test_load_v2_rejects_missing_block(tmp_path: Path) -> None:
    payload = state_to_v2(_base_state()).model_dump(mode="json")
    del payload["invocation"]
    (tmp_path / "autonomous-state.json").write_text(
        json.dumps(payload),
        encoding="utf-8",
    )

    with pytest.raises(ValidationError):
        load_autonomous_state(tmp_path)


def test_load_v2_rejects_unknown_lifecycle_status(
    tmp_path: Path,
) -> None:
    payload = state_to_v2(_base_state()).model_dump(mode="json")
    payload["lifecycle"] = {"status": "exploded"}
    (tmp_path / "autonomous-state.json").write_text(
        json.dumps(payload),
        encoding="utf-8",
    )

    with pytest.raises(ValidationError):
        load_autonomous_state(tmp_path)


def test_load_rejects_unknown_schema_version(
    tmp_path: Path,
) -> None:
    payload = _base_state().model_dump(mode="json")
    payload["schema_version"] = 3
    (tmp_path / "autonomous-state.json").write_text(
        json.dumps(payload),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="schema_version"):
        load_autonomous_state(tmp_path)


def test_load_missing_file_returns_none(tmp_path: Path) -> None:
    assert load_autonomous_state(tmp_path) is None
