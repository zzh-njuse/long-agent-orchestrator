"""Repair of a corrupt Requirement authority (pointer or frozen revision).

R4 of the recovery reachability plan. Ordinary source drift stays on
the existing requirement-revision path
(``HUMAN_REQUIRED(requirement_revision_required)`` →
``autonomous-apply-requirements``); this module owns the explicit
repair path for ``blocked(requirement_revision_invalid)`` — the
authority-corruption case where ``requirements/active.json`` is
missing or malformed, or the frozen revision it references is broken.

Supported repairs, all from validated frozen evidence only:

- rebuild the active pointer from a human-selected validated frozen
  revision (also serving as an explicit rollback when the previously
  active revision is the broken artifact);
- freeze and activate a complete new revision from an explicitly
  supplied human source set when no frozen revision survives.

Requirement truth is never inferred from product code, model prose,
PLAN, or a partial manifest; damaged authority is preserved as
evidence before any mutation; PLAN compatibility is checked (not
gated) after the change.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from long_agent_orchestrator.audit_runtime import (
    activate_requirement_revision,
    active_requirement_revision_path,
)
from long_agent_orchestrator.autonomous_plan import (
    all_plan_stages_completed,
    load_autonomous_plan,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    save_autonomous_state,
)
from long_agent_orchestrator.plan_recovery import (
    mirror_plan_into_state,
)
from long_agent_orchestrator.requirement_revision import (
    RequirementRevisionError,
    _resolve_source_role_inputs,
    create_requirement_revision,
    load_requirement_revision,
    requirement_revision_path,
    requirement_revisions_root,
)
from long_agent_orchestrator.requirement_source_authority import (
    enforce_requirement_source_authority,
)

SCHEMA_VERSION = 1

_REPAIR_DIRECTORY = "requirement-authority-repair-history"

AuthorityDamage = Literal[
    "pointer_missing",
    "pointer_invalid",
    "revision_broken",
    "authority_healthy",
]


class RequirementAuthorityRepairError(ValueError):
    """A Requirement authority repair request is invalid."""


class RequirementAuthorityRepairRecord(BaseModel):
    """Immutable audit of one authority repair."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: int = SCHEMA_VERSION
    record_id: str = Field(min_length=1)
    task_id: str = Field(min_length=1)
    damage: AuthorityDamage
    damage_detail: str
    action: Literal[
        "diagnosed_only",
        "pointer_rebuilt",
        "new_revision_frozen",
    ]
    target_requirement_revision_id: str | None = None
    evidence_preserved: tuple[str, ...] = ()
    compatibility_facts: tuple[str, ...] = ()
    applied_at: str = Field(min_length=1)


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


@dataclass(frozen=True, slots=True)
class AuthorityDiagnosis:
    """Damage classification with validated frozen candidates."""

    damage: AuthorityDamage
    detail: str
    validated_revisions: tuple[str, ...]
    active_revision_id: str | None


def _validated_revisions(
    task_directory: Path,
) -> tuple[str, ...]:
    """Every frozen revision that passes full integrity checks."""

    root = requirement_revisions_root(task_directory)
    if not root.is_dir():
        return ()
    validated: list[str] = []
    for path in sorted(root.glob("REQREV-*")):
        if not path.is_dir():
            continue
        try:
            load_requirement_revision(
                task_directory=task_directory,
                requirement_revision_id=path.name,
            )
        except Exception:
            continue
        validated.append(path.name)
    return tuple(validated)


def diagnose_requirement_authority(
    task_directory: Path,
) -> AuthorityDiagnosis:
    """Classify the damage from durable artifacts only."""

    pointer_path = active_requirement_revision_path(
        task_directory
    )
    validated = _validated_revisions(task_directory)

    if not pointer_path.exists():
        return AuthorityDiagnosis(
            damage="pointer_missing",
            detail=(
                "requirements/active.json is missing while frozen "
                f"revisions exist: {list(validated) or 'none'}"
            ),
            validated_revisions=validated,
            active_revision_id=None,
        )

    raw_pointer: object
    try:
        raw_pointer = json.loads(
            pointer_path.read_text(encoding="utf-8")
        )
    except (OSError, json.JSONDecodeError) as exc:
        return AuthorityDiagnosis(
            damage="pointer_invalid",
            detail=(
                "requirements/active.json is unreadable or not "
                f"valid JSON: {exc}"
            ),
            validated_revisions=validated,
            active_revision_id=None,
        )

    revision_id = (
        raw_pointer.get("requirement_revision_id")
        if isinstance(raw_pointer, dict)
        else None
    )
    if not isinstance(revision_id, str):
        return AuthorityDiagnosis(
            damage="pointer_invalid",
            detail=(
                "requirements/active.json does not name a "
                "requirement revision"
            ),
            validated_revisions=validated,
            active_revision_id=None,
        )

    try:
        load_requirement_revision(
            task_directory=task_directory,
            requirement_revision_id=revision_id,
        )
    except RequirementRevisionError as exc:
        return AuthorityDiagnosis(
            damage="revision_broken",
            detail=(
                f"the active revision {revision_id} fails its "
                f"integrity checks: {exc}"
            ),
            validated_revisions=validated,
            active_revision_id=revision_id,
        )
    except Exception as exc:  # corrupt beyond the typed error
        return AuthorityDiagnosis(
            damage="revision_broken",
            detail=(
                f"the active revision {revision_id} is broken: {exc}"
            ),
            validated_revisions=validated,
            active_revision_id=revision_id,
        )

    return AuthorityDiagnosis(
        damage="authority_healthy",
        detail=(
            "the active pointer and its frozen revision pass "
            "integrity checks"
        ),
        validated_revisions=validated,
        active_revision_id=revision_id,
    )


def _preserve_damaged_pointer(
    task_directory: Path,
) -> str | None:
    """Copy the damaged pointer bytes into the repair history."""

    pointer_path = active_requirement_revision_path(
        task_directory
    )
    if not pointer_path.exists():
        return None
    damaged = pointer_path.read_bytes()
    digest = hashlib.sha256(damaged).hexdigest()[:12]
    evidence_path = (
        task_directory
        / _REPAIR_DIRECTORY
        / f"damaged-active-{digest}.json"
    )
    evidence_path.parent.mkdir(parents=True, exist_ok=True)
    if not evidence_path.exists():
        evidence_path.write_bytes(damaged)
    return str(
        evidence_path.relative_to(task_directory)
    )


def _record_id(
    *,
    task_id: str,
    damage: AuthorityDamage,
    action: str,
    target: str | None,
    damage_detail: str,
    source_digest: str | None = None,
) -> str:
    """Content-addressed transaction identity (F4).

    Binds the task, diagnosed damage, action, and the explicit human
    decision (target revision, or the exact source-set digest for the
    new-revision mode) — never the wall clock — so a re-derived
    transaction after a crash converges onto the same immutable
    record.
    """

    payload = json.dumps(
        {
            "task_id": task_id,
            "damage": damage,
            "action": action,
            "target": target,
            "damage_detail": damage_detail,
            "source_digest": source_digest,
        },
        ensure_ascii=False,
        sort_keys=True,
    ).encode("utf-8")
    digest = hashlib.sha256(payload).hexdigest()[:16]
    return f"authority-repair-{digest}"


def _source_set_digest(
    *,
    repository_path: Path,
    requirement_paths: tuple[Path, ...],
    reference_paths: tuple[Path, ...],
) -> str:
    """Content digest of the exact human-supplied source set.

    Computed before any mutation so the immutable intent record can
    bind the decision even though the created revision id does not
    exist yet.
    """

    contracts, references = _resolve_source_role_inputs(
        repository_path=repository_path,
        source_paths=None,
        requirement_paths=requirement_paths,
        reference_paths=reference_paths,
    )
    triples = sorted(
        (
            source.source_role,
            source.source_path,
            source.fingerprint,
        )
        for source in [*contracts, *references]
    )
    payload = json.dumps(
        triples,
        ensure_ascii=False,
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:16]


def _reusable_frozen_revision(
    task_directory: Path,
    *,
    source_digest: str,
    active_revision_id: str | None,
) -> str | None:
    """A frozen revision with exactly this source set, if any.

    Closes the crash window between freezing a new revision and
    journaling its id: a re-entry reuses the already-frozen revision
    instead of creating a duplicate.
    """

    root = requirement_revisions_root(task_directory)
    if not root.is_dir():
        return None
    for path in sorted(
        root.glob("REQREV-*"),
        reverse=True,
    ):
        if not path.is_dir():
            continue
        if path.name == active_revision_id:
            continue
        try:
            manifest = load_requirement_revision(
                task_directory=task_directory,
                requirement_revision_id=path.name,
            )
        except Exception:
            continue
        triples = sorted(
            (
                entry.source_role,
                entry.source_path,
                entry.fingerprint,
            )
            for entry in manifest.files
        )
        candidate = hashlib.sha256(
            json.dumps(
                triples,
                ensure_ascii=False,
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()[:16]
        if candidate == source_digest:
            return path.name
    return None


def _save_record(
    task_directory: Path,
    record: RequirementAuthorityRepairRecord,
) -> Path:
    target = (
        task_directory
        / _REPAIR_DIRECTORY
        / f"{record.record_id}.json"
    )
    if target.exists():
        existing = json.loads(
            target.read_text(encoding="utf-8")
        )
        existing.pop("applied_at", None)
        replayed = record.model_dump(mode="json")
        replayed.pop("applied_at", None)
        if existing == replayed:
            return target
        raise RequirementAuthorityRepairError(
            f"immutable authority-repair record conflict: {target}"
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(
            record.model_dump(mode="json"),
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return target


def _save_journal(
    task_directory: Path,
    *,
    record_id: str,
    phase: str,
    compatibility_facts: tuple[str, ...] = (),
    revision_id: str | None = None,
) -> None:
    """Persist the durable phase marker and executed facts.

    The journal is the mutable execution half of one recorded
    transaction: it carries the durable phase frontier (intent,
    revision_created, activated, converged) and, for the
    new-revision mode, the revision id that the immutable intent
    record cannot know before the freeze. The replacement goes
    through the shared ``atomic_write_json`` primitive (fsync +
    ``os.replace``, C4), so a crash before the replace leaves the
    prior valid phase and a crash after it exposes the new one.
    """

    from long_agent_orchestrator.runtime_json import (
        atomic_write_json,
    )

    target = (
        task_directory
        / _REPAIR_DIRECTORY
        / f"{record_id}.journal.json"
    )
    atomic_write_json(
        target,
        {
            "phase": phase,
            "compatibility_facts": list(
                compatibility_facts
            ),
            "revision_id": revision_id,
            "updated_at": _utc_now_iso(),
        },
    )


def _load_journal(
    task_directory: Path,
    record_id: str,
) -> dict[str, object] | None:
    """Load the execution journal of one recorded transaction."""

    target = (
        task_directory
        / _REPAIR_DIRECTORY
        / f"{record_id}.journal.json"
    )
    if not target.is_file():
        return None
    try:
        loaded = json.loads(
            target.read_text(encoding="utf-8")
        )
    except (OSError, json.JSONDecodeError):
        return None
    return loaded if isinstance(loaded, dict) else None


def load_requirement_authority_repair_records(
    task_directory: Path,
) -> tuple[RequirementAuthorityRepairRecord, ...]:
    directory = task_directory / _REPAIR_DIRECTORY
    if not directory.is_dir():
        return ()
    records: list[RequirementAuthorityRepairRecord] = []
    for path in sorted(directory.glob("authority-repair-*.json")):
        if path.name.endswith(".journal.json"):
            continue
        records.append(
            RequirementAuthorityRepairRecord.model_validate(
                json.loads(path.read_text(encoding="utf-8"))
            )
        )
    return tuple(records)


@dataclass(frozen=True, slots=True)
class AuthorityRepairResult:
    """Outcome of one authority repair."""

    record: RequirementAuthorityRepairRecord
    state: AutonomousState
    detail: str


def _compatibility_check(
    *,
    state: AutonomousState,
    task_directory: Path,
    repository_path: Path,
) -> tuple[tuple[str, ...], AutonomousState | None]:
    """Post-change compatibility facts; never a gate.

    Returns the facts and, when the drift guard escalates (the
    repaired revision's bytes differ from the repository), the
    escalated state — the ordinary requirement-revision path then
    owns the follow-up.
    """

    facts: list[str] = []

    try:
        plan = load_autonomous_plan(
            repository_path,
            expected_task_id=state.task_id,
        )
        if (
            plan.requirement_revision_id is not None
            and state.plan_required
        ):
            facts.append(
                "PLAN provenance stamp "
                f"{plan.requirement_revision_id} differs from the "
                "repaired active revision; the next audit cycle "
                "rebinds lazily (provenance only, never a gate)"
            )
    except Exception:
        facts.append(
            "no valid PLAN document to compatibility-check "
            "(PLAN recovery owns that surface)"
        )

    guard_state = enforce_requirement_source_authority(
        state,
        task_directory,
        repository_path=repository_path,
    )
    if guard_state is None:
        facts.append(
            "requirement source authority guard passes on the "
            "repaired revision"
        )
    else:
        facts.append(
            "requirement source drift persists against the repaired "
            "revision; the ordinary requirement-revision path owns "
            "the follow-up"
        )
    return tuple(facts), guard_state


def _restore_routing(
    state: AutonomousState,
    task_directory: Path,
    repository_path: Path,
) -> None:
    state.status = "paused"
    state.handoff_ready = False
    state.failure_kind = None
    state.last_error = None
    state.last_plan_error = None
    try:
        plan = load_autonomous_plan(
            repository_path,
            expected_task_id=state.task_id,
        )
    except Exception:
        state.last_stage_result = "stage_complete"
        save_autonomous_state(state, task_directory)
        return
    mirror_plan_into_state(state, plan)
    if all_plan_stages_completed(plan):
        state.handoff_ready = False
        state.last_stage_result = "plan_exhausted"
    else:
        state.handoff_ready = True
        state.last_stage_result = "stage_complete"
    save_autonomous_state(state, task_directory)


def _converge_after_activation(
    *,
    state: AutonomousState,
    task_directory: Path,
    repository_path: Path,
    record: RequirementAuthorityRepairRecord,
    revision_id: str | None = None,
) -> tuple[str, ...]:
    """Idempotent post-activation tail of one repair transaction.

    Compatibility check, routing convergence, and the durable
    ``converged`` journal marker. Redone wholesale on crash-resume —
    every step is safe to repeat.
    """

    facts, guard_state = _compatibility_check(
        state=state,
        task_directory=task_directory,
        repository_path=repository_path,
    )
    if guard_state is None:
        _restore_routing(
            state,
            task_directory,
            repository_path,
        )
    else:
        for field in AutonomousState.model_fields:
            setattr(
                state,
                field,
                getattr(
                    guard_state,
                    field,
                ),
            )
    _save_journal(
        task_directory,
        record_id=record.record_id,
        phase="converged",
        compatibility_facts=facts,
        revision_id=(
            revision_id
            if revision_id is not None
            else record.target_requirement_revision_id
        ),
    )
    return facts


def repair_requirement_authority(
    *,
    state: AutonomousState,
    task_directory: Path,
    repository_path: Path,
    target_revision: str | None = None,
    requirement_paths: tuple[Path, ...] = (),
    reference_paths: tuple[Path, ...] = (),
    approve_new_revision: bool = False,
) -> AuthorityRepairResult:
    """Repair one corrupt Requirement authority.

    Modes: ``target_revision`` rebuilds the pointer (or rolls back)
    from a validated frozen revision; ``requirement_paths`` with
    ``approve_new_revision`` freezes and activates a complete new
    revision; otherwise the damage is diagnosed and reported only.
    """

    if (
        state.status != "blocked"
        or state.failure_kind
        != "requirement_revision_invalid"
    ):
        raise RequirementAuthorityRepairError(
            "autonomous-repair-requirement-authority requires "
            "blocked(requirement_revision_invalid), got "
            f"status={state.status!r}, failure_kind="
            f"{state.failure_kind!r}"
        )

    diagnosis = diagnose_requirement_authority(task_directory)

    if diagnosis.damage == "authority_healthy":
        # F4 crash-resume door: a prior transaction may have already
        # activated the target revision and died before the routing
        # mirror converged. The unconverged journal plus an active
        # pointer on the recorded target is the resume marker; the
        # idempotent tail completes onto the SAME record.
        records = (
            load_requirement_authority_repair_records(
                task_directory
            )
        )
        for candidate in reversed(records):
            if candidate.action not in {
                "pointer_rebuilt",
                "new_revision_frozen",
            }:
                continue
            journal = _load_journal(
                task_directory,
                candidate.record_id,
            )
            if (
                journal is None
                or journal.get("phase") == "converged"
            ):
                continue
            resumed_target = (
                candidate.target_requirement_revision_id
            )
            journaled_revision = journal.get("revision_id")
            if (
                resumed_target is None
                and isinstance(journaled_revision, str)
            ):
                resumed_target = journaled_revision
            if (
                resumed_target is None
                or resumed_target
                != diagnosis.active_revision_id
            ):
                continue
            facts = _converge_after_activation(
                state=state,
                task_directory=task_directory,
                repository_path=repository_path,
                record=candidate,
            )
            return AuthorityRepairResult(
                record=candidate,
                state=state,
                detail=(
                    "resumed the recorded authority repair to "
                    f"convergence on {resumed_target}; "
                    + "; ".join(facts)
                ),
            )
        raise RequirementAuthorityRepairError(
            "the Requirement authority passes integrity checks; "
            "the blocked state has another cause"
        )

    if target_revision is not None:
        if (
            target_revision
            not in diagnosis.validated_revisions
        ):
            raise RequirementAuthorityRepairError(
                f"target revision {target_revision} is not a "
                "validated frozen revision; validated: "
                f"{list(diagnosis.validated_revisions)}"
            )
        preserved = _preserve_damaged_pointer(task_directory)
        # F4: the deterministic immutable intent record lands BEFORE
        # the pointer activation; durable phase markers and the
        # executed compatibility facts live in the mutable journal.
        record = RequirementAuthorityRepairRecord(
            record_id=_record_id(
                task_id=state.task_id,
                damage=diagnosis.damage,
                action="pointer_rebuilt",
                target=target_revision,
                damage_detail=diagnosis.detail,
            ),
            task_id=state.task_id,
            damage=diagnosis.damage,
            damage_detail=diagnosis.detail,
            action="pointer_rebuilt",
            target_requirement_revision_id=target_revision,
            evidence_preserved=(
                () if preserved is None else (preserved,)
            ),
            compatibility_facts=(),
            applied_at=_utc_now_iso(),
        )
        _save_record(task_directory, record)
        _save_journal(
            task_directory,
            record_id=record.record_id,
            phase="intent",
        )
        activate_requirement_revision(
            task_directory=task_directory,
            requirement_revision_id=target_revision,
        )
        _save_journal(
            task_directory,
            record_id=record.record_id,
            phase="activated",
            revision_id=target_revision,
        )
        facts = _converge_after_activation(
            state=state,
            task_directory=task_directory,
            repository_path=repository_path,
            record=record,
        )
        return AuthorityRepairResult(
            record=record,
            state=state,
            detail=(
                f"active pointer rebuilt to {target_revision}; "
                + "; ".join(facts)
            ),
        )

    if requirement_paths:
        if not approve_new_revision:
            raise RequirementAuthorityRepairError(
                "freezing a complete new Requirement revision "
                "requires explicit --approve"
            )
        # F4: the immutable intent record binds the exact human
        # source set (content digest) BEFORE the freeze — the created
        # revision id cannot be known yet, so it is journaled, and a
        # crash between freeze and journal reuses the frozen revision
        # by content instead of duplicating it. The freeze itself
        # changes the diagnosis detail (the validated-revision list),
        # so crash-resume matches on the stable digest fact rather
        # than re-deriving the record id.
        source_digest = _source_set_digest(
            repository_path=repository_path,
            requirement_paths=requirement_paths,
            reference_paths=reference_paths,
        )
        digest_fact = (
            f"human source set sha256: {source_digest}"
        )
        resumable_record = None
        for candidate in reversed(
            load_requirement_authority_repair_records(
                task_directory
            )
        ):
            if (
                candidate.task_id == state.task_id
                and candidate.action == "new_revision_frozen"
                and candidate.compatibility_facts[:1]
                == (digest_fact,)
            ):
                journal = _load_journal(
                    task_directory,
                    candidate.record_id,
                )
                if (
                    journal is not None
                    and journal.get("phase") != "converged"
                ):
                    resumable_record = candidate
                break
        if resumable_record is not None:
            record = resumable_record
        else:
            preserved = _preserve_damaged_pointer(
                task_directory
            )
            record = RequirementAuthorityRepairRecord(
                record_id=_record_id(
                    task_id=state.task_id,
                    damage=diagnosis.damage,
                    action="new_revision_frozen",
                    target=None,
                    damage_detail=diagnosis.detail,
                    source_digest=source_digest,
                ),
                task_id=state.task_id,
                damage=diagnosis.damage,
                damage_detail=diagnosis.detail,
                action="new_revision_frozen",
                target_requirement_revision_id=None,
                evidence_preserved=(
                    () if preserved is None else (preserved,)
                ),
                compatibility_facts=(digest_fact,),
                applied_at=_utc_now_iso(),
            )
            _save_record(task_directory, record)
        _save_journal(
            task_directory,
            record_id=record.record_id,
            phase="intent",
        )
        journal = _load_journal(
            task_directory,
            record.record_id,
        )
        revision_id: str | None = None
        journaled_revision = (
            journal.get("revision_id")
            if journal is not None
            else None
        )
        if isinstance(journaled_revision, str):
            revision_id = journaled_revision
        if revision_id is None:
            revision_id = _reusable_frozen_revision(
                task_directory,
                source_digest=source_digest,
                active_revision_id=(
                    diagnosis.active_revision_id
                ),
            )
        if revision_id is None:
            created = create_requirement_revision(
                repository_path=repository_path,
                task_directory=task_directory,
                requirement_paths=list(requirement_paths),
                reference_paths=list(reference_paths),
            )
            revision_id = (
                created.requirement_revision_id
            )
            _save_journal(
                task_directory,
                record_id=record.record_id,
                phase="revision_created",
                revision_id=revision_id,
            )
        activate_requirement_revision(
            task_directory=task_directory,
            requirement_revision_id=revision_id,
        )
        _save_journal(
            task_directory,
            record_id=record.record_id,
            phase="activated",
            revision_id=revision_id,
        )
        facts = _converge_after_activation(
            state=state,
            task_directory=task_directory,
            repository_path=repository_path,
            record=record,
            revision_id=revision_id,
        )
        return AuthorityRepairResult(
            record=record,
            state=state,
            detail=(
                f"new frozen revision {revision_id} activated; "
                + "; ".join(facts)
            ),
        )

    record = RequirementAuthorityRepairRecord(
        record_id=_record_id(
            task_id=state.task_id,
            damage=diagnosis.damage,
            action="diagnosed_only",
            target=None,
            damage_detail=diagnosis.detail,
        ),
        task_id=state.task_id,
        damage=diagnosis.damage,
        damage_detail=diagnosis.detail,
        action="diagnosed_only",
        target_requirement_revision_id=None,
        evidence_preserved=(),
        compatibility_facts=(
            f"validated frozen revisions: "
            f"{list(diagnosis.validated_revisions) or 'none'}",
        ),
        applied_at=_utc_now_iso(),
    )
    _save_record(task_directory, record)
    return AuthorityRepairResult(
        record=record,
        state=state,
        detail=(
            f"{diagnosis.damage}: {diagnosis.detail}; validated "
            "frozen revisions: "
            f"{list(diagnosis.validated_revisions) or 'none'}. "
            "Rebuild the pointer with --revision, or supply a "
            "complete new source set with --requirement-file "
            "and --approve."
        ),
    )


__all__ = [
    "AuthorityDamage",
    "AuthorityDiagnosis",
    "AuthorityRepairResult",
    "RequirementAuthorityRepairError",
    "RequirementAuthorityRepairRecord",
    "diagnose_requirement_authority",
    "load_requirement_authority_repair_records",
    "repair_requirement_authority",
    "requirement_revision_path",
]
