"""2.5 步骤 B：autonomous-apply-requirements CLI 钉死测试（D3 子裁决 ①）。

钉死：触发形态 = 专用命令，Controller 主锁下执行，仅
HUMAN_REQUIRED(requirement_revision_required) 可用；显式完整源集
（--requirement-file/--requirement-reference，与 bootstrap 同形）；
成功后不自动继续、要求人显式 autonomous-resume；全程无模型调用。
"""

import json
import subprocess
from pathlib import Path

import pytest

from long_agent_orchestrator.audit_runtime import (
    load_active_requirement_revision,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    acquire_autonomous_lock,
    load_autonomous_state,
    release_autonomous_lock,
    save_autonomous_state,
)
from long_agent_orchestrator.cli import (
    _task_directory,
    build_parser,
    main,
)
from long_agent_orchestrator.human_required_escalation import (
    enter_human_required,
)
from long_agent_orchestrator.requirement_bootstrap import (
    bootstrap_authoritative_requirement_revision,
)
from long_agent_orchestrator.requirement_revision_apply import (
    load_requirement_revision_apply_history,
)


def _requirement_markdown(
    requirement_id: str,
    *,
    behavior: str = "Perform the behavior.",
) -> str:
    return f"""\
### {requirement_id} — Example

Required: yes
Verification: auto

Requirement:
{behavior}

Acceptance:
- The behavior is observable.

Verification Constraints:
- Exercise the real runtime path.
"""


def _git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "docs").mkdir(parents=True)
    (repo / "docs" / "requirements.md").write_text(
        _requirement_markdown("REQ-EX-001"),
        encoding="utf-8",
    )
    (repo / "docs" / "reference.md").write_text(
        "Supporting reference material.\n",
        encoding="utf-8",
    )
    subprocess.run(
        ["git", "init", "-q"],
        cwd=repo,
        check=True,
    )
    subprocess.run(
        [
            "git",
            "-c",
            "user.email=fixture@example.invalid",
            "-c",
            "user.name=fixture",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "fixture",
        ],
        cwd=repo,
        check=True,
    )
    return repo


def _setup_task(
    tmp_path: Path,
    *,
    reason: str = "requirement_revision_required",
) -> tuple[Path, Path, str, Path]:
    repo = _git_repo(tmp_path)
    state_root = tmp_path / "state"
    task_id = "task-apply-cli"
    task_dir = _task_directory(state_root, task_id)
    task_dir.mkdir(parents=True)
    bootstrap_authoritative_requirement_revision(
        repository_path=repo,
        task_directory=task_dir,
        requirement_paths=[Path("docs/requirements.md")],
        reference_paths=[Path("docs/reference.md")],
    )
    state = AutonomousState(
        task_id=task_id,
        repository_path=str(repo),
        task_description="cli apply fixture",
        base_commit="base-commit-1",
        created_at="2026-08-25T00:00:00+00:00",
        status="paused",
        last_stage_result="plan_exhausted",
        handoff_ready=True,
    )
    escalated = enter_human_required(
        state,
        reason=reason,  # type: ignore[arg-type]
        detail="requirement source drift",
    )
    save_autonomous_state(escalated, task_dir)
    return repo, state_root, task_id, task_dir


def _drift_repo(repo: Path) -> None:
    (repo / "docs" / "requirements.md").write_text(
        _requirement_markdown(
            "REQ-EX-001",
            behavior="Human-edited behavior.",
        ),
        encoding="utf-8",
    )


def _argv(
    state_root: Path,
    task_id: str,
    *extra: str,
) -> list[str]:
    return [
        "autonomous-apply-requirements",
        "--task-id",
        task_id,
        "--state-root",
        str(state_root),
        *extra,
    ]


def test_apply_requirements_flips_pointer_and_prompts_resume(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo, state_root, task_id, task_dir = _setup_task(tmp_path)
    _drift_repo(repo)

    exit_code = main(
        _argv(
            state_root,
            task_id,
            "--requirement-file",
            "docs/requirements.md",
            "--requirement-reference",
            "docs/reference.md",
        )
    )

    assert exit_code == 0
    output = capsys.readouterr().out
    assert (
        "Requirement Revision applied: "
        "REQREV-000001 -> REQREV-000002"
    ) in output
    assert "Run autonomous-resume to continue." in output

    active = load_active_requirement_revision(
        task_directory=task_dir
    )
    assert active is not None
    assert active[0].requirement_revision_id == "REQREV-000002"

    restored = load_autonomous_state(task_dir)
    assert restored is not None
    assert restored.status == "paused"
    assert restored.last_stage_result == "plan_exhausted"
    assert restored.human_required_reason is None

    history = load_requirement_revision_apply_history(task_dir)
    assert [item.requirement_revision_id for item in history] == [
        "REQREV-000002"
    ]


def test_apply_requirements_json_output(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo, state_root, task_id, _task_dir = _setup_task(tmp_path)
    _drift_repo(repo)

    exit_code = main(
        _argv(
            state_root,
            task_id,
            "--requirement-file",
            "docs/requirements.md",
            "--json",
        )
    )

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["recovery"] == "requirement_revision_applied"
    assert payload["base_requirement_revision_id"] == "REQREV-000001"
    assert payload["requirement_revision_id"] == "REQREV-000002"
    assert payload["requirement_paths"] == ["docs/requirements.md"]
    assert payload["status"] == "paused"
    assert payload["last_stage_result"] == "plan_exhausted"


def test_apply_requirements_rejects_non_human_required(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo, state_root, task_id, task_dir = _setup_task(tmp_path)
    # 把状态改回升级前的 paused（无 human_required 门）。
    restored = AutonomousState(
        task_id=task_id,
        repository_path=str(repo),
        task_description="cli apply fixture",
        base_commit="base-commit-1",
        created_at="2026-08-25T00:00:00+00:00",
        status="paused",
        last_stage_result="plan_exhausted",
        handoff_ready=True,
    )
    save_autonomous_state(restored, task_dir)
    _drift_repo(repo)

    exit_code = main(
        _argv(
            state_root,
            task_id,
            "--requirement-file",
            "docs/requirements.md",
        )
    )

    assert exit_code == 2
    assert "status='human_required'" in capsys.readouterr().err
    active = load_active_requirement_revision(
        task_directory=task_dir
    )
    assert active is not None
    assert active[0].requirement_revision_id == "REQREV-000001"


def test_apply_requirements_rejects_other_reason(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo, state_root, task_id, task_dir = _setup_task(
        tmp_path,
        reason="development_blocked",
    )
    _drift_repo(repo)

    exit_code = main(
        _argv(
            state_root,
            task_id,
            "--requirement-file",
            "docs/requirements.md",
        )
    )

    assert exit_code == 2
    assert (
        "HUMAN_REQUIRED(requirement_revision_required)"
        in capsys.readouterr().err
    )
    active = load_active_requirement_revision(
        task_directory=task_dir
    )
    assert active is not None
    assert active[0].requirement_revision_id == "REQREV-000001"


def test_apply_requirements_requires_requirement_file(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _repo, state_root, task_id, _task_dir = _setup_task(tmp_path)

    exit_code = main(
        _argv(
            state_root,
            task_id,
            "--requirement-reference",
            "docs/reference.md",
        )
    )

    assert exit_code == 2
    assert (
        "at least one --requirement-file is required"
        in capsys.readouterr().err
    )


def test_apply_requirements_missing_task(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _repo, state_root, _task_id, _task_dir = _setup_task(tmp_path)

    exit_code = main(
        _argv(
            state_root,
            "task-does-not-exist",
            "--requirement-file",
            "docs/requirements.md",
        )
    )

    assert exit_code == 2
    assert (
        "Autonomous task does not exist"
        in capsys.readouterr().err
    )


def test_apply_requirements_rejects_invalid_contract(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo, state_root, task_id, task_dir = _setup_task(tmp_path)
    (repo / "docs" / "not-a-contract.md").write_text(
        "Not a Requirement Contract.\n",
        encoding="utf-8",
    )

    exit_code = main(
        _argv(
            state_root,
            task_id,
            "--requirement-file",
            "docs/not-a-contract.md",
        )
    )

    assert exit_code == 2
    assert capsys.readouterr().err.startswith("long-agent: ")
    active = load_active_requirement_revision(
        task_directory=task_dir
    )
    assert active is not None
    assert active[0].requirement_revision_id == "REQREV-000001"


def test_apply_requirements_requires_main_lock(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo, state_root, task_id, task_dir = _setup_task(tmp_path)
    _drift_repo(repo)

    lock_fd = acquire_autonomous_lock(task_dir)
    try:
        exit_code = main(
            _argv(
                state_root,
                task_id,
                "--requirement-file",
                "docs/requirements.md",
            )
        )
    finally:
        release_autonomous_lock(lock_fd)

    assert exit_code == 2
    assert "lock" in capsys.readouterr().err.lower()


def test_apply_requirements_rerun_after_success_refuses(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo, state_root, task_id, _task_dir = _setup_task(tmp_path)
    _drift_repo(repo)

    first = main(
        _argv(
            state_root,
            task_id,
            "--requirement-file",
            "docs/requirements.md",
        )
    )
    assert first == 0
    capsys.readouterr()

    # 成功后任务已恢复 paused：同命令二次调用被门拒绝。
    second = main(
        _argv(
            state_root,
            task_id,
            "--requirement-file",
            "docs/requirements.md",
        )
    )
    assert second == 2
    assert "status='human_required'" in capsys.readouterr().err


def test_cli_help_exposes_apply_requirements_command() -> None:
    parser = build_parser()
    subparsers_action = next(
        action
        for action in parser._actions  # noqa: SLF001
        if action.dest == "command"
    )
    assert (
        "autonomous-apply-requirements"
        in subparsers_action.choices  # type: ignore[union-attr]
    )
