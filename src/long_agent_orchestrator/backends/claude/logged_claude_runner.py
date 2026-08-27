from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from long_agent_orchestrator.backends.claude.effort import (
    DEFAULT_CLAUDE_EFFORT,
    ClaudeEffort,
)
from long_agent_orchestrator.backends.claude.process import (
    ClaudeRunner,
    ClaudeRunResult,
)
from long_agent_orchestrator.run_logger import RunLogger


class LoggedClaudeRunner:
    """执行 Claude Code，并自动记录调用结果。"""

    def __init__(
        self,
        *,
        working_directory: Path,
        run_directory: Path,
        executable: str = "claude",
        timeout_seconds: float = 300,
    ) -> None:
        self.runner = ClaudeRunner(
            working_directory=working_directory,
            executable=executable,
            timeout_seconds=timeout_seconds,
        )
        self.logger = RunLogger(run_directory)

    def run(
        self,
        prompt: str,
        *,
        json_schema: dict[str, Any] | None = None,
        max_turns: int = 5,
        timeout_seconds: float | None = None,
        resume_session_id: str | None = None,
        task_id: str | None = None,
        node_name: str | None = None,
        metadata: dict[str, object] | None = None,
        effort: ClaudeEffort = DEFAULT_CLAUDE_EFFORT,
        permission_mode: str | None = None,
        allowed_tools: Sequence[str] | None = None,
        available_tools: Sequence[str] | None = None,
        safe_mode: bool = False,
        additional_directories: Sequence[Path] | None = None,
        process_started_callback: Callable[[int], None] | None = None,
        process_monitor_callback: Callable[[int], str | None] | None = None,
        process_monitor_interval_seconds: float = 1.0,
        stream_events: bool = False,
        stream_event_callback: Callable[[dict[str, Any]], None] | None = None,
    ) -> tuple[ClaudeRunResult, Path]:
        result, log_path, _events_path = self.run_with_artifacts(
            prompt,
            json_schema=json_schema,
            max_turns=max_turns,
            timeout_seconds=timeout_seconds,
            resume_session_id=resume_session_id,
            task_id=task_id,
            node_name=node_name,
            metadata=metadata,
            effort=effort,
            permission_mode=permission_mode,
            allowed_tools=allowed_tools,
            available_tools=available_tools,
            safe_mode=safe_mode,
            additional_directories=additional_directories,
            process_started_callback=process_started_callback,
            process_monitor_callback=process_monitor_callback,
            process_monitor_interval_seconds=process_monitor_interval_seconds,
            stream_events=stream_events,
            stream_event_callback=stream_event_callback,
        )

        return result, log_path

    def run_with_artifacts(
        self,
        prompt: str,
        *,
        json_schema: dict[str, Any] | None = None,
        max_turns: int = 5,
        timeout_seconds: float | None = None,
        resume_session_id: str | None = None,
        task_id: str | None = None,
        node_name: str | None = None,
        metadata: dict[str, object] | None = None,
        effort: ClaudeEffort = DEFAULT_CLAUDE_EFFORT,
        permission_mode: str | None = None,
        allowed_tools: Sequence[str] | None = None,
        available_tools: Sequence[str] | None = None,
        safe_mode: bool = False,
        additional_directories: Sequence[Path] | None = None,
        process_started_callback: Callable[[int], None] | None = None,
        process_monitor_callback: Callable[[int], str | None] | None = None,
        process_monitor_interval_seconds: float = 1.0,
        stream_events: bool = False,
        stream_event_callback: Callable[[dict[str, Any]], None] | None = None,
    ) -> tuple[ClaudeRunResult, Path, Path | None]:
        """Single-attempt run returning the raw event log path as well.

        ``run`` keeps its historical two-tuple signature; the Backend
        adapter (ADR-0001 §2.2, coupling C11) additionally needs the
        per-attempt ``.events.ndjson`` handle for ``ArtifactRef``.
        """

        # Streaming writes the raw event NDJSON while the process runs, so the
        # run identity must be allocated up front and shared with the final log.
        run_id: str | None = None
        created_at: datetime | None = None
        event_log_path: Path | None = None
        if stream_events:
            run_id, created_at, _json_path, event_log_path = (
                self.logger.allocate_run()
            )

        result = self.runner.run(
            prompt,
            json_schema=json_schema,
            max_turns=max_turns,
            timeout_seconds=timeout_seconds,
            resume_session_id=resume_session_id,
            effort=effort,
            permission_mode=permission_mode,
            allowed_tools=allowed_tools,
            available_tools=available_tools,
            safe_mode=safe_mode,
            additional_directories=(
                additional_directories
            ),
            process_started_callback=process_started_callback,
            process_monitor_callback=process_monitor_callback,
            process_monitor_interval_seconds=process_monitor_interval_seconds,
            stream_events=stream_events,
            stream_event_callback=stream_event_callback,
            event_log_path=event_log_path,
        )

        effective_metadata = {
            **(metadata or {}),
            "effort": effort,
        }

        log_path = self.logger.log(
            prompt=prompt,
            result=result,
            task_id=task_id,
            node_name=node_name,
            metadata=effective_metadata,
            run_id=run_id,
            created_at=created_at,
        )

        return result, log_path, event_log_path
