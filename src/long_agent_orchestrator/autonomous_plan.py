"""Persistent execution plan for autonomous long-running tasks.

The plan is stored in ``docs/agent/PLAN.json`` inside the target repository.
Claude owns the technical decomposition, while the outer orchestrator owns
runtime status transitions (pending -> in_progress -> completed/blocked).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

SCHEMA_VERSION = 1
_AGENT_DIR = Path("docs") / "agent"
_PLAN_FILENAME = "PLAN.json"
_PLAN_SNAPSHOT_FILENAME = "autonomous-plan-snapshot.json"

# Stage-local Development attempt budget (docs/agent/PROTOCOL.md):
# one logical PLAN stage allows at most DEFAULT_MAX_STAGE_ATTEMPTS full
# Development attempts, including the first execution. The value is the
# design default ("blocked after the third failed attempt") and is
# orchestrator-owned: model-authored attempts/max_attempts values are
# discarded at bootstrap and restored from the pre-call snapshot.
DEFAULT_MAX_STAGE_ATTEMPTS = 3

# Technical PLAN capacity bound. MAX_PLAN_STAGES is NOT a sizing
# recommendation and NOT a planning-policy limit: it is exactly the
# three-digit ``stage-[0-9]{3}`` contiguous ID namespace, so a PLAN
# document can never outgrow its stage-ID contract at any point in its
# lifetime (bootstrap decomposition, human-approved revisions, Task
# Audit repair-stage appends, or Controller-validated structural
# splits). The model chooses the number of stages from the task's own
# structure; the Controller enforces only this mechanical namespace
# capacity.
MAX_PLAN_STAGES = 999

# Content-fingerprint prefix for approved PLAN revisions. Fingerprints
# are canonical sha256 digests over the model-owned decomposition
# (see plan_content_fingerprint) and follow the same shape used by the
# human-authorization machinery.
PLAN_FINGERPRINT_PATTERN = r"^sha256:[0-9a-f]{64}$"

PlanStageStatus = Literal["pending", "in_progress", "completed", "blocked"]


class AutonomousPlanError(ValueError):
    """Base error for loading or updating the autonomous plan."""


class AutonomousPlanJsonError(AutonomousPlanError):
    """PLAN.json is not valid JSON."""


class AutonomousPlanSchemaError(AutonomousPlanError):
    """PLAN.json does not satisfy the strict schema."""


class AutonomousPlanStage(BaseModel):
    """One bounded development stage chosen by Claude during bootstrap."""

    model_config = ConfigDict(extra="forbid")

    stage_id: str = Field(pattern=r"^stage-[0-9]{3}$")
    title: str = Field(min_length=1)
    objective: str = Field(min_length=1)
    dependencies: list[str] = Field(default_factory=list)
    acceptance_criteria: list[str] = Field(min_length=1)
    verification_commands: list[str] = Field(min_length=1)

    # Structural repair coverage metadata. Ordinary Development stages leave
    # this empty. Supplemental Task Audit repair stages identify the blocking
    # Requirements they are intended to address.
    repair_for: list[str] = Field(default_factory=list)

    # Runtime fields are orchestrator-owned. They may be omitted when Claude
    # first creates the file; save_autonomous_plan writes the normalized form.
    status: PlanStageStatus = "pending"
    attempts: int = Field(default=0, ge=0)
    max_attempts: int = Field(default=DEFAULT_MAX_STAGE_ATTEMPTS, ge=1, le=10)
    completed_stage_number: int | None = Field(default=None, ge=1)
    last_summary: str | None = None

    @model_validator(mode="after")
    def _validate_runtime_fields(self) -> AutonomousPlanStage:
        if self.status == "completed" and self.completed_stage_number is None:
            raise ValueError(
                "completed plan stages require completed_stage_number"
            )
        if self.status != "completed" and self.completed_stage_number is not None:
            raise ValueError(
                "completed_stage_number is only valid for completed stages"
            )
        if self.last_summary is not None and not self.last_summary.strip():
            raise ValueError("last_summary must be non-empty when present")

        if len(self.repair_for) != len(set(self.repair_for)):
            raise ValueError(
                "repair_for must not contain duplicate Requirement IDs"
            )

        for requirement_id in self.repair_for:
            if (
                re.fullmatch(
                    r"[A-Za-z0-9][A-Za-z0-9._-]*",
                    requirement_id,
                )
                is None
            ):
                raise ValueError(
                    "repair_for Requirement IDs must use the authoritative "
                    "Requirement ID format"
                )

        return self


class PlanExecutionPolicy(BaseModel):
    """One model-proposed, human-approved Development max-turn fuse.

    Exactly ONE value lives per PLAN (top-level, never per stage):
    every normal Development invocation and every same-stage retry of
    this PLAN runs with ``development_max_turns``. The value is
    model-authored during the planning-only bootstrap invocation,
    frozen by explicit human approval together with the PLAN revision
    it belongs to, and never changed by structural splits, retries,
    recovery, or resume. It is the Development fuse ONLY: Planning,
    Finalizer, Completion Audit and Critic invocations keep their own
    Controller-owned budgets.

    Legacy plans (old archives) carry ``execution_policy=None``; those
    tasks keep their persisted ``state.max_turns`` as the Development
    fuse.
    """

    model_config = ConfigDict(extra="forbid")

    development_max_turns: int = Field(ge=1)
    rationale: str = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_policy(self) -> PlanExecutionPolicy:
        if not self.rationale.strip():
            raise ValueError(
                "execution_policy.rationale must not be blank"
            )
        return self


class AutonomousPlanDocument(BaseModel):
    """Strict, persisted autonomous plan document."""

    model_config = ConfigDict(extra="forbid")

    schema_version: int = Field(default=SCHEMA_VERSION)
    task_id: str = Field(min_length=1)
    objective: str = Field(min_length=1)
    revision: int = Field(default=1, ge=1)

    # Unified PLAN-level Development max-turn fuse (one value per PLAN).
    # Model-authored during planning, frozen by human approval. Absent
    # on legacy plans persisted before this field existed; those tasks
    # keep their persisted state.max_turns.
    execution_policy: PlanExecutionPolicy | None = None

    # D3 sub-ruling ④: provenance only. The active Requirement Revision
    # when this PLAN revision was produced, stamped mechanically at PLAN
    # revision materialization. Used for audit/display only; it is never
    # a gate. Legacy plans carry None.
    requirement_revision_id: str | None = Field(
        default=None,
        pattern=r"^REQREV-[0-9]{6}$",
    )

    stages: list[AutonomousPlanStage] = Field(
        min_length=1,
        max_length=MAX_PLAN_STAGES,
    )

    @model_validator(mode="after")
    def _validate_plan(self) -> AutonomousPlanDocument:
        if self.schema_version != SCHEMA_VERSION:
            raise ValueError(
                f"schema_version must be {SCHEMA_VERSION}, "
                f"got {self.schema_version}"
            )

        seen: set[str] = set()
        for index, stage in enumerate(self.stages, start=1):
            expected_id = f"stage-{index:03d}"
            if stage.stage_id != expected_id:
                raise ValueError(
                    "plan stage IDs must be contiguous and ordered: "
                    f"expected {expected_id}, got {stage.stage_id}"
                )
            if stage.stage_id in seen:
                raise ValueError(f"duplicate stage_id: {stage.stage_id}")

            unknown_dependencies = [
                dependency
                for dependency in stage.dependencies
                if dependency not in seen
            ]
            if unknown_dependencies:
                raise ValueError(
                    f"{stage.stage_id} has dependencies that are not earlier "
                    f"stages: {unknown_dependencies}"
                )
            seen.add(stage.stage_id)

        completed_ids = {
            stage.stage_id for stage in self.stages if stage.status == "completed"
        }
        for stage in self.stages:
            if stage.status in {"in_progress", "completed"}:
                missing = [
                    dependency
                    for dependency in stage.dependencies
                    if dependency not in completed_ids
                ]
                if missing:
                    raise ValueError(
                        f"{stage.stage_id} is {stage.status} but dependencies "
                        f"are incomplete: {missing}"
                    )

        in_progress = [
            stage.stage_id for stage in self.stages if stage.status == "in_progress"
        ]
        if len(in_progress) > 1:
            raise ValueError(
                "at most one plan stage may be in_progress, got "
                f"{in_progress}"
            )

        return self


def autonomous_plan_path(repository_path: Path) -> Path:
    """Return the PLAN.json path for a target repository."""

    return repository_path / _AGENT_DIR / _PLAN_FILENAME


def load_autonomous_plan(
    repository_path: Path,
    *,
    expected_task_id: str | None = None,
) -> AutonomousPlanDocument:
    """Load and strictly validate PLAN.json."""

    path = autonomous_plan_path(repository_path)
    if not path.is_file():
        raise FileNotFoundError(f"PLAN.json does not exist: {path}")

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise AutonomousPlanJsonError(str(exc)) from exc

    try:
        plan = AutonomousPlanDocument.model_validate(data)
    except ValidationError as exc:
        raise AutonomousPlanSchemaError(str(exc)) from exc

    if expected_task_id is not None and plan.task_id != expected_task_id:
        raise AutonomousPlanSchemaError(
            f"PLAN.json task_id must be {expected_task_id!r}, "
            f"got {plan.task_id!r}"
        )

    return plan


def save_autonomous_plan(
    repository_path: Path,
    plan: AutonomousPlanDocument,
) -> Path:
    """Atomically save a normalized PLAN.json document."""

    # Revalidate before writing, including cross-stage dependency constraints.
    normalized = AutonomousPlanDocument.model_validate(
        plan.model_dump(mode="json")
    )
    target = autonomous_plan_path(repository_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(
        normalized.model_dump(mode="json"),
        ensure_ascii=False,
        indent=2,
    )

    fd, tmp_path = tempfile.mkstemp(
        dir=target.parent,
        prefix=".plan-",
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(encoded)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise

    return target


def normalize_bootstrap_plan(
    plan: AutonomousPlanDocument,
) -> AutonomousPlanDocument:
    """Discard model-authored runtime state from a newly created plan.

    Claude owns decomposition fields, but cannot pre-complete stages or choose
    retry counters. The orchestrator initializes every runtime field.

    The only stage-count bound is the technical three-digit stage-ID
    namespace capacity (MAX_PLAN_STAGES), already enforced by the PLAN
    document schema. There is no separate bootstrap sizing policy: the
    model sizes the decomposition from the task's own structure.
    """

    normalized = plan.model_copy(deep=True)
    for stage in normalized.stages:
        stage.status = "pending"
        stage.attempts = 0
        stage.max_attempts = DEFAULT_MAX_STAGE_ATTEMPTS
        stage.completed_stage_number = None
        stage.last_summary = None
    return AutonomousPlanDocument.model_validate(
        normalized.model_dump(mode="json")
    )


def _plan_snapshot_path(task_directory: Path) -> Path:
    return task_directory / _PLAN_SNAPSHOT_FILENAME


def save_plan_runtime_snapshot(
    task_directory: Path,
    plan: AutonomousPlanDocument,
) -> Path:
    """Persist the orchestrator-owned pre-call plan state atomically."""

    target = _plan_snapshot_path(task_directory)
    target.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(
        plan.model_dump(mode="json"),
        ensure_ascii=False,
        indent=2,
    )
    fd, tmp_path = tempfile.mkstemp(
        dir=target.parent,
        prefix=".plan-snapshot-",
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(encoded)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
    return target


def load_plan_runtime_snapshot(
    task_directory: Path,
) -> AutonomousPlanDocument | None:
    """Load the pre-call plan snapshot, returning None when absent."""

    path = _plan_snapshot_path(task_directory)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise AutonomousPlanJsonError(
            f"invalid autonomous plan snapshot: {exc}"
        ) from exc
    try:
        return AutonomousPlanDocument.model_validate(data)
    except ValidationError as exc:
        raise AutonomousPlanSchemaError(
            f"invalid autonomous plan snapshot: {exc}"
        ) from exc


def clear_plan_runtime_snapshot(task_directory: Path) -> None:
    """Remove the pre-call plan snapshot after accepted progress."""

    try:
        _plan_snapshot_path(task_directory).unlink()
    except FileNotFoundError:
        pass


def restore_plan_runtime_snapshot(
    repository_path: Path,
    task_directory: Path,
) -> AutonomousPlanDocument | None:
    """Restore PLAN.json from the orchestrator snapshot before finalization."""

    snapshot = load_plan_runtime_snapshot(task_directory)
    if snapshot is None:
        return None
    save_autonomous_plan(repository_path, snapshot)
    return snapshot


def plan_decomposition_payload(
    plan: AutonomousPlanDocument,
) -> dict[str, object]:
    """Return the canonical model-owned decomposition of a PLAN.

    Every Controller-owned runtime field (status, attempts,
    max_attempts, completed_stage_number, last_summary) is excluded,
    so the payload — and any fingerprint derived from it — is stable
    under runtime progress and binds only the content a human can
    review and approve.
    """

    stages: list[dict[str, object]] = []
    for stage in plan.stages:
        stages.append(
            {
                "stage_id": stage.stage_id,
                "title": stage.title,
                "objective": stage.objective,
                "dependencies": list(stage.dependencies),
                "acceptance_criteria": list(
                    stage.acceptance_criteria
                ),
                "verification_commands": list(
                    stage.verification_commands
                ),
                "repair_for": list(stage.repair_for),
            }
        )

    execution_policy: dict[str, object] | None = None
    if plan.execution_policy is not None:
        execution_policy = {
            "development_max_turns": (
                plan.execution_policy.development_max_turns
            ),
            "rationale": plan.execution_policy.rationale,
        }

    return {
        "schema_version": plan.schema_version,
        "task_id": plan.task_id,
        "objective": plan.objective,
        "revision": plan.revision,
        "requirement_revision_id": plan.requirement_revision_id,
        "execution_policy": execution_policy,
        "stages": stages,
    }


def plan_content_fingerprint(
    plan: AutonomousPlanDocument,
) -> str:
    """Compute the stable content fingerprint of a PLAN decomposition.

    The fingerprint is ``sha256:<64 hex>`` over the canonical JSON
    (sorted keys, compact separators) of the model-owned decomposition
    payload, matching the digest shape used by the human-authorization
    machinery. Human approval binds to this fingerprint: runtime
    progress never changes it, while any semantic PLAN change does.
    """

    payload = plan_decomposition_payload(plan)
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return f"sha256:{hashlib.sha256(encoded).hexdigest()}"


def get_plan_stage(
    plan: AutonomousPlanDocument,
    stage_id: str,
) -> AutonomousPlanStage:
    """Return one plan stage or raise a precise schema error."""

    for stage in plan.stages:
        if stage.stage_id == stage_id:
            return stage
    raise AutonomousPlanSchemaError(f"PLAN.json has no stage {stage_id!r}")


def next_ready_plan_stage(
    plan: AutonomousPlanDocument,
) -> AutonomousPlanStage | None:
    """Select the first pending stage whose dependencies are completed."""

    completed = {
        stage.stage_id for stage in plan.stages if stage.status == "completed"
    }
    for stage in plan.stages:
        if stage.status != "pending":
            continue
        if all(dependency in completed for dependency in stage.dependencies):
            return stage
    return None


def begin_plan_stage(
    plan: AutonomousPlanDocument,
    stage_id: str,
    *,
    attempts_exhausted: bool | None = None,
) -> AutonomousPlanDocument:
    """Mark a ready pending stage in progress and increment attempts.

    The PLAN write seam for the FIRST attempt of a stage incarnation.
    ``attempts`` / ``max_attempts`` is a hard lifetime budget, so the
    increment is refused — regardless of the caller-provided
    ``attempts_exhausted`` flag — whenever the durable count already
    sits at ``max_attempts``. A persisted attempt N+1 over an exhausted
    stage can therefore never be written here.
    """

    updated = plan.model_copy(deep=True)
    stage = get_plan_stage(updated, stage_id)

    if stage.status == "in_progress":
        return updated
    if stage.status != "pending":
        raise AutonomousPlanSchemaError(
            f"cannot begin {stage_id}: status is {stage.status}"
        )
    if attempts_exhausted is None:
        attempts_exhausted = (
            stage.attempts >= stage.max_attempts
        )

    if (
        attempts_exhausted
        or stage.attempts >= stage.max_attempts
    ):
        stage.status = "blocked"
        raise AutonomousPlanSchemaError(
            f"cannot begin {stage_id}: maximum attempts reached"
        )

    completed = {
        item.stage_id for item in updated.stages if item.status == "completed"
    }
    missing = [dep for dep in stage.dependencies if dep not in completed]
    if missing:
        raise AutonomousPlanSchemaError(
            f"cannot begin {stage_id}: incomplete dependencies {missing}"
        )

    stage.status = "in_progress"
    stage.attempts += 1
    return AutonomousPlanDocument.model_validate(updated.model_dump(mode="json"))


def finish_plan_stage(
    plan: AutonomousPlanDocument,
    *,
    stage_id: str,
    stage_number: int,
    summary: str,
    verification_passed: bool,
    attempts_exhausted: bool | None = None,
) -> AutonomousPlanDocument:
    """Apply a verified stage result to the plan runtime state.

    Failed verification returns the stage to ``pending`` while attempts remain;
    otherwise it becomes ``blocked``. Successful verification marks it completed.
    """

    updated = plan.model_copy(deep=True)
    stage = get_plan_stage(updated, stage_id)

    # The bootstrap stage is not marked in_progress before PLAN.json exists.
    if stage.attempts == 0:
        stage.attempts = 1

    if attempts_exhausted is None:
        attempts_exhausted = (
            stage.attempts >= stage.max_attempts
        )

    if verification_passed:
        stage.status = "completed"
        stage.completed_stage_number = stage_number
        stage.last_summary = summary.strip()
    else:
        stage.completed_stage_number = None
        stage.last_summary = summary.strip()
        stage.status = (
            "blocked"
            if attempts_exhausted
            else "pending"
        )

    return AutonomousPlanDocument.model_validate(updated.model_dump(mode="json"))


def completed_plan_stage_count(plan: AutonomousPlanDocument) -> int:
    return sum(stage.status == "completed" for stage in plan.stages)


def all_plan_stages_completed(plan: AutonomousPlanDocument) -> bool:
    return all(stage.status == "completed" for stage in plan.stages)


def plan_stage_context(stage: AutonomousPlanStage) -> str:
    """Render a concise, authoritative stage assignment for a prompt."""

    repair_context = ""

    if stage.repair_for:
        repair_context = (
            "\nRepair coverage:\n"
            + "\n".join(
                f"- {requirement_id}"
                for requirement_id in stage.repair_for
            )
            + "\n"
            "These IDs describe intended repair coverage only. "
            "They do not claim that any Requirement is satisfied.\n"
        )

    return (
        "## Authoritative Planned Stage\n\n"
        f"Stage ID: {stage.stage_id}\n"
        f"Title: {stage.title}\n"
        f"Objective: {stage.objective}\n"
        "Acceptance criteria:\n"
        + "\n".join(f"- {item}" for item in stage.acceptance_criteria)
        + "\nVerification commands:\n"
        + "\n".join(f"- {item}" for item in stage.verification_commands)
        + repair_context
        + "\nWork only on this planned stage. Do not implement later stages.\n"
    )


def bootstrap_plan_contract(
    repository_path: Path,
    *,
    task_id: str,
) -> str:
    """Legacy bootstrap contract for archives started before planning-only
    bootstrap existed.

    New persistent tasks never receive this contract: they go through the
    planning-only bootstrap invocation plus the initial human approval gate.
    This text is retained only so an old persisted checkpoint that started
    Development before PLAN.json existed can still complete its original
    bootstrap unchanged.
    """

    target = autonomous_plan_path(repository_path)
    return (
        "## Persistent Autonomous Plan (REQUIRED)\n\n"
        "Before editing implementation files, create this file:\n"
        f"{target}\n\n"
        "The plan is the durable technical decomposition for the whole task. "
        "You choose the stages; the user must not manually split the task.\n\n"
        "Write valid JSON only, without Markdown fences or comments, using:\n"
        "{\n"
        '  "schema_version": 1,\n'
        f'  "task_id": {json.dumps(task_id)},\n'
        '  "objective": "Non-empty overall objective",\n'
        '  "revision": 1,\n'
        '  "stages": [\n'
        "    {\n"
        '      "stage_id": "stage-001",\n'
        '      "title": "Non-empty title",\n'
        '      "objective": "One bounded implementation objective",\n'
        '      "dependencies": [],\n'
        '      "acceptance_criteria": ["Concrete checkable condition"],\n'
        '      "verification_commands": ["Actual command to run"]\n'
        "    }\n"
        "  ]\n"
        "}\n\n"
        "Rules:\n"
        "1. Use ordered stages with contiguous IDs stage-001, stage-002, "
        "... for this initial decomposition. Choose as many stages as the "
        "task structure requires; there is no orchestrator sizing quota. "
        "(The persistent PLAN may only grow later through explicit "
        "human-approved revisions, never through rewriting PLAN.json "
        "yourself.)\n"
        "2. Dependencies may reference only earlier stages.\n"
        "3. Each stage must be bounded, independently implementable, and verifiable.\n"
        "4. Include integration and final verification work in the plan.\n"
        "5. Do not add runtime fields such as status or attempts; the orchestrator owns them.\n"
        "6. After writing the full plan, execute ONLY stage-001 in this session.\n"
        "7. Do not rewrite PLAN.json after bootstrap; later runtime "
        "progress is orchestrator-owned.\n"
        "\n"
        "Stage sizing guidance:\n"
        "- Assume execution may use a mid-capability coding model. Prefer more "
        "small, focused stages over fewer broad stages.\n"
        "- A stage should normally cover one coherent subsystem or one tightly "
        "coupled behavior that can be implemented, verified, and documented in "
        "one development session.\n"
        "- Split work when separate parts can be implemented and tested "
        "independently.\n"
        "- Avoid mixing research, architecture changes, domain logic, data work, "
        "and UI implementation in one stage unless they are inseparable.\n"
        "- Several acceptance criteria may remain together when they describe "
        "one coherent behavior; do not split mechanically by criterion count.\n"
        "\n"
        "Examples:\n"
        "Too large: implement weapon attachments, compatibility, ammo loading, "
        "ammo unloading, source tracking, and all related tests.\n"
        "Better: one stage for weapon slots, attachment compatibility, and "
        "atomic replacement; another stage for ammo loading, unloading, LIFO "
        "behavior, and source tracking.\n"
        "\n"
        "Too large: research external item data, design the data model, "
        "implement the backend, and build the UI.\n"
        "Better: separate stages for source research, the verified data model "
        "and loading layer, and the UI built on that data layer.\n"
        "\n"
        "Too large: refactor the application architecture while also adding a "
        "major new feature.\n"
        "Better: complete and verify the refactor first, then implement the "
        "feature on the stabilized architecture.\n"
        "\n"
        "Before saving PLAN.json, review every stage and split any stage that "
        "contains multiple independently testable subsystems or unnecessarily "
        "mixes different kinds of work.\n"
    )
