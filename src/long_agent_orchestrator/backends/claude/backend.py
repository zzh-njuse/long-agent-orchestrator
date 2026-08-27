"""``ClaudeBackend``: the Claude Code adapter for the Backend port.

Implements the synchronous ``HarnessBackend`` port (ADR-0001 §2.1,
§2.7) by wrapping the existing single-attempt runner stack
(``LoggedClaudeRunner`` → ``ClaudeRunner``) unchanged in behavior. One
``invoke`` is exactly one backend execution attempt: budget checks,
Controller-level retry scheduling, usage aggregation, and replay
deduplication are owned by the Controller-side invoker in core, never
here. Harness/provider-internal ``api_retry`` events may surface
inside one attempt and never increment ``attempt_ordinal``.

Capability gaps fail closed pre-invocation via
``UnsupportedCapability`` (no process launch, no state mutation, no
usage, no outcome). ``cancel`` targets one active invocation — never a
durable session — and reuses the runner's monitor-kill machinery so
the SIGTERM-drain behavior (a flushed final result keeps its
session/usage metadata while the cancellation reason owns the terminal
status) is preserved.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from long_agent_orchestrator.autonomous_environment_capabilities import (
    EnvironmentCapabilitySnapshot,
)
from long_agent_orchestrator.backends.claude.effort import (
    CLAUDE_EFFORT_LEVELS,
    DEFAULT_CLAUDE_EFFORT,
    validate_claude_effort,
)
from long_agent_orchestrator.backends.claude.errors import (
    extract_provider_code,
)
from long_agent_orchestrator.backends.claude.events import (
    normalize_stream_event,
)
from long_agent_orchestrator.backends.claude.logged_claude_runner import (
    LoggedClaudeRunner,
)
from long_agent_orchestrator.backends.claude.probe import (
    probe_environment_capabilities,
)
from long_agent_orchestrator.backends.claude.process import (
    _PERMISSION_MODES,
)
from long_agent_orchestrator.harness_backend import (
    ArtifactRef,
    BackendCapabilities,
    BackendFailure,
    BackendId,
    CancellationResult,
    ExecutionOutcome,
    ExecutionStatus,
    HarnessSessionRef,
    InvocationOutcome,
    InvocationRequest,
    Usage,
)

CLAUDE_PROVIDER: str = "claude"

# Same policy as backends.scripted.FINISHED_INVOCATION_RETENTION
# (kept local so concrete adapters never import each other).
_FINISHED_INVOCATION_RETENTION = 64


@dataclass
class _ActiveInvocation:
    """Adapter-side bookkeeping for one in-flight ``invoke`` attempt."""

    pid: int | None = None
    cancel_requested: bool = False
    cancel_reason: str | None = None
    finished: bool = False


class ClaudeBackend:
    """The Claude Code ``HarnessBackend`` adapter (couplings C1–C12)."""

    def __init__(
        self,
        *,
        working_directory: Path,
        run_directory: Path,
        executable: str = "claude",
        timeout_seconds: float = 300,
    ) -> None:
        self._runner = LoggedClaudeRunner(
            working_directory=working_directory,
            run_directory=run_directory,
            executable=executable,
            timeout_seconds=timeout_seconds,
        )
        self._capabilities = BackendCapabilities(
            session_resume=True,
            structured_output=True,
            stream_events=True,
            provider_options=("effort",),
            effort_levels=CLAUDE_EFFORT_LEVELS,
            permission_modes=tuple(_PERMISSION_MODES),
            tool_controls=True,
            safe_mode=True,
            environment_probe=True,
        )
        self._active: dict[str, _ActiveInvocation] = {}
        # Bounded retention of finished invocations (see
        # backends.scripted.FINISHED_INVOCATION_RETENTION): observable
        # late-cancel reporting without an unbounded leak.
        self._finished: OrderedDict[str, _ActiveInvocation] = (
            OrderedDict()
        )
        self._active_lock = threading.Lock()

    @property
    def backend_id(self) -> BackendId:
        return CLAUDE_PROVIDER

    @property
    def capabilities(self) -> BackendCapabilities:
        return self._capabilities

    @property
    def executable(self) -> str:
        """The resolved Claude Code executable path."""

        return self._runner.runner.executable

    # ── Optional observation (ADR-0001 §2.2) ──

    def probe_environment_capabilities(
        self,
        *,
        settings_path: Path | None = None,
        timeout_seconds: float = 12.0,
    ) -> EnvironmentCapabilitySnapshot:
        """Probe MCP availability without invoking a model (fail-open)."""

        return probe_environment_capabilities(
            executable=self.executable,
            working_directory=(
                self._runner.runner.working_directory
            ),
            settings_path=settings_path,
            timeout_seconds=timeout_seconds,
        )

    # ── Port operations ──

    def invoke(
        self,
        request: InvocationRequest,
    ) -> InvocationOutcome:
        """Execute exactly one backend attempt (fresh or continuing)."""

        self._capabilities.ensure_request_supported(request)

        entry = _ActiveInvocation()
        with self._active_lock:
            self._active[request.invocation_id] = entry

        try:
            return self._invoke_attempt(request, entry)
        finally:
            with self._active_lock:
                entry.finished = True
                self._active.pop(request.invocation_id, None)
                self._finished[request.invocation_id] = entry
                while len(self._finished) > (
                    _FINISHED_INVOCATION_RETENTION
                ):
                    self._finished.popitem(last=False)

    def cancel(
        self,
        invocation_id: str,
        *,
        reason: str,
    ) -> CancellationResult:
        """Request termination of one active invocation (idempotent).

        The reason becomes the terminal cause through the runner's
        monitor-kill path (SIGTERM drain preserved). Cancelling an
        unknown, finished, or already-cancelled invocation is a
        reporting no-op; finished invocations stay observable
        (``already_terminal``) within the bounded retention window.
        """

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
                # Idempotent no-op: report the last known state with
                # the original cancellation reason.
                assert entry.cancel_reason is not None
                return CancellationResult(
                    invocation_id=invocation_id,
                    state="terminated",
                    reason=entry.cancel_reason,
                )

            entry.cancel_requested = True
            entry.cancel_reason = reason

        # Termination is delivered by the runner's own monitor-kill
        # path: the per-invocation monitor wrapper installed in
        # ``invoke`` returns the recorded reason on its next poll, so
        # the runner performs the SIGTERM (with its drain window)
        # exactly as for any monitor-driven stop — the cancellation
        # reason owns the terminal cause and drained evidence is
        # preserved. Signalling the process group directly here would
        # race the monitor poll and lose the drain.
        return CancellationResult(
            invocation_id=invocation_id,
            state="terminated",
            reason=reason,
        )

    # ── Internals ──

    def _invoke_attempt(
        self,
        request: InvocationRequest,
        entry: _ActiveInvocation,
    ) -> InvocationOutcome:
        # The capability check above already failed closed for effort
        # values outside the declared vocabulary; narrowing here is a
        # pure type-level restatement of that guarantee.
        effort = validate_claude_effort(self._resolve_effort(request))
        policy = request.tool_policy

        observers = tuple(request.event_observers)

        def _on_raw_stream_event(raw_event: dict[str, Any]) -> None:
            for event in normalize_stream_event(raw_event):
                for observer in observers:
                    observer(event)

        def _on_process_started(pid: int) -> None:
            with self._active_lock:
                entry.pid = pid
            started = request.process_started_callback
            if started is not None:
                started(pid)

        def _process_monitor(pid: int) -> str | None:
            with self._active_lock:
                cancel_reason = (
                    entry.cancel_reason
                    if entry.cancel_requested
                    else None
                )

            if cancel_reason is not None:
                return cancel_reason

            monitor = request.process_monitor_callback

            if monitor is None:
                return None

            return monitor(pid)

        result, log_path, events_path = (
            self._runner.run_with_artifacts(
                request.prompt,
                json_schema=request.structured_output_schema,
                max_turns=request.max_turns,
                timeout_seconds=request.timeout_seconds,
                resume_session_id=(
                    self._session_id(request.prior_session_ref)
                ),
                effort=effort,
                permission_mode=(
                    policy.permission_mode
                    if policy is not None
                    else None
                ),
                allowed_tools=(
                    policy.allowed_tools
                    if policy is not None
                    else None
                ),
                available_tools=(
                    policy.available_tools
                    if policy is not None
                    else None
                ),
                safe_mode=(
                    policy.safe_mode
                    if policy is not None
                    else False
                ),
                additional_directories=(
                    request.additional_directories
                ),
                task_id=request.task_id,
                node_name=request.operation_name,
                metadata=dict(request.metadata or {}),
                process_started_callback=_on_process_started,
                process_monitor_callback=_process_monitor,
                process_monitor_interval_seconds=(
                    request.process_monitor_interval_seconds
                ),
                stream_events=bool(observers),
                stream_event_callback=(
                    _on_raw_stream_event
                    if observers
                    else None
                ),
            )
        )

        # Raw payload is diagnostic/data provenance only (ADR-0001
        # §2.2): the provider's own result dump survives verbatim for
        # result text, structured output, and error lines — never as
        # Controller control fields.
        payload: dict[str, Any] = result.model_dump(mode="json")

        with self._active_lock:
            cancel_reason = (
                entry.cancel_reason
                if entry.cancel_requested
                else None
            )

        failure_kind = result.failure_kind
        failure: BackendFailure | None = None

        if failure_kind is not None:
            error_text = result.error_text
            failure = BackendFailure(
                kind=failure_kind,
                provider=CLAUDE_PROVIDER,
                provider_code=(
                    extract_provider_code(error_text)
                    if error_text
                    else None
                ),
                retryable=None,
                terminal_reason=result.terminal_reason,
                subtype=result.subtype,
                stderr_excerpt=error_text or None,
            )

        usage = Usage(
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
            cache_read_input_tokens=(
                result.cache_read_input_tokens
            ),
            cache_creation_input_tokens=(
                result.cache_creation_input_tokens
            ),
            cost_usd=result.total_cost_usd,
            runtime_seconds=result.duration_seconds,
        )

        session_ref = (
            HarnessSessionRef(
                backend_id=CLAUDE_PROVIDER,
                opaque_id=result.session_id,
            )
            if result.session_id
            else None
        )

        if cancel_reason is not None:
            # Explicit port cancellation owns the terminal status
            # (ADR-0001 §2.3): status is ``cancelled`` — never
            # ``failed`` — while the SIGTERM-drained result's usage
            # and session metadata are preserved above.
            if failure is None:
                failure = BackendFailure(
                    kind="unknown",
                    provider=CLAUDE_PROVIDER,
                    provider_code=None,
                    retryable=None,
                    terminal_reason=cancel_reason,
                    subtype=f"error_{cancel_reason}",
                    stderr_excerpt=None,
                )
            elif failure.terminal_reason != cancel_reason:
                failure = failure.model_copy(
                    update={"terminal_reason": cancel_reason},
                )

            status: ExecutionStatus = "cancelled"
        elif result.success:
            status = "completed"
        else:
            status = "failed"

        execution = ExecutionOutcome(
            status=status,
            failure=failure,
            usage=usage,
            num_turns=result.num_turns,
            artifacts=ArtifactRef(
                log_path=log_path,
                events_path=events_path,
            ),
            raw_payload=payload,
        )

        return InvocationOutcome(
            execution=execution,
            session_ref=session_ref,
        )

    @staticmethod
    def _resolve_effort(request: InvocationRequest) -> str:
        for option in request.provider_options:
            if option.name == "effort":
                return option.value

        return DEFAULT_CLAUDE_EFFORT

    @staticmethod
    def _session_id(
        ref: HarnessSessionRef | None,
    ) -> str | None:
        if ref is None:
            return None

        if ref.backend_id != CLAUDE_PROVIDER:
            raise ValueError(
                "prior session ref belongs to a different backend: "
                f"{ref.backend_id}"
            )

        return ref.opaque_id
