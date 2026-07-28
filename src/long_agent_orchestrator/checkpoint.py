import os
import subprocess
from pathlib import Path

from long_agent_orchestrator.task_state import PlanStep, TaskState

_GIT_TIMEOUT_SECONDS = 60


class GitCheckpointError(RuntimeError):
    """创建 Git 检查点时发生的错误。"""


def _copy_plan(plan: list[PlanStep]) -> list[PlanStep]:
    return [step.copy() for step in plan]


def _run_git(
    repository_path: str,
    *arguments: str,
) -> str:
    environment = os.environ.copy()
    environment["GIT_TERMINAL_PROMPT"] = "0"

    try:
        completed = subprocess.run(
            ["git", *arguments],
            cwd=repository_path,
            check=False,
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT_SECONDS,
            env=environment,
        )
    except subprocess.TimeoutExpired as exc:
        raise GitCheckpointError(f"Git command timed out: git {' '.join(arguments)}") from exc
    except OSError as exc:
        raise GitCheckpointError(f"Unable to start Git: {exc}") from exc

    if completed.returncode != 0:
        error_text = (
            completed.stderr.strip()
            or completed.stdout.strip()
            or f"Git exited with code {completed.returncode}"
        )

        raise GitCheckpointError(f"git {' '.join(arguments)} failed: {error_text}")

    return completed.stdout.strip()


def _is_git_repository(repository_path: str) -> bool:
    try:
        result = _run_git(
            repository_path,
            "rev-parse",
            "--is-inside-work-tree",
        )
    except GitCheckpointError:
        return False

    return result == "true"


def _working_tree_status(repository_path: str) -> str:
    return _run_git(
        repository_path,
        "status",
        "--porcelain=v1",
        "--untracked-files=all",
    )


def _staged_files(repository_path: str) -> list[str]:
    output = _run_git(
        repository_path,
        "diff",
        "--cached",
        "--name-only",
        "--diff-filter=ACDMRTUXB",
    )

    return sorted({line.strip() for line in output.splitlines() if line.strip()})


def _commit_message(step: PlanStep) -> str:
    normalized_title = " ".join(step["title"].split())
    normalized_title = normalized_title[:72]

    return f"agent({step['step_id']}): {normalized_title}"


def _dependencies_completed(
    step: PlanStep,
    plan: list[PlanStep],
) -> bool:
    statuses = {plan_step["step_id"]: plan_step["status"] for plan_step in plan}

    return all(statuses.get(dependency) == "completed" for dependency in step["dependencies"])


def _blocked(
    state: TaskState,
    message: str,
    *,
    plan: list[PlanStep] | None = None,
    checkpoint_commit: str | None = None,
) -> dict[str, object]:
    update: dict[str, object] = {
        "phase": "blocked",
        "run_status": "blocked",
        "failure_kind": "process_error",
        "last_error": message,
        "consecutive_failures": (state["consecutive_failures"] + 1),
    }

    if plan is not None:
        update["plan"] = plan

    if checkpoint_commit is not None:
        update["checkpoint_commit"] = checkpoint_commit

    return update


def checkpoint_step(state: TaskState) -> dict[str, object]:
    """将已审查通过的当前步骤保存为 Git Commit。"""

    plan = _copy_plan(state["plan"])
    current_step_index = state["current_step_index"]

    if not plan:
        return _blocked(
            state,
            "Checkpoint plan is empty",
            plan=plan,
        )

    if current_step_index < 0 or current_step_index >= len(plan):
        return _blocked(
            state,
            (f"Current step index {current_step_index} is outside the plan range"),
            plan=plan,
        )

    current_step = plan[current_step_index]

    if current_step["status"] != "completed":
        return _blocked(
            state,
            (
                f"Step {current_step['step_id']} cannot be committed "
                f"while its status is {current_step['status']}"
            ),
            plan=plan,
        )

    repository_path = state["repository_path"]

    if not Path(repository_path).is_dir():
        return _blocked(
            state,
            f"Repository path does not exist: {repository_path}",
            plan=plan,
        )

    if not _is_git_repository(repository_path):
        return _blocked(
            state,
            f"Path is not a Git repository: {repository_path}",
            plan=plan,
        )

    try:
        status_before_commit = _working_tree_status(repository_path)
    except GitCheckpointError as exc:
        return _blocked(
            state,
            str(exc),
            plan=plan,
        )

    if not status_before_commit:
        return _blocked(
            state,
            (f"Step {current_step['step_id']} has no Git changes to checkpoint"),
            plan=plan,
        )

    try:
        _run_git(
            repository_path,
            "add",
            "--all",
        )

        staged_files = _staged_files(repository_path)

        if not staged_files:
            return _blocked(
                state,
                (f"Step {current_step['step_id']} produced no staged files"),
                plan=plan,
            )

        _run_git(
            repository_path,
            "commit",
            "--no-gpg-sign",
            "-m",
            _commit_message(current_step),
        )

        checkpoint_commit = _run_git(
            repository_path,
            "rev-parse",
            "HEAD",
        )

        status_after_commit = _working_tree_status(repository_path)
    except GitCheckpointError as exc:
        return _blocked(
            state,
            str(exc),
            plan=plan,
        )

    if status_after_commit:
        return _blocked(
            state,
            ("Git checkpoint was created, but the working tree is not clean afterwards"),
            plan=plan,
            checkpoint_commit=checkpoint_commit,
        )

    next_step_index = current_step_index + 1

    common_update: dict[str, object] = {
        "plan": plan,
        "checkpoint_commit": checkpoint_commit,
        "current_step_index": next_step_index,
        "modified_files": [],
        "consecutive_failures": 0,
        "failure_kind": None,
        "last_error": None,
    }

    if next_step_index >= len(plan):
        return {
            **common_update,
            "phase": "done",
            "run_status": "completed",
        }

    next_step = plan[next_step_index]

    if not _dependencies_completed(next_step, plan):
        return {
            **common_update,
            "phase": "blocked",
            "run_status": "blocked",
            "failure_kind": "unknown",
            "last_error": (f"Dependencies for step {next_step['step_id']} are not completed"),
            "consecutive_failures": 1,
        }

    return {
        **common_update,
        "phase": "execute",
        "run_status": "running",
        "latest_test_summary": None,
        "latest_review_summary": None,
    }
