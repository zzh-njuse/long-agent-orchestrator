import json
import re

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


# ──────────────────────────────────────────────────────────────────
# Provider-facing schema: cross-field acceptance/human_request
# contract branches.
# ──────────────────────────────────────────────────────────────────


def _schema_applies(
    schema: dict[str, object],
    instance: object,
) -> bool:
    """Evaluate the restricted JSON Schema subset the finalizer uses.

    Supports: ``type``, ``const``, ``enum``, ``properties``,
    ``required``, ``additionalProperties``, ``items``, ``anyOf``,
    ``minLength`` and ``pattern``. This mirrors the deterministic
    construction of ``finalizer_result_json_schema`` without requiring
    an external validator dependency.
    """

    schema_type = schema.get("type")

    if schema_type == "object":
        if not isinstance(instance, dict):
            return False
    elif schema_type == "array":
        if not isinstance(instance, list):
            return False
    elif schema_type == "string":
        if not isinstance(instance, str):
            return False
    elif schema_type == "integer":
        if isinstance(instance, bool) or not isinstance(
            instance,
            int,
        ):
            return False
    elif schema_type == "boolean":
        if not isinstance(instance, bool):
            return False
    elif schema_type == "null":
        if instance is not None:
            return False

    if "const" in schema:
        expected = schema["const"]
        if isinstance(expected, bool) or isinstance(instance, bool):
            if instance is not expected:
                return False
        elif instance != expected:
            return False

    if "enum" in schema:
        if instance not in schema["enum"]:
            return False

    if isinstance(instance, str):
        min_length = schema.get("minLength")
        if isinstance(min_length, int) and len(instance) < min_length:
            return False

        pattern = schema.get("pattern")
        if isinstance(pattern, str):
            if re.search(pattern, instance) is None:
                return False

    if "anyOf" in schema:
        alternatives = schema["anyOf"]
        assert isinstance(alternatives, list)

        if not any(
            _schema_applies(alternative, instance)
            for alternative in alternatives
            if isinstance(alternative, dict)
        ):
            return False

    if isinstance(instance, dict):
        properties = schema.get("properties")
        properties = (
            properties if isinstance(properties, dict) else {}
        )

        required = schema.get("required")
        required = (
            required if isinstance(required, list) else []
        )

        for required_key in required:
            if required_key not in instance:
                return False

        for key, value in instance.items():
            if key in properties:
                sub_schema = properties[key]
                assert isinstance(sub_schema, dict)

                if not _schema_applies(sub_schema, value):
                    return False
            elif schema.get("additionalProperties") is False:
                return False

    if isinstance(instance, list):
        items = schema.get("items")

        if isinstance(items, dict):
            for item in instance:
                if not _schema_applies(items, item):
                    return False

    return True


def _placeholder_human_request() -> dict[str, object]:
    return {
        "question": "None",
        "recommendation": "None",
        "fallback": "None",
    }


def test_schema_accepts_incomplete_with_null_human_request() -> None:
    schema = finalizer_result_json_schema()
    raw = _valid_result()

    assert raw["current_stage_acceptance_incomplete"] is True
    assert raw["human_request"] is None

    assert _schema_applies(schema, raw)


def test_schema_rejects_incomplete_with_human_request_object() -> None:
    schema = finalizer_result_json_schema()
    raw = _valid_result()
    raw["human_request"] = {
        "question": "Which approach should be used?",
        "recommendation": "Use the safer option.",
        "fallback": "Pause development.",
    }

    assert not _schema_applies(schema, raw)


def test_schema_rejects_incomplete_with_placeholder_object() -> None:
    schema = finalizer_result_json_schema()
    raw = _valid_result()
    raw["human_request"] = _placeholder_human_request()

    assert not _schema_applies(schema, raw)


def test_schema_rejects_incomplete_without_gap_reason() -> None:
    schema = finalizer_result_json_schema()
    raw = _valid_result()
    raw["acceptance_gap_reason"] = None

    assert not _schema_applies(schema, raw)


def test_schema_accepts_complete_with_null_human_request() -> None:
    schema = finalizer_result_json_schema()
    raw = _valid_result()
    raw["current_stage_acceptance_incomplete"] = False
    raw["acceptance_gap_reason"] = None
    raw["human_request"] = None

    assert _schema_applies(schema, raw)


def test_schema_accepts_complete_with_valid_human_request() -> None:
    schema = finalizer_result_json_schema()
    raw = _valid_result()
    raw["current_stage_acceptance_incomplete"] = False
    raw["acceptance_gap_reason"] = None
    raw["human_request"] = {
        "question": "Keep the fallback?",
        "recommendation": "Keep it for one release.",
        "fallback": "Remove it next stage.",
    }

    assert _schema_applies(schema, raw)


def test_schema_rejects_complete_with_gap_reason() -> None:
    schema = finalizer_result_json_schema()
    raw = _valid_result()
    raw["current_stage_acceptance_incomplete"] = False

    assert not _schema_applies(schema, raw)


def test_schema_exposes_both_cross_field_branches() -> None:
    schema = finalizer_result_json_schema()

    branches = schema.get("anyOf")
    assert isinstance(branches, list)
    assert len(branches) == 2

    incomplete_branch, complete_branch = branches
    assert isinstance(incomplete_branch, dict)
    assert isinstance(complete_branch, dict)

    incomplete_properties = incomplete_branch["properties"]
    assert isinstance(incomplete_properties, dict)
    assert incomplete_properties[
        "current_stage_acceptance_incomplete"
    ] == {"const": True}
    assert incomplete_properties["human_request"] == {
        "type": "null"
    }

    complete_properties = complete_branch["properties"]
    assert isinstance(complete_properties, dict)
    assert complete_properties[
        "current_stage_acceptance_incomplete"
    ] == {"const": False}
    assert complete_properties["acceptance_gap_reason"] == {
        "type": "null"
    }


def test_validator_rejects_placeholder_human_request_when_incomplete() -> None:
    raw = _valid_result()
    raw["human_request"] = _placeholder_human_request()

    with pytest.raises(
        FinalizerResultSchemaError,
        match=(
            "human_request must be null when "
            "current_stage_acceptance_incomplete is true"
        ),
    ):
        validate_finalizer_result_document(raw)


def test_validator_does_not_normalize_placeholder_object_to_null() -> None:
    # Fail closed: an ambiguous placeholder object in the incomplete
    # branch must be rejected outright, never silently coerced to null.
    raw = _valid_result()
    raw["human_request"] = _placeholder_human_request()

    with pytest.raises(FinalizerResultSchemaError):
        validate_finalizer_result_document(raw)
