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
import json
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Final, Literal, Protocol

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

# Schema version used for newly created Requirement Revisions.
#
# Schema 1 (legacy) persisted only Requirement Contract sources and used a
# role-blind set fingerprint. Schema 2 binds an explicit ``source_role`` for
# every authoritative source and uses a role-aware set fingerprint, so a
# source's role is part of the Revision identity and cannot be tampered with
# without breaking integrity validation.
SCHEMA_VERSION = 2

# Schema 1 revisions remain readable; every schema-1 file is interpreted as a
# ``requirement_contract`` source and its original role-blind fingerprint
# semantics stay valid.
_LEGACY_SCHEMA_VERSION = 1

_SUPPORTED_SCHEMA_VERSIONS = frozenset(
    {
        _LEGACY_SCHEMA_VERSION,
        SCHEMA_VERSION,
    }
)

_REQUIREMENTS_DIR = "requirements"
_MANIFEST_FILENAME = "manifest.json"

_REVISION_RE = re.compile(
    r"^REQREV-(?P<number>[0-9]{6})$"
)

_SHA256_PATTERN = r"^sha256:[0-9a-f]{64}$"

# Authoritative source roles.
#
# ``requirement_contract``
#     A source that must satisfy the strict Requirement Contract. It is parsed
#     into tracked Requirement IDs and drives Requirement State, the Auditor,
#     and the Verified Gate. Only this role may create tracked Requirements.
#
# ``authoritative_reference``
#     An authoritative supporting specification. It is frozen, hashed, and
#     drift-protected exactly like a contract, and it is supplied to the
#     Auditor as binding interpretation/acceptance context, but it is never
#     parsed as a Requirement Contract and can never create a Requirement ID
#     or alter Required / Verification authority.
ROLE_REQUIREMENT_CONTRACT: Final = (
    "requirement_contract"
)
ROLE_AUTHORITATIVE_REFERENCE: Final = (
    "authoritative_reference"
)

SourceRole = Literal[
    "requirement_contract",
    "authoritative_reference",
]

# Legacy (schema 1) role-blind set-fingerprint domain. Kept byte-for-byte so
# persisted schema-1 revisions validate with their original fingerprint.
_SET_FINGERPRINT_DOMAIN_V1 = (
    b"long-agent-orchestrator.requirement-set.v1\x00"
)

# Schema-2 role-aware set-fingerprint domain. Distinct from v1 so a revision
# identity always reflects the fingerprint semantics that produced it.
_SET_FINGERPRINT_DOMAIN_V2 = (
    b"long-agent-orchestrator.requirement-set.v2\x00"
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
    """One frozen authoritative Requirement source file.

    ``source_role`` distinguishes a Requirement Contract Source from an
    Authoritative Reference Source. It participates in the revision
    set fingerprint, so role tampering breaks integrity validation.
    """

    model_config = ConfigDict(extra="forbid")

    source_path: str = Field(min_length=1)
    frozen_path: str = Field(min_length=1)
    fingerprint: str = Field(
        pattern=_SHA256_PATTERN,
    )
    # Required (no default): a schema-2 manifest must bind every source's role
    # explicitly. Schema-1 payloads are normalized to ``requirement_contract``
    # before validation, never silently defaulted here.
    source_role: SourceRole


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
        if (
            self.schema_version
            not in _SUPPORTED_SCHEMA_VERSIONS
        ):
            raise ValueError(
                "schema_version must be one of "
                f"{sorted(_SUPPORTED_SCHEMA_VERSIONS)}"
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

        if not any(
            entry.source_role
            == ROLE_REQUIREMENT_CONTRACT
            for entry in self.files
        ):
            raise ValueError(
                "a Requirement Revision requires at least "
                "one requirement_contract source; "
                "authoritative references alone cannot "
                "establish Requirement authority"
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
    """One integrity-checked frozen Requirement Markdown source.

    ``source_role`` tells consumers whether this source is a Requirement
    Contract Source (defines tracked Requirements) or an Authoritative
    Reference Source (binding supporting specification that never creates
    Requirement IDs). Defaults to ``requirement_contract`` for the many
    historical single-contract constructions.
    """

    source_path: str
    markdown: str
    source_role: SourceRole = (
        ROLE_REQUIREMENT_CONTRACT
    )


def frozen_source_block_markers(
    source_role: SourceRole,
) -> tuple[str, str]:
    """Return distinct BEGIN/END markers for one source role.

    The markers mechanically distinguish a Requirement Contract Source from an
    Authoritative Reference Source in any rendered Auditor prompt.
    """

    if source_role == ROLE_AUTHORITATIVE_REFERENCE:
        return (
            "----- BEGIN FROZEN AUTHORITATIVE REFERENCE SOURCE -----",
            "----- END FROZEN AUTHORITATIVE REFERENCE SOURCE -----",
        )

    return (
        "----- BEGIN FROZEN REQUIREMENT CONTRACT SOURCE -----",
        "----- END FROZEN REQUIREMENT CONTRACT SOURCE -----",
    )


def render_frozen_source_block(
    source: FrozenRequirementSource,
) -> str:
    """Render one frozen source as a role-labeled prompt block."""

    begin_marker, end_marker = (
        frozen_source_block_markers(
            source.source_role
        )
    )

    return "\n".join(
        [
            begin_marker,
            "source_path: "
            + json.dumps(
                source.source_path,
                ensure_ascii=False,
            ),
            f"source_role: {source.source_role}",
            "",
            source.markdown,
            end_marker,
        ]
    )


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
    source_role: SourceRole = (
        ROLE_REQUIREMENT_CONTRACT
    )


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


def _requirement_set_fingerprint_v1(
    sources: list[_SourceSnapshot],
) -> str:
    """Legacy role-blind set fingerprint.

    Hashes canonical paths plus exact source bytes, order-independently. The
    source role is deliberately NOT mixed in: this exact algorithm and domain
    must keep validating every persisted schema-1 revision.
    """

    digest = hashlib.sha256()
    digest.update(_SET_FINGERPRINT_DOMAIN_V1)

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


def _requirement_set_fingerprint_v2(
    sources: list[_SourceSnapshot],
) -> str:
    """Schema-2 role-aware set fingerprint.

    Hashes source role + canonical path + exact source bytes for every source,
    order-independently. Binding the role into the fingerprint makes the source
    role part of the Revision identity: a role change (or any path/byte change)
    produces a different fingerprint and fails integrity validation.
    """

    digest = hashlib.sha256()
    digest.update(_SET_FINGERPRINT_DOMAIN_V2)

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
            source.source_role.encode(
                "utf-8"
            ),
        )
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


def _requirement_set_fingerprint(
    sources: list[_SourceSnapshot],
    *,
    schema_version: int,
) -> str:
    """Dispatch to the set-fingerprint semantics of one schema version.

    A persisted revision is always re-validated with the exact fingerprint
    algorithm that produced it; a revision is never silently reinterpreted
    under a different algorithm.
    """

    if schema_version == _LEGACY_SCHEMA_VERSION:
        return _requirement_set_fingerprint_v1(
            sources
        )

    if schema_version == SCHEMA_VERSION:
        return _requirement_set_fingerprint_v2(
            sources
        )

    raise RequirementRevisionManifestError(
        "unsupported Requirement Revision "
        f"schema_version: {schema_version}"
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


def _snapshot_sources_for_role(
    *,
    repository_root: Path,
    source_paths: list[Path]
    | tuple[Path, ...],
    source_role: SourceRole,
    validate_contract: bool,
) -> list[_SourceSnapshot]:
    """Snapshot one role's authoritative sources.

    Both roles must satisfy the same safe file/path/UTF-8 authority
    requirements. Only ``validate_contract=True`` sources must additionally
    satisfy the strict Requirement Contract; Authoritative References may
    contain ordinary Markdown headings and no Requirement blocks at all.
    """

    role_label = (
        "Requirement contract"
        if source_role
        == ROLE_REQUIREMENT_CONTRACT
        else "Authoritative reference"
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
                "duplicate canonical source in role "
                f"{source_role}: {source_path}"
            )

        seen.add(source_path)

        content = resolved.read_bytes()

        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise RequirementRevisionSourceError(
                f"{role_label} source must be valid "
                f"UTF-8: {source_path}"
            ) from exc

        if validate_contract:
            # Validate the authoritative contract before a revision can
            # exist. References are never parsed as contracts.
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

        snapshots.append(
            _SourceSnapshot(
                source_path=source_path,
                resolved_path=resolved,
                content=content,
                fingerprint=_sha256_bytes(
                    content
                ),
                source_role=source_role,
            )
        )

    return snapshots


def _resolve_source_role_inputs(
    *,
    repository_path: Path,
    source_paths: list[Path]
    | tuple[Path, ...]
    | None,
    requirement_paths: list[Path]
    | tuple[Path, ...]
    | None,
    reference_paths: list[Path]
    | tuple[Path, ...],
) -> tuple[
    list[_SourceSnapshot],
    list[_SourceSnapshot],
]:
    """Validate and snapshot contract and reference source inputs.

    Returns ``(contract_snapshots, reference_snapshots)`` after enforcing:

    - unambiguous contract input (legacy ``source_paths`` or explicit
      ``requirement_paths``, never both);
    - at least one Requirement Contract source;
    - no canonical path appearing in both roles;
    - globally unique Requirement IDs across contract sources.
    """

    if (
        requirement_paths is not None
        and source_paths is not None
    ):
        raise RequirementRevisionSourceError(
            "ambiguous Requirement Contract source "
            "arguments: supply contract sources as either "
            "source_paths (legacy) or requirement_paths, "
            "not both"
        )

    contract_input = (
        requirement_paths
        if requirement_paths is not None
        else source_paths
    )

    if not contract_input:
        raise RequirementRevisionSourceError(
            "at least one requirement_contract source "
            "file is required; authoritative references "
            "alone cannot establish Requirement authority"
        )

    repository_root = _resolved_repository(
        repository_path
    )

    contracts = _snapshot_sources_for_role(
        repository_root=repository_root,
        source_paths=list(contract_input),
        source_role=(
            ROLE_REQUIREMENT_CONTRACT
        ),
        validate_contract=True,
    )

    references = _snapshot_sources_for_role(
        repository_root=repository_root,
        source_paths=list(reference_paths),
        source_role=(
            ROLE_AUTHORITATIVE_REFERENCE
        ),
        validate_contract=False,
    )

    contract_paths = {
        snapshot.source_path
        for snapshot in contracts
    }

    for reference in references:
        if (
            reference.source_path
            in contract_paths
        ):
            raise RequirementRevisionSourceError(
                "source path is declared as both a "
                "requirement contract and an authoritative "
                f"reference: {reference.source_path}"
            )

    # Enforce Requirement ID uniqueness across the contract sources. This
    # deliberately considers contract sources only: references can never
    # create Requirement IDs.
    parsed: list[ParsedRequirement] = []

    for source in contracts:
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

    return contracts, references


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
    | tuple[Path, ...]
    | None = None,
    requirement_paths: list[Path]
    | tuple[Path, ...]
    | None = None,
    reference_paths: list[Path]
    | tuple[Path, ...] = (),
) -> RequirementRevisionManifest:
    """Explicitly create the next immutable Requirement Revision.

    Requirement Contract sources are supplied through ``requirement_paths``
    (or the legacy ``source_paths`` alias, which means requirement_contract
    sources only). Authoritative Reference sources are supplied through
    ``reference_paths``. Both roles are frozen, hashed, and drift-protected,
    but only Requirement Contract sources are parsed and can create tracked
    Requirements.

    This function never runs merely because source files changed. A caller must
    explicitly request creation of a new revision.
    """

    contracts, references = (
        _resolve_source_role_inputs(
            repository_path=repository_path,
            source_paths=source_paths,
            requirement_paths=(
                requirement_paths
            ),
            reference_paths=reference_paths,
        )
    )

    sources = sorted(
        [*contracts, *references],
        key=lambda item: item.source_path,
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
                    source_role=(
                        source.source_role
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
                        sources,
                        schema_version=(
                            SCHEMA_VERSION
                        ),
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
    """Strictly validate one manifest payload, version-aware.

    Schema-1 payloads are normalized so every file is interpreted as a
    ``requirement_contract`` source. The role is forced, never trusted from
    the payload, so a tampered legacy manifest cannot reassign roles. Unknown
    or future schema versions fail closed.
    """

    schema_version = data.get(
        "schema_version"
    )

    if isinstance(schema_version, bool) or (
        schema_version
        not in _SUPPORTED_SCHEMA_VERSIONS
    ):
        raise RequirementRevisionManifestError(
            "unsupported Requirement Revision "
            f"schema_version: {schema_version!r}"
        )

    if schema_version == _LEGACY_SCHEMA_VERSION:
        files = data.get("files")

        if isinstance(files, list):
            for entry in files:
                if isinstance(entry, dict):
                    entry["source_role"] = (
                        ROLE_REQUIREMENT_CONTRACT
                    )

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
                source_role=(
                    entry.source_role
                ),
            )
        )

    actual_set_fingerprint = (
        _requirement_set_fingerprint(
            snapshots,
            schema_version=(
                manifest.schema_version
            ),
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
                source_role=(
                    entry.source_role
                ),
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
        if (
            entry.source_role
            != ROLE_REQUIREMENT_CONTRACT
        ):
            # Authoritative Reference sources are never parsed as Requirement
            # Contracts. Their declared source role controls semantics: even
            # prose that resembles a Requirement block cannot create a tracked
            # Requirement ID from a reference.
            continue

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

    Every frozen source is compared regardless of its source role: both
    Requirement Contract sources and Authoritative Reference sources are
    drift-protected by this single authority.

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
                source_role=(
                    entry.source_role
                ),
            )
        )

    if unavailable_paths:
        current_fingerprint = None
    else:
        current_fingerprint = (
            _requirement_set_fingerprint(
                current_snapshots,
                schema_version=(
                    manifest.schema_version
                ),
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
