"""Model-facing finalizer semantic proposal boundary.

MB-003 pins: the model owns semantic judgment through a provider-
friendly proposal schema; the Controller owns mechanical protocol
representation through ``canonicalize_finalizer_proposal``; the strict
internal ``validate_finalizer_result_document`` stays authoritative.

The provider-facing schema must never again require the model to emit
JSON null, echo a ``schema_version``, or reason through mutually
exclusive ``anyOf``/``const`` representation branches — the exact
representation load that exhausted ten Stage-033 StructuredOutput
attempts whose semantic verdict was correct all along.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from long_agent_orchestrator.finalizer_proposal import (
    FinalizerProposalCanonicalizationError,
    FinalizerProposalSchemaError,
    canonicalize_finalizer_proposal,
    finalizer_semantic_proposal_json_schema,
    parse_finalizer_semantic_proposal,
)
from long_agent_orchestrator.finalizer_result import (
    FinalizerResultDocument,
    FinalizerResultSchemaError,
    finalizer_result_json_schema,
    validate_finalizer_result_document,
)
from long_agent_orchestrator.stage_result import (
    HumanRequest,
)


def _proposal(
    **overrides: object,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "summary": (
            "The implementation exists, but authoritative "
            "verification timed out."
        ),
        "sections": [
            {
                "target": "completed_work",
                "markdown": (
                    "- Added Playwright configuration.\n"
                    "- Added four workflow tests."
                ),
            },
            {
                "target": "known_issues",
                "title": "Interaction failure",
                "markdown": (
                    "The UI does not appear after pressing F."
                ),
            },
            {
                "target": "additional",
                "title": "Failure analysis",
                "markdown": (
                    "The development-session claim is not "
                    "authoritative."
                ),
            },
        ],
        "acceptance_status": "incomplete",
        "acceptance_gap_reason": (
            "External Playwright verification did not complete."
        ),
        "human_request_needed": False,
    }
    payload.update(overrides)
    return payload


def _canonicalize(
    payload: dict[str, object],
    *,
    verification_passed: bool = False,
) -> FinalizerResultDocument:
    return canonicalize_finalizer_proposal(
        proposal=(
            parse_finalizer_semantic_proposal(
                payload
            )
        ),
        verification_passed=(
            verification_passed
        ),
    )


def _walk_schema_nodes(
    schema: object,
):
    yield schema

    if isinstance(schema, dict):
        for value in schema.values():
            yield from _walk_schema_nodes(
                value
            )
    elif isinstance(schema, list):
        for item in schema:
            yield from _walk_schema_nodes(
                item
            )


# ══════════════════════════════════════════════════════════════════
# 1-4, 19. Provider-facing schema shape and exact snapshot pin
# ══════════════════════════════════════════════════════════════════


def test_schema_snapshot_is_pinned_exactly() -> None:
    """Any Pydantic regeneration drift must break loudly here."""

    assert (
        finalizer_semantic_proposal_json_schema()
        == {
            "$defs": {
                "FinalizerHumanRequestProposal": {
                    "additionalProperties": False,
                    "description": (
                        "Proposed human decision request.\n\n"
                        "Fill question, recommendation, and fallback "
                        "with meaningful text\n"
                        "only when ``human_request_needed`` is true; "
                        "leave them absent or\n"
                        "empty otherwise. An empty field means "
                        '"not proposed", never a\n'
                        "placeholder sentinel."
                    ),
                    "properties": {
                        "question": {
                            "default": "",
                            "title": "Question",
                            "type": "string",
                        },
                        "recommendation": {
                            "default": "",
                            "title": "Recommendation",
                            "type": "string",
                        },
                        "fallback": {
                            "default": "",
                            "title": "Fallback",
                            "type": "string",
                        },
                    },
                    "title": (
                        "FinalizerHumanRequestProposal"
                    ),
                    "type": "object",
                },
                "FinalizerSectionProposal": {
                    "additionalProperties": False,
                    "description": (
                        "One ordered unit of flexible technical "
                        "narrative.\n\n"
                        "Omit ``title`` (or leave it empty) when the "
                        "section needs no\n"
                        "heading; target ``additional`` always "
                        "requires a meaningful\n"
                        "single-line title that is not a reserved "
                        "HANDOFF heading."
                    ),
                    "properties": {
                        "target": {
                            "enum": [
                                "completed_work",
                                "architecture",
                                "known_issues",
                                "next_actions",
                                "additional",
                            ],
                            "title": "Target",
                            "type": "string",
                        },
                        "title": {
                            "default": "",
                            "title": "Title",
                            "type": "string",
                        },
                        "markdown": {
                            "minLength": 1,
                            "title": "Markdown",
                            "type": "string",
                        },
                    },
                    "required": [
                        "target",
                        "markdown",
                    ],
                    "title": (
                        "FinalizerSectionProposal"
                    ),
                    "type": "object",
                },
            },
            "additionalProperties": False,
            "description": (
                "Semantic finalizer judgment for one stage.\n\n"
                "Contains only semantic and presentation fields with "
                "a positive\n"
                "vocabulary. State the acceptance judgment directly "
                "through\n"
                "``acceptance_status`` and supply the concrete gap "
                "text exactly when\n"
                "acceptance is incomplete. The orchestrator owns "
                "every runtime\n"
                "control field; unknown fields are rejected outright."
            ),
            "properties": {
                "summary": {
                    "minLength": 1,
                    "title": "Summary",
                    "type": "string",
                },
                "sections": {
                    "default": [],
                    "items": {
                        "$ref": (
                            "#/$defs/"
                            "FinalizerSectionProposal"
                        ),
                    },
                    "title": "Sections",
                    "type": "array",
                },
                "acceptance_status": {
                    "enum": [
                        "satisfied",
                        "incomplete",
                    ],
                    "title": "Acceptance Status",
                    "type": "string",
                },
                "acceptance_gap_reason": {
                    "default": "",
                    "title": (
                        "Acceptance Gap Reason"
                    ),
                    "type": "string",
                },
                "human_request_needed": {
                    "title": (
                        "Human Request Needed"
                    ),
                    "type": "boolean",
                },
                "human_request": {
                    "$ref": (
                        "#/$defs/"
                        "FinalizerHumanRequestProposal"
                    ),
                },
            },
            "required": [
                "summary",
                "acceptance_status",
                "human_request_needed",
            ],
            "title": "FinalizerSemanticProposal",
            "type": "object",
        }
    )


def test_schema_has_no_required_nullable_field() -> None:
    schema = (
        finalizer_semantic_proposal_json_schema()
    )

    def check(node: object) -> None:
        if not isinstance(node, dict):
            return

        properties = node.get(
            "properties"
        )

        required = node.get(
            "required"
        )

        if isinstance(properties, dict) and isinstance(
            required,
            list,
        ):
            for name in required:
                field = properties.get(
                    name
                )

                assert isinstance(
                    field,
                    dict,
                ), name

                assert (
                    field.get("type")
                    != "null"
                ), name

                assert (
                    "anyOf"
                    not in field
                ), name

                assert (
                    "oneOf"
                    not in field
                ), name

        for value in node.values():
            check(value)

    check(schema)

    # Every required field is a plain non-nullable type.
    properties = schema["properties"]
    assert isinstance(properties, dict)

    for name in schema["required"]:
        field = properties[name]
        assert isinstance(field, dict)
        assert field["type"] in {
            "string",
            "boolean",
        }, name


def test_schema_has_no_null_branch_anywhere() -> None:
    schema = (
        finalizer_semantic_proposal_json_schema()
    )

    for node in _walk_schema_nodes(
        schema
    ):
        if not isinstance(node, dict):
            continue

        assert (
            node.get("type") != "null"
        )
        assert "anyOf" not in node
        assert "oneOf" not in node
        assert "const" not in node

    assert '"null"' not in json.dumps(
        schema
    )


def test_schema_gap_human_request_and_title_are_plain_fields() -> None:
    schema = (
        finalizer_semantic_proposal_json_schema()
    )
    properties = schema["properties"]
    assert isinstance(properties, dict)

    gap = properties["acceptance_gap_reason"]
    assert isinstance(gap, dict)
    assert gap["type"] == "string"
    assert gap["default"] == ""
    assert "acceptance_gap_reason" not in schema["required"]

    section = (
        schema["$defs"][
            "FinalizerSectionProposal"
        ]
    )
    assert isinstance(section, dict)

    section_properties = (
        section["properties"]
    )
    assert isinstance(
        section_properties,
        dict,
    )

    title = section_properties["title"]
    assert isinstance(title, dict)
    assert title["type"] == "string"
    assert title["default"] == ""
    assert "title" not in section["required"]

    human = properties["human_request"]
    assert isinstance(human, dict)
    assert set(human) == {"$ref"}
    assert "human_request" not in schema["required"]


def test_schema_has_no_acceptance_branch_discipline() -> None:
    schema = (
        finalizer_semantic_proposal_json_schema()
    )

    assert "anyOf" not in schema
    assert "oneOf" not in schema

    acceptance = schema["properties"][
        "acceptance_status"
    ]
    assert isinstance(acceptance, dict)
    assert acceptance == {
        "enum": [
            "satisfied",
            "incomplete",
        ],
        "title": "Acceptance Status",
        "type": "string",
    }


def test_schema_does_not_expose_schema_version() -> None:
    schema = (
        finalizer_semantic_proposal_json_schema()
    )

    properties = schema["properties"]
    assert isinstance(properties, dict)

    assert "schema_version" not in properties
    assert (
        "schema_version"
        not in schema["required"]
    )
    assert (
        "schema_version"
        not in json.dumps(schema)
    )


def test_schema_exposes_no_controller_authority() -> None:
    schema = (
        finalizer_semantic_proposal_json_schema()
    )

    field_names: set[str] = set()

    for node in _walk_schema_nodes(
        schema
    ):
        if not isinstance(node, dict):
            continue

        properties = node.get(
            "properties"
        )

        if isinstance(properties, dict):
            field_names.update(properties)

    for forbidden in (
        "stage_id",
        "stage_number",
        "stage_attempt",
        "attempts",
        "max_attempts",
        "plan_revision",
        "plan_status",
        "completed_plan_stages",
        "verification",
        "verification_passed",
        "outcome",
        "task_complete",
        "task_completion",
        "status",
    ):
        assert forbidden not in field_names


def test_schema_is_distinct_from_internal_strict_schema() -> None:
    proposal = (
        finalizer_semantic_proposal_json_schema()
    )
    internal = (
        finalizer_result_json_schema()
    )

    assert proposal != internal
    assert proposal is not internal

    # The internal strict contract keeps its authoritative null and
    # branch discipline; the provider boundary simply no longer reuses
    # it.
    assert "anyOf" in internal
    assert "anyOf" not in proposal


# ══════════════════════════════════════════════════════════════════
# 5-8. Acceptance canonicalization
# ══════════════════════════════════════════════════════════════════


def test_satisfied_proposal_canonicalizes_exactly() -> None:
    payload = _proposal(
        acceptance_status="satisfied",
    )
    del payload["acceptance_gap_reason"]

    document = _canonicalize(payload)

    assert (
        document
        .current_stage_acceptance_incomplete
        is False
    )
    assert (
        document.acceptance_gap_reason
        is None
    )
    assert document.human_request is None
    assert document.schema_version == 1


def test_incomplete_proposal_canonicalizes_exactly() -> None:
    document = _canonicalize(_proposal())

    assert (
        document
        .current_stage_acceptance_incomplete
        is True
    )
    assert (
        document.acceptance_gap_reason
        == (
            "External Playwright "
            "verification did not complete."
        )
    )
    assert document.human_request is None


@pytest.mark.parametrize(
    "gap",
    [
        "",
        "   ",
        "\t\n",
    ],
)
def test_incomplete_with_blank_gap_is_rejected(
    gap: str,
) -> None:
    with pytest.raises(
        FinalizerProposalCanonicalizationError,
        match=(
            "acceptance_gap_reason is required "
            "when acceptance_status is incomplete"
        ),
    ):
        _canonicalize(
            _proposal(
                acceptance_gap_reason=gap,
            )
        )


@pytest.mark.parametrize(
    "gap",
    [
        "Two criteria are still failing.",
        "  trailing gap  ",
    ],
)
def test_satisfied_with_contradictory_gap_is_rejected(
    gap: str,
) -> None:
    with pytest.raises(
        FinalizerProposalCanonicalizationError,
        match=(
            "acceptance_gap_reason must be "
            "omitted when acceptance_status is "
            "satisfied"
        ),
    ):
        _canonicalize(
            _proposal(
                acceptance_status="satisfied",
                acceptance_gap_reason=gap,
            )
        )


# ══════════════════════════════════════════════════════════════════
# 9-13. Human request canonicalization and authority
# ══════════════════════════════════════════════════════════════════


def _human_payload(
    **request_fields: object,
) -> dict[str, object]:
    payload = _proposal(
        acceptance_status="satisfied",
    )
    del payload["acceptance_gap_reason"]

    payload["human_request_needed"] = True
    payload["human_request"] = {
        "question": (
            "Keep the fallback?"
        ),
        "recommendation": (
            "Keep it for one release."
        ),
        "fallback": (
            "Remove it next stage."
        ),
    }
    payload[
        "human_request"
    ].update(request_fields)

    return payload


def test_valid_human_request_canonicalizes_to_existing_shape() -> None:
    document = _canonicalize(
        _human_payload(),
        verification_passed=True,
    )

    assert document.human_request == (
        HumanRequest(
            question=(
                "Keep the fallback?"
            ),
            recommendation=(
                "Keep it for one release."
            ),
            fallback=(
                "Remove it next stage."
            ),
        )
    )


@pytest.mark.parametrize(
    "missing_field",
    [
        "question",
        "recommendation",
        "fallback",
    ],
)
def test_human_request_missing_field_is_rejected(
    missing_field: str,
) -> None:
    payload = _human_payload()
    request = payload["human_request"]
    assert isinstance(request, dict)

    request[missing_field] = ""

    with pytest.raises(
        FinalizerProposalCanonicalizationError,
        match=(
            "human_request requires non-empty "
            "question, recommendation, and "
            "fallback when human_request_needed "
            "is true"
        ),
    ):
        _canonicalize(
            payload,
            verification_passed=True,
        )


def test_human_request_forbidden_by_verification_is_rejected() -> None:
    with pytest.raises(
        FinalizerProposalCanonicalizationError,
        match=(
            "structured finalizer human_request "
            "requires passed external verification"
        ),
    ):
        _canonicalize(
            _human_payload(),
            verification_passed=False,
        )


def test_incomplete_with_human_request_is_rejected() -> None:
    payload = _proposal()
    payload["human_request_needed"] = True
    payload["human_request"] = {
        "question": "Which approach?",
        "recommendation": "Use the safer one.",
        "fallback": "Pause development.",
    }

    with pytest.raises(
        FinalizerProposalCanonicalizationError,
        match=(
            "human_request must not be proposed "
            "when acceptance_status is incomplete"
        ),
    ):
        _canonicalize(
            payload,
            verification_passed=True,
        )


@pytest.mark.parametrize(
    "residual_field",
    [
        "question",
        "recommendation",
        "fallback",
    ],
)
def test_human_fields_with_needed_false_fail_closed(
    residual_field: str,
) -> None:
    """Deterministic fail-closed policy, never a silent drop/upgrade."""

    payload = _proposal(
        acceptance_status="satisfied",
    )
    del payload["acceptance_gap_reason"]

    payload["human_request"] = {
        "question": "",
        "recommendation": "",
        "fallback": "",
    }
    assert isinstance(
        payload["human_request"],
        dict,
    )

    payload["human_request"][
        residual_field
    ] = "leftover text"

    with pytest.raises(
        FinalizerProposalCanonicalizationError,
        match=(
            "human_request fields must be "
            "omitted when human_request_needed "
            "is false"
        ),
    ):
        _canonicalize(payload)


# ══════════════════════════════════════════════════════════════════
# 14-17. Sections
# ══════════════════════════════════════════════════════════════════


@pytest.mark.parametrize(
    "title",
    [
        None,  # omitted key entirely
        "",
        "   ",
    ],
)
def test_ordinary_section_without_title_canonicalizes_to_none(
    title: str | None,
) -> None:
    section: dict[str, object] = {
        "target": "known_issues",
        "markdown": "Observed issue.",
    }

    if title is not None:
        section["title"] = title

    document = _canonicalize(
        _proposal(sections=[section])
    )

    assert len(document.sections) == 1
    assert document.sections[0].title is None
    assert (
        document.sections[0].target
        == "known_issues"
    )
    assert (
        document.sections[0].markdown
        == "Observed issue."
    )


@pytest.mark.parametrize(
    "title",
    [
        None,
        "",
        "  \t",
    ],
)
def test_additional_section_without_title_is_rejected(
    title: str | None,
) -> None:
    section: dict[str, object] = {
        "target": "additional",
        "markdown": "Extra analysis.",
    }

    if title is not None:
        section["title"] = title

    with pytest.raises(
        FinalizerProposalCanonicalizationError,
        match=(
            r"sections\[0\]\.title is required "
            r"when target is additional"
        ),
    ):
        _canonicalize(
            _proposal(sections=[section])
        )


@pytest.mark.parametrize(
    "reserved_title",
    [
        "Overall progress",
        "known issues",
        "  NEXT ACTIONS  ",
    ],
)
def test_additional_reserved_title_is_rejected(
    reserved_title: str,
) -> None:
    with pytest.raises(
        FinalizerProposalCanonicalizationError,
        match="conflicts with a reserved",
    ):
        _canonicalize(
            _proposal(
                sections=[
                    {
                        "target": "additional",
                        "title": reserved_title,
                        "markdown": (
                            "Protocol replacement."
                        ),
                    }
                ],
            )
        )


def test_section_title_must_be_single_line() -> None:
    with pytest.raises(
        FinalizerProposalCanonicalizationError,
        match=r"sections\[0\]\.title must be a single line",
    ):
        _canonicalize(
            _proposal(
                sections=[
                    {
                        "target": "known_issues",
                        "title": "Evidence\nInjected",
                        "markdown": "Invalid.",
                    },
                ],
            )
        )


def test_narrative_survives_canonicalization_unchanged() -> None:
    sections: list[dict[str, object]] = [
        {
            "target": "known_issues",
            "title": "First",
            "markdown": "First issue.",
        },
        {
            "target": "completed_work",
            "markdown": "Completed detail.",
        },
        {
            "target": "known_issues",
            "title": "Second",
            "markdown": "Second issue.",
        },
    ]

    document = _canonicalize(
        _proposal(sections=sections)
    )

    assert document.summary == (
        "The implementation exists, but "
        "authoritative verification timed out."
    )

    assert [
        (section.target, section.title)
        for section in document.sections
    ] == [
        ("known_issues", "First"),
        ("completed_work", None),
        ("known_issues", "Second"),
    ]

    assert [
        section.markdown
        for section in document.sections
    ] == [
        "First issue.",
        "Completed detail.",
        "Second issue.",
    ]


def test_empty_sections_list_canonicalizes_to_empty_tuple() -> None:
    payload = _proposal(
        acceptance_status="satisfied",
        sections=[],
    )
    del payload["acceptance_gap_reason"]

    document = _canonicalize(payload)

    assert document.sections == ()


# ══════════════════════════════════════════════════════════════════
# 18. No Controller authority from model output
# ══════════════════════════════════════════════════════════════════


@pytest.mark.parametrize(
    "authority_field",
    [
        "stage_id",
        "stage_number",
        "stage_attempt",
        "attempts",
        "max_attempts",
        "plan_revision",
        "plan_status",
        "completed_plan_stages",
        "verification",
        "verification_passed",
        "outcome",
        "task_complete",
        "task_completion",
        "schema_version",
    ],
)
def test_proposal_cannot_set_controller_authority(
    authority_field: str,
) -> None:
    payload = _proposal()
    payload[authority_field] = "forbidden"

    with pytest.raises(
        FinalizerProposalSchemaError,
        match="semantic proposal schema violated",
    ):
        parse_finalizer_semantic_proposal(
            payload
        )


def test_canonicalized_document_has_no_authority_fields() -> None:
    document = _canonicalize(_proposal())

    for authority in (
        "stage_id",
        "attempts",
        "max_attempts",
        "plan_revision",
        "verification",
        "outcome",
        "task_complete",
    ):
        assert not hasattr(
            document,
            authority,
        )


# ══════════════════════════════════════════════════════════════════
# R2 regression fixtures: the observed bad encodings are no longer
# forms the MODEL must emit, and the residual "null" habit is handled
# mechanically, never permissively.
# ══════════════════════════════════════════════════════════════════


@pytest.mark.parametrize(
    "legacy_gap",
    [
        "null",
        "NULL",
        "  null  ",
        "\tNuLl\n",
    ],
)
def test_legacy_null_string_gap_is_mechanically_absent(
    legacy_gap: str,
) -> None:
    """The exact observed R2 encoding under a satisfied verdict."""

    payload = _proposal(
        acceptance_status="satisfied",
        acceptance_gap_reason=legacy_gap,
    )

    document = _canonicalize(payload)

    assert (
        document
        .current_stage_acceptance_incomplete
        is False
    )
    assert (
        document.acceptance_gap_reason
        is None
    )


def test_legacy_null_string_does_not_hide_required_gap() -> None:
    with pytest.raises(
        FinalizerProposalCanonicalizationError,
        match=(
            "acceptance_gap_reason is required "
            "when acceptance_status is incomplete"
        ),
    ):
        _canonicalize(
            _proposal(
                acceptance_gap_reason="null",
            )
        )


def test_non_null_gap_text_is_real_content() -> None:
    document = _canonicalize(
        _proposal(
            acceptance_gap_reason=(
                "Null handling still requires "
                "development."
            ),
        )
    )

    assert (
        document.acceptance_gap_reason
        == (
            "Null handling still requires "
            "development."
        )
    )


def test_omitted_optional_keys_are_the_designed_form() -> None:
    """The minimal satisfied proposal carries no representation load."""

    document = _canonicalize(
        {
            "summary": "Stage complete.",
            "acceptance_status": "satisfied",
            "human_request_needed": False,
        }
    )

    assert (
        document
        .current_stage_acceptance_incomplete
        is False
    )
    assert (
        document.acceptance_gap_reason
        is None
    )
    assert document.human_request is None
    assert document.sections == ()


# ══════════════════════════════════════════════════════════════════
# Strict parse boundary
# ══════════════════════════════════════════════════════════════════


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        "not an object",
        {"summary": "missing verdict"},
    ],
)
def test_non_proposal_payloads_are_rejected(
    payload: object,
) -> None:
    with pytest.raises(
        FinalizerProposalSchemaError
    ):
        parse_finalizer_semantic_proposal(
            payload
        )


def test_invalid_acceptance_status_is_rejected() -> None:
    with pytest.raises(
        FinalizerProposalSchemaError,
        match="acceptance_status",
    ):
        parse_finalizer_semantic_proposal(
            _proposal(
                acceptance_status=(
                    "current_stage_acceptance"
                    "_incomplete=false"
                ),
            )
        )


def test_unknown_section_target_is_rejected() -> None:
    with pytest.raises(
        FinalizerProposalSchemaError,
        match="target",
    ):
        parse_finalizer_semantic_proposal(
            _proposal(
                sections=[
                    {
                        "target": "handoff",
                        "markdown": "Invalid.",
                    }
                ],
            )
        )


def test_canonicalizer_output_still_passes_strict_validator() -> None:
    """A canonicalizer defect must be caught by the internal validator.

    Simulate one by asking the strict validator to check a deliberately
    corrupted canonical payload; the internal protocol remains able to
    reject what the canonicalizer should never have produced.
    """

    corrupted = {
        "schema_version": 1,
        "summary": "Stage complete.",
        "sections": [],
        "current_stage_acceptance_incomplete": (
            False
        ),
        "acceptance_gap_reason": (
            "a gap the boolean forbids"
        ),
        "human_request": None,
    }

    with pytest.raises(
        FinalizerResultSchemaError,
        match="must be null when",
    ):
        validate_finalizer_result_document(
            corrupted
        )


# ══════════════════════════════════════════════════════════════════
# 24-25. Protocol-correction lineage through the real service seam
# ══════════════════════════════════════════════════════════════════


def _write_fake_claude(
    *,
    executable: Path,
    captured_arguments: Path,
    structured_output: object | None,
    terminal_reason: str = "completed",
    is_error: bool = False,
    result_text: str = "completed",
) -> None:
    payload: dict[str, object] = {
        "is_error": is_error,
        "terminal_reason": terminal_reason,
        "subtype": (
            "error_structured_output"
            if is_error
            else "success"
        ),
        "session_id": "proposal-finalizer-session",
        "num_turns": 2,
        "total_cost_usd": 0.01,
        "usage": {
            "input_tokens": 100,
            "output_tokens": 50,
        },
        "result": result_text,
    }

    if structured_output is not None:
        payload["structured_output"] = (
            structured_output
        )

    executable.write_text(
        f"""#!/usr/bin/env python3
import json
import sys
from pathlib import Path

Path({str(captured_arguments)!r}).write_text(
    json.dumps(sys.argv[1:]),
    encoding="utf-8",
)

print(json.dumps({payload!r}))
""",
        encoding="utf-8",
    )
    executable.chmod(0o755)


def _finalizer_service(
    *,
    repository: Path,
    task_directory: Path,
    fake_claude: Path,
):
    from long_agent_orchestrator.autonomous_runtime import (
        AutonomousInvocationContext,
    )
    from long_agent_orchestrator.autonomous_stage_execution import (
        StageExecutionService,
    )
    from long_agent_orchestrator.structured_finalizer import (
        StructuredFinalizerService,
    )

    runtime = AutonomousInvocationContext(
        task_directory=task_directory,
        repository_path=repository,
        claude_executable=str(fake_claude),
    )

    stage_execution = StageExecutionService(
        runtime=runtime,
        utc_now_iso=(
            lambda: (
                "2026-08-17T00:00:00+00:00"
            )
        ),
        seconds_since=lambda _value: 0.0,
        repository_latest_mtime=lambda _path: 0.0,
        development_completed=None,
    )

    return StructuredFinalizerService(
        runtime=runtime,
        stage_execution=stage_execution,
    )


def _boundary_state(
    repository: Path,
):
    from long_agent_orchestrator.autonomous_state import (
        AutonomousState,
    )

    return AutonomousState(
        task_id="proposal-boundary-task",
        repository_path=str(repository),
        task_description=(
            "Finalizer proposal boundary task"
        ),
        base_commit="abc123",
        plan_required=True,
        plan_revision=1,
        plan_stage_count=1,
        completed_plan_stages=0,
        current_plan_stage_id="stage-001",
        current_plan_stage_title="Inspect",
    )


def _boundary_plan_stage():
    from long_agent_orchestrator.autonomous_plan import (
        AutonomousPlanStage,
    )

    return AutonomousPlanStage(
        stage_id="stage-001",
        title="Inspect",
        objective="Produce a handoff.",
        acceptance_criteria=[
            "The handoff reflects evidence."
        ],
        verification_commands=["uv run pytest -q"],
        status="in_progress",
        attempts=1,
    )


def _boundary_verification(
    *,
    passed: bool,
    stage_id: str = "stage-001",
):
    from long_agent_orchestrator.verification import (
        VerificationCommandResult,
        VerificationRunResult,
    )

    return VerificationRunResult(
        schema_version=1,
        stage_id=stage_id,
        repository_path="/tmp/repository",
        started_at=(
            "2026-08-17T00:00:00+00:00"
        ),
        completed_at=(
            "2026-08-17T00:01:00+00:00"
        ),
        status=(
            "passed" if passed else "failed"
        ),
        passed=passed,
        commands=(
            VerificationCommandResult(
                command="uv run pytest -q",
                executed_command=(
                    "uv run pytest -q"
                ),
                status=(
                    "passed"
                    if passed
                    else "failed"
                ),
                exit_code=(
                    0 if passed else 1
                ),
                stdout="",
                stderr="",
                duration_seconds=1.0,
            ),
        ),
    )


def _run_finalizer(
    tmp_path: Path,
    *,
    structured_output: object | None,
    verification_passed: bool,
    terminal_reason: str = "completed",
    is_error: bool = False,
    result_text: str = "completed",
):
    repository = tmp_path / "repository"
    task_directory = tmp_path / "task"
    (
        repository
        / "docs"
        / "agent"
    ).mkdir(parents=True)
    task_directory.mkdir()

    captured_arguments = (
        tmp_path / "arguments.json"
    )
    fake_claude = tmp_path / "fake-claude.py"

    _write_fake_claude(
        executable=fake_claude,
        captured_arguments=captured_arguments,
        structured_output=structured_output,
        terminal_reason=terminal_reason,
        is_error=is_error,
        result_text=result_text,
    )

    result = _finalizer_service(
        repository=repository,
        task_directory=task_directory,
        fake_claude=fake_claude,
    ).run(
        state=_boundary_state(repository),
        plan_stage=_boundary_plan_stage(),
        verification=_boundary_verification(
            passed=verification_passed,
        ),
        all_plan_stages_completed=False,
        max_turns=5,
        interruption_context=(
            "Previous session ended."
        ),
        recovery_failure=None,
        updated_at=(
            "2026-08-17T00:02:00+00:00"
        ),
    )

    arguments = json.loads(
        captured_arguments.read_text(
            encoding="utf-8"
        )
    )

    return result, arguments


def test_provider_boundary_uses_the_proposal_schema(
    tmp_path: Path,
) -> None:
    _result, arguments = _run_finalizer(
        tmp_path,
        structured_output={
            "summary": "Stage needs work.",
            "acceptance_status": "incomplete",
            "acceptance_gap_reason": (
                "Verification failed."
            ),
            "human_request_needed": False,
        },
        verification_passed=False,
    )

    schema_argument = arguments[
        arguments.index("--json-schema") + 1
    ]

    assert json.loads(
        schema_argument
    ) == (
        finalizer_semantic_proposal_json_schema()
    )


def test_controller_semantic_rejection_feeds_protocol_correction(
    tmp_path: Path,
) -> None:
    result, _arguments = _run_finalizer(
        tmp_path,
        structured_output={
            "summary": "Stage is complete.",
            "acceptance_status": "satisfied",
            "acceptance_gap_reason": (
                "Contradictory leftover gap."
            ),
            "human_request_needed": False,
        },
        verification_passed=False,
    )

    assert result.stage_result.is_stage_result_invalid
    assert result.finalizer_document is None

    state = result.state
    assert state.last_error is not None
    assert state.last_error.startswith(
        "invalid structured finalizer output: "
    )

    # Precise, actionable, proposal-vocabulary feedback.
    assert (
        "semantic proposal rejected: "
        "acceptance_gap_reason must be omitted "
        "when acceptance_status is satisfied"
        in state.last_error
    )

    # The existing run log carrying the raw proposal is surfaced.
    assert "finalizer run log:" in (
        state.last_error
    )

    from long_agent_orchestrator.structured_finalizer import (
        protocol_correction_error,
    )

    correction = protocol_correction_error(
        state.last_error
    )

    assert correction is not None
    assert correction.startswith(
        "semantic proposal rejected: "
    )
    assert "acceptance_gap_reason" in correction


def test_schema_violation_rejection_feeds_protocol_correction(
    tmp_path: Path,
) -> None:
    result, _arguments = _run_finalizer(
        tmp_path,
        structured_output={
            "summary": "Stage is complete.",
            "acceptance_status": "satisfied",
            "human_request_needed": False,
            "schema_version": 1,
        },
        verification_passed=False,
    )

    assert result.stage_result.is_stage_result_invalid

    state = result.state
    assert state.last_error is not None
    assert (
        "semantic proposal schema violated"
        in state.last_error
    )
    assert "finalizer run log:" in (
        state.last_error
    )


def test_provider_exhaustion_stays_honestly_aggregate(
    tmp_path: Path,
) -> None:
    result, _arguments = _run_finalizer(
        tmp_path,
        structured_output=None,
        verification_passed=False,
        terminal_reason=(
            "structured_output_retry_exhausted"
        ),
        is_error=True,
        result_text=(
            "Structured output failed schema "
            "validation after 5 attempts."
        ),
    )

    assert result.stage_result.is_stage_result_invalid
    assert result.finalizer_document is None

    state = result.state
    assert state.last_error is not None
    assert "structured output retries exhausted" in (
        state.last_error
    )

    # The Controller never saw a rejected proposal, so it must not
    # claim one: only the aggregate exhaustion plus the run-log pointer.
    assert (
        "semantic proposal rejected"
        not in state.last_error
    )
    assert (
        "semantic proposal schema violated"
        not in state.last_error
    )
    assert "finalizer run log:" in (
        state.last_error
    )


def test_accepted_proposal_is_recoverable_from_run_log(
    tmp_path: Path,
) -> None:
    """The raw semantic proposal persists in the existing run log."""

    result, _arguments = _run_finalizer(
        tmp_path,
        structured_output={
            "summary": "Stage needs work.",
            "sections": [
                {
                    "target": "known_issues",
                    "title": (
                        "Verification failure"
                    ),
                    "markdown": (
                        "Verification did not pass."
                    ),
                }
            ],
            "acceptance_status": "incomplete",
            "acceptance_gap_reason": (
                "Verification failed."
            ),
            "human_request_needed": False,
        },
        verification_passed=False,
    )

    assert result.finalizer_document is not None
    assert (
        result.finalizer_document
        .current_stage_acceptance_incomplete
        is True
    )

    run_log = json.loads(
        result.outcome.log_path.read_text(
            encoding="utf-8"
        )
    )

    logged = run_log["result"][
        "structured_output"
    ]

    # The raw proposal (not the canonical document) is what the run
    # log captured; the canonical document is separately available as
    # the accepted STAGE_RESULT/HANDOFF artifacts.
    assert logged == {
        "summary": "Stage needs work.",
        "sections": [
            {
                "target": "known_issues",
                "title": (
                    "Verification failure"
                ),
                "markdown": (
                    "Verification did not pass."
                ),
            }
        ],
        "acceptance_status": "incomplete",
        "acceptance_gap_reason": (
            "Verification failed."
        ),
        "human_request_needed": False,
    }

    assert (
        logged["acceptance_status"]
        != (
            result
            .finalizer_document
            .current_stage_acceptance_incomplete
        )
    )


# ══════════════════════════════════════════════════════════════════
# 28. Live-style Stage-033: satisfied at 3/3 finalizes exactly at 3/3
# through the real proposal boundary, with no Development attempt 4.
# ══════════════════════════════════════════════════════════════════


def test_live_style_satisfied_at_three_of_three_finalizes_exactly(
    tmp_path: Path,
) -> None:
    from long_agent_orchestrator.autonomous_plan import (
        AutonomousPlanDocument,
        load_autonomous_plan,
        save_autonomous_plan,
        save_plan_runtime_snapshot,
    )
    from long_agent_orchestrator.autonomous_plan_runtime import (
        apply_plan_progress,
    )
    from long_agent_orchestrator.autonomous_recovery import (
        RecoveryService,
    )
    from long_agent_orchestrator.autonomous_runtime import (
        AutonomousInvocationContext,
    )
    from long_agent_orchestrator.autonomous_stage_execution import (
        StageExecutionService,
    )
    from long_agent_orchestrator.autonomous_state import (
        AutonomousState,
        save_autonomous_state,
    )
    from long_agent_orchestrator.handoff_docs import (
        HandoffValidationResult,
    )
    from long_agent_orchestrator.verification import (
        save_verification_result,
    )

    repository = tmp_path / "repository"
    task_directory = tmp_path / "task"
    (
        repository / "docs" / "agent"
    ).mkdir(parents=True)
    task_directory.mkdir()

    (
        repository
        / "docs"
        / "agent"
        / "TASK.md"
    ).write_text(
        "# Task\nFinish the implementation.\n",
        encoding="utf-8",
    )
    (
        repository
        / "docs"
        / "agent"
        / "HANDOFF.md"
    ).write_text(
        "# Handoff\nExisting handoff.\n",
        encoding="utf-8",
    )

    plan = AutonomousPlanDocument(
        task_id="stage-033-style",
        objective="Final stage plan",
        revision=1,
        stages=[
            _boundary_plan_stage()
            .model_copy(
                update={
                    "stage_id": (
                        "stage-001"
                    ),
                    "attempts": 3,
                    "max_attempts": 3,
                }
            )
        ],
    )
    save_autonomous_plan(repository, plan)
    save_plan_runtime_snapshot(
        task_directory,
        plan,
    )

    save_verification_result(
        task_directory,
        _boundary_verification(
            passed=True,
            stage_id="stage-001",
        ),
    )

    state = AutonomousState(
        task_id="stage-033-style",
        repository_path=str(repository),
        task_description=(
            "Live-style stage-033 finalization"
        ),
        base_commit="c7a681c",
        status="paused",
        plan_required=True,
        plan_revision=1,
        plan_stage_count=1,
        completed_plan_stages=0,
        current_plan_stage_id="stage-001",
        current_plan_stage_title="Inspect",
        stage_count=0,
        handoff_ready=False,
        last_stage_result="max_turns",
        recovery_required=True,
    )
    save_autonomous_state(state, task_directory)

    captured_arguments = (
        tmp_path / "arguments.json"
    )
    fake_claude = tmp_path / "fake-claude.py"

    _write_fake_claude(
        executable=fake_claude,
        captured_arguments=captured_arguments,
        structured_output={
            "summary": (
                "Final-attempt acceptance is satisfied; "
                "verification passed."
            ),
            "sections": [],
            "acceptance_status": "satisfied",
            "human_request_needed": False,
        },
    )

    runtime = AutonomousInvocationContext(
        task_directory=task_directory,
        repository_path=repository,
        claude_executable=str(fake_claude),
    )

    def apply_progress(
        state: AutonomousState,
        _repository: Path,
        _task_directory: Path,
        result: Any,
        document: Any,
    ) -> Any:
        return apply_plan_progress(
            state=state,
            repository_path=repository,
            task_directory=task_directory,
            stage_result=result,
            stage_document=document,
        )

    recovery = RecoveryService(
        runtime=runtime,
        stage_execution=(
            StageExecutionService(
                runtime=runtime,
                utc_now_iso=(
                    lambda: (
                        "2026-08-17T00:02:00+00:00"
                    )
                ),
                seconds_since=(
                    lambda _value: 0.0
                ),
                repository_latest_mtime=(
                    lambda _path: 0.0
                ),
                development_completed=None,
            )
        ),
        load_current_plan_stage=(
            lambda _state, _repository: (
                plan.stages[0]
            )
        ),
        validate_stage_handoff=(
            lambda _repository, _task, result: (
                result,
                HandoffValidationResult(
                    passed=True,
                    errors=[],
                ),
            )
        ),
        format_validation_errors=(
            lambda _result: ""
        ),
        apply_plan_progress=apply_progress,
        finalizer_max_turns=8,
        structured_finalizer=(
            _finalizer_service(
                repository=repository,
                task_directory=task_directory,
                fake_claude=fake_claude,
            )
        ),
        utc_now_iso=(
            lambda: (
                "2026-08-17T00:02:00+00:00"
            )
        ),
    )

    recovered, document = recovery.recover_stage_once(
        state=state,
        max_turns=20,
    )

    # The satisfied proposal was accepted and the stage completed.
    assert document is not None
    assert document.outcome == "task_complete"
    assert recovered.handoff_ready is True

    # Exactly 3/3: finalized at 3/3, never a Development attempt 4.
    finalized = load_autonomous_plan(
        repository,
        expected_task_id="stage-033-style",
    )
    stage = finalized.stages[0]
    assert stage.attempts == 3
    assert stage.max_attempts == 3
    assert stage.attempts <= stage.max_attempts
    assert stage.status == "completed"

    # The finalizer was a read-only finalizer call, and the recovery
    # accounting reset exactly like every accepted finalization.
    assert recovered.last_stage_result == (
        "task_complete"
    )
    assert recovered.recovery_required is False
    assert recovered.recovery_attempt_count == 0
    assert recovered.stage_attempt_retry_pending is (
        False
    )
