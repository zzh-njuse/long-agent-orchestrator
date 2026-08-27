"""Harness-neutral backend port contract (v0) — types only.

ADR-0001 (``docs/architecture/ADR-0001-harness-backend-boundary.md``)
freezes this synchronous port so the Claude CLI can become one adapter
among several. This module is Stage A1 of
``docs/tasks/harness_backend_a1_a4_implementation_plan.md``: it defines
the neutral vocabulary and the ``HarnessBackend`` Protocol and nothing
else. No runtime behavior lives here — the Claude adapter (Stage A2,
``backends/claude/``) implements the port by wrapping the existing
runner stack unchanged, and Controller policy (routing, recovery,
budgets, completion) stays in core.

Frozen decisions encoded here (ADR-0001 §2, §2.7):

- one invocation operation: ``invoke`` covers fresh sessions and
  continuation alike (a prior ``HarnessSessionRef`` rides on the
  request); ``cancel`` is invocation-scoped, idempotent, and mandatory
  for every backend;
- **one ``invoke`` is exactly one backend execution attempt**: the
  Controller reuses the stable ``invocation_id`` across retries and
  increments ``attempt_ordinal`` from 1; an adapter must not hide
  retries, budget checks, or usage aggregation inside ``invoke`` —
  those stay Controller-owned (ADR-0001 §2.7);
- ``ExecutionStatus`` is exactly ``completed | failed | cancelled``:
  an unsupported capability is a pre-invocation exception
  (``UnsupportedCapability``), never an outcome status, and an
  incompatible backend fails closed pre-invocation with
  ``BackendCompatibilityError``;
- incremental events are a closed four-kind set (usage snapshot, model
  activity, tool phase, api retry) covering exactly what runtime policy
  consumes; threshold and timeout policy stays in core;
- ``Usage`` is the immutable per-attempt measurement, distinct from the
  cumulative Controller-owned ``budget.BudgetUsage`` ledger;
- ``FailureKind`` is the pre-existing 17-value vocabulary, moved here
  from ``claude_runner.py`` (which imports and re-exports the identical
  object so every existing importer keeps working).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

# ── Identity ──

type BackendId = str
"""Neutral backend identifier; the Claude adapter uses ``"claude"``."""

# ── Failure vocabulary ──

FailureKind = Literal[
    "timeout",
    "max_turns",
    "budget_exhausted",
    "api_quota_exhausted",
    "api_subscription_invalid",
    "api_account_frozen",
    "api_account_blocked",
    "rate_limited",
    "api_error",
    "invalid_json",
    "permission_denied",
    "process_error",
    "context_limit",
    "idle_timeout",
    "model_progress_timeout",
    "tool_execution_timeout",
    "unknown",
]
"""Normalized failure taxonomy shared by every backend (ADR-0001 §2.2).

Moved here unchanged from ``claude_runner.py`` in Stage A1; classification
behavior and vocabulary are load-bearing for recovery and retry routing
(coupling C2), so the set is frozen: context-limit, stream-interruption
(``invalid_json``), and provider-error classes stay distinct kinds, and
``context_limit`` never becomes transient.
"""


class BackendCompatibilityError(RuntimeError):
    """Deterministic pre-invocation refusal for an incompatible backend.

    Raised at the resume guard when a persisted ``backend_id`` is unknown
    or its ``backend_contract_version`` is newer than supported
    (ADR-0001 §2.6) — before any invocation or state write. The state
    file is left byte-identical and no lifecycle transition is claimed:
    whatever macro state was on disk stays on disk untouched. Wiring this
    guard into the resume paths is Stage A3.
    """


class UnsupportedCapability(RuntimeError):
    """The request uses a capability this backend does not declare.

    Pre-invocation by construction (ADR-0001 §2.2): when this is raised
    no process is launched, no state is mutated, no usage is recorded,
    and no ``ExecutionOutcome`` is produced — ``ExecutionStatus`` has no
    ``unsupported`` value. A missing capability is never silently
    emulated; the caller fail-closes along its existing error paths.
    """

    def __init__(self, missing_capabilities: tuple[str, ...]) -> None:
        self.missing_capabilities = tuple(missing_capabilities)
        super().__init__(
            "backend does not declare requested capabilities: "
            + ", ".join(self.missing_capabilities)
        )


# ── Capabilities ──

PROVIDER_OPTION_EFFORT: Final = "effort"
"""Well-known provider option name (C7): the name must be declared in
``BackendCapabilities.provider_options`` and its value must additionally be
a member of ``effort_levels``."""


class BackendCapabilities(BaseModel):
    """What a backend declares — checked per request, never negotiated.

    Every check is request-gated (ADR-0001 §2.2): it fires only when the
    request actually uses the corresponding feature. ``environment_probe``
    is the sole optional observation — a backend without it yields an
    empty snapshot and the prompt block is omitted, so no request feature
    ever requires it. Idempotent ``cancel`` and its ``CancellationResult``
    are mandatory for every backend and are not capabilities.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    session_resume: bool = False
    structured_output: bool = False
    stream_events: bool = False
    provider_options: tuple[str, ...] = ()
    effort_levels: tuple[str, ...] = ()
    permission_modes: tuple[str, ...] = ()
    tool_controls: bool = False
    safe_mode: bool = False
    environment_probe: bool = False

    def unsupported_capabilities(
        self,
        request: InvocationRequest,
    ) -> tuple[str, ...]:
        """Capability names this request requires but that are undeclared.

        Pure contract semantics over frozen values — no I/O. The adapter
        consults this before launching anything (Stage A2).
        """

        missing: list[str] = []

        if (
            request.prior_session_ref is not None
            and not self.session_resume
        ):
            missing.append("session_resume")

        if (
            request.structured_output_schema is not None
            and not self.structured_output
        ):
            missing.append("structured_output")

        if request.event_observers and not self.stream_events:
            missing.append("stream_events")

        if any(
            option.name not in self.provider_options
            for option in request.provider_options
        ):
            missing.append("provider_options")

        if any(
            option.name == PROVIDER_OPTION_EFFORT
            and option.value not in self.effort_levels
            for option in request.provider_options
        ):
            missing.append("effort_levels")

        policy = request.tool_policy

        if policy is not None:
            if (
                policy.permission_mode is not None
                and policy.permission_mode not in self.permission_modes
            ):
                missing.append("permission_modes")

            if (
                policy.allowed_tools or policy.available_tools is not None
            ) and not self.tool_controls:
                missing.append("tool_controls")

            if policy.safe_mode and not self.safe_mode:
                missing.append("safe_mode")

        return tuple(missing)

    def ensure_request_supported(
        self,
        request: InvocationRequest,
    ) -> None:
        """Fail closed before invocation when a used capability is missing."""

        missing = self.unsupported_capabilities(request)

        if missing:
            raise UnsupportedCapability(missing)


# ── Session identity ──


class HarnessSessionRef(BaseModel):
    """Opaque session identity: backend id plus opaque id only — no kind.

    Per-kind session attribution is the caller's business and travels on
    ``InvocationRequest.call_kind`` (ADR-0001 §2.1). Backends without
    resumable sessions declare ``capabilities.session_resume = False``
    and never return a ref: every invoke is fresh.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    backend_id: BackendId
    opaque_id: str = Field(min_length=1)


# ── Request vocabulary ──

type CallKind = str
"""Extensible, Controller-owned invocation role (ADR-0001 §2.1, §2.7).

A non-empty role string naming the invocation's place in the task
lifecycle — autonomous roles such as ``development``, ``finalizer``,
``completion_audit`` and legacy roles such as ``plan_task`` or
``review_step``. A property of the request, not of session identity.
The backend transports it for attribution and logging but never
interprets it: no capability or routing decision may key off it.
"""


class ProviderOption(BaseModel):
    """One named provider option carried opaquely (effort and similar)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1)
    value: str = Field(min_length=1)


class ToolPermissionPolicy(BaseModel):
    """Neutral transport of one invocation's tool/permission policy.

    The underlying flags have no universal equivalent (ADR-0001 §4):
    backends declare the values they accept via
    ``BackendCapabilities.permission_modes``/``safe_mode``/``tool_controls``
    and fail closed when a request requires one they lack. Non-empty
    ``allowed_tools`` or any non-None ``available_tools`` requires the
    ``tool_controls`` capability.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    permission_mode: str | None = None
    allowed_tools: tuple[str, ...] = ()
    available_tools: tuple[str, ...] | None = None
    safe_mode: bool = False


# ── Incremental events ──

ModelActivityKind = Literal[
    "requesting",
    "message_started",
    "content_delta",
    "tool_call_emitted",
    "tool_input_delta",
]
"""Model-side generation activity, mapped from the stream taxonomy (C4)."""

ToolPhaseKind = Literal["started", "completed", "result"]
"""Local tool execution lifecycle phases, keyed by tool_use id (C4)."""


class UsageSnapshot(BaseModel):
    """One per-request context usage observation (input/cache tokens).

    Exactly what ``context_guard`` policy consumes: a per-request
    snapshot, never a cumulative run total — cumulative result usage is
    not a context size and is rejected by construction.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["usage_snapshot"] = "usage_snapshot"
    input_tokens: int = Field(ge=0)
    cache_read_input_tokens: int = Field(default=0, ge=0)
    cache_creation_input_tokens: int = Field(default=0, ge=0)


class ModelActivity(BaseModel):
    """The model is generating: requesting, streaming content, or
    emitting a tool call."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["model_activity"] = "model_activity"
    activity: ModelActivityKind


class ToolPhase(BaseModel):
    """A local tool task executing on the model's behalf."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["tool_phase"] = "tool_phase"
    phase: ToolPhaseKind
    tool_use_id: str | None = None


class ApiRetry(BaseModel):
    """An explicit provider API retry observation — nothing else is
    heuristically reinterpreted as a retry. It may occur within one backend
    execution attempt and does not increment ``attempt_ordinal``; only a
    Controller-launched retry does."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["api_retry"] = "api_retry"


BackendEvent = (
    UsageSnapshot
    | ModelActivity
    | ToolPhase
    | ApiRetry
)
"""Closed four-kind incremental event set (ADR-0001 §2.2, §3.3).

Additional kinds require a backend contract-version bump; a broad
provider event union was deliberately rejected.
"""


@runtime_checkable
class EventObserver(Protocol):
    """Observer of normalized incremental events.

    Registered observers on a request require the ``stream_events``
    capability; extraction from provider streams moves to the adapter in
    Stage A2 while threshold/timeout policy stays in core.
    """

    def __call__(self, event: BackendEvent) -> None: ...


type ProcessStartedCallback = Callable[[int], None]
"""Called with the backend process identifier when the invocation starts."""


type ProcessMonitorCallback = Callable[[int], str | None]
"""Controller-owned liveness check consulted while an invocation is active.

Called periodically with the process identifier; a non-None return is a
kill reason that terminates the invocation and owns the terminal cause.
"""


@dataclass(frozen=True)
class InvocationRequest:
    """One backend execution attempt — fresh, or continuing a session.

    Session creation and execution are a single operation (ADR-0001
    §2.1): there is no separate start/resume, and continuation is
    ``invoke`` with ``prior_session_ref``. One ``invoke`` is exactly one
    backend execution attempt (ADR-0001 §2.7): the Controller keeps the
    ``invocation_id`` stable across the retries of one logical call and
    increments ``attempt_ordinal`` from 1, so ``attempt_ordinal`` — not
    any turn ordinal — is the replay-identity partner of
    ``invocation_id``. Budget checks, retry scheduling, usage
    aggregation, and replay deduplication are Controller-owned; a
    budget refusal before launch performs no invoke and produces no
    ``Usage``.
    """

    invocation_id: str
    prompt: str
    call_kind: CallKind
    prior_session_ref: HarnessSessionRef | None = None
    structured_output_schema: dict[str, Any] | None = None
    max_turns: int = 5
    provider_options: tuple[ProviderOption, ...] = ()
    tool_policy: ToolPermissionPolicy | None = None
    additional_directories: tuple[Path, ...] = ()
    timeout_seconds: float | None = None
    process_monitor_interval_seconds: float = 1.0
    process_started_callback: ProcessStartedCallback | None = None
    process_monitor_callback: ProcessMonitorCallback | None = None
    event_observers: tuple[EventObserver, ...] = ()
    attempt_ordinal: int = 1
    task_id: str | None = None
    operation_name: str | None = None
    metadata: dict[str, object] | None = None

    def __post_init__(self) -> None:
        """Fail closed on malformed request identity or timing inputs.

        Construction-time contract validation only — the adapter adds
        no further semantics. Mirrors the runner's historical checks
        (blank prompt, max_turns, resume id, monitor interval) so the
        A2 mapping is mechanical.
        """

        if not self.invocation_id.strip():
            raise ValueError("invocation_id must not be blank")

        if not self.prompt.strip():
            raise ValueError("prompt must not be blank")

        if not self.call_kind.strip():
            raise ValueError("call_kind must not be blank")

        if self.attempt_ordinal < 1:
            raise ValueError("attempt_ordinal must be at least 1")

        if self.max_turns < 1:
            raise ValueError("max_turns must be at least 1")

        if self.timeout_seconds is not None and self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive when set")

        if self.process_monitor_interval_seconds <= 0:
            raise ValueError(
                "process_monitor_interval_seconds must be positive",
            )


# ── Usage and artifacts ──


class Usage(BaseModel):
    """Immutable per-backend-attempt measurement (tokens, cost, runtime).

    Distinct from ``budget.BudgetUsage`` (C10): that type is the
    cumulative Controller-owned ledger that sums attempts and counts
    calls, and it stays in ``budget.py`` with that role. ``cost_usd`` is
    provider-reported where available; accounting is None-tolerant.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    cache_read_input_tokens: int = Field(default=0, ge=0)
    cache_creation_input_tokens: int = Field(default=0, ge=0)
    cost_usd: float | None = Field(default=None, ge=0)
    runtime_seconds: float = Field(default=0.0, ge=0)


class ArtifactRef(BaseModel):
    """Per-invocation artifact handles: normalized log plus raw event
    stream (log path + events path, C11)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    log_path: Path
    events_path: Path | None = None


# ── Normalized failure ──


class BackendFailure(BaseModel):
    """Normalized failure with provenance (ADR-0001 §2.2, §2.4).

    ``provider`` is a neutral string (the Claude adapter sets
    ``"claude"``); ``provider_code`` preserves provider-specific codes
    (e.g. ``modelarts.81101``) as provenance. Retry decisions remain
    Controller policy over ``kind``; ``retryable`` is the backend's hint
    when it has one. Raw text survives as provenance only, never as
    control flow.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: FailureKind
    provider: str = Field(min_length=1)
    provider_code: str | None = None
    retryable: bool | None = None
    terminal_reason: str | None = None
    subtype: str | None = None
    stderr_excerpt: str | None = None


# ── Outcomes ──

ExecutionStatus = Literal["completed", "failed", "cancelled"]
"""Terminal statuses only (ADR-0001 §2.2) — there is no ``unsupported``
status: capability gaps are pre-invocation exceptions."""


class ExecutionOutcome(BaseModel):
    """Terminal facts of exactly one backend execution attempt.

    ``usage`` and ``artifacts`` describe only the attempt identified by
    the request's ``invocation_id`` + ``attempt_ordinal`` (ADR-0001
    §2.7) — never an aggregated retry series; aggregation is
    Controller-owned. ``raw_payload`` is diagnostic provenance only and
    never drives control flow.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: ExecutionStatus
    failure: BackendFailure | None = None
    usage: Usage
    num_turns: int | None = Field(default=None, ge=0)
    artifacts: ArtifactRef | None = None
    raw_payload: dict[str, Any] = Field(default_factory=dict)


class InvocationOutcome(BaseModel):
    """``ExecutionOutcome`` plus the resulting session identity, if any
    (ADR-0001 §2.1).

    ``session_ref`` is present when the backend created or continued a
    session; a backend without resumable sessions never returns one.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    execution: ExecutionOutcome
    session_ref: HarnessSessionRef | None = None


# ── Cancellation ──

CancellationState = Literal[
    "terminated",
    "unknown_invocation",
    "already_terminal",
]
"""Cancel is idempotent and observable (ADR-0001 §2.3): cancelling an
unknown, finished, or already-cancelled invocation is a reporting no-op
that returns the last known state."""


class CancellationResult(BaseModel):
    """Report of one idempotent ``cancel`` call.

    ``reason`` is the owner/monitor-supplied terminal cause. A cancelled
    invocation may still carry the SIGTERM-drained final result's usage
    and session metadata, with the cancellation reason owning the
    terminal status.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    invocation_id: str = Field(min_length=1)
    state: CancellationState
    reason: str = Field(min_length=1)


# ── The port ──


@runtime_checkable
class HarnessBackend(Protocol):
    """Synchronous harness backend port, v0 (ADR-0001 §2.1, §2.7, §3.2).

    The operations are exactly ``invoke`` and ``cancel``; ``backend_id``
    and ``capabilities`` are declarations, not operations. One
    ``invoke`` is exactly one backend execution attempt: budget checks,
    retry policy and scheduling, usage aggregation, and replay
    deduplication are Controller-owned and must not be hidden inside an
    adapter. Cancellation targets an active invocation, never a durable
    session. The v0 port is synchronous on purpose: the runtime is
    synchronous and thread-based end to end, and an async port is a
    flag-day rewrite that was explicitly deferred.
    """

    @property
    def backend_id(self) -> BackendId: ...

    @property
    def capabilities(self) -> BackendCapabilities: ...

    def invoke(self, request: InvocationRequest) -> InvocationOutcome: ...

    def cancel(
        self,
        invocation_id: str,
        *,
        reason: str,
    ) -> CancellationResult: ...
