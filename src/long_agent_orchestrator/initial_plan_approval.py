"""Initial PLAN approval transaction for planning-only bootstrap.

Lifecycle (Part A):

    planning-only invocation -> Controller persists PLAN revision N
        -> publish ``initial_plan_approval`` pending input
        -> human answers (approve / revise / reject)
        -> Controller applies the decision transactionally

Authority rules:

* Approval binds the EXACT PLAN revision plus its content fingerprint.
  Any PLAN mutation after review fails the approval closed.
* Approval only records/freezes the approved identity; it NEVER invokes
  Development. A later explicit resume starts stage-001.
* Revise feedback re-enters the same planning-only gate; reject blocks.
* No deadline fallback exists for this input type: it is human-only.

Crash semantics follow the PLAN revision transaction pattern: the audit
record is persisted before state mutation, the authoritative state is
saved before transient files are removed, and a residual
human-resolution.json routes resume back into this handler.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from long_agent_orchestrator.autonomous_plan import (
    PLAN_FINGERPRINT_PATTERN,
    AutonomousPlanDocument,
    AutonomousPlanError,
    load_autonomous_plan,
    plan_content_fingerprint,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    clear_durable_session_identity,
    save_autonomous_state,
)
from long_agent_orchestrator.human_input import (
    PendingHumanInput,
    clear_pending_human_input,
    save_pending_human_input,
)
from long_agent_orchestrator.human_input_runtime import (
    HumanResolution,
    clear_human_resolution,
    load_human_resolution,
)
from long_agent_orchestrator.plan_revision_resolution import (
    parse_plan_revision_decision,
)
from long_agent_orchestrator.terminal_producer import (
    declare_terminal_producer,
)

_REQUEST_FILENAME = "initial-plan-approval-request.json"
_AUDIT_FILENAME = "initial-plan-approval-audit.json"
_SCHEMA_VERSION = 1

InitialPlanApprovalDecision = Literal["approve", "reject", "revise"]
InitialPlanApprovalAction = Literal[
    "approved",
    "revision_requested",
    "rejected",
    "blocked",
]

UtcNowIso = Callable[[], str]


class InitialPlanApprovalError(RuntimeError):
    """Malformed or inconsistent approval transaction artifact."""


class InitialPlanApprovalRequest(BaseModel):
    """Durable artifact binding one PLAN proposal to its approval gate.

    The request_id is content-derived, so republishing the same PLAN
    revision is byte-stable and idempotent.
    """

    model_config = ConfigDict(extra="forbid")

    schema_version: int = Field(default=_SCHEMA_VERSION, frozen=True)
    request_id: str = Field(min_length=1)
    task_id: str = Field(min_length=1)
    plan_revision: int = Field(ge=1)
    plan_fingerprint: str = Field(pattern=PLAN_FINGERPRINT_PATTERN)
    plan_objective: str = Field(min_length=1)
    plan_stage_count: int = Field(ge=1)
    development_max_turns: int | None = Field(default=None, ge=1)
    created_at: str = Field(min_length=1)


class InitialPlanApprovalAuditRecord(BaseModel):
    """Transaction journal persisted before approval state mutation."""

    model_config = ConfigDict(extra="forbid")

    schema_version: int = Field(default=_SCHEMA_VERSION, frozen=True)
    request_id: str = Field(min_length=1)
    task_id: str = Field(min_length=1)
    decision: InitialPlanApprovalDecision
    human_message: str = Field(min_length=1)
    plan_revision: int = Field(ge=1)
    plan_fingerprint: str = Field(pattern=PLAN_FINGERPRINT_PATTERN)
    resolved_at: str = Field(min_length=1)


@dataclass(frozen=True, slots=True)
class InitialPlanApprovalResult:
    """Outcome of handling one explicit initial PLAN approval answer."""

    action: InitialPlanApprovalAction
    decision: InitialPlanApprovalDecision | None = None
    message: str | None = None
    revision_feedback: str | None = None


def initial_plan_approval_request_id(
    task_id: str,
    plan_revision: int,
    plan_fingerprint: str,
) -> str:
    """Derive the content-bound approval request identity."""

    digest = hashlib.sha256(
        f"{task_id}|{plan_revision}|{plan_fingerprint}".encode(),
    ).hexdigest()
    return f"initial-plan-approval-{digest[:16]}"


def _request_file_path(task_directory: Path) -> Path:
    return task_directory / _REQUEST_FILENAME


def _audit_file_path(task_directory: Path) -> Path:
    return task_directory / _AUDIT_FILENAME


def _atomic_write_json(
    target: Path,
    payload: dict[str, object],
    *,
    dir: Path,
    prefix: str,
) -> Path:
    """Atomically write JSON: tmp file -> flush -> fsync -> replace."""

    encoded = json.dumps(payload, ensure_ascii=False, indent=2)

    fd, tmp_path = tempfile.mkstemp(dir=dir, prefix=prefix, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(encoded)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, str(target))
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise

    return target


def save_initial_plan_approval_request(
    request: InitialPlanApprovalRequest,
    task_directory: Path,
) -> Path:
    return _atomic_write_json(
        _request_file_path(task_directory),
        request.model_dump(mode="json"),
        dir=task_directory,
        prefix=".initial-plan-approval-request-",
    )


def load_initial_plan_approval_request(
    task_directory: Path,
) -> InitialPlanApprovalRequest | None:
    path = _request_file_path(task_directory)
    if not path.is_file():
        return None

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise InitialPlanApprovalError(
            f"unreadable {_REQUEST_FILENAME}: {exc}"
        ) from exc

    try:
        return InitialPlanApprovalRequest.model_validate(data)
    except Exception as exc:
        raise InitialPlanApprovalError(
            f"invalid {_REQUEST_FILENAME}: {exc}"
        ) from exc


def _save_approval_audit(
    audit: InitialPlanApprovalAuditRecord,
    task_directory: Path,
) -> Path:
    return _atomic_write_json(
        _audit_file_path(task_directory),
        audit.model_dump(mode="json"),
        dir=task_directory,
        prefix=".initial-plan-approval-audit-",
    )


def _clear_approval_audit(task_directory: Path) -> None:
    path = _audit_file_path(task_directory)
    if path.is_file():
        path.unlink()


def publish_initial_plan_approval(
    *,
    state: AutonomousState,
    task_directory: Path,
    plan: AutonomousPlanDocument,
    utc_now_iso: UtcNowIso,
) -> PendingHumanInput:
    """Publish the durable waiting-for-human approval gate.

    Persists the approval request artifact and the pending input, then
    moves the state to ``waiting_input`` and saves it. The gate never
    invokes Development: even under ``--continuous`` the lifecycle stops
    here until an explicit human answer and a later explicit resume.
    """

    fingerprint = plan_content_fingerprint(plan)
    request_id = initial_plan_approval_request_id(
        state.task_id,
        plan.revision,
        fingerprint,
    )

    request = InitialPlanApprovalRequest(
        request_id=request_id,
        task_id=state.task_id,
        plan_revision=plan.revision,
        plan_fingerprint=fingerprint,
        plan_objective=plan.objective,
        plan_stage_count=len(plan.stages),
        development_max_turns=(
            plan.execution_policy.development_max_turns
            if plan.execution_policy is not None
            else None
        ),
        created_at=utc_now_iso(),
    )
    save_initial_plan_approval_request(request, task_directory)

    policy_lines = ""
    if plan.execution_policy is not None:
        policy_lines = (
            f"Development max-turn fuse: "
            f"{plan.execution_policy.development_max_turns}\n"
            f"Fuse rationale: {plan.execution_policy.rationale}\n"
        )

    recommendation = (
        f"Objective: {plan.objective}\n"
        f"PLAN revision: {plan.revision}\n"
        f"Content fingerprint: {fingerprint}\n"
        f"Stages: {len(plan.stages)}\n"
        f"{policy_lines}"
        "Reply exactly 'approve' to freeze this PLAN revision, "
        "'reject' to abandon the task, or any other non-empty message "
        "to request another planning-only proposal with that feedback. "
        "Approval alone never starts Development; a later explicit "
        "resume begins stage-001."
    )

    pending = PendingHumanInput(
        schema_version=1,
        request_id=request_id,
        task_id=state.task_id,
        question=(
            f"Approve initial PLAN proposal revision {plan.revision} "
            f"for task '{state.task_id}'?"
        ),
        recommendation=recommendation,
        fallback=(
            "No automatic fallback; explicit human approval is "
            "required."
        ),
        created_at=utc_now_iso(),
        deadline=None,
        stage_number=state.stage_count,
        input_type="initial_plan_approval",
    )
    save_pending_human_input(pending, task_directory)

    state.status = "waiting_input"
    state.pending_input_type = "initial_plan_approval"
    state.handoff_ready = False
    state.failure_kind = None
    state.last_error = None
    state.last_stage_result = "initial_plan_pending_approval"
    # The planning-only invocation's session identity must never be
    # resumed as a Development session.
    clear_durable_session_identity(state)
    state.current_stage_session_id = None
    save_autonomous_state(state, task_directory)

    return pending


def _block_resolution(
    *,
    state: AutonomousState,
    task_directory: Path,
    message: str,
) -> InitialPlanApprovalResult:
    declare_terminal_producer(
        "initial_plan_approval._block_resolution"
    )
    state.status = "blocked"
    state.failure_kind = "initial_plan_approval_blocked"
    state.last_error = message
    state.last_plan_error = message
    save_autonomous_state(state, task_directory)

    return InitialPlanApprovalResult(
        action="blocked",
        decision=None,
        message=message,
    )


def apply_initial_plan_approval_resolution(
    *,
    state: AutonomousState,
    task_directory: Path,
    repository_path: Path,
    resolution: HumanResolution,
) -> InitialPlanApprovalResult:
    """Apply approve/revise/reject semantics for the initial PLAN gate.

    Approve freezes the approved PLAN identity on the state and returns
    to ``paused``; it NEVER invokes Development. Revise consumes the
    resolution and returns the feedback so the caller can re-enter the
    planning-only gate; the stale pending/request artifacts remain on
    disk until the new proposal is published, so a crash at any point
    re-enters a consistent, fail-closed waiting state. Reject blocks the
    task.
    """

    if resolution.input_type != "initial_plan_approval":
        raise ValueError(
            "apply_initial_plan_approval_resolution requires an "
            "initial_plan_approval resolution"
        )

    if resolution.source != "human":
        return _block_resolution(
            state=state,
            task_directory=task_directory,
            message=(
                "initial PLAN approval cannot be resolved by fallback"
            ),
        )

    request = load_initial_plan_approval_request(task_directory)
    if request is None:
        return _block_resolution(
            state=state,
            task_directory=task_directory,
            message=(
                "initial PLAN approval request artifact is missing; "
                "cannot verify what the human reviewed"
            ),
        )

    if resolution.request_id != request.request_id:
        return _block_resolution(
            state=state,
            task_directory=task_directory,
            message=(
                "initial PLAN approval resolution request_id "
                f"{resolution.request_id!r} does not match request "
                f"artifact {request.request_id!r}"
            ),
        )

    if resolution.task_id != state.task_id:
        return _block_resolution(
            state=state,
            task_directory=task_directory,
            message=(
                "initial PLAN approval resolution task_id does not "
                f"match autonomous state: {resolution.task_id!r} != "
                f"{state.task_id!r}"
            ),
        )

    decision = parse_plan_revision_decision(resolution.resolution)

    # Journal the decision before any state mutation.
    _save_approval_audit(
        InitialPlanApprovalAuditRecord(
            request_id=request.request_id,
            task_id=request.task_id,
            decision=decision,
            human_message=resolution.resolution,
            plan_revision=request.plan_revision,
            plan_fingerprint=request.plan_fingerprint,
            resolved_at=resolution.resolved_at,
        ),
        task_directory,
    )

    if decision == "approve":
        try:
            plan = load_autonomous_plan(
                repository_path,
                expected_task_id=request.task_id,
            )
        except (FileNotFoundError, AutonomousPlanError) as exc:
            return _block_resolution(
                state=state,
                task_directory=task_directory,
                message=(
                    "persistent PLAN cannot be approved: "
                    f"{exc}"
                ),
            )

        fingerprint = plan_content_fingerprint(plan)

        if plan.revision != request.plan_revision:
            return _block_resolution(
                state=state,
                task_directory=task_directory,
                message=(
                    "persistent PLAN changed after review: revision "
                    f"{plan.revision} != reviewed revision "
                    f"{request.plan_revision}; re-approval required"
                ),
            )

        if fingerprint != request.plan_fingerprint:
            return _block_resolution(
                state=state,
                task_directory=task_directory,
                message=(
                    "persistent PLAN content fingerprint changed after "
                    "review; re-approval required"
                ),
            )

        state.initial_plan_approval_required = True
        state.approved_plan_revision = plan.revision
        state.approved_plan_fingerprint = fingerprint
        state.approved_plan_at = resolution.resolved_at
        state.status = "paused"
        state.pending_input_type = "stage_decision"
        state.handoff_ready = False
        state.failure_kind = None
        state.last_error = None
        state.last_stage_result = "initial_plan_approved"
        state.last_plan_error = (
            f"Initial PLAN revision {plan.revision} approved; "
            "Development starts on the next explicit resume."
        )
        save_autonomous_state(state, task_directory)

        # Authoritative state is persisted before transient files.
        clear_pending_human_input(task_directory)
        clear_human_resolution(task_directory)
        _request_file_path(task_directory).unlink(missing_ok=True)
        _clear_approval_audit(task_directory)

        return InitialPlanApprovalResult(
            action="approved",
            decision="approve",
            message=state.last_plan_error,
        )

    if decision == "reject":
        declare_terminal_producer(
            "initial_plan_approval"
            ".apply_initial_plan_approval_resolution#rejected"
        )
        state.status = "blocked"
        state.failure_kind = "initial_plan_rejected"
        state.handoff_ready = False
        state.last_error = None
        state.last_stage_result = "initial_plan_rejected"
        state.last_plan_error = (
            "Initial PLAN rejected by human reviewer: "
            f"{resolution.resolution}"
        )
        save_autonomous_state(state, task_directory)

        clear_pending_human_input(task_directory)
        clear_human_resolution(task_directory)
        _request_file_path(task_directory).unlink(missing_ok=True)
        _clear_approval_audit(task_directory)

        return InitialPlanApprovalResult(
            action="rejected",
            decision="reject",
            message=state.last_plan_error,
        )

    # decision == "revise": consume the resolution, keep the gate.
    # The caller re-runs the planning-only invocation and republishes;
    # until then the stale pending/request pair keeps resume in a
    # consistent waiting state (approval of a stale revision would fail
    # the identity checks closed).
    state.status = "waiting_input"
    state.pending_input_type = "initial_plan_approval"
    state.handoff_ready = False
    state.failure_kind = None
    state.last_error = None
    state.last_stage_result = "initial_plan_revision_requested"
    state.last_plan_error = (
        "Initial PLAN revision requested by human reviewer: "
        f"{resolution.resolution}"
    )
    save_autonomous_state(state, task_directory)

    clear_human_resolution(task_directory)
    _clear_approval_audit(task_directory)

    return InitialPlanApprovalResult(
        action="revision_requested",
        decision="revise",
        message=state.last_plan_error,
        revision_feedback=resolution.resolution,
    )


def prepare_initial_approval_recovery_state(
    *,
    state: AutonomousState,
    task_directory: Path,
) -> AutonomousState:
    """Route an incomplete approval transaction back to its handler.

    The function only inspects the private human-resolution.json and
    returns a copied state. It does not persist state or mutate
    transaction files.
    """

    resolution = load_human_resolution(task_directory)

    if (
        resolution is None
        or resolution.input_type != "initial_plan_approval"
    ):
        return state

    if resolution.task_id != state.task_id:
        raise ValueError(
            "persisted initial PLAN approval resolution task_id does "
            f"not match autonomous state: {resolution.task_id!r} != "
            f"{state.task_id!r}"
        )

    if state.status not in {
        "paused",
        "running",
        "blocked",
        "waiting_input",
    }:
        return state

    prepared = state.model_copy(deep=True)
    prepared.status = "waiting_input"
    prepared.handoff_ready = False
    prepared.pending_input_type = "initial_plan_approval"
    prepared.last_stage_result = "initial_plan_pending_approval"

    # A previous blocked result may have represented a transient write
    # failure. The dedicated transaction handler recreates an accurate
    # error if recovery still cannot proceed.
    prepared.failure_kind = None
    prepared.last_error = None

    return prepared


def ensure_plan_approved_for_development(
    state: AutonomousState,
    plan: AutonomousPlanDocument | None,
) -> str | None:
    """Return a fail-closed error when Development is not approved.

    Legacy archives (``initial_plan_approval_required`` is False) keep
    their historical bootstrap semantics and pass this gate. New
    persistent tasks require one exact approved PLAN revision plus a
    matching content fingerprint; anything else is refused.
    """

    if not state.initial_plan_approval_required:
        return None

    if plan is None:
        return (
            "persistent PLAN document is unavailable; Development "
            "cannot begin before initial PLAN approval"
        )

    if state.approved_plan_revision is None:
        return (
            "no approved initial PLAN: Development cannot begin "
            "before explicit human approval"
        )

    if state.approved_plan_revision != plan.revision:
        return (
            "approved PLAN revision "
            f"{state.approved_plan_revision} does not match current "
            f"PLAN revision {plan.revision}; Development refused"
        )

    fingerprint = plan_content_fingerprint(plan)
    if state.approved_plan_fingerprint != fingerprint:
        return (
            "approved PLAN content fingerprint does not match the "
            "current PLAN; Development refused"
        )

    return None
