"""Bounded automatic structural stage splitting (Part D).

A persistent-PLAN stage that repeatedly exhausts its Development
max-turn fuse without producing a valid structured completion may be
split automatically — WITHOUT human authorship — into two or more
smaller ordered stages. This module is the single Controller authority
for that mutation and is deliberately narrow:

Trigger scope
    Only repeated Development max-turn exhaustion may lead here. The
    lifecycle wiring (one context-enriched Development retry first, the
    fresh-session split proposer second) lives in the resume/recovery
    seam; this module re-proves eligibility from durable facts and
    refuses anything else.

Proposer authority — and nothing more
    The fresh-session split proposer may ONLY replace the failed stage
    with ``MIN_SPLIT_SLICES..MAX_SPLIT_SLICES`` ordered semantic slices
    (title, objective, acceptance_criteria, verification_commands).
    A proposal is *structural* when every source acceptance criterion
    and verification command remains present verbatim. Criteria may be
    repeated across slices but cannot be reworded or invented. Source
    verification commands may be repeated, and focused commands may be
    added so every slice remains independently verifiable; the complete
    resulting PLAN must pass canonical command admission before any
    mutation. Dropping or weakening source coverage fails closed to the
    existing HUMAN_REQUIRED(development_blocked) boundary. The proposer
    has NO authority over the PLAN objective, Requirement provenance,
    execution_policy (the approved Development max-turn fuse),
    completed stages, runtime counters, stage IDs, dependencies,
    repair coverage, or the PLAN revision number.

Controller-owned mechanics
    The Controller assigns every mechanical identity: slice 1 keeps the
    source stage's ID, dependencies and repair coverage as a FRESH
    incarnation (runtime reset, ``attempts = 0``); continuation slices
    are inserted directly after it with contiguous IDs and chained
    dependencies; a pristine pending suffix is mechanically
    renumbered — the exact machinery of the human-approved bounded
    stage revision. The PLAN revision is incremented, the split audit
    is persisted BEFORE the PLAN mutation, and — for tasks under the
    initial-PLAN-approval gate — the approved binding
    (``approved_plan_revision`` / ``approved_plan_fingerprint``) is
    re-stamped by this authoritative mutation itself with the audit, so
    Development can continue without another human gate.

Split-loop bounds
    A stage ID that was already the source of an applied split can
    never be split again, and a PLAN lifetime allows at most
    ``MAX_STAGE_SPLITS_PER_PLAN`` applied splits in total. Either bound
    fails closed. Replacements are fresh incarnations, so the hard
    stage attempt budget (``0 <= attempts <= max_attempts``) is never
    exceeded by a split; splitting is the second — and only second —
    authorized source of a fresh stage incarnation besides an explicit
    human-approved PLAN revision.

Crash semantics follow the PLAN revision transaction pattern: the
immutable audit record (current_plan + resulting_plan) is persisted
before any authoritative mutation, and a replayed proposal reconciles
against the audit record: PLAN already matching the result re-syncs
state only; PLAN still matching the source completes the interrupted
write; anything else fails closed.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from long_agent_orchestrator.autonomous_plan import (
    MAX_PLAN_STAGES,
    PLAN_FINGERPRINT_PATTERN,
    AutonomousPlanDocument,
    AutonomousPlanError,
    AutonomousPlanStage,
    autonomous_plan_path,
    completed_plan_stage_count,
    load_autonomous_plan,
    plan_content_fingerprint,
    save_autonomous_plan,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    save_autonomous_state,
)
from long_agent_orchestrator.plan_revision import (
    CurrentStagePlanRevisionSlice,
    PlanRevisionRequestError,
    _insert_continuation_stages,
    non_final_suffix_renumber_error,
)
from long_agent_orchestrator.verification_definition_admission import (
    preflight_plan_verification_definitions,
)

SCHEMA_VERSION = 1
_HISTORY_DIRECTORY = "stage-split-history"

# A split replaces one failed stage with at least two ordered slices and
# at most MAX_SPLIT_SLICES, mirroring the bounded human-approved stage
# revision slice count.
MIN_SPLIT_SLICES = 2
MAX_SPLIT_SLICES = 8

# Lifetime split budget for one persistent-PLAN task. Splits are an
# automatic last resort, not a routine decomposition tool: once the
# budget is spent, repeated exhaustion escalates to the existing
# HUMAN_REQUIRED(development_blocked) boundary.
MAX_STAGE_SPLITS_PER_PLAN = 3

AUTOMATIC_STAGE_SPLIT_TRIGGER_RESULT = "max_turns"


def is_automatic_stage_split_trigger_result(
    last_stage_result: str | None,
) -> bool:
    """Return whether the exact automatic split trigger is present."""
    return last_stage_result == AUTOMATIC_STAGE_SPLIT_TRIGGER_RESULT


class StageSplitError(ValueError):
    """Base error for structural stage split persistence."""


class StageSplitJsonError(StageSplitError):
    """A persisted stage split artifact is not valid JSON."""


class StageSplitSchemaError(StageSplitError):
    """A persisted stage split artifact violates its strict schema."""


class StageSplitConflictError(StageSplitError):
    """The same proposal_id already has a different split audit record."""


class StageSplitSlice(BaseModel):
    """One ordered semantic slice of a split source stage.

    A slice carries semantic fields only. The Controller assigns every
    mechanical identity (stage ID, dependencies), preserves repair
    coverage mechanically, and initializes all runtime counters.
    """

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1)
    objective: str = Field(min_length=1)
    acceptance_criteria: list[str] = Field(min_length=1)
    verification_commands: list[str] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_slice(self) -> StageSplitSlice:
        for item in self.acceptance_criteria:
            if not item.strip():
                raise ValueError(
                    "acceptance_criteria entries must not be blank"
                )
        for command in self.verification_commands:
            if not command.strip():
                raise ValueError(
                    "verification_commands entries must not be blank"
                )
        if not self.title.strip() or not self.objective.strip():
            raise ValueError("title and objective must not be blank")
        return self


class StageSplitProposal(BaseModel):
    """A fresh-session proposal to structurally split ONE failed stage.

    The proposer may only author the ordered semantic slices plus the
    lineage facts below. It cannot author stage IDs, dependencies,
    repair coverage, runtime counters, PLAN objectives, provenance, the
    execution_policy, or the resulting PLAN revision: all of those are
    Controller-assigned at application time.

    ``proposal_id`` is content-derived (see
    ``stage_split_proposal_id``), so an identical retry is byte-stable
    and the immutable audit record is idempotent under crash replay.
    """

    model_config = ConfigDict(extra="forbid")

    schema_version: int = SCHEMA_VERSION
    task_id: str = Field(min_length=1)
    source_plan_revision: int = Field(ge=1)
    source_stage_id: str = Field(pattern=r"^stage-[0-9]{3}$")
    source_plan_fingerprint: str = Field(
        pattern=PLAN_FINGERPRINT_PATTERN
    )
    reason: str = Field(min_length=1)
    # Lineage/audit facts proving the trigger: how many Development
    # attempts the source stage had consumed when the proposer ran, and
    # the exact ``max_turns`` result that ended the final one.
    prior_attempt_count: int = Field(ge=1)
    trigger_last_stage_result: str = Field(min_length=1)
    replacement_slices: list[StageSplitSlice] = Field(
        min_length=MIN_SPLIT_SLICES,
        max_length=MAX_SPLIT_SLICES,
    )

    @model_validator(mode="after")
    def _validate_proposal(self) -> StageSplitProposal:
        if self.schema_version != SCHEMA_VERSION:
            raise ValueError(
                f"schema_version must be {SCHEMA_VERSION}, "
                f"got {self.schema_version}"
            )
        if not self.reason.strip():
            raise ValueError("reason must not be blank")
        if not is_automatic_stage_split_trigger_result(
            self.trigger_last_stage_result
        ):
            raise ValueError(
                "trigger_last_stage_result must be exactly "
                f"'max_turns', got "
                f"{self.trigger_last_stage_result!r}"
            )
        return self


def stage_split_proposal_id(
    proposal: StageSplitProposal,
) -> str:
    """Derive the content-bound split proposal identity.

    Every proposal field is authoritative content, so the identity is a
    canonical digest over the whole proposal. Repeating an identical
    proposal (crash replay) yields the same id; any changed proposal is
    a different identity and conflicts with an existing audit record.
    """

    encoded = json.dumps(
        proposal.model_dump(mode="json"),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return f"stage-split-{hashlib.sha256(encoded).hexdigest()[:16]}"


def stage_split_proposal_json_schema() -> dict[str, object]:
    """Return the provider-facing schema for a structural split."""

    return StageSplitProposal.model_json_schema()


class StageSplitAuditRecord(BaseModel):
    """One immutable structural split and its before/after PLAN."""

    model_config = ConfigDict(extra="forbid")

    schema_version: int = SCHEMA_VERSION
    proposal_id: str = Field(min_length=1)
    task_id: str = Field(min_length=1)
    applied_at: datetime
    proposal: StageSplitProposal
    current_plan: AutonomousPlanDocument
    resulting_plan: AutonomousPlanDocument

    @model_validator(mode="after")
    def _validate_record(self) -> StageSplitAuditRecord:
        if self.schema_version != SCHEMA_VERSION:
            raise ValueError(
                f"schema_version must be {SCHEMA_VERSION}, "
                f"got {self.schema_version}"
            )

        if self.applied_at.utcoffset() is None:
            raise ValueError(
                "applied_at must include timezone information"
            )

        task_ids = {
            self.task_id,
            self.proposal.task_id,
            self.current_plan.task_id,
            self.resulting_plan.task_id,
        }
        if len(task_ids) != 1:
            raise ValueError(
                "task_id must match the proposal and both PLAN documents"
            )

        if self.current_plan.revision != (
            self.proposal.source_plan_revision
        ):
            raise ValueError(
                "current_plan.revision must match "
                "proposal.source_plan_revision"
            )

        expected_revision = self.proposal.source_plan_revision + 1
        if self.resulting_plan.revision != expected_revision:
            raise ValueError(
                "resulting_plan.revision must equal "
                f"{expected_revision}"
            )

        if self.proposal.source_plan_fingerprint != (
            plan_content_fingerprint(self.current_plan)
        ):
            raise ValueError(
                "proposal.source_plan_fingerprint must match "
                "current_plan content"
            )

        return self


def stage_split_history_directory(task_directory: Path) -> Path:
    """Return the private split-history directory."""

    return task_directory / _HISTORY_DIRECTORY


def stage_split_audit_path(
    task_directory: Path,
    proposal_id: str,
) -> Path:
    """Return a traversal-safe path derived from proposal_id."""

    if not proposal_id:
        raise ValueError("proposal_id must not be empty")

    digest = hashlib.sha256(proposal_id.encode("utf-8")).hexdigest()
    return stage_split_history_directory(task_directory) / (
        f"{digest}.json"
    )


def _normalize_audit_record(
    record: StageSplitAuditRecord,
) -> StageSplitAuditRecord:
    try:
        return StageSplitAuditRecord.model_validate(
            record.model_dump(mode="json")
        )
    except ValidationError as exc:
        raise StageSplitSchemaError(str(exc)) from exc


def save_stage_split_audit(
    task_directory: Path,
    record: StageSplitAuditRecord,
) -> Path:
    """Atomically create one immutable, idempotent split audit record.

    The target is never overwritten. Repeating the same record succeeds;
    repeating the proposal_id with different content raises a conflict.
    """

    normalized = _normalize_audit_record(record)
    target = stage_split_audit_path(
        task_directory,
        normalized.proposal_id,
    )
    target.parent.mkdir(parents=True, exist_ok=True)

    encoded = json.dumps(
        normalized.model_dump(mode="json"),
        ensure_ascii=False,
        indent=2,
    )

    file_descriptor, temporary_path = tempfile.mkstemp(
        dir=target.parent,
        prefix=".stage-split-audit-",
        suffix=".tmp",
    )

    try:
        with os.fdopen(
            file_descriptor,
            "w",
            encoding="utf-8",
        ) as handle:
            handle.write(encoded)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())

        try:
            # Hard-link creation is atomic and refuses to overwrite an
            # existing immutable record.
            os.link(temporary_path, target)
        except FileExistsError:
            existing = load_stage_split_audit(
                task_directory,
                normalized.proposal_id,
            )
            if existing != normalized:
                raise StageSplitConflictError(
                    "stage split audit already exists with different "
                    f"content for proposal_id {normalized.proposal_id!r}"
                ) from None
    finally:
        try:
            os.unlink(temporary_path)
        except FileNotFoundError:
            pass

    return target


def load_stage_split_audit(
    task_directory: Path,
    proposal_id: str,
) -> StageSplitAuditRecord | None:
    """Load and strictly validate one split audit record."""

    target = stage_split_audit_path(task_directory, proposal_id)
    if not target.is_file():
        return None

    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise StageSplitJsonError(
            f"invalid stage split audit JSON: {exc}"
        ) from exc

    try:
        record = StageSplitAuditRecord.model_validate(payload)
    except ValidationError as exc:
        raise StageSplitSchemaError(
            f"invalid stage split audit schema: {exc}"
        ) from exc

    if record.proposal_id != proposal_id:
        raise StageSplitSchemaError(
            "split audit filename proposal_id does not match "
            "record.proposal_id"
        )

    return record


def load_stage_split_history(
    task_directory: Path,
) -> tuple[StageSplitAuditRecord, ...]:
    """Load every persisted split audit record, oldest first.

    Any malformed record fails closed: a damaged split history must
    never silently loosen the split-loop bounds.
    """

    directory = stage_split_history_directory(task_directory)
    if not directory.is_dir():
        return ()

    records: list[StageSplitAuditRecord] = []

    for path in sorted(directory.glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise StageSplitJsonError(
                f"invalid stage split history JSON {path.name}: {exc}"
            ) from exc

        try:
            record = StageSplitAuditRecord.model_validate(payload)
        except ValidationError as exc:
            raise StageSplitSchemaError(
                f"invalid stage split history schema {path.name}: {exc}"
            ) from exc

        records.append(record)

    records.sort(key=lambda record: record.applied_at)
    return tuple(records)


def _preserved_coverage_error(
    field_name: str,
    source_items: list[str],
    slices: list[StageSplitSlice],
    *,
    allow_new_entries: bool,
) -> str | None:
    """Return why slices do not preserve source coverage verbatim.

    Every source entry (including duplicate source entries) must remain
    present at least as many times across the slices. Acceptance criteria
    may only duplicate source entries. Verification commands may also add
    focused commands; canonical command admission validates those later,
    before the PLAN mutation is persisted.
    """

    slice_items: list[str] = []
    for slice_model in slices:
        if field_name == "acceptance_criteria":
            slice_items.extend(slice_model.acceptance_criteria)
        else:
            slice_items.extend(slice_model.verification_commands)

    source_counts = Counter(source_items)
    slice_counts = Counter(slice_items)

    missing = sorted((source_counts - slice_counts).elements())
    if missing:
        return (
            f"replacement slices do not preserve all source "
            f"{field_name} verbatim; missing entries: {missing}"
        )

    if not allow_new_entries:
        invented = sorted(set(slice_counts) - set(source_counts))
        if invented:
            return (
                f"replacement slices contain added or reworded "
                f"{field_name}: {invented}"
            )

    return None


def _split_loop_bound_error(
    proposal: StageSplitProposal,
    history: tuple[StageSplitAuditRecord, ...],
) -> str | None:
    """Return why this source stage / PLAN may not be split (again)."""

    if len(history) >= MAX_STAGE_SPLITS_PER_PLAN:
        return (
            "the PLAN lifetime split budget is exhausted: "
            f"{len(history)} of {MAX_STAGE_SPLITS_PER_PLAN} "
            "structural splits already applied"
        )

    for record in history:
        if (
            record.proposal.source_stage_id
            == proposal.source_stage_id
        ):
            return (
                f"{proposal.source_stage_id} was already split by "
                f"split audit {record.proposal_id}; an already-split "
                "stage can never be split again"
            )

    return None


def validate_structural_stage_split(
    *,
    plan: AutonomousPlanDocument,
    state: AutonomousState,
    proposal: StageSplitProposal,
    history: tuple[StageSplitAuditRecord, ...],
) -> tuple[str, ...]:
    """Deterministically screen one split proposal. Pure; no I/O.

    Returns an empty tuple when the proposal is a valid structural
    split eligible for automatic application, otherwise every rejection
    reason. Callers must treat ANY reason as fail closed: the task
    escalates to the existing HUMAN_REQUIRED(development_blocked)
    boundary instead of applying the proposal.
    """

    reasons: list[str] = []

    if proposal.task_id != plan.task_id:
        reasons.append(
            "proposal task_id does not match the current PLAN"
        )

    if proposal.source_plan_revision != plan.revision:
        reasons.append(
            "proposal is stale: source_plan_revision "
            f"{proposal.source_plan_revision} does not match current "
            f"PLAN revision {plan.revision}"
        )

    current_fingerprint = plan_content_fingerprint(plan)
    if proposal.source_plan_fingerprint != current_fingerprint:
        reasons.append(
            "proposal is stale: source_plan_fingerprint does not "
            "match the current PLAN content fingerprint"
        )

    source_stage: AutonomousPlanStage | None = None
    source_index: int | None = None
    for index, stage in enumerate(plan.stages):
        if stage.stage_id == proposal.source_stage_id:
            source_stage = stage
            source_index = index
            break

    if source_stage is None or source_index is None:
        reasons.append(
            "source_stage_id does not exist in the current PLAN: "
            f"{proposal.source_stage_id}"
        )
        # Structural checks below need a concrete source stage.
        return tuple(reasons)

    if source_stage.status != "in_progress":
        reasons.append(
            f"source stage {source_stage.stage_id} is "
            f"{source_stage.status!r}; only the failed in-progress "
            "stage may be split"
        )

    if state.plan_required and (
        state.current_plan_stage_id != proposal.source_stage_id
    ):
        reasons.append(
            f"current stage {state.current_plan_stage_id!r} is not "
            f"the proposal source stage {proposal.source_stage_id}"
        )

    if not is_automatic_stage_split_trigger_result(
        state.last_stage_result
    ):
        reasons.append(
            "automatic splitting requires last_stage_result='max_turns'; "
            f"got {state.last_stage_result!r}"
        )

    if state.last_stage_result != proposal.trigger_last_stage_result:
        reasons.append(
            "proposal trigger_last_stage_result "
            f"{proposal.trigger_last_stage_result!r} does not match "
            f"the recorded last_stage_result {state.last_stage_result!r}"
        )

    if source_stage.attempts != proposal.prior_attempt_count:
        reasons.append(
            "proposal prior_attempt_count "
            f"{proposal.prior_attempt_count} does not match the "
            f"durable stage attempts {source_stage.attempts}"
        )

    criteria_error = _preserved_coverage_error(
        "acceptance_criteria",
        source_stage.acceptance_criteria,
        proposal.replacement_slices,
        allow_new_entries=False,
    )
    if criteria_error is not None:
        reasons.append(criteria_error)

    commands_error = _preserved_coverage_error(
        "verification_commands",
        source_stage.verification_commands,
        proposal.replacement_slices,
        allow_new_entries=True,
    )
    if commands_error is not None:
        reasons.append(commands_error)

    renumber_error = non_final_suffix_renumber_error(
        plan,
        proposal.source_stage_id,
    )
    if renumber_error is not None:
        reasons.append(
            "the suffix after the source stage cannot be renumbered "
            f"safely: {renumber_error}"
        )

    capacity_required = (
        len(plan.stages) + len(proposal.replacement_slices) - 1
    )
    if capacity_required > MAX_PLAN_STAGES:
        reasons.append(
            "the split would exceed the lifetime PLAN capacity of "
            f"{MAX_PLAN_STAGES} stages"
        )

    loop_error = _split_loop_bound_error(proposal, history)
    if loop_error is not None:
        reasons.append(loop_error)

    return tuple(reasons)


def _build_invariant_errors(
    *,
    plan: AutonomousPlanDocument,
    resulting: AutonomousPlanDocument,
    proposal: StageSplitProposal,
) -> tuple[str, ...]:
    """Prove the split changed nothing it has no authority over."""

    reasons: list[str] = []

    if resulting.task_id != plan.task_id:
        reasons.append("the split changed the PLAN task_id")

    if resulting.objective != plan.objective:
        reasons.append("the split changed the PLAN objective")

    if resulting.execution_policy != plan.execution_policy:
        reasons.append(
            "the split changed the PLAN execution_policy "
            "(the approved Development max-turn fuse)"
        )

    if (
        resulting.requirement_revision_id
        != plan.requirement_revision_id
    ):
        reasons.append(
            "the split changed the PLAN Requirement provenance"
        )

    if resulting.revision != plan.revision + 1:
        reasons.append(
            "the split must increment the PLAN revision exactly once"
        )

    source_by_id = {stage.stage_id: stage for stage in plan.stages}
    resulting_by_id = {
        stage.stage_id: stage for stage in resulting.stages
    }

    # Every completed stage must survive byte-identically. Completed
    # stages precede the failed in-progress stage, so they keep their
    # IDs (nothing is inserted before them).
    for stage in plan.stages:
        if stage.status != "completed":
            continue
        counterpart = resulting_by_id.get(stage.stage_id)
        if counterpart is None:
            reasons.append(
                f"completed stage {stage.stage_id} disappeared "
                "in the split result"
            )
            continue
        if counterpart.model_dump(mode="json") != stage.model_dump(
            mode="json"
        ):
            reasons.append(
                f"completed stage {stage.stage_id} was modified by "
                "the split"
            )

    source_stage = source_by_id[proposal.source_stage_id]
    replacement = resulting_by_id.get(proposal.source_stage_id)
    if replacement is None:
        reasons.append(
            "the split dropped the source stage ID instead of "
            "replacing it with slice 1"
        )
    else:
        if replacement.dependencies != source_stage.dependencies:
            reasons.append(
                "slice 1 must keep the source stage's dependencies"
            )
        if replacement.repair_for != source_stage.repair_for:
            reasons.append(
                "slice 1 must keep the source stage's repair coverage"
            )
        if replacement.max_attempts != source_stage.max_attempts:
            reasons.append(
                "slice 1 must keep the source stage's attempt policy"
            )
        if replacement.status != "pending" or replacement.attempts != 0:
            reasons.append(
                "slice 1 must be a fresh incarnation "
                "(pending, attempts=0)"
            )

    return tuple(reasons)


def build_split_resulting_plan(
    *,
    plan: AutonomousPlanDocument,
    proposal: StageSplitProposal,
) -> AutonomousPlanDocument:
    """Compute the Controller-owned split result for a valid proposal.

    Slice 1 keeps the source stage's ID, dependencies and repair
    coverage as a fresh incarnation; continuation slices are inserted
    directly after it with contiguous IDs and mechanically chained
    dependencies; a pristine pending suffix is mechanically
    renumbered. The PLAN revision is incremented exactly once. Every
    field outside this mechanical shape is preserved from ``plan``.

    Raises ``StageSplitError`` when the mechanical shape cannot be
    produced (the validator should have refused the proposal first).
    """

    resulting = plan.model_copy(deep=True)
    resulting.revision = plan.revision + 1

    source_stage = next(
        stage
        for stage in resulting.stages
        if stage.stage_id == proposal.source_stage_id
    )

    first_slice = proposal.replacement_slices[0]
    source_stage.title = first_slice.title
    source_stage.objective = first_slice.objective
    source_stage.acceptance_criteria = list(
        first_slice.acceptance_criteria
    )
    source_stage.verification_commands = list(
        first_slice.verification_commands
    )
    # Fresh incarnation: the split replaces a failed stage definition.
    source_stage.status = "pending"
    source_stage.attempts = 0
    source_stage.completed_stage_number = None
    source_stage.last_summary = None

    continuation_slices = [
        CurrentStagePlanRevisionSlice(
            title=slice_model.title,
            objective=slice_model.objective,
            acceptance_criteria=list(
                slice_model.acceptance_criteria
            ),
            verification_commands=list(
                slice_model.verification_commands
            ),
        )
        for slice_model in proposal.replacement_slices[1:]
    ]

    try:
        _insert_continuation_stages(
            current_plan=plan,
            proposed_plan=resulting,
            requested_by_stage_id=proposal.source_stage_id,
            continuation_slices=continuation_slices,
        )
    except PlanRevisionRequestError as exc:
        raise StageSplitError(str(exc)) from exc

    return AutonomousPlanDocument.model_validate(
        resulting.model_dump(mode="json")
    )


@dataclass(frozen=True, slots=True)
class StageSplitApplicationResult:
    """Outcome of one automatic structural split attempt."""

    action: Literal["applied", "rejected"]
    reasons: tuple[str, ...] = ()
    resulting_plan: AutonomousPlanDocument | None = None
    replayed: bool = False


def _sync_state_after_split(
    *,
    state: AutonomousState,
    repository_path: Path,
    plan: AutonomousPlanDocument,
    applied_at: datetime,
) -> None:
    """Mirror the authoritative PLAN after an applied split.

    The state receives the exact continuation shape of an approved PLAN
    revision (paused, handoff-ready, next-ready-stage routing): the
    split audit history — not ``last_stage_result`` — records that this
    transition was a structural split. For tasks under the initial
    PLAN approval gate, the approved binding is re-stamped by THIS
    authoritative mutation so Development can continue without another
    human gate.
    """

    state.plan_path = str(autonomous_plan_path(repository_path))
    state.plan_revision = plan.revision
    state.plan_stage_count = len(plan.stages)
    state.completed_plan_stages = completed_plan_stage_count(plan)
    state.current_plan_stage_id = None
    state.current_plan_stage_title = None
    state.pending_input_type = "stage_decision"
    state.status = "paused"
    state.handoff_ready = True
    state.last_stage_result = "stage_complete"
    state.failure_kind = None
    state.last_error = None
    state.stage_attempt_retry_pending = False
    # Slice 1 keeps the SOURCE stage ID as a fresh incarnation, so the
    # one-shot context-enriched retry authorization keyed by that ID must
    # not survive into the replacement stages: the fresh incarnation owns
    # its own single authorized retry.
    state.context_enriched_retry_stage_id = None
    # The failed stage's terminated-attempt recovery epoch is replaced
    # by fresh incarnations; retire its local chain while preserving the
    # monotonic per-stage totals.
    state.recovery_required = False
    state.recovery_attempt_count = 0
    state.recovery_attempted_stage = None
    state.recovery_last_failure = None

    if state.initial_plan_approval_required:
        state.approved_plan_revision = plan.revision
        state.approved_plan_fingerprint = (
            plan_content_fingerprint(plan)
        )
        state.approved_plan_at = applied_at.isoformat()


def apply_structural_stage_split(
    *,
    state: AutonomousState,
    repository_path: Path,
    task_directory: Path,
    proposal: StageSplitProposal,
    utc_now: Callable[[], datetime] | None = None,
) -> StageSplitApplicationResult:
    """Validate and apply one automatic structural split.

    Transaction order (audit-before-mutation, crash-safe):

    1. Load the authoritative PLAN and the immutable split history.
    2. Replayed proposal: reconcile against its existing audit record
       (complete an interrupted PLAN write, or re-sync state when the
       split already landed).
    3. Fresh proposal: deterministic validation, mechanical build,
       canonical verification admission, invariant proof.
    4. Persist the immutable split audit BEFORE touching PLAN.json.
    5. Save PLAN.json, then mirror state (including the approved
       binding re-stamp) and persist it.

    Any failure returns ``action="rejected"`` with reasons; the caller
    must escalate to the existing HUMAN_REQUIRED(development_blocked)
    boundary instead. This function never writes a blocked state of its
    own.
    """

    resolved_now = utc_now or (lambda: datetime.now(UTC))
    proposal_id = stage_split_proposal_id(proposal)

    try:
        plan = load_autonomous_plan(
            repository_path,
            expected_task_id=state.task_id,
        )
    except (FileNotFoundError, AutonomousPlanError) as exc:
        return StageSplitApplicationResult(
            action="rejected",
            reasons=(
                f"cannot load the authoritative PLAN: {exc}",
            ),
        )

    try:
        history = load_stage_split_history(task_directory)
    except StageSplitError as exc:
        return StageSplitApplicationResult(
            action="rejected",
            reasons=(
                f"cannot load the split history: {exc}",
            ),
        )

    try:
        existing_audit = load_stage_split_audit(
            task_directory,
            proposal_id,
        )
    except StageSplitError as exc:
        return StageSplitApplicationResult(
            action="rejected",
            reasons=(
                f"cannot load the split audit record: {exc}",
            ),
        )

    if existing_audit is not None:
        return _replay_split_audit(
            state=state,
            repository_path=repository_path,
            task_directory=task_directory,
            plan=plan,
            proposal=proposal,
            proposal_id=proposal_id,
            audit=existing_audit,
            applied_at=resolved_now(),
        )

    rejection_reasons = list(
        validate_structural_stage_split(
            plan=plan,
            state=state,
            proposal=proposal,
            history=history,
        )
    )

    resulting: AutonomousPlanDocument | None = None

    if not rejection_reasons:
        try:
            resulting = build_split_resulting_plan(
                plan=plan,
                proposal=proposal,
            )
        except (StageSplitError, ValueError) as exc:
            rejection_reasons.append(
                f"cannot build the split result: {exc}"
            )

    if not rejection_reasons and resulting is not None:
        invariant_errors = _build_invariant_errors(
            plan=plan,
            resulting=resulting,
            proposal=proposal,
        )
        rejection_reasons.extend(invariant_errors)

        if not rejection_reasons:
            admission_failure = (
                preflight_plan_verification_definitions(
                    resulting,
                    repository_path=repository_path,
                )
            )
            if admission_failure is not None:
                rejection_reasons.append(
                    "split result fails canonical verification "
                    f"admission: {admission_failure.summary}"
                )

    if rejection_reasons or resulting is None:
        return StageSplitApplicationResult(
            action="rejected",
            reasons=tuple(rejection_reasons),
        )

    applied_at = resolved_now()

    # Audit-before-mutation: the immutable record journals the split
    # BEFORE the authoritative PLAN changes.
    try:
        save_stage_split_audit(
            task_directory,
            StageSplitAuditRecord(
                proposal_id=proposal_id,
                task_id=state.task_id,
                applied_at=applied_at,
                proposal=proposal,
                current_plan=plan,
                resulting_plan=resulting,
            ),
        )
    except (OSError, StageSplitError) as exc:
        return StageSplitApplicationResult(
            action="rejected",
            reasons=(
                f"cannot persist the split audit record: {exc}",
            ),
        )

    try:
        save_autonomous_plan(repository_path, resulting)
    except (OSError, AutonomousPlanError, ValueError) as exc:
        return StageSplitApplicationResult(
            action="rejected",
            reasons=(
                "split audit persisted but PLAN.json could not be "
                f"written; fail closed: {exc}",
            ),
        )

    _sync_state_after_split(
        state=state,
        repository_path=repository_path,
        plan=resulting,
        applied_at=applied_at,
    )
    state.last_plan_error = (
        f"Structural split {proposal_id} applied: "
        f"{proposal.source_stage_id} replaced by "
        f"{len(proposal.replacement_slices)} ordered stages as PLAN "
        f"revision {resulting.revision}."
    )
    save_autonomous_state(state, task_directory)

    return StageSplitApplicationResult(
        action="applied",
        resulting_plan=resulting,
    )


def _replay_split_audit(
    *,
    state: AutonomousState,
    repository_path: Path,
    task_directory: Path,
    plan: AutonomousPlanDocument,
    proposal: StageSplitProposal,
    proposal_id: str,
    audit: StageSplitAuditRecord,
    applied_at: datetime,
) -> StageSplitApplicationResult:
    """Reconcile a replayed proposal against its immutable audit.

    Crash-safe and idempotent: an identical proposal over a PLAN that
    already matches the audit's result only re-syncs state; an
    identical proposal over the audit's source PLAN completes the
    interrupted write; every other shape fails closed.
    """

    if audit.proposal != proposal:
        return StageSplitApplicationResult(
            action="rejected",
            reasons=(
                f"a different proposal reuses proposal_id "
                f"{proposal_id}; the existing split audit record is "
                "authoritative",
            ),
        )

    if plan == audit.resulting_plan:
        _sync_state_after_split(
            state=state,
            repository_path=repository_path,
            plan=audit.resulting_plan,
            applied_at=applied_at,
        )
        state.last_plan_error = (
            f"Structural split {proposal_id} was already applied; "
            "state re-synced to the authoritative PLAN."
        )
        save_autonomous_state(state, task_directory)

        return StageSplitApplicationResult(
            action="applied",
            resulting_plan=audit.resulting_plan,
            replayed=True,
        )

    if plan == audit.current_plan:
        try:
            save_autonomous_plan(
                repository_path,
                audit.resulting_plan,
            )
        except (OSError, AutonomousPlanError, ValueError) as exc:
            return StageSplitApplicationResult(
                action="rejected",
                reasons=(
                    "interrupted split could not be completed: "
                    f"{exc}",
                ),
            )

        _sync_state_after_split(
            state=state,
            repository_path=repository_path,
            plan=audit.resulting_plan,
            applied_at=applied_at,
        )
        state.last_plan_error = (
            f"Interrupted structural split {proposal_id} completed "
            "from its immutable audit record."
        )
        save_autonomous_state(state, task_directory)

        return StageSplitApplicationResult(
            action="applied",
            resulting_plan=audit.resulting_plan,
            replayed=True,
        )

    return StageSplitApplicationResult(
        action="rejected",
        reasons=(
            "authoritative PLAN matches neither the split audit's "
            "current_plan nor resulting_plan; the split cannot be "
            "reconciled",
        ),
    )


__all__ = [
    "MAX_SPLIT_SLICES",
    "MAX_STAGE_SPLITS_PER_PLAN",
    "MIN_SPLIT_SLICES",
    "SCHEMA_VERSION",
    "StageSplitApplicationResult",
    "StageSplitAuditRecord",
    "StageSplitConflictError",
    "StageSplitError",
    "StageSplitJsonError",
    "StageSplitProposal",
    "StageSplitSchemaError",
    "StageSplitSlice",
    "apply_structural_stage_split",
    "build_split_resulting_plan",
    "load_stage_split_audit",
    "load_stage_split_history",
    "save_stage_split_audit",
    "stage_split_audit_path",
    "stage_split_history_directory",
    "stage_split_proposal_id",
    "stage_split_proposal_json_schema",
    "validate_structural_stage_split",
]
