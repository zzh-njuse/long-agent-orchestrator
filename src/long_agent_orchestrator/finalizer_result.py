"""Flexible structured output contract for a recovery finalizer.

The outer control fields are strict. Technical narrative is represented by a
flexible ordered section list so the finalizer is not forced to invent content
for fixed document headings.
"""

from dataclasses import dataclass
from typing import Literal, cast

from long_agent_orchestrator.handoff_docs import (
    REQUIRED_HANDOFF_SECTIONS,
)
from long_agent_orchestrator.stage_result import HumanRequest

SCHEMA_VERSION = 1

FinalizerSectionTarget = Literal[
    "completed_work",
    "architecture",
    "known_issues",
    "next_actions",
    "additional",
]

_SECTION_TARGETS = frozenset(
    {
        "completed_work",
        "architecture",
        "known_issues",
        "next_actions",
        "additional",
    }
)

_TOP_LEVEL_KEYS = frozenset(
    {
        "schema_version",
        "summary",
        "sections",
        "needs_development",
        "development_reason",
        "human_request",
    }
)

_SECTION_KEYS = frozenset(
    {
        "target",
        "title",
        "markdown",
    }
)

_HUMAN_REQUEST_KEYS = frozenset(
    {
        "question",
        "recommendation",
        "fallback",
    }
)

_RESERVED_ADDITIONAL_TITLES = frozenset(
    title.casefold()
    for title in REQUIRED_HANDOFF_SECTIONS
)


class FinalizerResultSchemaError(ValueError):
    """The finalizer structured output does not satisfy its contract."""


@dataclass(frozen=True)
class FinalizerSection:
    """One ordered unit of flexible technical narrative."""

    target: FinalizerSectionTarget
    title: str | None
    markdown: str


@dataclass(frozen=True)
class FinalizerResultDocument:
    """Technical narrative returned by a read-only recovery finalizer."""

    schema_version: int
    summary: str
    sections: tuple[FinalizerSection, ...]
    needs_development: bool
    development_reason: str | None
    human_request: HumanRequest | None


def _require_exact_keys(
    data: dict[str, object],
    expected: frozenset[str],
    *,
    location: str,
) -> None:
    unknown = set(data) - expected
    if unknown:
        raise FinalizerResultSchemaError(
            f"{location} contains unknown fields: "
            f"{', '.join(sorted(unknown))}"
        )

    missing = expected - set(data)
    if missing:
        raise FinalizerResultSchemaError(
            f"{location} is missing required fields: "
            f"{', '.join(sorted(missing))}"
        )


def _require_non_empty_string(
    data: dict[str, object],
    key: str,
    *,
    location: str,
) -> str:
    value = data.get(key)

    if not isinstance(value, str):
        raise FinalizerResultSchemaError(
            f"{location}.{key} must be a string"
        )

    if not value.strip():
        raise FinalizerResultSchemaError(
            f"{location}.{key} must not be blank"
        )

    return value


def _validate_optional_title(
    value: object,
    *,
    location: str,
) -> str | None:
    if value is None:
        return None

    if not isinstance(value, str):
        raise FinalizerResultSchemaError(
            f"{location}.title must be a string or null"
        )

    if not value.strip():
        raise FinalizerResultSchemaError(
            f"{location}.title must not be blank"
        )

    if "\n" in value or "\r" in value:
        raise FinalizerResultSchemaError(
            f"{location}.title must be a single line"
        )

    return value


def _validate_sections(
    value: object,
) -> tuple[FinalizerSection, ...]:
    if not isinstance(value, list):
        raise FinalizerResultSchemaError(
            "finalizer_result.sections must be a list"
        )

    result: list[FinalizerSection] = []

    for index, item in enumerate(value):
        location = f"finalizer_result.sections[{index}]"

        if not isinstance(item, dict):
            raise FinalizerResultSchemaError(
                f"{location} must be an object"
            )

        _require_exact_keys(
            item,
            _SECTION_KEYS,
            location=location,
        )

        target = item.get("target")
        if (
            not isinstance(target, str)
            or target not in _SECTION_TARGETS
        ):
            raise FinalizerResultSchemaError(
                f"{location}.target must be one of "
                f"{sorted(_SECTION_TARGETS)}"
            )

        title = _validate_optional_title(
            item.get("title"),
            location=location,
        )

        if target == "additional":
            if title is None:
                raise FinalizerResultSchemaError(
                    f"{location}.title is required when "
                    "target is additional"
                )

            if title.strip().casefold() in _RESERVED_ADDITIONAL_TITLES:
                raise FinalizerResultSchemaError(
                    f"{location}.title conflicts with a reserved "
                    "HANDOFF section"
                )

        result.append(
            FinalizerSection(
                target=cast(FinalizerSectionTarget, target),
                title=title,
                markdown=_require_non_empty_string(
                    item,
                    "markdown",
                    location=location,
                ),
            )
        )

    return tuple(result)


def _validate_human_request(
    value: object,
) -> HumanRequest | None:
    if value is None:
        return None

    if not isinstance(value, dict):
        raise FinalizerResultSchemaError(
            "finalizer_result.human_request must be an object or null"
        )

    location = "finalizer_result.human_request"

    _require_exact_keys(
        value,
        _HUMAN_REQUEST_KEYS,
        location=location,
    )

    return HumanRequest(
        question=_require_non_empty_string(
            value,
            "question",
            location=location,
        ),
        recommendation=_require_non_empty_string(
            value,
            "recommendation",
            location=location,
        ),
        fallback=_require_non_empty_string(
            value,
            "fallback",
            location=location,
        ),
    )


def validate_finalizer_result_document(
    data: object,
) -> FinalizerResultDocument:
    """Strictly validate one Claude ``structured_output`` object."""

    if not isinstance(data, dict):
        raise FinalizerResultSchemaError(
            "finalizer_result must be a JSON object"
        )

    _require_exact_keys(
        data,
        _TOP_LEVEL_KEYS,
        location="finalizer_result",
    )

    schema_version = data.get("schema_version")
    if (
        type(schema_version) is not int
        or schema_version != SCHEMA_VERSION
    ):
        raise FinalizerResultSchemaError(
            "finalizer_result.schema_version must be integer "
            f"{SCHEMA_VERSION}"
        )

    needs_development = data.get("needs_development")
    if not isinstance(needs_development, bool):
        raise FinalizerResultSchemaError(
            "finalizer_result.needs_development must be a bool"
        )

    development_reason_value = data.get(
        "development_reason"
    )

    # Some structured-output providers serialize an intended JSON null
    # as the literal string "null". Normalize only that exact sentinel;
    # all other strings retain their ordinary validation semantics.
    if (
        isinstance(development_reason_value, str)
        and development_reason_value.strip().casefold() == "null"
    ):
        development_reason_value = None

    if (
        development_reason_value is not None
        and not isinstance(development_reason_value, str)
    ):
        raise FinalizerResultSchemaError(
            "finalizer_result.development_reason must be "
            "a string or null"
        )

    development_reason = development_reason_value

    if isinstance(development_reason, str):
        if not development_reason.strip():
            raise FinalizerResultSchemaError(
                "finalizer_result.development_reason "
                "must not be blank"
            )

    if needs_development and development_reason is None:
        raise FinalizerResultSchemaError(
            "development_reason is required when "
            "needs_development is true"
        )

    if (
        not needs_development
        and development_reason is not None
    ):
        raise FinalizerResultSchemaError(
            "development_reason must be null when "
            "needs_development is false"
        )

    human_request = _validate_human_request(
        data.get("human_request")
    )

    if (
        needs_development
        and human_request is not None
    ):
        raise FinalizerResultSchemaError(
            "human_request must be null when "
            "needs_development is true"
        )

    return FinalizerResultDocument(
        schema_version=schema_version,
        summary=_require_non_empty_string(
            data,
            "summary",
            location="finalizer_result",
        ),
        sections=_validate_sections(
            data.get("sections")
        ),
        needs_development=needs_development,
        development_reason=development_reason,
        human_request=human_request,
    )


def finalizer_result_json_schema() -> dict[str, object]:
    """Return the strict outer and flexible narrative JSON Schema."""

    non_empty_string: dict[str, object] = {
        "type": "string",
        "minLength": 1,
        "pattern": r"\S",
    }

    single_line_non_empty_string: dict[str, object] = {
        "type": "string",
        "minLength": 1,
        "pattern": r"^[^\r\n]*\S[^\r\n]*$",
    }

    human_request_schema: dict[str, object] = {
        "type": "object",
        "additionalProperties": False,
        "required": [
            "question",
            "recommendation",
            "fallback",
        ],
        "properties": {
            "question": dict(non_empty_string),
            "recommendation": dict(non_empty_string),
            "fallback": dict(non_empty_string),
        },
    }

    return {
        "type": "object",
        "additionalProperties": False,
        "required": sorted(_TOP_LEVEL_KEYS),
        "properties": {
            "schema_version": {
                "type": "integer",
                "const": SCHEMA_VERSION,
            },
            "summary": dict(non_empty_string),
            "sections": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": [
                        "target",
                        "title",
                        "markdown",
                    ],
                    "properties": {
                        "target": {
                            "type": "string",
                            "enum": sorted(_SECTION_TARGETS),
                        },
                        "title": {
                            "anyOf": [
                                dict(
                                    single_line_non_empty_string
                                ),
                                {"type": "null"},
                            ],
                        },
                        "markdown": dict(non_empty_string),
                    },
                },
            },
            "needs_development": {
                "type": "boolean",
            },
            "development_reason": {
                "anyOf": [
                    dict(non_empty_string),
                    {"type": "null"},
                ],
            },
            "human_request": {
                "anyOf": [
                    human_request_schema,
                    {"type": "null"},
                ],
            },
        },
    }
