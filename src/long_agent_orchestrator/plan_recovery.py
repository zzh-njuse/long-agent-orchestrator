"""PLAN recovery, state reconciliation, and blocked-graph diagnosis.

R3 of the recovery reachability plan. Three Controller-owned
operations over the authoritative PLAN document and its state mirror:

1. ``reconcile_plan_state`` — valid PLAN/state mirrors that disagree.
   Authority is derived field-by-field from durable evidence: the
   immutable plan-revision history for the document itself, the PLAN
   for progress mirrors, the attempt/replay ledger for attempt
   counts, and Controller routing rules for continuation facts.
   Conflicting credible histories fail closed to a structured human
   choice.
2. ``recover_plan`` — missing, unparsable, or schema-invalid PLAN.
   Sources are preferred mechanically: the validated pre-call runtime
   snapshot, then the newest validated immutable revision (plan
   revision audit or repair application intent), then a bounded
   human-approved complete candidate document.
3. ``diagnose_blocked_graph`` — a valid incomplete PLAN with no ready
   stage is classified into its cause (blocked dependency on an
   exhausted stage, missing completion application, inconsistent
   stage status, state-pointer disagreement, or genuinely
   unsatisfiable) and routed to an admissible action: exhausted-stage
   revision, completion application, pointer reconciliation, or an
   explicit structured human choice.

Models never author anything here: every mutation is a mechanical
projection of durable evidence, preceded by an immutable audit record.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanError,
    AutonomousPlanJsonError,
    all_plan_stages_completed,
    load_autonomous_plan,
    load_plan_runtime_snapshot,
    save_autonomous_plan,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    save_autonomous_state,
)
from long_agent_orchestrator.plan_revision_audit import (
    PlanRevisionAuditRecord,
    plan_revision_audit_directory,
)
from long_agent_orchestrator.repair_request import (
    list_repair_requests,
)
from long_agent_orchestrator.stage_attempt_budget import (
    escalate_stage_development_blocked,
)
from long_agent_orchestrator.stage_result import (
    StageResultJsonError,
    StageResultSchemaError,
    load_stage_result,
)
from long_agent_orchestrator.verification import (
    load_verification_result,
)

SCHEMA_VERSION = 1

_HISTORY_DIRECTORY = "plan-recovery-history"
_CHOICE_REQUEST_FILENAME = "plan-recovery-choice-request.json"

PlanHealth = Literal[
    "valid",
    "missing",
    "unparsable",
    "schema_invalid",
]

GraphCause = Literal[
    "blocked_dependency_exhausted",
    "missing_completion_application",
    "inconsistent_stage_status",
    "state_pointer_disagreement",
    "genuinely_unsatisfiable",
    "no_cause_found",
]


class PlanRecoveryError(ValueError):
    """A PLAN recovery or reconciliation request is invalid."""


class PlanRecoveryChoiceRequest(BaseModel):
    """Structured human-choice request for conflicting histories."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: int = SCHEMA_VERSION
    task_id: str = Field(min_length=1)
    created_at: str = Field(min_length=1)
    contradictions: tuple[str, ...] = Field(min_length=1)
    decision_required: str = Field(min_length=1)


class PlanRecoveryRecord(BaseModel):
    """Immutable audit of one PLAN recovery / reconciliation action."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: int = SCHEMA_VERSION
    record_id: str = Field(min_length=1)
    task_id: str = Field(min_length=1)
    operation: Literal[
        "recover_plan",
        "reconcile_plan_state",
        "diagnose_blocked_graph",
    ]
    outcome: str = Field(min_length=1)
    authority_facts: tuple[str, ...] = Field(min_length=1)
    applied_at: str = Field(min_length=1)


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _history_path(
    task_directory: Path,
    record_id: str,
) -> Path:
    return task_directory / _HISTORY_DIRECTORY / f"{record_id}.json"


def _save_record(
    task_directory: Path,
    record: PlanRecoveryRecord,
) -> Path:
    target = _history_path(task_directory, record.record_id)
    if target.exists():
        existing = json.loads(
            target.read_text(encoding="utf-8")
        )
        if existing == record.model_dump(mode="json"):
            return target
        raise PlanRecoveryError(
            f"immutable plan-recovery record conflict: {target}"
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


def load_plan_recovery_records(
    task_directory: Path,
) -> tuple[PlanRecoveryRecord, ...]:
    directory = task_directory / _HISTORY_DIRECTORY
    if not directory.is_dir():
        return ()
    records: list[PlanRecoveryRecord] = []
    for path in sorted(directory.glob("*.json")):
        records.append(
            PlanRecoveryRecord.model_validate(
                json.loads(path.read_text(encoding="utf-8"))
            )
        )
    return tuple(records)


def plan_health(
    repository_path: Path,
    *,
    expected_task_id: str | None = None,
) -> tuple[PlanHealth, AutonomousPlanDocument | None, str | None]:
    """Classify the authoritative PLAN document's health."""

    try:
        plan = load_autonomous_plan(
            repository_path,
            expected_task_id=expected_task_id,
        )
        return "valid", plan, None
    except FileNotFoundError:
        return "missing", None, "PLAN.json does not exist"
    except AutonomousPlanJsonError as exc:
        return "unparsable", None, str(exc)
    except AutonomousPlanError as exc:
        return "schema_invalid", None, str(exc)


# ---------------------------------------------------------------------
# Durable revision-history sources
# ---------------------------------------------------------------------


def _load_revision_audits(
    task_directory: Path,
    task_id: str,
) -> list[PlanRevisionAuditRecord]:
    directory = plan_revision_audit_directory(task_directory)
    if not directory.is_dir():
        return []
    records: list[PlanRevisionAuditRecord] = []
    for path in sorted(directory.glob("*.json")):
        try:
            record = PlanRevisionAuditRecord.model_validate(
                json.loads(path.read_text(encoding="utf-8"))
            )
        except Exception:
            continue
        if record.task_id == task_id:
            records.append(record)
    records.sort(key=lambda item: item.resolved_at)
    return records


def _load_repair_intents(
    task_directory: Path,
    task_id: str,
) -> list[AutonomousPlanDocument]:
    from long_agent_orchestrator.repair_plan_application import (
        load_repair_plan_application,
    )

    plans: list[AutonomousPlanDocument] = []
    for repair_request in list_repair_requests(
        task_directory=task_directory,
        expected_task_id=task_id,
    ):
        try:
            application = load_repair_plan_application(
                task_directory=task_directory,
                repair_request_id=(
                    repair_request.repair_request_id
                ),
                expected_task_id=task_id,
            )
            candidate = application.intent.resulting_plan
        except Exception:
            continue
        plans.append(candidate)
    return plans


def _prior_revision_sources(
    task_directory: Path,
    task_id: str,
) -> list[tuple[str, AutonomousPlanDocument]]:
    """Validated immutable prior revisions, newest first."""

    sources: list[tuple[str, AutonomousPlanDocument]] = []

    for record in reversed(
        _load_revision_audits(task_directory, task_id)
    ):
        try:
            validated = AutonomousPlanDocument.model_validate(
                record.resulting_plan.model_dump(
                    mode="json"
                )
            )
            if validated.task_id == task_id:
                sources.append(
                    (
                        "plan-revision-history:"
                        f"{record.request_id}",
                        validated,
                    )
                )
        except Exception:
            continue

    for intent_plan in _load_repair_intents(
        task_directory,
        task_id,
    ):
        sources.append(
            ("repair-plan-application-intent", intent_plan)
        )

    sources.sort(
        key=lambda item: item[1].revision,
        reverse=True,
    )
    return sources


# ---------------------------------------------------------------------
# Operation 2: recover-plan
# ---------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PlanRecoveryResult:
    """Outcome of one recovery or reconciliation transaction."""

    record: PlanRecoveryRecord
    state: AutonomousState
    plan: AutonomousPlanDocument | None
    choice_required: bool
    detail: str


def _validate_candidate(
    payload_path: Path,
    task_id: str,
) -> AutonomousPlanDocument:
    try:
        raw = json.loads(
            payload_path.read_text(encoding="utf-8")
        )
    except (OSError, json.JSONDecodeError) as exc:
        raise PlanRecoveryError(
            f"candidate PLAN is not readable JSON: {exc}"
        ) from exc
    try:
        candidate = AutonomousPlanDocument.model_validate(
            raw
        )
    except Exception as exc:
        raise PlanRecoveryError(
            f"candidate PLAN fails the strict schema: {exc}"
        ) from exc
    if candidate.task_id != task_id:
        raise PlanRecoveryError(
            "candidate PLAN task_id "
            f"{candidate.task_id!r} does not match the task "
            f"{task_id!r}"
        )
    return candidate


def _record_id(
    *,
    task_id: str,
    operation: str,
    outcome: str,
    authority_facts: tuple[str, ...],
) -> str:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
    return f"{operation}-{stamp}"


def _ledger_attempt_lower_bounds(
    task_directory: Path,
) -> dict[str, int]:
    """Attempt lower bounds provable from the recovery ledger."""

    from long_agent_orchestrator.verification_recovery import (
        load_verification_recovery_document,
    )

    try:
        ledger = load_verification_recovery_document(task_directory)
    except Exception:
        return {}
    bounds: dict[str, int] = {}
    for episode in ledger.episodes:
        stage_id = episode.identity.stage_id
        attempt = episode.identity.development_attempt
        bounds[stage_id] = max(
            bounds.get(stage_id, 0),
            attempt,
        )
    return bounds


def _adopt_ledger_attempt_bounds(
    plan: AutonomousPlanDocument,
    ledger_attempts: dict[str, int],
) -> None:
    """Conservatively adopt ledger attempt lower bounds in place."""

    changed = False
    for stage in plan.stages:
        lower = ledger_attempts.get(stage.stage_id, 0)
        if lower > stage.attempts:
            stage.attempts = lower
            changed = True
    if changed:
        AutonomousPlanDocument.model_validate(
            plan.model_dump(mode="json")
        )


def _history_reset_reason(
    plan: AutonomousPlanDocument,
    *,
    provable_completed: int,
    ledger_attempts: dict[str, int],
) -> str | None:
    """Why a candidate would reset mechanically provable history."""

    completed = [
        stage
        for stage in plan.stages
        if stage.status == "completed"
    ]
    if len(completed) < provable_completed:
        return (
            f"resets provable completion history: {len(completed)} "
            f"completed stages vs {provable_completed} provable"
        )
    for stage in plan.stages:
        lower = ledger_attempts.get(stage.stage_id, 0)
        if stage.attempts < lower:
            return (
                f"resets {stage.stage_id} attempts to "
                f"{stage.attempts} below the ledger-provable bound "
                f"{lower}"
            )
    return None


def _preserve_damaged_plan(
    repository_path: Path,
    task_directory: Path,
    *,
    health: PlanHealth,
) -> str:
    """Preserve the damaged PLAN bytes or the absence fact."""

    from long_agent_orchestrator.autonomous_plan import (
        autonomous_plan_path,
    )

    evidence_dir = task_directory / "plan-recovery-evidence"
    evidence_dir.mkdir(parents=True, exist_ok=True)
    path = autonomous_plan_path(repository_path)
    if health == "missing" or not path.exists():
        marker = evidence_dir / "damaged-plan-absent.json"
        marker.write_text(
            json.dumps(
                {
                    "task_id_note": "PLAN.json was absent before "
                    "recovery",
                    "preserved_at": _utc_now_iso(),
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        return "plan-recovery-evidence/damaged-plan-absent.json"
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    target = (
        evidence_dir / f"damaged-plan-{digest[:12]}.json"
    )
    if not target.exists():
        target.write_bytes(path.read_bytes())
    return f"plan-recovery-evidence/{target.name}"


def recover_plan(
    *,
    state: AutonomousState,
    task_directory: Path,
    repository_path: Path,
    candidate_path: Path | None = None,
    approve_candidate: bool = False,
) -> PlanRecoveryResult:
    """Recover a missing, unparsable, or schema-invalid PLAN.

    Preference order: validated pre-call runtime snapshot, newest
    validated immutable prior revision, then a bounded human-approved
    candidate. The recovered document preserves every runtime field of
    its source; the state mirrors are re-derived from it.
    """

    health, plan, reason = plan_health(
        repository_path,
        expected_task_id=state.task_id,
    )

    if health == "valid" and plan is not None:
        if not all_plan_stages_completed(plan):
            # A valid incomplete PLAN blocked with no ready stage is a
            # graph-diagnosis problem, not a document-recovery one.
            return resolve_blocked_graph(
                state=state,
                task_directory=task_directory,
                repository_path=repository_path,
            )
        raise PlanRecoveryError(
            "the authoritative PLAN is valid and complete; use "
            "autonomous-reconcile-plan-state for mirror disagreements"
        )

    snapshot = load_plan_runtime_snapshot(task_directory)
    snapshot_valid = False
    if snapshot is not None:
        try:
            AutonomousPlanDocument.model_validate(
                snapshot.model_dump(mode="json")
            )
            snapshot_valid = (
                snapshot.task_id == state.task_id
            )
        except Exception:
            snapshot_valid = False

    from long_agent_orchestrator.verification_definition_admission import (
        preflight_plan_verification_definitions,
    )

    # F3: provable history from durable Controller-written records —
    # the state mirror's completed count and the recovery ledger's
    # attempt lower bounds. A recovery source may never drop below a
    # mechanically provable fact.
    provable_completed = state.completed_plan_stages
    ledger_attempts = _ledger_attempt_lower_bounds(task_directory)

    admission_failures: list[str] = []

    def _source_admissible(
        source_plan: AutonomousPlanDocument,
        source_name: str,
        *,
        strict_history: bool,
    ) -> tuple[bool, str | None]:
        failure = preflight_plan_verification_definitions(
            source_plan,
            repository_path=repository_path,
        )
        if failure is not None:
            return (
                False,
                f"{source_name} fails canonical verification "
                f"admission ({failure.category}): "
                f"{failure.reason}",
            )
        if strict_history:
            reset = _history_reset_reason(
                source_plan,
                provable_completed=provable_completed,
                ledger_attempts=ledger_attempts,
            )
            if reset is not None:
                return (False, f"{source_name} {reset}")
        else:
            # Mechanical sources conservatively adopt ledger attempt
            # lower bounds (budgets may only shrink).
            _adopt_ledger_attempt_bounds(
                source_plan,
                ledger_attempts,
            )
        return (True, None)

    chosen: tuple[str, AutonomousPlanDocument] | None = None
    if snapshot_valid and snapshot is not None:
        ok, why = _source_admissible(
            snapshot,
            "plan runtime snapshot",
            strict_history=False,
        )
        if ok:
            chosen = ("plan runtime snapshot", snapshot)
        elif why is not None:
            admission_failures.append(why)

    if chosen is None:
        for source_name, source_plan in _prior_revision_sources(
            task_directory,
            state.task_id,
        ):
            ok, why = _source_admissible(
                source_plan,
                source_name,
                strict_history=False,
            )
            if ok:
                chosen = (source_name, source_plan)
                break
            if why is not None:
                admission_failures.append(why)

    if chosen is None and candidate_path is not None:
        if not approve_candidate:
            raise PlanRecoveryError(
                "a human-supplied candidate PLAN requires explicit "
                "--approve"
            )
        candidate = _validate_candidate(
            candidate_path,
            state.task_id,
        )
        ok, why = _source_admissible(
            candidate,
            "human-approved candidate",
            strict_history=True,
        )
        if not ok:
            # --approve plus an arbitrary file is insufficient: a
            # candidate that resets provable history or carries a
            # forbidden verification definition is rejected outright.
            raise PlanRecoveryError(why or "candidate is inadmissible")
        chosen = ("human-approved candidate", candidate)

    if chosen is None:
        contradictions = [
            f"PLAN.json health: {health} ({reason})",
            "no admissible snapshot, prior immutable revision, or "
            "approved candidate is available",
        ]
        contradictions.extend(admission_failures)
        request = PlanRecoveryChoiceRequest(
            task_id=state.task_id,
            created_at=_utc_now_iso(),
            contradictions=tuple(contradictions),
            decision_required=(
                "Supply a complete candidate PLAN document that "
                "passes canonical verification admission and "
                "preserves every mechanically provable completed "
                "stage, attempt lower bound, and completion record, "
                "then approve it explicitly."
            ),
        )
        target = (
            task_directory / _CHOICE_REQUEST_FILENAME
        )
        target.write_text(
            json.dumps(
                request.model_dump(mode="json"),
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        record = PlanRecoveryRecord(
            record_id=_record_id(
                task_id=state.task_id,
                operation="recover_plan",
                outcome="choice_required",
                authority_facts=request.contradictions,
            ),
            task_id=state.task_id,
            operation="recover_plan",
            outcome="choice_required",
            authority_facts=request.contradictions,
            applied_at=_utc_now_iso(),
        )
        _save_record(task_directory, record)
        return PlanRecoveryResult(
            record=record,
            state=state,
            plan=None,
            choice_required=True,
            detail=(
                "No admissible recovery source exists; a structured "
                "human choice is required."
            ),
        )

    source_name, recovered = chosen

    # F3: preserve the damaged PLAN bytes (or the absence fact)
    # before any replacement.
    damaged_reference = _preserve_damaged_plan(
        repository_path,
        task_directory,
        health=health,
    )

    save_autonomous_plan(repository_path, recovered)

    mirror_plan_into_state(state, recovered)

    state.status = "paused"
    state.failure_kind = None
    state.last_error = None
    save_autonomous_state(state, task_directory)

    facts = (
        f"PLAN.json health before recovery: {health} ({reason})",
        f"recovery source: {source_name}",
        f"recovered revision: {recovered.revision}",
        f"damaged PLAN preserved as {damaged_reference}",
        "canonical verification admission passed for the recovered "
        "document",
    )
    record = PlanRecoveryRecord(
        record_id=_record_id(
            task_id=state.task_id,
            operation="recover_plan",
            outcome="recovered",
            authority_facts=facts,
        ),
        task_id=state.task_id,
        operation="recover_plan",
        outcome="recovered",
        authority_facts=facts,
        applied_at=_utc_now_iso(),
    )
    _save_record(task_directory, record)
    return PlanRecoveryResult(
        record=record,
        state=state,
        plan=recovered,
        choice_required=False,
        detail=(
            f"PLAN recovered from {source_name} at revision "
            f"{recovered.revision}."
        ),
    )


def mirror_plan_into_state(
    state: AutonomousState,
    plan: AutonomousPlanDocument,
) -> None:
    state.plan_revision = plan.revision
    state.plan_stage_count = len(plan.stages)
    completed = sum(
        1
        for stage in plan.stages
        if stage.status == "completed"
    )
    state.completed_plan_stages = completed
    in_progress = next(
        (
            stage
            for stage in plan.stages
            if stage.status == "in_progress"
        ),
        None,
    )
    state.current_plan_stage_id = (
        None if in_progress is None else in_progress.stage_id
    )
    state.current_plan_stage_title = (
        None if in_progress is None else in_progress.title
    )


# ---------------------------------------------------------------------
# Operation 1: reconcile-plan-state
# ---------------------------------------------------------------------


def reconcile_plan_state(
    *,
    state: AutonomousState,
    task_directory: Path,
    repository_path: Path,
) -> PlanRecoveryResult:
    """Reconcile valid PLAN/state mirrors that disagree.

    Field-level authority: the immutable revision history owns the
    document (a stale on-disk PLAN is restored from the newest
    approved revision); the PLAN owns progress mirrors; the
    attempt/replay ledger owns lower bounds on attempts; Controller
    routing rules own continuation facts. Conflicting credible
    histories fail closed to a structured human choice.
    """

    health, plan, reason = plan_health(
        repository_path,
        expected_task_id=state.task_id,
    )
    if health != "valid" or plan is None:
        raise PlanRecoveryError(
            f"the authoritative PLAN is not valid ({health}: "
            f"{reason}); use autonomous-recover-plan"
        )

    facts: list[str] = []
    authorities: list[str] = []
    contradictions: list[str] = []

    audits = _load_revision_audits(
        task_directory,
        state.task_id,
    )
    latest_audit = audits[-1] if audits else None

    if state.plan_revision != plan.revision:
        if (
            latest_audit is not None
            and latest_audit.resulting_plan.revision
            == state.plan_revision
            and plan.revision < state.plan_revision
        ):
            # The on-disk PLAN regressed below an approved revision:
            # the immutable history is authoritative.
            try:
                restored = (
                    AutonomousPlanDocument.model_validate(
                        latest_audit.resulting_plan.model_dump(
                            mode="json"
                        )
                    )
                )
            except Exception as exc:
                contradictions.append(
                    "revision history is not restorable: "
                    f"{exc}"
                )
            else:
                save_autonomous_plan(repository_path, restored)
                plan = restored
                authorities.append(
                    "PLAN document restored from immutable "
                    f"revision history (audit {latest_audit.request_id})"
                )
        elif plan.revision > state.plan_revision:
            if (
                latest_audit is not None
                and latest_audit.resulting_plan == plan
            ):
                authorities.append(
                    "state revision mirror updated to the "
                    "history-backed PLAN revision"
                )
            else:
                contradictions.append(
                    "PLAN revision advanced beyond the state mirror "
                    f"({plan.revision} > {state.plan_revision}) with "
                    "no approving revision-history record"
                )
        else:
            contradictions.append(
                "state revision mirror and PLAN revision disagree "
                f"({state.plan_revision} vs {plan.revision}) with no "
                "mechanical authority"
            )

    facts.append(
        f"PLAN revision {plan.revision}, state mirror "
        f"{state.plan_revision}"
    )

    # Attempt lower bounds from the attempt/replay ledger.
    from long_agent_orchestrator.verification_recovery import (
        VerificationRecoveryNotFoundError,
        load_verification_recovery_document,
    )

    try:
        ledger = load_verification_recovery_document(
            task_directory
        )
    except VerificationRecoveryNotFoundError:
        ledger = None
    except Exception as exc:
        contradictions.append(
            f"attempt/replay ledger is unreadable: {exc}"
        )
        ledger = None

    if ledger is not None:
        updated = plan.model_copy(deep=True)
        for episode in ledger.episodes:
            for candidate in updated.stages:
                if (
                    candidate.stage_id
                    == episode.identity.stage_id
                    and candidate.attempts
                    < episode.identity.development_attempt
                ):
                    candidate.attempts = (
                        episode.identity.development_attempt
                    )
                    authorities.append(
                        f"{candidate.stage_id} attempts raised to "
                        f"{candidate.attempts} from the recovery "
                        "episode ledger"
                    )
        if authorities or updated != plan:
            plan = AutonomousPlanDocument.model_validate(
                updated.model_dump(mode="json")
            )
            save_autonomous_plan(repository_path, plan)

    if contradictions:
        request = PlanRecoveryChoiceRequest(
            task_id=state.task_id,
            created_at=_utc_now_iso(),
            contradictions=tuple(contradictions),
            decision_required=(
                "Conflicting credible PLAN/state histories require an "
                "explicit human decision about which durable artifact "
                "is authoritative; no mechanical derivation exists."
            ),
        )
        (
            task_directory / _CHOICE_REQUEST_FILENAME
        ).write_text(
            json.dumps(
                request.model_dump(mode="json"),
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        record = PlanRecoveryRecord(
            record_id=_record_id(
                task_id=state.task_id,
                operation="reconcile_plan_state",
                outcome="choice_required",
                authority_facts=tuple(
                    facts + contradictions
                ),
            ),
            task_id=state.task_id,
            operation="reconcile_plan_state",
            outcome="choice_required",
            authority_facts=tuple(
                facts + contradictions
            ),
            applied_at=_utc_now_iso(),
        )
        _save_record(task_directory, record)
        return PlanRecoveryResult(
            record=record,
            state=state,
            plan=plan,
            choice_required=True,
            detail="; ".join(contradictions),
        )

    # Mechanical mirror convergence: the PLAN owns the mirrors.
    before = (
        state.plan_revision,
        state.plan_stage_count,
        state.completed_plan_stages,
        state.current_plan_stage_id,
    )
    mirror_plan_into_state(state, plan)
    if before != (
        state.plan_revision,
        state.plan_stage_count,
        state.completed_plan_stages,
        state.current_plan_stage_id,
    ):
        authorities.append(
            "state progress mirrors re-derived from the PLAN"
        )

    # Routing facts follow the PLAN's actual progress.
    if all_plan_stages_completed(plan):
        state.handoff_ready = False
        state.last_stage_result = "plan_exhausted"
    else:
        state.handoff_ready = True
        state.last_stage_result = "stage_complete"
    state.status = "paused"
    state.failure_kind = None
    state.last_error = None
    save_autonomous_state(state, task_directory)

    outcome_facts = tuple(facts + authorities) or (
        "mirrors already agreed",
    )
    record = PlanRecoveryRecord(
        record_id=_record_id(
            task_id=state.task_id,
            operation="reconcile_plan_state",
            outcome="reconciled",
            authority_facts=outcome_facts,
        ),
        task_id=state.task_id,
        operation="reconcile_plan_state",
        outcome="reconciled",
        authority_facts=outcome_facts,
        applied_at=_utc_now_iso(),
    )
    _save_record(task_directory, record)
    return PlanRecoveryResult(
        record=record,
        state=state,
        plan=plan,
        choice_required=False,
        detail="; ".join(authorities)
        or "PLAN and state mirrors already agree.",
    )


# ---------------------------------------------------------------------
# Operation 3: blocked-graph diagnosis
# ---------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class GraphDiagnosis:
    """Cause classification and routed disposition for a blocked graph."""

    cause: GraphCause
    stage_id: str | None
    facts: tuple[str, ...]
    routed_action: str


def diagnose_blocked_graph(
    plan: AutonomousPlanDocument,
    *,
    state: AutonomousState,
    task_directory: Path,
    repository_path: Path,
) -> GraphDiagnosis:
    """Classify why a valid incomplete PLAN has no ready stage.

    Dependencies may only reference earlier stages (schema-enforced),
    so cycles are unrepresentable; the mechanical causes are the ones
    the durable artifacts can prove.
    """

    stages = {stage.stage_id: stage for stage in plan.stages}
    in_progress = [
        stage
        for stage in plan.stages
        if stage.status == "in_progress"
    ]
    blocked = [
        stage
        for stage in plan.stages
        if stage.status == "blocked"
    ]
    pending = [
        stage
        for stage in plan.stages
        if stage.status == "pending"
    ]

    # A live in-progress stage with no state pointer is a mirror
    # disagreement, not a graph fault.
    if in_progress and state.current_plan_stage_id is None:
        return GraphDiagnosis(
            cause="state_pointer_disagreement",
            stage_id=in_progress[0].stage_id,
            facts=(
                f"{in_progress[0].stage_id} is in_progress but the "
                "state carries no current stage pointer",
            ),
            routed_action="reconcile-plan-state",
        )

    # A blocked stage that still owns budget is an inconsistent mark.
    for stage in blocked:
        if stage.attempts < stage.max_attempts:
            return GraphDiagnosis(
                cause="inconsistent_stage_status",
                stage_id=stage.stage_id,
                facts=(
                    f"{stage.stage_id} is blocked with attempts "
                    f"{stage.attempts}/{stage.max_attempts}; "
                    "Controller-written blocked marks require an "
                    "exhausted budget",
                ),
                routed_action="restore-pending-and-resume",
            )

    # A pending stage whose terminal verification already passed is a
    # missing completion application.
    try:
        result = load_verification_result(task_directory)
    except Exception:
        result = None
    if result is not None and result.passed:
        for stage in pending:
            planned = [
                command.command
                for command in result.commands
            ]
            if (
                result.stage_id == stage.stage_id
                and planned == list(
                    stage.verification_commands
                )
            ):
                return GraphDiagnosis(
                    cause=(
                        "missing_completion_application"
                    ),
                    stage_id=stage.stage_id,
                    facts=(
                        f"a terminal passed verification result "
                        f"covers {stage.stage_id} but the stage is "
                        "still pending",
                    ),
                    routed_action="apply-completion",
                )

    # Any non-complete dependency blocks its dependents; if that
    # dependency is exhausted, the exhausted-stage revision owns it.
    for stage in pending:
        for dependency in stage.dependencies:
            dep = stages.get(dependency)
            if dep is None or dep.status == "completed":
                continue
            if (
                dep.status == "blocked"
                and dep.attempts >= dep.max_attempts
            ) or (
                dep.status == "in_progress"
                and dep.attempts >= dep.max_attempts
            ):
                return GraphDiagnosis(
                    cause="blocked_dependency_exhausted",
                    stage_id=dep.stage_id,
                    facts=(
                        f"{stage.stage_id} waits on "
                        f"{dep.stage_id}, whose Development budget "
                        f"is exhausted ({dep.attempts}/"
                        f"{dep.max_attempts})",
                    ),
                    routed_action="revise-plan-exhausted-stage",
                )
            return GraphDiagnosis(
                cause=(
                    "genuinely_unsatisfiable"
                    if dep.status == "blocked"
                    else "state_pointer_disagreement"
                ),
                stage_id=dep.stage_id,
                facts=(
                    f"{stage.stage_id} waits on {dep.stage_id} "
                    f"({dep.status})",
                ),
                routed_action="human-choice"
                if dep.status == "blocked"
                else "resume-current-stage",
            )

    return GraphDiagnosis(
        cause="no_cause_found",
        stage_id=None,
        facts=(
            f"{len(pending)} pending, {len(in_progress)} "
            f"in-progress, {len(blocked)} blocked stages; no "
            "mechanical cause identified",
        ),
        routed_action="human-choice",
    )


def resolve_blocked_graph(
    *,
    state: AutonomousState,
    task_directory: Path,
    repository_path: Path,
) -> PlanRecoveryResult:
    """Diagnose a blocked graph and execute its mechanical routing."""

    health, plan, reason = plan_health(
        repository_path,
        expected_task_id=state.task_id,
    )
    if health != "valid" or plan is None:
        raise PlanRecoveryError(
            f"the authoritative PLAN is not valid ({health}: "
            f"{reason}); use autonomous-recover-plan"
        )

    diagnosis = diagnose_blocked_graph(
        plan,
        state=state,
        task_directory=task_directory,
        repository_path=repository_path,
    )

    facts = list(diagnosis.facts)
    outcome: str = diagnosis.cause

    if (
        diagnosis.cause
        == "state_pointer_disagreement"
    ):
        mirror_plan_into_state(state, plan)
        state.status = "paused"
        state.handoff_ready = True
        state.last_stage_result = "stage_complete"
        state.failure_kind = None
        state.last_error = None
        save_autonomous_state(state, task_directory)
        facts.append(
            "state pointer reconciled to the in-progress stage"
        )
    elif diagnosis.cause == "inconsistent_stage_status":
        assert diagnosis.stage_id is not None
        updated = plan.model_copy(deep=True)
        for candidate in updated.stages:
            if candidate.stage_id == diagnosis.stage_id:
                candidate.status = "pending"
        plan = AutonomousPlanDocument.model_validate(
            updated.model_dump(mode="json")
        )
        save_autonomous_plan(repository_path, plan)
        mirror_plan_into_state(state, plan)
        state.status = "paused"
        state.handoff_ready = True
        state.last_stage_result = "stage_complete"
        state.failure_kind = None
        state.last_error = None
        save_autonomous_state(state, task_directory)
        facts.append(
            "inconsistent blocked mark restored to pending"
        )
    elif diagnosis.cause == "missing_completion_application":
        assert diagnosis.stage_id is not None
        try:
            document = load_stage_result(repository_path)
        except (
            FileNotFoundError,
            StageResultJsonError,
            StageResultSchemaError,
        ) as exc:
            raise PlanRecoveryError(
                "cannot apply the completion: no valid persisted "
                f"STAGE_RESULT.json: {exc}"
            ) from exc
        state.current_plan_stage_id = diagnosis.stage_id
        from long_agent_orchestrator.autonomous_plan_runtime import (
            apply_plan_progress,
        )
        from long_agent_orchestrator.stage_runner import (
            STAGE_COMPLETE_RESULT,
            TASK_COMPLETE_RESULT,
        )

        stage_result = (
            TASK_COMPLETE_RESULT
            if document.outcome == "task_complete"
            else STAGE_COMPLETE_RESULT
        )
        apply_plan_progress(
            state=state,
            repository_path=repository_path,
            task_directory=task_directory,
            stage_result=stage_result,
            stage_document=document,
        )
        facts.append(
            "durable completion applied through apply_plan_progress"
        )
    elif (
        diagnosis.cause
        == "blocked_dependency_exhausted"
    ):
        assert diagnosis.stage_id is not None
        stage = next(
            candidate
            for candidate in plan.stages
            if candidate.stage_id
            == diagnosis.stage_id
        )
        if stage.status == "blocked":
            # Restore the canonical exhausted-boundary runtime shape:
            # the revision workflow's deep validator enters over an
            # in_progress stage with an exactly-exhausted budget; the
            # blocked mark carries the same boundary facts.
            updated = plan.model_copy(deep=True)
            for candidate in updated.stages:
                if candidate.stage_id == stage.stage_id:
                    candidate.status = "in_progress"
            plan = AutonomousPlanDocument.model_validate(
                updated.model_dump(mode="json")
            )
            save_autonomous_plan(repository_path, plan)
            facts.append(
                "exhausted dependency restored to the canonical "
                "in_progress exhausted-boundary shape"
            )
        escalate_stage_development_blocked(
            state,
            task_directory,
            stage_id=stage.stage_id,
            attempts_used=stage.attempts,
            max_attempts=stage.max_attempts,
            last_failure=(
                "PLAN graph blocked on an exhausted dependency"
            ),
        )
        facts.append(
            "escalated HUMAN_REQUIRED(development_blocked); the "
            "exhausted-stage PLAN revision owns the next action"
        )
        outcome = "escalated_development_blocked"
    else:
        request = PlanRecoveryChoiceRequest(
            task_id=state.task_id,
            created_at=_utc_now_iso(),
            contradictions=tuple(facts),
            decision_required=(
                "The PLAN graph has no mechanically derivable next "
                "action; decide explicitly how to restructure it "
                "(graph revision or human choice)."
            ),
        )
        (
            task_directory / _CHOICE_REQUEST_FILENAME
        ).write_text(
            json.dumps(
                request.model_dump(mode="json"),
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        choice_record = PlanRecoveryRecord(
            record_id=_record_id(
                task_id=state.task_id,
                operation="diagnose_blocked_graph",
                outcome="choice_required",
                authority_facts=tuple(facts),
            ),
            task_id=state.task_id,
            operation="diagnose_blocked_graph",
            outcome="choice_required",
            authority_facts=tuple(facts),
            applied_at=_utc_now_iso(),
        )
        _save_record(task_directory, choice_record)
        return PlanRecoveryResult(
            record=choice_record,
            state=state,
            plan=plan,
            choice_required=True,
            detail="; ".join(facts),
        )

    record = PlanRecoveryRecord(
        record_id=_record_id(
            task_id=state.task_id,
            operation="diagnose_blocked_graph",
            outcome=outcome,
            authority_facts=tuple(facts),
        ),
        task_id=state.task_id,
        operation="diagnose_blocked_graph",
        outcome=outcome,
        authority_facts=tuple(facts),
        applied_at=_utc_now_iso(),
    )
    _save_record(task_directory, record)
    return PlanRecoveryResult(
        record=record,
        state=state,
        plan=plan,
        choice_required=False,
        detail="; ".join(facts),
    )


__all__ = [
    "GraphCause",
    "GraphDiagnosis",
    "PlanHealth",
    "PlanRecoveryChoiceRequest",
    "PlanRecoveryError",
    "PlanRecoveryRecord",
    "PlanRecoveryResult",
    "diagnose_blocked_graph",
    "load_plan_recovery_records",
    "mirror_plan_into_state",
    "plan_health",
    "reconcile_plan_state",
    "recover_plan",
    "resolve_blocked_graph",
]
