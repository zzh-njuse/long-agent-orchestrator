"""Requirement-first Phase A planning input tests."""

from __future__ import annotations

from pathlib import Path

import pytest

import long_agent_orchestrator.requirement_revision as requirement_revision_module
from long_agent_orchestrator.audit_plan import (
    candidate_audit_plan_json_schema,
)
from long_agent_orchestrator.phase_a_audit_planning import (
    build_phase_a_audit_prompt,
)
from long_agent_orchestrator.requirement_revision import (
    FrozenRequirementSource,
    RequirementRevisionIntegrityError,
    create_requirement_revision,
    load_frozen_requirement_sources,
    requirement_revision_path,
)


def _requirement(
    requirement_id: str,
    behavior: str,
) -> str:
    return f"""\
# Authoritative Requirements

## Functional Requirements

### {requirement_id} — Example

Required: yes
Verification: auto

Requirement:
{behavior}

Preconditions:
- The system is ready.

Acceptance:
- The observable result is correct.

Failure Behavior:
- Invalid input fails safely.

Verification Constraints:
- Verify externally observable behavior.
"""


def test_load_frozen_sources_returns_exact_frozen_markdown(
    tmp_path: Path,
) -> None:
    repository = (
        tmp_path / "repository"
    )
    repository.mkdir()

    task_directory = (
        tmp_path / "task"
    )

    source = (
        repository / "requirements.md"
    )
    original = _requirement(
        "REQ-001",
        "Perform the original behavior.",
    )

    source.write_text(
        original,
        encoding="utf-8",
    )

    revision = create_requirement_revision(
        repository_path=repository,
        task_directory=task_directory,
        source_paths=[source],
    )

    # Current repository drift must not affect Phase A input.
    source.write_text(
        _requirement(
            "REQ-001",
            "Perform a later changed behavior.",
        ),
        encoding="utf-8",
    )

    sources = (
        load_frozen_requirement_sources(
            task_directory=task_directory,
            requirement_revision_id=(
                revision.requirement_revision_id
            ),
        )
    )

    assert len(sources) == 1
    assert (
        sources[0].source_path
        == "requirements.md"
    )
    assert sources[0].markdown == original


def test_frozen_loader_rejects_path_swap_after_validation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = (
        tmp_path / "repository"
    )
    repository.mkdir()

    task_directory = (
        tmp_path / "task"
    )

    source = (
        repository / "requirements.md"
    )
    original = _requirement(
        "REQ-001",
        "Perform the required behavior.",
    )
    source.write_text(
        original,
        encoding="utf-8",
    )

    revision = create_requirement_revision(
        repository_path=repository,
        task_directory=task_directory,
        source_paths=[source],
    )

    frozen = (
        requirement_revision_path(
            task_directory,
            revision.requirement_revision_id,
        )
        / "files"
        / "requirements.md"
    )

    outside = (
        tmp_path / "outside.md"
    )
    outside.write_text(
        original,
        encoding="utf-8",
    )

    real_load = (
        requirement_revision_module
        .load_requirement_revision
    )

    def load_then_swap(
        *,
        task_directory: Path,
        requirement_revision_id: str,
    ):
        manifest = real_load(
            task_directory=task_directory,
            requirement_revision_id=(
                requirement_revision_id
            ),
        )

        frozen.unlink()
        frozen.symlink_to(
            outside
        )

        return manifest

    monkeypatch.setattr(
        requirement_revision_module,
        "load_requirement_revision",
        load_then_swap,
    )

    with pytest.raises(
        RequirementRevisionIntegrityError,
        match="escapes",
    ):
        load_frozen_requirement_sources(
            task_directory=task_directory,
            requirement_revision_id=(
                revision.requirement_revision_id
            ),
        )


def test_frozen_sources_are_returned_in_manifest_order(
    tmp_path: Path,
) -> None:
    repository = (
        tmp_path / "repository"
    )
    repository.mkdir()

    task_directory = (
        tmp_path / "task"
    )

    source_b = repository / "z-requirements.md"
    source_a = repository / "a-requirements.md"

    source_b.write_text(
        _requirement(
            "REQ-002",
            "Behavior B.",
        ),
        encoding="utf-8",
    )
    source_a.write_text(
        _requirement(
            "REQ-001",
            "Behavior A.",
        ),
        encoding="utf-8",
    )

    revision = create_requirement_revision(
        repository_path=repository,
        task_directory=task_directory,
        source_paths=[
            source_b,
            source_a,
        ],
    )

    sources = load_frozen_requirement_sources(
        task_directory=task_directory,
        requirement_revision_id=(
            revision.requirement_revision_id
        ),
    )

    assert tuple(
        source.source_path
        for source in sources
    ) == (
        "a-requirements.md",
        "z-requirements.md",
    )


def test_candidate_schema_exposes_only_candidate_fields(
) -> None:
    schema = candidate_audit_plan_json_schema()

    properties = schema[
        "properties"
    ]
    assert isinstance(
        properties,
        dict,
    )
    assert set(properties) == {
        "schema_version",
        "requirements",
    }

    definitions = schema[
        "$defs"
    ]
    assert isinstance(
        definitions,
        dict,
    )

    check_schema = definitions[
        "CandidateCheckSpec"
    ]
    assert isinstance(
        check_schema,
        dict,
    )

    check_properties = check_schema[
        "properties"
    ]
    assert isinstance(
        check_properties,
        dict,
    )

    assert set(check_properties) == {
        "covers",
        "applies_preconditions",
        "verification_constraints",
        "role",
        "preferred_method",
        "intent",
    }


def test_phase_a_prompt_is_requirement_first(
) -> None:
    first = FrozenRequirementSource(
        source_path="docs/a.md",
        markdown=(
            "### REQ-001 — A\n"
            "Required: yes\n"
            "Verification: auto\n"
            "Requirement:\n"
            "Behavior A.\n"
        ),
    )
    second = FrozenRequirementSource(
        source_path="docs/b.md",
        markdown=(
            "### REQ-002 — B\n"
            "Required: no\n"
            "Verification: hybrid\n"
            "Requirement:\n"
            "Behavior B.\n"
        ),
    )

    prompt = build_phase_a_audit_prompt(
        sources=(
            first,
            second,
        )
    )

    assert '"docs/a.md"' in prompt
    assert '"docs/b.md"' in prompt
    assert first.markdown in prompt
    assert second.markdown in prompt

    assert (
        "Requirement Contract sources define the tracked "
        "Requirements"
        in prompt
    )
    assert (
        "can never create a Requirement ID"
        in prompt
    )
    assert (
        "----- BEGIN FROZEN REQUIREMENT CONTRACT SOURCE -----"
        in prompt
    )
    assert (
        "Do not generate check_id values"
        in prompt
    )
    assert (
        "covers may contain only REQ, ACC-*, and FAIL-*"
        in prompt
    )
    assert (
        "applies_preconditions may contain only PRE-*"
        in prompt
    )
    assert (
        "verification_constraints may contain only VC-*"
        in prompt
    )
    assert (
        "must include at least one check with role=challenge"
        in prompt
    )
    assert (
        "Do not infer that any Requirement is currently satisfied"
        in prompt
    )


def test_phase_a_prompt_requires_frozen_sources(
) -> None:
    with pytest.raises(
        ValueError,
        match="at least one frozen",
    ):
        build_phase_a_audit_prompt(
            sources=()
        )
