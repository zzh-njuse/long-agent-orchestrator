import json
import os
import queue
import re
import signal
import subprocess
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from long_agent_orchestrator.effort import (
    DEFAULT_CLAUDE_EFFORT,
    ClaudeEffort,
    validate_claude_effort,
)

# Linux commonly limits one execve argument to roughly 128 KiB,
# independently of the much larger aggregate ARG_MAX. Keep large
# prompts out of argv with a conservative safety margin.
_PROMPT_STDIN_THRESHOLD_BYTES = 64 * 1024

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


_PERMISSION_MODES = {
    "default",
    "acceptEdits",
    "plan",
    "bypassPermissions",
}

# Generic rate-limit wording in terminal API error text. Huawei MaaS
# code ModelArts.81101 is matched separately above these markers.
_RATE_LIMIT_MARKERS = (
    "too many requests",
    "rate limited",
    "rate limit exceeded",
)

# A bare "429" must match as a standalone status code, not as digits
# embedded in an unrelated larger number.
_RATE_LIMIT_STATUS_PATTERN = re.compile(r"(?:^|[^0-9])429(?:[^0-9]|$)")


def _is_rate_limited_error_text(error_text: str) -> bool:
    """判断错误文案是否为明确的限流失败。"""

    if any(marker in error_text for marker in _RATE_LIMIT_MARKERS):
        return True

    return _RATE_LIMIT_STATUS_PATTERN.search(error_text) is not None


class ClaudeRunResult(BaseModel):
    """一次 Claude Code 调用的标准化结果。"""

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

    @property
    def failure_kind(self) -> FailureKind | None:
        """将 Claude Code 和华为 MaaS 错误统一分类。"""

        if self.success:
            return None

        if self.timed_out or self.terminal_reason == "timeout":
            return "timeout"

        if self.terminal_reason == "max_turns" or self.subtype == "error_max_turns":
            return "max_turns"

        if self.terminal_reason == "budget_exhausted":
            return "budget_exhausted"

        if self.terminal_reason == "context_guard":
            return "context_limit"

        # Historical idle_timeout remains readable for backward compatibility.
        if self.terminal_reason == "idle_timeout":
            return "idle_timeout"

        if self.terminal_reason == "model_progress_timeout":
            return "model_progress_timeout"

        if self.terminal_reason == "tool_execution_timeout":
            return "tool_execution_timeout"

        error_text = self.error_text

        context_limit_markers = (
            "maximum context length",
            "context length exceeded",
            "prompt length",
            "maximum input length",
            "too many input tokens",
            "request is too large",
        )
        if any(marker in error_text for marker in context_limit_markers):
            return "context_limit"

        # 华为 MaaS Token Plan：无有效套餐或套餐过期
        if "modelarts.81019" in error_text:
            return "api_subscription_invalid"

        # 华为 MaaS Token Plan：套餐被冻结
        if "modelarts.81021" in error_text:
            return "api_account_frozen"

        # 华为 MaaS Token Plan：套餐 Token 额度耗尽
        if "modelarts.81022" in error_text:
            return "api_quota_exhausted"

        # 华为 MaaS Token Plan：账号被禁止使用套餐
        if "modelarts.81023" in error_text:
            return "api_account_blocked"

        # 华为 MaaS Token Plan：RPM、TPM或QPS限流
        if "modelarts.81101" in error_text:
            return "rate_limited"

        if self.terminal_reason == "invalid_json":
            return "invalid_json"

        # Terminal cause dominates incidental history: an invocation can
        # record tool permission denials during its run while still
        # terminating on an API failure. When terminal_reason is
        # "api_error", that terminal failure is the classification cause;
        # the denial history must not override it (real Delta Run 2:
        # terminal api_error "[Too many requests.]" plus an incidental
        # Bash denial was misclassified as permission_denied, suppressing
        # bounded transient retry).
        if self.terminal_reason == "api_error":
            if _is_rate_limited_error_text(error_text):
                return "rate_limited"
            return "api_error"

        # Non-API terminal causes: a recorded tool permission denial
        # remains the terminal failure cause.
        permission_denials = self.raw_response.get("permission_denials")
        if isinstance(permission_denials, list) and permission_denials:
            return "permission_denied"

        if self.exit_code != 0 and not self.raw_response:
            return "process_error"

        return "unknown"


class ClaudeRunner:
    """通过 Claude Code CLI 调用模型。"""

    def __init__(
        self,
        working_directory: Path,
        executable: str = "claude",
        timeout_seconds: float = 300,
    ) -> None:
        self.working_directory = working_directory.resolve()
        self.executable = executable
        self.timeout_seconds = timeout_seconds

        if not self.working_directory.is_dir():
            raise ValueError(f"Working directory does not exist: {self.working_directory}")

    def run(
        self,
        prompt: str,
        *,
        json_schema: dict[str, Any] | None = None,
        max_turns: int = 5,
        timeout_seconds: float | None = None,
        resume_session_id: str | None = None,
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
        event_log_path: Path | None = None,
    ) -> ClaudeRunResult:
        if not prompt.strip():
            raise ValueError("Prompt must not be empty")

        if max_turns < 1:
            raise ValueError("max_turns must be at least 1")

        if resume_session_id is not None and not resume_session_id.strip():
            raise ValueError("resume_session_id must not be blank")

        if process_monitor_interval_seconds <= 0:
            raise ValueError("process_monitor_interval_seconds must be positive")

        effort = validate_claude_effort(effort)

        prompt_via_stdin = (
            len(prompt.encode("utf-8"))
            >= _PROMPT_STDIN_THRESHOLD_BYTES
        )

        command = [
            self.executable,
            "-p",
        ]

        if not prompt_via_stdin:
            command.append(prompt)

        command.extend(
            [
                "--output-format",
                "stream-json" if stream_events else "json",
                "--max-turns",
                str(max_turns),
                "--effort",
                effort,
            ]
        )

        if stream_events:
            command.extend(
                [
                    "--verbose",
                    "--include-partial-messages",
                ]
            )

        if resume_session_id is not None:
            command.extend(["--resume", resume_session_id])

        if json_schema is not None:
            command.extend(
                [
                    "--json-schema",
                    json.dumps(
                        json_schema,
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                ]
            )

        if permission_mode is not None and permission_mode not in _PERMISSION_MODES:
            raise ValueError(f"Unsupported permission mode: {permission_mode}")

        normalized_allowed_tools = tuple(
            tool.strip()
            for tool in (allowed_tools or ())
            if tool.strip()
        )

        normalized_available_tools = (
            tuple(
                tool.strip()
                for tool in available_tools
                if tool.strip()
            )
            if available_tools is not None
            else None
        )

        normalized_additional_directories: tuple[
            Path,
            ...
        ] = ()

        if additional_directories is not None:
            directories: list[
                Path
            ] = []
            seen_directories: set[
                Path
            ] = set()

            for directory in additional_directories:
                candidate = (
                    Path(directory)
                    .expanduser()
                )

                try:
                    resolved = candidate.resolve(
                        strict=True
                    )
                except FileNotFoundError as exc:
                    raise ValueError(
                        "Additional directory does not exist: "
                        f"{candidate}"
                    ) from exc

                if not resolved.is_dir():
                    raise ValueError(
                        "Additional directory is not a directory: "
                        f"{resolved}"
                    )

                if resolved in seen_directories:
                    raise ValueError(
                        "Additional directories must not contain duplicates: "
                        f"{resolved}"
                    )

                seen_directories.add(
                    resolved
                )
                directories.append(
                    resolved
                )

            normalized_additional_directories = tuple(
                directories
            )

        effective_timeout = timeout_seconds if timeout_seconds is not None else self.timeout_seconds

        if permission_mode is not None:
            command.extend(
                [
                    "--permission-mode",
                    permission_mode,
                ]
            )

        if normalized_allowed_tools:
            command.extend(
                [
                    "--allowedTools",
                    ",".join(normalized_allowed_tools),
                ]
            )

        if normalized_available_tools is not None:
            command.extend(
                [
                    "--tools",
                    ",".join(normalized_available_tools),
                ]
            )

        if safe_mode:
            command.append(
                "--safe-mode"
            )

        if normalized_additional_directories:
            command.append(
                "--add-dir"
            )
            command.extend(
                str(directory)
                for directory in (
                    normalized_additional_directories
                )
            )

        started_at = time.monotonic()

        try:
            process = subprocess.Popen(
                command,
                cwd=self.working_directory,
                stdin=(
                    subprocess.PIPE
                    if prompt_via_stdin
                    else None
                ),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
        except OSError as exc:
            duration_seconds = time.monotonic() - started_at

            return ClaudeRunResult(
                exit_code=getattr(exc, "errno", 1) or 1,
                duration_seconds=duration_seconds,
                terminal_reason="process_error",
                subtype="error_process_start",
                errors=[f"Failed to start Claude Code: {exc}"],
                stderr=str(exc),
            )

        if process_started_callback is not None:
            try:
                process_started_callback(process.pid)
            except BaseException:
                self._terminate_process_group(process)
                raise

        deadline = started_at + effective_timeout
        monitor_reason: str | None = None
        timed_out = False

        if stream_events:
            return self._run_stream_json(
                process=process,
                started_at=started_at,
                deadline=deadline,
                effective_timeout=effective_timeout,
                stdin_prompt=prompt if prompt_via_stdin else None,
                process_monitor_callback=process_monitor_callback,
                process_monitor_interval_seconds=(
                    process_monitor_interval_seconds
                ),
                stream_event_callback=stream_event_callback,
                event_log_path=event_log_path,
            )

        if prompt_via_stdin:
            communication_result: list[tuple[str, str]] = []
            communication_errors: list[BaseException] = []

            def communicate_large_prompt() -> None:
                try:
                    communication_result.append(
                        process.communicate(input=prompt)
                    )
                except BaseException as exc:
                    communication_errors.append(exc)

            communication_thread = threading.Thread(
                target=communicate_large_prompt,
                name="claude-stdin-communicate",
                daemon=True,
            )
            communication_thread.start()

            while communication_thread.is_alive():
                remaining = deadline - time.monotonic()

                if remaining <= 0:
                    timed_out = True
                    self._terminate_process_group(process)
                    communication_thread.join(timeout=5)
                    break

                wait_seconds = remaining
                if process_monitor_callback is not None:
                    wait_seconds = min(
                        remaining,
                        process_monitor_interval_seconds,
                    )

                communication_thread.join(
                    timeout=wait_seconds
                )

                if not communication_thread.is_alive():
                    break

                if process_monitor_callback is None:
                    timed_out = True
                    self._terminate_process_group(process)
                    communication_thread.join(timeout=5)
                    break

                try:
                    monitor_reason = (
                        process_monitor_callback(process.pid)
                    )
                except BaseException:
                    self._terminate_process_group(process)
                    communication_thread.join(timeout=5)
                    raise

                if monitor_reason is not None:
                    self._terminate_process_group(process)
                    communication_thread.join(timeout=5)
                    break

            if communication_thread.is_alive():
                duration_seconds = (
                    time.monotonic() - started_at
                )
                return ClaudeRunResult(
                    exit_code=process.returncode or -1,
                    duration_seconds=duration_seconds,
                    terminal_reason="process_error",
                    subtype="error_communication_thread",
                    errors=[
                        "Claude Code communication thread "
                        "did not terminate"
                    ],
                )

            if communication_result:
                stdout, stderr = communication_result[0]
            else:
                stdout, stderr = "", ""

            if (
                communication_errors
                and not timed_out
                and monitor_reason is None
            ):
                duration_seconds = (
                    time.monotonic() - started_at
                )
                communication_error = (
                    communication_errors[0]
                )
                return ClaudeRunResult(
                    exit_code=process.returncode or 1,
                    duration_seconds=duration_seconds,
                    terminal_reason="process_error",
                    subtype="error_communication",
                    errors=[
                        "Claude Code communication failed: "
                        f"{communication_error}"
                    ],
                    stderr=str(communication_error),
                )

        else:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    timed_out = True
                    self._terminate_process_group(process)
                    stdout, stderr = process.communicate()
                    break

                wait_seconds = remaining
                if process_monitor_callback is not None:
                    wait_seconds = min(
                        remaining,
                        process_monitor_interval_seconds,
                    )

                try:
                    stdout, stderr = process.communicate(
                        timeout=wait_seconds
                    )
                    break
                except subprocess.TimeoutExpired:
                    if process_monitor_callback is None:
                        timed_out = True
                        self._terminate_process_group(process)
                        stdout, stderr = process.communicate()
                        break

                    try:
                        monitor_reason = (
                            process_monitor_callback(
                                process.pid
                            )
                        )
                    except BaseException:
                        self._terminate_process_group(process)
                        process.communicate()
                        raise

                    if monitor_reason is not None:
                        self._terminate_process_group(process)
                        stdout, stderr = process.communicate()
                        break

        duration_seconds = time.monotonic() - started_at

        if timed_out:
            return ClaudeRunResult(
                exit_code=process.returncode or -1,
                timed_out=True,
                duration_seconds=duration_seconds,
                terminal_reason="timeout",
                subtype="error_timeout",
                errors=[f"Claude Code exceeded timeout of {effective_timeout} seconds"],
                stderr=stderr,
            )

        if monitor_reason is not None:
            monitor_error = (
                "Claude Code was stopped by the outer process monitor: "
                f"{monitor_reason}"
            )

            # Claude Code can flush a complete JSON result while handling
            # SIGTERM. The outer monitor still owns the terminal reason, but
            # session/turn/usage metadata from that final response remains
            # valuable for recovery and accounting.
            try:
                response = json.loads(stdout)
            except (json.JSONDecodeError, TypeError):
                response = None

            if isinstance(response, dict):
                raw_errors = response.get("errors")
                embedded_errors = (
                    [str(item) for item in raw_errors]
                    if isinstance(raw_errors, list)
                    else []
                )

                structured_output = response.get("structured_output")
                if not isinstance(structured_output, dict):
                    structured_output = None

                usage = response.get("usage")
                if not isinstance(usage, dict):
                    usage = {}

                return ClaudeRunResult(
                    exit_code=process.returncode or -1,
                    duration_seconds=duration_seconds,
                    is_error=True,
                    terminal_reason=monitor_reason,
                    subtype=f"error_{monitor_reason}",
                    session_id=response.get("session_id"),
                    num_turns=response.get("num_turns"),
                    total_cost_usd=float(
                        response.get("total_cost_usd") or 0
                    ),
                    input_tokens=int(
                        usage.get("input_tokens") or 0
                    ),
                    output_tokens=int(
                        usage.get("output_tokens") or 0
                    ),
                    cache_read_input_tokens=int(
                        usage.get("cache_read_input_tokens") or 0
                    ),
                    cache_creation_input_tokens=int(
                        usage.get("cache_creation_input_tokens") or 0
                    ),
                    structured_output=structured_output,
                    result=response.get("result"),
                    errors=[monitor_error, *embedded_errors],
                    stderr=stderr,
                    raw_response=response,
                )

            # If SIGTERM produced no valid Claude JSON, retain the previous
            # behavior and report only the monitor-side failure.
            return ClaudeRunResult(
                exit_code=process.returncode or -1,
                duration_seconds=duration_seconds,
                terminal_reason=monitor_reason,
                subtype=f"error_{monitor_reason}",
                errors=[monitor_error],
                result=stdout or None,
                stderr=stderr,
            )

        try:
            response = json.loads(stdout)
        except json.JSONDecodeError as exc:
            return ClaudeRunResult(
                exit_code=process.returncode,
                duration_seconds=duration_seconds,
                terminal_reason="invalid_json",
                subtype="error_invalid_json",
                errors=[f"Failed to parse Claude Code JSON: {exc}"],
                result=stdout or None,
                stderr=stderr,
            )

        raw_errors = response.get("errors")
        errors = [str(item) for item in raw_errors] if isinstance(raw_errors, list) else []

        structured_output = response.get("structured_output")
        if not isinstance(structured_output, dict):
            structured_output = None

        usage = response.get("usage")
        if not isinstance(usage, dict):
            usage = {}

        return ClaudeRunResult(
            exit_code=process.returncode,
            timed_out=False,
            duration_seconds=duration_seconds,
            is_error=bool(response.get("is_error", False)),
            terminal_reason=response.get("terminal_reason"),
            subtype=response.get("subtype"),
            session_id=response.get("session_id"),
            num_turns=response.get("num_turns"),
            total_cost_usd=float(response.get("total_cost_usd") or 0),
            input_tokens=int(usage.get("input_tokens") or 0),
            output_tokens=int(usage.get("output_tokens") or 0),
            cache_read_input_tokens=int(usage.get("cache_read_input_tokens") or 0),
            cache_creation_input_tokens=int(usage.get("cache_creation_input_tokens") or 0),
            structured_output=structured_output,
            result=response.get("result"),
            errors=errors,
            stderr=stderr,
            raw_response=response,
        )

    def _run_stream_json(
        self,
        *,
        process: subprocess.Popen[str],
        started_at: float,
        deadline: float,
        effective_timeout: float,
        stdin_prompt: str | None,
        process_monitor_callback: Callable[[int], str | None] | None,
        process_monitor_interval_seconds: float,
        stream_event_callback: Callable[[dict[str, Any]], None] | None,
        event_log_path: Path | None,
    ) -> ClaudeRunResult:
        """Consume ``--output-format stream-json`` NDJSON in real time.

        Reads each NDJSON line while the process runs, forwards non-result
        events to ``stream_event_callback`` for progress observation, and writes
        every raw line to ``event_log_path``.  The final ``{"type": "result"}``
        event is captured and normalized into the same ``ClaudeRunResult``
        semantics the JSON path produces, so upper layers are unchanged.
        """

        # The process is always created with stdout/stderr pipes in this path.
        stdout_stream = process.stdout
        stderr_stream = process.stderr
        assert stdout_stream is not None
        assert stderr_stream is not None

        eof = object()
        line_queue: queue.Queue[object] = queue.Queue()

        def _stdout_reader() -> None:
            try:
                for line in stdout_stream:
                    line_queue.put(line)
            finally:
                line_queue.put(eof)

        reader_thread = threading.Thread(
            target=_stdout_reader,
            name="claude-stream-reader",
            daemon=True,
        )
        reader_thread.start()

        stderr_chunks: list[str] = []

        def _stderr_reader() -> None:
            try:
                stderr_chunks.append(stderr_stream.read() or "")
            except (OSError, ValueError):
                stderr_chunks.append("")

        stderr_thread = threading.Thread(
            target=_stderr_reader,
            name="claude-stream-stderr",
            daemon=True,
        )
        stderr_thread.start()

        if stdin_prompt is not None:

            def _stdin_writer() -> None:
                try:
                    if process.stdin is not None:
                        process.stdin.write(stdin_prompt)
                        process.stdin.close()
                except (BrokenPipeError, OSError):
                    pass

            threading.Thread(
                target=_stdin_writer,
                name="claude-stream-stdin",
                daemon=True,
            ).start()

        event_log_handle = None
        if event_log_path is not None:
            event_log_handle = event_log_path.open("w", encoding="utf-8")

        final_result: dict[str, Any] | None = None
        monitor_reason: str | None = None
        timed_out = False
        stopped_early = False

        # Lines that are not individually valid NDJSON events are accumulated so
        # that a legacy pretty-printed multi-line JSON final output can still be
        # reconstructed and parsed once the stream ends.
        legacy_fragments: list[str] = []

        def _record_line(line: str, *, dispatch: bool) -> None:
            nonlocal final_result

            if event_log_handle is not None:
                event_log_handle.write(
                    line if line.endswith("\n") else line + "\n"
                )

            text = line.strip()
            if not text:
                return

            try:
                event = json.loads(text)
            except json.JSONDecodeError:
                legacy_fragments.append(text)
                return

            if not isinstance(event, dict):
                legacy_fragments.append(text)
                return

            if event.get("type") == "result":
                final_result = event
                return

            # Real stream-json tags every line with ``type``.  A JSON object
            # without ``type`` is the legacy single-object final output
            # (``--output-format json``); accept it as the final result so the
            # streaming path stays compatible with non-streaming producers.
            if "type" not in event and (
                "is_error" in event
                or "terminal_reason" in event
                or "result" in event
            ):
                final_result = event
                return

            if dispatch and stream_event_callback is not None:
                stream_event_callback(event)

        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    timed_out = True
                    stopped_early = True
                    self._terminate_process_group(process)
                    break

                wait_seconds = min(
                    process_monitor_interval_seconds,
                    remaining,
                )

                try:
                    item = line_queue.get(timeout=wait_seconds)
                except queue.Empty:
                    if process_monitor_callback is not None:
                        monitor_reason = process_monitor_callback(
                            process.pid
                        )
                        if monitor_reason is not None:
                            stopped_early = True
                            self._terminate_process_group(process)
                            break
                    continue

                if item is eof:
                    break

                _record_line(str(item), dispatch=True)

            # When we stopped the process early (watchdog / wall-clock timeout)
            # Claude may flush a final result event on SIGTERM. Drain the
            # remaining buffered lines so session/turn/usage metadata survives.
            if stopped_early:
                drain_deadline = time.monotonic() + 5.0
                while time.monotonic() < drain_deadline:
                    try:
                        item = line_queue.get(timeout=0.25)
                    except queue.Empty:
                        if process.poll() is not None and line_queue.empty():
                            break
                        continue
                    if item is eof:
                        break
                    _record_line(str(item), dispatch=False)
        except BaseException:
            self._terminate_process_group(process)
            raise
        finally:
            if event_log_handle is not None:
                event_log_handle.close()

        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self._terminate_process_group(process)

        stderr_thread.join(timeout=5)
        stderr = stderr_chunks[0] if stderr_chunks else ""
        duration_seconds = time.monotonic() - started_at

        if final_result is None and legacy_fragments:
            # A legacy producer may pretty-print the final JSON across several
            # lines.  Rejoin the non-NDJSON fragments and attempt one parse so a
            # SIGTERM-flushed or non-streaming output still yields metadata.
            joined = "\n".join(legacy_fragments).strip()
            if joined:
                try:
                    legacy = json.loads(joined)
                except json.JSONDecodeError:
                    legacy = None
                if isinstance(legacy, dict) and (
                    "is_error" in legacy
                    or "terminal_reason" in legacy
                    or "result" in legacy
                ):
                    final_result = legacy

        if timed_out:
            return ClaudeRunResult(
                exit_code=process.returncode or -1,
                timed_out=True,
                duration_seconds=duration_seconds,
                terminal_reason="timeout",
                subtype="error_timeout",
                errors=[
                    f"Claude Code exceeded timeout of {effective_timeout} seconds"
                ],
                stderr=stderr,
            )

        if monitor_reason is not None:
            monitor_error = (
                "Claude Code was stopped by the outer process monitor: "
                f"{monitor_reason}"
            )

            if final_result is not None:
                response = final_result
                raw_errors = response.get("errors")
                embedded_errors = (
                    [str(item) for item in raw_errors]
                    if isinstance(raw_errors, list)
                    else []
                )
                usage = response.get("usage")
                if not isinstance(usage, dict):
                    usage = {}
                structured_output = response.get("structured_output")
                if not isinstance(structured_output, dict):
                    structured_output = None

                return ClaudeRunResult(
                    exit_code=process.returncode or -1,
                    duration_seconds=duration_seconds,
                    is_error=True,
                    terminal_reason=monitor_reason,
                    subtype=f"error_{monitor_reason}",
                    session_id=response.get("session_id"),
                    num_turns=response.get("num_turns"),
                    total_cost_usd=float(
                        response.get("total_cost_usd") or 0
                    ),
                    input_tokens=int(usage.get("input_tokens") or 0),
                    output_tokens=int(usage.get("output_tokens") or 0),
                    cache_read_input_tokens=int(
                        usage.get("cache_read_input_tokens") or 0
                    ),
                    cache_creation_input_tokens=int(
                        usage.get("cache_creation_input_tokens") or 0
                    ),
                    structured_output=structured_output,
                    result=response.get("result"),
                    errors=[monitor_error, *embedded_errors],
                    stderr=stderr,
                    raw_response=response,
                )

            return ClaudeRunResult(
                exit_code=process.returncode or -1,
                duration_seconds=duration_seconds,
                terminal_reason=monitor_reason,
                subtype=f"error_{monitor_reason}",
                errors=[monitor_error],
                stderr=stderr,
            )

        if final_result is None:
            return ClaudeRunResult(
                exit_code=process.returncode,
                duration_seconds=duration_seconds,
                terminal_reason="invalid_json",
                subtype="error_invalid_json",
                errors=[
                    "Claude Code stream ended without a result event"
                ],
                stderr=stderr,
            )

        return self._result_from_stream_result(
            final_result,
            exit_code=process.returncode,
            duration_seconds=duration_seconds,
            stderr=stderr,
        )

    @staticmethod
    def _stream_terminal_reason(response: dict[str, Any]) -> str | None:
        """Normalize a stream ``result`` event to a terminal_reason.

        The stream-json result event does not always carry an explicit
        ``terminal_reason``; derive one that preserves the existing
        ``ClaudeRunResult.failure_kind`` classification semantics.
        """

        explicit = response.get("terminal_reason")
        if isinstance(explicit, str) and explicit:
            return explicit

        if not response.get("is_error", False):
            return "completed"

        subtype = response.get("subtype")
        if subtype == "error_max_turns":
            return "max_turns"

        # Terminal API failures must keep precedence over incidental denial
        # history; classify remaining error results as api_error so the
        # existing rate-limit / permission precedence rules apply.
        return "api_error"

    def _result_from_stream_result(
        self,
        response: dict[str, Any],
        *,
        exit_code: int | None,
        duration_seconds: float,
        stderr: str,
    ) -> ClaudeRunResult:
        raw_errors = response.get("errors")
        errors = (
            [str(item) for item in raw_errors]
            if isinstance(raw_errors, list)
            else []
        )

        structured_output = response.get("structured_output")
        if not isinstance(structured_output, dict):
            structured_output = None

        usage = response.get("usage")
        if not isinstance(usage, dict):
            usage = {}

        return ClaudeRunResult(
            exit_code=exit_code if exit_code is not None else 0,
            timed_out=False,
            duration_seconds=duration_seconds,
            is_error=bool(response.get("is_error", False)),
            terminal_reason=self._stream_terminal_reason(response),
            subtype=response.get("subtype"),
            session_id=response.get("session_id"),
            num_turns=response.get("num_turns"),
            total_cost_usd=float(response.get("total_cost_usd") or 0),
            input_tokens=int(usage.get("input_tokens") or 0),
            output_tokens=int(usage.get("output_tokens") or 0),
            cache_read_input_tokens=int(
                usage.get("cache_read_input_tokens") or 0
            ),
            cache_creation_input_tokens=int(
                usage.get("cache_creation_input_tokens") or 0
            ),
            structured_output=structured_output,
            result=response.get("result"),
            errors=errors,
            stderr=stderr,
            raw_response=response,
        )

    @staticmethod
    def _terminate_process_group(
        process: subprocess.Popen[str],
    ) -> None:
        """终止 Claude Code 以及它启动的子进程。"""

        try:
            os.killpg(process.pid, signal.SIGTERM)
            process.wait(timeout=5)
        except ProcessLookupError:
            return
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
