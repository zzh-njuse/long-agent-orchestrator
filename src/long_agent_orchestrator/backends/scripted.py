"""``ScriptedBackend``: deterministic offline Backend for contract tests.

Stage A4 (``docs/tasks/harness_backend_a1_a4_implementation_plan.md``
section 4): replays scripted incremental-event / outcome sequences —
success, rate-limited, context-limit, stream interruption,
cancellation (with the SIGTERM-drain shape: a flushed final result
keeps its usage and session metadata while the cancellation reason
owns the terminal status), duplicate terminal delivery, and
unsupported capability. It implements exactly the same
``HarnessBackend`` port contract as ``ClaudeBackend`` so one shared
assertion set (``tests/backends/contract_common.py``) validates the
**contract**; passing it says nothing about cross-Harness
compatibility (ADR-0001 §4).

The script is a plain list of :class:`ScriptedAttempt` values; the
last entry repeats once the cursor runs past the end. Deterministic
by construction: no processes, no network, no clocks in outcomes
(usage and metadata come verbatim from the script).
"""

from __future__ import annotations

import json
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from long_agent_orchestrator.harness_backend import (
    ArtifactRef,
    BackendCapabilities,
    BackendEvent,
    BackendFailure,
    BackendId,
    CancellationResult,
    ExecutionOutcome,
    ExecutionStatus,
    FailureKind,
    HarnessSessionRef,
    InvocationOutcome,
    InvocationRequest,
    Usage,
)

SCRIPTED_PROVIDER: BackendId = "scripted"

FINISHED_INVOCATION_RETENTION = 64
"""Bounded per-backend retention of finished-invocation bookkeeping.

Late ``cancel`` calls keep their observable ``already_terminal``
reporting for recent invocations; invocations older than this window
are reported as ``unknown_invocation`` instead of leaking memory for
the process lifetime.
"""

_DEFAULT_CAPABILITIES = BackendCapabilities(
    session_resume=True,
    structured_output=True,
    stream_events=True,
    provider_options=("effort",),
    effort_levels=("low", "medium", "high", "xhigh", "max"),
    permission_modes=("default", "acceptEdits", "plan", "bypassPermissions"),
    tool_controls=True,
    safe_mode=True,
    environment_probe=False,
)


@dataclass(frozen=True)
class ScriptedFailure:
    """Scripted normalized failure with provenance."""

    kind: FailureKind
    terminal_reason: str | None = None
    subtype: str | None = None
    provider_code: str | None = None
    stderr_excerpt: str | None = None


@dataclass(frozen=True)
class ScriptedAttempt:
    """One scripted backend execution attempt.

    ``events`` are emitted to the request's observers, in order,
    before the terminal outcome is produced. ``delay_seconds``
    optionally holds the attempt in flight (cancellation becomes
    observable); a cancelled attempt reports the flushed ``usage`` /
    ``session_id`` with the cancellation reason owning the terminal
    status, mirroring the Claude SIGTERM-drain shape.
    """

    status: ExecutionStatus = "completed"
    events: tuple[BackendEvent, ...] = ()
    failure: ScriptedFailure | None = None
    usage: Usage = field(default_factory=Usage)
    num_turns: int | None = None
    session_id: str | None = None
    result: str | None = None
    structured_output: dict[str, Any] | None = None
    provider_code: str | None = None
    terminal_reason: str | None = None
    subtype: str | None = None
    delay_seconds: float = 0.0
    delay_poll_seconds: float = 0.01


@dataclass
class _ActiveInvocation:
    pid: int | None = None
    cancel_requested: bool = False
    cancel_reason: str | None = None
    finished: bool = False


class ScriptedBackend:
    """Offline deterministic ``HarnessBackend`` (contract tests only)."""

    def __init__(
        self,
        *,
        script: list[ScriptedAttempt],
        run_directory: Path,
        capabilities: BackendCapabilities | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if not script:
            raise ValueError("script must contain at least one attempt")

        run_directory.mkdir(parents=True, exist_ok=True)

        self._script = tuple(script)
        self._run_directory = run_directory
        self._capabilities = (
            capabilities
            if capabilities is not None
            else _DEFAULT_CAPABILITIES
        )
        self._clock = clock or time.monotonic
        self._cursor = 0
        self._artifact_sequence = 0
        self._active: dict[str, _ActiveInvocation] = {}
        # Bounded retention of finished invocations: late-cancel
        # reporting stays observable for recent invocations without an
        # unbounded memory leak across a task lifetime.
        self._finished: OrderedDict[str, _ActiveInvocation] = (
            OrderedDict()
        )
        self._active_lock = threading.Lock()

    @property
    def backend_id(self) -> BackendId:
        return SCRIPTED_PROVIDER

    @property
    def capabilities(self) -> BackendCapabilities:
        return self._capabilities

    @property
    def consumed_attempts(self) -> int:
        """How many scripted attempts have been executed."""

        return self._cursor

    def invoke(
        self,
        request: InvocationRequest,
    ) -> InvocationOutcome:
        """Execute exactly one scripted backend attempt."""

        self._capabilities.ensure_request_supported(request)

        with self._active_lock:
            index = min(self._cursor, len(self._script) - 1)
            self._cursor += 1
            attempt = self._script[index]
            entry = _ActiveInvocation(pid=1000 + index)
            self._active[request.invocation_id] = entry

        try:
            return self._invoke_attempt(request, attempt, entry)
        finally:
            with self._active_lock:
                entry.finished = True
                self._active.pop(request.invocation_id, None)
                self._finished[request.invocation_id] = entry
                while len(self._finished) > (
                    FINISHED_INVOCATION_RETENTION
                ):
                    self._finished.popitem(last=False)

    def cancel(
        self,
        invocation_id: str,
        *,
        reason: str,
    ) -> CancellationResult:
        """Idempotent, observable cancellation of an active attempt."""

        with self._active_lock:
            entry = self._active.get(invocation_id) or (
                self._finished.get(invocation_id)
            )

            if entry is None:
                return CancellationResult(
                    invocation_id=invocation_id,
                    state="unknown_invocation",
                    reason=reason,
                )

            if entry.finished:
                return CancellationResult(
                    invocation_id=invocation_id,
                    state="already_terminal",
                    reason=reason,
                )

            if entry.cancel_requested:
                assert entry.cancel_reason is not None
                return CancellationResult(
                    invocation_id=invocation_id,
                    state="terminated",
                    reason=entry.cancel_reason,
                )

            entry.cancel_requested = True
            entry.cancel_reason = reason

        return CancellationResult(
            invocation_id=invocation_id,
            state="terminated",
            reason=reason,
        )

    # ── Internals ──

    def _invoke_attempt(
        self,
        request: InvocationRequest,
        attempt: ScriptedAttempt,
        entry: _ActiveInvocation,
    ) -> InvocationOutcome:
        # Port contract: the process-started notification fires once
        # the invocation is registered, giving the Controller (and
        # tests) a deterministic synchronization point.
        if request.process_started_callback is not None:
            request.process_started_callback(entry.pid or 0)

        cancel_reason: str | None = None

        if attempt.delay_seconds > 0:
            deadline = self._clock() + attempt.delay_seconds

            while self._clock() < deadline:
                with self._active_lock:
                    cancel_reason = (
                        entry.cancel_reason
                        if entry.cancel_requested
                        else None
                    )
                if cancel_reason is not None:
                    break
                time.sleep(attempt.delay_poll_seconds)

        if cancel_reason is None:
            with self._active_lock:
                cancel_reason = (
                    entry.cancel_reason
                    if entry.cancel_requested
                    else None
                )

        for event in attempt.events:
            for observer in request.event_observers:
                observer(event)

        if cancel_reason is not None:
            # Explicit cancellation owns the terminal status
            # (ADR-0001 §2.3): ``cancelled``, never ``failed``, while
            # the drained attempt's usage and session metadata are
            # preserved.
            cancelled_failure = BackendFailure(
                kind=attempt.failure.kind
                if attempt.failure is not None
                else "unknown",
                provider=SCRIPTED_PROVIDER,
                provider_code=attempt.provider_code,
                retryable=None,
                terminal_reason=cancel_reason,
                subtype=f"error_{cancel_reason}",
                stderr_excerpt=(
                    attempt.failure.stderr_excerpt
                    if attempt.failure is not None
                    else None
                ),
            )

            execution = ExecutionOutcome(
                status="cancelled",
                failure=cancelled_failure,
                usage=attempt.usage,
                num_turns=attempt.num_turns,
                artifacts=self._write_artifact(request, attempt),
                raw_payload=_data_payload(attempt),
            )

            return InvocationOutcome(
                execution=execution,
                session_ref=self._session_ref(attempt.session_id),
            )

        failure: BackendFailure | None = None

        if attempt.status != "completed":
            assert attempt.failure is not None
            failure = BackendFailure(
                kind=attempt.failure.kind,
                provider=SCRIPTED_PROVIDER,
                provider_code=(
                    attempt.failure.provider_code
                    if attempt.failure.provider_code is not None
                    else attempt.provider_code
                ),
                retryable=None,
                terminal_reason=(
                    attempt.failure.terminal_reason
                    if attempt.failure.terminal_reason is not None
                    else attempt.terminal_reason
                ),
                subtype=(
                    attempt.failure.subtype
                    if attempt.failure.subtype is not None
                    else attempt.subtype
                ),
                stderr_excerpt=attempt.failure.stderr_excerpt,
            )

        execution = ExecutionOutcome(
            status=attempt.status,
            failure=failure,
            usage=attempt.usage,
            num_turns=attempt.num_turns,
            artifacts=self._write_artifact(request, attempt),
            raw_payload=_data_payload(attempt),
        )

        return InvocationOutcome(
            execution=execution,
            session_ref=self._session_ref(attempt.session_id),
        )

    def _session_ref(
        self,
        session_id: str | None,
    ) -> HarnessSessionRef | None:
        if not session_id:
            return None

        return HarnessSessionRef(
            backend_id=SCRIPTED_PROVIDER,
            opaque_id=session_id,
        )

    def _write_artifact(
        self,
        request: InvocationRequest,
        attempt: ScriptedAttempt,
    ) -> ArtifactRef:
        with self._active_lock:
            self._artifact_sequence += 1
            sequence = self._artifact_sequence

        log_path = (
            self._run_directory
            / f"scripted-{sequence:06d}-{request.invocation_id}.json"
        )

        record = {
            "backend_id": SCRIPTED_PROVIDER,
            "invocation_id": request.invocation_id,
            "attempt_ordinal": request.attempt_ordinal,
            "call_kind": request.call_kind,
            "status": attempt.status,
        }

        log_path.write_text(
            json.dumps(record, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

        events_path: Path | None = None

        if attempt.events:
            events_path = log_path.with_suffix(".events.ndjson")
            events_path.write_text(
                "".join(
                    event.model_dump_json() + "\n"
                    for event in attempt.events
                ),
                encoding="utf-8",
            )

        return ArtifactRef(
            log_path=log_path,
            events_path=events_path,
        )


def _data_payload(attempt: ScriptedAttempt) -> dict[str, Any]:
    """Data-only raw payload (post-review correction, Finding 1).

    The scripted backend deliberately carries **no** control-shaped
    fields: status, failure, usage, and session identity live in the
    normalized ``ExecutionOutcome`` / ``InvocationOutcome`` fields, and
    the Controller must not depend on any Claude-shaped keys here.
    Only payload data the neutral contract does not model (result
    text, structured output) is exposed.
    """

    return {
        "result": attempt.result,
        "structured_output": attempt.structured_output,
    }
