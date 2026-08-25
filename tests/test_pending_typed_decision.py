"""Pending typed-decision payload tests (2.4 Step B, D2 landing).

The Controller validation seam creates pending records carrying the
capability-driven payload plus the CONTROLLER_SEPARATED authority
marker for typed requests, while legacy pending records stay
byte-identical and old records without the field remain readable.
"""

import copy
import json
from pathlib import Path

import pytest

from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    save_autonomous_state,
)
from long_agent_orchestrator.cli import _task_directory, main
from long_agent_orchestrator.human_input import (
    HumanResponse,
    load_human_response,
    load_pending_human_input,
    save_human_response,
    save_pending_human_input,
)
from long_agent_orchestrator.human_input_runtime import (
    create_pending_for_stage,
    resolve_pending_input,
)
from long_agent_orchestrator.stage_result import (
    HumanRequest,
    TypedDecisionOption,
    TypedHumanRequest,
)

_NOW = "2026-08-25T10:00:00+00:00"


def _typed_request(**updates: object) -> TypedHumanRequest:
    base: dict[str, object] = {
        "request_schema": "capability_v1",
        "kind": "engineering_tradeoff",
        "question": "Which execution model should this stage use?",
        "options": (
            TypedDecisionOption(
                id="sync", summary="Keep synchronous execution"
            ),
            TypedDecisionOption(
                id="async", summary="Switch to async execution"
            ),
        ),
        "fallback_option_id": "sync",
    }
    base.update(updates)
    return TypedHumanRequest(**base)  # type: ignore[arg-type]


def _legacy_request() -> HumanRequest:
    return HumanRequest(question="q", recommendation="r", fallback="f")


def test_typed_pending_carries_payload_and_authority_marker(
    tmp_path: Path,
) -> None:
    pending = create_pending_for_stage(
        task_id="task-1",
        task_directory=tmp_path,
        stage_number=1,
        human_wait_minutes=15,
        human_request=_typed_request(),
        now_fn=lambda: _NOW,
    )

    assert pending.created_at == _NOW
    # Phase G 归一化（2.4 Step D）：typed 请求的等待按协议下限
    # 30 分钟计算，而不是传入的 15。
    assert pending.deadline == "2026-08-25T10:30:00+00:00"
    assert pending.input_type == "stage_decision"
    assert pending.question == "Which execution model should this stage use?"
    # typed 形态没有推荐字段；兜底字段携带闭合集内的规范选项 id。
    assert pending.recommendation == ""
    assert pending.fallback == "sync"

    typed = pending.typed_decision
    assert typed is not None
    assert typed.request_schema == "capability_v1"
    assert typed.kind == "engineering_tradeoff"
    assert tuple(option.id for option in typed.options) == ("sync", "async")
    assert typed.options[0].summary == "Keep synchronous execution"
    assert typed.fallback_option_id == "sync"
    assert typed.authority_validation == "CONTROLLER_SEPARATED"


def test_typed_pending_round_trips_through_disk(tmp_path: Path) -> None:
    pending = create_pending_for_stage(
        task_id="task-1",
        task_directory=tmp_path,
        stage_number=1,
        human_wait_minutes=15,
        human_request=_typed_request(),
        now_fn=lambda: _NOW,
    )

    loaded = load_pending_human_input(tmp_path)
    assert loaded == pending


def test_unregistered_kind_is_rejected_at_the_controller_seam(
    tmp_path: Path,
) -> None:
    # 绕过 schema 校验直接构造，验证验证缝自身不信任上游。
    with pytest.raises(ValueError, match="Unregistered decision kind"):
        create_pending_for_stage(
            task_id="task-1",
            task_directory=tmp_path,
            stage_number=1,
            human_wait_minutes=15,
            human_request=_typed_request(kind="not_a_registered_kind"),
        )
    assert not (tmp_path / "pending-human-input.json").exists()


def test_typed_pending_is_idempotent_per_task_and_stage(
    tmp_path: Path,
) -> None:
    first = create_pending_for_stage(
        task_id="task-1",
        task_directory=tmp_path,
        stage_number=1,
        human_wait_minutes=15,
        human_request=_typed_request(),
        now_fn=lambda: _NOW,
    )
    second = create_pending_for_stage(
        task_id="task-1",
        task_directory=tmp_path,
        stage_number=1,
        human_wait_minutes=15,
        human_request=_typed_request(),
        now_fn=lambda: _NOW,
    )
    assert second.request_id == first.request_id
    assert second == first


def test_typed_pending_conflict_still_raises(tmp_path: Path) -> None:
    create_pending_for_stage(
        task_id="task-1",
        task_directory=tmp_path,
        stage_number=1,
        human_wait_minutes=15,
        human_request=_typed_request(),
        now_fn=lambda: _NOW,
    )
    with pytest.raises(ValueError, match="Pending conflict"):
        create_pending_for_stage(
            task_id="task-1",
            task_directory=tmp_path,
            stage_number=2,
            human_wait_minutes=15,
            human_request=_typed_request(),
            now_fn=lambda: _NOW,
        )


def test_legacy_pending_serialization_is_byte_identical(
    tmp_path: Path,
) -> None:
    pending = create_pending_for_stage(
        task_id="task-1",
        task_directory=tmp_path,
        stage_number=1,
        human_wait_minutes=15,
        human_request=_legacy_request(),
        now_fn=lambda: _NOW,
    )

    assert pending.typed_decision is None
    raw = (tmp_path / "pending-human-input.json").read_text(encoding="utf-8")
    assert "typed_decision" not in raw
    payload = json.loads(raw)
    # 键集与顺序均保持 Step B 之前的形态。
    assert list(payload) == [
        "schema_version",
        "request_id",
        "task_id",
        "question",
        "recommendation",
        "fallback",
        "created_at",
        "deadline",
        "stage_number",
        "input_type",
    ]
    assert payload["question"] == "q"
    assert payload["recommendation"] == "r"
    assert payload["fallback"] == "f"


def test_old_pending_record_without_typed_field_loads(tmp_path: Path) -> None:
    payload = {
        "schema_version": 1,
        "request_id": "req-old",
        "task_id": "task-old",
        "question": "q",
        "recommendation": "r",
        "fallback": "f",
        "created_at": _NOW,
        "deadline": "2026-08-25T10:15:00+00:00",
        "stage_number": 1,
        "input_type": "stage_decision",
    }
    (tmp_path / "pending-human-input.json").write_text(
        json.dumps(payload), encoding="utf-8"
    )

    loaded = load_pending_human_input(tmp_path)
    assert loaded is not None
    assert loaded.request_id == "req-old"
    assert loaded.typed_decision is None


def _valid_typed_payload() -> dict[str, object]:
    return {
        "request_schema": "capability_v1",
        "kind": "engineering_tradeoff",
        "options": [
            {"id": "sync", "summary": "Keep synchronous execution"},
            {"id": "async", "summary": "Switch to async execution"},
        ],
        "fallback_option_id": "sync",
        "authority_validation": "CONTROLLER_SEPARATED",
    }


def _pending_document(
    typed: object,
    *,
    input_type: str = "stage_decision",
) -> dict[str, object]:
    return {
        "schema_version": 1,
        "request_id": "req-1",
        "task_id": "task-1",
        "question": "Which execution model?",
        "recommendation": "",
        "fallback": "sync",
        "created_at": _NOW,
        "deadline": "2026-08-25T10:15:00+00:00",
        "stage_number": 1,
        "input_type": input_type,
        "typed_decision": typed,
    }


def _write_pending(tmp_path: Path, payload: dict[str, object]) -> None:
    (tmp_path / "pending-human-input.json").write_text(
        json.dumps(payload), encoding="utf-8"
    )


def test_valid_typed_payload_loads(tmp_path: Path) -> None:
    _write_pending(tmp_path, _pending_document(_valid_typed_payload()))
    loaded = load_pending_human_input(tmp_path)
    assert loaded is not None
    assert loaded.typed_decision is not None
    assert loaded.typed_decision.kind == "engineering_tradeoff"


def _mutation_cases() -> list[tuple[str, object]]:
    return [
        ("not an object", "capability_v1"),
        ("unregistered kind", {"kind": "not_registered"}),
        ("non-string kind", {"kind": 3}),
        ("wrong request_schema", {"request_schema": "capability_v2"}),
        ("empty options", {"options": []}),
        ("options not a list", {"options": "sync"}),
        (
            "duplicate option ids",
            {
                "options": [
                    {"id": "sync", "summary": "a"},
                    {"id": "sync", "summary": "b"},
                ]
            },
        ),
        ("empty option id", {"options": [{"id": "", "summary": "a"}]}),
        ("empty option summary", {"options": [{"id": "sync", "summary": ""}]}),
        (
            "option unknown field",
            {"options": [{"id": "sync", "summary": "a", "extra": 1}]},
        ),
        (
            "option missing id",
            {"options": [{"summary": "a"}]},
        ),
        (
            "fallback outside options",
            {"fallback_option_id": "not-an-option"},
        ),
        ("fallback not a string", {"fallback_option_id": None}),
        ("unknown field", {"extra": 1}),
        ("missing kind", {"kind": "__DELETE__"}),
        ("wrong authority", {"authority_validation": "UNPROVEN_LEGACY"}),
    ]


@pytest.mark.parametrize(
    ("label", "mutation"),
    _mutation_cases(),
    ids=[label for label, _ in _mutation_cases()],
)
def test_invalid_typed_payloads_are_rejected_on_load(
    tmp_path: Path,
    label: str,
    mutation: object,
) -> None:
    del label
    typed = copy.deepcopy(_valid_typed_payload())
    if not isinstance(mutation, dict):
        typed = mutation  # type: ignore[assignment]
    else:
        for key, value in mutation.items():
            if value == "__DELETE__":
                del typed[key]  # type: ignore[arg-type]
            else:
                typed[key] = value  # type: ignore[index]
    _write_pending(tmp_path, _pending_document(typed))
    with pytest.raises(ValueError):
        load_pending_human_input(tmp_path)


def test_typed_payload_with_plan_revision_input_type_is_rejected(
    tmp_path: Path,
) -> None:
    _write_pending(
        tmp_path,
        _pending_document(_valid_typed_payload(), input_type="plan_revision"),
    )
    with pytest.raises(ValueError, match="stage_decision"):
        load_pending_human_input(tmp_path)


def test_save_legacy_pending_directly_stays_byte_identical(
    tmp_path: Path,
) -> None:
    """save_pending_human_input for a typed_decision=None record must
    produce exactly the pre-Step-B payload (writer-side pin)."""
    pending = create_pending_for_stage(
        task_id="task-1",
        task_directory=tmp_path,
        stage_number=1,
        human_wait_minutes=15,
        human_request=_legacy_request(),
        now_fn=lambda: _NOW,
    )
    raw_before = (tmp_path / "pending-human-input.json").read_bytes()

    save_pending_human_input(pending, tmp_path)
    raw_after = (tmp_path / "pending-human-input.json").read_bytes()

    assert raw_after == raw_before


# ── Step C：封闭集答案与兜底应用 ─────────────────────────────────


def _cli_environment(
    tmp_path: Path,
    task_id: str,
) -> tuple[Path, Path]:
    state_root = tmp_path / "state"
    task_dir = _task_directory(state_root, task_id)
    task_dir.mkdir(parents=True)
    state = AutonomousState(
        task_id=task_id,
        repository_path="/tmp/fake-repo",
        task_description="typed answer test",
        base_commit="abc123",
    )
    save_autonomous_state(state, task_dir)
    return state_root, task_dir


def test_cli_answer_accepts_closed_option_id(tmp_path: Path) -> None:
    state_root, task_dir = _cli_environment(tmp_path, "typed-answer-ok")
    create_pending_for_stage(
        task_id="typed-answer-ok",
        task_directory=task_dir,
        stage_number=1,
        human_wait_minutes=15,
        human_request=_typed_request(),
        now_fn=lambda: _NOW,
    )

    exit_code = main(
        [
            "autonomous-answer",
            "--task-id",
            "typed-answer-ok",
            "--state-root",
            str(state_root),
            "--message",
            "async",
        ]
    )

    assert exit_code == 0
    response = load_human_response(task_dir)
    assert response is not None
    assert response.message == "async"


def test_cli_answer_rejects_out_of_set_message(tmp_path: Path) -> None:
    state_root, task_dir = _cli_environment(tmp_path, "typed-answer-bad")
    create_pending_for_stage(
        task_id="typed-answer-bad",
        task_directory=task_dir,
        stage_number=1,
        human_wait_minutes=15,
        human_request=_typed_request(),
        now_fn=lambda: _NOW,
    )

    exit_code = main(
        [
            "autonomous-answer",
            "--task-id",
            "typed-answer-bad",
            "--state-root",
            str(state_root),
            "--message",
            "let us rewrite the acceptance criteria instead",
        ]
    )

    assert exit_code == 2
    # 集外回答不落盘。
    assert load_human_response(task_dir) is None


def test_cli_answer_legacy_still_accepts_free_text(tmp_path: Path) -> None:
    state_root, task_dir = _cli_environment(tmp_path, "legacy-answer-ok")
    create_pending_for_stage(
        task_id="legacy-answer-ok",
        task_directory=task_dir,
        stage_number=1,
        human_wait_minutes=15,
        human_request=_legacy_request(),
        now_fn=lambda: _NOW,
    )

    exit_code = main(
        [
            "autonomous-answer",
            "--task-id",
            "legacy-answer-ok",
            "--state-root",
            str(state_root),
            "--message",
            "free-form human prose",
        ]
    )

    assert exit_code == 0
    response = load_human_response(task_dir)
    assert response is not None
    assert response.message == "free-form human prose"


def _save_response(
    tmp_path: Path,
    pending_request_id: str,
    task_id: str,
    message: str,
    *,
    created_at: str,
) -> None:
    save_human_response(
        HumanResponse(
            schema_version=1,
            request_id=pending_request_id,
            task_id=task_id,
            message=message,
            created_at=created_at,
        ),
        tmp_path,
    )


def test_typed_resolution_adopts_in_set_answer(tmp_path: Path) -> None:
    pending = create_pending_for_stage(
        task_id="task-1",
        task_directory=tmp_path,
        stage_number=1,
        human_wait_minutes=15,
        human_request=_typed_request(),
        now_fn=lambda: _NOW,
    )
    _save_response(
        tmp_path,
        pending.request_id,
        "task-1",
        "async",
        created_at="2026-08-25T10:02:00+00:00",
    )

    resolution = resolve_pending_input(
        task_directory=tmp_path,
        pending=pending,
        now_fn=lambda: "2026-08-25T10:05:00+00:00",
    )

    assert resolution is not None
    assert resolution.resolution == "async"
    assert resolution.source == "human"


def test_typed_resolution_rejects_out_of_set_response(tmp_path: Path) -> None:
    """纵深防御：response 文件经其他途径写入集外文本时不得采纳。"""
    pending = create_pending_for_stage(
        task_id="task-1",
        task_directory=tmp_path,
        stage_number=1,
        human_wait_minutes=15,
        human_request=_typed_request(),
        now_fn=lambda: _NOW,
    )
    _save_response(
        tmp_path,
        pending.request_id,
        "task-1",
        "free text outside the closed set",
        created_at="2026-08-25T10:02:00+00:00",
    )

    # deadline 前：集外回答被清理，继续等待。
    resolution = resolve_pending_input(
        task_directory=tmp_path,
        pending=pending,
        now_fn=lambda: "2026-08-25T10:05:00+00:00",
    )
    assert resolution is None
    assert load_human_response(tmp_path) is None

    # deadline 后（归一化 30 分钟 → 10:30）：应用登记的兜底选项 id。
    resolution = resolve_pending_input(
        task_directory=tmp_path,
        pending=pending,
        now_fn=lambda: "2026-08-25T10:35:00+00:00",
    )
    assert resolution is not None
    assert resolution.resolution == "sync"
    assert resolution.source == "fallback"


def test_typed_deadline_applies_fallback_option_id(tmp_path: Path) -> None:
    pending = create_pending_for_stage(
        task_id="task-1",
        task_directory=tmp_path,
        stage_number=1,
        human_wait_minutes=15,
        human_request=_typed_request(),
        now_fn=lambda: _NOW,
    )

    # 归一化后 deadline 为 10:30。
    resolution = resolve_pending_input(
        task_directory=tmp_path,
        pending=pending,
        now_fn=lambda: "2026-08-25T10:30:00+00:00",
    )

    assert resolution is not None
    assert resolution.resolution == "sync"
    assert resolution.source == "fallback"
    assert resolution.question == pending.question
    assert resolution.input_type == "stage_decision"


def test_legacy_deadline_still_applies_free_text_fallback(
    tmp_path: Path,
) -> None:
    pending = create_pending_for_stage(
        task_id="task-1",
        task_directory=tmp_path,
        stage_number=1,
        human_wait_minutes=15,
        human_request=_legacy_request(),
        now_fn=lambda: _NOW,
    )

    resolution = resolve_pending_input(
        task_directory=tmp_path,
        pending=pending,
        now_fn=lambda: "2026-08-25T10:15:00+00:00",
    )

    assert resolution is not None
    assert resolution.resolution == "f"
    assert resolution.source == "fallback"


# ── Step D：Phase G 超时归一化（仅合格请求）─────────────────────


@pytest.mark.parametrize(
    ("human_wait_minutes", "expected_deadline"),
    (
        # 默认 15 → 抬到协议下限 30。
        (15, "2026-08-25T10:30:00+00:00"),
        # 显式短于下限 → 抬到下限（错误方向偏向给人更多时间）。
        (5, "2026-08-25T10:30:00+00:00"),
        # 显式长于下限 → 操作者值生效。
        (45, "2026-08-25T10:45:00+00:00"),
    ),
)
def test_typed_deadline_uses_normalized_floor(
    tmp_path: Path,
    human_wait_minutes: int,
    expected_deadline: str,
) -> None:
    pending = create_pending_for_stage(
        task_id="task-1",
        task_directory=tmp_path,
        stage_number=1,
        human_wait_minutes=human_wait_minutes,
        human_request=_typed_request(),
        now_fn=lambda: _NOW,
    )
    assert pending.deadline == expected_deadline


@pytest.mark.parametrize("human_wait_minutes", (15, 5, 45))
def test_legacy_deadline_keeps_exact_wait(
    tmp_path: Path,
    human_wait_minutes: int,
) -> None:
    """归一化不触及旧形态：deadline 严格等于 created_at + 传入值。"""
    pending = create_pending_for_stage(
        task_id="task-1",
        task_directory=tmp_path,
        stage_number=1,
        human_wait_minutes=human_wait_minutes,
        human_request=_legacy_request(),
        now_fn=lambda: _NOW,
    )
    expected = (
        f"2026-08-25T10:{human_wait_minutes:02d}:00+00:00"
        if human_wait_minutes < 60
        else "2026-08-25T11:00:00+00:00"
    )
    assert pending.deadline == expected
