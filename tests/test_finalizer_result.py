import json

import pytest

from long_agent_orchestrator.finalizer_result import (
    FinalizerResultSchemaError,
    finalizer_result_json_schema,
    validate_finalizer_result_document,
)


def _valid_result() -> dict[str, object]:
    return {
        "schema_version": 1,
        "summary": (
            "The implementation exists, but authoritative "
            "verification timed out."
        ),
        "sections": [
            {
                "target": "completed_work",
                "title": None,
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
        "current_stage_acceptance_incomplete": True,
        "acceptance_gap_reason": (
            "External Playwright verification did not complete."
        ),
        "human_request": None,
    }


def test_valid_document_preserves_flexible_sections() -> None:
    raw = _valid_result()

    document = validate_finalizer_result_document(raw)

    assert document.schema_version == 1
    assert document.current_stage_acceptance_incomplete is True
    assert len(document.sections) == 3
    assert document.sections[0].target == "completed_work"
    assert document.sections[1].title == "Interaction failure"
    assert document.sections[2].target == "additional"


def test_empty_sections_are_allowed() -> None:
    raw = _valid_result()
    raw["sections"] = []

    document = validate_finalizer_result_document(raw)

    assert document.sections == ()


def test_repeated_targets_and_original_order_are_allowed() -> None:
    raw = _valid_result()
    raw["sections"] = [
        {
            "target": "known_issues",
            "title": "First",
            "markdown": "First issue.",
        },
        {
            "target": "completed_work",
            "title": None,
            "markdown": "Completed detail.",
        },
        {
            "target": "known_issues",
            "title": "Second",
            "markdown": "Second issue.",
        },
    ]

    document = validate_finalizer_result_document(raw)

    assert [
        section.target
        for section in document.sections
    ] == [
        "known_issues",
        "completed_work",
        "known_issues",
    ]


@pytest.mark.parametrize(
    "forbidden_field",
    [
        "outcome",
        "stage_id",
        "stage_number",
        "stage_attempt",
        "verification",
        "verification_passed",
        "completed_plan_stages",
        "plan_status",
        "task_complete",
    ],
)
def test_control_plane_fields_are_rejected(
    forbidden_field: str,
) -> None:
    raw = _valid_result()
    raw[forbidden_field] = "forbidden"

    with pytest.raises(
        FinalizerResultSchemaError,
        match="unknown fields",
    ):
        validate_finalizer_result_document(raw)


def test_missing_required_field_is_rejected() -> None:
    raw = _valid_result()
    del raw["summary"]

    with pytest.raises(
        FinalizerResultSchemaError,
        match="missing required fields: summary",
    ):
        validate_finalizer_result_document(raw)


def test_acceptance_gap_reason_is_required_when_needed() -> None:
    raw = _valid_result()
    raw["acceptance_gap_reason"] = None

    with pytest.raises(
        FinalizerResultSchemaError,
        match=(
            "acceptance_gap_reason is required when "
            "current_stage_acceptance_incomplete is true"
        ),
    ):
        validate_finalizer_result_document(raw)


def test_acceptance_gap_reason_must_be_null_when_not_needed() -> None:
    raw = _valid_result()
    raw["current_stage_acceptance_incomplete"] = False

    with pytest.raises(
        FinalizerResultSchemaError,
        match=(
            "acceptance_gap_reason must be null when "
            "current_stage_acceptance_incomplete is false"
        ),
    ):
        validate_finalizer_result_document(raw)


def test_standard_section_title_is_optional() -> None:
    raw = _valid_result()
    raw["sections"] = [
        {
            "target": "architecture",
            "title": None,
            "markdown": "No architecture change.",
        }
    ]

    document = validate_finalizer_result_document(raw)

    assert document.sections[0].title is None


def test_additional_section_requires_title() -> None:
    raw = _valid_result()
    raw["sections"] = [
        {
            "target": "additional",
            "title": None,
            "markdown": "Additional evidence.",
        }
    ]

    with pytest.raises(
        FinalizerResultSchemaError,
        match="title is required",
    ):
        validate_finalizer_result_document(raw)


def test_additional_title_cannot_replace_protocol_heading() -> None:
    raw = _valid_result()
    raw["sections"] = [
        {
            "target": "additional",
            "title": "Overall progress",
            "markdown": "Attempted protocol replacement.",
        }
    ]

    with pytest.raises(
        FinalizerResultSchemaError,
        match="reserved HANDOFF section",
    ):
        validate_finalizer_result_document(raw)


def test_section_title_must_be_single_line() -> None:
    raw = _valid_result()
    raw["sections"] = [
        {
            "target": "known_issues",
            "title": "Evidence\nInjected",
            "markdown": "Invalid title.",
        }
    ]

    with pytest.raises(
        FinalizerResultSchemaError,
        match="title must be a single line",
    ):
        validate_finalizer_result_document(raw)


def test_unknown_nested_fields_are_rejected() -> None:
    raw = _valid_result()
    raw["sections"] = [
        {
            "target": "known_issues",
            "title": None,
            "markdown": "Observed issue.",
            "stage_id": "stage-016",
        }
    ]

    with pytest.raises(
        FinalizerResultSchemaError,
        match="unknown fields: stage_id",
    ):
        validate_finalizer_result_document(raw)


def test_human_request_uses_strict_three_field_contract() -> None:
    raw = _valid_result()
    raw["current_stage_acceptance_incomplete"] = False
    raw["acceptance_gap_reason"] = None
    raw["human_request"] = {
        "question": "Keep the fallback?",
        "recommendation": "Keep it for one release.",
        "fallback": "Remove it next stage.",
    }

    document = validate_finalizer_result_document(raw)

    assert document.human_request is not None
    assert document.human_request.question == "Keep the fallback?"


@pytest.mark.parametrize(
    "value",
    [
        None,
        [],
        "not an object",
    ],
)
def test_non_object_output_is_rejected(
    value: object,
) -> None:
    with pytest.raises(
        FinalizerResultSchemaError,
        match="must be a JSON object",
    ):
        validate_finalizer_result_document(value)


def test_json_schema_is_strict_and_serializable() -> None:
    schema = finalizer_result_json_schema()

    assert json.dumps(schema)
    assert schema["additionalProperties"] is False

    properties = schema["properties"]
    assert isinstance(properties, dict)

    for forbidden_field in (
        "outcome",
        "stage_id",
        "stage_number",
        "verification",
        "completed_plan_stages",
        "plan_status",
    ):
        assert forbidden_field not in properties

    sections = properties["sections"]
    assert isinstance(sections, dict)

    items = sections["items"]
    assert isinstance(items, dict)
    assert items["additionalProperties"] is False


def test_json_schema_supports_flexible_sections() -> None:
    schema = finalizer_result_json_schema()
    properties = schema["properties"]

    assert isinstance(properties, dict)

    sections = properties["sections"]
    assert isinstance(sections, dict)
    assert "minItems" not in sections

    items = sections["items"]
    assert isinstance(items, dict)

    item_properties = items["properties"]
    assert isinstance(item_properties, dict)

    target = item_properties["target"]
    assert isinstance(target, dict)
    assert set(target["enum"]) == {
        "completed_work",
        "architecture",
        "known_issues",
        "next_actions",
        "additional",
    }


def test_json_schema_and_runtime_share_required_fields() -> None:
    schema = finalizer_result_json_schema()
    required = schema["required"]

    assert isinstance(required, list)
    assert set(required) == set(_valid_result())



def test_development_and_human_request_are_mutually_exclusive() -> None:
    raw = _valid_result()
    raw["human_request"] = {
        "question": "Which approach should be used?",
        "recommendation": "Use the safer option.",
        "fallback": "Pause development.",
    }

    with pytest.raises(
        FinalizerResultSchemaError,
        match=(
            "human_request must be null when "
            "current_stage_acceptance_incomplete is true"
        ),
    ):
        validate_finalizer_result_document(raw)


@pytest.mark.parametrize(
    "value",
    [
        "null",
        "NULL",
        "  null  ",
        "\tNuLl\n",
    ],
)
def test_literal_null_string_is_normalized_when_not_needed(
    value: str,
) -> None:
    raw = _valid_result()
    raw["current_stage_acceptance_incomplete"] = False
    raw["acceptance_gap_reason"] = value

    document = validate_finalizer_result_document(raw)

    assert document.current_stage_acceptance_incomplete is False
    assert document.acceptance_gap_reason is None


def test_literal_null_string_does_not_hide_required_reason() -> None:
    raw = _valid_result()
    raw["current_stage_acceptance_incomplete"] = True
    raw["acceptance_gap_reason"] = "null"

    with pytest.raises(
        FinalizerResultSchemaError,
        match=(
            "acceptance_gap_reason is required when "
            "current_stage_acceptance_incomplete is true"
        ),
    ):
        validate_finalizer_result_document(raw)


def test_non_null_reason_is_not_coerced() -> None:
    raw = _valid_result()
    raw["current_stage_acceptance_incomplete"] = True
    raw["acceptance_gap_reason"] = (
        "Null handling still requires development."
    )

    document = validate_finalizer_result_document(raw)

    assert document.current_stage_acceptance_incomplete is True
    assert document.acceptance_gap_reason == (
        "Null handling still requires development."
    )
