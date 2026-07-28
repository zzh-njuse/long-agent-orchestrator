"""大型任务描述不得被直接嵌入 Claude API Prompt。"""

from pathlib import Path

from long_agent_orchestrator.cli import (
    _autonomous_resume_prompt,
    _autonomous_start_prompt,
)


def test_start_prompt_references_task_file_without_embedding_description() -> None:
    huge_description = "large-task-content-" * 30000
    repository = Path("/tmp/large-task-repository")

    prompt = _autonomous_start_prompt(
        huge_description,
        repository,
    )

    assert huge_description not in prompt
    assert str(repository / "docs" / "agent" / "TASK.md") in prompt
    assert len(prompt) < 30_000


def test_resume_prompt_references_task_file_without_embedding_description() -> None:
    huge_description = "large-resume-content-" * 30000
    repository = Path("/tmp/large-task-repository")

    prompt = _autonomous_resume_prompt(
        huge_description,
        repository,
        segment_count=8,
    )

    assert huge_description not in prompt
    assert str(repository / "docs" / "agent" / "TASK.md") in prompt
    assert str(repository / "docs" / "agent" / "HANDOFF.md") in prompt
    assert len(prompt) < 30_000
