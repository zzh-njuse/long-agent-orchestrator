"""Crash-recoverable Controller transaction for applying a repair PLAN.

The transaction starts only after Development has produced a valid
RepairPlanProposal.

Durable ordering:

    immutable intent
        -> authoritative PLAN.json
        -> AutonomousState PLAN mirror
        -> immutable commit

This module does not start Development, consume a repair round, alter routing,
or own task-completion authority.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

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
    completed_plan_stage_count,
    load_autonomous_plan,
    save_autonomous_plan,
)
from long_agent_orchestrator.autonomous_plan_runtime import (
    sync_plan_state,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
    save_autonomous_state,
)
from long_agent_orchestrator.repair_plan_proposal import (
    RepairPlanProposal,
    validate_repair_plan_proposal_runtime,
)
from long_agent_orchestrator.repair_request import (
    RepairRequestDocument,
    list_repair_requests,
    load_repair_request,
    repair_request_directory,
)
from long_agent_orchestrator.verification_definition_admission import (
    preflight_plan_verification_definitions,
)

SCHEMA_VERSION = 1

_APPLICATION_DIRECTORY = "plan-application"
_INTENT_FILENAME = "intent.json"
_COMMIT_FILENAME = "commit.json"


class RepairPlanApplicationError(
    RuntimeError
):
    """Base error for repair PLAN application transactions."""


class RepairPlanApplicationSchemaError(
    RepairPlanApplicationError
):
    """Persisted repair PLAN transaction data violates its schema."""


class RepairPlanApplicationContextError(
    RepairPlanApplicationError
):
    """Durable runtime context conflicts with the application intent."""


class RepairPlanApplicationConflictError(
    RepairPlanApplicationError
):
    """An immutable application artifact already has different content."""


def _validate_timestamp(
    value: str,
    *,
    field_name: str,
) -> None:
    try:
        parsed = datetime.fromisoformat(
            value
        )
    except ValueError as exc:
        raise ValueError(
            f"{field_name} must be a valid ISO-8601 datetime"
        ) from exc

    if parsed.tzinfo is None:
        raise ValueError(
            f"{field_name} must include timezone information"
        )


def _canonical_digest(
    payload: object,
) -> str:
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(
            ",",
            ":",
        ),
    ).encode(
        "utf-8"
    )

    return hashlib.sha256(
        encoded
    ).hexdigest()


def repair_plan_proposal_digest(
    proposal: RepairPlanProposal,
) -> str:
    """Return deterministic semantic identity for one proposal."""

    return _canonical_digest(
        proposal.model_dump(
            mode="json"
        )
    )


def repair_request_digest(
    repair_request: RepairRequestDocument,
) -> str:
    """Return deterministic semantic identity for one repair request."""

    return _canonical_digest(
        repair_request.model_dump(
            mode="json"
        )
    )


class RepairPlanApplicationIntent(
    BaseModel
):
    """Immutable intent persisted before authoritative PLAN mutation."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    schema_version: int = (
        SCHEMA_VERSION
    )

    repair_request_id: str = Field(
        pattern=r"^RRQ-[0-9]{6}$"
    )

    task_id: str = Field(
        min_length=1
    )

    repair_round: int = Field(
        ge=1
    )

    repair_request_digest: str = Field(
        pattern=r"^[0-9a-f]{64}$"
    )

    proposal_digest: str = Field(
        pattern=r"^[0-9a-f]{64}$"
    )

    base_plan_revision: int = Field(
        ge=1
    )

    resulting_plan_revision: int = Field(
        ge=2
    )

    proposal: RepairPlanProposal

    current_plan: AutonomousPlanDocument

    resulting_plan: AutonomousPlanDocument

    created_at: str = Field(
        min_length=1
    )

    @model_validator(
        mode="after",
    )
    def _intent_contract(
        self,
    ) -> RepairPlanApplicationIntent:
        if (
            self.schema_version
            != SCHEMA_VERSION
        ):
            raise ValueError(
                "schema_version must be "
                f"{SCHEMA_VERSION}"
            )

        _validate_timestamp(
            self.created_at,
            field_name="created_at",
        )

        if (
            self.repair_request_id
            != self.proposal.repair_request_id
        ):
            raise ValueError(
                "repair_request_id must match "
                "proposal.repair_request_id"
            )

        task_ids = {
            self.task_id,
            self.proposal.task_id,
            self.current_plan.task_id,
            self.resulting_plan.task_id,
        }

        if len(task_ids) != 1:
            raise ValueError(
                "task_id must match proposal "
                "and both PLAN documents"
            )

        if (
            self.base_plan_revision
            != self.proposal.base_plan_revision
        ):
            raise ValueError(
                "base_plan_revision must match "
                "proposal.base_plan_revision"
            )

        if (
            self.current_plan.revision
            != self.base_plan_revision
        ):
            raise ValueError(
                "current_plan.revision must match "
                "base_plan_revision"
            )

        expected_resulting_revision = (
            self.base_plan_revision
            + 1
        )

        if (
            self.resulting_plan_revision
            != expected_resulting_revision
        ):
            raise ValueError(
                "resulting_plan_revision must "
                "equal base_plan_revision + 1"
            )

        if (
            self.resulting_plan.revision
            != self.resulting_plan_revision
        ):
            raise ValueError(
                "resulting_plan.revision must "
                "match resulting_plan_revision"
            )

        if (
            self.resulting_plan
            != self.proposal.proposed_plan
        ):
            raise ValueError(
                "resulting_plan must exactly "
                "match proposal.proposed_plan"
            )

        if (
            repair_plan_proposal_digest(
                self.proposal
            )
            != self.proposal_digest
        ):
            raise ValueError(
                "proposal does not match "
                "proposal_digest"
            )

        return self


class RepairPlanApplicationCommit(
    BaseModel
):
    """Immutable marker proving PLAN and state reconciliation completed."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    schema_version: int = (
        SCHEMA_VERSION
    )

    repair_request_id: str = Field(
        pattern=r"^RRQ-[0-9]{6}$"
    )

    task_id: str = Field(
        min_length=1
    )

    repair_round: int = Field(
        ge=1
    )

    repair_request_digest: str = Field(
        pattern=r"^[0-9a-f]{64}$"
    )

    proposal_digest: str = Field(
        pattern=r"^[0-9a-f]{64}$"
    )

    base_plan_revision: int = Field(
        ge=1
    )

    resulting_plan_revision: int = Field(
        ge=2
    )

    committed_at: str = Field(
        min_length=1
    )

    @model_validator(
        mode="after",
    )
    def _commit_contract(
        self,
    ) -> RepairPlanApplicationCommit:
        if (
            self.schema_version
            != SCHEMA_VERSION
        ):
            raise ValueError(
                "schema_version must be "
                f"{SCHEMA_VERSION}"
            )

        _validate_timestamp(
            self.committed_at,
            field_name="committed_at",
        )

        if (
            self.resulting_plan_revision
            != self.base_plan_revision
            + 1
        ):
            raise ValueError(
                "resulting_plan_revision must "
                "equal base_plan_revision + 1"
            )

        return self


@dataclass(
    frozen=True,
    slots=True,
)
class RepairPlanApplicationState:
    """Loaded durable state for one repair PLAN application."""

    intent: RepairPlanApplicationIntent

    commit: (
        RepairPlanApplicationCommit
        | None
    )

    @property
    def committed(
        self,
    ) -> bool:
        return (
            self.commit
            is not None
        )


@dataclass(
    frozen=True,
    slots=True,
)
class RepairPlanApplicationReconcileResult:
    """Outcome of idempotently reconciling one repair PLAN application."""

    transaction: RepairPlanApplicationState

    plan_applied: bool

    plan_reused: bool

    state_synced: bool

    state_reused: bool

    commit_created: bool


def repair_plan_application_directory(
    task_directory: Path,
    *,
    repair_request_id: str,
) -> Path:
    return (
        repair_request_directory(
            task_directory,
            repair_request_id=(
                repair_request_id
            ),
        )
        / _APPLICATION_DIRECTORY
    )


def repair_plan_application_intent_path(
    task_directory: Path,
    *,
    repair_request_id: str,
) -> Path:
    return (
        repair_plan_application_directory(
            task_directory,
            repair_request_id=(
                repair_request_id
            ),
        )
        / _INTENT_FILENAME
    )


def repair_plan_application_commit_path(
    task_directory: Path,
    *,
    repair_request_id: str,
) -> Path:
    return (
        repair_plan_application_directory(
            task_directory,
            repair_request_id=(
                repair_request_id
            ),
        )
        / _COMMIT_FILENAME
    )


def _load_json(
    path: Path,
) -> object:
    try:
        return json.loads(
            path.read_text(
                encoding="utf-8"
            )
        )
    except (
        OSError,
        json.JSONDecodeError,
    ) as exc:
        raise RepairPlanApplicationSchemaError(
            f"cannot load {path.name}: {exc}"
        ) from exc


def _persist_immutable_json(
    *,
    target: Path,
    payload: object,
) -> None:
    """Create one immutable JSON artifact without overwriting an existing one."""

    target.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        indent=2,
    )

    file_descriptor, temporary_path = (
        tempfile.mkstemp(
            dir=target.parent,
            prefix=(
                f".{target.stem}-"
            ),
            suffix=".tmp",
        )
    )

    try:
        with os.fdopen(
            file_descriptor,
            "w",
            encoding="utf-8",
        ) as handle:
            handle.write(
                encoded
            )
            handle.write(
                "\n"
            )
            handle.flush()
            os.fsync(
                handle.fileno()
            )

        try:
            os.link(
                temporary_path,
                target,
            )
        except FileExistsError as exc:
            raise RepairPlanApplicationConflictError(
                "immutable repair PLAN "
                "application artifact already exists: "
                f"{target}"
            ) from exc
    finally:
        try:
            os.unlink(
                temporary_path
            )
        except FileNotFoundError:
            pass


def _load_intent(
    path: Path,
) -> RepairPlanApplicationIntent:
    payload = _load_json(
        path
    )

    try:
        return (
            RepairPlanApplicationIntent
            .model_validate(
                payload
            )
        )
    except ValidationError as exc:
        raise RepairPlanApplicationSchemaError(
            "invalid repair PLAN "
            f"application intent: {exc}"
        ) from exc


def _load_commit(
    path: Path,
) -> (
    RepairPlanApplicationCommit
    | None
):
    if not path.exists():
        return None

    payload = _load_json(
        path
    )

    try:
        return (
            RepairPlanApplicationCommit
            .model_validate(
                payload
            )
        )
    except ValidationError as exc:
        raise RepairPlanApplicationSchemaError(
            "invalid repair PLAN "
            f"application commit: {exc}"
        ) from exc


def _expected_commit_binding(
    intent: RepairPlanApplicationIntent,
) -> tuple[
    object,
    ...
]:
    return (
        intent.repair_request_id,
        intent.task_id,
        intent.repair_round,
        intent.repair_request_digest,
        intent.proposal_digest,
        intent.base_plan_revision,
        intent.resulting_plan_revision,
    )


def _actual_commit_binding(
    commit: RepairPlanApplicationCommit,
) -> tuple[
    object,
    ...
]:
    return (
        commit.repair_request_id,
        commit.task_id,
        commit.repair_round,
        commit.repair_request_digest,
        commit.proposal_digest,
        commit.base_plan_revision,
        commit.resulting_plan_revision,
    )


def load_repair_plan_application(
    *,
    task_directory: Path,
    repair_request_id: str,
    expected_task_id: str,
) -> RepairPlanApplicationState:
    """Load and strictly revalidate one repair PLAN application transaction."""

    intent = _load_intent(
        repair_plan_application_intent_path(
            task_directory,
            repair_request_id=(
                repair_request_id
            ),
        )
    )

    if (
        intent.repair_request_id
        != repair_request_id
    ):
        raise RepairPlanApplicationContextError(
            "application intent "
            "repair_request_id does not "
            "match directory identity"
        )

    if (
        intent.task_id
        != expected_task_id
    ):
        raise RepairPlanApplicationContextError(
            "application intent task_id "
            "does not match expected task"
        )

    authoritative_request = (
        load_repair_request(
            task_directory=(
                task_directory
            ),
            repair_request_id=(
                repair_request_id
            ),
            expected_task_id=(
                expected_task_id
            ),
        )
    )

    if (
        repair_request_digest(
            authoritative_request
        )
        != intent.repair_request_digest
    ):
        raise RepairPlanApplicationContextError(
            "repair request no longer matches "
            "application intent"
        )

    if (
        authoritative_request.repair_round
        != intent.repair_round
    ):
        raise RepairPlanApplicationContextError(
            "repair_round does not match "
            "authoritative repair request"
        )

    commit = _load_commit(
        repair_plan_application_commit_path(
            task_directory,
            repair_request_id=(
                repair_request_id
            ),
        )
    )

    if (
        commit is not None
        and _actual_commit_binding(
            commit
        )
        != _expected_commit_binding(
            intent
        )
    ):
        raise RepairPlanApplicationContextError(
            "application commit does not "
            "match application intent"
        )

    return RepairPlanApplicationState(
        intent=intent,
        commit=commit,
    )


def create_repair_plan_application_intent(
    *,
    repository_path: Path,
    task_directory: Path,
    proposal: RepairPlanProposal,
    created_at: str | None = None,
) -> RepairPlanApplicationIntent:
    """Validate current context and durably record exact application intent.

    The surrounding task-level Controller lock is expected to be held.
    """

    normalized_proposal = (
        RepairPlanProposal.model_validate(
            proposal.model_dump(
                mode="json"
            )
        )
    )

    # D3 sub-ruling 4: stamp the active Requirement Revision onto the
    # proposed resulting PLAN as pure provenance before validation and
    # digest derivation, so the persisted intent, its digest, and the
    # resulting PLAN all carry one consistent stamped PLAN.
    stamped_proposed_plan = (
        stamp_plan_requirement_provenance(
            normalized_proposal.proposed_plan,
            task_directory=task_directory,
        )
    )
    normalized_proposal = (
        RepairPlanProposal.model_validate(
            normalized_proposal.model_copy(
                update={
                    "proposed_plan": (
                        stamped_proposed_plan
                    )
                }
            ).model_dump(
                mode="json"
            )
        )
    )

    validated = (
        validate_repair_plan_proposal_runtime(
            repository_path=(
                repository_path
            ),
            task_directory=(
                task_directory
            ),
            proposal=(
                normalized_proposal
            ),
        )
    )

    repair_request = (
        validated.repair_request
    )

    # Repair stages append new authoritative verification definitions:
    # admit them with the canonical no-execution preflight before any
    # durable intent is recorded.
    admission_failure = preflight_plan_verification_definitions(
        normalized_proposal.proposed_plan,
        repository_path=repository_path,
    )
    if admission_failure is not None:
        raise RepairPlanApplicationSchemaError(
            "repair plan verification commands fail canonical "
            f"admission: {admission_failure.summary}"
        )

    existing_path = (
        repair_plan_application_intent_path(
            task_directory,
            repair_request_id=(
                repair_request
                .repair_request_id
            ),
        )
    )

    existing = (
        _load_intent(
            existing_path
        )
        if existing_path.exists()
        else None
    )

    timestamp = (
        existing.created_at
        if existing is not None
        else (
            created_at
            if created_at is not None
            else datetime.now(
                UTC
            ).isoformat()
        )
    )

    intent = RepairPlanApplicationIntent(
        schema_version=(
            SCHEMA_VERSION
        ),
        repair_request_id=(
            repair_request
            .repair_request_id
        ),
        task_id=(
            repair_request.task_id
        ),
        repair_round=(
            repair_request.repair_round
        ),
        repair_request_digest=(
            repair_request_digest(
                repair_request
            )
        ),
        proposal_digest=(
            repair_plan_proposal_digest(
                normalized_proposal
            )
        ),
        base_plan_revision=(
            validated
            .current_plan
            .revision
        ),
        resulting_plan_revision=(
            validated
            .proposal
            .proposed_plan
            .revision
        ),
        proposal=(
            normalized_proposal
        ),
        current_plan=(
            validated.current_plan
        ),
        resulting_plan=(
            validated
            .proposal
            .proposed_plan
        ),
        created_at=timestamp,
    )

    if existing is not None:
        if existing != intent:
            raise (
                RepairPlanApplicationConflictError(
                    "repair PLAN application "
                    "intent already exists with "
                    "different content"
                )
            )

        return existing

    _persist_immutable_json(
        target=existing_path,
        payload=intent.model_dump(
            mode="json"
        ),
    )

    return intent


def _plan_progress_signature(
    plan: AutonomousPlanDocument,
) -> tuple[
    int,
    int,
    int,
]:
    return (
        plan.revision,
        len(
            plan.stages
        ),
        completed_plan_stage_count(
            plan
        ),
    )


def _state_progress_signature(
    state: AutonomousState,
) -> tuple[
    int,
    int,
    int,
]:
    return (
        state.plan_revision,
        state.plan_stage_count,
        state.completed_plan_stages,
    )


def _classify_state_progress(
    *,
    state: AutonomousState,
    intent: RepairPlanApplicationIntent,
) -> str:
    if not state.plan_required:
        raise RepairPlanApplicationContextError(
            "repair PLAN application requires "
            "persistent PLAN mode"
        )

    if state.task_id != intent.task_id:
        raise RepairPlanApplicationContextError(
            "AutonomousState task_id does "
            "not match application intent"
        )

    if (
        state.current_plan_stage_id
        is not None
        or state.current_plan_stage_title
        is not None
    ):
        raise RepairPlanApplicationContextError(
            "repair PLAN cannot be applied "
            "while a PLAN stage is active"
        )

    actual = (
        _state_progress_signature(
            state
        )
    )

    before = (
        _plan_progress_signature(
            intent.current_plan
        )
    )

    after = (
        _plan_progress_signature(
            intent.resulting_plan
        )
    )

    if actual == before:
        return "current"

    if actual == after:
        return "resulting"

    raise RepairPlanApplicationContextError(
        "AutonomousState PLAN progress "
        "matches neither application "
        "current_plan nor resulting_plan"
    )


def _assert_latest_repair_request(
    *,
    task_directory: Path,
    intent: RepairPlanApplicationIntent,
) -> None:
    requests = list_repair_requests(
        task_directory=(
            task_directory
        ),
        expected_task_id=(
            intent.task_id
        ),
    )

    if not requests:
        raise RepairPlanApplicationContextError(
            "repair request history is empty"
        )

    if (
        requests[-1].repair_request_id
        != intent.repair_request_id
    ):
        raise RepairPlanApplicationContextError(
            "incomplete repair PLAN "
            "application no longer references "
            "the latest repair request"
        )


def _verify_resulting_plan(
    *,
    repository_path: Path,
    intent: RepairPlanApplicationIntent,
) -> None:
    try:
        persisted = load_autonomous_plan(
            repository_path,
            expected_task_id=(
                intent.task_id
            ),
        )
    except (
        FileNotFoundError,
        AutonomousPlanError,
    ) as exc:
        raise RepairPlanApplicationContextError(
            "cannot reload authoritative "
            f"PLAN after application: {exc}"
        ) from exc

    if (
        persisted
        != intent.resulting_plan
    ):
        raise RepairPlanApplicationContextError(
            "authoritative PLAN does not "
            "match application resulting_plan"
        )


def _verify_resulting_state(
    *,
    task_directory: Path,
    intent: RepairPlanApplicationIntent,
) -> None:
    persisted = load_autonomous_state(
        task_directory
    )

    if persisted is None:
        raise RepairPlanApplicationContextError(
            "autonomous-state.json is missing "
            "after repair PLAN application"
        )

    if (
        _classify_state_progress(
            state=persisted,
            intent=intent,
        )
        != "resulting"
    ):
        raise RepairPlanApplicationContextError(
            "persisted AutonomousState did "
            "not converge to resulting PLAN"
        )


def _create_commit(
    *,
    task_directory: Path,
    intent: RepairPlanApplicationIntent,
    committed_at: str | None,
) -> RepairPlanApplicationCommit:
    commit = RepairPlanApplicationCommit(
        schema_version=(
            SCHEMA_VERSION
        ),
        repair_request_id=(
            intent.repair_request_id
        ),
        task_id=(
            intent.task_id
        ),
        repair_round=(
            intent.repair_round
        ),
        repair_request_digest=(
            intent.repair_request_digest
        ),
        proposal_digest=(
            intent.proposal_digest
        ),
        base_plan_revision=(
            intent.base_plan_revision
        ),
        resulting_plan_revision=(
            intent.resulting_plan_revision
        ),
        committed_at=(
            committed_at
            if committed_at is not None
            else datetime.now(
                UTC
            ).isoformat()
        ),
    )

    _persist_immutable_json(
        target=(
            repair_plan_application_commit_path(
                task_directory,
                repair_request_id=(
                    intent.repair_request_id
                ),
            )
        ),
        payload=commit.model_dump(
            mode="json"
        ),
    )

    return commit


def reconcile_repair_plan_application(
    *,
    repository_path: Path,
    task_directory: Path,
    state: AutonomousState,
    repair_request_id: str,
    expected_task_id: str,
    committed_at: str | None = None,
) -> RepairPlanApplicationReconcileResult:
    """Idempotently converge PLAN and state to one durable application intent.

    Recovery contract:

        PLAN == current_plan
            -> write exact resulting_plan

        PLAN == resulting_plan
            -> reuse the already-applied PLAN

        PLAN == anything else
            -> fail closed

    AutonomousState is treated the same way using its durable PLAN progress
    mirror. The commit marker is written only after both authoritative files
    revalidate.

    The surrounding task-level Controller lock must remain held.
    """

    transaction = (
        load_repair_plan_application(
            task_directory=(
                task_directory
            ),
            repair_request_id=(
                repair_request_id
            ),
            expected_task_id=(
                expected_task_id
            ),
        )
    )

    intent = transaction.intent

    if transaction.committed:
        return (
            RepairPlanApplicationReconcileResult(
                transaction=transaction,
                plan_applied=False,
                plan_reused=True,
                state_synced=False,
                state_reused=True,
                commit_created=False,
            )
        )

    _assert_latest_repair_request(
        task_directory=(
            task_directory
        ),
        intent=intent,
    )

    state_position = (
        _classify_state_progress(
            state=state,
            intent=intent,
        )
    )

    try:
        authoritative_plan = (
            load_autonomous_plan(
                repository_path,
                expected_task_id=(
                    expected_task_id
                ),
            )
        )
    except (
        FileNotFoundError,
        AutonomousPlanError,
    ) as exc:
        raise RepairPlanApplicationContextError(
            "cannot load authoritative "
            f"PLAN for reconciliation: {exc}"
        ) from exc

    plan_applied = False
    plan_reused = False

    if (
        authoritative_plan
        == intent.current_plan
    ):
        try:
            save_autonomous_plan(
                repository_path,
                intent.resulting_plan,
            )
        except (
            OSError,
            AutonomousPlanError,
            ValueError,
        ) as exc:
            raise (
                RepairPlanApplicationContextError(
                    "cannot apply repair PLAN: "
                    f"{exc}"
                )
            ) from exc

        plan_applied = True

    elif (
        authoritative_plan
        == intent.resulting_plan
    ):
        plan_reused = True

    else:
        raise RepairPlanApplicationContextError(
            "authoritative PLAN matches "
            "neither application current_plan "
            "nor resulting_plan"
        )

    _verify_resulting_plan(
        repository_path=(
            repository_path
        ),
        intent=intent,
    )

    state_synced = False
    state_reused = False

    if state_position == "current":
        # Do not mutate the caller-owned state until the durable write
        # succeeds. A state-write crash must leave the in-memory object at the
        # same recoverable "current" position as autonomous-state.json.
        synced_state = state.model_copy(
            deep=True
        )

        sync_plan_state(
            synced_state,
            intent.resulting_plan,
            repository_path,
        )

        try:
            save_autonomous_state(
                synced_state,
                task_directory,
            )
        except OSError as exc:
            raise (
                RepairPlanApplicationContextError(
                    "cannot persist AutonomousState "
                    "PLAN synchronization: "
                    f"{exc}"
                )
            ) from exc

        state.plan_path = (
            synced_state.plan_path
        )
        state.plan_revision = (
            synced_state.plan_revision
        )
        state.plan_stage_count = (
            synced_state.plan_stage_count
        )
        state.completed_plan_stages = (
            synced_state.completed_plan_stages
        )
        state.last_plan_error = (
            synced_state.last_plan_error
        )
        state.updated_at = (
            synced_state.updated_at
        )

        state_synced = True

    else:
        state_reused = True

    _verify_resulting_state(
        task_directory=(
            task_directory
        ),
        intent=intent,
    )

    commit = _create_commit(
        task_directory=(
            task_directory
        ),
        intent=intent,
        committed_at=(
            committed_at
        ),
    )

    committed_transaction = (
        RepairPlanApplicationState(
            intent=intent,
            commit=commit,
        )
    )

    return (
        RepairPlanApplicationReconcileResult(
            transaction=(
                committed_transaction
            ),
            plan_applied=plan_applied,
            plan_reused=plan_reused,
            state_synced=state_synced,
            state_reused=state_reused,
            commit_created=True,
        )
    )
