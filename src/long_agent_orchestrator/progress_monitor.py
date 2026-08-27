"""Progress Monitor V1: actor-aware forward-progress observation.

This module replaces the historical repository-mtime idle heuristic with an
explicit, allowlist-driven notion of *trusted forward progress*.

The core architectural principle:

    Do not ask "is the Claude process alive?".
    Ask "has the actor currently responsible for advancing the invocation
         produced a trusted forward-progress event within its timeout policy?".

Process existence, CPU usage, socket existence and synthetic heartbeats are
NOT progress.  Only events on the explicit allowlist below refresh
``last_progress_at``.  Unknown future stream event types never extend the
watchdog.

Two independent sequences are maintained:

* ``stream_event_sequence`` — counts every successfully parsed real-time
  Claude NDJSON event.  Observability only.
* ``progress_sequence`` — counts only allowlisted trusted progress events.
  Only this sequence drives ``last_progress_at``.

The module deliberately does not interpret Development Stage semantics and
does not touch completion authority, Task Audit, or the repair loop.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Literal

from long_agent_orchestrator.harness_backend import (
    ApiRetry,
    BackendEvent,
    ModelActivity,
    ModelActivityKind,
    ToolPhase,
    ToolPhaseKind,
    UsageSnapshot,
)

# ── Actor model ──
#
# ``MODEL``  — the model is currently responsible for advancing the call
#              (requesting, streaming tokens, or generating a tool call).
# ``TOOL``   — a local tool task is executing on behalf of the model.
# ``NONE``   — no invocation is active (before start / after finish).
ProgressActor = Literal["NONE", "MODEL", "TOOL"]

# ── Trusted progress event allowlist ──
ProgressEventType = Literal[
    "MODEL_REQUESTING",
    "MODEL_MESSAGE_STARTED",
    "MODEL_CONTENT_DELTA",
    "TOOL_CALL_EMITTED",
    "TOOL_INPUT_DELTA",
    "TOOL_STARTED",
    "TOOL_COMPLETED",
    "TOOL_RESULT",
    "API_RETRY",
    "REPOSITORY_CHANGED",
    "MODEL_REQUEST_SENT",
]

# Events that mean "the model is the active actor".
_MODEL_ACTOR_EVENTS: frozenset[str] = frozenset(
    {
        "MODEL_REQUESTING",
        "MODEL_MESSAGE_STARTED",
        "MODEL_CONTENT_DELTA",
        "TOOL_CALL_EMITTED",
        "TOOL_INPUT_DELTA",
        "API_RETRY",
        "MODEL_REQUEST_SENT",
    }
)

# Events that mark the start of real OS-level tool execution.  Only these
# transition the actor to TOOL.  ``content_block_start(tool_use)`` is NOT in
# this set: it proves tool-call *generation*, not tool execution.
_TOOL_ENTER_EVENTS: frozenset[str] = frozenset({"TOOL_STARTED"})

# Events that close a tool lifecycle.
_TOOL_EXIT_EVENTS: frozenset[str] = frozenset({"TOOL_COMPLETED", "TOOL_RESULT"})

# Normalized backend event kinds mapped back onto the trusted progress
# vocabulary (Stage A2: extraction moved to the adapter, policy stays).
_MODEL_ACTIVITY_PROGRESS: dict[ModelActivityKind, ProgressEventType] = {
    "requesting": "MODEL_REQUESTING",
    "message_started": "MODEL_MESSAGE_STARTED",
    "content_delta": "MODEL_CONTENT_DELTA",
    "tool_call_emitted": "TOOL_CALL_EMITTED",
    "tool_input_delta": "TOOL_INPUT_DELTA",
}

_TOOL_PHASE_PROGRESS: dict[ToolPhaseKind, ProgressEventType] = {
    "started": "TOOL_STARTED",
    "completed": "TOOL_COMPLETED",
    "result": "TOOL_RESULT",
}


def _as_dict(value: Any) -> dict[str, Any] | None:
    return value if isinstance(value, dict) else None


def _classify_inner_stream_event(inner: dict[str, Any] | None) -> ProgressEventType | None:
    """Classify a raw Anthropic streaming event (message_start, deltas, ...)."""

    if inner is None:
        return None

    inner_type = inner.get("type")

    if inner_type == "message_start":
        return "MODEL_MESSAGE_STARTED"

    if inner_type == "content_block_start":
        block = _as_dict(inner.get("content_block"))
        if block is not None and block.get("type") == "tool_use":
            return "TOOL_CALL_EMITTED"
        return None

    if inner_type == "content_block_delta":
        delta = _as_dict(inner.get("delta"))
        if delta is None:
            return None
        delta_type = delta.get("type")
        if delta_type in ("thinking_delta", "text_delta"):
            return "MODEL_CONTENT_DELTA"
        if delta_type == "input_json_delta":
            return "TOOL_INPUT_DELTA"
        return None

    return None


def classify_stream_event(event: Any) -> ProgressEventType | None:
    """Map one parsed Claude stream-json NDJSON event to a trusted progress type.

    Returns ``None`` for unknown events or events that are not on the trusted
    allowlist.  A ``None`` return value MUST NOT refresh progress and MUST NOT
    extend the watchdog.
    """

    payload = _as_dict(event)
    if payload is None:
        return None

    event_type = payload.get("type")

    # Orchestrator/system lifecycle events.
    if event_type == "system":
        subtype = payload.get("subtype")
        if subtype == "status" and payload.get("status") == "requesting":
            return "MODEL_REQUESTING"
        if subtype == "task_started":
            return "TOOL_STARTED"
        if subtype == "task_notification" and payload.get("status") == "completed":
            return "TOOL_COMPLETED"
        # Only an *explicit* retry event is classified as retry activity.  We do
        # not heuristically reinterpret unrelated system events as retries.
        if subtype == "api_retry":
            return "API_RETRY"
        return None

    # Wrapped real-time Anthropic streaming events.
    if event_type == "stream_event":
        return _classify_inner_stream_event(_as_dict(payload.get("event")))

    # A user message that carries tool_result blocks closes a tool lifecycle.
    if event_type == "user":
        message = _as_dict(payload.get("message"))
        if message is None:
            return None
        content = message.get("content")
        if isinstance(content, list):
            for item in content:
                block = _as_dict(item)
                if block is not None and block.get("type") == "tool_result":
                    return "TOOL_RESULT"
        return None

    # Flat (unwrapped) Anthropic streaming events, for robustness and tests.
    if event_type in {
        "message_start",
        "content_block_start",
        "content_block_delta",
    }:
        return _classify_inner_stream_event(payload)

    return None


def _extract_tool_use_id(event: dict[str, Any], progress_type: str) -> str | None:
    """Best-effort extraction of the tool_use_id for tool lifecycle events."""

    if progress_type == "TOOL_STARTED" or progress_type == "TOOL_COMPLETED":
        tool_use_id = event.get("tool_use_id")
        return tool_use_id if isinstance(tool_use_id, str) and tool_use_id else None

    if progress_type == "TOOL_RESULT":
        message = _as_dict(event.get("message"))
        if message is None:
            return None
        content = message.get("content")
        if isinstance(content, list):
            for item in content:
                block = _as_dict(item)
                if block is not None and block.get("type") == "tool_result":
                    tool_use_id = block.get("tool_use_id")
                    if isinstance(tool_use_id, str) and tool_use_id:
                        return tool_use_id
        return None

    if progress_type == "TOOL_CALL_EMITTED":
        inner = _as_dict(event.get("event")) or event
        block = _as_dict(inner.get("content_block"))
        if block is not None:
            tool_use_id = block.get("id")
            if isinstance(tool_use_id, str) and tool_use_id:
                return tool_use_id
        return None

    return None


def _extract_tool_name(event: dict[str, Any], progress_type: str) -> str | None:
    """Best-effort extraction of a tool name for display/diagnostics."""

    if progress_type == "TOOL_STARTED":
        name = event.get("tool_name") or event.get("name")
        return name if isinstance(name, str) and name else None

    if progress_type == "TOOL_CALL_EMITTED":
        inner = _as_dict(event.get("event")) or event
        block = _as_dict(inner.get("content_block"))
        if block is not None:
            name = block.get("name")
            if isinstance(name, str) and name:
                return name
        return None

    return None


class RuntimeProgressState:
    """In-memory, actor-aware forward-progress state for one invocation.

    Timestamps used for timeout arithmetic come from an injected monotonic
    ``clock``; wall-clock ISO timestamps used for persistence/diagnostics come
    from an injected ``utc_now_iso``.  Both are injectable so tests can drive
    deterministic 30/60-minute scenarios without real waiting.
    """

    def __init__(
        self,
        *,
        utc_now_iso: Callable[[], str] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._utc_now_iso = utc_now_iso or (lambda: datetime.now(UTC).isoformat())
        self._clock = clock or time.monotonic

        self.active_actor: ProgressActor = "NONE"
        self.progress_sequence = 0
        self.stream_event_sequence = 0

        self.last_progress_at: str | None = None
        self.last_progress_type: ProgressEventType | None = None
        self._last_progress_mono: float | None = None

        # Outstanding tool executions: tool_use_id -> tool name (or None).
        self.active_tool_ids: dict[str, str | None] = {}
        # Tool names learned from content_block_start(tool_use), by id.
        self._known_tool_names: dict[str, str] = {}
        self.tool_phase_started_at: str | None = None
        self._tool_phase_started_mono: float | None = None

        # Deduplication for repeated identical provider request metrics.
        self._last_request_signature: str | None = None

    # ── Lifecycle ──

    def mark_invocation_started(self) -> None:
        """Anchor the MODEL actor at invocation start."""

        self.active_actor = "MODEL"
        self._refresh("MODEL_REQUESTING")

    def mark_invocation_finished(self) -> None:
        """Clear the actor once the invocation has terminated."""

        self.active_actor = "NONE"
        self.active_tool_ids = {}
        self.tool_phase_started_at = None
        self._tool_phase_started_mono = None

    # ── Trusted progress sources ──

    def observe_backend_event(
        self,
        event: BackendEvent,
    ) -> ProgressEventType | None:
        """Observe one normalized backend incremental event (Stage A2).

        The active invocation chain consumes the adapter's extracted
        events (ADR-0001 §2.2): model activity, tool phases, and api
        retries count as stream events and drive the same actor/timeout
        machinery as the historical raw-event path; a usage snapshot is
        a context metric, not stream activity, and never refreshes
        progress by itself.
        """

        if isinstance(event, ModelActivity):
            progress_type = _MODEL_ACTIVITY_PROGRESS[event.activity]
            self.stream_event_sequence += 1
            self._apply_actor_transition(progress_type, None, None)
            self._refresh(progress_type)
            return progress_type

        if isinstance(event, ToolPhase):
            progress_type = _TOOL_PHASE_PROGRESS[event.phase]
            self.stream_event_sequence += 1
            self._apply_actor_transition(
                progress_type,
                event.tool_use_id,
                None,
            )
            self._refresh(progress_type)
            return progress_type

        if isinstance(event, ApiRetry):
            self.stream_event_sequence += 1
            self._apply_actor_transition("API_RETRY", None, None)
            self._refresh("API_RETRY")
            return "API_RETRY"

        assert isinstance(event, UsageSnapshot)
        return None

    def observe_stream_event(self, event: Any) -> ProgressEventType | None:
        """Observe one parsed NDJSON event.

        Always increments ``stream_event_sequence``.  Increments
        ``progress_sequence`` and refreshes progress only for allowlisted
        events.  Returns the trusted progress type or ``None``.
        """

        self.stream_event_sequence += 1

        payload = _as_dict(event)
        progress_type = classify_stream_event(payload)
        if progress_type is None:
            return None

        tool_use_id = (
            _extract_tool_use_id(payload, progress_type) if payload is not None else None
        )
        tool_name = (
            _extract_tool_name(payload, progress_type) if payload is not None else None
        )

        self._apply_actor_transition(progress_type, tool_use_id, tool_name)
        self._refresh(progress_type)
        return progress_type

    def observe_repository_changed(self) -> None:
        """Trusted REPOSITORY_CHANGED signal.

        Refreshes model-side progress but never touches the absolute tool
        execution deadline.
        """

        self._refresh("REPOSITORY_CHANGED")

    def observe_request_sent(self, signature: str | None = None) -> bool:
        """Trusted MODEL_REQUEST_SENT signal from a genuinely new provider metric.

        Returns ``False`` (and does not refresh) when the same metric signature
        is observed repeatedly.  A missing signature (``None``) is treated as
        non-refreshing so the watchdog never depends on request metrics.
        """

        if signature is None:
            return False
        if signature == self._last_request_signature:
            return False
        self._last_request_signature = signature
        self._apply_actor_transition("MODEL_REQUEST_SENT", None, None)
        self._refresh("MODEL_REQUEST_SENT")
        return True

    # ── Watchdog evaluation ──

    def evaluate_timeouts(
        self,
        *,
        model_progress_timeout_seconds: float,
        tool_execution_timeout_seconds: float,
    ) -> str | None:
        """Return a terminal reason if the active actor exceeded its policy.

        Only ``model_progress_timeout`` (MODEL actor) or
        ``tool_execution_timeout`` (TOOL actor) may be returned.  PID liveness
        is never consulted.
        """

        now = self._clock()

        if self.active_actor == "MODEL":
            anchor = self._last_progress_mono
            if anchor is not None and (now - anchor) > model_progress_timeout_seconds:
                return "model_progress_timeout"
            return None

        if self.active_actor == "TOOL":
            anchor = self._tool_phase_started_mono
            if anchor is not None and (now - anchor) > tool_execution_timeout_seconds:
                return "tool_execution_timeout"
            return None

        return None

    # ── Internals ──

    def _apply_actor_transition(
        self,
        progress_type: ProgressEventType,
        tool_use_id: str | None,
        tool_name: str | None,
    ) -> None:
        if progress_type in _MODEL_ACTOR_EVENTS:
            # Model activity resumes/continues.  When no tool work is still
            # outstanding, clear any stale tool-phase anchor so the next tool
            # phase starts a fresh absolute budget.
            self.active_actor = "MODEL"
            if not self.active_tool_ids:
                self.tool_phase_started_at = None
                self._tool_phase_started_mono = None
            return

        if progress_type in _TOOL_ENTER_EVENTS:
            if tool_use_id is not None:
                name = tool_name or self._known_tool_names.get(tool_use_id)
                self.active_tool_ids[tool_use_id] = name
            # The absolute tool phase budget starts when the FIRST outstanding
            # tool begins; parallel tools share the same phase deadline.
            if self._tool_phase_started_mono is None:
                self._tool_phase_started_mono = self._clock()
                self.tool_phase_started_at = self._utc_now_iso()
            self.active_actor = "TOOL"
            return

        if progress_type in _TOOL_EXIT_EVENTS:
            if tool_use_id is not None and tool_use_id in self.active_tool_ids:
                del self.active_tool_ids[tool_use_id]
            elif tool_use_id is None:
                # Unattributable completion: conservatively leave the set alone.
                pass
            if not self.active_tool_ids:
                # All tool work returned: close the phase.  The next model event
                # (requesting / message_start) restores the MODEL actor; moving
                # back to MODEL now avoids a timeout gap where neither policy
                # would apply.
                self.tool_phase_started_at = None
                self._tool_phase_started_mono = None
                self.active_actor = "MODEL"
            else:
                self.active_actor = "TOOL"
            return

        # REPOSITORY_CHANGED and anything else: refresh progress only, no actor
        # transition.

    def _refresh(self, progress_type: ProgressEventType) -> None:
        self.progress_sequence += 1
        self.last_progress_type = progress_type
        self.last_progress_at = self._utc_now_iso()
        self._last_progress_mono = self._clock()

    # ── Diagnostics ──

    def active_tool_use_ids(self) -> list[str]:
        return list(self.active_tool_ids.keys())
