"""Tests for strict mechanical authoritative Requirement parsing."""

from pathlib import Path

import pytest

from long_agent_orchestrator.requirement_contract_runtime import (
    DuplicateRequirementIdError,
    RequirementContractFormatError,
    build_requirement_index,
    parse_requirement_file,
    parse_requirement_files,
    parse_requirement_markdown,
)


def _requirement(
    requirement_id: str = "REQ-001",
    *,
    required: str = "yes",
    verification: str = "auto",
) -> str:
    return f"""\
### {requirement_id} — Example behavior

Required: {required}
Verification: {verification}

Requirement:
The system performs the required behavior.
This second line remains authoritative source prose.

Preconditions:
- The task is active.

Acceptance:
- The visible result is correct.
- Existing state remains consistent.

Failure Behavior:
- Invalid input leaves state unchanged.

Verification Constraints:
- Exercise the real runtime path.

References:
- docs/reference.md

Notes:
This note is non-normative.
"""


def test_parse_valid_requirement_extracts_only_structural_metadata() -> None:
    parsed = parse_requirement_markdown(
        _requirement(),
        source_file="docs/requirements.md",
    )

    assert len(parsed) == 1

    requirement = parsed[0]

    assert requirement.requirement_id == "REQ-001"
    assert requirement.source_file == "docs/requirements.md"
    assert requirement.required is True
    assert requirement.verification == "auto"
    assert requirement.clause_refs == (
        "REQ",
        "PRE-1",
        "ACC-1",
        "ACC-2",
        "FAIL-1",
        "VC-1",
    )

    assert not hasattr(
        requirement,
        "requirement_summary",
    )
    assert not hasattr(
        requirement,
        "normalized_requirement",
    )
    assert not hasattr(
        requirement,
        "expected_behavior",
    )


def test_requirement_clause_locations_point_back_to_source_lines() -> None:
    text = _requirement()

    parsed = parse_requirement_markdown(
        text,
        source_file="requirements.md",
    )[0]

    lines = text.splitlines()

    req = parsed.clauses[0]
    acc_1 = next(
        clause
        for clause in parsed.clauses
        if clause.ref == "ACC-1"
    )

    assert (
        lines[req.start_line - 1]
        == "The system performs the required behavior."
    )
    assert (
        lines[req.end_line - 1]
        == "This second line remains authoritative source prose."
    )
    assert (
        lines[acc_1.start_line - 1]
        == "- The visible result is correct."
    )


@pytest.mark.parametrize(
    ("required", "expected"),
    [
        ("yes", True),
        ("no", False),
    ],
)
def test_required_values(
    required: str,
    expected: bool,
) -> None:
    parsed = parse_requirement_markdown(
        _requirement(
            required=required,
        ),
        source_file="requirements.md",
    )

    assert parsed[0].required is expected


@pytest.mark.parametrize(
    "verification",
    [
        "auto",
        "manual",
        "hybrid",
    ],
)
def test_verification_modes(
    verification: str,
) -> None:
    parsed = parse_requirement_markdown(
        _requirement(
            verification=verification,
        ),
        source_file="requirements.md",
    )

    assert parsed[0].verification == verification


def test_optional_sections_may_be_absent() -> None:
    text = """\
### REQ-001 — Minimal requirement

Required: yes
Verification: auto

Requirement:
Required behavior.
"""

    parsed = parse_requirement_markdown(
        text,
        source_file="minimal.md",
    )[0]

    assert parsed.clause_refs == ("REQ",)


def test_multiple_requirements_in_one_file() -> None:
    text = (
        _requirement("REQ-001")
        + "\n"
        + _requirement(
            "REQ-002",
            required="no",
            verification="hybrid",
        )
    )

    parsed = parse_requirement_markdown(
        text,
        source_file="requirements.md",
    )

    assert [
        item.requirement_id
        for item in parsed
    ] == [
        "REQ-001",
        "REQ-002",
    ]


def test_multiple_explicit_files_build_one_index(
    tmp_path: Path,
) -> None:
    first = tmp_path / "product.md"
    second = tmp_path / "ui.md"

    first.write_text(
        _requirement("PRODUCT-001"),
        encoding="utf-8",
    )
    second.write_text(
        _requirement("UI-001"),
        encoding="utf-8",
    )

    index = parse_requirement_files(
        [
            first,
            second,
        ]
    )

    assert set(index) == {
        "PRODUCT-001",
        "UI-001",
    }


def test_build_index_rejects_duplicate_ids_across_files(
    tmp_path: Path,
) -> None:
    first = tmp_path / "product.md"
    second = tmp_path / "ui.md"

    first.write_text(
        _requirement("REQ-001"),
        encoding="utf-8",
    )
    second.write_text(
        _requirement("REQ-001"),
        encoding="utf-8",
    )

    parsed = [
        *parse_requirement_file(
            first,
            source_file="docs/product.md",
        ),
        *parse_requirement_file(
            second,
            source_file="docs/ui.md",
        ),
    ]

    with pytest.raises(
        DuplicateRequirementIdError,
        match="duplicate Requirement ID",
    ):
        build_requirement_index(parsed)


def test_duplicate_id_in_same_file_is_rejected() -> None:
    text = (
        _requirement("REQ-001")
        + "\n"
        + _requirement("REQ-001")
    )

    with pytest.raises(
        DuplicateRequirementIdError,
        match="duplicate Requirement ID",
    ):
        parse_requirement_markdown(
            text,
            source_file="requirements.md",
        )


@pytest.mark.parametrize(
    "missing_field",
    [
        "Required",
        "Verification",
        "Requirement",
    ],
)
def test_missing_mandatory_field_is_rejected(
    missing_field: str,
) -> None:
    text = _requirement()

    if missing_field == "Required":
        text = text.replace(
            "Required: yes\n",
            "",
            1,
        )
    elif missing_field == "Verification":
        text = text.replace(
            "Verification: auto\n",
            "",
            1,
        )
    else:
        text = text.replace(
            "Requirement:\n"
            "The system performs the required behavior.\n"
            "This second line remains authoritative source prose.\n",
            "",
            1,
        )

    with pytest.raises(
        RequirementContractFormatError,
        match="missing mandatory",
    ):
        parse_requirement_markdown(
            text,
            source_file="requirements.md",
        )


@pytest.mark.parametrize(
    "value",
    [
        "true",
        "YES",
        "required",
        "",
    ],
)
def test_invalid_required_is_rejected(
    value: str,
) -> None:
    text = _requirement().replace(
        "Required: yes",
        f"Required: {value}",
        1,
    )

    with pytest.raises(
        RequirementContractFormatError,
        match="Required must",
    ):
        parse_requirement_markdown(
            text,
            source_file="requirements.md",
        )


@pytest.mark.parametrize(
    "value",
    [
        "automatic",
        "AUTO",
        "none",
        "",
    ],
)
def test_invalid_verification_is_rejected(
    value: str,
) -> None:
    text = _requirement().replace(
        "Verification: auto",
        f"Verification: {value}",
        1,
    )

    with pytest.raises(
        RequirementContractFormatError,
        match="Verification must",
    ):
        parse_requirement_markdown(
            text,
            source_file="requirements.md",
        )


def test_duplicate_structured_field_is_rejected() -> None:
    text = _requirement().replace(
        "Verification: auto",
        "Verification: auto\n"
        "Verification: hybrid",
        1,
    )

    with pytest.raises(
        RequirementContractFormatError,
        match="duplicate structured field",
    ):
        parse_requirement_markdown(
            text,
            source_file="requirements.md",
        )


def test_unknown_structured_field_is_rejected() -> None:
    text = _requirement().replace(
        "Acceptance:",
        "Expected Behavior:\n"
        "- This is not a contract field.\n\n"
        "Acceptance:",
        1,
    )

    with pytest.raises(
        RequirementContractFormatError,
        match="unknown structured field",
    ):
        parse_requirement_markdown(
            text,
            source_file="requirements.md",
        )


def test_malformed_list_section_is_rejected() -> None:
    text = _requirement().replace(
        "- The visible result is correct.",
        "The visible result is correct.",
        1,
    )

    with pytest.raises(
        RequirementContractFormatError,
        match="entries must start with '- '",
    ):
        parse_requirement_markdown(
            text,
            source_file="requirements.md",
        )


def test_empty_present_list_section_is_rejected() -> None:
    text = _requirement().replace(
        "Preconditions:\n"
        "- The task is active.\n",
        "Preconditions:\n",
        1,
    )

    with pytest.raises(
        RequirementContractFormatError,
        match="must contain at least one bullet",
    ):
        parse_requirement_markdown(
            text,
            source_file="requirements.md",
        )


def test_reference_section_is_validated_but_not_a_clause() -> None:
    parsed = parse_requirement_markdown(
        _requirement(),
        source_file="requirements.md",
    )[0]

    assert all(
        not ref.startswith("REF")
        for ref in parsed.clause_refs
    )


def test_notes_do_not_create_clause_refs() -> None:
    parsed = parse_requirement_markdown(
        _requirement(),
        source_file="requirements.md",
    )[0]

    assert all(
        not ref.startswith("NOTE")
        for ref in parsed.clause_refs
    )


def test_empty_notes_section_is_rejected() -> None:
    text = _requirement().replace(
        "Notes:\n"
        "This note is non-normative.\n",
        "Notes:\n",
        1,
    )

    with pytest.raises(
        RequirementContractFormatError,
        match="Notes must not be empty",
    ):
        parse_requirement_markdown(
            text,
            source_file="requirements.md",
        )


def test_malformed_level_three_heading_is_rejected() -> None:
    text = _requirement().replace(
        "### REQ-001 — Example behavior",
        "### REQ-001 - Example behavior",
        1,
    )

    with pytest.raises(
        RequirementContractFormatError,
        match="level-3 heading",
    ):
        parse_requirement_markdown(
            text,
            source_file="requirements.md",
        )


def test_document_without_requirement_blocks_is_rejected() -> None:
    with pytest.raises(
        RequirementContractFormatError,
        match="no authoritative Requirement blocks",
    ):
        parse_requirement_markdown(
            "# Requirements\n\nNo blocks yet.\n",
            source_file="requirements.md",
        )


def test_nonempty_content_before_first_field_in_block_is_rejected() -> None:
    text = _requirement().replace(
        "Required: yes",
        "Unexpected prose.\n\nRequired: yes",
        1,
    )

    with pytest.raises(
        RequirementContractFormatError,
        match="before the first structured field",
    ):
        parse_requirement_markdown(
            text,
            source_file="requirements.md",
        )


def test_wrapped_list_item_remains_one_clause() -> None:
    text = _requirement().replace(
        "- The visible result is correct.",
        "- The visible result is correct and this first line is long.\n"
        "  This is an explicitly indented continuation of the same item.",
        1,
    )

    requirement = parse_requirement_markdown(
        text,
        source_file="requirements.md",
    )[0]

    acceptance = [
        clause
        for clause in requirement.clauses
        if clause.ref.startswith("ACC-")
    ]

    assert len(acceptance) == 2
    assert acceptance[0].ref == "ACC-1"
    assert (
        acceptance[0].end_line
        == acceptance[0].start_line + 1
    )
    assert acceptance[1].ref == "ACC-2"


def test_unindented_list_continuation_is_rejected() -> None:
    text = _requirement().replace(
        "- The visible result is correct.",
        "- The visible result is correct.\n"
        "This continuation is not explicitly indented.",
        1,
    )

    with pytest.raises(
        RequirementContractFormatError,
        match="continuation lines must be explicitly indented",
    ):
        parse_requirement_markdown(
            text,
            source_file="requirements.md",
        )


def test_nested_list_item_is_rejected() -> None:
    text = _requirement().replace(
        "- The visible result is correct.",
        "- The visible result is correct.\n"
        "  - Nested acceptance detail.",
        1,
    )

    with pytest.raises(
        RequirementContractFormatError,
        match="nested bullets are not supported",
    ):
        parse_requirement_markdown(
            text,
            source_file="requirements.md",
        )


def test_reference_locations_are_preserved_without_copying_reference_text() -> None:
    text = _requirement()

    requirement = parse_requirement_markdown(
        text,
        source_file="requirements.md",
    )[0]

    assert len(requirement.references) == 1

    reference = requirement.references[0]
    lines = text.splitlines()

    assert (
        lines[reference.start_line - 1]
        == "- docs/reference.md"
    )
    assert reference.end_line == reference.start_line

    assert not hasattr(
        reference,
        "value",
    )
    assert not hasattr(
        reference,
        "text",
    )


def test_wrapped_reference_preserves_source_range() -> None:
    text = _requirement().replace(
        "- docs/reference.md",
        "- docs/reference-with-a-long-description.md\n"
        "  Continuation belonging to the same explicit reference item.",
        1,
    )

    requirement = parse_requirement_markdown(
        text,
        source_file="requirements.md",
    )[0]

    assert len(requirement.references) == 1

    reference = requirement.references[0]

    assert reference.end_line == reference.start_line + 1
