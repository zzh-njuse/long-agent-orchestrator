"""Task Audit integration tests for verification-environment gaps.

Covers Phase 4 TEST 11, TEST 12 (runtime detail), TEST 16 (legacy
system-runtime behavior preserved), TEST 17, TEST 18 (transaction half),
and TEST 19 (resume authority portion).
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

import long_agent_orchestrator.controlled_execution_service as service
import long_agent_orchestrator.phase_b_transaction as transaction
from long_agent_orchestrator.audit_execution_workspace import (
    AuditExecutionWorkspace,
    AuditExecutionWorkspaceError,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
)
from long_agent_orchestrator.controlled_execution_environment_unavailable import (
    EnvironmentUnavailableExecutionDocument,
    create_reserved_environment_unavailable_execution,
    load_environment_unavailable_execution,
)
from long_agent_orchestrator.controlled_execution_launcher import (
    SandboxExecutionResult,
)
from long_agent_orchestrator.controlled_execution_policy import (
    ApprovedControlledExecutionCommand,
)
from long_agent_orchestrator.controlled_execution_provenance import (
    next_execution_id,
)
from long_agent_orchestrator.controlled_execution_service import (
    execute_candidate_controlled_request,
)
from long_agent_orchestrator.phase_b_ingestion import (
    PhaseBPreflightResult,
    ResolvedPhaseBExecutionRequest,
)
from long_agent_orchestrator.phase_b_protocol import (
    CandidatePhaseBTurn,
    parse_candidate_phase_b_turn,
)
from long_agent_orchestrator.phase_b_transaction import (
    PhaseBControlledExecutionPendingError,
    commit_phase_b_transaction,
    create_phase_b_transaction_intent,
    reconcile_phase_b_transaction,
)
from long_agent_orchestrator.repair_runtime_service import (
    RepairRuntimeService,
)
from long_agent_orchestrator.task_audit_completion_runtime import (
    TaskAuditCompletionRuntimeService,
)
from long_agent_orchestrator.task_audit_coordinator import (
    TaskAuditCoordinator,
)
from long_agent_orchestrator.verification_environment_capabilities import (
    VerificationEnvironmentUnavailableError,
)


def _state(
    tmp_path: Path,
) -> AutonomousState:
    return AutonomousState(
        task_id="task-1",
        repository_path=str(tmp_path / "repo"),
        task_description="phase 4 environment test",
        base_commit="deadbeef",
        status=cast(Any, "paused"),
        plan_required=True,
        handoff_ready=False,
        last_stage_result="plan_exhausted",
    )


class _EnvironmentBlockedCoordinator:
    """Raises one scripted environment-unavailable error."""

    def __init__(
        self,
        *,
        task_directory: Path,
        error: VerificationEnvironmentUnavailableError,
    ) -> None:
        self.runtime = SimpleNamespace(
            task_directory=task_directory,
        )
        self._error = error

    def run(self, **_: object) -> None:
        raise self._error


# TEST 11: a completion-required Check whose verification environment is
# unavailable escalates to HUMAN_REQUIRED(verification_environment_unavailable).
def test_completion_runtime_escalates_environment_unavailable(
    tmp_path: Path,
) -> None:
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    error = VerificationEnvironmentUnavailableError(
        classification=(
            "project_dependency_unavailable"
        ),
        required_capability=(
            "node dependency surface"
        ),
        missing_capability=(
            "node_modules dependency surface"
        ),
        reason=(
            "the Node runtime is available but the "
            "project node_modules dependency surface "
            "is missing"
        ),
        check_id="CHK-000001",
        requirement_id="REQ-001",
    )

    coordinator = _EnvironmentBlockedCoordinator(
        task_directory=task_directory,
        error=error,
    )

    runtime_service = TaskAuditCompletionRuntimeService(
        coordinator=cast(
            TaskAuditCoordinator,
            coordinator,
        ),
        repair_runtime=cast(
            RepairRuntimeService,
            SimpleNamespace(),
        ),
    )

    result = runtime_service.run(
        state=_state(tmp_path),
        model_max_turns=5,
        phase_b_max_interactions=2,
    )

    assert result.mode == "human_required"
    assert result.is_human_required
    assert result.state.status == "human_required"
    assert (
        result.state.human_required_reason
        == "verification_environment_unavailable"
    )

    detail = result.state.human_required_detail

    assert detail is not None
    assert "CHK-000001" in detail
    assert "REQ-001" in detail
    assert "node dependency surface" in detail

    # Durable: reload preserves the escalation.
    reloaded = load_autonomous_state(task_directory)

    assert reloaded is not None
    assert reloaded.status == "human_required"
    assert (
        reloaded.human_required_reason
        == "verification_environment_unavailable"
    )


# TEST 12: the escalation detail contains check/capability identity and
# never leaks environment variables or secrets.
def test_environment_detail_contains_identity_not_secrets(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    secret = "PHASE4-LIVE-SECRET-abc123"

    monkeypatch.setenv(
        "PHASE4_TOKEN",
        secret,
    )

    task_directory = tmp_path / "task"
    task_directory.mkdir()

    error = VerificationEnvironmentUnavailableError(
        classification=(
            "executable_unavailable"
        ),
        required_capability=(
            "executable npm"
        ),
        missing_capability=(
            "executable npm from the sandbox "
            "system-runtime PATH"
        ),
        reason=(
            "npm is not resolvable from the sandbox "
            "system-runtime PATH"
        ),
        check_id="CHK-000002",
        requirement_id="REQ-002",
    )

    coordinator = _EnvironmentBlockedCoordinator(
        task_directory=task_directory,
        error=error,
    )

    runtime_service = TaskAuditCompletionRuntimeService(
        coordinator=cast(
            TaskAuditCoordinator,
            coordinator,
        ),
        repair_runtime=cast(
            RepairRuntimeService,
            SimpleNamespace(),
        ),
    )

    result = runtime_service.run(
        state=_state(tmp_path),
        model_max_turns=5,
        phase_b_max_interactions=2,
    )

    detail = result.state.human_required_detail

    assert detail is not None
    assert "CHK-000002" in detail
    assert "REQ-002" in detail
    assert "executable npm" in detail
    assert secret not in detail
    assert "PHASE4_TOKEN" not in detail


def _install_service_runtime(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    required: bool | None,
    materialize_error: Exception | None = None,
) -> tuple[
    Path,
    Path,
    Path,
]:
    repository = tmp_path / "repository"
    task = tmp_path / "task"
    workspace_path = tmp_path / "workspace"

    repository.mkdir()
    task.mkdir()

    phase_a_check = SimpleNamespace(
        check_id="CHK-000001"
    )

    plan = SimpleNamespace(
        task_id="task-1",
        requirements={
            "REQ-001": SimpleNamespace(
                checks=(phase_a_check,)
            )
        },
    )

    context = SimpleNamespace(
        requirement_revision_id=(
            "REQREV-000001"
        ),
        project_snapshot_id=(
            "SNAP-000001"
        ),
    )

    monkeypatch.setattr(
        service,
        "load_audit_context",
        lambda **_: context,
    )

    monkeypatch.setattr(
        service,
        "load_audit_plan",
        lambda **_: plan,
    )

    monkeypatch.setattr(
        service,
        "list_phase_b_added_checks",
        lambda **_: (),
    )

    monkeypatch.setattr(
        service,
        "check_result_path",
        lambda *args, **kwargs: (
            task
            / "checks"
            / (str(kwargs["check_id"]) + ".json")
        ),
    )

    monkeypatch.setattr(
        service,
        "next_execution_id",
        lambda _: "EXEC-000001",
    )

    if required is None:

        def missing_requirement_state(
            **_: object,
        ) -> None:
            raise FileNotFoundError(
                "requirement-state.json absent"
            )

        monkeypatch.setattr(
            service,
            "load_requirement_state",
            missing_requirement_state,
        )
    else:
        entry = SimpleNamespace(required=required)

        document = SimpleNamespace(
            requirements={"REQ-001": entry},
        )

        monkeypatch.setattr(
            service,
            "load_requirement_state",
            lambda **_: document,
        )

    def materialize(
        **_: object,
    ) -> AuditExecutionWorkspace:
        if materialize_error is not None:
            raise materialize_error

        workspace_path.mkdir()

        return AuditExecutionWorkspace(
            audit_cycle=1,
            project_snapshot_id=(
                "SNAP-000001"
            ),
            project_fingerprint=(
                "sha256:" + ("a" * 64)
            ),
            path=workspace_path,
            file_count=1,
        )

    monkeypatch.setattr(
        service,
        "materialize_audit_execution_workspace",
        materialize,
    )

    approved = ApprovedControlledExecutionCommand(
        policy_version=("system_runtime_v1"),
        dependency_policy=(
            "system_runtime_only"
        ),
        requested_argv=(
            "python3",
            "-V",
        ),
        approved_argv=(
            "/usr/bin/python3",
            "-V",
        ),
        executable_path=("/usr/bin/python3"),
    )

    monkeypatch.setattr(
        service,
        "approve_controlled_execution_argv",
        lambda argv: approved,
    )

    def run(
        **_: object,
    ) -> SandboxExecutionResult:
        return SandboxExecutionResult(
            provider=("linux_namespace_v1"),
            status="passed",
            argv=(
                "/usr/bin/python3",
                "-V",
            ),
            workspace=workspace_path,
            exit_code=0,
            stdout="Python 3\n",
            stderr="",
            duration_seconds=0.1,
        )

    monkeypatch.setattr(
        service,
        "run_linux_namespace_command",
        run,
    )

    times = iter(
        (
            "2026-08-06T16:00:00+00:00",
            "2026-08-06T16:00:01+00:00",
        )
    )

    monkeypatch.setattr(
        service,
        "_utc_now_iso",
        lambda: next(times),
    )

    return (
        repository,
        task,
        workspace_path,
    )


def _turn() -> CandidatePhaseBTurn:
    return parse_candidate_phase_b_turn(
        {
            "schema_version": 1,
            "execution_requests": [
                {
                    "check_id": "CHK-000001",
                    "requested_method": (
                        "test_execution"
                    ),
                    "executor": "command",
                    "request": (
                        "Run the requested check."
                    ),
                    "argv": [
                        "python3",
                        "-V",
                    ],
                }
            ],
            "phase_complete": False,
        }
    )


# TEST 17: workspace preparation failure is an environment fact, never a
# product Requirement failure.
def test_workspace_preparation_failure_is_environment(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task, workspace = (
        _install_service_runtime(
            monkeypatch,
            tmp_path,
            required=True,
            materialize_error=(
                AuditExecutionWorkspaceError(
                    "snapshot entry disappeared"
                )
            ),
        )
    )

    with pytest.raises(
        VerificationEnvironmentUnavailableError
    ) as excinfo:
        execute_candidate_controlled_request(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            turn=_turn(),
            execution_request_index=1,
            expected_execution_id="EXEC-000001",
        )

    assert (
        excinfo.value.classification
        == "workspace_preparation_failed"
    )
    assert excinfo.value.check_id == "CHK-000001"

    # No provenance was fabricated and no workspace remains.
    assert next_execution_id(task) == "EXEC-000001"
    assert not workspace.exists()


def test_workspace_failure_for_optional_requirement_records(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task, workspace = (
        _install_service_runtime(
            monkeypatch,
            tmp_path,
            required=False,
            materialize_error=(
                AuditExecutionWorkspaceError(
                    "snapshot entry disappeared"
                )
            ),
        )
    )

    outcome = execute_candidate_controlled_request(
        repository_path=repository,
        task_directory=task,
        audit_cycle=1,
        expected_task_id="task-1",
        turn=_turn(),
        execution_request_index=1,
        expected_execution_id="EXEC-000001",
    )

    assert isinstance(
        outcome,
        EnvironmentUnavailableExecutionDocument,
    )
    assert (
        outcome.classification
        == "workspace_preparation_failed"
    )


# TEST 16: legacy/system-runtime behavior is preserved — a healthy
# system-runtime execution still produces ordinary EXEC provenance and
# the same lifecycle as before Phase 4.
def test_system_runtime_execution_behavior_preserved(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task, workspace = (
        _install_service_runtime(
            monkeypatch,
            tmp_path,
            required=True,
        )
    )

    persisted: list[object] = []

    def persist(
        *,
        task_directory: Path,
        document: object,
    ) -> object:
        persisted.append(document)
        return document

    monkeypatch.setattr(
        service,
        "persist_execution_provenance",
        persist,
    )

    document = execute_candidate_controlled_request(
        repository_path=repository,
        task_directory=task,
        audit_cycle=1,
        expected_task_id="task-1",
        turn=_turn(),
        execution_request_index=1,
        expected_execution_id="EXEC-000001",
    )

    assert document.execution_id == "EXEC-000001"
    assert document.status == "passed"
    assert document.command_policy_version == (
        "system_runtime_v1"
    )
    assert document.dependency_policy == (
        "system_runtime_only"
    )
    assert len(persisted) == 1
    assert not workspace.exists()


def _install_transaction_runtime(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> tuple[
    Path,
    Path,
]:
    repository = tmp_path / "repository"
    task = tmp_path / "task"

    repository.mkdir()
    task.mkdir()

    plan = SimpleNamespace(
        task_id="task-1",
        requirements={
            "REQ-001": SimpleNamespace(
                checks=(
                    SimpleNamespace(
                        check_id="CHK-000001"
                    ),
                )
            )
        },
    )

    context = SimpleNamespace(
        requirement_revision_id=(
            "REQREV-000001"
        ),
        project_snapshot_id=(
            "SNAP-000001"
        ),
    )

    monkeypatch.setattr(
        transaction,
        "load_audit_plan",
        lambda **kwargs: plan,
    )

    monkeypatch.setattr(
        transaction,
        "load_audit_context",
        lambda **kwargs: context,
    )

    monkeypatch.setattr(
        transaction,
        "list_phase_b_added_checks",
        lambda **kwargs: (),
    )

    monkeypatch.setattr(
        transaction,
        "next_evidence_id",
        lambda task_directory: "EVID-000010",
    )

    monkeypatch.setattr(
        transaction,
        "assert_audit_cycle_snapshot_current",
        lambda **kwargs: SimpleNamespace(
            project_snapshot_id=(
                "SNAP-000001"
            )
        ),
    )

    return repository, task


def _execution_turn_and_preflight() -> tuple[
    CandidatePhaseBTurn,
    PhaseBPreflightResult,
]:
    turn = parse_candidate_phase_b_turn(
        {
            "schema_version": 1,
            "execution_requests": [
                {
                    "check_id": "CHK-000001",
                    "requested_method": (
                        "test_execution"
                    ),
                    "executor": "command",
                    "request": (
                        "Run the Node test suite."
                    ),
                    "argv": [
                        "npm",
                        "test",
                    ],
                }
            ],
            "phase_complete": False,
        }
    )

    preflight = PhaseBPreflightResult(
        project_snapshot_id=("SNAP-000001"),
        add_check_proposals=(),
        observations=(),
        check_result_proposals=(),
        phase_complete_requested=False,
        execution_requests=(
            ResolvedPhaseBExecutionRequest(
                requirement_id="REQ-001",
                candidate=(
                    turn.execution_requests[0]
                ),
            ),
        ),
    )

    return turn, preflight


# TEST 18 (transaction half): a durable transaction converges when the
# blocked reservation carries one immutable environment-unavailable
# record; no EXEC is fabricated and no re-execution is attempted.
def test_transaction_commit_accepts_environment_record(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task = _install_transaction_runtime(
        monkeypatch,
        tmp_path,
    )

    turn, preflight = _execution_turn_and_preflight()

    intent = create_phase_b_transaction_intent(
        repository_path=repository,
        task_directory=task,
        audit_cycle=1,
        expected_task_id="task-1",
        turn=turn,
        preflight=preflight,
    )

    assert len(intent.planned_executions) == 1

    planned = intent.planned_executions[0]

    # Without any durable fact the commit fails closed.
    with pytest.raises(
        PhaseBControlledExecutionPendingError
    ):
        commit_phase_b_transaction(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            transaction_id=(
                intent.transaction_id
            ),
        )

    create_reserved_environment_unavailable_execution(
        task_directory=task,
        execution_id=(
            planned.execution_id
        ),
        task_id=intent.task_id,
        audit_cycle=1,
        requirement_revision_id=(
            intent.requirement_revision_id
        ),
        project_snapshot_id=(
            intent.project_snapshot_id
        ),
        requirement_id=(
            planned.requirement_id
        ),
        check_id=planned.check_id,
        candidate_digest=(
            intent.candidate_digest
        ),
        execution_request_index=(
            planned.source_action_index
        ),
        candidate_request=(
            turn.execution_requests[0].request
        ),
        requested_method=(
            turn.execution_requests[0]
            .requested_method
        ),
        requested_argv=tuple(
            turn.execution_requests[0].argv
        ),
        classification=(
            "project_dependency_unavailable"
        ),
        required_capability=(
            "node dependency surface"
        ),
        missing_capability=(
            "node_modules dependency surface"
        ),
        environment_reason=(
            "the Node runtime is available but the "
            "project node_modules dependency surface "
            "is missing"
        ),
        environment_snapshot_digest=(
            "ab" * 32
        ),
    )

    def explode(**_: object) -> None:
        raise AssertionError(
            "reconciliation must not re-execute a "
            "reservation satisfied by an "
            "environment-unavailable record"
        )

    monkeypatch.setattr(
        transaction,
        "execute_candidate_controlled_request",
        explode,
    )

    reconciled = reconcile_phase_b_transaction(
        repository_path=repository,
        task_directory=task,
        audit_cycle=1,
        expected_task_id="task-1",
        transaction_id=(
            intent.transaction_id
        ),
    )

    assert reconciled.transaction.committed
    assert reconciled.reused_execution_ids == (
        planned.execution_id,
    )
    assert reconciled.created_execution_ids == ()
    assert reconciled.commit_created

    record = (
        load_environment_unavailable_execution(
            task_directory=task,
            audit_cycle=1,
            execution_id=(
                planned.execution_id
            ),
        )
    )

    assert record is not None
    assert record.check_id == "CHK-000001"


# TEST 19 (resume authority portion): the EXEC identity space is shared —
# an environment-unavailable record consumed EXEC-000001 permanently, and
# no stale checkpoint can reuse or shadow it.
def test_environment_record_consumes_execution_identity(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task = _install_transaction_runtime(
        monkeypatch,
        tmp_path,
    )

    turn, preflight = _execution_turn_and_preflight()

    intent = create_phase_b_transaction_intent(
        repository_path=repository,
        task_directory=task,
        audit_cycle=1,
        expected_task_id="task-1",
        turn=turn,
        preflight=preflight,
    )

    planned = intent.planned_executions[0]

    request = turn.execution_requests[0]

    create_reserved_environment_unavailable_execution(
        task_directory=task,
        execution_id=(
            planned.execution_id
        ),
        task_id=intent.task_id,
        audit_cycle=1,
        requirement_revision_id=(
            intent.requirement_revision_id
        ),
        project_snapshot_id=(
            intent.project_snapshot_id
        ),
        requirement_id=(
            planned.requirement_id
        ),
        check_id=planned.check_id,
        candidate_digest=(
            intent.candidate_digest
        ),
        execution_request_index=(
            planned.source_action_index
        ),
        candidate_request=request.request,
        requested_method=(
            request.requested_method
        ),
        requested_argv=tuple(request.argv),
        classification=(
            "project_dependency_unavailable"
        ),
        required_capability=(
            "node dependency surface"
        ),
        missing_capability=(
            "node_modules dependency surface"
        ),
        environment_reason=(
            "node_modules dependency surface missing"
        ),
        environment_snapshot_digest=None,
    )

    # The reservation identity is consumed task-globally.
    assert next_execution_id(task) == "EXEC-000002"

    # A second record cannot shadow the same identity.
    from long_agent_orchestrator.controlled_execution_environment_unavailable import (
        EnvironmentUnavailableRecordConflictError,
    )

    with pytest.raises(
        EnvironmentUnavailableRecordConflictError
    ):
        create_reserved_environment_unavailable_execution(
            task_directory=task,
            execution_id=(
                planned.execution_id
            ),
            task_id=intent.task_id,
            audit_cycle=1,
            requirement_revision_id=(
                intent.requirement_revision_id
            ),
            project_snapshot_id=(
                intent.project_snapshot_id
            ),
            requirement_id=(
                planned.requirement_id
            ),
            check_id=planned.check_id,
            candidate_digest=(
                intent.candidate_digest
            ),
            execution_request_index=(
                planned.source_action_index
            ),
            candidate_request=request.request,
            requested_method=(
                request.requested_method
            ),
            requested_argv=tuple(request.argv),
            classification=(
                "project_dependency_unavailable"
            ),
            required_capability=(
                "node dependency surface"
            ),
            missing_capability=(
                "node_modules dependency surface"
            ),
            environment_reason=(
                "duplicate shadow attempt"
            ),
            environment_snapshot_digest=None,
        )
