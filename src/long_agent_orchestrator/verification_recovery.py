"""Bounded Controller recovery for typed verification infrastructure faults.

The durable record in this module is the sole budget authority for automatic
verification-only retries.  It never grants Development attempts, never reads
free-form stderr/stdout to determine eligibility, and is not renewed by an
Operator Intervention epoch.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from long_agent_orchestrator.verification import (
    VerificationPreflightFailure,
    VerificationResultSchemaError,
    VerificationRunResult,
    preflight_verification_commands,
    run_verification_commands,
    save_verification_preflight_failure,
    save_verification_result,
    typed_transient_launcher_failure_index,
)

SCHEMA_VERSION = 1
MAX_VERIFICATION_RECOVERY_ATTEMPTS = 2
_VERIFICATION_RECOVERY_FILENAME = "verification-recovery.json"
_SHA256_PATTERN = r"^[0-9a-f]{64}$"
_ATTEMPT_ID_PATTERN = r"^VRATT-[0-9a-f]{64}$"

VerificationRecoveryStatus = Literal[
    "pending",
    "running",
    "resolved",
    "no_progress",
    "exhausted",
    "unrepairable",
]
VerificationRecoveryAttemptOutcome = Literal[
    "running",
    "interrupted",
    "resolved",
    "failed",
    "unrepairable",
]
VerificationRecoveryTerminalReason = Literal[
    "attempt_limit",
    "no_progress",
    "preflight_failure",
    "nontransient_result",
]
VerificationRecoveryStageResultKind = Literal[
    "stage_complete",
    "task_complete",
]


class VerificationRecoveryError(RuntimeError):
    """Base error for verification recovery authority."""


class VerificationRecoveryNotFoundError(VerificationRecoveryError):
    """No authoritative recovery record exists."""


class VerificationRecoveryIntegrityError(VerificationRecoveryError):
    """The recovery record or requested identity is inconsistent."""


class VerificationRecoveryFailureFingerprint(BaseModel):
    """Stable typed failure facts; deliberately excludes diagnostic text."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    cause: Literal["transient_launcher_error"]
    status: Literal["setup_error"]
    command_index: int = Field(ge=0)
    exit_code: int | None = None
    launcher_errno: int | None = Field(default=None, ge=0)


class VerificationRecoveryEpisodeIdentity(BaseModel):
    """Identity of one bounded recovery episode."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    task_id: str = Field(min_length=1)
    plan_revision: int = Field(ge=1)
    stage_id: str = Field(pattern=r"^stage-[0-9]{3}$")
    development_attempt: int = Field(ge=1)
    verification_definition_digest: str = Field(
        pattern=_SHA256_PATTERN
    )
    source_failure_digest: str = Field(pattern=_SHA256_PATTERN)


class VerificationRecoveryAttempt(BaseModel):
    """One retry slot, reserved durably before any verifier launch."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    attempt_id: str = Field(pattern=_ATTEMPT_ID_PATTERN)
    attempt_number: int = Field(ge=1)
    reserved_at: str = Field(min_length=1)
    completed_at: str | None = Field(default=None, min_length=1)
    outcome: VerificationRecoveryAttemptOutcome
    result_digest: str | None = Field(
        default=None,
        pattern=_SHA256_PATTERN,
    )
    failure_fingerprint: (
        VerificationRecoveryFailureFingerprint | None
    ) = None

    @model_validator(mode="after")
    def _validate_outcome_shape(
        self,
    ) -> VerificationRecoveryAttempt:
        if self.outcome == "running":
            if (
                self.completed_at is not None
                or self.result_digest is not None
                or self.failure_fingerprint is not None
            ):
                raise ValueError(
                    "running recovery attempts cannot have completion facts"
                )
            return self

        if self.completed_at is None:
            raise ValueError(
                "completed recovery attempts require completed_at"
            )
        if self.outcome == "failed":
            if (
                self.failure_fingerprint is None
                or self.result_digest is None
            ):
                raise ValueError(
                    "failed recovery attempts require result facts"
                )
        elif self.failure_fingerprint is not None:
            raise ValueError(
                "only failed attempts may have a failure fingerprint"
            )

        if self.outcome == "resolved" and self.result_digest is None:
            raise ValueError(
                "resolved recovery attempts require a result digest"
            )
        if (
            self.outcome == "interrupted"
            and self.result_digest is not None
        ):
            raise ValueError(
                "interrupted recovery attempts cannot have a result"
            )
        return self


class VerificationRecoveryEpisode(BaseModel):
    """Cumulative bounded authority for one verification occurrence."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    episode_id: str = Field(pattern=r"^VREC-[0-9a-f]{64}$")
    identity: VerificationRecoveryEpisodeIdentity
    stage_result_kind: VerificationRecoveryStageResultKind
    source_failure_fingerprint: VerificationRecoveryFailureFingerprint
    max_attempts: Literal[2] = 2
    status: VerificationRecoveryStatus = "pending"
    attempts: tuple[VerificationRecoveryAttempt, ...] = ()
    terminal_reason: VerificationRecoveryTerminalReason | None = None
    created_at: str = Field(min_length=1)
    updated_at: str = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_episode_shape(
        self,
    ) -> VerificationRecoveryEpisode:
        if len(self.attempts) > self.max_attempts:
            raise ValueError(
                "verification recovery attempts exceed the fixed bound"
            )
        for index, attempt in enumerate(self.attempts, start=1):
            if attempt.attempt_number != index:
                raise ValueError(
                    "verification recovery attempts must be contiguous"
                )
            if attempt.attempt_id != _verification_recovery_attempt_id(
                episode_id=self.episode_id,
                attempt_number=attempt.attempt_number,
                reserved_at=attempt.reserved_at,
            ):
                raise ValueError(
                    "verification recovery attempt ID is invalid"
                )
            if (
                index < len(self.attempts)
                and attempt.outcome
                not in {"failed", "interrupted"}
            ):
                raise ValueError(
                    "only failed or interrupted attempts may precede "
                    "another reservation"
                )

        last_outcome = (
            self.attempts[-1].outcome
            if self.attempts
            else None
        )
        expected_terminal_reason: (
            VerificationRecoveryTerminalReason | None
        )
        if self.status == "pending":
            if last_outcome not in {None, "failed"}:
                raise ValueError(
                    "pending recovery must have no attempt or a failed attempt"
                )
            expected_terminal_reason = None
        elif self.status == "running":
            if last_outcome != "running":
                raise ValueError(
                    "running recovery requires a running final attempt"
                )
            expected_terminal_reason = None
        elif self.status == "resolved":
            if last_outcome != "resolved":
                raise ValueError(
                    "resolved recovery requires a resolved final attempt"
                )
            expected_terminal_reason = None
        elif self.status == "no_progress":
            if last_outcome != "failed":
                raise ValueError(
                    "no-progress recovery requires a failed final attempt"
                )
            expected_terminal_reason = "no_progress"
        elif self.status == "exhausted":
            if (
                len(self.attempts) != self.max_attempts
                or last_outcome not in {"failed", "interrupted"}
            ):
                raise ValueError(
                    "exhausted recovery requires every attempt slot"
                )
            expected_terminal_reason = "attempt_limit"
        else:
            if self.terminal_reason == "nontransient_result":
                if last_outcome != "unrepairable":
                    raise ValueError(
                        "nontransient recovery requires an unrepairable result"
                    )
            elif self.terminal_reason == "preflight_failure":
                if last_outcome not in {
                    None,
                    "failed",
                    "unrepairable",
                }:
                    raise ValueError(
                        "preflight failure has invalid attempt history"
                    )
            else:
                raise ValueError(
                    "unrepairable recovery requires a terminal reason"
                )
            expected_terminal_reason = self.terminal_reason

        if self.terminal_reason != expected_terminal_reason:
            raise ValueError(
                "recovery terminal reason does not match its status"
            )
        return self


class VerificationRecoveryDocument(BaseModel):
    """Small append-only collection of bounded recovery episodes."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1] = 1
    episodes: tuple[VerificationRecoveryEpisode, ...] = ()

    @model_validator(mode="after")
    def _validate_unique_episode_ids(
        self,
    ) -> VerificationRecoveryDocument:
        episode_ids = [
            episode.episode_id for episode in self.episodes
        ]
        for episode in self.episodes:
            if episode.episode_id != verification_recovery_episode_id(
                episode.identity
            ):
                raise ValueError(
                    "verification recovery episode ID is invalid"
                )
        if len(episode_ids) != len(set(episode_ids)):
            raise ValueError(
                "verification recovery episode IDs must be unique"
            )
        scopes = [
            _verification_recovery_scope(episode.identity)
            for episode in self.episodes
        ]
        if len(scopes) != len(set(scopes)):
            raise ValueError(
                "a PLAN attempt may have only one recovery episode"
            )
        return self


@dataclass(frozen=True, slots=True)
class VerificationRecoveryReservation:
    """Result of attempting to reserve the next durable retry slot."""

    episode: VerificationRecoveryEpisode
    attempt: VerificationRecoveryAttempt | None


@dataclass(frozen=True, slots=True)
class VerificationRecoveryRunOutcome:
    """Controller disposition after bounded verification-only recovery."""

    episode: VerificationRecoveryEpisode
    result: VerificationRunResult | None
    preflight_failure: VerificationPreflightFailure | None = None


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _digest_payload(payload: object) -> str:
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _verification_recovery_attempt_id(
    *,
    episode_id: str,
    attempt_number: int,
    reserved_at: str,
) -> str:
    return "VRATT-" + _digest_payload(
        {
            "episode_id": episode_id,
            "attempt_number": attempt_number,
            "reserved_at": reserved_at,
        }
    )


def _assert_result_matches_commands(
    *,
    commands: Sequence[str],
    result: VerificationRunResult,
) -> None:
    verification_definition_digest(commands)
    if not result.commands:
        raise VerificationRecoveryIntegrityError(
            "verification result has no command provenance"
        )
    if len(result.commands) > len(commands):
        raise VerificationRecoveryIntegrityError(
            "verification result contains more commands than its definition"
        )
    for index, command_result in enumerate(result.commands):
        if command_result.command != commands[index]:
            raise VerificationRecoveryIntegrityError(
                "verification result command provenance does not match "
                f"the definition at index {index}"
            )
    if result.passed and len(result.commands) != len(commands):
        raise VerificationRecoveryIntegrityError(
            "passing verification result did not execute every command"
        )


def verification_definition_digest(
    commands: Sequence[str],
) -> str:
    """Digest the ordered verifier definition without executing it."""

    if isinstance(commands, (str, bytes)) or not commands:
        raise ValueError(
            "verification commands must be a non-empty string sequence"
        )
    normalized: list[str] = []
    for index, command in enumerate(commands):
        if not isinstance(command, str) or not command.strip():
            raise ValueError(
                f"verification command {index} must be non-blank"
            )
        normalized.append(command)
    return _digest_payload(normalized)


def verification_result_digest(
    result: VerificationRunResult,
) -> str:
    """Digest typed result facts while excluding output and timing text."""

    return _digest_payload(
        {
            "schema_version": result.schema_version,
            "stage_id": result.stage_id,
            "status": result.status,
            "passed": result.passed,
            "failure_cause": result.failure_cause,
            "launcher_errno": result.launcher_errno,
            "commands": [
                {
                    "command": command.command,
                    "executed_command": command.executed_command,
                    "status": command.status,
                    "exit_code": command.exit_code,
                    "failure_cause": command.failure_cause,
                    "launcher_errno": command.launcher_errno,
                }
                for command in result.commands
            ],
        }
    )


def source_failure_occurrence_digest(
    result: VerificationRunResult,
) -> str:
    """Bind stable failure facts to the original persisted occurrence."""

    return _digest_payload(
        {
            "completed_at": result.completed_at,
            "result_digest": verification_result_digest(result),
        }
    )


def is_recoverable_verification_infrastructure(
    result: VerificationRunResult,
) -> bool:
    """Return true only for producer-typed transient launcher failure."""

    try:
        return typed_transient_launcher_failure_index(result) is not None
    except VerificationResultSchemaError as exc:
        raise VerificationRecoveryIntegrityError(
            f"invalid typed verification failure: {exc}"
        ) from exc


def verification_recovery_failure_fingerprint(
    result: VerificationRunResult,
) -> VerificationRecoveryFailureFingerprint:
    """Project only the typed facts used by the no-progress guard."""

    if not is_recoverable_verification_infrastructure(result):
        raise VerificationRecoveryIntegrityError(
            "verification result is not a typed transient launcher failure"
        )
    try:
        index = typed_transient_launcher_failure_index(result)
    except VerificationResultSchemaError as exc:
        raise VerificationRecoveryIntegrityError(
            f"invalid typed verification failure: {exc}"
        ) from exc
    if index is None:
        raise VerificationRecoveryIntegrityError(
            "typed run result has no transient launcher command"
        )
    command = result.commands[index]
    return VerificationRecoveryFailureFingerprint(
        cause="transient_launcher_error",
        status="setup_error",
        command_index=index,
        exit_code=command.exit_code,
        launcher_errno=command.launcher_errno,
    )


def build_verification_recovery_identity(
    *,
    task_id: str,
    plan_revision: int,
    stage_id: str,
    development_attempt: int,
    commands: Sequence[str],
    source_result: VerificationRunResult,
) -> VerificationRecoveryEpisodeIdentity:
    """Build the complete Controller-owned episode identity."""

    if source_result.stage_id != stage_id:
        raise VerificationRecoveryIntegrityError(
            "source verification stage does not match the PLAN stage"
        )
    _assert_result_matches_commands(
        commands=commands,
        result=source_result,
    )
    return VerificationRecoveryEpisodeIdentity(
        task_id=task_id,
        plan_revision=plan_revision,
        stage_id=stage_id,
        development_attempt=development_attempt,
        verification_definition_digest=(
            verification_definition_digest(commands)
        ),
        source_failure_digest=source_failure_occurrence_digest(
            source_result
        ),
    )


def verification_recovery_episode_id(
    identity: VerificationRecoveryEpisodeIdentity,
) -> str:
    """Return a deterministic identifier for one exact episode."""

    return "VREC-" + _digest_payload(
        identity.model_dump(mode="json")
    )


def _verification_recovery_scope(
    identity: VerificationRecoveryEpisodeIdentity,
) -> tuple[str, int, str, int, str]:
    return (
        identity.task_id,
        identity.plan_revision,
        identity.stage_id,
        identity.development_attempt,
        identity.verification_definition_digest,
    )


def verification_recovery_path(
    task_directory: Path,
) -> Path:
    return task_directory / _VERIFICATION_RECOVERY_FILENAME


def _save_verification_recovery_document(
    task_directory: Path,
    document: VerificationRecoveryDocument,
) -> Path:
    try:
        validated = VerificationRecoveryDocument.model_validate(
            document.model_dump(mode="json")
        )
    except ValidationError as exc:
        raise VerificationRecoveryIntegrityError(
            f"refusing to persist invalid recovery state: {exc}"
        ) from exc

    target = verification_recovery_path(task_directory)
    target.parent.mkdir(parents=True, exist_ok=True)
    encoded = (
        json.dumps(
            validated.model_dump(mode="json"),
            ensure_ascii=False,
            indent=2,
        )
        + "\n"
    )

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
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
            temporary_path = Path(handle.name)
        temporary_path.replace(target)
    finally:
        if (
            temporary_path is not None
            and temporary_path.exists()
        ):
            temporary_path.unlink()
    return target


def load_verification_recovery_document(
    task_directory: Path,
) -> VerificationRecoveryDocument:
    """Load the strict durable record; missing state grants no authority."""

    path = verification_recovery_path(task_directory)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise VerificationRecoveryNotFoundError(
            "verification-recovery.json is missing"
        ) from exc
    except json.JSONDecodeError as exc:
        raise VerificationRecoveryIntegrityError(
            f"invalid verification recovery JSON: {exc}"
        ) from exc

    try:
        return VerificationRecoveryDocument.model_validate(raw)
    except ValidationError as exc:
        raise VerificationRecoveryIntegrityError(
            f"invalid verification recovery document: {exc}"
        ) from exc


def _load_or_empty_document(
    task_directory: Path,
) -> VerificationRecoveryDocument:
    try:
        return load_verification_recovery_document(task_directory)
    except VerificationRecoveryNotFoundError:
        return VerificationRecoveryDocument()


def _find_episode_index(
    document: VerificationRecoveryDocument,
    episode_id: str,
) -> int:
    matches = [
        index
        for index, episode in enumerate(document.episodes)
        if episode.episode_id == episode_id
    ]
    if len(matches) != 1:
        raise VerificationRecoveryNotFoundError(
            f"verification recovery episode not found: {episode_id}"
        )
    return matches[0]


def load_verification_recovery_episode(
    task_directory: Path,
    episode_id: str,
    *,
    expected_identity: (
        VerificationRecoveryEpisodeIdentity | None
    ) = None,
) -> VerificationRecoveryEpisode:
    document = load_verification_recovery_document(task_directory)
    episode = document.episodes[
        _find_episode_index(document, episode_id)
    ]
    if (
        expected_identity is not None
        and episode.identity != expected_identity
    ):
        raise VerificationRecoveryIntegrityError(
            "verification recovery episode identity mismatch"
        )
    if episode.episode_id != verification_recovery_episode_id(
        episode.identity
    ):
        raise VerificationRecoveryIntegrityError(
            "verification recovery episode ID does not match its identity"
        )
    return episode


def _replace_episode(
    *,
    task_directory: Path,
    document: VerificationRecoveryDocument,
    index: int,
    episode: VerificationRecoveryEpisode,
) -> VerificationRecoveryEpisode:
    episodes = list(document.episodes)
    episodes[index] = episode
    try:
        validated = VerificationRecoveryDocument.model_validate(
            {
                "schema_version": document.schema_version,
                "episodes": [
                    item.model_dump(mode="json")
                    for item in episodes
                ],
            }
        )
    except ValidationError as exc:
        raise VerificationRecoveryIntegrityError(
            f"invalid verification recovery transition: {exc}"
        ) from exc
    _save_verification_recovery_document(
        task_directory,
        validated,
    )
    return validated.episodes[index]


def create_verification_recovery_episode(
    *,
    task_directory: Path,
    identity: VerificationRecoveryEpisodeIdentity,
    source_result: VerificationRunResult,
    commands: Sequence[str],
    stage_result_kind: VerificationRecoveryStageResultKind,
    now: Callable[[], str] = _utc_now_iso,
) -> VerificationRecoveryEpisode:
    """Create exactly one bounded episode; replay never resets its usage."""

    if not is_recoverable_verification_infrastructure(source_result):
        raise VerificationRecoveryIntegrityError(
            "only typed transient launcher failures may create an episode"
        )
    _assert_result_matches_commands(
        commands=commands,
        result=source_result,
    )
    if (
        identity.verification_definition_digest
        != verification_definition_digest(commands)
    ):
        raise VerificationRecoveryIntegrityError(
            "verification definition digest does not match "
            "the recovery identity"
        )
    if identity.source_failure_digest != (
        source_failure_occurrence_digest(source_result)
    ):
        raise VerificationRecoveryIntegrityError(
            "source failure digest does not match the verification result"
        )

    episode_id = verification_recovery_episode_id(identity)
    document = _load_or_empty_document(task_directory)
    for existing in document.episodes:
        if (
            _verification_recovery_scope(existing.identity)
            != _verification_recovery_scope(identity)
        ):
            continue
        if existing.episode_id != episode_id:
            raise VerificationRecoveryIntegrityError(
                "the PLAN attempt already has a different "
                "verification recovery source"
            )
        if (
            existing.identity != identity
            or existing.stage_result_kind != stage_result_kind
            or existing.source_failure_fingerprint
            != verification_recovery_failure_fingerprint(source_result)
        ):
            raise VerificationRecoveryIntegrityError(
                "existing verification recovery episode conflicts with replay"
            )
        return existing

    timestamp = now()
    episode = VerificationRecoveryEpisode(
        episode_id=episode_id,
        identity=identity,
        stage_result_kind=stage_result_kind,
        source_failure_fingerprint=(
            verification_recovery_failure_fingerprint(source_result)
        ),
        created_at=timestamp,
        updated_at=timestamp,
    )
    _save_verification_recovery_document(
        task_directory,
        document.model_copy(
            update={
                "episodes": (*document.episodes, episode),
            }
        ),
    )
    return episode


def reserve_verification_recovery_attempt(
    *,
    task_directory: Path,
    episode_id: str,
    now: Callable[[], str] = _utc_now_iso,
) -> VerificationRecoveryReservation:
    """Durably reserve a slot; an interrupted prior reservation still counts."""

    document = load_verification_recovery_document(task_directory)
    index = _find_episode_index(document, episode_id)
    episode = document.episodes[index]
    if episode.status in {
        "resolved",
        "no_progress",
        "exhausted",
        "unrepairable",
    }:
        return VerificationRecoveryReservation(
            episode=episode,
            attempt=None,
        )

    timestamp = now()
    attempts = list(episode.attempts)
    if attempts and attempts[-1].outcome == "running":
        attempts[-1] = attempts[-1].model_copy(
            update={
                "outcome": "interrupted",
                "completed_at": timestamp,
            }
        )

    if len(attempts) >= episode.max_attempts:
        exhausted = episode.model_copy(
            update={
                "attempts": tuple(attempts),
                "status": "exhausted",
                "terminal_reason": "attempt_limit",
                "updated_at": timestamp,
            }
        )
        return VerificationRecoveryReservation(
            episode=_replace_episode(
                task_directory=task_directory,
                document=document,
                index=index,
                episode=exhausted,
            ),
            attempt=None,
        )

    attempt_number = len(attempts) + 1
    attempt = VerificationRecoveryAttempt(
        attempt_id=_verification_recovery_attempt_id(
            episode_id=episode.episode_id,
            attempt_number=attempt_number,
            reserved_at=timestamp,
        ),
        attempt_number=attempt_number,
        reserved_at=timestamp,
        outcome="running",
    )
    attempts.append(attempt)
    running = episode.model_copy(
        update={
            "attempts": tuple(attempts),
            "status": "running",
            "terminal_reason": None,
            "updated_at": timestamp,
        }
    )
    running = _replace_episode(
        task_directory=task_directory,
        document=document,
        index=index,
        episode=running,
    )
    return VerificationRecoveryReservation(
        episode=running,
        attempt=attempt,
    )


def record_verification_recovery_unrepairable(
    *,
    task_directory: Path,
    episode_id: str,
    reason: Literal[
        "preflight_failure",
        "nontransient_result",
    ],
    now: Callable[[], str] = _utc_now_iso,
) -> VerificationRecoveryEpisode:
    document = load_verification_recovery_document(task_directory)
    index = _find_episode_index(document, episode_id)
    episode = document.episodes[index]
    if (
        episode.status == "unrepairable"
        and episode.terminal_reason == reason
    ):
        return episode
    if episode.status not in {"pending", "running"}:
        raise VerificationRecoveryIntegrityError(
            "terminal verification recovery cannot be rewritten"
        )

    timestamp = now()
    attempts = list(episode.attempts)
    if attempts and attempts[-1].outcome == "running":
        attempts[-1] = attempts[-1].model_copy(
            update={
                "outcome": "unrepairable",
                "completed_at": timestamp,
            }
        )
    unrepairable = episode.model_copy(
        update={
            "attempts": tuple(attempts),
            "status": "unrepairable",
            "terminal_reason": reason,
            "updated_at": timestamp,
        }
    )
    return _replace_episode(
        task_directory=task_directory,
        document=document,
        index=index,
        episode=unrepairable,
    )


def record_verification_recovery_result(
    *,
    task_directory: Path,
    episode_id: str,
    attempt_id: str,
    result: VerificationRunResult,
    commands: Sequence[str],
    now: Callable[[], str] = _utc_now_iso,
) -> VerificationRecoveryEpisode:
    """Complete the reserved slot and apply bound/no-progress semantics."""

    document = load_verification_recovery_document(task_directory)
    index = _find_episode_index(document, episode_id)
    episode = document.episodes[index]
    result_digest = verification_result_digest(result)
    if episode.status == "resolved":
        if (
            episode.attempts
            and episode.attempts[-1].attempt_id == attempt_id
            and episode.attempts[-1].result_digest == result_digest
        ):
            return episode
        raise VerificationRecoveryIntegrityError(
            "resolved verification recovery cannot be rewritten"
        )
    if (
        not episode.attempts
        or episode.attempts[-1].outcome != "running"
    ):
        raise VerificationRecoveryIntegrityError(
            "verification result has no running reserved attempt"
        )
    if episode.attempts[-1].attempt_id != attempt_id:
        raise VerificationRecoveryIntegrityError(
            "verification result does not match the running reservation"
        )
    if result.stage_id != episode.identity.stage_id:
        raise VerificationRecoveryIntegrityError(
            "verification result stage does not match the recovery episode"
        )
    if (
        episode.identity.verification_definition_digest
        != verification_definition_digest(commands)
    ):
        raise VerificationRecoveryIntegrityError(
            "verification result definition does not match the episode"
        )
    _assert_result_matches_commands(
        commands=commands,
        result=result,
    )

    timestamp = now()
    attempts = list(episode.attempts)

    if result.status in {"passed", "failed"}:
        attempts[-1] = attempts[-1].model_copy(
            update={
                "outcome": "resolved",
                "completed_at": timestamp,
                "result_digest": result_digest,
            }
        )
        updated = episode.model_copy(
            update={
                "attempts": tuple(attempts),
                "status": "resolved",
                "terminal_reason": None,
                "updated_at": timestamp,
            }
        )
    elif is_recoverable_verification_infrastructure(result):
        fingerprint = verification_recovery_failure_fingerprint(
            result
        )
        previous_fingerprints = {
            episode.source_failure_fingerprint
        }
        previous_fingerprints.update(
            attempt.failure_fingerprint
            for attempt in attempts[:-1]
            if attempt.failure_fingerprint is not None
        )
        attempts[-1] = attempts[-1].model_copy(
            update={
                "outcome": "failed",
                "completed_at": timestamp,
                "result_digest": result_digest,
                "failure_fingerprint": fingerprint,
            }
        )
        no_progress = fingerprint in previous_fingerprints
        exhausted = len(attempts) >= episode.max_attempts
        updated = episode.model_copy(
            update={
                "attempts": tuple(attempts),
                "status": (
                    "no_progress"
                    if no_progress
                    else "exhausted"
                    if exhausted
                    else "pending"
                ),
                "terminal_reason": (
                    "no_progress"
                    if no_progress
                    else "attempt_limit"
                    if exhausted
                    else None
                ),
                "updated_at": timestamp,
            }
        )
    else:
        attempts[-1] = attempts[-1].model_copy(
            update={
                "outcome": "unrepairable",
                "completed_at": timestamp,
                "result_digest": result_digest,
            }
        )
        updated = episode.model_copy(
            update={
                "attempts": tuple(attempts),
                "status": "unrepairable",
                "terminal_reason": "nontransient_result",
                "updated_at": timestamp,
            }
        )

    return _replace_episode(
        task_directory=task_directory,
        document=document,
        index=index,
        episode=updated,
    )


def run_bounded_verification_recovery(
    *,
    task_directory: Path,
    episode_id: str,
    commands: Sequence[str],
    repository_path: Path,
    timeout_seconds: float = 900.0,
    runner: Callable[..., VerificationRunResult] = (
        run_verification_commands
    ),
) -> VerificationRecoveryRunOutcome:
    """Run only the existing verifier under the dedicated fixed budget."""

    episode = load_verification_recovery_episode(
        task_directory,
        episode_id,
    )
    expected_digest = verification_definition_digest(commands)
    if (
        expected_digest
        != episode.identity.verification_definition_digest
    ):
        raise VerificationRecoveryIntegrityError(
            "verification definition does not match the recovery episode"
        )

    while episode.status in {"pending", "running"}:
        preflight_failure = preflight_verification_commands(
            stage_id=episode.identity.stage_id,
            commands=commands,
            repository_path=repository_path,
        )
        if preflight_failure is not None:
            save_verification_preflight_failure(
                task_directory,
                preflight_failure,
            )
            episode = record_verification_recovery_unrepairable(
                task_directory=task_directory,
                episode_id=episode_id,
                reason="preflight_failure",
            )
            return VerificationRecoveryRunOutcome(
                episode=episode,
                result=None,
                preflight_failure=preflight_failure,
            )

        reservation = reserve_verification_recovery_attempt(
            task_directory=task_directory,
            episode_id=episode_id,
        )
        episode = reservation.episode
        if reservation.attempt is None:
            break

        result = runner(
            stage_id=episode.identity.stage_id,
            commands=commands,
            repository_path=repository_path,
            timeout_seconds=timeout_seconds,
        )
        if (
            Path(result.repository_path).expanduser().resolve()
            != repository_path.expanduser().resolve()
        ):
            raise VerificationRecoveryIntegrityError(
                "verification result repository does not match "
                "the recovery invocation"
            )
        _assert_result_matches_commands(
            commands=commands,
            result=result,
        )
        save_verification_result(task_directory, result)
        episode = record_verification_recovery_result(
            task_directory=task_directory,
            episode_id=episode_id,
            attempt_id=reservation.attempt.attempt_id,
            result=result,
            commands=commands,
        )
        if episode.status == "resolved":
            return VerificationRecoveryRunOutcome(
                episode=episode,
                result=result,
            )

    return VerificationRecoveryRunOutcome(
        episode=episode,
        result=None,
    )


__all__ = [
    "MAX_VERIFICATION_RECOVERY_ATTEMPTS",
    "VerificationRecoveryAttempt",
    "VerificationRecoveryDocument",
    "VerificationRecoveryEpisode",
    "VerificationRecoveryEpisodeIdentity",
    "VerificationRecoveryError",
    "VerificationRecoveryFailureFingerprint",
    "VerificationRecoveryIntegrityError",
    "VerificationRecoveryNotFoundError",
    "VerificationRecoveryReservation",
    "VerificationRecoveryRunOutcome",
    "VerificationRecoveryStageResultKind",
    "build_verification_recovery_identity",
    "create_verification_recovery_episode",
    "is_recoverable_verification_infrastructure",
    "load_verification_recovery_document",
    "load_verification_recovery_episode",
    "record_verification_recovery_result",
    "record_verification_recovery_unrepairable",
    "reserve_verification_recovery_attempt",
    "run_bounded_verification_recovery",
    "source_failure_occurrence_digest",
    "verification_definition_digest",
    "verification_recovery_episode_id",
    "verification_recovery_failure_fingerprint",
    "verification_recovery_path",
    "verification_result_digest",
]
