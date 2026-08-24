"""Durable no-timeout proposals for user-owned semantic changes.

This module records a proposal only. It has no approve/apply operation and
therefore cannot mutate Requirements, PLAN authority, scope, or safety policy.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from long_agent_orchestrator.requirement_revision import (
    RequirementRevisionManifest,
    RequirementSourceDriftEntry,
)

_FILENAME = "human-authorization-request.json"
_VALUE_DIGEST_PATTERN = r"^(sha256:[0-9a-f]{64}|MISSING)$"

AuthoritySurface = Literal[
    "REQUIREMENTS",
    "ACCEPTANCE_CRITERIA",
    "USER_GOAL",
    "SCOPE",
    "SAFETY_BOUNDARY",
    "PLAN",
]
AuthorityValueKind = Literal["CURRENT_AUTHORITY", "PROPOSED_VALUE"]


class HumanAuthorizationError(RuntimeError):
    """The authorization proposal is invalid or conflicts with an active one."""


class AuthorityValueReference(BaseModel):
    """Content-addressed current/proposed value without duplicating source text."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: AuthorityValueKind
    source_path: str = Field(min_length=1, max_length=1000)
    value_digest: str = Field(pattern=_VALUE_DIGEST_PATTERN)
    value_reference: str = Field(min_length=1, max_length=1500)


class HumanAuthorizationRequest(BaseModel):
    """One hard-stop proposal; silence can never accept it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1] = 1
    request_id: str = Field(pattern=r"^HAUTH-[0-9a-f]{64}$")
    task_id: str = Field(min_length=1)
    reason: str = Field(min_length=1, max_length=2000)
    requested_change: str = Field(min_length=1, max_length=2000)
    current_authoritative_value: tuple[AuthorityValueReference, ...] = Field(
        min_length=1,
        max_length=100,
    )
    proposed_value: tuple[AuthorityValueReference, ...] = Field(
        min_length=1,
        max_length=100,
    )
    affected_authority_surfaces: tuple[AuthoritySurface, ...] = Field(
        min_length=1,
    )
    created_at: str = Field(min_length=1)
    deadline: None = None
    fallback: None = None
    status: Literal["PENDING"] = "PENDING"

    @model_validator(mode="after")
    def _validate_request(self) -> HumanAuthorizationRequest:
        parsed = datetime.fromisoformat(self.created_at)
        if parsed.tzinfo is None:
            raise ValueError("created_at must include timezone information")
        if self.request_id != human_authorization_request_id(self):
            raise ValueError("human authorization request ID is invalid")
        current_paths = [item.source_path for item in self.current_authoritative_value]
        proposed_paths = [item.source_path for item in self.proposed_value]
        if current_paths != proposed_paths:
            raise ValueError("current and proposed values must cover identical paths")
        if any(
            item.kind != "CURRENT_AUTHORITY"
            for item in self.current_authoritative_value
        ):
            raise ValueError("current values must use CURRENT_AUTHORITY kind")
        if any(item.kind != "PROPOSED_VALUE" for item in self.proposed_value):
            raise ValueError("proposed values must use PROPOSED_VALUE kind")
        return self


def _request_identity_payload(request: HumanAuthorizationRequest) -> dict[str, object]:
    return {
        "task_id": request.task_id,
        "reason": request.reason,
        "requested_change": request.requested_change,
        "current_authoritative_value": [
            item.model_dump(mode="json")
            for item in request.current_authoritative_value
        ],
        "proposed_value": [
            item.model_dump(mode="json") for item in request.proposed_value
        ],
        "affected_authority_surfaces": request.affected_authority_surfaces,
    }


def human_authorization_request_id(request: HumanAuthorizationRequest) -> str:
    encoded = json.dumps(
        _request_identity_payload(request),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return "HAUTH-" + hashlib.sha256(encoded).hexdigest()


def _sha256_path(path: Path) -> str:
    if not path.is_file():
        return "MISSING"
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def build_requirement_revision_authorization_request(
    *,
    task_id: str,
    task_directory: Path,
    repository_path: Path,
    manifest: RequirementRevisionManifest,
    drift_entries: tuple[RequirementSourceDriftEntry, ...],
    reason: str,
    created_at: str | None = None,
) -> HumanAuthorizationRequest:
    """Project exact Requirement drift into a proposal without applying it."""

    drift_paths = sorted({entry.source_path for entry in drift_entries})
    manifest_by_path = {entry.source_path: entry for entry in manifest.files}
    if not drift_paths or any(path not in manifest_by_path for path in drift_paths):
        raise HumanAuthorizationError(
            "Requirement drift does not match the active revision manifest"
        )
    current = tuple(
        AuthorityValueReference(
            kind="CURRENT_AUTHORITY",
            source_path=source_path,
            value_digest=manifest_by_path[source_path].fingerprint,
            value_reference=(
                "requirement-revisions/"
                f"{manifest.requirement_revision_id}/"
                f"{manifest_by_path[source_path].frozen_path}"
            ),
        )
        for source_path in drift_paths
    )
    proposed = tuple(
        AuthorityValueReference(
            kind="PROPOSED_VALUE",
            source_path=source_path,
            value_digest=_sha256_path(repository_path / source_path),
            value_reference=f"repository:{source_path}",
        )
        for source_path in drift_paths
    )
    surfaces: set[AuthoritySurface] = {"REQUIREMENTS"}
    if any(
        manifest_by_path[path].source_role == "authoritative_reference"
        for path in drift_paths
    ):
        surfaces.add("ACCEPTANCE_CRITERIA")
    provisional = HumanAuthorizationRequest.model_construct(
        request_id="HAUTH-" + "0" * 64,
        task_id=task_id,
        reason=reason[:2000],
        requested_change=(
            "Authorize a new Requirement Revision from the current repository "
            "source values; the active revision remains unchanged meanwhile."
        ),
        current_authoritative_value=current,
        proposed_value=proposed,
        affected_authority_surfaces=tuple(sorted(surfaces)),
        created_at=created_at or datetime.now(UTC).isoformat(),
        deadline=None,
        fallback=None,
        status="PENDING",
    )
    return HumanAuthorizationRequest(
        **{
            **provisional.model_dump(mode="json"),
            "request_id": human_authorization_request_id(provisional),
        }
    )


def human_authorization_request_path(task_directory: Path) -> Path:
    return task_directory / _FILENAME


def load_human_authorization_request(
    task_directory: Path,
) -> HumanAuthorizationRequest | None:
    path = human_authorization_request_path(task_directory)
    if not path.exists():
        return None
    try:
        return HumanAuthorizationRequest.model_validate_json(
            path.read_text(encoding="utf-8")
        )
    except (OSError, ValidationError) as exc:
        raise HumanAuthorizationError(
            f"invalid human authorization request: {exc}"
        ) from exc


def save_human_authorization_request(
    request: HumanAuthorizationRequest,
    task_directory: Path,
) -> Path:
    """Atomically persist one pending proposal without overwrite authority."""

    existing = load_human_authorization_request(task_directory)
    if existing is not None:
        if existing.request_id == request.request_id:
            return human_authorization_request_path(task_directory)
        raise HumanAuthorizationError(
            "a different human authorization request is already pending"
        )
    target = human_authorization_request_path(task_directory)
    target.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(request.model_dump(mode="json"), indent=2) + "\n"
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary_path = Path(handle.name)
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, target)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
    return target


__all__ = [
    "AuthorityValueReference",
    "HumanAuthorizationError",
    "HumanAuthorizationRequest",
    "build_requirement_revision_authorization_request",
    "human_authorization_request_path",
    "load_human_authorization_request",
    "save_human_authorization_request",
]
