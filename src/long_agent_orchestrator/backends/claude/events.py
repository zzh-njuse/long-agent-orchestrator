"""Claude stream-json event extraction into normalized backend events.

Stage A2 (ADR-0001 §2.2, couplings C3–C5): the producer-side shapes of
the historical ``progress_monitor.classify_stream_event`` and
``context_guard.extract_context_usage`` parsers are absorbed here so the
adapter emits the closed four-kind incremental event set
(``UsageSnapshot`` / ``ModelActivity`` / ``ToolPhase`` / ``ApiRetry``).
Threshold and timeout policy stay in core; this module only extracts.

Extraction rules mirror the historical classifier one-for-one: a raw
stream event maps to zero, one, or two normalized events — one for the
trusted progress signal (when the event carries one) plus one usage
snapshot when a per-request usage record is present. Unknown event
shapes produce nothing; they are never heuristically reinterpreted.
"""

from __future__ import annotations

from typing import Any

from long_agent_orchestrator.harness_backend import (
    ApiRetry,
    BackendEvent,
    ModelActivity,
    ToolPhase,
    UsageSnapshot,
)


def _as_dict(value: Any) -> dict[str, Any] | None:
    return value if isinstance(value, dict) else None


def _string(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _coerce_usage_snapshot(
    usage: Any,
) -> UsageSnapshot | None:
    """Build a snapshot from a provider usage dict, or ``None``."""

    if not isinstance(usage, dict):
        return None

    input_tokens = usage.get("input_tokens")

    if isinstance(input_tokens, bool) or not isinstance(input_tokens, int):
        return None

    if input_tokens < 0:
        return None

    def _field(name: str) -> int:
        value = usage.get(name)
        if isinstance(value, bool) or not isinstance(value, int):
            return 0
        return value if value >= 0 else 0

    return UsageSnapshot(
        input_tokens=input_tokens,
        cache_read_input_tokens=_field(
            "cache_read_input_tokens",
        ),
        cache_creation_input_tokens=_field(
            "cache_creation_input_tokens",
        ),
    )


def _inner_progress_event(
    inner: dict[str, Any] | None,
) -> tuple[BackendEvent, ...]:
    """Classify one Anthropic streaming event (message_start, deltas...)."""

    if inner is None:
        return ()

    inner_type = inner.get("type")

    if inner_type == "message_start":
        message = _as_dict(inner.get("message"))
        snapshot = (
            _coerce_usage_snapshot(message.get("usage"))
            if message is not None
            else None
        )
        activity: tuple[BackendEvent, ...] = (
            ModelActivity(activity="message_started"),
        )
        if snapshot is not None:
            return activity + (snapshot,)
        return activity

    if inner_type == "content_block_start":
        block = _as_dict(inner.get("content_block"))
        if block is not None and block.get("type") == "tool_use":
            return (ModelActivity(activity="tool_call_emitted"),)
        return ()

    if inner_type == "content_block_delta":
        delta = _as_dict(inner.get("delta"))
        if delta is None:
            return ()
        delta_type = delta.get("type")
        if delta_type in ("thinking_delta", "text_delta"):
            return (ModelActivity(activity="content_delta"),)
        if delta_type == "input_json_delta":
            return (ModelActivity(activity="tool_input_delta"),)
        return ()

    return ()


def normalize_stream_event(
    event: Any,
) -> tuple[BackendEvent, ...]:
    """Map one parsed stream-json NDJSON event to normalized events.

    Returns an empty tuple for events outside the extracted taxonomy;
    such events carry no trusted progress signal and no usable
    per-request usage record.
    """

    payload = _as_dict(event)

    if payload is None:
        return ()

    event_type = payload.get("type")

    # Orchestrator/system lifecycle events.
    if event_type == "system":
        subtype = payload.get("subtype")
        if subtype == "status" and payload.get("status") == "requesting":
            return (ModelActivity(activity="requesting"),)
        if subtype == "task_started":
            return (
                ToolPhase(
                    phase="started",
                    tool_use_id=_string(
                        payload.get("tool_use_id"),
                    ),
                ),
            )
        if (
            subtype == "task_notification"
            and payload.get("status") == "completed"
        ):
            return (
                ToolPhase(
                    phase="completed",
                    tool_use_id=_string(
                        payload.get("tool_use_id"),
                    ),
                ),
            )
        # Only an *explicit* retry event is a retry observation.
        if subtype == "api_retry":
            return (ApiRetry(),)
        return ()

    # Wrapped real-time Anthropic streaming events.
    if event_type == "stream_event":
        return _inner_progress_event(_as_dict(payload.get("event")))

    # An assistant message may carry the per-request usage record.
    if event_type == "assistant":
        message = _as_dict(payload.get("message"))
        if message is None:
            return ()
        snapshot = _coerce_usage_snapshot(message.get("usage"))
        if snapshot is None:
            return ()
        return (snapshot,)

    # A user message that carries tool_result blocks closes a tool
    # lifecycle.
    if event_type == "user":
        message = _as_dict(payload.get("message"))
        if message is None:
            return ()
        content = message.get("content")
        if isinstance(content, list):
            for item in content:
                block = _as_dict(item)
                if (
                    block is not None
                    and block.get("type") == "tool_result"
                ):
                    return (
                        ToolPhase(
                            phase="result",
                            tool_use_id=_string(
                                block.get("tool_use_id"),
                            ),
                        ),
                    )
        return ()

    # Flat (unwrapped) Anthropic streaming events, for robustness
    # and tests.
    if event_type in {
        "message_start",
        "content_block_start",
        "content_block_delta",
    }:
        return _inner_progress_event(payload)

    return ()
