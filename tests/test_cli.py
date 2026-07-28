import subprocess
from pathlib import Path

import pytest

from long_agent_orchestrator.cli import (
    _task_directory,
    main,
)
from long_agent_orchestrator.task_store import load_task_state


def _run_git(
    repository_path: Path,
    *arguments: str,
) -> str:
    completed = subprocess.run(
        ["git", *arguments],
        cwd=repository_path,
        check=True,
        capture_output=True,
        text=True,
    )

    return completed.stdout.strip()


def _initialize_repository(
    repository_path: Path,
) -> None:
    repository_path.mkdir()

    _run_git(repository_path, "init")
    _run_git(
        repository_path,
        "config",
        "user.email",
        "cli-test@example.com",
    )
    _run_git(
        repository_path,
        "config",
        "user.name",
        "CLI Test",
    )

    readme_path = repository_path / "README.md"
    readme_path.write_text(
        "# CLI test\n",
        encoding="utf-8",
    )

    _run_git(repository_path, "add", "README.md")
    _run_git(
        repository_path,
        "commit",
        "-m",
        "Initial commit",
    )


def test_task_directory_is_stable_and_safe(
    tmp_path: Path,
) -> None:
    first = _task_directory(
        tmp_path,
        "../中文 task/name",
    )
    second = _task_directory(
        tmp_path,
        "../中文 task/name",
    )

    assert first == second
    assert first.parent == tmp_path / "tasks"
    assert ".." not in first.name
    assert "/" not in first.name


def test_load_task_state_returns_none_for_missing_database(
    tmp_path: Path,
) -> None:
    result = load_task_state(
        task_id="missing-task",
        database_path=tmp_path / "missing.sqlite3",
    )

    assert result is None


def test_cli_start_rejects_dirty_repository(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repository_path = tmp_path / "repository"
    _initialize_repository(repository_path)

    (repository_path / "dirty.txt").write_text(
        "uncommitted\n",
        encoding="utf-8",
    )

    exit_code = main(
        [
            "start",
            "--task-id",
            "dirty-task",
            "--repository",
            str(repository_path),
            "--description",
            "测试任务",
            "--state-root",
            str(tmp_path / "state"),
        ]
    )

    captured = capsys.readouterr()

    assert exit_code == 2
    assert "clean Git working tree" in captured.err


def test_cli_resume_requires_existing_task(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    exit_code = main(
        [
            "resume",
            "--task-id",
            "missing-task",
            "--state-root",
            str(tmp_path / "state"),
        ]
    )

    captured = capsys.readouterr()

    assert exit_code == 2
    assert "Task does not exist" in captured.err


def test_cli_retry_requires_existing_task(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    exit_code = main(
        [
            "retry",
            "--task-id",
            "missing-retry-task",
            "--state-root",
            str(tmp_path / "state"),
        ]
    )

    captured = capsys.readouterr()

    assert exit_code == 2
    assert "Task does not exist" in captured.err
