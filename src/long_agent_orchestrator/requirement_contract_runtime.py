"""Strict mechanical parser for authoritative Requirement Markdown.

The parser deliberately does not interpret or normalize Requirement semantics.

It extracts only:

- Requirement IDs;
- structured Required / Verification metadata;
- source locations;
- mechanical clause references such as REQ, PRE-1, ACC-1, FAIL-1, VC-1.

The authoritative natural-language meaning remains in the source Markdown.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

VerificationMode = Literal["auto", "manual", "hybrid"]

_HEADING_RE = re.compile(
    r"^###[ \t]+"
    r"(?P<requirement_id>[A-Za-z0-9][A-Za-z0-9._-]*)"
    r"[ \t]+—[ \t]+"
    r"(?P<title>\S(?:.*\S)?)"
    r"[ \t]*$"
)

_FIELD_RE = re.compile(
    r"^(?P<field>"
    r"Required|"
    r"Verification|"
    r"Requirement|"
    r"Preconditions|"
    r"Acceptance|"
    r"Failure Behavior|"
    r"Verification Constraints|"
    r"References|"
    r"Notes"
    r"):"
    r"(?P<inline>[ \t]*.*)$"
)

_UNKNOWN_FIELD_RE = re.compile(
    r"^(?P<field>[A-Z][A-Za-z0-9 _-]{1,60}):(?:[ \t].*)?$"
)

_LIST_FIELDS = frozenset({
    "Preconditions",
    "Acceptance",
    "Failure Behavior",
    "Verification Constraints",
    "References",
})

_REQUIRED_FIELDS = frozenset({
    "Required",
    "Verification",
    "Requirement",
})

_CLAUSE_PREFIX = {
    "Preconditions": "PRE",
    "Acceptance": "ACC",
    "Failure Behavior": "FAIL",
    "Verification Constraints": "VC",
}


class RequirementContractError(ValueError):
    """Base error for authoritative Requirement contract parsing."""


class RequirementContractFormatError(RequirementContractError):
    """Requirement Markdown does not satisfy the strict structural contract."""


class DuplicateRequirementIdError(RequirementContractError):
    """A Requirement ID occurs more than once in the parsed requirement set."""


@dataclass(frozen=True, slots=True)
class RequirementClauseLocation:
    """Mechanical address of one authoritative Requirement clause.

    The prose itself is intentionally not copied into this object.
    Line numbers are one-based and refer to the source Markdown.
    """

    ref: str
    start_line: int
    end_line: int


@dataclass(frozen=True, slots=True)
class RequirementReferenceLocation:
    """Source location of one explicit authoritative Reference entry.

    Reference prose is not copied into runtime metadata. Callers that need the
    exact reference value read it from the authoritative source using this
    location.
    """

    start_line: int
    end_line: int


@dataclass(frozen=True, slots=True)
class ParsedRequirement:
    """Mechanically parsed metadata for one authoritative Requirement."""

    requirement_id: str
    source_file: str
    heading_line: int
    required: bool
    verification: VerificationMode
    clauses: tuple[RequirementClauseLocation, ...]
    references: tuple[RequirementReferenceLocation, ...]

    @property
    def clause_refs(self) -> tuple[str, ...]:
        """Return clause references in authoritative source order."""

        return tuple(clause.ref for clause in self.clauses)


@dataclass(frozen=True, slots=True)
class _Section:
    name: str
    header_line: int
    inline_value: str
    body: tuple[tuple[int, str], ...]


def _error(
    source_file: str,
    line_number: int,
    message: str,
) -> RequirementContractFormatError:
    return RequirementContractFormatError(
        f"{source_file}:{line_number}: {message}"
    )


def _parse_required(
    section: _Section,
    source_file: str,
) -> bool:
    if section.body:
        nonblank = [
            line_number
            for line_number, text in section.body
            if text.strip()
        ]
        if nonblank:
            raise _error(
                source_file,
                nonblank[0],
                "Required must be an inline scalar field",
            )

    value = section.inline_value.strip()

    if value == "yes":
        return True
    if value == "no":
        return False

    raise _error(
        source_file,
        section.header_line,
        "Required must be exactly 'yes' or 'no'",
    )


def _parse_verification(
    section: _Section,
    source_file: str,
) -> VerificationMode:
    if section.body:
        nonblank = [
            line_number
            for line_number, text in section.body
            if text.strip()
        ]
        if nonblank:
            raise _error(
                source_file,
                nonblank[0],
                "Verification must be an inline scalar field",
            )

    value = section.inline_value.strip()

    if value not in {"auto", "manual", "hybrid"}:
        raise _error(
            source_file,
            section.header_line,
            "Verification must be exactly 'auto', 'manual', or 'hybrid'",
        )

    return value  # type: ignore[return-value]


def _require_nonempty_prose(
    section: _Section,
    source_file: str,
) -> RequirementClauseLocation:
    if section.inline_value.strip():
        if any(text.strip() for _, text in section.body):
            first = next(
                line_number
                for line_number, text in section.body
                if text.strip()
            )
            raise _error(
                source_file,
                first,
                "Requirement must use either inline prose or body prose, not both",
            )

        return RequirementClauseLocation(
            ref="REQ",
            start_line=section.header_line,
            end_line=section.header_line,
        )

    content_lines = [
        (line_number, text)
        for line_number, text in section.body
        if text.strip()
    ]

    if not content_lines:
        raise _error(
            source_file,
            section.header_line,
            "Requirement must contain non-empty prose",
        )

    return RequirementClauseLocation(
        ref="REQ",
        start_line=content_lines[0][0],
        end_line=content_lines[-1][0],
    )


@dataclass(frozen=True, slots=True)
class _ListItem:
    start_line: int
    end_line: int


def _parse_list_section(
    section: _Section,
    source_file: str,
) -> tuple[_ListItem, ...]:
    """Parse an unambiguous top-level Markdown bullet list.

    One logical item starts with ``- ``.

    A logical item may continue on later non-empty lines only when those lines
    are explicitly indented. Nested bullets are intentionally unsupported in
    protocol version 0.1.

    The item prose is not returned. Only source locations are retained.
    """

    if section.inline_value.strip():
        raise _error(
            source_file,
            section.header_line,
            f"{section.name} must use Markdown bullet items below the field",
        )

    items: list[_ListItem] = []
    current_start: int | None = None
    current_end: int | None = None

    def flush_item() -> None:
        nonlocal current_start
        nonlocal current_end

        if current_start is None or current_end is None:
            return

        items.append(
            _ListItem(
                start_line=current_start,
                end_line=current_end,
            )
        )
        current_start = None
        current_end = None

    for line_number, text in section.body:
        if not text.strip():
            continue

        if text.startswith("- "):
            item_text = text[2:].strip()

            if not item_text:
                raise _error(
                    source_file,
                    line_number,
                    f"{section.name} contains an empty bullet",
                )

            flush_item()
            current_start = line_number
            current_end = line_number
            continue

        is_indented = (
            text.startswith("  ")
            or text.startswith("\t")
        )

        if is_indented and current_start is not None:
            stripped = text.strip()

            if stripped.startswith("- "):
                raise _error(
                    source_file,
                    line_number,
                    f"{section.name} nested bullets are not supported",
                )

            current_end = line_number
            continue

        raise _error(
            source_file,
            line_number,
            f"{section.name} entries must start with '- '; "
            "continuation lines must be explicitly indented",
        )

    flush_item()

    if not items:
        raise _error(
            source_file,
            section.header_line,
            f"{section.name} must contain at least one bullet when present",
        )

    return tuple(items)


def _parse_sections(
    *,
    lines: list[str],
    start_index: int,
    end_index: int,
    source_file: str,
) -> dict[str, _Section]:
    sections: dict[str, _Section] = {}

    current_name: str | None = None
    current_header_line: int | None = None
    current_inline = ""
    current_body: list[tuple[int, str]] = []

    def flush() -> None:
        nonlocal current_name
        nonlocal current_header_line
        nonlocal current_inline
        nonlocal current_body

        if current_name is None or current_header_line is None:
            return

        sections[current_name] = _Section(
            name=current_name,
            header_line=current_header_line,
            inline_value=current_inline,
            body=tuple(current_body),
        )

        current_name = None
        current_header_line = None
        current_inline = ""
        current_body = []

    for index in range(start_index, end_index):
        line = lines[index]
        line_number = index + 1

        field_match = _FIELD_RE.match(line)

        if field_match is not None:
            field_name = field_match.group("field")

            if field_name in sections or field_name == current_name:
                raise _error(
                    source_file,
                    line_number,
                    f"duplicate structured field: {field_name}",
                )

            flush()

            current_name = field_name
            current_header_line = line_number
            current_inline = field_match.group("inline")
            current_body = []
            continue

        unknown_match = _UNKNOWN_FIELD_RE.match(line)
        if unknown_match is not None:
            raise _error(
                source_file,
                line_number,
                "unknown structured field: "
                f"{unknown_match.group('field')}",
            )

        if current_name is None:
            if line.strip():
                raise _error(
                    source_file,
                    line_number,
                    "non-empty content appears before the first structured field",
                )
            continue

        current_body.append((line_number, line))

    flush()
    return sections


def parse_requirement_markdown(
    text: str,
    *,
    source_file: str,
) -> tuple[ParsedRequirement, ...]:
    """Strictly parse one authoritative Requirement Markdown document.

    The result contains no copied Requirement prose and no model-generated
    interpretation. It contains only structural metadata and source locations.
    """

    if not source_file.strip():
        raise ValueError("source_file must not be blank")

    lines = text.splitlines()

    requirement_headings: list[
        tuple[int, re.Match[str]]
    ] = []

    for index, line in enumerate(lines):
        if not line.startswith("###"):
            continue

        match = _HEADING_RE.match(line)

        if match is None:
            raise _error(
                source_file,
                index + 1,
                "level-3 heading must use "
                "'### <ID> — <Title>' Requirement format",
            )

        requirement_headings.append((index, match))

    if not requirement_headings:
        raise RequirementContractFormatError(
            f"{source_file}: no authoritative Requirement blocks found"
        )

    parsed: list[ParsedRequirement] = []
    seen_ids: set[str] = set()

    for position, (heading_index, heading_match) in enumerate(
        requirement_headings
    ):
        requirement_id = heading_match.group("requirement_id")

        if requirement_id in seen_ids:
            raise DuplicateRequirementIdError(
                f"{source_file}:{heading_index + 1}: "
                f"duplicate Requirement ID: {requirement_id}"
            )

        seen_ids.add(requirement_id)

        next_heading_index = (
            requirement_headings[position + 1][0]
            if position + 1 < len(requirement_headings)
            else len(lines)
        )

        sections = _parse_sections(
            lines=lines,
            start_index=heading_index + 1,
            end_index=next_heading_index,
            source_file=source_file,
        )

        missing = sorted(_REQUIRED_FIELDS - sections.keys())
        if missing:
            raise _error(
                source_file,
                heading_index + 1,
                "missing mandatory structured fields: "
                + ", ".join(missing),
            )

        required = _parse_required(
            sections["Required"],
            source_file,
        )
        verification = _parse_verification(
            sections["Verification"],
            source_file,
        )

        clauses: list[RequirementClauseLocation] = [
            _require_nonempty_prose(
                sections["Requirement"],
                source_file,
            )
        ]

        for field_name in (
            "Preconditions",
            "Acceptance",
            "Failure Behavior",
            "Verification Constraints",
        ):
            section = sections.get(field_name)

            if section is None:
                continue

            items = _parse_list_section(
                section,
                source_file,
            )
            prefix = _CLAUSE_PREFIX[field_name]

            for item_index, item in enumerate(
                items,
                start=1,
            ):
                clauses.append(
                    RequirementClauseLocation(
                        ref=f"{prefix}-{item_index}",
                        start_line=item.start_line,
                        end_line=item.end_line,
                    )
                )

        reference_locations: tuple[
            RequirementReferenceLocation,
            ...,
        ] = ()

        references = sections.get("References")
        if references is not None:
            reference_items = _parse_list_section(
                references,
                source_file,
            )
            reference_locations = tuple(
                RequirementReferenceLocation(
                    start_line=item.start_line,
                    end_line=item.end_line,
                )
                for item in reference_items
            )

        notes = sections.get("Notes")
        if notes is not None:
            if (
                not notes.inline_value.strip()
                and not any(
                    body_text.strip()
                    for _, body_text in notes.body
                )
            ):
                raise _error(
                    source_file,
                    notes.header_line,
                    "Notes must not be empty when present",
                )

        parsed.append(
            ParsedRequirement(
                requirement_id=requirement_id,
                source_file=source_file,
                heading_line=heading_index + 1,
                required=required,
                verification=verification,
                clauses=tuple(clauses),
                references=reference_locations,
            )
        )

    return tuple(parsed)


def parse_requirement_file(
    path: Path,
    *,
    source_file: str | None = None,
) -> tuple[ParsedRequirement, ...]:
    """Parse one Requirement file using exact UTF-8 source text."""

    source_name = source_file or path.as_posix()

    return parse_requirement_markdown(
        path.read_text(encoding="utf-8"),
        source_file=source_name,
    )


def build_requirement_index(
    requirements: tuple[ParsedRequirement, ...]
    | list[ParsedRequirement],
) -> dict[str, ParsedRequirement]:
    """Build a globally unique Requirement-ID index."""

    index: dict[str, ParsedRequirement] = {}

    for requirement in requirements:
        existing = index.get(requirement.requirement_id)

        if existing is not None:
            raise DuplicateRequirementIdError(
                "duplicate Requirement ID across authoritative files: "
                f"{requirement.requirement_id} "
                f"({existing.source_file} and {requirement.source_file})"
            )

        index[requirement.requirement_id] = requirement

    return index


def parse_requirement_files(
    paths: list[Path] | tuple[Path, ...],
) -> dict[str, ParsedRequirement]:
    """Parse multiple explicit Requirement files into one unique ID index."""

    requirements: list[ParsedRequirement] = []

    for path in paths:
        requirements.extend(
            parse_requirement_file(path)
        )

    return build_requirement_index(requirements)
