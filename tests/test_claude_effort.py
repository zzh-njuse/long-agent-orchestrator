from pathlib import Path

import pytest

from long_agent_orchestrator.backends.claude.process import ClaudeRunner


def test_runner_uses_max_effort_by_default() -> None:
    fake_claude = Path.cwd() / "tests/fixtures/fake_claude_effort.sh"

    runner = ClaudeRunner(
        working_directory=Path.cwd(),
        executable=str(fake_claude),
    )

    result = runner.run("测试最高推理档。")

    assert result.success is True
    assert result.structured_output == {
        "status": "ok",
        "effort": "max",
    }


def test_runner_rejects_invalid_effort() -> None:
    runner = ClaudeRunner(
        working_directory=Path.cwd(),
    )

    with pytest.raises(ValueError, match="effort must be one of"):
        runner.run(
            "测试非法推理档。",
            effort="ultra",
        )
