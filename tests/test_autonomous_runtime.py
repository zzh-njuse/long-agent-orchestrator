from pathlib import Path

from long_agent_orchestrator.autonomous_runtime import (
    AutonomousInvocationContext,
)


def test_autonomous_invocation_context_exposes_runtime_paths(
    tmp_path: Path,
) -> None:
    task_directory = tmp_path / "task"
    repository_path = tmp_path / "repository"

    runtime = AutonomousInvocationContext(
        task_directory=task_directory,
        repository_path=repository_path,
        claude_executable="/usr/local/bin/claude",
    )

    assert runtime.task_directory == task_directory
    assert runtime.repository_path == repository_path
    assert runtime.claude_executable == "/usr/local/bin/claude"
    assert runtime.logs_directory == task_directory / "logs"
