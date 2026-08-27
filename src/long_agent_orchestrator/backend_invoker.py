"""Neutral Controller-side invoker around the ``HarnessBackend`` port.

Stage A2 (ADR-0001 §2.5, §2.7): the budget checks and the bounded
transient-retry loop of the historical ``budgeted_claude_runner.py``
moved here, retyped onto the neutral port. One ``BackendInvoker.run``
call is one logical Controller call: the ``invocation_id`` stays stable
across its retries while ``attempt_ordinal`` increments from 1, each
retry is exactly one ``HarnessBackend.invoke`` (one backend execution
attempt), a budget refusal before launch performs no invoke and
produces no ``Usage``, and every real returned ``Usage`` is recorded
exactly once. Adapters must not hide retries inside ``invoke``;
``transient_api_retry`` policy stays in core.

``BackendAttemptResult`` is the port-side per-attempt fact record the
Controller consumes (session identity, provider terminal provenance,
result payload). Control-flow facts arrive through the port's typed
fields; ``raw_payload`` keys transport the provider's own final
response payload (result text, structured output) as data, never as a
routing decision. ``BudgetedClaudeRunner`` is retained as the
historical compatibility name for the same class.
"""

import time
import uuid
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Final

from pydantic import BaseModel, Field

from long_agent_orchestrator.backends.registry import (
    DEFAULT_BACKEND_EFFORT,
    DEFAULT_BACKEND_ID,
    resolve_backend,
)
from long_agent_orchestrator.budget import (
    EFFECT_FIRST_LIMITS,
    BudgetDecision,
    BudgetLimits,
    BudgetTracker,
    BudgetUsage,
)
from long_agent_orchestrator.harness_backend import (
    BackendEvent,
    EventObserver,
    FailureKind,
    HarnessBackend,
    HarnessSessionRef,
    InvocationOutcome,
    InvocationRequest,
    ProviderOption,
    ToolPermissionPolicy,
)
from long_agent_orchestrator.run_logger import RunLogger
from long_agent_orchestrator.transient_api_retry import (
    DEFAULT_TRANSIENT_API_RETRY_POLICY,
    TransientApiRetryPolicy,
    is_transient_backend_failure,
)


class BackendAttemptResult(BaseModel):
    """Per-attempt execution facts re-hydrated from one backend outcome.

    Field names intentionally mirror the historical runner result so
    consumers and persisted artifacts keep working unchanged.
    ``failure_kind`` is the adapter's normalized classification of this
    attempt (transported via the port outcome); it is excluded from
    ``model_dump`` so run-log artifacts keep their historical shape.
    """

    exit_code: int
    timed_out: bool = False
    duration_seconds: float

    is_error: bool = True
    terminal_reason: str | None = None
    subtype: str | None = None
    session_id: str | None = None
    num_turns: int | None = None

    total_cost_usd: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0

    structured_output: dict[str, Any] | None = None
    result: str | None = None
    errors: list[str] = Field(default_factory=list)

    stderr: str = ""
    raw_response: dict[str, Any] = Field(default_factory=dict)

    failure_kind: FailureKind | None = Field(
        default=None,
        exclude=True,
    )

    @property
    def success(self) -> bool:
        return (
            self.exit_code == 0
            and not self.timed_out
            and not self.is_error
            and self.terminal_reason == "completed"
        )

    @property
    def error_text(self) -> str:
        """汇总不同位置的错误文本，用于错误码分类。"""

        parts: list[str] = []

        if self.result:
            parts.append(self.result)

        if self.stderr:
            parts.append(self.stderr)

        parts.extend(self.errors)

        raw_error = self.raw_response.get("error")

        if isinstance(raw_error, dict):
            error_code = raw_error.get("code")
            error_message = raw_error.get("message")

            if error_code is not None:
                parts.append(str(error_code))

            if error_message is not None:
                parts.append(str(error_message))

        elif raw_error is not None:
            parts.append(str(raw_error))

        return "\n".join(parts).lower()


def _payload_text(
    payload: dict[str, Any],
    key: str,
) -> str | None:
    value = payload.get(key)
    return value if isinstance(value, str) else None


_TIMEOUT_FAILURE_KINDS: frozenset[FailureKind] = frozenset(
    {
        "timeout",
        "idle_timeout",
        "model_progress_timeout",
        "tool_execution_timeout",
    },
)
"""Every normalized failure kind that represents an actual timeout.

Wall-clock timeout plus the three watchdog policies. The specific
kinds stay distinct (recovery routing keys on them); only the
legacy-compatible ``timed_out`` flag folds them together. Explicit
cancellation is never a timeout.
"""


def _project_attempt_result(
    outcome: InvocationOutcome,
) -> BackendAttemptResult:
    """Project the legacy-compatible attempt view from normalized facts.

    Every control-relevant field derives from ``ExecutionOutcome``
    (status, failure, usage, num_turns) and ``InvocationOutcome
    .session_ref``; ``raw_payload`` may only supply data the neutral
    contract does not model yet (result text, structured output,
    provider error lines) — it can never override status, failure,
    usage, session identity, retry classification, or accounting.
    """

    execution = outcome.execution
    failure = execution.failure
    usage = execution.usage
    payload = (
        execution.raw_payload
        if isinstance(execution.raw_payload, dict)
        else {}
    )
    completed = execution.status == "completed"

    raw_exit_code = payload.get("exit_code")
    exit_code = (
        0
        if completed
        else (
            raw_exit_code
            if isinstance(raw_exit_code, int)
            and not isinstance(raw_exit_code, bool)
            else 1
        )
    )

    raw_errors = payload.get("errors")
    errors = (
        [str(item) for item in raw_errors]
        if isinstance(raw_errors, list)
        else []
    )

    raw_response = payload.get("raw_response")

    structured_output = payload.get("structured_output")

    session_ref = outcome.session_ref

    return BackendAttemptResult(
        exit_code=exit_code,
        timed_out=(
            execution.status != "cancelled"
            and failure is not None
            and failure.kind in _TIMEOUT_FAILURE_KINDS
        ),
        duration_seconds=usage.runtime_seconds,
        is_error=not completed,
        terminal_reason=(
            "completed"
            if completed
            else (
                failure.terminal_reason
                if failure is not None
                else _payload_text(payload, "terminal_reason")
            )
        ),
        subtype=(
            failure.subtype
            if failure is not None
            else _payload_text(payload, "subtype")
        ),
        session_id=(
            session_ref.opaque_id
            if session_ref is not None
            else None
        ),
        num_turns=execution.num_turns,
        total_cost_usd=usage.cost_usd if usage.cost_usd else 0.0,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cache_read_input_tokens=(
            usage.cache_read_input_tokens
        ),
        cache_creation_input_tokens=(
            usage.cache_creation_input_tokens
        ),
        structured_output=(
            structured_output
            if isinstance(structured_output, dict)
            else None
        ),
        result=_payload_text(payload, "result"),
        errors=errors,
        stderr=_payload_text(payload, "stderr") or "",
        raw_response=(
            raw_response
            if isinstance(raw_response, dict)
            else {}
        ),
        failure_kind=failure.kind if failure is not None else None,
    )


class BudgetedRunResult(BaseModel):
    """一次带预算控制的逻辑后端调用结果。"""

    result: BackendAttemptResult
    log_path: Path
    budget_usage: BudgetUsage
    budget_decision: BudgetDecision

    # A3 replay identity (ADR-0001 §2.3/§2.7): the stable logical-call
    # id and the ordinal of the final delivered attempt
    # (``attempt_count``); the terminal-application ledger dedupes on
    # this pair.
    invocation_id: str = ""

    # 一次逻辑调用可能包含多个底层后端执行尝试。
    attempt_count: int = 0
    retry_count: int = 0
    retry_exhausted: bool = False
    log_paths: list[Path] = Field(default_factory=list)
    retry_delays_seconds: list[float] = Field(default_factory=list)

    @property
    def success(self) -> bool:
        return self.result.success


class BackendInvoker:
    """在每次后端执行尝试前后检查预算，并重试瞬时 API 故障。

    The Controller-side retry owner (ADR-0001 §2.7): the stable
    ``invocation_id`` identifies one logical call, every loop pass is
    exactly one ``backend.invoke`` with ``attempt_ordinal`` counting
    from 1, and no retry is hidden inside the adapter.
    """

    def __init__(
        self,
        *,
        working_directory: Path | None = None,
        run_directory: Path,
        limits: BudgetLimits = EFFECT_FIRST_LIMITS,
        usage: BudgetUsage | None = None,
        executable: str = "claude",
        timeout_seconds: float = 300,
        retry_policy: TransientApiRetryPolicy = (
            DEFAULT_TRANSIENT_API_RETRY_POLICY
        ),
        sleep_fn: Callable[[float], None] | None = None,
        backend: HarnessBackend | None = None,
    ) -> None:
        if backend is None:
            if working_directory is None:
                raise ValueError(
                    "working_directory is required when no backend "
                    "is injected"
                )

            backend = resolve_backend(
                DEFAULT_BACKEND_ID,
                working_directory=working_directory,
                run_directory=run_directory,
                executable=executable,
                timeout_seconds=timeout_seconds,
            )

        self.backend = backend
        self.logger = RunLogger(run_directory)
        self.budget = BudgetTracker(
            limits=limits,
            usage=usage,
        )
        self.retry_policy = retry_policy
        self.sleep_fn = sleep_fn

    def restore_usage(self, usage: BudgetUsage) -> None:
        """用持久化状态覆盖当前内存中的预算用量。"""

        self.budget.usage = usage.model_copy(deep=True)

    def _sleep(self, delay_seconds: float) -> None:
        sleep_fn = self.sleep_fn or time.sleep
        sleep_fn(delay_seconds)

    def _budget_exhausted_outcome(
        self,
        *,
        prompt: str,
        decision: BudgetDecision,
        task_id: str | None,
        node_name: str | None,
        metadata: dict[str, object] | None,
        invocation_id: str,
        attempt_count: int,
        log_paths: list[Path],
        retry_delays_seconds: list[float],
        next_attempt: int,
        resume_session_id: str | None,
        previous_log_path: Path | None,
    ) -> BudgetedRunResult:
        result = BackendAttemptResult(
            exit_code=2,
            duration_seconds=0,
            is_error=True,
            terminal_reason="budget_exhausted",
            subtype="error_budget_exhausted",
            errors=decision.reasons,
            failure_kind="budget_exhausted",
        )

        log_path = self.logger.log(
            prompt=prompt,
            result=result,
            task_id=task_id,
            node_name=node_name,
            metadata={
                **(metadata or {}),
                "budget_blocked_before_call": True,
                "budget_usage": {
                    **self.budget.usage.model_dump(),
                    "total_tokens": self.budget.usage.total_tokens,
                },
                "api_attempt": next_attempt,
                "api_max_attempts": self.retry_policy.max_attempts,
                "api_retry_count": max(0, next_attempt - 1),
                "api_retry_delay_before_seconds": None,
                "api_retry_resume_session_id": resume_session_id,
                "api_retry_of_log_path": (
                    str(previous_log_path)
                    if previous_log_path is not None
                    else None
                ),
                "api_call_skipped": True,
            },
        )

        return BudgetedRunResult(
            result=result,
            log_path=log_path,
            budget_usage=self.budget.usage.model_copy(deep=True),
            budget_decision=decision,
            invocation_id=invocation_id,
            attempt_count=attempt_count,
            retry_count=max(0, attempt_count - 1),
            retry_exhausted=False,
            log_paths=list(log_paths),
            retry_delays_seconds=list(retry_delays_seconds),
        )

    def _build_request(
        self,
        *,
        invocation_id: str,
        attempt_number: int,
        prompt: str,
        call_kind: str,
        json_schema: dict[str, Any] | None,
        max_turns: int,
        timeout_seconds: float | None,
        prior_session_ref: HarnessSessionRef | None,
        effort: str,
        permission_mode: str | None,
        allowed_tools: Sequence[str] | None,
        available_tools: Sequence[str] | None,
        safe_mode: bool,
        additional_directories: Sequence[Path] | None,
        task_id: str | None,
        node_name: str | None,
        metadata: dict[str, object] | None,
        process_started_callback: Callable[[int], None] | None,
        process_monitor_callback: (
            Callable[[int], str | None] | None
        ),
        process_monitor_interval_seconds: float,
        event_observers: tuple[EventObserver, ...],
    ) -> InvocationRequest:
        tool_policy: ToolPermissionPolicy | None = None

        if (
            permission_mode is not None
            or allowed_tools
            or available_tools is not None
            or safe_mode
        ):
            tool_policy = ToolPermissionPolicy(
                permission_mode=permission_mode,
                allowed_tools=tuple(allowed_tools or ()),
                available_tools=(
                    tuple(available_tools)
                    if available_tools is not None
                    else None
                ),
                safe_mode=safe_mode,
            )

        return InvocationRequest(
            invocation_id=invocation_id,
            prompt=prompt,
            call_kind=call_kind,
            prior_session_ref=prior_session_ref,
            structured_output_schema=json_schema,
            max_turns=max_turns,
            provider_options=(
                ProviderOption(
                    name="effort",
                    value=effort,
                ),
            ),
            tool_policy=tool_policy,
            additional_directories=tuple(
                additional_directories or (),
            ),
            timeout_seconds=timeout_seconds,
            process_monitor_interval_seconds=(
                process_monitor_interval_seconds
            ),
            process_started_callback=process_started_callback,
            process_monitor_callback=process_monitor_callback,
            event_observers=event_observers,
            attempt_ordinal=attempt_number,
            task_id=task_id,
            operation_name=node_name,
            metadata=metadata,
        )

    def run(
        self,
        prompt: str,
        *,
        call_kind: str = "invocation",
        json_schema: dict[str, Any] | None = None,
        max_turns: int = 5,
        timeout_seconds: float | None = None,
        resume_session_id: str | None = None,
        effort: str = DEFAULT_BACKEND_EFFORT,
        permission_mode: str | None = None,
        allowed_tools: Sequence[str] | None = None,
        available_tools: Sequence[str] | None = None,
        safe_mode: bool = False,
        additional_directories: Sequence[Path] | None = None,
        task_id: str | None = None,
        node_name: str | None = None,
        metadata: dict[str, object] | None = None,
        process_started_callback: Callable[[int], None] | None = None,
        process_monitor_callback: (
            Callable[[int], str | None] | None
        ) = None,
        process_monitor_interval_seconds: float = 1.0,
        stream_events: bool = False,
        event_observer: EventObserver | None = None,
        on_attempt: Callable[[str, int], None] | None = None,
    ) -> BudgetedRunResult:
        invocation_id = uuid.uuid4().hex

        observers: tuple[EventObserver, ...] = ()

        if event_observer is not None:
            observers = (event_observer,)
        elif stream_events:
            # Streaming was requested without an observer: keep the
            # historical stream-json + events-log behavior by
            # registering a no-op observer.
            observers = (_NOOP_EVENT_OBSERVER,)

        attempt_count = 0
        log_paths: list[Path] = []
        retry_delays_seconds: list[float] = []

        current_resume_ref = (
            HarnessSessionRef(
                backend_id=self.backend.backend_id,
                opaque_id=resume_session_id,
            )
            if resume_session_id
            else None
        )
        previous_log_path: Path | None = None

        for attempt_number in range(
            1,
            self.retry_policy.max_attempts + 1,
        ):
            decision_before = self.budget.check()

            if not decision_before.allowed:
                return self._budget_exhausted_outcome(
                    prompt=prompt,
                    decision=decision_before,
                    task_id=task_id,
                    node_name=node_name,
                    metadata=metadata,
                    invocation_id=invocation_id,
                    attempt_count=attempt_count,
                    log_paths=log_paths,
                    retry_delays_seconds=retry_delays_seconds,
                    next_attempt=attempt_number,
                    resume_session_id=(
                        current_resume_ref.opaque_id
                        if current_resume_ref is not None
                        else None
                    ),
                    previous_log_path=previous_log_path,
                )

            delay_before = 0.0

            if attempt_number > 1:
                delay_before = self.retry_policy.delays_seconds[
                    attempt_number - 2
                ]
                self._sleep(delay_before)
                retry_delays_seconds.append(delay_before)

            attempt_metadata: dict[str, object] = {
                **(metadata or {}),
                "api_attempt": attempt_number,
                "api_max_attempts": self.retry_policy.max_attempts,
                "api_retry_count": attempt_number - 1,
                "api_retry_delay_before_seconds": delay_before,
                "api_retry_resume_session_id": (
                    current_resume_ref.opaque_id
                    if current_resume_ref is not None
                    else None
                ),
                "api_retry_of_log_path": (
                    str(previous_log_path)
                    if previous_log_path is not None
                    else None
                ),
            }

            request = self._build_request(
                invocation_id=invocation_id,
                attempt_number=attempt_number,
                prompt=prompt,
                call_kind=call_kind,
                json_schema=json_schema,
                max_turns=max_turns,
                timeout_seconds=timeout_seconds,
                prior_session_ref=current_resume_ref,
                effort=effort,
                permission_mode=permission_mode,
                allowed_tools=allowed_tools,
                available_tools=available_tools,
                safe_mode=safe_mode,
                additional_directories=additional_directories,
                task_id=task_id,
                node_name=node_name,
                metadata=attempt_metadata,
                process_started_callback=process_started_callback,
                process_monitor_callback=process_monitor_callback,
                process_monitor_interval_seconds=(
                    process_monitor_interval_seconds
                ),
                event_observers=observers,
            )

            # A3 replay identity: persisted by the Controller before the
            # backend attempt starts (one entry per execution attempt).
            if on_attempt is not None:
                on_attempt(invocation_id, attempt_number)

            outcome = self.backend.invoke(request)

            execution = outcome.execution

            artifacts = execution.artifacts

            if artifacts is None:
                raise RuntimeError(
                    "backend execution outcome did not carry "
                    "a log artifact"
                )

            log_path = artifacts.log_path

            # Post-review correction (ADR-0001 §2.2): the normalized
            # ``ExecutionOutcome`` fields are the Controller authority.
            # Success, retry classification, usage recording, and
            # resume chaining below consume status / failure / usage /
            # session_ref; ``raw_payload`` supplies only payload data
            # (result text, structured output) through the projection.
            completed = execution.status == "completed"

            attempt = _project_attempt_result(outcome)

            attempt_count += 1
            log_paths.append(log_path)
            previous_log_path = log_path

            self.budget.record_usage(execution.usage)
            decision_after = self.budget.check()

            if completed:
                return BudgetedRunResult(
                    result=attempt,
                    log_path=log_path,
                    budget_usage=(
                        self.budget.usage.model_copy(deep=True)
                    ),
                    budget_decision=decision_after,
                    invocation_id=invocation_id,
                    attempt_count=attempt_count,
                    retry_count=attempt_count - 1,
                    retry_exhausted=False,
                    log_paths=list(log_paths),
                    retry_delays_seconds=list(
                        retry_delays_seconds,
                    ),
                )

            if not is_transient_backend_failure(execution.failure):
                return BudgetedRunResult(
                    result=attempt,
                    log_path=log_path,
                    budget_usage=(
                        self.budget.usage.model_copy(deep=True)
                    ),
                    budget_decision=decision_after,
                    invocation_id=invocation_id,
                    attempt_count=attempt_count,
                    retry_count=attempt_count - 1,
                    retry_exhausted=False,
                    log_paths=list(log_paths),
                    retry_delays_seconds=list(
                        retry_delays_seconds,
                    ),
                )

            if outcome.session_ref is not None:
                current_resume_ref = outcome.session_ref

            if attempt_number == self.retry_policy.max_attempts:
                return BudgetedRunResult(
                    result=attempt,
                    log_path=log_path,
                    budget_usage=(
                        self.budget.usage.model_copy(deep=True)
                    ),
                    budget_decision=decision_after,
                    invocation_id=invocation_id,
                    attempt_count=attempt_count,
                    retry_count=attempt_count - 1,
                    retry_exhausted=True,
                    log_paths=list(log_paths),
                    retry_delays_seconds=list(
                        retry_delays_seconds,
                    ),
                )

        raise RuntimeError("Transient API retry loop exited unexpectedly")


class _NoopEventObserver:
    """Discards every normalized event (streaming without observation)."""

    def __call__(self, event: BackendEvent) -> None:
        del event
        return None


_NOOP_EVENT_OBSERVER: Final = _NoopEventObserver()


# Historical compatibility name: the neutral Controller-side invoker
# was refactored out of ``BudgetedClaudeRunner`` in Stage A2 (ADR-0001
# §2.7); importers under the old name keep working.
BudgetedClaudeRunner = BackendInvoker
