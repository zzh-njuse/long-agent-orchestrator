"""Controller-owned integration for one Task-Audit controlled execution.

This module connects already-established mechanical components:

    CandidateControlledExecutionRequest
        ->
    authoritative current-cycle Check resolution
        ->
    Controller command policy
        ->
    disposable Project Snapshot workspace
        ->
    linux_namespace_v1
        ->
    immutable EXEC provenance

This is deliberately not yet the Phase B orchestration loop.

It does not:

- create Evidence;
- create an executed Check Result;
- interpret Requirement semantics;
- decide whether execution proves a Requirement;
- modify task-completion authority.

The surrounding task-level Controller lock is expected to remain held for the
whole operation so EXEC allocation and immutable persistence stay serialized.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

from long_agent_orchestrator.audit_execution_workspace import (
    AuditExecutionWorkspace,
    AuditExecutionWorkspaceError,
    materialize_audit_execution_workspace,
)
from long_agent_orchestrator.audit_plan import (
    AuditPlanDocument,
    load_audit_plan,
)
from long_agent_orchestrator.audit_runtime import (
    load_audit_context,
)
from long_agent_orchestrator.check_result import (
    check_result_path,
)
from long_agent_orchestrator.controlled_execution_environment_unavailable import (
    EnvironmentUnavailableExecutionDocument,
    create_reserved_environment_unavailable_execution,
)
from long_agent_orchestrator.controlled_execution_launcher import (
    ControlledExecutionSandboxUnavailable,
    SandboxCopyOnWriteBindMount,
    SandboxExecutionResult,
    SandboxReadOnlyBindMount,
    run_linux_namespace_command,
)
from long_agent_orchestrator.controlled_execution_policy import (
    ApprovedControlledExecutionCommand,
    approve_controlled_execution_argv,
    approve_environment_controlled_execution_argv,
    normalize_workspace_argv,
)
from long_agent_orchestrator.controlled_execution_provenance import (
    ControlledExecutionProvenanceDocument,
    ExecutionEnvironmentBinding,
    ExecutionEnvironmentIdentity,
    next_execution_id,
    persist_execution_provenance,
)
from long_agent_orchestrator.phase_b_candidate_digest import (
    candidate_phase_b_turn_digest,
)
from long_agent_orchestrator.phase_b_check_registry import (
    PhaseBAddedCheckDocument,
    list_phase_b_added_checks,
)
from long_agent_orchestrator.phase_b_protocol import (
    CandidateControlledExecutionRequest,
    CandidatePhaseBTurn,
)
from long_agent_orchestrator.requirement_state import (
    load_requirement_state,
)
from long_agent_orchestrator.timeouts import (
    CONTROLLED_EXECUTION_TIMEOUT_SECONDS,
)
from long_agent_orchestrator.verification_environment_capabilities import (
    EnvironmentBinding,
    VerificationEnvironmentUnavailableClassification,
    VerificationEnvironmentUnavailableError,
    classify_execution_environment,
    discover_verification_environment,
    persist_verification_environment_snapshot,
    verified_project_environment_for,
)

ControlledExecutionOutcome = (
    ControlledExecutionProvenanceDocument
    | EnvironmentUnavailableExecutionDocument
)

_DEFAULT_TIMEOUT_SECONDS = CONTROLLED_EXECUTION_TIMEOUT_SECONDS
_DEFAULT_MAX_OUTPUT_CHARACTERS = 30_000


class ControlledExecutionServiceError(RuntimeError):
    """Base error for controlled-execution integration."""


class ControlledExecutionRequestIndexError(ControlledExecutionServiceError):
    """Requested candidate execution index does not exist."""


class ControlledExecutionUnknownCheckError(ControlledExecutionServiceError):
    """Execution request references no current-cycle Check."""


class ControlledExecutionFinalizedCheckError(ControlledExecutionServiceError):
    """Execution request targets an already-finalized Check."""


class ControlledExecutionBindingError(ControlledExecutionServiceError):
    """Controller-owned identities disagree across execution layers."""


class ControlledExecutionWorkspaceCleanupError(ControlledExecutionServiceError):
    """A successfully recorded disposable workspace could not be removed."""


@dataclass(
    frozen=True,
    slots=True,
)
class _ResolvedCheck:
    """Minimal authoritative identity needed before execution."""

    requirement_id: str


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _resolve_current_check(
    *,
    plan: AuditPlanDocument,
    added_checks: tuple[PhaseBAddedCheckDocument, ...],
    check_id: str,
) -> _ResolvedCheck:
    result: dict[
        str,
        _ResolvedCheck,
    ] = {}

    for (
        requirement_id,
        requirement_plan,
    ) in plan.requirements.items():
        for check in requirement_plan.checks:
            if check.check_id in result:
                raise ControlledExecutionBindingError(
                    f"duplicate Check identity in audit-plan.json: {check.check_id}"
                )

            result[check.check_id] = _ResolvedCheck(requirement_id=(requirement_id))

    for added in added_checks:
        if added.check_id in result:
            raise ControlledExecutionBindingError(
                f"duplicate current-cycle Check identity: {added.check_id}"
            )

        result[added.check_id] = _ResolvedCheck(requirement_id=(added.requirement_id))

    resolved = result.get(check_id)

    if resolved is None:
        raise ControlledExecutionUnknownCheckError(f"unknown current-cycle Check ID: {check_id}")

    return resolved


def _candidate_request(
    *,
    turn: CandidatePhaseBTurn,
    execution_request_index: int,
) -> CandidateControlledExecutionRequest:
    if (
        isinstance(
            execution_request_index,
            bool,
        )
        or not isinstance(
            execution_request_index,
            int,
        )
        or execution_request_index < 1
    ):
        raise ControlledExecutionRequestIndexError(
            "execution_request_index must be a positive 1-based integer"
        )

    try:
        return turn.execution_requests[execution_request_index - 1]
    except IndexError as exc:
        raise ControlledExecutionRequestIndexError(
            f"execution_request_index does not exist in candidate turn: {execution_request_index}"
        ) from exc


def _cleanup_successful_workspace(
    workspace: AuditExecutionWorkspace,
) -> None:
    """Remove one trusted materialized workspace after durable provenance."""

    path = workspace.path

    if path.is_symlink():
        raise ControlledExecutionWorkspaceCleanupError(
            "execution workspace became a symlink before cleanup"
        )

    if path.exists():
        try:
            shutil.rmtree(path)
        except OSError as exc:
            raise (
                ControlledExecutionWorkspaceCleanupError(
                    f"unable to remove recorded execution workspace: {path}"
                )
            ) from exc

    if path.exists() or path.is_symlink():
        raise ControlledExecutionWorkspaceCleanupError(
            f"execution workspace still exists after cleanup: {path}"
        )


def _cleanup_unexecuted_workspace(
    workspace: AuditExecutionWorkspace,
) -> None:
    """Best-effort cleanup when the launcher raised before producing a result."""

    path = workspace.path

    if path.is_symlink():
        return

    try:
        if path.exists():
            shutil.rmtree(path)
    except OSError:
        # No execution result exists to persist. Residual Controller-owned
        # workspace contents intentionally make later materialization fail
        # closed rather than being silently ignored.
        pass


def _validate_execution_binding(
    *,
    expected_task_id: str,
    plan: AuditPlanDocument,
    context_project_snapshot_id: str,
    workspace: AuditExecutionWorkspace,
    approved: ApprovedControlledExecutionCommand,
    result: SandboxExecutionResult,
) -> None:
    if plan.task_id != expected_task_id:
        raise ControlledExecutionBindingError("audit-plan task_id does not match expected_task_id")

    if workspace.project_snapshot_id != context_project_snapshot_id:
        raise ControlledExecutionBindingError(
            "execution workspace Project Snapshot does not match audit context"
        )

    try:
        expected_workspace = workspace.path.resolve(strict=True)

        actual_workspace = result.workspace.resolve(strict=True)
    except FileNotFoundError as exc:
        raise ControlledExecutionBindingError(
            "execution workspace disappeared before result binding"
        ) from exc

    if actual_workspace != expected_workspace:
        raise ControlledExecutionBindingError(
            "launcher result workspace does not match materialized workspace"
        )

    if result.argv != approved.approved_argv:
        raise ControlledExecutionBindingError(
            "launcher result argv does not match Controller-approved argv"
        )


def _requirement_is_completion_required(
    *,
    task_directory: Path,
    requirement_id: str,
) -> bool:
    """Return whether one Requirement blocks completion.

    Missing Requirement State fails closed: an unverifiable Requirement is
    treated as completion-required so environment gaps escalate instead of
    being silently absorbed.
    """

    try:
        document = load_requirement_state(
            task_directory=task_directory,
        )
    except Exception:
        return True

    entry = document.requirements.get(
        requirement_id
    )

    if entry is None:
        return True

    return entry.required


def _environment_binding_conflict(
    workspace: AuditExecutionWorkspace,
    decision_bindings: tuple[
        EnvironmentBinding,
        ...,
    ],
) -> str | None:
    """Detect Product State that collides with an environment binding.

    If ``node_modules`` or ``.venv`` paths are part of the materialized
    Product Snapshot, the corresponding dependency surfaces are Product
    State, not verification environment, and must never be masked by a
    read-only environment binding.
    """

    if not decision_bindings:
        return None

    needs_node_surface = any(
        binding.kind == "node_dependency_surface"
        for binding in decision_bindings
    )

    needs_python_environment = any(
        binding.kind == "python_project_environment"
        for binding in decision_bindings
    )

    if not needs_node_surface and not needs_python_environment:
        return None

    workspace_path = workspace.path

    for surface, prefix in (
        (
            needs_node_surface,
            "node_modules",
        ),
        (
            needs_python_environment,
            ".venv",
        ),
    ):
        if not surface:
            continue

        candidate = workspace_path / prefix

        if candidate.exists() or candidate.is_symlink():
            return (
                f"{prefix} is part of the Product "
                "Snapshot and cannot be masked by a "
                "verification environment binding"
            )

    return None


def _handle_environment_unavailable(
    *,
    task_directory: Path,
    audit_cycle: int,
    plan: AuditPlanDocument,
    context_requirement_revision_id: str,
    context_project_snapshot_id: str,
    request: CandidateControlledExecutionRequest,
    execution_request_index: int,
    expected_execution_id: str,
    candidate_digest: str,
    requirement_id: str,
    classification: (
        VerificationEnvironmentUnavailableClassification
    ),
    required_capability: str,
    missing_capability: str,
    reason: str,
    environment_snapshot_digest: str | None,
) -> EnvironmentUnavailableExecutionDocument:
    """Route one environment-blocked execution by Requirement authority.

    A completion-required Requirement escalates through the structured
    ``verification_environment_unavailable`` error. No EXEC provenance is
    fabricated and no executed Check Result can ever reference the blocked
    reservation.

    A non-blocking Requirement receives one immutable
    environment-unavailable record so the durable Phase B transaction can
    converge without claiming that the Check ran.
    """

    if _requirement_is_completion_required(
        task_directory=task_directory,
        requirement_id=requirement_id,
    ):
        raise VerificationEnvironmentUnavailableError(
            classification=classification,
            required_capability=(
                required_capability
            ),
            missing_capability=(
                missing_capability
            ),
            reason=reason,
            check_id=request.check_id,
            requirement_id=requirement_id,
        )

    return (
        create_reserved_environment_unavailable_execution(
            task_directory=task_directory,
            execution_id=(
                expected_execution_id
            ),
            task_id=plan.task_id,
            audit_cycle=audit_cycle,
            requirement_revision_id=(
                context_requirement_revision_id
            ),
            project_snapshot_id=(
                context_project_snapshot_id
            ),
            requirement_id=requirement_id,
            check_id=request.check_id,
            candidate_digest=candidate_digest,
            execution_request_index=(
                execution_request_index
            ),
            candidate_request=(
                request.request
            ),
            requested_method=(
                request.requested_method
            ),
            requested_argv=(
                tuple(request.argv)
            ),
            classification=classification,
            required_capability=(
                required_capability
            ),
            missing_capability=(
                missing_capability
            ),
            environment_reason=reason,
            environment_snapshot_digest=(
                environment_snapshot_digest
            ),
        )
    )


def execute_candidate_controlled_request(
    *,
    repository_path: Path,
    task_directory: Path,
    audit_cycle: int,
    expected_task_id: str,
    turn: CandidatePhaseBTurn,
    execution_request_index: int,
    expected_execution_id: str,
    timeout_seconds: float = (_DEFAULT_TIMEOUT_SECONDS),
    max_output_characters: int = (_DEFAULT_MAX_OUTPUT_CHARACTERS),
) -> ControlledExecutionOutcome:
    """Execute exactly one candidate request and durably record its facts.

    ``execution_request_index`` is 1-based and binds the resulting EXEC record
    to the exact request position inside the exact CandidatePhaseBTurn.

    ``expected_execution_id`` is owned by the durable Controller transaction.
    This service never allocates a different identity for the request.

    A command failure or timeout is a factual execution outcome and is persisted
    as provenance rather than raised as a service error.

    Environment unavailability is never a product failure. When the required
    verification capability is mechanically absent, no EXEC document is
    created. A completion-required Check escalates through
    ``VerificationEnvironmentUnavailableError``; any other Check receives one
    immutable environment-unavailable record.

    If the launcher raises before returning a factual result, no EXEC document
    is created.

    If execution occurs but provenance persistence fails, the disposable
    workspace is deliberately left in place so the next materialization fails
    closed instead of silently erasing the incomplete execution boundary.
    """

    request = _candidate_request(
        turn=turn,
        execution_request_index=(execution_request_index),
    )

    context = load_audit_context(
        task_directory=task_directory,
        audit_cycle=audit_cycle,
    )

    plan = load_audit_plan(
        task_directory=task_directory,
        audit_cycle=audit_cycle,
        expected_task_id=(expected_task_id),
    )

    added_checks = list_phase_b_added_checks(
        task_directory=task_directory,
        audit_cycle=audit_cycle,
        expected_task_id=(expected_task_id),
    )

    resolved = _resolve_current_check(
        plan=plan,
        added_checks=added_checks,
        check_id=request.check_id,
    )

    if check_result_path(
        task_directory,
        audit_cycle=audit_cycle,
        check_id=request.check_id,
    ).exists():
        raise ControlledExecutionFinalizedCheckError(
            f"cannot execute an already-finalized Check: {request.check_id}"
        )

    next_persistable_execution_id = (
        next_execution_id(
            task_directory
        )
    )

    if (
        expected_execution_id
        != next_persistable_execution_id
    ):
        raise ControlledExecutionBindingError(
            "reserved execution_id is not "
            "the next persistable EXEC identity: "
            f"expected {next_persistable_execution_id}, "
            f"got {expected_execution_id}"
        )

    candidate_digest = (
        candidate_phase_b_turn_digest(
            turn
        )
    )

    # Controller-owned environment authority: always re-discovered fresh.
    # A persisted snapshot is informational runtime state and can never
    # authorize an execution on resume.
    environment_snapshot = (
        discover_verification_environment(
            repository_path,
            task_directory=task_directory,
        )
    )

    persist_verification_environment_snapshot(
        task_directory,
        audit_cycle=audit_cycle,
        snapshot=environment_snapshot,
    )

    sandbox_argv = normalize_workspace_argv(
        request.argv,
        repository_path=repository_path,
    )

    decision = classify_execution_environment(
        argv=sandbox_argv,
        snapshot=environment_snapshot,
        repository_path=repository_path,
    )

    if not decision.available:
        assert decision.classification is not None
        assert decision.required_capability is not None
        assert decision.missing_capability is not None
        assert decision.reason is not None

        blocked = _handle_environment_unavailable(
            task_directory=task_directory,
            audit_cycle=audit_cycle,
            plan=plan,
            context_requirement_revision_id=(
                context.requirement_revision_id
            ),
            context_project_snapshot_id=(
                context.project_snapshot_id
            ),
            request=request,
            execution_request_index=(
                execution_request_index
            ),
            expected_execution_id=(
                expected_execution_id
            ),
            candidate_digest=(
                candidate_digest
            ),
            requirement_id=(
                resolved.requirement_id
            ),
            classification=(
                decision.classification
            ),
            required_capability=(
                decision.required_capability
            ),
            missing_capability=(
                decision.missing_capability
            ),
            reason=decision.reason,
            environment_snapshot_digest=(
                environment_snapshot.digest
            ),
        )

        assert blocked is not None

        return blocked

    needs_environment_executable = any(
        binding.kind == "python_project_environment"
        for binding in decision.bindings
    )

    try:
        if needs_environment_executable:
            verified_environment = (
                verified_project_environment_for(
                    environment_snapshot,
                    repository_path,
                )
            )

            if verified_environment is None:
                raise ControlledExecutionBindingError(
                    "project Python environment is no "
                    "longer verified at approval time"
                )

            approved = (
                approve_environment_controlled_execution_argv(
                    sandbox_argv,
                    verified_environment,
                )
            )
        else:
            approved = (
                approve_controlled_execution_argv(
                    sandbox_argv
                )
            )
    except Exception as exc:
        # Defense in depth: classification approved this argv, but the
        # mechanical command policy still refused it. That refusal is an
        # execution-environment fact, never a product failure.
        blocked = _handle_environment_unavailable(
            task_directory=task_directory,
            audit_cycle=audit_cycle,
            plan=plan,
            context_requirement_revision_id=(
                context.requirement_revision_id
            ),
            context_project_snapshot_id=(
                context.project_snapshot_id
            ),
            request=request,
            execution_request_index=(
                execution_request_index
            ),
            expected_execution_id=(
                expected_execution_id
            ),
            candidate_digest=(
                candidate_digest
            ),
            requirement_id=(
                resolved.requirement_id
            ),
            classification=(
                "execution_policy_unavailable"
            ),
            required_capability=(
                "controlled execution policy "
                "authorization"
            ),
            missing_capability=(
                "controlled execution policy "
                "authorization"
            ),
            reason=str(exc),
            environment_snapshot_digest=(
                environment_snapshot.digest
            ),
        )

        assert blocked is not None

        return blocked

    # Provenance distinguishes the Auditor's exact request from the
    # Controller-approved sandbox argv. The approval functions received the
    # normalized argv, so restore the original candidate only in the
    # requested field; approved_argv remains the command actually executed.
    approved = replace(
        approved,
        requested_argv=tuple(request.argv),
    )

    try:
        workspace = materialize_audit_execution_workspace(
            task_directory=task_directory,
            repository_path=repository_path,
            audit_cycle=audit_cycle,
        )
    except AuditExecutionWorkspaceError as exc:
        blocked = _handle_environment_unavailable(
            task_directory=task_directory,
            audit_cycle=audit_cycle,
            plan=plan,
            context_requirement_revision_id=(
                context.requirement_revision_id
            ),
            context_project_snapshot_id=(
                context.project_snapshot_id
            ),
            request=request,
            execution_request_index=(
                execution_request_index
            ),
            expected_execution_id=(
                expected_execution_id
            ),
            candidate_digest=(
                candidate_digest
            ),
            requirement_id=(
                resolved.requirement_id
            ),
            classification=(
                "workspace_preparation_failed"
            ),
            required_capability=(
                "disposable execution workspace"
            ),
            missing_capability=(
                "disposable execution workspace"
            ),
            reason=str(exc),
            environment_snapshot_digest=(
                environment_snapshot.digest
            ),
        )

        assert blocked is not None

        return blocked

    if workspace.project_snapshot_id != context.project_snapshot_id:
        _cleanup_unexecuted_workspace(workspace)

        raise ControlledExecutionBindingError(
            "execution workspace Project Snapshot does not match audit context"
        )

    binding_conflict = _environment_binding_conflict(
        workspace,
        decision.bindings,
    )

    if binding_conflict is not None:
        _cleanup_unexecuted_workspace(workspace)

        blocked = _handle_environment_unavailable(
            task_directory=task_directory,
            audit_cycle=audit_cycle,
            plan=plan,
            context_requirement_revision_id=(
                context.requirement_revision_id
            ),
            context_project_snapshot_id=(
                context.project_snapshot_id
            ),
            request=request,
            execution_request_index=(
                execution_request_index
            ),
            expected_execution_id=(
                expected_execution_id
            ),
            candidate_digest=(
                candidate_digest
            ),
            requirement_id=(
                resolved.requirement_id
            ),
            classification=(
                "execution_policy_unavailable"
            ),
            required_capability=(
                "verification environment binding"
            ),
            missing_capability=(
                "snapshot-excluded dependency surface"
            ),
            reason=binding_conflict,
            environment_snapshot_digest=(
                environment_snapshot.digest
            ),
        )

        assert blocked is not None

        return blocked

    copy_on_write_mounts = tuple(
        SandboxCopyOnWriteBindMount(
            source=Path(binding.source_path),
            target=binding.target_path,
        )
        for binding in decision.bindings
        if binding.kind == "node_dependency_surface"
    )

    bind_mounts = tuple(
        SandboxReadOnlyBindMount(
            source=Path(binding.source_path),
            target=binding.target_path,
        )
        for binding in decision.bindings
        if binding.kind != "node_dependency_surface"
    )

    started_at = _utc_now_iso()

    try:
        result = run_linux_namespace_command(
            workspace=workspace.path,
            argv=(approved.approved_argv),
            timeout_seconds=(timeout_seconds),
            max_output_characters=(max_output_characters),
            read_only_binds=(bind_mounts),
            copy_on_write_binds=(
                copy_on_write_mounts
            ),
        )
    except (
        ControlledExecutionSandboxUnavailable
    ) as exc:
        _cleanup_unexecuted_workspace(workspace)

        blocked = _handle_environment_unavailable(
            task_directory=task_directory,
            audit_cycle=audit_cycle,
            plan=plan,
            context_requirement_revision_id=(
                context.requirement_revision_id
            ),
            context_project_snapshot_id=(
                context.project_snapshot_id
            ),
            request=request,
            execution_request_index=(
                execution_request_index
            ),
            expected_execution_id=(
                expected_execution_id
            ),
            candidate_digest=(
                candidate_digest
            ),
            requirement_id=(
                resolved.requirement_id
            ),
            classification=(
                "execution_policy_unavailable"
            ),
            required_capability=(
                "permitted command runtime"
            ),
            missing_capability=(
                "linux_namespace_v1 sandbox provider"
            ),
            reason=str(exc),
            environment_snapshot_digest=(
                environment_snapshot.digest
            ),
        )

        assert blocked is not None

        return blocked
    except Exception:
        _cleanup_unexecuted_workspace(workspace)
        raise

    completed_at = _utc_now_iso()

    _validate_execution_binding(
        expected_task_id=(expected_task_id),
        plan=plan,
        context_project_snapshot_id=(context.project_snapshot_id),
        workspace=workspace,
        approved=approved,
        result=result,
    )

    document = ControlledExecutionProvenanceDocument(
        schema_version=1,
        execution_id=(
            expected_execution_id
        ),
        task_id=plan.task_id,
        audit_cycle=audit_cycle,
        requirement_revision_id=(context.requirement_revision_id),
        project_snapshot_id=(context.project_snapshot_id),
        requirement_id=(resolved.requirement_id),
        check_id=request.check_id,
        candidate_digest=(candidate_digest),
        execution_request_index=(execution_request_index),
        candidate_request=(request.request),
        requested_method=(request.requested_method),
        command_policy_version=(approved.policy_version),
        dependency_policy=(approved.dependency_policy),
        requested_argv=(approved.requested_argv),
        approved_argv=(approved.approved_argv),
        executable_path=(approved.executable_path),
        project_fingerprint=(workspace.project_fingerprint),
        workspace_file_count=(workspace.file_count),
        sandbox_provider=(result.provider),
        filesystem_policy=(
            "snapshot_workspace_chroot_ephemeral_dependencies_v2"
            if copy_on_write_mounts
            else "snapshot_workspace_chroot_v1"
        ),
        network_policy=("isolated_network_namespace_v1"),
        privilege_policy=("drop_all_caps_no_new_privs_v1"),
        actual_argv=(result.argv),
        timeout_seconds=(timeout_seconds),
        max_output_characters=(max_output_characters),
        started_at=started_at,
        completed_at=completed_at,
        status=result.status,
        exit_code=(result.exit_code),
        stdout=result.stdout,
        stderr=result.stderr,
        duration_seconds=(result.duration_seconds),
        environment=(
            ExecutionEnvironmentIdentity(
                environment_snapshot_digest=(
                    environment_snapshot.digest
                ),
                bindings=tuple(
                    ExecutionEnvironmentBinding(
                        kind=binding.kind,
                        source_path=(
                            binding.source_path
                        ),
                        target_path=(
                            binding.target_path
                        ),
                        structural_digest=(
                            binding.structural_digest
                        ),
                    )
                    for binding in decision.bindings
                ),
            )
        ),
    )

    persisted = persist_execution_provenance(
        task_directory=task_directory,
        document=document,
    )

    _cleanup_successful_workspace(workspace)

    return persisted
