"""Controller-owned authoritative Requirement revision freezing.

A Requirement Revision is an immutable snapshot of an explicitly supplied set
of authoritative Requirement Markdown files.

This module deliberately does not:

- discover Requirement files automatically;
- reinterpret Requirement semantics;
- rewrite Requirement prose;
- create a new revision merely because source files drift;
- integrate with AutonomousState or the autonomous control loop.

Revision artifacts live under the task runtime directory, outside the target
product repository.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Literal, Protocol

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

from long_agent_orchestrator.requirement_contract_runtime import (
    ParsedRequirement,
    RequirementContractError,
    build_requirement_index,
    parse_requirement_markdown,
)
from long_agent_orchestrator.runtime_json import (
    RuntimeJsonError,
    atomic_write_json,
    load_json_object,
)

SCHEMA_VERSION = 1

_REQUIREMENTS_DIR = "requirements"
_MANIFEST_FILENAME = "manifest.json"

_REVISION_RE = re.compile(
    r"^REQREV-(?P<number>[0-9]{6})$"
)

_SHA256_PATTERN = r"^sha256:[0-9a-f]{64}$"

_SET_FINGERPRINT_DOMAIN = (
    b"long-agent-orchestrator.requirement-set.v1\x00"
)


class RequirementRevisionError(ValueError):
    """Base error for Requirement Revision operations."""


class RequirementRevisionSourceError(RequirementRevisionError):
    """An authoritative Requirement source path is invalid or unsafe."""


class RequirementRevisionManifestError(RequirementRevisionError):
    """A Requirement Revision manifest is malformed or inconsistent."""


class RequirementRevisionIntegrityError(RequirementRevisionError):
    """Frozen Requirement bytes no longer match their manifest."""


class RequirementRevisionFile(BaseModel):
    """One frozen authoritative Requirement source file."""

    model_config = ConfigDict(extra="forbid")

    source_path: str = Field(min_length=1)
    frozen_path: str = Field(min_length=1)
    fingerprint: str = Field(
        pattern=_SHA256_PATTERN,
    )


class RequirementRevisionManifest(BaseModel):
    """Strict thin manifest for one frozen Requirement Revision."""

    model_config = ConfigDict(extra="forbid")

    schema_version: int = SCHEMA_VERSION
    requirement_revision_id: str = Field(
        pattern=r"^REQREV-[0-9]{6}$",
    )
    created_at: str = Field(min_length=1)
    fingerprint: str = Field(
        pattern=_SHA256_PATTERN,
    )
    files: list[RequirementRevisionFile] = Field(
        min_length=1,
    )

    @model_validator(mode="after")
    def _validate_manifest(
        self,
    ) -> RequirementRevisionManifest:
        if self.schema_version != SCHEMA_VERSION:
            raise ValueError(
                f"schema_version must be {SCHEMA_VERSION}"
            )

        try:
            created = datetime.fromisoformat(
                self.created_at,
            )
        except ValueError as exc:
            raise ValueError(
                "created_at must be a valid ISO-8601 datetime"
            ) from exc

        if created.tzinfo is None:
            raise ValueError(
                "created_at must include timezone information"
            )

        source_paths = [
            entry.source_path
            for entry in self.files
        ]

        if source_paths != sorted(source_paths):
            raise ValueError(
                "manifest files must be sorted by source_path"
            )

        if len(source_paths) != len(set(source_paths)):
            raise ValueError(
                "manifest contains duplicate source_path values"
            )

        frozen_paths = [
            entry.frozen_path
            for entry in self.files
        ]

        if len(frozen_paths) != len(set(frozen_paths)):
            raise ValueError(
                "manifest contains duplicate frozen_path values"
            )

        for entry in self.files:
            if "\\" in entry.source_path:
                raise ValueError(
                    "source_path must use POSIX separators"
                )

            pure_source = PurePosixPath(
                entry.source_path
            )

            if pure_source.is_absolute():
                raise ValueError(
                    "source_path must be repository-relative"
                )

            if (
                entry.source_path
                != pure_source.as_posix()
            ):
                raise ValueError(
                    "source_path must be canonical POSIX relative path"
                )

            if (
                not pure_source.parts
                or ".." in pure_source.parts
                or pure_source.as_posix() == "."
            ):
                raise ValueError(
                    "source_path must not escape the repository"
                )

            expected_frozen = (
                PurePosixPath("files")
                / pure_source
            ).as_posix()

            if entry.frozen_path != expected_frozen:
                raise ValueError(
                    "frozen_path must equal "
                    f"'files/{entry.source_path}'"
                )

        return self


@dataclass(frozen=True, slots=True)
class FrozenRequirementSource:
    """One integrity-checked frozen Requirement Markdown source."""

    source_path: str
    markdown: str


RequirementSourceDriftType = Literal[
    "modified",
    "missing",
    "not_regular_file",
    "path_escape",
]


@dataclass(frozen=True, slots=True)
class RequirementSourceDriftEntry:
    """One classified drift entry for one authoritative source path.

    ``drift_type`` semantics:

    ``modified``
        The path still resolves to a regular file inside the repository,
        but its exact bytes no longer match the frozen fingerprint.

    ``missing``
        The path no longer exists.

    ``not_regular_file``
        The path exists but is no longer a regular file.

    ``path_escape``
        The path resolves outside the repository root.
    """

    source_path: str
    drift_type: RequirementSourceDriftType


@dataclass(frozen=True, slots=True)
class RequirementSourceComparison:
    """Comparison between current source files and one frozen revision."""

    matches: bool
    frozen_fingerprint: str
    current_fingerprint: str | None
    changed_paths: tuple[str, ...]
    unavailable_paths: tuple[str, ...]
    drift_entries: tuple[
        RequirementSourceDriftEntry,
        ...,
    ] = ()


class _HashLike(Protocol):
    """Minimal hash object interface used by framed fingerprinting."""

    def update(
        self,
        data: bytes,
        /,
    ) -> None:
        ...


@dataclass(frozen=True, slots=True)
class _SourceSnapshot:
    source_path: str
    resolved_path: Path
    content: bytes
    fingerprint: str


def requirement_revisions_root(
    task_directory: Path,
) -> Path:
    """Return the task-local Requirement Revision root."""

    return (
        task_directory
        / _REQUIREMENTS_DIR
    )


def requirement_revision_path(
    task_directory: Path,
    requirement_revision_id: str,
) -> Path:
    """Return one task-local Requirement Revision directory."""

    if _REVISION_RE.fullmatch(
        requirement_revision_id
    ) is None:
        raise ValueError(
            "requirement_revision_id must use "
            "REQREV-000001 format"
        )

    return (
        requirement_revisions_root(
            task_directory
        )
        / requirement_revision_id
    )


def _sha256_bytes(
    content: bytes,
) -> str:
    return (
        "sha256:"
        + hashlib.sha256(content).hexdigest()
    )


def _update_framed_bytes(
    digest: _HashLike,
    content: bytes,
) -> None:
    """Hash one unambiguous length-delimited byte sequence."""

    digest.update(
        len(content).to_bytes(
            8,
            byteorder="big",
            signed=False,
        )
    )
    digest.update(content)


def _requirement_set_fingerprint(
    sources: list[_SourceSnapshot],
) -> str:
    """Hash canonical paths plus exact source bytes, order-independently."""

    digest = hashlib.sha256()
    digest.update(_SET_FINGERPRINT_DOMAIN)

    ordered = sorted(
        sources,
        key=lambda item: item.source_path,
    )

    digest.update(
        len(ordered).to_bytes(
            8,
            byteorder="big",
            signed=False,
        )
    )

    for source in ordered:
        _update_framed_bytes(
            digest,
            source.source_path.encode(
                "utf-8"
            ),
        )
        _update_framed_bytes(
            digest,
            source.content,
        )

    return (
        "sha256:"
        + digest.hexdigest()
    )


def _resolved_repository(
    repository_path: Path,
) -> Path:
    try:
        resolved = repository_path.resolve(
            strict=True,
        )
    except FileNotFoundError as exc:
        raise RequirementRevisionSourceError(
            f"repository does not exist: "
            f"{repository_path}"
        ) from exc

    if not resolved.is_dir():
        raise RequirementRevisionSourceError(
            f"repository path is not a directory: "
            f"{repository_path}"
        )

    return resolved


def _resolve_source(
    *,
    repository_root: Path,
    source_path: Path,
) -> tuple[str, Path]:
    candidate = (
        source_path
        if source_path.is_absolute()
        else repository_root / source_path
    )

    try:
        resolved = candidate.resolve(
            strict=True,
        )
    except FileNotFoundError as exc:
        raise RequirementRevisionSourceError(
            f"Requirement source does not exist: "
            f"{source_path}"
        ) from exc

    try:
        relative = resolved.relative_to(
            repository_root
        )
    except ValueError as exc:
        raise RequirementRevisionSourceError(
            "Requirement source must be inside "
            f"the repository: {source_path}"
        ) from exc

    if not resolved.is_file():
        raise RequirementRevisionSourceError(
            "Requirement source must be a regular file: "
            f"{source_path}"
        )

    canonical = relative.as_posix()

    if not canonical or canonical == ".":
        raise RequirementRevisionSourceError(
            f"invalid Requirement source path: "
            f"{source_path}"
        )

    return canonical, resolved


def _snapshot_sources(
    *,
    repository_path: Path,
    source_paths: list[Path]
    | tuple[Path, ...],
) -> list[_SourceSnapshot]:
    if not source_paths:
        raise RequirementRevisionSourceError(
            "at least one authoritative Requirement "
            "source file is required"
        )

    repository_root = _resolved_repository(
        repository_path
    )

    snapshots: list[_SourceSnapshot] = []
    seen: set[str] = set()

    for supplied_path in source_paths:
        source_path, resolved = _resolve_source(
            repository_root=repository_root,
            source_path=supplied_path,
        )

        if source_path in seen:
            raise RequirementRevisionSourceError(
                "duplicate canonical Requirement source: "
                f"{source_path}"
            )

        seen.add(source_path)

        content = resolved.read_bytes()

        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise RequirementRevisionSourceError(
                "Requirement source must be valid UTF-8: "
                f"{source_path}"
            ) from exc

        snapshots.append(
            _SourceSnapshot(
                source_path=source_path,
                resolved_path=resolved,
                content=content,
                fingerprint=_sha256_bytes(
                    content
                ),
            )
        )

        # Validate the authoritative contract before a revision can exist.
        try:
            parse_requirement_markdown(
                text,
                source_file=source_path,
            )
        except RequirementContractError as exc:
            raise RequirementRevisionSourceError(
                "Requirement source does not satisfy "
                f"the authoritative contract: {exc}"
            ) from exc

    # Enforce Requirement ID uniqueness across the whole revision.
    parsed: list[ParsedRequirement] = []

    for source in snapshots:
        parsed.extend(
            parse_requirement_markdown(
                source.content.decode(
                    "utf-8"
                ),
                source_file=source.source_path,
            )
        )

    try:
        build_requirement_index(parsed)
    except RequirementContractError as exc:
        raise RequirementRevisionSourceError(
            "Requirement source set is invalid: "
            f"{exc}"
        ) from exc

    return sorted(
        snapshots,
        key=lambda item: item.source_path,
    )


def _next_revision_id(
    task_directory: Path,
) -> str:
    root = requirement_revisions_root(
        task_directory
    )

    if not root.exists():
        return "REQREV-000001"

    highest = 0

    for child in root.iterdir():
        if not child.is_dir():
            continue

        match = _REVISION_RE.fullmatch(
            child.name
        )

        if match is None:
            continue

        highest = max(
            highest,
            int(match.group("number")),
        )

    next_number = highest + 1

    if next_number > 999999:
        raise RequirementRevisionError(
            "Requirement Revision ID space exhausted"
        )

    return f"REQREV-{next_number:06d}"


def _write_exact_bytes(
    path: Path,
    content: bytes,
) -> None:
    """Write bytes into an unpublished temporary revision tree."""

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    with path.open("wb") as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())


def create_requirement_revision(
    *,
    repository_path: Path,
    task_directory: Path,
    source_paths: list[Path]
    | tuple[Path, ...],
) -> RequirementRevisionManifest:
    """Explicitly create the next immutable Requirement Revision.

    This function never runs merely because source files changed. A caller must
    explicitly request creation of a new revision.
    """

    sources = _snapshot_sources(
        repository_path=repository_path,
        source_paths=source_paths,
    )

    revision_id = _next_revision_id(
        task_directory
    )
    root = requirement_revisions_root(
        task_directory
    )
    root.mkdir(
        parents=True,
        exist_ok=True,
    )

    target = requirement_revision_path(
        task_directory,
        revision_id,
    )

    if target.exists():
        raise RequirementRevisionError(
            f"Requirement Revision already exists: "
            f"{target}"
        )

    temp_path = Path(
        tempfile.mkdtemp(
            dir=root,
            prefix=f".{revision_id}-",
        )
    )

    try:
        entries: list[
            RequirementRevisionFile
        ] = []

        for source in sources:
            frozen_relative = (
                PurePosixPath("files")
                / PurePosixPath(
                    source.source_path
                )
            ).as_posix()

            frozen_absolute = (
                temp_path
                / Path(frozen_relative)
            )

            _write_exact_bytes(
                frozen_absolute,
                source.content,
            )

            entries.append(
                RequirementRevisionFile(
                    source_path=(
                        source.source_path
                    ),
                    frozen_path=(
                        frozen_relative
                    ),
                    fingerprint=(
                        source.fingerprint
                    ),
                )
            )

        manifest = (
            RequirementRevisionManifest(
                schema_version=SCHEMA_VERSION,
                requirement_revision_id=(
                    revision_id
                ),
                created_at=(
                    datetime.now(
                        UTC
                    ).isoformat()
                ),
                fingerprint=(
                    _requirement_set_fingerprint(
                        sources
                    )
                ),
                files=entries,
            )
        )

        atomic_write_json(
            temp_path / _MANIFEST_FILENAME,
            manifest.model_dump(
                mode="json"
            ),
        )

        # Publish the complete revision only after every frozen file and the
        # manifest have been written successfully.
        os.rename(
            temp_path,
            target,
        )
    except BaseException:
        shutil.rmtree(
            temp_path,
            ignore_errors=True,
        )
        raise

    return manifest


def _manifest_path(
    revision_directory: Path,
) -> Path:
    return (
        revision_directory
        / _MANIFEST_FILENAME
    )


def _validate_manifest_payload(
    data: dict[str, object],
) -> RequirementRevisionManifest:
    try:
        return (
            RequirementRevisionManifest
            .model_validate(data)
        )
    except ValidationError as exc:
        raise RequirementRevisionManifestError(
            str(exc)
        ) from exc


def load_requirement_revision(
    *,
    task_directory: Path,
    requirement_revision_id: str,
) -> RequirementRevisionManifest:
    """Load and integrity-check one frozen Requirement Revision."""

    revision_directory = (
        requirement_revision_path(
            task_directory,
            requirement_revision_id,
        )
    )

    try:
        revisions_root_resolved = (
            requirement_revisions_root(
                task_directory
            ).resolve(strict=True)
        )
        revision_directory_resolved = (
            revision_directory.resolve(
                strict=True
            )
        )
    except FileNotFoundError as exc:
        raise RequirementRevisionIntegrityError(
            "Requirement Revision directory is missing: "
            f"{requirement_revision_id}"
        ) from exc

    try:
        revision_directory_resolved.relative_to(
            revisions_root_resolved
        )
    except ValueError as exc:
        raise RequirementRevisionIntegrityError(
            "Requirement Revision directory escapes "
            "the task requirement root"
        ) from exc

    try:
        payload = load_json_object(
            _manifest_path(
                revision_directory
            )
        )
    except RuntimeJsonError as exc:
        raise RequirementRevisionManifestError(
            str(exc)
        ) from exc

    manifest = _validate_manifest_payload(
        payload
    )

    if (
        manifest.requirement_revision_id
        != requirement_revision_id
    ):
        raise RequirementRevisionManifestError(
            "manifest requirement_revision_id "
            "does not match requested revision"
        )

    snapshots: list[
        _SourceSnapshot
    ] = []

    for entry in manifest.files:
        frozen_absolute = (
            revision_directory
            / Path(entry.frozen_path)
        )

        try:
            frozen_resolved = (
                frozen_absolute.resolve(
                    strict=True
                )
            )
        except FileNotFoundError as exc:
            raise RequirementRevisionIntegrityError(
                "frozen Requirement file is missing: "
                f"{entry.frozen_path}"
            ) from exc

        try:
            frozen_resolved.relative_to(
                revision_directory_resolved
            )
        except ValueError as exc:
            raise RequirementRevisionIntegrityError(
                "frozen Requirement file escapes "
                "the revision directory: "
                f"{entry.frozen_path}"
            ) from exc

        if not frozen_resolved.is_file():
            raise RequirementRevisionIntegrityError(
                "frozen Requirement path is not "
                "a regular file: "
                f"{entry.frozen_path}"
            )

        content = (
            frozen_resolved.read_bytes()
        )
        fingerprint = _sha256_bytes(
            content
        )

        if fingerprint != entry.fingerprint:
            raise RequirementRevisionIntegrityError(
                "frozen Requirement fingerprint "
                "mismatch: "
                f"{entry.frozen_path}"
            )

        snapshots.append(
            _SourceSnapshot(
                source_path=entry.source_path,
                resolved_path=(
                    frozen_absolute
                ),
                content=content,
                fingerprint=fingerprint,
            )
        )

    actual_set_fingerprint = (
        _requirement_set_fingerprint(
            snapshots
        )
    )

    if (
        actual_set_fingerprint
        != manifest.fingerprint
    ):
        raise RequirementRevisionIntegrityError(
            "Requirement-set fingerprint "
            "does not match frozen files"
        )

    return manifest


def load_frozen_requirement_sources(
    *,
    task_directory: Path,
    requirement_revision_id: str,
) -> tuple[FrozenRequirementSource, ...]:
    """Load exact UTF-8 Markdown from one validated frozen revision.

    The current repository Requirement files are never consulted.
    The revision manifest and all frozen file fingerprints are validated
    before source content is returned.
    """
    manifest = load_requirement_revision(
        task_directory=task_directory,
        requirement_revision_id=(
            requirement_revision_id
        ),
    )

    revision_directory = (
        requirement_revision_path(
            task_directory,
            requirement_revision_id,
        )
    )

    try:
        revision_directory_resolved = (
            revision_directory.resolve(
                strict=True
            )
        )
    except FileNotFoundError as exc:
        raise RequirementRevisionIntegrityError(
            "Requirement Revision directory "
            "disappeared while loading sources: "
            f"{requirement_revision_id}"
        ) from exc

    sources: list[
        FrozenRequirementSource
    ] = []

    for entry in manifest.files:
        frozen_path = (
            revision_directory
            / Path(entry.frozen_path)
        )

        try:
            frozen_resolved = (
                frozen_path.resolve(
                    strict=True
                )
            )
        except FileNotFoundError as exc:
            raise RequirementRevisionIntegrityError(
                "frozen Requirement source disappeared "
                "while loading: "
                f"{entry.frozen_path}"
            ) from exc

        try:
            frozen_resolved.relative_to(
                revision_directory_resolved
            )
        except ValueError as exc:
            raise RequirementRevisionIntegrityError(
                "frozen Requirement source escapes "
                "the revision directory while loading: "
                f"{entry.frozen_path}"
            ) from exc

        if not frozen_resolved.is_file():
            raise RequirementRevisionIntegrityError(
                "frozen Requirement source is not "
                "a regular file while loading: "
                f"{entry.frozen_path}"
            )

        try:
            content = frozen_resolved.read_bytes()
        except OSError as exc:
            raise RequirementRevisionIntegrityError(
                "unable to read frozen Requirement "
                f"source: {entry.frozen_path}"
            ) from exc

        # Re-check the exact bytes being returned. The revision was already
        # validated above; this closes the validation/read race window.
        if (
            _sha256_bytes(content)
            != entry.fingerprint
        ):
            raise RequirementRevisionIntegrityError(
                "frozen Requirement fingerprint "
                "changed while loading source: "
                f"{entry.frozen_path}"
            )

        try:
            markdown = content.decode(
                "utf-8"
            )
        except UnicodeDecodeError as exc:
            raise RequirementRevisionIntegrityError(
                "frozen Requirement source is "
                "not valid UTF-8: "
                f"{entry.frozen_path}"
            ) from exc

        sources.append(
            FrozenRequirementSource(
                source_path=entry.source_path,
                markdown=markdown,
            )
        )

    return tuple(sources)


def parse_frozen_requirement_revision(
    *,
    task_directory: Path,
    requirement_revision_id: str,
) -> dict[str, ParsedRequirement]:
    """Parse the exact frozen Markdown of one validated revision."""

    manifest = load_requirement_revision(
        task_directory=task_directory,
        requirement_revision_id=(
            requirement_revision_id
        ),
    )

    revision_directory = (
        requirement_revision_path(
            task_directory,
            requirement_revision_id,
        )
    )

    parsed: list[ParsedRequirement] = []

    for entry in manifest.files:
        frozen_absolute = (
            revision_directory
            / Path(entry.frozen_path)
        )

        try:
            text = frozen_absolute.read_bytes().decode(
                "utf-8"
            )
        except UnicodeDecodeError as exc:
            raise RequirementRevisionIntegrityError(
                "frozen Requirement source is "
                "not valid UTF-8: "
                f"{entry.frozen_path}"
            ) from exc

        try:
            parsed.extend(
                parse_requirement_markdown(
                    text,
                    source_file=(
                        entry.source_path
                    ),
                )
            )
        except RequirementContractError as exc:
            raise RequirementRevisionIntegrityError(
                "frozen Requirement source no "
                "longer satisfies its contract: "
                f"{exc}"
            ) from exc

    try:
        return build_requirement_index(
            parsed
        )
    except RequirementContractError as exc:
        raise RequirementRevisionIntegrityError(
            "frozen Requirement set is invalid: "
            f"{exc}"
        ) from exc


def compare_requirement_sources(
    *,
    repository_path: Path,
    task_directory: Path,
    requirement_revision_id: str,
) -> RequirementSourceComparison:
    """Compare current source bytes with one frozen Requirement Revision.

    Drift is reported only. This function never creates a new revision.
    """

    manifest = load_requirement_revision(
        task_directory=task_directory,
        requirement_revision_id=(
            requirement_revision_id
        ),
    )

    repository_root = _resolved_repository(
        repository_path
    )

    current_snapshots: list[
        _SourceSnapshot
    ] = []
    changed_paths: list[str] = []
    unavailable_paths: list[str] = []
    drift_entries: list[
        RequirementSourceDriftEntry
    ] = []

    for entry in manifest.files:
        lexical_path = (
            repository_root
            / Path(entry.source_path)
        )

        try:
            resolved = lexical_path.resolve(
                strict=True,
            )
        except FileNotFoundError:
            unavailable_paths.append(
                entry.source_path
            )
            drift_entries.append(
                RequirementSourceDriftEntry(
                    source_path=(
                        entry.source_path
                    ),
                    drift_type="missing",
                )
            )
            continue

        try:
            resolved.relative_to(
                repository_root
            )
        except ValueError:
            unavailable_paths.append(
                entry.source_path
            )
            drift_entries.append(
                RequirementSourceDriftEntry(
                    source_path=(
                        entry.source_path
                    ),
                    drift_type="path_escape",
                )
            )
            continue

        if not resolved.is_file():
            unavailable_paths.append(
                entry.source_path
            )
            drift_entries.append(
                RequirementSourceDriftEntry(
                    source_path=(
                        entry.source_path
                    ),
                    drift_type=(
                        "not_regular_file"
                    ),
                )
            )
            continue

        content = resolved.read_bytes()
        fingerprint = _sha256_bytes(
            content
        )

        if fingerprint != entry.fingerprint:
            changed_paths.append(
                entry.source_path
            )
            drift_entries.append(
                RequirementSourceDriftEntry(
                    source_path=(
                        entry.source_path
                    ),
                    drift_type="modified",
                )
            )

        current_snapshots.append(
            _SourceSnapshot(
                source_path=(
                    entry.source_path
                ),
                resolved_path=resolved,
                content=content,
                fingerprint=fingerprint,
            )
        )

    if unavailable_paths:
        current_fingerprint = None
    else:
        current_fingerprint = (
            _requirement_set_fingerprint(
                current_snapshots
            )
        )

    matches = (
        not changed_paths
        and not unavailable_paths
        and current_fingerprint
        == manifest.fingerprint
    )

    return RequirementSourceComparison(
        matches=matches,
        frozen_fingerprint=(
            manifest.fingerprint
        ),
        current_fingerprint=(
            current_fingerprint
        ),
        changed_paths=tuple(
            sorted(changed_paths)
        ),
        unavailable_paths=tuple(
            sorted(unavailable_paths)
        ),
        drift_entries=tuple(
            sorted(
                drift_entries,
                key=(
                    lambda item: (
                        item.source_path
                    )
                ),
            )
        ),
    )
