"""Bounded human-approved repair of invalid verification definitions.

``autonomous-revise-verification`` closes the motivating reachability
gap of the recovery-reachability plan (R1): a persisted PLAN whose
``verification_commands`` fail the canonical command-policy preflight
escalates as ``verification_infrastructure_unresolved``, and neither
Operator Intervention nor the exhausted-stage-only PLAN revision can
repair the authoritative definition.

The transaction is two-phase and Controller-owned:

1. **Propose** — validate eligibility and durable definition-failure
   evidence, preflight the candidate commands with the single
   command-policy authority, and persist one immutable proposal bound
   to task / stage / base revision / evidence. Nothing authoritative
   changes.
2. **Approve** — an explicit human approval re-validates every gate,
   builds the bounded resulting PLAN (only the bound stage's
   ``verification_commands`` change; revision increments; every other
   field including all runtime history is preserved byte-exactly),
   persists one immutable apply record, clears only the obsolete
   definition-failure boundary, and resumes at verification — never
   Development.

Models may propose nothing here: the human supplies the candidate
commands and their explicit justification; the Controller validates
mechanically and fails closed on any ambiguity.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

from long_agent_orchestrator.audit_runtime import (
    stamp_plan_requirement_provenance,
)
from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanError,
    AutonomousPlanStage,
    clear_plan_runtime_snapshot,
    completed_plan_stage_count,
    load_autonomous_plan,
    save_autonomous_plan,
    save_plan_runtime_snapshot,
)
from long_agent_orchestrator.autonomous_plan_runtime import (
    apply_plan_progress,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    save_autonomous_state,
)
from long_agent_orchestrator.operator_intervention_recovery import (
    restore_human_required_source_state,
)
from long_agent_orchestrator.stage_result import (
    StageResultDocument,
    StageResultJsonError,
    StageResultSchemaError,
    load_stage_result,
)
from long_agent_orchestrator.stage_runner import (
    STAGE_COMPLETE_RESULT,
    TASK_COMPLETE_RESULT,
)
from long_agent_orchestrator.verification import (
    VerificationRunResult,
    load_verification_preflight_failure,
    load_verification_result,
    preflight_verification_commands,
    run_verification_commands,
    save_verification_result,
    verification_preflight_failure_path,
)
from long_agent_orchestrator.verification_definition_admission import (
    clear_verification_definition_failure,
    load_verification_definition_failure,
)
from long_agent_orchestrator.verification_recovery import (
    VerificationRecoveryError,
    load_verification_recovery_episode,
)

SCHEMA_VERSION = 1

_PROPOSAL_DIRECTORY = "verification-revision-proposals"
_HISTORY_DIRECTORY = "verification-revision-history"

_PROPOSAL_ID_PREFIX = "VREV-"

MAX_JUSTIFICATION_LENGTH = 2000

VerificationRevisionEvidenceSource = Literal[
    "plan_admission",
    "stage_execution",
    "verification_recovery",
]

VerificationRevisionResumeMode = Literal[
    "verification",
    "development_continuation",
]

VerificationRevisionPhase = Literal[
    "prepared",
    "plan_applied",
    "boundary_cleared",
    "verification_started",
    "result_persisted",
    "progress_applied",
    "converged",
]


class VerificationRevisionError(ValueError):
    """Base error for the bounded verification-revision transaction."""


class VerificationRevisionEligibilityError(
    VerificationRevisionError
):
    """The durable state does not admit the repair."""


class VerificationRevisionEvidenceError(
    VerificationRevisionError
):
    """No durable definition-failure evidence backs the repair."""


class VerificationRevisionProposalError(
    VerificationRevisionError
):
    """A proposal is structurally invalid or conflicts."""


class VerificationRevisionApplyError(VerificationRevisionError):
    """Applying an approved proposal failed closed."""


class VerificationRevisionProposal(BaseModel):
    """Immutable human-supplied candidate for one stage's definition."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: int = SCHEMA_VERSION
    proposal_id: str = Field(
        min_length=1,
        pattern=r"^VREV-[0-9a-f]{64}$",
    )
    task_id: str = Field(min_length=1)
    base_revision: int = Field(ge=1)
    stage_id: str = Field(
        min_length=1,
        pattern=r"^stage-[0-9]{3}$",
    )
    current_commands: tuple[str, ...] = Field(min_length=1)
    proposed_commands: tuple[str, ...] = Field(min_length=1)
    justification: str = Field(
        min_length=1,
        max_length=MAX_JUSTIFICATION_LENGTH,
    )
    evidence_source: VerificationRevisionEvidenceSource
    evidence_reference: str = Field(min_length=1)
    created_at: str = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_change(self) -> VerificationRevisionProposal:
        if (
            self.schema_version != SCHEMA_VERSION
        ):  # pragma: no cover - pydantic default
            raise ValueError("schema_version must be 1")
        if (
            self.current_commands
            == self.proposed_commands
        ):
            raise ValueError(
                "proposed verification commands must differ from "
                "the current definition"
            )
        if not self.justification.strip():
            raise ValueError(
                "justification must be explicit and non-blank"
            )
        return self


class VerificationRevisionApplyRecord(BaseModel):
    """Immutable record of one explicit human approval."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: int = SCHEMA_VERSION
    proposal_id: str = Field(
        min_length=1,
        pattern=r"^VREV-[0-9a-f]{64}$",
    )
    task_id: str = Field(min_length=1)
    decision: Literal["approve"] = "approve"
    base_revision: int = Field(ge=1)
    resulting_revision: int = Field(ge=2)
    stage_id: str = Field(
        min_length=1,
        pattern=r"^stage-[0-9]{3}$",
    )
    resume_mode: VerificationRevisionResumeMode
    applied_at: str = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_revision_step(
        self,
    ) -> VerificationRevisionApplyRecord:
        if (
            self.resulting_revision
            != self.base_revision + 1
        ):
            raise ValueError(
                "resulting_revision must equal base_revision + 1"
            )
        return self


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def build_verification_revision_proposal_id(
    *,
    task_id: str,
    base_revision: int,
    stage_id: str,
    proposed_commands: tuple[str, ...],
    justification: str,
) -> str:
    """Deterministic content-addressed proposal identity."""

    payload = json.dumps(
        {
            "task_id": task_id,
            "base_revision": base_revision,
            "stage_id": stage_id,
            "proposed_commands": list(proposed_commands),
            "justification": justification,
        },
        ensure_ascii=False,
        sort_keys=True,
    ).encode("utf-8")
    digest = hashlib.sha256(payload).hexdigest()
    return f"{_PROPOSAL_ID_PREFIX}{digest}"


def _proposal_path(
    task_directory: Path,
    proposal_id: str,
) -> Path:
    return (
        task_directory
        / _PROPOSAL_DIRECTORY
        / f"{proposal_id}.json"
    )


def _apply_record_path(
    task_directory: Path,
    proposal_id: str,
) -> Path:
    return (
        task_directory
        / _HISTORY_DIRECTORY
        / f"{proposal_id}.json"
    )


def _save_immutable(
    target: Path,
    payload: dict[str, object],
) -> None:
    """Write-once atomic persistence with conflict detection."""

    if target.exists():
        existing = json.loads(
            target.read_text(encoding="utf-8")
        )
        if existing == payload:
            return
        raise VerificationRevisionProposalError(
            f"immutable record conflict: {target}"
        )

    target.parent.mkdir(parents=True, exist_ok=True)
    encoded = (
        json.dumps(
            payload,
            ensure_ascii=False,
            indent=2,
        )
        + "\n"
    )

    fd, temporary = tempfile.mkstemp(
        dir=target.parent,
        prefix=f".{target.stem}.",
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def save_verification_revision_proposal(
    task_directory: Path,
    proposal: VerificationRevisionProposal,
) -> Path:
    """Persist one immutable proposal (identical replay is a no-op)."""

    target = _proposal_path(
        task_directory,
        proposal.proposal_id,
    )
    _save_immutable(
        target,
        proposal.model_dump(mode="json"),
    )
    return target


def load_verification_revision_proposal(
    task_directory: Path,
    proposal_id: str,
) -> VerificationRevisionProposal | None:
    """Load one proposal; ``None`` when it does not exist."""

    target = _proposal_path(task_directory, proposal_id)
    if not target.is_file():
        return None
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise VerificationRevisionProposalError(
            f"invalid proposal JSON: {exc}"
        ) from exc
    try:
        return VerificationRevisionProposal.model_validate(
            raw
        )
    except ValidationError as exc:
        raise VerificationRevisionProposalError(
            f"invalid proposal schema: {exc}"
        ) from exc


def save_verification_revision_apply_record(
    task_directory: Path,
    record: VerificationRevisionApplyRecord,
) -> Path:
    """Persist one immutable apply record (write-once)."""

    target = _apply_record_path(
        task_directory,
        record.proposal_id,
    )
    _save_immutable(
        target,
        record.model_dump(mode="json"),
    )
    return target


def load_verification_revision_apply_record(
    task_directory: Path,
    proposal_id: str,
) -> VerificationRevisionApplyRecord | None:
    """Load one apply record; ``None`` when it does not exist."""

    target = _apply_record_path(task_directory, proposal_id)
    if not target.is_file():
        return None
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise VerificationRevisionApplyError(
            f"invalid apply record JSON: {exc}"
        ) from exc
    try:
        return VerificationRevisionApplyRecord.model_validate(
            raw
        )
    except ValidationError as exc:
        raise VerificationRevisionApplyError(
            f"invalid apply record schema: {exc}"
        ) from exc


class DefinitionFailureEvidence(BaseModel):
    """Durable evidence that the bound definition failed."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source: VerificationRevisionEvidenceSource
    reference: str
    stage_id: str
    plan_revision: int


def derive_definition_failure_evidence(
    *,
    state: AutonomousState,
    task_directory: Path,
    plan: AutonomousPlanDocument,
    stage: AutonomousPlanStage,
) -> DefinitionFailureEvidence | None:
    """Derive definition-failure evidence from durable artifacts only.

    Accepted sources, all bound to the current task / revision / stage:

    - the admission record written by the R1 admission gates
      (``plan_admission``);
    - the execution-time preflight failure record for this stage whose
      failing command is part of the current definition
      (``stage_execution``);
    - a terminal ``unrepairable`` verification-recovery episode for the
      current PLAN attempt (``verification_recovery``).

    ``None`` means no durable evidence backs a repair; ambiguity always
    fails closed at the caller.
    """

    admission = load_verification_definition_failure(
        task_directory
    )
    if (
        admission is not None
        and admission.task_id == state.task_id
        and admission.plan_revision == plan.revision
        and admission.stage_id == stage.stage_id
    ):
        return DefinitionFailureEvidence(
            source="plan_admission",
            reference="verification-definition-failure.json",
            stage_id=stage.stage_id,
            plan_revision=plan.revision,
        )

    preflight_failure = load_verification_preflight_failure(
        task_directory
    )
    if (
        preflight_failure is not None
        and preflight_failure.stage_id == stage.stage_id
        and (
            preflight_failure.command is None
            or preflight_failure.command
            in stage.verification_commands
        )
    ):
        return DefinitionFailureEvidence(
            source="stage_execution",
            reference="verification-preflight-failure.json",
            stage_id=stage.stage_id,
            plan_revision=plan.revision,
        )

    if (
        state.verification_recovery_required
        and state.verification_recovery_episode_id
        is not None
    ):
        try:
            episode = load_verification_recovery_episode(
                task_directory,
                state.verification_recovery_episode_id,
            )
        except VerificationRecoveryError:
            episode = None
        if (
            episode is not None
            and episode.status == "unrepairable"
            and episode.identity.task_id == state.task_id
            and episode.identity.plan_revision == plan.revision
            and episode.identity.stage_id == stage.stage_id
        ):
            return DefinitionFailureEvidence(
                source="verification_recovery",
                reference=(
                    "verification-recovery.json#"
                    f"{episode.episode_id}"
                ),
                stage_id=stage.stage_id,
                plan_revision=plan.revision,
            )

    return None


@dataclass(frozen=True, slots=True)
class VerificationRevisionContext:
    """Validated durable facts for one repair."""

    state: AutonomousState
    plan: AutonomousPlanDocument
    stage: AutonomousPlanStage
    evidence: DefinitionFailureEvidence
    stage_document: StageResultDocument | None
    resume_mode: VerificationRevisionResumeMode


def verification_revision_eligibility(
    *,
    state: AutonomousState,
    task_directory: Path,
    repository_path: Path,
    allow_advanced_mirror: bool = False,
) -> VerificationRevisionContext | list[str]:
    """Validate every durable gate for the repair, or list rejections.

    Gates: the exact macro state and escalation reason; a persistent
    PLAN whose revision matches the state mirror; a bound stage — the
    state's current stage, or the admission record's stage when no
    current pointer survives — in ``pending`` or ``in_progress``
    status; and durable definition-failure evidence bound to the
    current task / revision / stage.

    ``allow_advanced_mirror`` admits exactly one crash window: an
    apply transaction that already wrote the resulting PLAN revision
    while the state mirror still names the base revision. It is set
    only by the approval phase when its immutable apply record exists.

    The resume mode is mechanical: when a valid persisted
    STAGE_RESULT.json describes a stage beyond the completed count
    (development already produced its durable result), the repair
    resumes at verification; otherwise the restored routing continues
    normally into Development of the not-yet-run stage. The same
    validator serves the proposal phase, the approval phase, and the
    status projection.
    """

    rejections: list[str] = []

    if state.status != "human_required":
        rejections.append(
            f"requires status='human_required', "
            f"got {state.status!r}"
        )
    if (
        state.human_required_reason
        != "verification_infrastructure_unresolved"
    ):
        rejections.append(
            "requires human_required_reason="
            "'verification_infrastructure_unresolved', got "
            f"{state.human_required_reason!r}"
        )
    if not state.plan_required:
        rejections.append(
            "the repair requires a persistent PLAN"
        )

    if rejections:
        return rejections

    try:
        plan = load_autonomous_plan(
            repository_path,
            expected_task_id=state.task_id,
        )
    except (
        FileNotFoundError,
        AutonomousPlanError,
    ) as exc:
        return [f"cannot load authoritative PLAN.json: {exc}"]

    mirror_revisions = {state.plan_revision}
    if allow_advanced_mirror:
        mirror_revisions.add(state.plan_revision + 1)
    if plan.revision not in mirror_revisions:
        return [
            "PLAN revision does not match the state mirror: "
            f"PLAN {plan.revision} vs state {state.plan_revision}"
        ]

    # Candidate stage: the state's current stage when it survives,
    # otherwise the admission record's bound stage (an admission-time
    # failure at fresh-stage selection leaves no current pointer).
    candidate_stage_id = state.current_plan_stage_id
    admission_record = load_verification_definition_failure(
        task_directory
    )
    if (
        candidate_stage_id is None
        and admission_record is not None
        and admission_record.task_id == state.task_id
        and admission_record.plan_revision == plan.revision
    ):
        candidate_stage_id = admission_record.stage_id

    if candidate_stage_id is None:
        return [
            "the repair requires a current PLAN stage or a bound "
            "admission record"
        ]

    try:
        stage = next(
            candidate
            for candidate in plan.stages
            if candidate.stage_id == candidate_stage_id
        )
    except StopIteration:
        return [
            "the bound stage is missing from the authoritative PLAN"
        ]

    if stage.status not in ("pending", "in_progress"):
        return [
            f"the bound stage {stage.stage_id} is "
            f"{stage.status!r}; only pending or in_progress "
            "definitions are repairable"
        ]

    evidence = derive_definition_failure_evidence(
        state=state,
        task_directory=task_directory,
        plan=plan,
        stage=stage,
    )
    if evidence is None:
        return [
            "no durable definition-failure evidence matches the "
            "current task, PLAN revision, and stage"
        ]

    stage_document: StageResultDocument | None = None
    try:
        stage_document = load_stage_result(
            repository_path,
        )
    except (
        FileNotFoundError,
        StageResultJsonError,
        StageResultSchemaError,
    ):
        stage_document = None

    if evidence.source in {
        "stage_execution",
        "verification_recovery",
    } and stage_document is None:
        return [
            "execution-time evidence requires a valid persisted "
            "STAGE_RESULT.json"
        ]

    completed = completed_plan_stage_count(plan)
    resume_mode: VerificationRevisionResumeMode = (
        "development_continuation"
    )
    if (
        stage_document is not None
        and stage_document.stage_number > completed
    ):
        if stage.status != "in_progress":
            return [
                "a persisted STAGE_RESULT.json describes the bound "
                f"stage {stage.stage_id}, but the stage is "
                f"{stage.status!r}; ambiguous evidence fails closed"
            ]
        resume_mode = "verification"

    return VerificationRevisionContext(
        state=state,
        plan=plan,
        stage=stage,
        evidence=evidence,
        stage_document=stage_document,
        resume_mode=resume_mode,
    )


def build_verification_revised_plan(
    current_plan: AutonomousPlanDocument,
    *,
    stage_id: str,
    proposed_commands: tuple[str, ...],
) -> AutonomousPlanDocument:
    """Build the bounded resulting PLAN (single semantic field change).

    The resulting document increments ``revision`` and replaces exactly
    one stage's ``verification_commands``. Every other field —
    objective, stage semantics, dependencies, repair coverage, and all
    orchestrator-owned runtime state including attempts — is preserved
    exactly. Any structural divergence fails closed.
    """

    if not proposed_commands:
        raise VerificationRevisionProposalError(
            "proposed verification commands must not be empty"
        )

    resulting = current_plan.model_copy(deep=True)
    resulting.revision = current_plan.revision + 1

    target: AutonomousPlanStage | None = None
    for candidate in resulting.stages:
        if candidate.stage_id == stage_id:
            target = candidate
            break
    if target is None:
        raise VerificationRevisionProposalError(
            f"stage {stage_id} does not exist in the current PLAN"
        )

    target.verification_commands = list(proposed_commands)

    # Mechanical equality proof: nothing but the revision and the one
    # stage's verification_commands changed.
    before_by_id = {
        stage.stage_id: stage
        for stage in current_plan.stages
    }
    for candidate in resulting.stages:
        original = before_by_id[candidate.stage_id]
        if candidate.stage_id == stage_id:
            if (
                candidate.title != original.title
                or candidate.objective != original.objective
                or candidate.dependencies
                != original.dependencies
                or candidate.acceptance_criteria
                != original.acceptance_criteria
                or candidate.repair_for != original.repair_for
                or candidate.status != original.status
                or candidate.attempts != original.attempts
                or candidate.max_attempts
                != original.max_attempts
                or candidate.completed_stage_number
                != original.completed_stage_number
                or candidate.last_summary
                != original.last_summary
            ):
                raise VerificationRevisionProposalError(
                    "bounded verification revision must not change "
                    f"any field of {stage_id} except "
                    "verification_commands"
                )
            continue
        if candidate != original:
            raise VerificationRevisionProposalError(
                "bounded verification revision must not touch any "
                f"stage other than {stage_id}"
            )
    if resulting.objective != current_plan.objective:
        raise VerificationRevisionProposalError(
            "bounded verification revision must not change the "
            "PLAN objective"
        )

    return AutonomousPlanDocument.model_validate(
        resulting.model_dump(mode="json")
    )


def _preflight_candidate(
    *,
    stage_id: str,
    proposed_commands: tuple[str, ...],
    repository_path: Path,
) -> None:
    """Run the canonical no-execution preflight on the candidate."""

    failure = preflight_verification_commands(
        stage_id=stage_id,
        commands=list(proposed_commands),
        repository_path=repository_path,
    )
    if failure is not None:
        raise VerificationRevisionProposalError(
            "proposed verification commands fail canonical "
            f"preflight ({failure.category}): {failure.reason}"
        )


def propose_verification_revision(
    *,
    state: AutonomousState,
    task_directory: Path,
    repository_path: Path,
    proposed_commands: list[str],
    justification: str,
) -> VerificationRevisionProposal:
    """Phase 1: validate, preflight, and persist one proposal."""

    normalized_justification = justification.strip()
    if not normalized_justification:
        raise VerificationRevisionProposalError(
            "an explicit non-blank justification is required"
        )
    normalized_commands = [
        command.strip()
        for command in proposed_commands
        if command.strip()
    ]
    if not normalized_commands:
        raise VerificationRevisionProposalError(
            "at least one non-blank verification command is required"
        )

    eligibility = verification_revision_eligibility(
        state=state,
        task_directory=task_directory,
        repository_path=repository_path,
    )
    if not isinstance(
        eligibility,
        VerificationRevisionContext,
    ):
        raise VerificationRevisionEligibilityError(
            "; ".join(eligibility)
        )

    stage = eligibility.stage
    if tuple(normalized_commands) == tuple(
        stage.verification_commands
    ):
        raise VerificationRevisionProposalError(
            "proposed verification commands must differ from the "
            "current definition"
        )

    _preflight_candidate(
        stage_id=stage.stage_id,
        proposed_commands=tuple(normalized_commands),
        repository_path=repository_path,
    )

    proposal_id = build_verification_revision_proposal_id(
        task_id=state.task_id,
        base_revision=eligibility.plan.revision,
        stage_id=stage.stage_id,
        proposed_commands=tuple(normalized_commands),
        justification=normalized_justification,
    )
    proposal = VerificationRevisionProposal(
        proposal_id=proposal_id,
        task_id=state.task_id,
        base_revision=eligibility.plan.revision,
        stage_id=stage.stage_id,
        current_commands=tuple(
            stage.verification_commands
        ),
        proposed_commands=tuple(normalized_commands),
        justification=normalized_justification,
        evidence_source=eligibility.evidence.source,
        evidence_reference=eligibility.evidence.reference,
        created_at=_utc_now_iso(),
    )
    save_verification_revision_proposal(
        task_directory,
        proposal,
    )
    return proposal


# ── F2: phase-explicit, replayable apply transaction ─────────────


class VerificationRevisionTransaction(BaseModel):
    """Durable execution journal of one approved repair.

    The journal is the continuation marker: every phase is persisted
    around its authority mutation so an injected crash anywhere
    resumes exactly the pending step — never skipping the bound
    verification and never duplicating an executed one.
    """

    model_config = ConfigDict(extra="forbid")

    schema_version: int = SCHEMA_VERSION
    proposal_id: str = Field(
        min_length=1,
        pattern=r"^VREV-[0-9a-f]{64}$",
    )
    task_id: str = Field(min_length=1)
    stage_id: str = Field(
        min_length=1,
        pattern=r"^stage-[0-9]{3}$",
    )
    base_revision: int = Field(ge=1)
    resume_mode: VerificationRevisionResumeMode
    phase: VerificationRevisionPhase
    updated_at: str = Field(min_length=1)


def _transaction_path(
    task_directory: Path,
    proposal_id: str,
) -> Path:
    return (
        task_directory
        / "verification-revision-transactions"
        / f"{proposal_id}.json"
    )


def save_verification_revision_transaction(
    task_directory: Path,
    transaction: VerificationRevisionTransaction,
) -> VerificationRevisionTransaction:
    """Atomically persist the journal (mutable by design).

    C4 of the second post-review correction: the phase replacement
    goes through the shared ``atomic_write_json`` primitive
    (fsync + ``os.replace``), so a crash before the replace leaves
    the prior valid phase and a crash after it exposes the new one —
    a torn/truncated journal is never an outcome of this writer.
    """

    from long_agent_orchestrator.runtime_json import (
        atomic_write_json,
    )

    target = _transaction_path(
        task_directory,
        transaction.proposal_id,
    )
    atomic_write_json(
        target,
        transaction.model_dump(mode="json"),
    )
    return transaction


def load_verification_revision_transaction(
    task_directory: Path,
    proposal_id: str,
) -> VerificationRevisionTransaction | None:
    target = _transaction_path(task_directory, proposal_id)
    if not target.is_file():
        return None
    try:
        return VerificationRevisionTransaction.model_validate(
            json.loads(target.read_text(encoding="utf-8"))
        )
    except Exception as exc:
        raise VerificationRevisionApplyError(
            f"invalid verification revision transaction journal: "
            f"{exc}"
        ) from exc


def _bound_verification_result(
    *,
    task_directory: Path,
    stage_id: str,
    proposed_commands: tuple[str, ...],
) -> VerificationRunResult | None:
    """The durable terminal result bound to the proposal's commands."""

    try:
        result = load_verification_result(task_directory)
    except (FileNotFoundError, ValueError):
        return None
    planned = [
        command.command for command in result.commands
    ]
    if (
        result.stage_id == stage_id
        and planned == list(proposed_commands)
        and result.status in {"passed", "failed"}
    ):
        return result
    return None


def _plan_progress_applied(
    *,
    repository_path: Path,
    state: AutonomousState,
    stage_id: str,
) -> bool:
    """Whether the bound stage already converged in the PLAN."""

    try:
        plan = load_autonomous_plan(
            repository_path,
            expected_task_id=state.task_id,
        )
    except (FileNotFoundError, AutonomousPlanError):
        return False
    try:
        stage = next(
            candidate
            for candidate in plan.stages
            if candidate.stage_id == stage_id
        )
    except StopIteration:
        return False
    return stage.status == "completed"


@dataclass(frozen=True, slots=True)
class VerificationRevisionApplyResult:
    """Outcome of one approved repair application."""

    record: VerificationRevisionApplyRecord
    plan: AutonomousPlanDocument
    verification_status: str | None
    replayed: bool
    phase: VerificationRevisionPhase


def _execute_verification_step(
    *,
    task_directory: Path,
    repository_path: Path,
    stage_id: str,
    proposed_commands: tuple[str, ...],
) -> str:
    """Run the bound verification and persist one authoritative result.

    External command execution is at least once (frozen semantics,
    second post-review correction C3): a crash after execution but
    before the durable save may replay the command. The durable
    boundary is what this step pins — exactly one bound result.
    """

    result = run_verification_commands(
        stage_id=stage_id,
        commands=list(proposed_commands),
        repository_path=repository_path,
    )
    save_verification_result(task_directory, result)
    return result.status


def _apply_progress_step(
    *,
    state: AutonomousState,
    task_directory: Path,
    repository_path: Path,
    stage_document: StageResultDocument,
) -> None:
    stage_result = (
        TASK_COMPLETE_RESULT
        if stage_document.outcome == "task_complete"
        else STAGE_COMPLETE_RESULT
    )
    apply_plan_progress(
        state=state,
        repository_path=repository_path,
        task_directory=task_directory,
        stage_result=stage_result,
        stage_document=stage_document,
    )


def _pin_revised_plan_runtime_source(
    *,
    state: AutonomousState,
    task_directory: Path,
    repository_path: Path,
) -> None:
    """Pin the authoritative revised PLAN as the runtime source.

    The obsolete pre-revision snapshot was cleared at the boundary.
    Without a replacement, ``apply_plan_progress`` would classify the
    missing snapshot as a first-call bootstrap and run the revised
    lifetime PLAN through ``normalize_bootstrap_plan`` — rejecting a
    document grown past the bootstrap-only stage bound (or resetting
    its runtime history). Persisting a fresh snapshot of the
    authoritative revised document gives progress application the
    same authoritative runtime source an ordinary in-flight stage
    has. Idempotent and re-pinned on every replay.
    """

    authoritative = load_autonomous_plan(
        repository_path,
        expected_task_id=state.task_id,
    )
    save_plan_runtime_snapshot(task_directory, authoritative)


def _state_mirrors_plan(
    state: AutonomousState,
    plan: AutonomousPlanDocument,
) -> bool:
    """Whether the state mirror fields equal the given PLAN."""

    expected_completed = completed_plan_stage_count(plan)
    in_progress = next(
        (
            candidate
            for candidate in plan.stages
            if candidate.status == "in_progress"
        ),
        None,
    )
    expected_current = (
        None if in_progress is None else in_progress.stage_id
    )
    return (
        state.plan_stage_count == len(plan.stages)
        and state.completed_plan_stages == expected_completed
        and state.current_plan_stage_id == expected_current
    )


def _revision_progress_proven(
    *,
    repository_path: Path,
    state: AutonomousState,
    stage_id: str,
    expected_revision: int,
) -> tuple[bool, str | None]:
    """Strict proof for the ACTIVE application (exact revision).

    A converged journal claim requires more than the journal: the
    bound stage must be completed in the authoritative PLAN, the
    authoritative revision must equal this transaction's resulting
    revision, and the state mirrors must equal that revision, its
    completed count, and its current stage.
    """

    try:
        plan = load_autonomous_plan(
            repository_path,
            expected_task_id=state.task_id,
        )
    except (FileNotFoundError, AutonomousPlanError) as exc:
        return False, f"the authoritative PLAN is unreadable: {exc}"
    try:
        stage = next(
            candidate
            for candidate in plan.stages
            if candidate.stage_id == stage_id
        )
    except StopIteration:
        return (
            False,
            f"the bound stage {stage_id} is missing from the "
            "authoritative PLAN",
        )
    if stage.status != "completed":
        return (
            False,
            f"the bound stage {stage_id} is {stage.status!r}, not "
            "completed",
        )
    if plan.revision != expected_revision:
        return (
            False,
            "the authoritative PLAN revision "
            f"{plan.revision} is not this transaction's resulting "
            f"revision {expected_revision}",
        )
    if state.plan_revision != expected_revision or (
        not _state_mirrors_plan(state, plan)
    ):
        expected_completed = completed_plan_stage_count(plan)
        in_progress = next(
            (
                candidate
                for candidate in plan.stages
                if candidate.status == "in_progress"
            ),
            None,
        )
        expected_current = (
            None if in_progress is None else in_progress.stage_id
        )
        return (
            False,
            "the state mirrors do not equal the revised PLAN "
            f"(revision={state.plan_revision!r} vs "
            f"{expected_revision!r}, completed="
            f"{state.completed_plan_stages!r} vs "
            f"{expected_completed!r}, current="
            f"{state.current_plan_stage_id!r} vs "
            f"{expected_current!r})",
        )
    return True, None


def _historical_transaction_healed(
    *,
    repository_path: Path,
    state: AutonomousState,
    stage_id: str,
    resulting_revision: int,
) -> tuple[bool, str | None]:
    """Historical proof used when scanning past transactions.

    A fully healed transaction stays healed after later legitimate
    PLAN revisions: the authoritative revision is at least the
    transaction's resulting revision, the bound stage remains
    completed, and the state mirrors the CURRENT authoritative PLAN.
    An authoritative or mirror revision below the transaction result
    remains unhealed. The active application keeps its strict
    exact-revision proof; this looser bound is only for advertising.
    """

    try:
        plan = load_autonomous_plan(
            repository_path,
            expected_task_id=state.task_id,
        )
    except (FileNotFoundError, AutonomousPlanError) as exc:
        return False, f"the authoritative PLAN is unreadable: {exc}"
    if plan.revision < resulting_revision:
        return (
            False,
            f"the authoritative PLAN revision {plan.revision} is "
            f"below the transaction result {resulting_revision}",
        )
    try:
        stage = next(
            candidate
            for candidate in plan.stages
            if candidate.stage_id == stage_id
        )
    except StopIteration:
        return (
            False,
            f"the bound stage {stage_id} is missing from the "
            "authoritative PLAN",
        )
    if stage.status != "completed":
        return (
            False,
            f"the bound stage {stage_id} is {stage.status!r}, not "
            "completed",
        )
    if (
        state.plan_revision != plan.revision
        or not _state_mirrors_plan(state, plan)
    ):
        return (
            False,
            "the state mirrors do not equal the authoritative PLAN "
            f"at revision {plan.revision} "
            f"(state revision {state.plan_revision!r})",
        )
    return True, None


_PRE_HEAL_NEUTRAL = "neutral"
_PRE_HEAL_OWNED = "owned"
_PRE_HEAL_FOREIGN = "foreign"


def _classify_pre_heal_marker(
    state: AutonomousState,
) -> tuple[str, str]:
    """Classify the failure marker carried into a legacy heal.

    ``neutral`` — no failure marker at all. ``owned`` — exactly the
    legacy transaction-owned bootstrap-plan rejection shape this
    incident reproduced (the ``plan_invalid`` marker
    ``apply_plan_progress`` records when a revised lifetime PLAN is
    misrouted through bootstrap normalization; a future explicit
    provenance owned by the transaction would be classified here
    too). ``foreign`` — anything else: an unrelated later failure
    that this transaction must neither clear nor overwrite.
    """

    if (
        state.failure_kind is None
        and state.last_error is None
        and state.last_plan_error is None
    ):
        return _PRE_HEAL_NEUTRAL, ""
    owned = (
        state.failure_kind is None
        and state.last_stage_result == "plan_invalid"
        and isinstance(state.last_error, str)
        and state.last_error.startswith(
            "Persistent plan error: bootstrap PLAN must not exceed"
        )
        and (
            state.last_plan_error is None
            or (
                isinstance(state.last_plan_error, str)
                and state.last_plan_error.startswith(
                    "bootstrap PLAN must not exceed"
                )
            )
        )
    )
    if owned:
        return (
            _PRE_HEAL_OWNED,
            state.last_error or "",
        )
    detail = (
        state.failure_kind
        or state.last_stage_result
        or state.last_error
        or "an unrelated failure"
    )
    return _PRE_HEAL_FOREIGN, str(detail)


def unhealed_verification_revision_transaction(
    *,
    state: AutonomousState,
    task_directory: Path,
    repository_path: Path,
) -> str | None:
    """A journaled transaction whose progress is not healed, if any.

    Scans the durable transaction journals for this task and returns
    the proposal id of the first one that is not historically healed
    — the false-converged legacy shape included. Healing here uses
    the historical proof: the authoritative revision is at least the
    transaction result, the bound stage remains completed, and the
    state mirrors the CURRENT authoritative PLAN — so a fully healed
    transaction stays healed after later legitimate revisions, while
    a plan/state revision below the transaction result remains
    unhealed. Read-only; used by the shared deep eligibility so an
    unhealed transaction keeps ``revise-verification-definition``
    executable (a converged marker alone never suppresses the
    progress proof).
    """

    directory = (
        task_directory / "verification-revision-transactions"
    )
    if not directory.is_dir():
        return None
    for path in sorted(directory.glob("*.json")):
        try:
            journal = (
                load_verification_revision_transaction(
                    task_directory,
                    path.stem,
                )
            )
        except Exception:
            continue
        if journal is None or journal.task_id != state.task_id:
            continue
        healed, _why = _historical_transaction_healed(
            repository_path=repository_path,
            state=state,
            stage_id=journal.stage_id,
            resulting_revision=journal.base_revision + 1,
        )
        if not healed:
            return path.stem
    return None


def _resume_mode_from_documents(
    *,
    stage: AutonomousPlanStage,
    stage_document: StageResultDocument | None,
) -> VerificationRevisionResumeMode:
    if stage_document is None:
        return "development_continuation"
    if stage.status != "in_progress":
        return "development_continuation"
    return "verification"


def _resume_context_from_journal(
    *,
    state: AutonomousState,
    repository_path: Path,
    proposal: VerificationRevisionProposal,
) -> VerificationRevisionContext:
    """Rebuild the binding context for a crash-resumed transaction.

    The macro escalation gate no longer holds once the boundary was
    cleared; the journal plus the durable PLAN/result facts carry the
    binding instead. Ambiguity still fails closed.
    """

    try:
        plan = load_autonomous_plan(
            repository_path,
            expected_task_id=state.task_id,
        )
    except (
        FileNotFoundError,
        AutonomousPlanError,
    ) as exc:
        raise VerificationRevisionApplyError(
            f"cannot load authoritative PLAN.json: {exc}"
        ) from exc

    try:
        stage = next(
            candidate
            for candidate in plan.stages
            if candidate.stage_id == proposal.stage_id
        )
    except StopIteration:
        raise VerificationRevisionApplyError(
            "the journaled stage is missing from the authoritative "
            "PLAN"
        ) from None

    if plan.revision not in {
        proposal.base_revision,
        proposal.base_revision + 1,
    }:
        raise VerificationRevisionApplyError(
            "authoritative PLAN revision "
            f"{plan.revision} matches neither the proposal base "
            "nor its resulting revision"
        )

    stage_document: StageResultDocument | None = None
    try:
        stage_document = load_stage_result(repository_path)
    except (
        FileNotFoundError,
        StageResultJsonError,
        StageResultSchemaError,
    ):
        stage_document = None

    return VerificationRevisionContext(
        state=state,
        plan=plan,
        stage=stage,
        evidence=DefinitionFailureEvidence(
            source=proposal.evidence_source,
            reference=proposal.evidence_reference,
            stage_id=proposal.stage_id,
            plan_revision=proposal.base_revision,
        ),
        stage_document=stage_document,
        resume_mode=_resume_mode_from_documents(
            stage=stage,
            stage_document=stage_document,
        ),
    )


def apply_verification_revision(
    *,
    state: AutonomousState,
    task_directory: Path,
    repository_path: Path,
    proposal_id: str,
) -> VerificationRevisionApplyResult:
    """Apply one explicitly approved proposal as a journaled transaction.

    F2 correction: the transaction is phase-explicit and replayable.
    Phases persist around every authority mutation — ``prepared``,
    ``plan_applied``, ``boundary_cleared``, ``verification_started``,
    ``result_persisted``, ``progress_applied``, ``converged`` — so an
    injected crash at any write boundary resumes exactly the pending
    step. An apply record plus an advanced PLAN is NOT convergence
    proof: convergence requires the bound verification result and the
    applied PLAN progress. The escalation boundary is cleared only
    after the durable journal exists to continue the transaction.
    """

    proposal = load_verification_revision_proposal(
        task_directory,
        proposal_id,
    )
    if proposal is None:
        raise VerificationRevisionApplyError(
            f"verification revision proposal {proposal_id} "
            "does not exist"
        )

    journal = load_verification_revision_transaction(
        task_directory,
        proposal_id,
    )
    existing_record = (
        load_verification_revision_apply_record(
            task_directory,
            proposal_id,
        )
    )

    resume = journal is not None
    if journal is not None and (
        journal.task_id != state.task_id
        or journal.stage_id != proposal.stage_id
        or journal.base_revision != proposal.base_revision
    ):
        raise VerificationRevisionApplyError(
            "transaction journal does not match the proposal binding"
        )

    eligibility = verification_revision_eligibility(
        state=state,
        task_directory=task_directory,
        repository_path=repository_path,
        allow_advanced_mirror=(
            resume or existing_record is not None
        ),
    )
    if not isinstance(
        eligibility,
        VerificationRevisionContext,
    ):
        if not resume:
            raise VerificationRevisionApplyError(
                "; ".join(eligibility)
            )
        # Crash-resume past the macro gate: the journal is the
        # durable proof this transaction already owned the repair.
        eligibility = _resume_context_from_journal(
            state=state,
            repository_path=repository_path,
            proposal=proposal,
        )

    plan = eligibility.plan
    stage = eligibility.stage
    resume_mode = eligibility.resume_mode

    binding_errors: list[str] = []
    if proposal.task_id != state.task_id:
        binding_errors.append("proposal task_id mismatch")
    if proposal.stage_id != stage.stage_id:
        binding_errors.append("proposal stage mismatch")

    plan_advanced = (
        plan.revision == proposal.base_revision + 1
        and tuple(stage.verification_commands)
        == proposal.proposed_commands
    )
    if plan.revision == proposal.base_revision:
        if (
            tuple(stage.verification_commands)
            != proposal.current_commands
        ):
            binding_errors.append(
                "current definition no longer matches the proposal"
            )
    elif not plan_advanced:
        binding_errors.append(
            "authoritative PLAN revision "
            f"{plan.revision} matches neither the proposal base "
            f"{proposal.base_revision} nor its resulting revision "
            f"{proposal.base_revision + 1}"
        )
    if binding_errors:
        raise VerificationRevisionApplyError(
            "; ".join(binding_errors)
        )

    # Re-preflight before application: the authority is the same seam.
    _preflight_candidate(
        stage_id=stage.stage_id,
        proposed_commands=proposal.proposed_commands,
        repository_path=repository_path,
    )

    def _journal(phase: VerificationRevisionPhase) -> None:
        save_verification_revision_transaction(
            task_directory,
            VerificationRevisionTransaction(
                proposal_id=proposal.proposal_id,
                task_id=state.task_id,
                stage_id=proposal.stage_id,
                base_revision=proposal.base_revision,
                resume_mode=resume_mode,
                phase=phase,
                updated_at=_utc_now_iso(),
            ),
        )

    if journal is None:
        _journal("prepared")
        starting_phase = "prepared"
    else:
        starting_phase = journal.phase

    record = existing_record
    if record is None:
        record = VerificationRevisionApplyRecord(
            proposal_id=proposal.proposal_id,
            task_id=state.task_id,
            base_revision=proposal.base_revision,
            resulting_revision=proposal.base_revision + 1,
            stage_id=proposal.stage_id,
            resume_mode=resume_mode,
            applied_at=_utc_now_iso(),
        )
        # Audit before authority: the immutable record lands first.
        save_verification_revision_apply_record(
            task_directory,
            record,
        )

    if starting_phase == "prepared":
        if not plan_advanced:
            resulting_plan = build_verification_revised_plan(
                plan,
                stage_id=stage.stage_id,
                proposed_commands=(
                    proposal.proposed_commands
                ),
            )
            resulting_plan = (
                stamp_plan_requirement_provenance(
                    resulting_plan,
                    task_directory=task_directory,
                )
            )
            save_autonomous_plan(
                repository_path,
                resulting_plan,
            )
        _journal("plan_applied")
        starting_phase = "plan_applied"

    # Clear only the obsolete boundary — and only now that the
    # durable journal guarantees continuation of the transaction.
    if starting_phase in {"prepared", "plan_applied"}:
        clear_verification_definition_failure(task_directory)
        verification_preflight_failure_path(
            task_directory
        ).unlink(missing_ok=True)
        clear_plan_runtime_snapshot(task_directory)
        state.verification_recovery_required = False
        state.verification_recovery_episode_id = None
        _journal("boundary_cleared")
        starting_phase = "boundary_cleared"

    if starting_phase in {
        "prepared",
        "plan_applied",
        "boundary_cleared",
    }:
        # The journal durably claims the obsolete boundary is cleared
        # (this is the crash-resume path past that step): release the
        # verification-recovery pointer from the journal's claim so
        # apply_plan_progress never re-reads the replaced boundary.
        if starting_phase == "boundary_cleared":
            state.verification_recovery_required = False
            state.verification_recovery_episode_id = None
        if state.status == "human_required":
            restored = restore_human_required_source_state(state)
            for field_name in AutonomousState.model_fields:
                setattr(
                    state,
                    field_name,
                    getattr(restored, field_name),
                )
            if resume_mode == "development_continuation":
                state.status = "paused"
                state.handoff_ready = True
                state.last_stage_result = "stage_complete"
                state.failure_kind = None
                state.last_error = None
            save_autonomous_state(state, task_directory)
        if resume_mode == "development_continuation":
            _journal("converged")
            starting_phase = "converged"
        else:
            starting_phase = "boundary_cleared"

    verification_status: str | None = None
    if resume_mode == "verification":
        stage_document = eligibility.stage_document
        if stage_document is None:
            raise VerificationRevisionApplyError(
                "verification resume requires a persisted "
                "STAGE_RESULT.json"
            )

        # Incident fix: pin the authoritative revised PLAN as the
        # runtime source before any durable continuation, so
        # progress application never misclassifies the missing
        # snapshot as a first-call bootstrap (the bootstrap path
        # enforces the bootstrap-only stage bound and resets runtime
        # history). Idempotent on every replay.
        _pin_revised_plan_runtime_source(
            state=state,
            task_directory=task_directory,
            repository_path=repository_path,
        )

        was_applied = _plan_progress_applied(
            repository_path=repository_path,
            state=state,
            stage_id=stage.stage_id,
        )
        healing_unproven = (
            not was_applied
            and starting_phase in {
                "progress_applied",
                "converged",
            }
        )
        pre_heal_kind, pre_heal_detail = (
            _classify_pre_heal_marker(state)
            if healing_unproven
            else (_PRE_HEAL_NEUTRAL, "")
        )
        if healing_unproven and (
            pre_heal_kind == _PRE_HEAL_FOREIGN
        ):
            # A foreign failure marker must neither be cleared nor
            # overwritten by this transaction's heal: fail closed
            # BEFORE any authoritative mutation, execution, or
            # journal advance. The transaction stays resumable and
            # no new convergence claim is written.
            raise VerificationRevisionApplyError(
                "the state carries an unrelated failure "
                f"({pre_heal_detail}); resolve it before replaying "
                "this transaction — the heal never clears a "
                "foreign marker, and the transaction stays "
                "resumable"
            )

        bound = _bound_verification_result(
            task_directory=task_directory,
            stage_id=stage.stage_id,
            proposed_commands=proposal.proposed_commands,
        )
        if bound is None:
            # No durable result bound to this proposal's definition:
            # resume the pending verification so exactly one durable
            # result becomes bound (at-least-once execution).
            if starting_phase != "verification_started":
                _journal("verification_started")
            verification_status = (
                _execute_verification_step(
                    task_directory=task_directory,
                    repository_path=repository_path,
                    stage_id=stage.stage_id,
                    proposed_commands=(
                        proposal.proposed_commands
                    ),
                )
            )
        else:
            verification_status = bound.status
        _journal("result_persisted")

        if not was_applied:
            try:
                _apply_progress_step(
                    state=state,
                    task_directory=task_directory,
                    repository_path=repository_path,
                    stage_document=stage_document,
                )
            except Exception as exc:
                # The journal stays at result_persisted: replayable.
                raise VerificationRevisionApplyError(
                    "applying the bound stage's progress failed; "
                    "the transaction stays resumable at "
                    f"result_persisted: {exc}"
                ) from exc
        proven, why = _revision_progress_proven(
            repository_path=repository_path,
            state=state,
            stage_id=stage.stage_id,
            expected_revision=(
                proposal.base_revision + 1
            ),
        )
        if not proven:
            # Never claim progress_applied/converged without proving
            # the bound stage completed and the state mirrors equal
            # the resulting revision. The journal stays at
            # result_persisted so replay heals the transaction.
            raise VerificationRevisionApplyError(
                "progress application did not converge the bound "
                f"stage and the state mirrors ({why}); the "
                "transaction stays resumable at result_persisted"
            )
        if healing_unproven:
            # False-converged heal: the journal claimed past the
            # progress this invocation just applied and proved. A
            # neutral marker only takes the ordinary completed-stage
            # routing facts; the owned classification clears exactly
            # the legacy bootstrap-plan rejection this transaction
            # itself produced (the reproduced incident shape). A
            # foreign marker never reaches here — it failed closed
            # before the mutation.
            state.status = "paused"
            state.last_stage_result = "stage_complete"
            state.handoff_ready = True
            if pre_heal_kind == _PRE_HEAL_OWNED:
                state.failure_kind = None
                state.last_plan_error = None
                state.last_error = None
            save_autonomous_state(state, task_directory)
        _journal("progress_applied")
        _journal("converged")

    final_plan = load_autonomous_plan(
        repository_path,
        expected_task_id=state.task_id,
    )
    final_journal = (
        load_verification_revision_transaction(
            task_directory,
            proposal_id,
        )
    )
    assert final_journal is not None
    return VerificationRevisionApplyResult(
        record=record,
        plan=final_plan,
        verification_status=verification_status,
        replayed=resume,
        phase=final_journal.phase,
    )


__all__ = [
    "DefinitionFailureEvidence",
    "MAX_JUSTIFICATION_LENGTH",
    "VerificationRevisionApplyError",
    "VerificationRevisionApplyRecord",
    "VerificationRevisionApplyResult",
    "VerificationRevisionContext",
    "VerificationRevisionEligibilityError",
    "VerificationRevisionError",
    "VerificationRevisionEvidenceSource",
    "VerificationRevisionProposal",
    "VerificationRevisionProposalError",
    "VerificationRevisionResumeMode",
    "VerificationRevisionPhase",
    "VerificationRevisionTransaction",
    "apply_verification_revision",
    "load_verification_revision_transaction",
    "save_verification_revision_transaction",
    "unhealed_verification_revision_transaction",
    "build_verification_revision_proposal_id",
    "build_verification_revised_plan",
    "derive_definition_failure_evidence",
    "load_verification_revision_apply_record",
    "load_verification_revision_proposal",
    "propose_verification_revision",
    "save_verification_revision_apply_record",
    "save_verification_revision_proposal",
    "verification_revision_eligibility",
]
