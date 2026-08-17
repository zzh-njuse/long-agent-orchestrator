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
        "current_stage_acceptance_incomplete",
        "acceptance_gap_reason",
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
    current_stage_acceptance_incomplete: bool
    acceptance_gap_reason: str | None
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

    current_stage_acceptance_incomplete = data.get("current_stage_acceptance_incomplete")
    if not isinstance(current_stage_acceptance_incomplete, bool):
        raise FinalizerResultSchemaError(
            "finalizer_result.current_stage_acceptance_incomplete must be a bool"
        )

    acceptance_gap_reason_value = data.get(
        "acceptance_gap_reason"
    )

    # Some structured-output providers serialize an intended JSON null
    # as the literal string "null". Normalize only that exact sentinel;
    # all other strings retain their ordinary validation semantics.
    if (
        isinstance(acceptance_gap_reason_value, str)
        and acceptance_gap_reason_value.strip().casefold() == "null"
    ):
        acceptance_gap_reason_value = None

    if (
        acceptance_gap_reason_value is not None
        and not isinstance(acceptance_gap_reason_value, str)
    ):
        raise FinalizerResultSchemaError(
            "finalizer_result.acceptance_gap_reason must be "
            "a string or null"
        )

    acceptance_gap_reason = acceptance_gap_reason_value

    if isinstance(acceptance_gap_reason, str):
        if not acceptance_gap_reason.strip():
            raise FinalizerResultSchemaError(
                "finalizer_result.acceptance_gap_reason "
                "must not be blank"
            )

    if current_stage_acceptance_incomplete and acceptance_gap_reason is None:
        raise FinalizerResultSchemaError(
            "acceptance_gap_reason is required when "
            "current_stage_acceptance_incomplete is true"
        )

    if (
        not current_stage_acceptance_incomplete
        and acceptance_gap_reason is not None
    ):
        raise FinalizerResultSchemaError(
            "acceptance_gap_reason must be null when "
            "current_stage_acceptance_incomplete is false"
        )

    human_request = _validate_human_request(
        data.get("human_request")
    )

    if (
        current_stage_acceptance_incomplete
        and human_request is not None
    ):
        raise FinalizerResultSchemaError(
            "human_request must be null when "
            "current_stage_acceptance_incomplete is true"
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
        current_stage_acceptance_incomplete=current_stage_acceptance_incomplete,
        acceptance_gap_reason=acceptance_gap_reason,
        human_request=human_request,
    )


def finalizer_result_json_schema() -> dict[str, object]:
    """Return the strict outer and flexible narrative JSON Schema.

    This is the INTERNAL strict document contract. Since the semantic
    proposal boundary (``finalizer_proposal``), it is no longer sent to
    the model — the provider-facing schema is
    ``finalizer_semantic_proposal_json_schema`` — but it still pins the
    canonical document shape the Controller compiles toward.

    The cross-field semantic contract is expressed as a top-level ``anyOf``
    of two deterministic branches:

    - Branch A (``current_stage_acceptance_incomplete`` true):
      ``acceptance_gap_reason`` must be a non-empty string and
      ``human_request`` must be JSON null.
    - Branch B (``current_stage_acceptance_incomplete`` false):
      ``acceptance_gap_reason`` must be JSON null and ``human_request``
      may be null or a valid HumanRequest object.

    The runtime validator in ``validate_finalizer_result_document`` keeps
    the authoritative strict semantics regardless of how much of this
    schema a provider enforces.
    """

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

    # Branch A: acceptance incomplete. The gap reason is mandatory and
    # human_request must be the JSON null value (never a placeholder
    # object), because the two are mutually exclusive.
    acceptance_incomplete_branch: dict[str, object] = {
        "type": "object",
        "properties": {
            "current_stage_acceptance_incomplete": {
                "const": True,
            },
            "acceptance_gap_reason": dict(non_empty_string),
            "human_request": {"type": "null"},
        },
        "required": [
            "current_stage_acceptance_incomplete",
            "acceptance_gap_reason",
            "human_request",
        ],
    }

    # Branch B: acceptance complete. No gap reason is allowed; a genuine
    # human request object (or null) remains expressible.
    acceptance_complete_branch: dict[str, object] = {
        "type": "object",
        "properties": {
            "current_stage_acceptance_incomplete": {
                "const": False,
            },
            "acceptance_gap_reason": {"type": "null"},
            "human_request": {
                "anyOf": [
                    human_request_schema,
                    {"type": "null"},
                ],
            },
        },
        "required": [
            "current_stage_acceptance_incomplete",
            "acceptance_gap_reason",
            "human_request",
        ],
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
            "current_stage_acceptance_incomplete": {
                "type": "boolean",
            },
            "acceptance_gap_reason": {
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
        "anyOf": [
            acceptance_incomplete_branch,
            acceptance_complete_branch,
        ],
    }
