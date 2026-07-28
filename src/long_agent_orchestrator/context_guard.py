"""External context-size guard based on shim request metrics.

The NVIDIA shim writes one NDJSON record per outbound request.  This module
observes only records appended after a Claude call starts, persists the latest
request sizes for status reporting, and can ask the outer runner to rotate the
session before a request grows beyond a configured hard limit.

It does not modify Claude Code prompts, tools, or internal context handling.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

ContextGuardLevel = Literal["normal", "warning", "hard_limit"]


class ContextGuardObservation(BaseModel):
    """Latest usable request metric observed after monitoring began."""

    model_config = ConfigDict(extra="forbid")

    timestamp: str
    model: str | None = None
    raw_body_bytes: int = Field(ge=0)
    messages_bytes: int = Field(default=0, ge=0)
    tools_bytes: int = Field(default=0, ge=0)
    level: ContextGuardLevel = "normal"


class ContextGuardConfig(BaseModel):
    """Persistable context guard settings."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    metrics_file: str | None = None
    warning_bytes: int = Field(default=400_000, ge=1)
    hard_limit_bytes: int = Field(default=520_000, ge=1)
    poll_seconds: float = Field(default=2.0, gt=0)

    @model_validator(mode="after")
    def _validate_thresholds(self) -> "ContextGuardConfig":
        if self.warning_bytes >= self.hard_limit_bytes:
            raise ValueError(
                "context warning_bytes must be smaller than hard_limit_bytes"
            )
        if self.enabled and not self.metrics_file:
            raise ValueError(
                "context metrics_file is required when the guard is enabled"
            )
        return self


class ContextMetricsMonitor:
    """Tail one NDJSON metrics file without rereading historical records."""

    def __init__(self, config: ContextGuardConfig) -> None:
        self.config = config
        self.path = (
            Path(config.metrics_file).expanduser().resolve()
            if config.metrics_file
            else None
        )
        self._offset = 0
        self._partial = ""
        self._file_identity: tuple[int, int] | None = None
        self.latest: ContextGuardObservation | None = None

        if self.path is not None and self.path.exists():
            stat = self.path.stat()
            self._offset = stat.st_size
            self._file_identity = (stat.st_dev, stat.st_ino)

    def poll(self) -> ContextGuardObservation | None:
        """Read newly appended records and return the newest valid metric.

        Historical records that existed before construction are ignored.  A
        truncated or rotated metrics file is detected and read from the start.
        Invalid or partially written JSON lines are skipped safely.
        """
        if not self.config.enabled or self.path is None or not self.path.exists():
            return None

        stat = self.path.stat()
        size = stat.st_size
        identity = (stat.st_dev, stat.st_ino)
        if self._file_identity is not None and identity != self._file_identity:
            self._offset = 0
            self._partial = ""
        elif size < self._offset:
            self._offset = 0
            self._partial = ""
        self._file_identity = identity

        with self.path.open("r", encoding="utf-8", errors="replace") as handle:
            handle.seek(self._offset)
            chunk = handle.read()
            self._offset = handle.tell()

        if not chunk:
            return None

        text = self._partial + chunk
        lines = text.splitlines(keepends=True)
        self._partial = ""

        if lines and not lines[-1].endswith(("\n", "\r")):
            self._partial = lines.pop()

        newest: ContextGuardObservation | None = None
        for line in lines:
            candidate = self._parse_line(line)
            if candidate is not None:
                newest = candidate

        if newest is not None:
            self.latest = newest
        return newest

    def _parse_line(self, line: str) -> ContextGuardObservation | None:
        try:
            payload = json.loads(line)
        except (json.JSONDecodeError, TypeError):
            return None

        if not isinstance(payload, dict):
            return None

        timestamp = payload.get("timestamp")
        raw_body_bytes = payload.get("rawBodyBytes")
        if not isinstance(timestamp, str) or not isinstance(raw_body_bytes, int):
            return None
        if raw_body_bytes < 0:
            return None

        messages = payload.get("messages")
        tools = payload.get("tools")
        messages_bytes = (
            messages.get("totalBytes", 0) if isinstance(messages, dict) else 0
        )
        tools_bytes = tools.get("totalBytes", 0) if isinstance(tools, dict) else 0
        if not isinstance(messages_bytes, int) or messages_bytes < 0:
            messages_bytes = 0
        if not isinstance(tools_bytes, int) or tools_bytes < 0:
            tools_bytes = 0

        if raw_body_bytes >= self.config.hard_limit_bytes:
            level: ContextGuardLevel = "hard_limit"
        elif raw_body_bytes >= self.config.warning_bytes:
            level = "warning"
        else:
            level = "normal"

        model = payload.get("model")
        if model is not None and not isinstance(model, str):
            model = str(model)

        return ContextGuardObservation(
            timestamp=timestamp,
            model=model,
            raw_body_bytes=raw_body_bytes,
            messages_bytes=messages_bytes,
            tools_bytes=tools_bytes,
            level=level,
        )
