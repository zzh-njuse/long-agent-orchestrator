from pathlib import Path

from long_agent_orchestrator.handoff_docs import (
    take_dev_docs_snapshot,
    try_repair_handoff_protocol,
    validate_handoff,
)


def _write_documents(
    repository_path: Path,
    handoff: str,
) -> Path:
    agent_dir = repository_path / "docs" / "agent"
    agent_dir.mkdir(parents=True)

    (agent_dir / "TASK.md").write_text(
        "# Task\n\nKeep task unchanged.\n",
        encoding="utf-8",
    )
    (agent_dir / "DECISIONS.md").write_text(
        "# Decisions\n",
        encoding="utf-8",
    )

    handoff_path = agent_dir / "HANDOFF.md"
    handoff_path.write_text(
        handoff,
        encoding="utf-8",
    )
    return handoff_path


def _valid_handoff(
    completed_body: str = "Nothing yet.",
) -> str:
    return (
        "# Handoff\n\n"
        "## Overall progress\nDone.\n\n"
        "## Completed this stage\n"
        f"{completed_body}\n\n"
        "## Current architecture\nStable.\n\n"
        "## Verification\nPassed.\n\n"
        "## Known issues\nNone.\n\n"
        "## Next actions\nNone.\n\n"
        "## Human decision\n"
        "Question: None\n"
        "Recommendation: None\n"
        "Fallback: None\n"
    )


def test_repairs_unique_decorated_heading(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    handoff_path = _write_documents(
        repository,
        _valid_handoff(),
    )
    snapshot = take_dev_docs_snapshot(repository)

    invalid = _valid_handoff(
        "Stage work completed.",
    ).replace(
        "## Completed this stage\n",
        "## Completed this stage (015)\n",
        1,
    )
    handoff_path.write_text(
        invalid,
        encoding="utf-8",
    )

    validation = validate_handoff(
        repository,
        snapshot,
        stage_completed=True,
    )
    result = try_repair_handoff_protocol(
        repository,
        snapshot,
        validation,
        stage_completed=True,
    )

    assert result.status == "repaired"
    assert result.validation.passed is True
    assert result.repaired_headings == (
        (
            "Completed this stage (015)",
            "Completed this stage",
        ),
    )

    repaired = handoff_path.read_text(
        encoding="utf-8",
    )
    assert "## Completed this stage\n" in repaired
    assert "## Completed this stage (015)" not in repaired
    assert "Stage work completed." in repaired


def test_does_not_create_a_genuinely_missing_section(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    initial = _valid_handoff()
    handoff_path = _write_documents(
        repository,
        initial,
    )
    snapshot = take_dev_docs_snapshot(repository)

    invalid = _valid_handoff(
        "Stage work completed.",
    ).replace(
        "## Known issues\nNone.\n\n",
        "",
        1,
    )
    handoff_path.write_text(
        invalid,
        encoding="utf-8",
    )

    validation = validate_handoff(
        repository,
        snapshot,
        stage_completed=True,
    )
    result = try_repair_handoff_protocol(
        repository,
        snapshot,
        validation,
        stage_completed=True,
    )

    assert result.status == "not_applicable"
    assert handoff_path.read_text(
        encoding="utf-8",
    ) == invalid


def test_repair_failure_restores_original_document(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    handoff_path = _write_documents(
        repository,
        _valid_handoff(),
    )
    snapshot = take_dev_docs_snapshot(repository)

    invalid = _valid_handoff(
        "Stage work completed.",
    ).replace(
        "## Human decision\n"
        "Question: None\n"
        "Recommendation: None\n"
        "Fallback: None\n",
        "## Human decision (015)\n"
        "This content is invalid.\n",
        1,
    )
    handoff_path.write_text(
        invalid,
        encoding="utf-8",
    )

    validation = validate_handoff(
        repository,
        snapshot,
        stage_completed=True,
    )
    assert all(
        error.rule == "handoff_md_section"
        for error in validation.errors
    )

    result = try_repair_handoff_protocol(
        repository,
        snapshot,
        validation,
        stage_completed=True,
    )

    assert result.status == "failed_and_rolled_back"
    assert handoff_path.read_text(
        encoding="utf-8",
    ) == invalid


def test_semantic_prefix_is_not_treated_as_decoration(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    handoff_path = _write_documents(
        repository,
        _valid_handoff(),
    )
    snapshot = take_dev_docs_snapshot(repository)

    invalid = _valid_handoff(
        "Stage work completed.",
    ).replace(
        "## Completed this stage\n",
        "## Not Completed this stage\n",
        1,
    )
    handoff_path.write_text(
        invalid,
        encoding="utf-8",
    )

    validation = validate_handoff(
        repository,
        snapshot,
        stage_completed=True,
    )
    result = try_repair_handoff_protocol(
        repository,
        snapshot,
        validation,
        stage_completed=True,
    )

    assert result.status == "not_applicable"
    assert handoff_path.read_text(
        encoding="utf-8",
    ) == invalid
