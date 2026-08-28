"""Strict persistence contract for autonomous PLAN revision requests."""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from long_agent_orchestrator.autonomous_plan import (
    DEFAULT_MAX_STAGE_ATTEMPTS,
    MAX_PLAN_STAGES,
    AutonomousPlanDocument,
    AutonomousPlanStage,
)
from long_agent_orchestrator.verification import (
    preflight_verification_commands,
)

SCHEMA_VERSION = 1

_AGENT_DIR = Path("docs") / "agent"
_PLAN_REVISION_REQUEST_FILENAME = "PLAN_REVISION_REQUEST.json"

PlanRevisionChangeType = Literal[
    "objective",
    "acceptance_criteria",
    "verification_commands",
    "stage_structure",
    "dependencies",
    "task_conflict",
]

# Controller-owned provenance for a PLAN revision request. Only requests
# published by the explicit HUMAN_REQUIRED(development_blocked) revision
# workflow may re-enter that macro state when the human rejects or requests
# revision of the proposal; ordinary development-stage requests keep their
# existing resolution semantics.
PlanRevisionRequestOrigin = Literal[
    "development_stage",
    "human_required_development_blocked",
]


class PlanRevisionRequestError(ValueError):
    """Base error for PLAN revision request loading and validation."""


class PlanRevisionRequestJsonError(PlanRevisionRequestError):
    """PLAN_REVISION_REQUEST.json is not valid JSON."""


class PlanRevisionRequestSchemaError(PlanRevisionRequestError):
    """PLAN_REVISION_REQUEST.json does not satisfy the strict schema."""


class PlanRevisionRequest(BaseModel):
    """A model-proposed, unapplied revision to the persistent PLAN."""

    model_config = ConfigDict(extra="forbid")

    schema_version: int = SCHEMA_VERSION
    request_id: str = Field(min_length=1)
    task_id: str = Field(min_length=1)
    base_revision: int = Field(ge=1)
    requested_by_stage_id: str = Field(pattern=r"^stage-[0-9]{3}$")
    created_at: datetime
    summary: str = Field(min_length=1)
    rationale: str = Field(min_length=1)
    change_types: list[PlanRevisionChangeType] = Field(min_length=1)
    proposed_plan: AutonomousPlanDocument
    # Provenance defaults to the ordinary development-stage flow so that
    # requests persisted before this field existed keep loading unchanged.
    origin: PlanRevisionRequestOrigin = "development_stage"

    @model_validator(mode="after")
    def _validate_request(self) -> PlanRevisionRequest:
        if self.schema_version != SCHEMA_VERSION:
            raise ValueError(
                f"schema_version must be {SCHEMA_VERSION}, "
                f"got {self.schema_version}"
            )

        if self.created_at.utcoffset() is None:
            raise ValueError("created_at must include timezone information")

        if len(self.change_types) != len(set(self.change_types)):
            raise ValueError("change_types must not contain duplicates")

        if self.proposed_plan.task_id != self.task_id:
            raise ValueError(
                "proposed_plan.task_id must match request task_id"
            )

        expected_revision = self.base_revision + 1
        if self.proposed_plan.revision != expected_revision:
            raise ValueError(
                "proposed_plan.revision must equal base_revision + 1: "
                f"expected {expected_revision}, "
                f"got {self.proposed_plan.revision}"
            )

        return self


def plan_revision_request_path(repository_path: Path) -> Path:
    """Return the repository path for PLAN_REVISION_REQUEST.json."""

    return repository_path / _AGENT_DIR / _PLAN_REVISION_REQUEST_FILENAME


def save_plan_revision_request(
    repository_path: Path,
    request: PlanRevisionRequest,
) -> Path:
    """Atomically persist a validated PLAN revision request."""

    validated = PlanRevisionRequest.model_validate(
        request.model_dump(mode="json")
    )
    target = plan_revision_request_path(repository_path)
    target.parent.mkdir(parents=True, exist_ok=True)

    encoded = json.dumps(
        validated.model_dump(mode="json"),
        ensure_ascii=False,
        indent=2,
    )

    fd, temporary_path = tempfile.mkstemp(
        dir=target.parent,
        prefix=".plan-revision-request-",
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(encoded)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, target)
    except BaseException:
        try:
            os.unlink(temporary_path)
        except OSError:
            pass
        raise

    return target


def load_plan_revision_request(
    repository_path: Path,
) -> PlanRevisionRequest | None:
    """Load and strictly validate a PLAN revision request."""

    path = plan_revision_request_path(repository_path)
    if not path.is_file():
        return None

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise PlanRevisionRequestJsonError(
            f"invalid PLAN_REVISION_REQUEST.json: {exc}"
        ) from exc

    try:
        return PlanRevisionRequest.model_validate(payload)
    except ValidationError as exc:
        raise PlanRevisionRequestSchemaError(
            f"invalid PLAN_REVISION_REQUEST.json schema: {exc}"
        ) from exc


def clear_plan_revision_request(repository_path: Path) -> None:
    """Remove PLAN_REVISION_REQUEST.json when present."""

    try:
        plan_revision_request_path(repository_path).unlink()
    except FileNotFoundError:
        pass



class CurrentStagePlanRevisionSlice(BaseModel):
    """One bounded semantic continuation slice of an exhausted PLAN stage.

    A slice carries semantic fields only. The Controller assigns every
    mechanical identity (stage ID, dependencies), preserves repair coverage
    mechanically, and initializes all runtime counters.
    """

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1)
    objective: str = Field(min_length=1)
    acceptance_criteria: list[str] = Field(min_length=1)
    verification_commands: list[str] = Field(min_length=1)


# Bounded multi-slice decomposition: one exhausted stage may be replaced by
# at most MAX_STAGE_REVISION_SLICES semantic slices in a single explicit
# HUMAN_REQUIRED(development_blocked) revision proposal. Slice 1 is the
# candidate's own replacement semantics; continuation slices are appended
# after it.
MAX_STAGE_REVISION_SLICES = 8


class CurrentStagePlanRevisionCandidate(BaseModel):
    """Human-triggered candidate semantics for one exhausted PLAN stage.

    The candidate contains semantic fields only. It cannot author stage IDs,
    dependencies, repair coverage, runtime counters, request IDs, timestamps,
    or PLAN revision numbers.

    The top-level semantic fields are slice 1: they replace the exhausted
    stage. ``continuation_slices`` optionally decomposes the remaining work
    into further bounded slices (2..MAX_STAGE_REVISION_SLICES) that the
    Controller inserts as new contiguous continuation stages directly after
    the exhausted stage; any untouched suffix stages are mechanically
    renumbered after them. A candidate without continuation slices keeps the
    historical one-stage shape.
    """

    model_config = ConfigDict(extra="forbid")

    summary: str = Field(min_length=1)
    rationale: str = Field(min_length=1)
    title: str = Field(min_length=1)
    objective: str = Field(min_length=1)
    acceptance_criteria: list[str] = Field(min_length=1)
    verification_commands: list[str] = Field(min_length=1)
    continuation_slices: list[CurrentStagePlanRevisionSlice] = Field(
        default_factory=list,
        max_length=MAX_STAGE_REVISION_SLICES - 1,
    )


def current_stage_plan_revision_candidate_json_schema() -> dict[str, object]:
    """Return the provider-facing schema for a bounded stage revision."""

    return CurrentStagePlanRevisionCandidate.model_json_schema()


def _reset_proposed_stage_runtime(
    stage: AutonomousPlanStage,
) -> None:
    """Erase Controller-owned runtime state from a proposal stage."""

    stage.status = "pending"
    stage.attempts = 0
    stage.max_attempts = DEFAULT_MAX_STAGE_ATTEMPTS
    stage.completed_stage_number = None
    stage.last_summary = None


_STAGE_NUMBER_PATTERN = re.compile(
    r"stage-([0-9]{3})"
)


def _stage_number(stage_id: str) -> int | None:
    """Return the 1-based position encoded in a contiguous stage ID."""

    match = _STAGE_NUMBER_PATTERN.fullmatch(stage_id)

    if match is None:
        return None

    return int(match.group(1))


def non_final_suffix_renumber_error(
    current_plan: AutonomousPlanDocument,
    requested_by_stage_id: str,
) -> str | None:
    """Return why the suffix after a stage cannot be safely renumbered.

    A suffix is safe to renumber only when every following stage is provably
    pristine unstarted work: ``pending``, zero attempts, no completion
    history and no runtime summary. Anything else means the stage carries
    runtime or historical evidence that renumbering would silently rewrite,
    so the revision must fail closed. ``None`` means the suffix (or the
    absence of one) is mechanically safe.
    """

    seen_requested_stage = False

    for stage in current_plan.stages:
        if not seen_requested_stage:
            if stage.stage_id == requested_by_stage_id:
                seen_requested_stage = True
            continue

        if stage.status != "pending":
            return (
                f"{stage.stage_id} is {stage.status!r} instead of "
                "pristine pending work"
            )

        if stage.attempts != 0:
            return (
                f"{stage.stage_id} has attempts={stage.attempts} "
                "instead of never having started"
            )

        if stage.completed_stage_number is not None:
            return (
                f"{stage.stage_id} carries completed_stage_number="
                f"{stage.completed_stage_number} runtime history"
            )

        if stage.last_summary is not None:
            return (
                f"{stage.stage_id} carries last_summary runtime history"
            )

    return None


def _shift_stage_id(
    stage_id: str,
    inserted_count: int,
) -> str | None:
    """Translate one suffix stage ID across the insertion."""

    number = _stage_number(stage_id)

    if number is None:
        return None

    return f"stage-{number + inserted_count:03d}"


def _translate_shifted_dependency(
    dependency: str,
    *,
    exhausted_number: int,
    inserted_count: int,
) -> str | None:
    """Mechanically translate one suffix dependency across the insertion.

    Dependencies on stages before the exhausted stage are unchanged.
    A dependency on the exhausted stage itself is redirected to the final
    inserted slice: the old successor must wait for the entire
    decomposition, not only slice 1. Dependencies on suffix stages shift
    with them. ``None`` means the reference cannot be translated
    unambiguously.
    """

    number = _stage_number(dependency)

    if number is None:
        return None

    if number < exhausted_number:
        return dependency

    if number == exhausted_number:
        return f"stage-{exhausted_number + inserted_count:03d}"

    return f"stage-{number + inserted_count:03d}"


def _insert_continuation_stages(
    *,
    current_plan: AutonomousPlanDocument,
    proposed_plan: AutonomousPlanDocument,
    requested_by_stage_id: str,
    continuation_slices: list[CurrentStagePlanRevisionSlice],
) -> None:
    """Insert Controller-owned continuation stages for later slices.

    Slice 1 (the replacement) keeps the exhausted stage's ID, dependencies
    and repair coverage. Continuation slices are inserted directly after it
    with contiguous IDs and mechanically chained dependencies: each slice
    waits for the previous slice.

    When the exhausted stage is not the final PLAN stage, every following
    stage must be provably pristine pending work (fail closed otherwise).
    The untouched suffix is then renumbered after the inserted slices with
    mechanically translated IDs and dependencies, preserving its semantic
    fields exactly. Repair coverage metadata is copied mechanically from
    the exhausted stage; the model never authors it.
    """

    stage_index = next(
        index
        for index, stage in enumerate(
            proposed_plan.stages
        )
        if stage.stage_id == requested_by_stage_id
    )

    current_suffix = current_plan.stages[stage_index + 1:]

    if current_suffix:
        renumber_error = non_final_suffix_renumber_error(
            current_plan,
            requested_by_stage_id,
        )

        if renumber_error is not None:
            raise PlanRevisionRequestError(
                "multi-slice stage revision is only supported when the "
                "exhausted stage is the final PLAN stage or every "
                f"following stage is pristine pending work: {renumber_error}"
            )

    inserted_count = len(continuation_slices)

    if (
        len(proposed_plan.stages) + inserted_count
        > MAX_PLAN_STAGES
    ):
        raise PlanRevisionRequestError(
            "multi-slice stage revision would exceed the lifetime PLAN "
            f"capacity of {MAX_PLAN_STAGES} stages"
        )

    exhausted_stage = proposed_plan.stages[stage_index]
    exhausted_number = stage_index + 1

    rebuilt_stages: list[AutonomousPlanStage] = (
        proposed_plan.stages[: stage_index + 1]
    )

    previous_stage_id = requested_by_stage_id
    next_stage_number = exhausted_number

    for slice_model in continuation_slices:
        next_stage_number += 1
        new_stage_id = f"stage-{next_stage_number:03d}"

        rebuilt_stages.append(
            AutonomousPlanStage(
                stage_id=new_stage_id,
                title=slice_model.title,
                objective=slice_model.objective,
                dependencies=[previous_stage_id],
                acceptance_criteria=list(
                    slice_model.acceptance_criteria
                ),
                verification_commands=list(
                    slice_model.verification_commands
                ),
                repair_for=list(
                    exhausted_stage.repair_for
                ),
            )
        )

        previous_stage_id = new_stage_id

    for suffix_stage in current_suffix:
        shifted_stage_id = _shift_stage_id(
            suffix_stage.stage_id,
            inserted_count,
        )

        if shifted_stage_id is None:
            raise PlanRevisionRequestError(
                "cannot mechanically renumber suffix stage "
                f"{suffix_stage.stage_id!r}: unrecognized stage ID"
            )

        translated_dependencies: list[str] = []

        for dependency in suffix_stage.dependencies:
            translated = _translate_shifted_dependency(
                dependency,
                exhausted_number=exhausted_number,
                inserted_count=inserted_count,
            )

            if translated is None:
                raise PlanRevisionRequestError(
                    "cannot mechanically translate dependency "
                    f"{dependency!r} of suffix stage "
                    f"{suffix_stage.stage_id}: the dependency topology "
                    "has no unambiguous renumbering"
                )

            translated_dependencies.append(translated)

        # The suffix stage is copied from the authoritative current PLAN so
        # every field (semantics, repair coverage, attempt policy) is
        # preserved exactly; only the Controller-owned ID and dependency
        # fields are rewritten.
        shifted_stage = suffix_stage.model_copy(deep=True)
        shifted_stage.stage_id = shifted_stage_id
        shifted_stage.dependencies = translated_dependencies

        rebuilt_stages.append(shifted_stage)

    proposed_plan.stages = rebuilt_stages


def build_current_stage_plan_revision_request(
    *,
    current_plan: AutonomousPlanDocument,
    requested_by_stage_id: str,
    candidate: CurrentStagePlanRevisionCandidate,
    request_id: str,
    created_at: datetime,
) -> PlanRevisionRequest:
    """Build one Controller-owned PLAN revision request.

    The model/human candidate may only redefine the current stage's bounded
    semantic work, optionally decomposed into bounded continuation slices.
    Controller-owned PLAN runtime state is removed from the proposed document
    before screening; stage IDs and dependencies of continuation stages are
    assigned mechanically by this builder, and any pristine pending suffix
    after the exhausted stage is mechanically renumbered after the inserted
    slices. If approved later, ``merge_approved_plan`` restores runtime state
    for semantically unchanged stages and resets changed/new stages as new
    logical definitions.
    """

    normalized_request_id = request_id.strip()
    if not normalized_request_id:
        raise PlanRevisionRequestError(
            "request_id must not be blank"
        )

    current_stage = next(
        (
            stage
            for stage in current_plan.stages
            if stage.stage_id == requested_by_stage_id
        ),
        None,
    )

    if current_stage is None:
        raise PlanRevisionRequestError(
            "requested_by_stage_id does not exist in the current PLAN: "
            f"{requested_by_stage_id}"
        )

    proposed_plan = current_plan.model_copy(
        deep=True
    )
    proposed_plan.revision = (
        current_plan.revision + 1
    )

    # PLAN revision proposals contain semantics only. Runtime ownership stays
    # with the Controller and is reconstructed by merge_approved_plan after
    # explicit human approval.
    for stage in proposed_plan.stages:
        _reset_proposed_stage_runtime(stage)

    proposed_stage = next(
        stage
        for stage in proposed_plan.stages
        if stage.stage_id == requested_by_stage_id
    )

    proposed_stage.title = candidate.title
    proposed_stage.objective = (
        candidate.objective
    )
    proposed_stage.acceptance_criteria = list(
        candidate.acceptance_criteria
    )
    proposed_stage.verification_commands = list(
        candidate.verification_commands
    )

    if candidate.continuation_slices:
        _insert_continuation_stages(
            current_plan=current_plan,
            proposed_plan=proposed_plan,
            requested_by_stage_id=(
                requested_by_stage_id
            ),
            continuation_slices=(
                candidate.continuation_slices
            ),
        )

    change_types: list[
        PlanRevisionChangeType
    ] = []

    def _declare_change(
        change_type: PlanRevisionChangeType,
    ) -> None:
        if change_type not in change_types:
            change_types.append(change_type)

    if candidate.continuation_slices:
        # New contiguous stage IDs always constitute structural change, and
        # screening detects exactly that shape.
        _declare_change("stage_structure")

    if (
        current_stage.title
        != proposed_stage.title
        or current_stage.objective
        != proposed_stage.objective
    ):
        _declare_change("stage_structure")

    if (
        current_stage.acceptance_criteria
        != proposed_stage.acceptance_criteria
    ):
        _declare_change("acceptance_criteria")

    if (
        current_stage.verification_commands
        != proposed_stage.verification_commands
    ):
        _declare_change("verification_commands")

    if not change_types:
        raise PlanRevisionRequestError(
            "current-stage revision contains no substantive semantic change"
        )

    return PlanRevisionRequest(
        request_id=normalized_request_id,
        task_id=current_plan.task_id,
        base_revision=current_plan.revision,
        requested_by_stage_id=(
            requested_by_stage_id
        ),
        created_at=created_at,
        summary=candidate.summary.strip(),
        rationale=candidate.rationale.strip(),
        change_types=change_types,
        proposed_plan=proposed_plan,
        origin=(
            "human_required_development_blocked"
        ),
    )


PlanRevisionScreeningDecision = Literal["human_review", "rejected"]


class PlanRevisionScreeningResult(BaseModel):
    """Result of orchestrator pre-screening before human review."""

    model_config = ConfigDict(extra="forbid")

    decision: PlanRevisionScreeningDecision
    detected_change_types: list[PlanRevisionChangeType]
    reasons: list[str] = Field(min_length=1)


def _stage_semantic_map(
    plan: AutonomousPlanDocument,
) -> dict[str, AutonomousPlanStage]:
    return {stage.stage_id: stage for stage in plan.stages}


def _has_model_owned_runtime_fields(
    plan: AutonomousPlanDocument,
) -> bool:
    return any(
        stage.status != "pending"
        or stage.attempts != 0
        or stage.completed_stage_number is not None
        or stage.last_summary is not None
        for stage in plan.stages
    )


def _unchanged_stage_semantics(
    current: AutonomousPlanStage,
    proposed: AutonomousPlanStage,
) -> bool:
    return (
        current.title == proposed.title
        and current.objective == proposed.objective
        and current.dependencies == proposed.dependencies
        and current.repair_for == proposed.repair_for
        and current.acceptance_criteria == proposed.acceptance_criteria
        and current.verification_commands == proposed.verification_commands
    )


def _decomposition_change_types(
    current_plan: AutonomousPlanDocument,
    proposed_plan: AutonomousPlanDocument,
    requested_by_stage_id: str | None,
) -> set[PlanRevisionChangeType] | None:
    """Detect changes through the Controller decomposition shape.

    A bounded decomposition of the requested stage replaces that stage's
    semantics, inserts new stages directly after it and shifts the untouched
    suffix mechanically. Comparing the suffix through that ID/dependency
    mapping keeps the plain per-ID diff meaningful when inserted stages
    occupy the IDs of shifted originals. Any request that does not verify
    the shape exactly falls back to the plain per-ID diff, so this
    recognition can only ever accept the one shape the Controller builder
    produces — it never masks unrelated semantic edits.
    """

    if requested_by_stage_id is None:
        return None

    stage_index = next(
        (
            index
            for index, stage in enumerate(current_plan.stages)
            if stage.stage_id == requested_by_stage_id
        ),
        None,
    )

    if stage_index is None:
        return None

    inserted_count = (
        len(proposed_plan.stages) - len(current_plan.stages)
    )

    if inserted_count not in range(
        1,
        MAX_STAGE_REVISION_SLICES,
    ):
        return None

    for (
        current_stage,
        proposed_stage,
    ) in zip(
        current_plan.stages[:stage_index],
        proposed_plan.stages[:stage_index],
        strict=True,
    ):
        if (
            proposed_stage.stage_id != current_stage.stage_id
            or not _unchanged_stage_semantics(
                current_stage,
                proposed_stage,
            )
        ):
            return None

    replacement_stage = proposed_plan.stages[stage_index]

    if replacement_stage.stage_id != requested_by_stage_id:
        return None

    proposed_suffix = proposed_plan.stages[
        stage_index + 1 + inserted_count:
    ]

    for (
        current_stage,
        proposed_stage,
    ) in zip(
        current_plan.stages[stage_index + 1:],
        proposed_suffix,
        strict=True,
    ):
        shifted_stage_id = _shift_stage_id(
            current_stage.stage_id,
            inserted_count,
        )

        if (
            shifted_stage_id is None
            or proposed_stage.stage_id != shifted_stage_id
            or proposed_stage.title != current_stage.title
            or proposed_stage.objective != current_stage.objective
            or proposed_stage.repair_for != current_stage.repair_for
            or (
                proposed_stage.acceptance_criteria
                != current_stage.acceptance_criteria
            )
            or (
                proposed_stage.verification_commands
                != current_stage.verification_commands
            )
        ):
            return None

        expected_dependencies: list[str] = []

        for dependency in current_stage.dependencies:
            translated = _translate_shifted_dependency(
                dependency,
                exhausted_number=stage_index + 1,
                inserted_count=inserted_count,
            )

            if translated is None:
                return None

            expected_dependencies.append(translated)

        if proposed_stage.dependencies != expected_dependencies:
            return None

    # The shape is proven: inserted stages are new definitions covered by
    # stage_structure, the suffix is a mechanical translation, and only the
    # replaced stage carries a semantic delta.
    detected: set[PlanRevisionChangeType] = {"stage_structure"}

    if current_plan.objective != proposed_plan.objective:
        detected.add("objective")

    exhausted_stage = current_plan.stages[stage_index]

    if (
        exhausted_stage.acceptance_criteria
        != replacement_stage.acceptance_criteria
    ):
        detected.add("acceptance_criteria")

    if (
        exhausted_stage.verification_commands
        != replacement_stage.verification_commands
    ):
        detected.add("verification_commands")

    if (
        exhausted_stage.dependencies
        != replacement_stage.dependencies
    ):
        detected.add("dependencies")

    if (
        exhausted_stage.repair_for
        != replacement_stage.repair_for
    ):
        detected.add("stage_structure")

    return detected


def _detect_plan_change_types(
    current_plan: AutonomousPlanDocument,
    proposed_plan: AutonomousPlanDocument,
    *,
    requested_by_stage_id: str | None = None,
) -> set[PlanRevisionChangeType]:
    decomposition = _decomposition_change_types(
        current_plan,
        proposed_plan,
        requested_by_stage_id,
    )

    if decomposition is not None:
        return decomposition

    detected: set[PlanRevisionChangeType] = set()

    if current_plan.objective != proposed_plan.objective:
        detected.add("objective")

    current_ids = [stage.stage_id for stage in current_plan.stages]
    proposed_ids = [stage.stage_id for stage in proposed_plan.stages]

    if current_ids != proposed_ids:
        detected.add("stage_structure")

    current_stages = _stage_semantic_map(current_plan)
    proposed_stages = _stage_semantic_map(proposed_plan)

    for stage_id in current_stages.keys() & proposed_stages.keys():
        current = current_stages[stage_id]
        proposed = proposed_stages[stage_id]

        if (
            current.title != proposed.title
            or current.objective != proposed.objective
        ):
            detected.add("stage_structure")

        if current.acceptance_criteria != proposed.acceptance_criteria:
            detected.add("acceptance_criteria")

        if current.verification_commands != proposed.verification_commands:
            detected.add("verification_commands")

        if current.dependencies != proposed.dependencies:
            detected.add("dependencies")

        if current.repair_for != proposed.repair_for:
            detected.add("stage_structure")

    return detected


def screen_plan_revision_request(
    current_plan: AutonomousPlanDocument,
    request: PlanRevisionRequest,
    *,
    repository_path: Path | None = None,
) -> PlanRevisionScreeningResult:
    """Pre-screen a model request without applying or approving it.

    When ``repository_path`` is provided, every proposed stage's
    ``verification_commands`` must also pass the canonical no-execution
    preflight (the single command-policy authority in
    ``verification.py``); a failing definition is a rejection, never a
    silent admission.
    """

    rejection_reasons: list[str] = []

    if request.task_id != current_plan.task_id:
        rejection_reasons.append(
            "request task_id does not match the current PLAN"
        )

    if request.base_revision != current_plan.revision:
        rejection_reasons.append(
            "request base_revision does not match the current PLAN revision"
        )

    current_stage_ids = {
        stage.stage_id for stage in current_plan.stages
    }
    if request.requested_by_stage_id not in current_stage_ids:
        rejection_reasons.append(
            "requested_by_stage_id does not exist in the current PLAN"
        )

    if _has_model_owned_runtime_fields(request.proposed_plan):
        rejection_reasons.append(
            "proposed_plan must not set orchestrator-owned runtime fields"
        )

    if repository_path is not None:
        for stage in request.proposed_plan.stages:
            preflight_failure = preflight_verification_commands(
                stage_id=stage.stage_id,
                commands=stage.verification_commands,
                repository_path=repository_path,
            )
            if preflight_failure is not None:
                rejection_reasons.append(
                    f"{stage.stage_id} proposed verification commands "
                    f"fail canonical preflight "
                    f"({preflight_failure.category}): "
                    f"{preflight_failure.reason}"
                )

    detected = _detect_plan_change_types(
        current_plan,
        request.proposed_plan,
        requested_by_stage_id=request.requested_by_stage_id,
    )

    declared = set(request.change_types)
    declared_semantic = declared - {"task_conflict"}

    if declared_semantic != detected:
        rejection_reasons.append(
            "declared change_types do not match the proposed PLAN changes"
        )

    if not detected and "task_conflict" not in declared:
        rejection_reasons.append(
            "revision request contains no substantive semantic change"
        )

    if rejection_reasons:
        return PlanRevisionScreeningResult(
            decision="rejected",
            detected_change_types=sorted(detected),
            reasons=rejection_reasons,
        )

    reasons = [
        "request changes human-controlled PLAN semantics"
    ]
    if "task_conflict" in declared:
        reasons.append(
            "request declares a conflict with the authoritative TASK"
        )

    return PlanRevisionScreeningResult(
        decision="human_review",
        detected_change_types=sorted(detected),
        reasons=reasons,
    )
