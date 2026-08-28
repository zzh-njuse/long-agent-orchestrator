"""Mechanical reconstruction of invalid verification recovery state.

``HUMAN_REQUIRED(verification_recovery_state_invalid)`` means the
durable recovery facts are inconsistent with the current PLAN attempt
or verification facts. This module reconstructs the state using ONLY
durable PLAN, preflight/result artifacts, the attempt/replay ledgers,
and episode data. It never invents success, usage, approval, session,
or truth; every case either converges mechanically from evidence or
fails closed to a structured human choice.

The six mechanical cases (recovery reachability plan, R2):

1. ``preflight_failure_no_launch`` — the real condition is a
   definition failure (valid preflight record, nothing launched): the
   misdirected pointer is released and the task is re-escalated to
   ``verification_infrastructure_unresolved`` so the R1
   ``autonomous-revise-verification`` action owns the repair.
2. ``terminal_result_not_applied`` — a trusted terminal
   verification-result.json covers the current definition: the
   outcome is applied to the episode ledger where mechanically
   recordable, the pointer is released, and PLAN progress is applied
   from the persisted STAGE_RESULT — never a new Development call.
3. ``launched_attempt_safe_rerun`` — an identity-matching episode has
   a launched attempt without a terminal result: the existing bounded
   recovery machinery performs the safe rerun (an interrupted
   reservation still counts toward the fixed bound).
4. ``stale_or_orphaned_episode`` — the pointed episode is provably
   historical (scope ≠ current attempt) or the pointer dangles; when a
   valid STAGE_RESULT lets the stage converge, the current definition
   executes and exactly one durable result is applied to progress.
5. ``terminal_replay_already_applied`` — resolved episode, matching
   digests, completed stage: only the stale pointer is released and
   the routing state restored.
6. ``contradictory_evidence`` — nothing above is mechanically
   provable: a structured human-choice request is persisted and the
   task stays at its hard stop.

Frozen execution semantics (second post-review correction, C3):
external verification-command execution is AT LEAST ONCE. A crash
after a command produced external effects but before its result is
durably bound may replay the command. The guarantees are on the
durable boundary instead: exactly one durably bound verification
result is authoritative, that terminal result is applied to PLAN
progress at most once, replay never skips a required verification
merely because PLAN/state advanced, and the transaction converges
idempotently after every durable write boundary.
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

from pydantic import BaseModel, ConfigDict, Field

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanError,
    AutonomousPlanStage,
    all_plan_stages_completed,
    load_autonomous_plan,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    save_autonomous_state,
)
from long_agent_orchestrator.human_required_escalation import (
    enter_human_required,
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
    VerificationPreflightJsonError,
    VerificationPreflightSchemaError,
    VerificationResultJsonError,
    VerificationResultSchemaError,
    VerificationRunResult,
    load_verification_preflight_failure,
    load_verification_result,
    run_verification_commands,
    save_verification_result,
)
from long_agent_orchestrator.verification_recovery import (
    VerificationRecoveryEpisode,
    VerificationRecoveryError,
    load_verification_recovery_episode,
    record_verification_recovery_result,
    run_bounded_verification_recovery,
    verification_definition_digest,
    verification_result_digest,
)

SCHEMA_VERSION = 1

_REPAIR_DIRECTORY = "verification-recovery-repairs"
_CHOICE_REQUEST_FILENAME = (
    "verification-recovery-choice-request.json"
)

RepairDiagnosis = Literal[
    "preflight_failure_no_launch",
    "terminal_result_not_applied",
    "launched_attempt_safe_rerun",
    "stale_or_orphaned_episode",
    "terminal_replay_already_applied",
    "contradictory_evidence",
]


class VerificationRecoveryRepairError(ValueError):
    """A recovery-state reconstruction request is invalid."""


class VerificationRecoveryChoiceRequest(BaseModel):
    """Structured human-choice request for contradictory evidence."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: int = SCHEMA_VERSION
    task_id: str = Field(min_length=1)
    created_at: str = Field(min_length=1)
    contradictions: tuple[str, ...] = Field(min_length=1)
    decision_required: str = Field(min_length=1)


class VerificationRecoveryRepairRecord(BaseModel):
    """Immutable audit of one mechanical reconstruction."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: int = SCHEMA_VERSION
    repair_id: str = Field(
        min_length=1,
        pattern=r"^VRREP-[0-9a-f]{64}$",
    )
    task_id: str = Field(min_length=1)
    diagnosis: RepairDiagnosis
    plan_revision: int = Field(ge=1)
    stage_id: str = Field(
        min_length=1,
        pattern=r"^stage-[0-9]{3}$",
    )
    pointer_episode_id: str | None = None
    episode_status: str | None = None
    evidence_facts: tuple[str, ...] = Field(min_length=1)
    actions: tuple[str, ...] = Field(min_length=1)
    verification_status: str | None = None
    applied_at: str = Field(min_length=1)


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _repair_directory(task_directory: Path) -> Path:
    return task_directory / _REPAIR_DIRECTORY


def _save_immutable_json(
    target: Path,
    payload: dict[str, object],
) -> None:
    if target.exists():
        existing = json.loads(
            target.read_text(encoding="utf-8")
        )
        if existing == payload:
            return
        raise VerificationRecoveryRepairError(
            f"immutable repair record conflict: {target}"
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


def save_verification_recovery_repair_record(
    task_directory: Path,
    record: VerificationRecoveryRepairRecord,
) -> Path:
    """Persist one immutable repair record (identical replay no-op)."""

    target = (
        _repair_directory(task_directory)
        / f"{record.repair_id}.json"
    )
    _save_immutable_json(
        target,
        record.model_dump(mode="json"),
    )
    return target


def load_verification_recovery_repair_records(
    task_directory: Path,
) -> tuple[VerificationRecoveryRepairRecord, ...]:
    """Load every persisted repair record, oldest first by name."""

    directory = _repair_directory(task_directory)
    if not directory.is_dir():
        return ()
    records: list[VerificationRecoveryRepairRecord] = []
    for path in sorted(directory.glob("VRREP-*.json")):
        if path.name.endswith(".journal.json"):
            continue
        try:
            raw = json.loads(
                path.read_text(encoding="utf-8")
            )
        except json.JSONDecodeError as exc:
            raise VerificationRecoveryRepairError(
                f"invalid repair record JSON ({path.name}): {exc}"
            ) from exc
        try:
            records.append(
                VerificationRecoveryRepairRecord.model_validate(
                    raw
                )
            )
        except Exception as exc:
            raise VerificationRecoveryRepairError(
                f"invalid repair record ({path.name}): {exc}"
            ) from exc
    return tuple(records)


def verification_recovery_choice_request_path(
    task_directory: Path,
) -> Path:
    return task_directory / _CHOICE_REQUEST_FILENAME


@dataclass(frozen=True, slots=True)
class _RecoveryFacts:
    plan: AutonomousPlanDocument
    stage: AutonomousPlanStage
    episode: VerificationRecoveryEpisode | None
    episode_error: str | None
    result_covers_definition: bool
    result: VerificationRunResult | None
    result_digest: str | None
    stage_document: StageResultDocument | None


@dataclass(frozen=True, slots=True)
class RecoveryDiagnosisResult:
    """One mechanical classification with its durable evidence."""

    diagnosis: RepairDiagnosis
    facts: tuple[str, ...]
    plan: AutonomousPlanDocument
    stage: AutonomousPlanStage
    episode: VerificationRecoveryEpisode | None
    result: VerificationRunResult | None
    stage_document: StageResultDocument | None

    @property
    def identity_matches(self) -> bool:
        return self.episode is not None


def _result_covers(
    result: VerificationRunResult,
    stage: AutonomousPlanStage,
) -> bool:
    planned = [
        command.command for command in result.commands
    ]
    return (
        result.stage_id == stage.stage_id
        and planned == list(stage.verification_commands)
        and result.status in {"passed", "failed"}
    )


def _terminal_replay_already_applied(
    *,
    state: AutonomousState,
    stage: AutonomousPlanStage,
    episode: VerificationRecoveryEpisode,
    result: VerificationRunResult | None,
) -> bool:
    if episode.status != "resolved":
        return False
    if not episode.attempts:
        return False
    if result is None:
        return False
    if not _result_covers(result, stage):
        return False
    if (
        episode.attempts[-1].result_digest
        != verification_result_digest(result)
    ):
        return False
    return stage.status == "completed"


def diagnose_verification_recovery_state(
    *,
    state: AutonomousState,
    task_directory: Path,
    repository_path: Path,
) -> RecoveryDiagnosisResult | list[str]:
    """Classify the invalid recovery state from durable evidence only.

    Returns a diagnosis, or the list of structural rejections that
    prevented classification (the caller fails closed on them).
    """

    if state.current_plan_stage_id is None:
        return [
            "the invalid recovery state carries no current PLAN stage"
        ]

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

    try:
        stage = next(
            candidate
            for candidate in plan.stages
            if candidate.stage_id
            == state.current_plan_stage_id
        )
    except StopIteration:
        return [
            "the current stage is missing from the authoritative PLAN"
        ]

    facts: list[str] = []

    # Preflight artifact: a corrupt record is itself contradictory.
    try:
        preflight_failure = (
            load_verification_preflight_failure(task_directory)
        )
    except (
        VerificationPreflightJsonError,
        VerificationPreflightSchemaError,
    ) as exc:
        return [
            "the persisted verification preflight artifact is "
            f"unreadable: {exc}"
        ]

    # Verification result: corrupt evidence fails closed.
    result: VerificationRunResult | None = None
    try:
        result = load_verification_result(task_directory)
    except FileNotFoundError:
        result = None
    except (
        VerificationResultJsonError,
        VerificationResultSchemaError,
    ) as exc:
        return [
            "the persisted verification-result.json is unreadable: "
            f"{exc}"
        ]

    # Pointed episode: missing/corrupt ledgers make the pointer
    # orphaned rather than contradictory (a dangling pointer grants
    # no authority).
    episode: VerificationRecoveryEpisode | None = None
    episode_error: str | None = None
    if state.verification_recovery_episode_id is not None:
        try:
            episode = load_verification_recovery_episode(
                task_directory,
                state.verification_recovery_episode_id,
            )
        except VerificationRecoveryError as exc:
            episode = None
            episode_error = str(exc)

    stage_document: StageResultDocument | None = None
    try:
        stage_document = load_stage_result(repository_path)
    except (
        FileNotFoundError,
        StageResultJsonError,
        StageResultSchemaError,
    ):
        stage_document = None

    result_covers = result is not None and _result_covers(
        result,
        stage,
    )

    facts.append(
        f"pointer(required={state.verification_recovery_required}, "
        f"episode={state.verification_recovery_episode_id!r})"
    )
    if episode is not None:
        facts.append(
            f"episode(status={episode.status}, "
            f"revision={episode.identity.plan_revision}, "
            f"attempt={episode.identity.development_attempt})"
        )
    elif episode_error is not None:
        facts.append(f"episode unloadable: {episode_error}")
    if preflight_failure is not None:
        facts.append(
            f"preflight record(stage={preflight_failure.stage_id}, "
            f"category={preflight_failure.category})"
        )
    facts.append(
        f"result covers current definition: {result_covers}"
    )

    # Case 5: replay already applied.
    if (
        episode is not None
        and _terminal_replay_already_applied(
            state=state,
            stage=stage,
            episode=episode,
            result=result,
        )
    ):
        return RecoveryDiagnosisResult(
            diagnosis="terminal_replay_already_applied",
            facts=tuple(facts),
            plan=plan,
            stage=stage,
            episode=episode,
            result=result,
            stage_document=stage_document,
        )

    # Case 1: preflight failure with no launch — the definition is
    # the provable root cause.
    if (
        preflight_failure is not None
        and preflight_failure.stage_id == stage.stage_id
        and (
            preflight_failure.command is None
            or preflight_failure.command
            in stage.verification_commands
        )
        and not result_covers
    ):
        return RecoveryDiagnosisResult(
            diagnosis="preflight_failure_no_launch",
            facts=tuple(facts),
            plan=plan,
            stage=stage,
            episode=episode,
            result=result,
            stage_document=stage_document,
        )

    identity_matches = (
        episode is not None
        and episode.identity.task_id == state.task_id
        and episode.identity.plan_revision == plan.revision
        and episode.identity.stage_id == stage.stage_id
        and episode.identity.development_attempt
        == stage.attempts
        and episode.identity.verification_definition_digest
        == verification_definition_digest(
            stage.verification_commands
        )
    )

    if result_covers:
        # Case 2: a trusted terminal result exists for the current
        # definition; PLAN progress is the missing convergence.
        return RecoveryDiagnosisResult(
            diagnosis="terminal_result_not_applied",
            facts=tuple(facts),
            plan=plan,
            stage=stage,
            episode=episode,
            result=result,
            stage_document=stage_document,
        )

    if identity_matches and episode is not None:
        if episode.status in {"pending", "running"}:
            # Case 3: launched attempt, no terminal result — the
            # bounded recovery machinery owns the safe rerun.
            return RecoveryDiagnosisResult(
                diagnosis="launched_attempt_safe_rerun",
                facts=tuple(facts),
                plan=plan,
                stage=stage,
                episode=episode,
                result=result,
                stage_document=stage_document,
            )
    else:
        # Case 4: stale or orphaned episode. A safe verifier rerun is
        # mechanically converging only with a valid STAGE_RESULT and
        # an in-progress stage.
        if (
            stage_document is not None
            and stage.status == "in_progress"
        ):
            return RecoveryDiagnosisResult(
                diagnosis="stale_or_orphaned_episode",
                facts=tuple(facts),
                plan=plan,
                stage=stage,
                episode=episode,
                result=result,
                stage_document=stage_document,
            )

    # Case 6: nothing is mechanically provable.
    return RecoveryDiagnosisResult(
        diagnosis="contradictory_evidence",
        facts=tuple(facts),
        plan=plan,
        stage=stage,
        episode=episode,
        result=result,
        stage_document=stage_document,
    )


def _repair_id(
    *,
    task_id: str,
    diagnosis: RepairDiagnosis,
    plan_revision: int,
    stage_id: str,
    evidence_facts: tuple[str, ...],
) -> str:
    payload = json.dumps(
        {
            "task_id": task_id,
            "diagnosis": diagnosis,
            "plan_revision": plan_revision,
            "stage_id": stage_id,
            "evidence_facts": list(evidence_facts),
        },
        ensure_ascii=False,
        sort_keys=True,
    ).encode("utf-8")
    return f"VRREP-{hashlib.sha256(payload).hexdigest()}"


def _planned_actions(
    diagnosis: RepairDiagnosis,
) -> tuple[str, ...]:
    """The action plan for a diagnosis, derived before any mutation."""

    plans: dict[RepairDiagnosis, tuple[str, ...]] = {
        "preflight_failure_no_launch": (
            "release misdirected recovery pointer",
            "re-escalate to HUMAN_REQUIRED("
            "verification_infrastructure_unresolved)",
        ),
        "terminal_replay_already_applied": (
            "release stale recovery pointer",
            "restore ordinary routing from completed PLAN progress",
        ),
        "terminal_result_not_applied": (
            "apply the trusted terminal result to the episode ledger "
            "where mechanically recordable",
            "release recovery pointer",
            "apply PLAN progress from the persisted STAGE_RESULT",
        ),
        "launched_attempt_safe_rerun": (
            "rerun the bounded verification recovery",
            "apply PLAN progress from the persisted STAGE_RESULT",
        ),
        "stale_or_orphaned_episode": (
            "release stale/orphaned recovery pointer",
            "execute the current verification definition and "
            "persist one bound result",
            "apply PLAN progress from the persisted STAGE_RESULT",
        ),
    }
    return plans[diagnosis]


def _execution_journal_path(
    task_directory: Path,
    repair_id: str,
) -> Path:
    return (
        _repair_directory(task_directory)
        / f"{repair_id}.journal.json"
    )


def _save_execution_journal(
    task_directory: Path,
    *,
    repair_id: str,
    phase: str,
    executed_actions: tuple[str, ...],
    verification_status: str | None,
) -> dict[str, object]:
    """Persist the durable phase marker atomically (C4).

    The shared ``atomic_write_json`` primitive (fsync +
    ``os.replace``) guarantees a crash before the replace leaves the
    prior valid phase and a crash after it exposes the new one; a
    torn or truncated journal is never an outcome of this writer.
    """

    from long_agent_orchestrator.runtime_json import (
        atomic_write_json,
    )

    payload: dict[str, object] = {
        "phase": phase,
        "executed_actions": list(executed_actions),
        "verification_status": verification_status,
        "updated_at": _utc_now_iso(),
    }
    target = _execution_journal_path(task_directory, repair_id)
    atomic_write_json(target, payload)
    return payload


def _load_execution_journal(
    task_directory: Path,
    repair_id: str,
) -> dict[str, object] | None:
    target = _execution_journal_path(task_directory, repair_id)
    if not target.is_file():
        return None
    try:
        loaded = json.loads(
            target.read_text(encoding="utf-8")
        )
    except json.JSONDecodeError:
        return None
    return loaded if isinstance(loaded, dict) else None


def _release_pointer(
    state: AutonomousState,
    *,
    keep_requirement: bool = False,
) -> None:
    state.verification_recovery_required = keep_requirement
    state.verification_recovery_episode_id = None


def _restore_routing(state: AutonomousState) -> None:
    """Restore ordinary routing after pointer release."""

    restored = restore_human_required_source_state(state)
    for field_name in AutonomousState.model_fields:
        setattr(
            state,
            field_name,
            getattr(restored, field_name),
        )
    state.status = "paused"
    state.failure_kind = None
    state.last_error = None
    if all_plan_stages_completed(
        load_autonomous_plan(
            Path(state.repository_path),
            expected_task_id=state.task_id,
        )
    ):
        state.handoff_ready = False
        state.last_stage_result = "plan_exhausted"
    else:
        state.handoff_ready = True
        state.last_stage_result = "stage_complete"


def _escalate_unresolved(
    state: AutonomousState,
    task_directory: Path,
    *,
    detail: str,
) -> None:
    state.status = "paused"
    state.handoff_ready = False
    state.failure_kind = None
    state.failure_signal_provenance = None
    state.last_stage_result = (
        "verification_infrastructure_unresolved"
    )
    state.last_plan_error = detail
    state.last_error = detail
    state.verification_recovery_required = False
    state.verification_recovery_episode_id = None

    escalated = enter_human_required(
        state,
        reason="verification_infrastructure_unresolved",
        detail=detail,
    )
    for field_name in AutonomousState.model_fields:
        setattr(
            state,
            field_name,
            getattr(escalated, field_name),
        )
    save_autonomous_state(state, task_directory)


def _persist_choice_request(
    *,
    state: AutonomousState,
    task_directory: Path,
    contradictions: tuple[str, ...],
) -> None:
    request = VerificationRecoveryChoiceRequest(
        task_id=state.task_id,
        created_at=_utc_now_iso(),
        contradictions=contradictions,
        decision_required=(
            "Decide which durable artifact is authoritative (the "
            "recovery episode ledger, verification-result.json, or "
            "PLAN runtime state), repair it out of band, and resume; "
            "no automatic resolution exists for contradictory "
            "evidence."
        ),
    )
    target = verification_recovery_choice_request_path(
        task_directory
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(
            request.model_dump(mode="json"),
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def _apply_progress_from_stage_result(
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
    from long_agent_orchestrator.autonomous_plan import (
        save_plan_runtime_snapshot,
    )
    from long_agent_orchestrator.autonomous_plan_runtime import (
        apply_plan_progress,
    )

    # Shared incident fix: pin the authoritative PLAN as the runtime
    # source. A missing snapshot would classify this recovery-path
    # progress application as a first-call bootstrap and run the
    # lifetime PLAN through normalize_bootstrap_plan — rejecting a
    # document grown past the bootstrap-only stage bound or
    # resetting its runtime history.
    save_plan_runtime_snapshot(
        task_directory,
        load_autonomous_plan(
            repository_path,
            expected_task_id=state.task_id,
        ),
    )
    apply_plan_progress(
        state=state,
        repository_path=repository_path,
        task_directory=task_directory,
        stage_result=stage_result,
        stage_document=stage_document,
    )


@dataclass(frozen=True, slots=True)
class VerificationRecoveryRepairResult:
    """Outcome of one mechanical reconstruction."""

    record: VerificationRecoveryRepairRecord
    state: AutonomousState
    choice_required: bool
    replayed: bool
    executed_actions: tuple[str, ...] = ()
    verification_status: str | None = None


def repair_verification_recovery_state(
    *,
    state: AutonomousState,
    task_directory: Path,
    repository_path: Path,
) -> VerificationRecoveryRepairResult:
    """Reconstruct one invalid verification recovery state.

    Repeated repair is idempotent: a converged task no longer matches
    the escalation gate and reports the persisted repair as a replay.
    Every mutation is preceded by the immutable audit record and uses
    only the durable evidence of the diagnosis.
    """

    if (
        state.status != "human_required"
        or state.human_required_reason
        != "verification_recovery_state_invalid"
    ):
        records = (
            load_verification_recovery_repair_records(
                task_directory
            )
        )
        if records:
            last = records[-1]
            journal = _load_execution_journal(
                task_directory,
                last.repair_id,
            )
            raw_actions: object = (
                journal.get("executed_actions", ())
                if journal
                else ()
            )
            executed: tuple[str, ...] = tuple(
                item
                for item in (
                    raw_actions
                    if isinstance(raw_actions, list)
                    else []
                )
                if isinstance(item, str)
            )
            raw_status: object = (
                journal.get("verification_status")
                if journal
                else None
            )
            status = (
                raw_status if isinstance(raw_status, str) else None
            )
            return VerificationRecoveryRepairResult(
                record=last,
                state=state,
                choice_required=(
                    last.diagnosis
                    == "contradictory_evidence"
                ),
                replayed=True,
                executed_actions=executed,
                verification_status=status,
            )
        raise VerificationRecoveryRepairError(
            "autonomous-repair-verification-recovery requires "
            "HUMAN_REQUIRED(verification_recovery_state_invalid), "
            f"got status={state.status!r}, reason="
            f"{state.human_required_reason!r}"
        )

    diagnosis_result = diagnose_verification_recovery_state(
        state=state,
        task_directory=task_directory,
        repository_path=repository_path,
    )
    if not isinstance(
        diagnosis_result,
        RecoveryDiagnosisResult,
    ):
        raise VerificationRecoveryRepairError(
            "; ".join(diagnosis_result)
        )

    diagnosis = diagnosis_result.diagnosis
    stage = diagnosis_result.stage
    episode = diagnosis_result.episode

    if diagnosis == "contradictory_evidence":
        _persist_choice_request(
            state=state,
            task_directory=task_directory,
            contradictions=diagnosis_result.facts,
        )
        detail = (
            "Contradictory verification recovery evidence requires a "
            "structured human choice; see "
            f"{_CHOICE_REQUEST_FILENAME}."
        )
        record = VerificationRecoveryRepairRecord(
            repair_id=_repair_id(
                task_id=state.task_id,
                diagnosis=diagnosis,
                plan_revision=diagnosis_result.plan.revision,
                stage_id=stage.stage_id,
                evidence_facts=diagnosis_result.facts,
            ),
            task_id=state.task_id,
            diagnosis=diagnosis,
            plan_revision=diagnosis_result.plan.revision,
            stage_id=stage.stage_id,
            pointer_episode_id=(
                state.verification_recovery_episode_id
            ),
            episode_status=(
                None if episode is None else episode.status
            ),
            evidence_facts=diagnosis_result.facts,
            actions=(
                "persisted structured human-choice request",
                "kept HUMAN_REQUIRED(verification_recovery_state_invalid)",
            ),
            applied_at=_utc_now_iso(),
        )
        save_verification_recovery_repair_record(
            task_directory,
            record,
        )
        return VerificationRecoveryRepairResult(
            record=record,
            state=state,
            choice_required=True,
            replayed=False,
        )

    # F4: the deterministic immutable intent record lands BEFORE any
    # authoritative mutation; the executed facts and durable phase
    # markers live in the mutable journal so an injected crash
    # resumes onto the same identity. A prior transaction whose
    # journal never reached "converged" is resumed: its already-done
    # durable writes (ledger record, verification execution) are
    # skipped, so replay never re-executes a verification whose
    # result is already durable and never duplicates audit.
    prior_records = (
        load_verification_recovery_repair_records(
            task_directory
        )
    )
    last_record = (
        prior_records[-1] if prior_records else None
    )
    resume_journal = (
        _load_execution_journal(
            task_directory,
            last_record.repair_id,
        )
        if last_record is not None
        else None
    )
    resumable = (
        last_record is not None
        and resume_journal is not None
        and resume_journal.get("phase") != "converged"
        and last_record.task_id == state.task_id
        and last_record.stage_id == stage.stage_id
        and last_record.plan_revision
        == diagnosis_result.plan.revision
        and last_record.diagnosis
        != "contradictory_evidence"
    )
    if resumable and last_record is not None:
        record = last_record
    else:
        planned = _planned_actions(diagnosis)
        record = VerificationRecoveryRepairRecord(
            repair_id=_repair_id(
                task_id=state.task_id,
                diagnosis=diagnosis,
                plan_revision=diagnosis_result.plan.revision,
                stage_id=stage.stage_id,
                evidence_facts=diagnosis_result.facts,
            ),
            task_id=state.task_id,
            diagnosis=diagnosis,
            plan_revision=diagnosis_result.plan.revision,
            stage_id=stage.stage_id,
            pointer_episode_id=(
                None if episode is None else episode.episode_id
            ),
            episode_status=(
                None if episode is None else episode.status
            ),
            evidence_facts=diagnosis_result.facts,
            actions=planned,
            verification_status=None,
            applied_at=_utc_now_iso(),
        )
        save_verification_recovery_repair_record(
            task_directory,
            record,
        )
    journaled_phase = (
        resume_journal.get("phase")
        if resumable and resume_journal is not None
        else None
    )
    completed_phase: str | None = (
        journaled_phase
        if isinstance(journaled_phase, str)
        else None
    )
    _save_execution_journal(
        task_directory,
        repair_id=record.repair_id,
        phase="intent",
        executed_actions=(),
        verification_status=None,
    )

    actions: list[str] = []
    verification_status: str | None = None

    if diagnosis == "preflight_failure_no_launch":
        _release_pointer(state)
        actions.append("released misdirected recovery pointer")
        detail = (
            f"{stage.stage_id} verification definition failed the "
            "canonical preflight and nothing was launched; the "
            "definition requires the verification-revision repair"
        )
        _escalate_unresolved(
            state,
            task_directory,
            detail=detail,
        )
        actions.append(
            "re-escalated to "
            "HUMAN_REQUIRED(verification_infrastructure_unresolved)"
        )
    elif diagnosis == "terminal_replay_already_applied":
        _release_pointer(state)
        actions.append("released stale recovery pointer")
        _restore_routing(state)
        actions.append(
            "restored ordinary routing from completed PLAN progress"
        )
        save_autonomous_state(state, task_directory)
    elif diagnosis == "terminal_result_not_applied":
        result = diagnosis_result.result
        assert result is not None
        if (
            episode is not None
            and episode.attempts
            and episode.attempts[-1].outcome == "running"
            and completed_phase != "ledger_recorded"
        ):
            try:
                record_verification_recovery_result(
                    task_directory=task_directory,
                    episode_id=episode.episode_id,
                    attempt_id=(
                        episode.attempts[-1].attempt_id
                    ),
                    result=result,
                    commands=stage.verification_commands,
                )
                actions.append(
                    "applied the trusted terminal result to the "
                    "episode ledger"
                )
                _save_execution_journal(
                    task_directory,
                    repair_id=record.repair_id,
                    phase="ledger_recorded",
                    executed_actions=tuple(actions),
                    verification_status=verification_status,
                )
            except VerificationRecoveryError as exc:
                actions.append(
                    "episode ledger not recordable (historical): "
                    f"{exc}"
                )
        elif episode is not None:
            actions.append(
                "episode ledger is terminal or unreserved; the "
                "trusted result stands as the current evidence"
            )
        _release_pointer(state)
        actions.append("released recovery pointer")
        stage_document = diagnosis_result.stage_document
        if stage_document is not None:
            _apply_progress_from_stage_result(
                state=state,
                task_directory=task_directory,
                repository_path=repository_path,
                stage_document=stage_document,
            )
            actions.append(
                "applied PLAN progress from the persisted "
                "STAGE_RESULT"
            )
        else:
            _restore_routing(state)
            actions.append(
                "restored routing (no STAGE_RESULT to apply)"
            )
        verification_status = getattr(
            result,
            "status",
            None,
        )
    elif diagnosis == "launched_attempt_safe_rerun":
        assert episode is not None
        if completed_phase == "verification_persisted":
            # Crash-resume: the bounded rerun already executed and its
            # result is durable, so the durable result is applied
            # without executing the provider command again.
            try:
                persisted = load_verification_result(
                    task_directory
                )
            except Exception as exc:
                raise VerificationRecoveryRepairError(
                    "resumed transaction cannot load the persisted "
                    f"verification result: {exc}"
                ) from exc
            verification_status = persisted.status
            actions.append(
                "resumed: the bounded recovery result was already "
                "persisted before the crash"
            )
            stage_document = diagnosis_result.stage_document
            if stage_document is not None:
                _apply_progress_from_stage_result(
                    state=state,
                    task_directory=task_directory,
                    repository_path=repository_path,
                    stage_document=stage_document,
                )
                actions.append(
                    "applied PLAN progress from the persisted "
                    "STAGE_RESULT"
                )
            else:
                _restore_routing(state)
                actions.append(
                    "restored routing (no STAGE_RESULT to apply)"
                )
        else:
            outcome = run_bounded_verification_recovery(
                task_directory=task_directory,
                episode_id=episode.episode_id,
                commands=stage.verification_commands,
                repository_path=repository_path,
            )
            _save_execution_journal(
                task_directory,
                repair_id=record.repair_id,
                phase="verification_persisted",
                executed_actions=tuple(actions),
                verification_status=verification_status,
            )
            if outcome.result is None:
                terminal = outcome.episode
                _release_pointer(
                    state,
                    keep_requirement=True,
                )
                state.verification_recovery_episode_id = (
                    terminal.episode_id
                )
                actions.append(
                    "bounded verification recovery rerun "
                    "terminated "
                    f"(status={terminal.status}, "
                    f"reason={terminal.terminal_reason})"
                )
                _escalate_unresolved(
                    state,
                    task_directory,
                    detail=(
                        f"{stage.stage_id} verification recovery "
                        "stopped "
                        f"(status={terminal.status}, "
                        f"reason={terminal.terminal_reason})"
                    ),
                )
                actions.append(
                    "re-escalated to HUMAN_REQUIRED("
                    "verification_infrastructure_unresolved)"
                )
            else:
                verification_status = outcome.result.status
                _release_pointer(state)
                actions.append(
                    "bounded verification recovery rerun resolved"
                )
                stage_document = (
                    diagnosis_result.stage_document
                )
                if stage_document is not None:
                    _apply_progress_from_stage_result(
                        state=state,
                        task_directory=task_directory,
                        repository_path=repository_path,
                        stage_document=stage_document,
                    )
                    actions.append(
                        "applied PLAN progress from the persisted "
                        "STAGE_RESULT"
                    )
                else:
                    _restore_routing(state)
                    actions.append(
                        "restored routing (no STAGE_RESULT to "
                        "apply)"
                    )
    elif diagnosis == "stale_or_orphaned_episode":
        stage_document = diagnosis_result.stage_document
        assert stage_document is not None
        _release_pointer(state)
        actions.append(
            "released stale/orphaned recovery pointer"
        )
        if completed_phase == "verification_persisted":
            # Crash-resume: the execution already happened and its
            # result is durable, so that one durable result is
            # applied without executing the provider command again.
            try:
                persisted = load_verification_result(
                    task_directory
                )
            except Exception as exc:
                raise VerificationRecoveryRepairError(
                    "resumed transaction cannot load the persisted "
                    f"verification result: {exc}"
                ) from exc
            verification_status = persisted.status
            actions.append(
                "resumed: the verification result was already "
                "persisted before the crash"
            )
        else:
            result = run_verification_commands(
                stage_id=stage.stage_id,
                commands=stage.verification_commands,
                repository_path=repository_path,
            )
            save_verification_result(task_directory, result)
            verification_status = result.status
            actions.append(
                "executed the current verification definition "
                "and persisted one bound result"
            )
            _save_execution_journal(
                task_directory,
                repair_id=record.repair_id,
                phase="verification_persisted",
                executed_actions=tuple(actions),
                verification_status=verification_status,
            )
        _apply_progress_from_stage_result(
            state=state,
            task_directory=task_directory,
            repository_path=repository_path,
            stage_document=stage_document,
        )
        actions.append(
            "applied PLAN progress from the persisted STAGE_RESULT"
        )
    else:  # pragma: no cover - diagnosis enum is closed
        raise VerificationRecoveryRepairError(
            f"unhandled diagnosis: {diagnosis}"
        )

    journal = _save_execution_journal(
        task_directory,
        repair_id=record.repair_id,
        phase="converged",
        executed_actions=tuple(actions),
        verification_status=verification_status,
    )
    return VerificationRecoveryRepairResult(
        record=record,
        state=state,
        choice_required=False,
        replayed=False,
        executed_actions=tuple(actions),
        verification_status=verification_status,
    )


__all__ = [
    "RecoveryDiagnosisResult",
    "RepairDiagnosis",
    "VerificationRecoveryChoiceRequest",
    "VerificationRecoveryRepairError",
    "VerificationRecoveryRepairRecord",
    "VerificationRecoveryRepairResult",
    "diagnose_verification_recovery_state",
    "load_verification_recovery_repair_records",
    "repair_verification_recovery_state",
    "save_verification_recovery_repair_record",
    "verification_recovery_choice_request_path",
]
