"""Provider-agnostic context-size guard.

Two observation sources feed the same guard contract:

1. ``UsageContextMonitor`` (default, provider-agnostic): fed live by the model
   usage carried on Claude stream events (``assistant`` messages /
   ``message_start`` events).  One API request's context size is
   ``input_tokens + cache_read_input_tokens + cache_creation_input_tokens``
   — exactly what the model saw for that request, as reported by the provider
   itself.  No external shim is involved, so the signal is attributable to
   this process by construction.
2. ``ContextMetricsMonitor`` (opt-in, provider-specific): tails one NDJSON
   request-metrics file written by an external shim (originally the NVIDIA
   shim).  Request sizes are in bytes and carry no client identifier; this
   source is only used when a metrics file is explicitly configured.

Both sources observe only activity after a Claude call starts, persist the
latest request sizes for status reporting, and can ask the outer runner to
rotate the session before a request grows beyond a configured hard limit.

The guard never modifies Claude Code prompts, tools, or internal context
handling, and liveness never depends on it.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from long_agent_orchestrator.harness_backend import UsageSnapshot

ContextGuardLevel = Literal["normal", "warning", "hard_limit"]

# Approved 2026-08-26 (3.6 generalization): thresholds are percentages of a
# configurable context window.  Defaults assume a 200k-token window:
# warning = 70% (140k), hard = 85% (170k).  Industry reference points:
# Codex auto-compaction fires at ~90-95% of the effective window; Claude
# Code's internal compaction around 80-83%.  Our hard limit is the safety
# net that rotates the session before either limit is reached.
DEFAULT_CONTEXT_WINDOW_TOKENS = 200_000
DEFAULT_CONTEXT_WARNING_TOKENS = 140_000
DEFAULT_CONTEXT_HARD_LIMIT_TOKENS = 170_000


class ContextGuardObservation(BaseModel):
    """Latest usable request metric observed after monitoring began.

    Byte fields are populated by the file-tail source; token fields are
    populated by the usage-based source.  Fields that do not apply to the
    source stay at their defaults so consumers can branch on content.
    """

    model_config = ConfigDict(extra="forbid")

    timestamp: str
    model: str | None = None
    raw_body_bytes: int = Field(default=0, ge=0)
    messages_bytes: int = Field(default=0, ge=0)
    tools_bytes: int = Field(default=0, ge=0)
    input_tokens: int | None = None
    cache_read_input_tokens: int | None = None
    cache_creation_input_tokens: int | None = None
    total_context_tokens: int | None = None
    level: ContextGuardLevel = "normal"


class ContextGuardConfig(BaseModel):
    """Persistable context guard settings.

    ``metrics_file`` selects the observation source: when it is set, the
    file-tail monitor reads request bytes from that file; when it is ``None``
    the usage-based monitor consumes model usage from stream events and
    applies the token thresholds.  An enabled guard therefore no longer
    requires a metrics file.
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    metrics_file: str | None = None
    warning_bytes: int = Field(default=400_000, ge=1)
    hard_limit_bytes: int = Field(default=520_000, ge=1)
    context_window_tokens: int = Field(
        default=DEFAULT_CONTEXT_WINDOW_TOKENS, ge=1
    )
    warning_tokens: int = Field(
        default=DEFAULT_CONTEXT_WARNING_TOKENS, ge=1
    )
    hard_limit_tokens: int = Field(
        default=DEFAULT_CONTEXT_HARD_LIMIT_TOKENS, ge=1
    )
    poll_seconds: float = Field(default=2.0, gt=0)

    @model_validator(mode="after")
    def _validate_thresholds(self) -> ContextGuardConfig:
        if self.warning_bytes >= self.hard_limit_bytes:
            raise ValueError(
                "context warning_bytes must be smaller than hard_limit_bytes"
            )
        if self.warning_tokens >= self.hard_limit_tokens:
            raise ValueError(
                "context warning_tokens must be smaller than hard_limit_tokens"
            )
        return self


class ContextUsageSnapshot(BaseModel):
    """One provider-reported usage record for a single API request."""

    model_config = ConfigDict(extra="forbid")

    input_tokens: int = Field(ge=0)
    cache_read_input_tokens: int = Field(default=0, ge=0)
    cache_creation_input_tokens: int = Field(default=0, ge=0)

    @property
    def total_context_tokens(self) -> int:
        return (
            self.input_tokens
            + self.cache_read_input_tokens
            + self.cache_creation_input_tokens
        )


def _coerce_usage_tokens(usage: Any) -> ContextUsageSnapshot | None:
    """Build a snapshot from a provider usage dict, or ``None`` if unusable."""
    if not isinstance(usage, dict):
        return None
    input_tokens = usage.get("input_tokens")
    if not isinstance(input_tokens, int) or isinstance(input_tokens, bool):
        return None
    if input_tokens < 0:
        return None

    def _field(name: str) -> int:
        value = usage.get(name)
        if isinstance(value, bool) or not isinstance(value, int):
            return 0
        return value if value >= 0 else 0

    return ContextUsageSnapshot(
        input_tokens=input_tokens,
        cache_read_input_tokens=_field("cache_read_input_tokens"),
        cache_creation_input_tokens=_field("cache_creation_input_tokens"),
    )


def extract_context_usage(event: Any) -> ContextUsageSnapshot | None:
    """Extract per-request context usage from one stream-json event.

    Only per-request usage shapes are accepted: an ``assistant`` message, a
    wrapped ``stream_event`` carrying ``message_start``, or a flat
    ``message_start``.  Cumulative ``result`` usage is deliberately rejected —
    it sums every request of a run and is not a context size.  Any missing or
    malformed usage returns ``None`` (fail-open: the guard simply has no
    observation).
    """
    if not isinstance(event, dict):
        return None

    event_type = event.get("type")

    if event_type == "assistant":
        message = event.get("message")
        if isinstance(message, dict):
            return _coerce_usage_tokens(message.get("usage"))
        return None

    if event_type == "stream_event":
        inner = event.get("event")
        if isinstance(inner, dict) and inner.get("type") == "message_start":
            message = inner.get("message")
            if isinstance(message, dict):
                return _coerce_usage_tokens(message.get("usage"))
        return None

    if event_type == "message_start":
        message = event.get("message")
        if isinstance(message, dict):
            return _coerce_usage_tokens(message.get("usage"))
        return None

    return None


class UsageContextMonitor:
    """Context guard fed by provider usage observed on stream events.

    Thread-safe: ``observe_usage`` is called from the stream-reader path and
    ``poll`` from the process-monitor callback.  ``poll`` returns each new
    snapshot exactly once, mirroring the file-tail monitor's semantics.
    """

    def __init__(
        self,
        config: ContextGuardConfig,
        utc_now_iso: Callable[[], str] | None = None,
    ) -> None:
        self.config = config
        self._utc_now_iso = utc_now_iso or (
            lambda: datetime.now(UTC).isoformat()
        )
        self._lock = threading.Lock()
        self._sequence = 0
        self._served_sequence = 0
        self._pending: (
            tuple[ContextUsageSnapshot, str] | None
        ) = None
        self.latest: ContextGuardObservation | None = None

    def observe_usage(self, event: Any) -> ContextUsageSnapshot | None:
        """Feed one raw stream event (compat); returns the snapshot."""

        snapshot = extract_context_usage(event)
        if snapshot is None:
            return None
        with self._lock:
            self._sequence += 1
            self._pending = (snapshot, self._utc_now_iso())
        return snapshot

    def observe_snapshot(
        self,
        event: UsageSnapshot,
    ) -> ContextUsageSnapshot:
        """Feed one normalized backend usage snapshot (Stage A2).

        The adapter already extracted the per-request usage record; the
        monitor applies the same pending/serve semantics as the raw
        path. A ``UsageSnapshot`` is a per-request context size by
        construction — cumulative result usage never reaches here.
        """

        snapshot = ContextUsageSnapshot(
            input_tokens=event.input_tokens,
            cache_read_input_tokens=(
                event.cache_read_input_tokens
            ),
            cache_creation_input_tokens=(
                event.cache_creation_input_tokens
            ),
        )
        with self._lock:
            self._sequence += 1
            self._pending = (snapshot, self._utc_now_iso())
        return snapshot

    def poll(self) -> ContextGuardObservation | None:
        """Return the newest usage observation not yet served, or ``None``."""
        if not self.config.enabled:
            return None

        with self._lock:
            if self._pending is None or self._sequence == self._served_sequence:
                return None
            snapshot, timestamp = self._pending
            self._served_sequence = self._sequence

        total = snapshot.total_context_tokens
        if total >= self.config.hard_limit_tokens:
            level: ContextGuardLevel = "hard_limit"
        elif total >= self.config.warning_tokens:
            level = "warning"
        else:
            level = "normal"

        observation = ContextGuardObservation(
            timestamp=timestamp,
            model=None,
            input_tokens=snapshot.input_tokens,
            cache_read_input_tokens=(
                snapshot.cache_read_input_tokens
            ),
            cache_creation_input_tokens=(
                snapshot.cache_creation_input_tokens
            ),
            total_context_tokens=total,
            level=level,
        )
        self.latest = observation
        return observation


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
