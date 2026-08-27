import json
import subprocess
from pathlib import Path

import pytest

from long_agent_orchestrator.autonomous_state import (
    load_autonomous_state,
)
from long_agent_orchestrator.cli import (
    _task_directory,
    main,
)
from tests.fake_claude_helpers import (
    claude_json_response,
    handoff_write_bash,
    stage_result_write_bash,
    write_fake_script,
)


def _git(
    repository: Path,
    *arguments: str,
) -> str:
    completed = subprocess.run(
        ["git", *arguments],
        cwd=repository,
        capture_output=True,
        text=True,
        check=True,
    )
    return completed.stdout.strip()


def _initialize_repository(repository: Path) -> None:
    repository.mkdir()

    _git(repository, "init", "-b", "main")
    _git(repository, "config", "user.email", "test@example.com")
    _git(repository, "config", "user.name", "Test")

    (repository / "README.md").write_text(
        "# Capability CLI test\n",
        encoding="utf-8",
    )

    _git(repository, "add", "README.md")
    _git(repository, "commit", "-m", "initial")


def _prepare_claude_settings(
    home: Path,
) -> None:
    settings_directory = home / ".claude"
    settings_directory.mkdir(parents=True)

    (
        settings_directory / "settings.json"
    ).write_text(
        json.dumps(
            {
                "permissions": {
                    "allow": [
                        "mcp__tavily__*",
                    ]
                }
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


def _make_capability_aware_fake_claude(
    tmp_path: Path,
) -> tuple[Path, Path, Path]:
    status_file = tmp_path / "mcp-status.txt"
    prompts_file = tmp_path / "model-prompts.txt"
    model_counter = tmp_path / "model-count.txt"
    handoff_counter = tmp_path / "handoff-count.txt"

    status_file.write_text(
        "needs_auth",
        encoding="utf-8",
    )

    script = write_fake_script(
        tmp_path / "fake-capability-claude.sh",
        f"""
set -euo pipefail

if [ "${{1:-}}" = "mcp" ] && [ "${{2:-}}" = "list" ]; then
    STATUS=$(cat "{status_file}")

    if [ "$STATUS" = "needs_auth" ]; then
        printf '%s\\n' \
          'tavily: https://mcp.tavily.com/mcp/ (HTTP) - ! Needs authentication'
    elif [ "$STATUS" = "connected" ]; then
        printf '%s\\n' \
          'tavily: https://mcp.tavily.com/mcp/ (HTTP) - ✔ Connected'
    else
        printf '%s\\n' \
          'tavily: https://mcp.tavily.com/mcp/ (HTTP) - Failed'
    fi

    exit 0
fi

COUNT=0
if [ -f "{model_counter}" ]; then
    COUNT=$(cat "{model_counter}")
fi

COUNT=$((COUNT + 1))
printf '%s' "$COUNT" > "{model_counter}"

printf '%s\\n---MODEL-CALL---\\n' "$*" >> "{prompts_file}"

{handoff_write_bash(counter_file=handoff_counter)}

if [ "$COUNT" -eq 1 ]; then
    {stage_result_write_bash(outcome="stage_complete")}
    {claude_json_response(
        session_id="capability-start-session",
        result_text="First capability stage complete",
    )}
else
    {stage_result_write_bash(outcome="task_complete")}
    {claude_json_response(
        session_id="capability-resume-session",
        result_text="Capability task complete",
    )}
fi
""",
    )

    return script, status_file, prompts_file


def _start_arguments(
    *,
    repository: Path,
    state_root: Path,
    fake_claude: Path,
) -> list[str]:
    return [
        "autonomous-start",
        "--task-id",
        "capability-cli",
        "--repository",
        str(repository),
        "--description",
        "Verify current MCP capability propagation.",
        "--state-root",
        str(state_root),
        "--claude-executable",
        str(fake_claude),
        # 本文件聚焦“单次调用的能力探测/注入”契约；Round 2 起 start
        # 默认跨阶段续跑，这里限制阶段预算保持单阶段观察窗口。
        "--max-stages",
        "1",
    ]


def _resume_arguments(
    *,
    state_root: Path,
    fake_claude: Path,
) -> list[str]:
    return [
        "autonomous-resume",
        "--task-id",
        "capability-cli",
        "--state-root",
        str(state_root),
        "--claude-executable",
        str(fake_claude),
    ]


def test_autonomous_start_probes_persists_and_injects_capability(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = tmp_path / "repository"
    state_root = tmp_path / "state"
    home = tmp_path / "home"

    _initialize_repository(repository)
    _prepare_claude_settings(home)

    fake_claude, _status_file, prompts_file = (
        _make_capability_aware_fake_claude(tmp_path)
    )

    monkeypatch.setenv(
        "HOME",
        str(home),
    )

    exit_code = main(
        _start_arguments(
            repository=repository,
            state_root=state_root,
            fake_claude=fake_claude,
        )
    )

    assert exit_code == 1

    task_directory = _task_directory(
        state_root,
        "capability-cli",
    )
    state = load_autonomous_state(task_directory)

    assert state is not None
    assert state.status == "paused"
    assert state.previous_environment_capabilities is None
    assert state.environment_capabilities is not None

    capability = (
        state.environment_capabilities
        .mcp_servers["tavily"]
    )

    assert capability.status == "needs_auth"
    assert (
        capability.noninteractive_permission
        == "allowed"
    )

    prompts = prompts_file.read_text(
        encoding="utf-8",
    )

    assert prompts.count("---MODEL-CALL---") == 1
    assert (
        "## Current environment capabilities"
        in prompts
    )
    assert "- MCP tavily: needs_auth" in prompts
    assert (
        "Non-interactive permission: allowed"
        in prompts
    )
    assert (
        "Capability change since previous invocation:"
        not in prompts
    )
    assert "mcp.tavily.com" not in prompts


def test_autonomous_resume_reprobes_and_reports_capability_change(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = tmp_path / "repository"
    state_root = tmp_path / "state"
    home = tmp_path / "home"

    _initialize_repository(repository)
    _prepare_claude_settings(home)

    fake_claude, status_file, prompts_file = (
        _make_capability_aware_fake_claude(tmp_path)
    )

    monkeypatch.setenv(
        "HOME",
        str(home),
    )

    start_code = main(
        _start_arguments(
            repository=repository,
            state_root=state_root,
            fake_claude=fake_claude,
        )
    )

    assert start_code == 1

    status_file.write_text(
        "connected",
        encoding="utf-8",
    )

    resume_code = main(
        _resume_arguments(
            state_root=state_root,
            fake_claude=fake_claude,
        )
    )

    assert resume_code == 0

    task_directory = _task_directory(
        state_root,
        "capability-cli",
    )
    state = load_autonomous_state(task_directory)

    assert state is not None
    assert state.status == "completed"
    assert (
        state.previous_environment_capabilities
        is not None
    )
    assert state.environment_capabilities is not None

    previous = (
        state.previous_environment_capabilities
        .mcp_servers["tavily"]
    )
    current = (
        state.environment_capabilities
        .mcp_servers["tavily"]
    )

    assert previous.status == "needs_auth"
    assert current.status == "connected"
    assert (
        current.noninteractive_permission
        == "allowed"
    )

    prompts = prompts_file.read_text(
        encoding="utf-8",
    )
    model_prompts = prompts.split(
        "---MODEL-CALL---",
    )

    assert prompts.count("---MODEL-CALL---") == 2
    assert len(model_prompts) == 3

    resume_prompt = model_prompts[1]

    assert "- MCP tavily: connected" in resume_prompt
    assert (
        "Capability change since previous invocation:"
        in resume_prompt
    )
    assert (
        "needs_auth, permission=allowed -> "
        "connected, permission=allowed"
        in resume_prompt
    )
    assert (
        "re-evaluate that conclusion"
        in resume_prompt
    )
    assert "mcp.tavily.com" not in resume_prompt
