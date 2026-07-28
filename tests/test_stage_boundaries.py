from pathlib import Path

import pytest

from long_agent_orchestrator.cli import _autonomous_start_prompt
from long_agent_orchestrator.handoff_docs import (
    append_decision,
    create_all_dev_docs,
    create_initial_decisions_md,
    decisions_md_path,
    take_dev_docs_snapshot,
    update_handoff_md,
    validate_handoff,
)
from long_agent_orchestrator.stage_runner import (
    new_stage_prompt,
    recovery_prompt,
    stage_guardrails,
)


def _create_docs(repository_path: Path) -> None:
    repository_path.mkdir(parents=True, exist_ok=True)
    create_all_dev_docs(
        repository_path,
        task_description="Test task",
        repository_path_str=str(repository_path),
        base_commit="abc123",
    )


def _update_valid_handoff(
    repository_path: Path,
    human_decision: str,
) -> None:
    update_handoff_md(
        repository_path,
        overall_progress="Stage work completed.",
        completed_this_stage="Implemented stage requirements.",
        current_architecture="Current architecture is valid.",
        verification="Tests passed.",
        known_issues="None.",
        next_actions="Wait for the next stage.",
        human_decision=human_decision,
    )


def _rules(result) -> set[str]:
    return {error.rule for error in result.errors}


def test_initial_decisions_template_is_naturally_append_only(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()

    create_initial_decisions_md(repo)
    before = decisions_md_path(repo).read_text(encoding="utf-8")

    append_decision(
        repo,
        title="Architecture",
        context="Need a stable design.",
        decision="Use the simple design.",
        rationale="It is sufficient.",
    )

    after = decisions_md_path(repo).read_text(encoding="utf-8")
    assert after.startswith(before)


def test_inserting_before_existing_decisions_is_rejected(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    _create_docs(repo)
    snapshot = take_dev_docs_snapshot(repo)

    _update_valid_handoff(
        repo,
        "Question: None\nRecommendation: None\nFallback: None",
    )

    original = decisions_md_path(repo).read_text(encoding="utf-8")
    decisions_md_path(repo).write_text(
        "Inserted before existing content.\n" + original,
        encoding="utf-8",
    )

    result = validate_handoff(repo, snapshot, stage_completed=True)
    assert "decisions_md_append_only" in _rules(result)


@pytest.mark.parametrize(
    "extra_field",
    [
        "Final Decision: Use recommendation",
        "Resolution: Use recommendation",
        "Resolved: Yes",
        "Source: agent",
        "Status: Decided — using recommendation",
    ],
)
def test_pending_decision_cannot_be_resolved_in_handoff(
    tmp_path: Path,
    extra_field: str,
) -> None:
    repo = tmp_path / "repo"
    _create_docs(repo)
    snapshot = take_dev_docs_snapshot(repo)

    _update_valid_handoff(
        repo,
        (
            "Question: Deploy now?\n"
            "Recommendation: Deploy to staging\n"
            "Fallback: Roll back\n"
            f"{extra_field}"
        ),
    )

    result = validate_handoff(repo, snapshot, stage_completed=True)
    assert (
        "pending_human_decision_agent_resolution"
        in _rules(result)
    )


def test_pending_decision_cannot_be_resolved_in_decisions_md(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    _create_docs(repo)
    snapshot = take_dev_docs_snapshot(repo)

    _update_valid_handoff(
        repo,
        (
            "Question: Deploy now?\n"
            "Recommendation: Deploy to staging\n"
            "Fallback: Roll back"
        ),
    )

    path = decisions_md_path(repo)
    path.write_text(
        path.read_text(encoding="utf-8")
        + "\n## Deployment decision\n\n"
        + "Final Decision: Deploy to staging\n",
        encoding="utf-8",
    )

    result = validate_handoff(repo, snapshot, stage_completed=True)
    assert (
        "pending_human_decision_agent_resolution"
        in _rules(result)
    )


def test_valid_pending_decision_still_passes(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    _create_docs(repo)
    snapshot = take_dev_docs_snapshot(repo)

    _update_valid_handoff(
        repo,
        (
            "Question: Deploy now?\n"
            "Recommendation: Deploy to staging\n"
            "Fallback: Roll back"
        ),
    )

    result = validate_handoff(repo, snapshot, stage_completed=True)
    assert result.passed


def test_all_none_decision_still_passes(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    _create_docs(repo)
    snapshot = take_dev_docs_snapshot(repo)

    _update_valid_handoff(
        repo,
        "Question: None\nRecommendation: None\nFallback: None",
    )

    result = validate_handoff(repo, snapshot, stage_completed=True)
    assert result.passed


def test_all_stage_prompts_share_hard_boundaries(
    tmp_path: Path,
) -> None:
    prompts = [
        _autonomous_start_prompt("Test task", tmp_path),
        new_stage_prompt(tmp_path, stage_number=2),
        recovery_prompt(tmp_path),
    ]

    for prompt in prompts:
        assert "at most ONE development stage" in prompt
        assert "MUST NOT treat Recommendation" in prompt
        assert "Fallback may ONLY be adopted by the outer orchestrator" in prompt
        assert "MUST NOT record a final resolution" in prompt
        assert "exact prefix" in prompt


def test_initial_prompt_allows_stage_complete_marker(
    tmp_path: Path,
) -> None:
    prompt = _autonomous_start_prompt("Test task", tmp_path)

    assert (
        "If you are not yet done, do NOT include any completion marker."
        not in prompt
    )
    assert "STAGE_COMPLETE marker" in prompt


def test_shared_guardrails_require_stage_complete_for_pending_input() -> None:
    guardrails = stage_guardrails()

    assert "<LONG_AGENT_STAGE_COMPLETE>" in guardrails
    assert "MUST NOT output <LONG_AGENT_TASK_COMPLETE>" in guardrails


@pytest.mark.parametrize(
    "pending_record",
    [
        "Status: Pending",
        "Resolution: Awaiting human input",
        "Resolution: Pending",
        "Resolved: No",
        "Source: None",
    ],
)
def test_pending_record_in_decisions_is_not_agent_resolution(
    tmp_path: Path,
    pending_record: str,
) -> None:
    repo = tmp_path / "repo"
    _create_docs(repo)
    snapshot = take_dev_docs_snapshot(repo)

    _update_valid_handoff(
        repo,
        (
            "Question: Deploy now?\n"
            "Recommendation: Deploy to staging\n"
            "Fallback: Roll back"
        ),
    )

    path = decisions_md_path(repo)
    path.write_text(
        path.read_text(encoding="utf-8")
        + "\n## Pending deployment decision\n\n"
        + f"{pending_record}\n",
        encoding="utf-8",
    )

    result = validate_handoff(repo, snapshot, stage_completed=True)
    assert result.passed


@pytest.mark.parametrize(
    "resolved_record",
    [
        "Final Decision: Deploy to staging",
        "Resolution: Deploy to staging",
        "Resolved: Yes",
        "Source: agent",
        "Status: Decided",
        "Status: Resolved",
    ],
)
def test_resolved_record_in_decisions_is_rejected(
    tmp_path: Path,
    resolved_record: str,
) -> None:
    repo = tmp_path / "repo"
    _create_docs(repo)
    snapshot = take_dev_docs_snapshot(repo)

    _update_valid_handoff(
        repo,
        (
            "Question: Deploy now?\n"
            "Recommendation: Deploy to staging\n"
            "Fallback: Roll back"
        ),
    )

    path = decisions_md_path(repo)
    path.write_text(
        path.read_text(encoding="utf-8")
        + "\n## Deployment decision\n\n"
        + f"{resolved_record}\n",
        encoding="utf-8",
    )

    result = validate_handoff(repo, snapshot, stage_completed=True)

    assert (
        "pending_human_decision_agent_resolution"
        in _rules(result)
    )


def test_pending_resolution_remains_forbidden_in_handoff(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    _create_docs(repo)
    snapshot = take_dev_docs_snapshot(repo)

    _update_valid_handoff(
        repo,
        (
            "Question: Deploy now?\n"
            "Recommendation: Deploy to staging\n"
            "Fallback: Roll back\n"
            "Resolution: Awaiting human input"
        ),
    )

    result = validate_handoff(repo, snapshot, stage_completed=True)

    assert (
        "pending_human_decision_agent_resolution"
        in _rules(result)
    )


def test_recovery_prompt_is_fresh_session_finalizer(tmp_path: Path) -> None:
    prompt = recovery_prompt(tmp_path, expected_stage_number=4)

    assert "independent stage finalizer" in prompt
    assert "fresh Claude session" in prompt
    assert "Do NOT resume" in prompt
    assert "Do NOT start a new development stage" in prompt
    assert "verification.passed=false" in prompt
    assert "Expected stage_number: 4" in prompt
