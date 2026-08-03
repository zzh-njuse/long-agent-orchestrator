"""Stage-neutral autonomous Claude invocation control plane.

This module owns invocation-level mechanics shared by Development stages and
future independent Task Auditor calls.

It deliberately does not interpret a model result as a Development Stage
result and does not perform Stage state transitions.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass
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
from long_agent_orchestrator.budgeted_claude_runner import (
    BudgetedRunResult,
)
from long_agent_orchestrator.timeouts import (
    IDLE_ACTIVITY_TIMEOUT_SECONDS,
    WRITE_CLAUDE_TIMEOUT_SECONDS,
)

UtcNowIso = Callable[[], str]
SecondsSince = Callable[[str | None], float | None]
RepositoryLatestMtime = Callable[[Path], float]


@dataclass(
    frozen=True,
    slots=True,
)
class AutonomousInvocationRunResult:
    """Result of one stage-neutral logical model invocation."""

    state: AutonomousState
    outcome: BudgetedRunResult
    context_guard_error: str | None


@dataclass(
    frozen=True,
)
class AutonomousInvocationService:
    """Run Claude while owning only invocation-level runtime state."""

    runtime: AutonomousInvocationContext
    utc_now_iso: UtcNowIso
    seconds_since: SecondsSince
    repository_latest_mtime: RepositoryLatestMtime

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

        context_monitor = (
            runtime.create_context_monitor(
                state
            )
        )

        context_guard_error: (
            str | None
        ) = None

        effective_prompt = prompt.rstrip()

        if capability_prompt is not None:
            effective_prompt += (
                "\n\n"
                + capability_prompt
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

        save_autonomous_state(
            state,
            task_directory,
        )

        def _process_started(
            pid: int,
        ) -> None:
            state.active_call_pid = pid

            save_autonomous_state(
                state,
                task_directory,
            )

        def _process_monitor(
            _pid: int,
        ) -> str | None:
            nonlocal context_guard_error
            nonlocal last_repository_mtime

            observation = (
                context_monitor.poll()
                if context_monitor
                is not None
                else None
            )

            current_repository_mtime = (
                self.repository_latest_mtime(
                    invocation_working_directory
                )
            )

            repository_changed = (
                current_repository_mtime
                > last_repository_mtime
            )

            if (
                observation is None
                and not repository_changed
            ):
                idle_seconds = (
                    self.seconds_since(
                        state.last_activity_at
                    )
                )

                if (
                    idle_seconds is not None
                    and idle_seconds
                    > IDLE_ACTIVITY_TIMEOUT_SECONDS
                ):
                    context_guard_error = (
                        "Claude session idle timeout: "
                        "no activity for "
                        f"{idle_seconds:.0f}s"
                    )

                    save_autonomous_state(
                        state,
                        task_directory,
                    )

                    return "idle_timeout"

                return None

            if repository_changed:
                last_repository_mtime = (
                    current_repository_mtime
                )

            state.last_activity_at = (
                self.utc_now_iso()
            )

            if observation is not None:
                state.latest_request_metric_at = (
                    observation.timestamp
                )
                state.latest_request_model = (
                    observation.model
                )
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

                if (
                    observation.level
                    == "hard_limit"
                ):
                    state.context_guard_triggered_at = (
                        self.utc_now_iso()
                    )
                    state.context_rotation_count += 1

                    context_guard_error = (
                        "Context guard stopped "
                        "the current Claude session at "
                        f"{observation.raw_body_bytes:,} "
                        "request bytes "
                        "(hard limit "
                        f"{state.context_hard_limit_bytes:,})."
                    )

                    save_autonomous_state(
                        state,
                        task_directory,
                    )

                    return "context_guard"

            save_autonomous_state(
                state,
                task_directory,
            )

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
                process_monitor_callback=(
                    _process_monitor
                    if context_monitor
                    is not None
                    else None
                ),
                process_monitor_interval_seconds=(
                    state.context_poll_seconds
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
            state.last_call_completed_at = (
                self.utc_now_iso()
            )
            state.last_call_kind = (
                call_kind
            )

            save_autonomous_state(
                state,
                task_directory,
            )

            raise

        state.segment_count += 1
        state.budget_usage = (
            outcome.budget_usage
        )
        state.latest_log_path = str(
            outcome.log_path
        )
        state.last_result = (
            outcome.result.result or ""
        )[:2000]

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

        state.last_call_completed_at = (
            self.utc_now_iso()
        )
        state.last_call_kind = call_kind
        state.last_call_duration_seconds = (
            outcome.result.duration_seconds
        )
        state.last_call_terminal_reason = (
            outcome.result.terminal_reason
        )
        state.last_call_num_turns = (
            outcome.result.num_turns
        )
        state.last_call_exit_code = (
            outcome.result.exit_code
        )
        state.last_call_attempt_count = (
            outcome.attempt_count
        )
        state.last_call_retry_count = (
            outcome.retry_count
        )
        state.last_call_retry_exhausted = (
            outcome.retry_exhausted
        )
        state.last_call_retry_delays_seconds = list(
            outcome.retry_delays_seconds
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
