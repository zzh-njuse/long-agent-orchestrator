"""Stage-neutral autonomous Claude invocation control plane.

This module owns invocation-level mechanics shared by Development stages and
future independent Task Auditor calls.

It deliberately does not interpret a model result as a Development Stage
result and does not perform Stage state transitions.

Progress Monitor V1
-------------------
Liveness is no longer derived from repository mtime or context metrics alone.
The Claude invocation runs with real-time ``stream-json`` output; a centralized
allowlist classifier turns trusted stream events (plus the repository watcher
and genuinely new provider request metrics) into actor-aware forward progress.
Two separate timeouts apply:

* ``model_progress_timeout`` — only while the MODEL actor is active;
* ``tool_execution_timeout`` — only while the TOOL actor is active.

Context Guard remains a distinct context-capacity concern and is never required
for liveness.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from long_agent_orchestrator.autonomous_environment_capabilities import (
    render_environment_capabilities_prompt,
)
from long_agent_orchestrator.autonomous_runtime import (
    AutonomousInvocationContext,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    save_autonomous_state,
)
from long_agent_orchestrator.backend_invoker import (
    BudgetedRunResult,
)
from long_agent_orchestrator.backends.resume_guard import (
    ensure_backend_resume_compatibility,
)
from long_agent_orchestrator.context_guard import (
    UsageContextMonitor,
)
from long_agent_orchestrator.harness_backend import (
    BackendEvent,
    UsageSnapshot,
)
from long_agent_orchestrator.progress_monitor import (
    RuntimeProgressState,
)
from long_agent_orchestrator.timeouts import (
    MODEL_PROGRESS_TIMEOUT_SECONDS,
    TOOL_EXECUTION_TIMEOUT_SECONDS,
    WRITE_CLAUDE_TIMEOUT_SECONDS,
)

UtcNowIso = Callable[[], str]
SecondsSince = Callable[[str | None], float | None]
RepositoryLatestMtime = Callable[[Path], float]
Clock = Callable[[], float]

# Progress telemetry is persisted at a bounded cadence (and always on lifecycle
# transitions) so high-frequency thinking/text deltas do not rewrite
# autonomous-state.json per token.
PROGRESS_PERSIST_INTERVAL_SECONDS = 5.0


@dataclass(
    frozen=True,
    slots=True,
)
class AutonomousInvocationRunResult:
    """Result of one stage-neutral logical model invocation."""

    state: AutonomousState
    outcome: BudgetedRunResult
    context_guard_error: str | None


def terminal_attempt_key(
    invocation_id: str,
    attempt_ordinal: int,
) -> str:
    """Persisted ledger key for one applied terminal attempt."""

    return f"{invocation_id}#{attempt_ordinal}"


def apply_invocation_terminal(
    state: AutonomousState,
    *,
    outcome: BudgetedRunResult,
    call_kind: str,
    utc_now_iso: UtcNowIso,
) -> bool:
    """Apply one terminal delivery of a backend invocation.

    First delivery wins for the **task lifetime** (ADR-0001 §2.3,
    post-review correction): the persisted ``applied_terminal_attempts``
    ledger holds every applied ``(invocation_id, attempt_ordinal)``
    key, so a duplicate is rejected however many other terminals were
    applied in between and across state reloads — not only adjacent
    repeats. A rejected delivery is recorded as replay evidence only:
    no state transition or budget entry is applied twice. The logical
    call identity keys the delivery, with ordinal ``0`` for a
    budget-refusal terminal that followed no real attempt, so refusals
    dedupe too. Outcomes without an invocation identity (legacy test
    fakes) keep the pre-A3 always-apply behavior. Returns ``True``
    when the delivery was applied, ``False`` for a replay.
    """

    # ``getattr`` mirrors the historical duck-typed outcome access so
    # test fakes without the A3 field keep the pre-A3 application
    # behavior (applied, no ledger keys recorded).
    invocation_id = getattr(outcome, "invocation_id", "")
    attempt_ordinal = outcome.attempt_count

    keyed = bool(invocation_id)

    if keyed:
        key = terminal_attempt_key(invocation_id, attempt_ordinal)

        if key in state.applied_terminal_attempts:
            state.terminal_replay_count += 1
            return False

        state.applied_terminal_attempts.append(key)

    # Compatibility mirror only — never the dedup authority.
    state.last_terminal_invocation_id = (
        invocation_id if keyed else None
    )
    state.last_terminal_attempt_ordinal = (
        attempt_ordinal if keyed else None
    )

    state.segment_count += 1
    state.budget_usage = outcome.budget_usage
    state.latest_log_path = str(outcome.log_path)
    state.last_result = (outcome.result.result or "")[:2000]

    state.active_call = False
    state.active_call_pid = None
    state.active_call_kind = None
    state.active_context_guard_level = None
    state.active_resume_session_id = None
    state.active_claude_executable = None
    state.orchestrator_pid = None
    state.active_invocation_id = None
    state.active_attempt_ordinal = 0

    state.last_call_completed_at = utc_now_iso()
    state.last_call_kind = call_kind
    state.last_call_duration_seconds = (
        outcome.result.duration_seconds
    )
    state.last_call_terminal_reason = (
        outcome.result.terminal_reason
    )
    state.last_call_failure_kind = getattr(
        outcome.result,
        "failure_kind",
        None,
    )
    state.last_call_subtype = getattr(
        outcome.result,
        "subtype",
        None,
    )
    state.last_call_num_turns = outcome.result.num_turns
    state.last_call_exit_code = outcome.result.exit_code
    state.last_call_attempt_count = outcome.attempt_count
    state.last_call_retry_count = outcome.retry_count
    state.last_call_retry_exhausted = outcome.retry_exhausted
    state.last_call_retry_delays_seconds = list(
        outcome.retry_delays_seconds
    )

    return True


@dataclass(frozen=True)
class AutonomousInvocationService:
    """Run Claude while owning only invocation-level runtime state."""

    runtime: AutonomousInvocationContext
    utc_now_iso: UtcNowIso
    seconds_since: SecondsSince
    repository_latest_mtime: RepositoryLatestMtime
    # Actor-aware timeout policy. Injectable for deterministic tests.
    model_progress_timeout_seconds: float = (
        MODEL_PROGRESS_TIMEOUT_SECONDS
    )
    tool_execution_timeout_seconds: float = (
        TOOL_EXECUTION_TIMEOUT_SECONDS
    )
    progress_persist_interval_seconds: float = (
        PROGRESS_PERSIST_INTERVAL_SECONDS
    )
    clock: Clock = field(default=time.monotonic)

    def _sync_progress_to_state(
        self,
        state: AutonomousState,
        progress: RuntimeProgressState,
    ) -> None:
        """Copy in-memory progress telemetry onto the persisted state model."""

        state.progress_active_actor = progress.active_actor
        state.progress_sequence = progress.progress_sequence
        state.stream_event_sequence = progress.stream_event_sequence
        state.last_progress_at = progress.last_progress_at
        state.last_progress_type = progress.last_progress_type
        state.active_tool_use_ids = progress.active_tool_use_ids()
        state.tool_phase_started_at = progress.tool_phase_started_at

        # Keep the historical activity marker meaningful for status display.
        if progress.last_progress_at is not None:
            state.last_activity_at = progress.last_progress_at

    def run(
        self,
        *,
        state: AutonomousState,
        max_turns: int,
        prompt: str,
        call_kind: str,
        resume_session_id: str | None = None,
        json_schema: dict[str, Any] | None = None,
        permission_mode: str | None = None,
        allowed_tools: Sequence[str] | None = None,
        available_tools: Sequence[str] | None = None,
        safe_mode: bool = False,
        additional_directories: Sequence[Path] | None = None,
        include_environment_capabilities: bool = True,
        working_directory: Path | None = None,
        node_name: str = "autonomous_invocation",
        post_capability_prompt: str | None = None,
        metadata: dict[str, object] | None = None,
        before_active_call: Callable[[], None] | None = None,
    ) -> AutonomousInvocationRunResult:
        """Execute one model call without applying Development Stage semantics."""

        if not call_kind.strip():
            raise ValueError(
                "call_kind must not be blank"
            )

        # A3 resume guard (ADR-0001 §2.6): an incompatible persisted
        # backend identity fails closed here — before the capability
        # probe, before any state write, and before any invocation.
        ensure_backend_resume_compatibility(
            backend_id=state.backend_id,
            backend_contract_version=(
                state.backend_contract_version
            ),
        )

        from long_agent_orchestrator.operator_intervention_delivery import (
            PreparedOperatorGuidanceDelivery,
            complete_operator_guidance_delivery,
            prepare_operator_guidance_delivery,
        )

        operator_guidance_delivery: (
            PreparedOperatorGuidanceDelivery
            | None
        ) = None

        runtime = self.runtime
        task_directory = (
            runtime.task_directory
        )
        repository_path = (
            runtime.repository_path
        )
        claude_executable = (
            runtime.claude_executable
        )
        invocation_working_directory = (
            repository_path
            if working_directory is None
            else working_directory
        )

        capability_prompt: str | None = None

        if include_environment_capabilities:
            current_capabilities = (
                runtime
                .probe_environment_capabilities()
            )

            previous_capabilities = (
                state.environment_capabilities
                .model_copy(
                    deep=True
                )
                if (
                    state.environment_capabilities
                    is not None
                )
                else None
            )

            state.previous_environment_capabilities = (
                previous_capabilities
            )
            state.environment_capabilities = (
                current_capabilities
            )
            state.environment_capabilities_updated_at = (
                self.utc_now_iso()
            )

            # Persist newly observed environment facts even if runner creation
            # or process startup later fails.
            save_autonomous_state(
                state,
                task_directory,
            )

            capability_prompt = (
                render_environment_capabilities_prompt(
                    current_capabilities,
                    previous_capabilities,
                )
            )

        runner = (
            runtime.create_runner(
                state
            )
            if working_directory is None
            else runtime.create_runner(
                state,
                working_directory=(
                    invocation_working_directory
                ),
            )
        )

        last_repository_mtime = (
            self.repository_latest_mtime(
                invocation_working_directory
            )
        )

        # Context Guard stays a separate context-capacity concern. It may be
        # unavailable; liveness must never depend on it.
        context_monitor = (
            runtime.create_context_monitor(
                state
            )
        )

        # Actor-aware forward-progress state for this invocation.
        progress = RuntimeProgressState(
            utc_now_iso=self.utc_now_iso,
            clock=self.clock,
        )
        last_progress_persist_mono = self.clock()

        context_guard_error: (
            str | None
        ) = None

        effective_prompt = prompt.rstrip()

        if capability_prompt is not None:
            effective_prompt += (
                "\n\n"
                + capability_prompt
            )

        # Node-specific protocol text is intentionally appended later,
        # after human guidance, so a node's authoritative structured
        # protocol remains the final prompt section.

        if before_active_call is not None:
            before_active_call()

        state.active_call_sequence += 1
        state.active_call = True
        state.active_call_kind = (
            call_kind
        )
        state.active_call_started_at = (
            self.utc_now_iso()
        )
        state.last_activity_at = (
            self.utc_now_iso()
        )
        state.active_call_pid = None
        state.active_resume_session_id = (
            resume_session_id
        )
        state.active_claude_executable = (
            claude_executable
        )
        state.orchestrator_pid = (
            os.getpid()
        )
        state.active_context_guard_level = (
            None
        )

        # Anchor the MODEL actor at invocation start so a completely silent
        # invocation still times out under the model progress policy.
        progress.mark_invocation_started()
        self._sync_progress_to_state(state, progress)

        save_autonomous_state(
            state,
            task_directory,
        )

        operator_guidance_delivery = (
            prepare_operator_guidance_delivery(
                task_directory=task_directory,
                state=state,
                call_sequence=(
                    state.active_call_sequence
                ),
                call_kind=call_kind,
                attempted_at=(
                    self.utc_now_iso()
                ),
            )
        )

        if operator_guidance_delivery is not None:
            effective_prompt += (
                "\n\n"
                + operator_guidance_delivery.prompt
            )

        if (
            post_capability_prompt
            is not None
            and post_capability_prompt.strip()
        ):
            effective_prompt += (
                "\n\n"
                + post_capability_prompt.rstrip()
            )

        def _maybe_persist_progress(force: bool = False) -> None:
            nonlocal last_progress_persist_mono

            now_mono = self.clock()
            elapsed = (
                now_mono - last_progress_persist_mono
            )
            if not force and (
                elapsed
                < self.progress_persist_interval_seconds
            ):
                return

            self._sync_progress_to_state(state, progress)
            save_autonomous_state(
                state,
                task_directory,
            )
            last_progress_persist_mono = now_mono

        def _process_started(
            pid: int,
        ) -> None:
            state.active_call_pid = pid

            save_autonomous_state(
                state,
                task_directory,
            )

        def _on_attempt_started(
            invocation_id: str,
            attempt_ordinal: int,
        ) -> None:
            # A3 replay identity (ADR-0001 §2.3/§2.7): persisted before
            # the backend attempt starts — one entry per attempt.
            state.active_invocation_id = invocation_id
            state.active_attempt_ordinal = attempt_ordinal

            save_autonomous_state(
                state,
                task_directory,
            )

        def _on_backend_event(
            event: BackendEvent,
        ) -> None:
            previous_actor = progress.active_actor
            previous_tool_count = len(
                progress.active_tool_ids
            )

            progress.observe_backend_event(event)

            # Provider-agnostic context-size signal (3.6 generalization):
            # feed per-request model usage to the usage-based monitor.
            # A usage snapshot is a metric, never a liveness signal.
            if (
                isinstance(event, UsageSnapshot)
                and isinstance(
                    context_monitor,
                    UsageContextMonitor,
                )
            ):
                context_monitor.observe_snapshot(event)

            lifecycle_changed = (
                progress.active_actor != previous_actor
                or len(progress.active_tool_ids)
                != previous_tool_count
            )

            _maybe_persist_progress(force=lifecycle_changed)

        def _process_monitor(
            _pid: int,
        ) -> str | None:
            nonlocal context_guard_error
            nonlocal last_repository_mtime

            # 1. Context Guard (context capacity) — optional, never required
            #    for liveness.
            observation = (
                context_monitor.poll()
                if context_monitor
                is not None
                else None
            )

            if observation is not None:
                state.latest_request_metric_at = (
                    observation.timestamp
                )
                state.latest_request_model = (
                    observation.model
                )
                if observation.total_context_tokens is not None:
                    # Usage-based (provider-agnostic) source: token telemetry.
                    state.latest_request_input_tokens = (
                        observation.input_tokens
                    )
                    state.latest_request_cache_read_input_tokens = (
                        observation.cache_read_input_tokens
                    )
                    state.latest_request_cache_creation_input_tokens = (
                        observation.cache_creation_input_tokens
                    )
                    state.latest_request_total_context_tokens = (
                        observation.total_context_tokens
                    )
                else:
                    # Shim file-tail source: byte telemetry.
                    state.latest_request_body_bytes = (
                        observation
                        .raw_body_bytes
                    )
                    state.latest_request_messages_bytes = (
                        observation
                        .messages_bytes
                    )
                    state.latest_request_tools_bytes = (
                        observation.tools_bytes
                    )
                state.context_guard_level = (
                    observation.level
                )
                state.active_context_guard_level = (
                    observation.level
                )

                # A genuinely new provider request metric is a distinct strong
                # trusted signal. Repeated identical metrics are deduplicated by
                # signature and do not refresh progress.
                signature = (
                    f"{observation.timestamp}:"
                    f"{observation.raw_body_bytes}:"
                    f"{observation.total_context_tokens}"
                )
                progress.observe_request_sent(signature)

                if (
                    observation.level
                    == "hard_limit"
                ):
                    state.context_guard_triggered_at = (
                        self.utc_now_iso()
                    )
                    state.context_rotation_count += 1

                    if observation.total_context_tokens is not None:
                        context_guard_error = (
                            "Context guard stopped "
                            "the current Claude session at "
                            f"{observation.total_context_tokens:,} "
                            "context tokens "
                            "(hard limit "
                            f"{state.context_hard_limit_tokens:,})."
                        )
                    else:
                        context_guard_error = (
                            "Context guard stopped "
                            "the current Claude session at "
                            f"{observation.raw_body_bytes:,} "
                            "request bytes "
                            "(hard limit "
                            f"{state.context_hard_limit_bytes:,})."
                        )

                    self._sync_progress_to_state(
                        state,
                        progress,
                    )
                    save_autonomous_state(
                        state,
                        task_directory,
                    )

                    return "context_guard"

            # 2. Repository change remains ONE trusted signal, but it no longer
            #    defines liveness and never resets the absolute tool deadline.
            current_repository_mtime = (
                self.repository_latest_mtime(
                    invocation_working_directory
                )
            )

            if (
                current_repository_mtime
                > last_repository_mtime
            ):
                last_repository_mtime = (
                    current_repository_mtime
                )
                progress.observe_repository_changed()

            # 3. Actor-aware watchdog. Only trusted forward progress (or the
            #    lack of it) can terminate the invocation; PID liveness is never
            #    consulted.
            watchdog_reason = progress.evaluate_timeouts(
                model_progress_timeout_seconds=(
                    self.model_progress_timeout_seconds
                ),
                tool_execution_timeout_seconds=(
                    self.tool_execution_timeout_seconds
                ),
            )

            if watchdog_reason is not None:
                self._sync_progress_to_state(
                    state,
                    progress,
                )
                save_autonomous_state(
                    state,
                    task_directory,
                )
                return watchdog_reason

            _maybe_persist_progress(force=False)
            return None

        effective_metadata: dict[
            str,
            object,
        ] = {
            **(metadata or {}),
            "call_kind": call_kind,
            "active_call_sequence": (
                state.active_call_sequence
            ),
            "resume_session_id": (
                resume_session_id
            ),
            "structured_output_enabled": (
                json_schema is not None
            ),
            "environment_capabilities_included": (
                include_environment_capabilities
            ),
            "safe_mode": safe_mode,
            "additional_directories": [
                str(directory)
                for directory in (
                    additional_directories
                    or ()
                )
            ],
        }

        try:
            outcome = runner.run(
                effective_prompt,
                call_kind=call_kind,
                json_schema=json_schema,
                max_turns=max_turns,
                resume_session_id=(
                    resume_session_id
                ),
                effort=state.effort,
                permission_mode=(
                    permission_mode
                ),
                allowed_tools=allowed_tools,
                available_tools=available_tools,
                safe_mode=safe_mode,
                additional_directories=(
                    additional_directories
                ),
                task_id=state.task_id,
                node_name=node_name,
                timeout_seconds=(
                    WRITE_CLAUDE_TIMEOUT_SECONDS
                ),
                metadata=(
                    effective_metadata
                ),
                process_started_callback=(
                    _process_started
                ),
                # The progress watchdog always runs, independent of Context
                # Guard availability.
                process_monitor_callback=(
                    _process_monitor
                ),
                process_monitor_interval_seconds=(
                    state.context_poll_seconds
                ),
                stream_events=True,
                event_observer=(
                    _on_backend_event
                ),
                on_attempt=(
                    _on_attempt_started
                ),
            )
        except BaseException:
            state.active_call = False
            state.active_call_pid = None
            state.active_call_kind = None
            state.active_context_guard_level = (
                None
            )
            state.active_resume_session_id = (
                None
            )
            state.active_claude_executable = (
                None
            )
            state.orchestrator_pid = None
            state.active_invocation_id = None
            state.active_attempt_ordinal = 0
            state.last_call_completed_at = (
                self.utc_now_iso()
            )
            state.last_call_kind = (
                call_kind
            )

            progress.mark_invocation_finished()
            self._sync_progress_to_state(
                state,
                progress,
            )

            save_autonomous_state(
                state,
                task_directory,
            )

            raise

        if operator_guidance_delivery is not None:
            complete_operator_guidance_delivery(
                task_directory=task_directory,
                state=state,
                prepared=(
                    operator_guidance_delivery
                ),
                completed_at=(
                    self.utc_now_iso()
                ),
            )

            # Guidance delivery is now complete, but the INT identity
            # remains active as the Autonomy Epoch authority. Subsequent
            # model calls observe the completion artifact and do not
            # receive the guidance again.

        # A3: apply the terminal delivery through the first-wins ledger
        # — a duplicate delivery of the same attempt is replay evidence
        # only (no second state transition or budget entry).
        apply_invocation_terminal(
            state,
            outcome=outcome,
            call_kind=call_kind,
            utc_now_iso=self.utc_now_iso,
        )

        progress.mark_invocation_finished()
        self._sync_progress_to_state(
            state,
            progress,
        )

        save_autonomous_state(
            state,
            task_directory,
        )

        return AutonomousInvocationRunResult(
            state=state,
            outcome=outcome,
            context_guard_error=(
                context_guard_error
            ),
        )
