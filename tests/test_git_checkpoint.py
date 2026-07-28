import subprocess
from pathlib import Path
from typing import cast

from long_agent_orchestrator.checkpoint import checkpoint_step
from long_agent_orchestrator.task_state import (
    PlanStep,
    TaskState,
    create_initial_task_state,
)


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


def _initialize_repository(tmp_path: Path) -> None:
    _run_git(tmp_path, "init")
    _run_git(
        tmp_path,
        "config",
        "user.email",
        "test@example.com",
    )
    _run_git(
        tmp_path,
        "config",
        "user.name",
        "Test User",
    )

    readme_path = tmp_path / "README.md"
    readme_path.write_text(
        "# Test repository\n",
        encoding="utf-8",
    )

    _run_git(tmp_path, "add", "README.md")
    _run_git(tmp_path, "commit", "-m", "Initial commit")


def _create_checkpoint_state(
    tmp_path: Path,
    *,
    include_second_step: bool,
) -> TaskState:
    state = create_initial_task_state(
        task_id="checkpoint-001",
        repository_path=str(tmp_path),
        task_description="实现并提交 answer 函数",
        base_commit=_run_git(tmp_path, "rev-parse", "HEAD"),
    )
    state["phase"] = "checkpoint"
    state["run_status"] = "running"
    state["modified_files"] = ["generated.py"]
    state["latest_test_summary"] = "Step step-001 verification: PASS"
    state["latest_review_summary"] = "Step step-001 review: APPROVED"
    state["plan"] = [
        {
            "step_id": "step-001",
            "title": "实现 answer 函数",
            "description": "创建 generated.py。",
            "target_files": ["generated.py"],
            "acceptance_criteria": [
                "answer 函数返回 42",
            ],
            "verification_commands": [
                'python -c "from generated import answer"',
            ],
            "dependencies": [],
            "status": "completed",
            "attempts": 1,
            "max_attempts": 3,
        }
    ]

    if include_second_step:
        state["plan"].append(
            {
                "step_id": "step-002",
                "title": "增加 answer 测试",
                "description": "增加自动化测试。",
                "target_files": ["tests/test_generated.py"],
                "acceptance_criteria": [
                    "answer 测试通过",
                ],
                "verification_commands": ["pytest"],
                "dependencies": ["step-001"],
                "status": "pending",
                "attempts": 0,
                "max_attempts": 3,
            }
        )

    return state


def test_checkpoint_step_commits_and_advances(
    tmp_path: Path,
) -> None:
    _initialize_repository(tmp_path)

    generated_path = tmp_path / "generated.py"
    generated_path.write_text(
        """def answer() -> int:
    return 42
""",
        encoding="utf-8",
    )

    state = _create_checkpoint_state(
        tmp_path,
        include_second_step=True,
    )

    result = checkpoint_step(state)

    head_commit = _run_git(tmp_path, "rev-parse", "HEAD")
    commit_subject = _run_git(
        tmp_path,
        "log",
        "-1",
        "--pretty=%s",
    )

    assert result["phase"] == "execute"
    assert result["run_status"] == "running"
    assert result["current_step_index"] == 1

    assert result["checkpoint_commit"] == head_commit
    assert commit_subject == ("agent(step-001): 实现 answer 函数")

    result_plan = cast(list[PlanStep], result["plan"])

    assert result_plan[0]["status"] == "completed"
    assert result_plan[1]["status"] == "pending"
    assert result["modified_files"] == []

    assert result["latest_test_summary"] is None
    assert result["latest_review_summary"] is None
    assert result["failure_kind"] is None
    assert result["last_error"] is None

    assert _run_git(tmp_path, "status", "--short") == ""


def test_checkpoint_step_finishes_final_step(
    tmp_path: Path,
) -> None:
    _initialize_repository(tmp_path)

    generated_path = tmp_path / "generated.py"
    generated_path.write_text(
        "VALUE = 42\n",
        encoding="utf-8",
    )

    state = _create_checkpoint_state(
        tmp_path,
        include_second_step=False,
    )

    result = checkpoint_step(state)

    assert result["phase"] == "done"
    assert result["run_status"] == "completed"
    assert result["current_step_index"] == 1
    assert result["checkpoint_commit"] == _run_git(
        tmp_path,
        "rev-parse",
        "HEAD",
    )
    assert result["modified_files"] == []


def test_checkpoint_step_blocks_when_no_changes_exist(
    tmp_path: Path,
) -> None:
    _initialize_repository(tmp_path)

    state = _create_checkpoint_state(
        tmp_path,
        include_second_step=False,
    )

    result = checkpoint_step(state)

    assert result["phase"] == "blocked"
    assert result["run_status"] == "blocked"
    assert result["failure_kind"] == "process_error"

    last_error = result["last_error"]

    assert isinstance(last_error, str)
    assert "no Git changes" in last_error
