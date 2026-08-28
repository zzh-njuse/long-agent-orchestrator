"""Tests for shared Controller-owned runtime JSON persistence."""

import json
from pathlib import Path

import pytest

from long_agent_orchestrator.runtime_json import (
    RuntimeJsonDecodeError,
    RuntimeJsonEncodeError,
    RuntimeJsonObjectError,
    atomic_write_json,
    load_json_object,
)


def test_atomic_write_and_load_json_object_round_trip(
    tmp_path: Path,
) -> None:
    path = tmp_path / "runtime" / "state.json"

    payload = {
        "schema_version": 1,
        "task_id": "任务-001",
        "nested": {
            "enabled": True,
        },
    }

    result = atomic_write_json(
        path,
        payload,
    )

    assert result == path
    assert load_json_object(path) == payload

    raw = path.read_bytes()

    assert raw.endswith(b"\n")
    assert not raw.endswith(b"\n\n")
    assert b"\\u4efb\\u52a1" not in raw


def test_atomic_write_replaces_existing_file(
    tmp_path: Path,
) -> None:
    path = tmp_path / "state.json"

    atomic_write_json(
        path,
        {
            "value": 1,
        },
    )
    atomic_write_json(
        path,
        {
            "value": 2,
        },
    )

    assert load_json_object(path) == {
        "value": 2,
    }


def test_load_missing_file_preserves_file_not_found(
    tmp_path: Path,
) -> None:
    with pytest.raises(FileNotFoundError):
        load_json_object(
            tmp_path / "missing.json"
        )


def test_load_rejects_invalid_json(
    tmp_path: Path,
) -> None:
    path = tmp_path / "invalid.json"
    path.write_text(
        "{not-json",
        encoding="utf-8",
    )

    with pytest.raises(
        RuntimeJsonDecodeError,
        match="Invalid JSON",
    ):
        load_json_object(path)


@pytest.mark.parametrize(
    "payload",
    [
        [],
        ["value"],
        "text",
        1,
        True,
        None,
    ],
)
def test_load_rejects_non_object_json(
    tmp_path: Path,
    payload: object,
) -> None:
    path = tmp_path / "value.json"
    path.write_text(
        json.dumps(payload),
        encoding="utf-8",
    )

    with pytest.raises(
        RuntimeJsonObjectError,
        match="top-level object",
    ):
        load_json_object(path)


def test_atomic_write_rejects_non_serializable_payload(
    tmp_path: Path,
) -> None:
    path = tmp_path / "state.json"

    with pytest.raises(
        RuntimeJsonEncodeError,
        match="not serializable",
    ):
        atomic_write_json(
            path,
            {
                "bad": object(),
            },
        )

    assert not path.exists()


def test_failed_encode_does_not_replace_existing_file(
    tmp_path: Path,
) -> None:
    path = tmp_path / "state.json"

    atomic_write_json(
        path,
        {
            "value": "original",
        },
    )

    with pytest.raises(RuntimeJsonEncodeError):
        atomic_write_json(
            path,
            {
                "bad": object(),
            },
        )

    assert load_json_object(path) == {
        "value": "original",
    }


def test_atomic_write_leaves_no_temp_file_after_success(
    tmp_path: Path,
) -> None:
    path = tmp_path / "state.json"

    atomic_write_json(
        path,
        {
            "value": 1,
        },
    )

    temp_files = list(
        tmp_path.glob(
            f".{path.name}-*.tmp"
        )
    )

    assert temp_files == []


def test_failure_before_replacement_preserves_target_and_temp(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Crash at the os.replace boundary: prior bytes survive.

    The temporary file has been written and fsynced when os.replace
    is reached; the injected failure fires at that exact boundary.
    The previous target bytes must be preserved and the temporary
    file must not be left behind.
    """

    import os

    path = tmp_path / "journal.json"
    path.write_text(
        '{"phase": "old"}\n',
        encoding="utf-8",
    )

    real_replace = os.replace

    def failing_replace(src, dst):
        if Path(dst).name == "journal.json":
            raise OSError("injected before replacement")
        return real_replace(src, dst)

    monkeypatch.setattr(
        os,
        "replace",
        failing_replace,
    )
    with pytest.raises(OSError):
        atomic_write_json(
            path,
            {"phase": "new"},
        )
    monkeypatch.undo()

    assert (
        path.read_text(encoding="utf-8")
        == '{"phase": "old"}\n'
    )
    assert (
        list(
            tmp_path.glob(
                f".{path.name}-*.tmp"
            )
        )
        == []
    )


def test_failure_after_replacement_exposes_new_and_cleans_temp(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Replace happened, then the crash: the new JSON is complete."""

    import os

    path = tmp_path / "journal.json"
    path.write_text(
        '{"phase": "old"}\n',
        encoding="utf-8",
    )

    real_replace = os.replace

    def crashing_replace(src, dst):
        result = real_replace(src, dst)
        if Path(dst).name == "journal.json":
            raise OSError("injected after replacement")
        return result

    monkeypatch.setattr(
        os,
        "replace",
        crashing_replace,
    )
    with pytest.raises(OSError):
        atomic_write_json(
            path,
            {"phase": "new"},
        )
    monkeypatch.undo()

    content = path.read_text(encoding="utf-8")
    assert json.loads(content) == {"phase": "new"}
    assert content.endswith("}\n")
    assert (
        list(
            tmp_path.glob(
                f".{path.name}-*.tmp"
            )
        )
        == []
    )
