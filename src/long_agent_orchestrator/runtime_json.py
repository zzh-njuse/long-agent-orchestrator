"""Shared JSON persistence helpers for Controller-owned runtime artifacts.

This module is intentionally small and independent from existing autonomous
state, PLAN, and STAGE_RESULT persistence.

New Task Audit runtime artifacts may use these helpers, while existing runtime
files keep their current persistence implementations until a later explicit
migration.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any


class RuntimeJsonError(ValueError):
    """Base error for runtime JSON persistence."""


class RuntimeJsonDecodeError(RuntimeJsonError):
    """A runtime JSON file cannot be decoded as JSON."""


class RuntimeJsonObjectError(RuntimeJsonError):
    """A runtime JSON value is not a top-level JSON object."""


class RuntimeJsonEncodeError(RuntimeJsonError):
    """A runtime JSON object cannot be serialized."""


def load_json_object(path: Path) -> dict[str, Any]:
    """Load one JSON file and require a top-level object.

    File absence remains a normal ``FileNotFoundError`` so callers can
    distinguish "not created yet" from malformed persisted state.
    """

    text = path.read_text(encoding="utf-8")

    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        raise RuntimeJsonDecodeError(
            f"Invalid JSON in {path}: {exc}"
        ) from exc

    if not isinstance(value, dict):
        raise RuntimeJsonObjectError(
            f"Runtime JSON must contain a top-level object: "
            f"{path} contains {type(value).__name__}"
        )

    return value


def atomic_write_json(
    path: Path,
    payload: dict[str, Any],
) -> Path:
    """Atomically persist one JSON object.

    Contract:
    - top-level JSON value is an object;
    - UTF-8;
    - ``indent=2``;
    - exactly one trailing newline;
    - temporary file is created beside the target;
    - file contents are flushed and fsynced before replacement;
    - ``os.replace`` performs the final atomic replacement;
    - a failed write does not intentionally leave the temporary file behind.
    """

    if not isinstance(payload, dict):
        raise RuntimeJsonObjectError(
            "Runtime JSON payload must be a top-level object"
        )

    try:
        encoded = json.dumps(
            payload,
            ensure_ascii=False,
            indent=2,
        )
    except (TypeError, ValueError) as exc:
        raise RuntimeJsonEncodeError(
            f"Runtime JSON payload is not serializable: {exc}"
        ) from exc

    encoded += "\n"

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    fd, tmp_path = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.name}-",
        suffix=".tmp",
    )

    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())

        os.replace(
            tmp_path,
            path,
        )
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise

    return path
