"""Tests for the controlled-execution vertical integration boundary."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

import long_agent_orchestrator.controlled_execution_service as service
from long_agent_orchestrator.audit_execution_workspace import (
    AuditExecutionWorkspace,
    audit_execution_workspace_path,
)
from long_agent_orchestrator.audit_plan import (
    create_audit_plan,
    parse_candidate_audit_plan,
)
from long_agent_orchestrator.audit_runtime import (
    activate_requirement_revision,
    bootstrap_audit_runtime,
)
from long_agent_orchestrator.controlled_execution_launcher import (
    ControlledExecutionSandboxUnavailable,
    SandboxExecutionResult,
)
from long_agent_orchestrator.controlled_execution_policy import (
    ApprovedControlledExecutionCommand,
)
from long_agent_orchestrator.controlled_execution_provenance import (
    load_execution_provenance,
)
from long_agent_orchestrator.controlled_execution_sandbox import (
    probe_linux_namespace_sandbox,
)
from long_agent_orchestrator.controlled_execution_service import (
    ControlledExecutionBindingError,
    ControlledExecutionFinalizedCheckError,
    ControlledExecutionRequestIndexError,
    ControlledExecutionUnknownCheckError,
    execute_candidate_controlled_request,
)
from long_agent_orchestrator.phase_b_protocol import (
    CandidatePhaseBTurn,
    parse_candidate_phase_b_turn,
)
from long_agent_orchestrator.requirement_revision import (
    create_requirement_revision,
)
from long_agent_orchestrator.verification_environment_capabilities import (
    VerificationEnvironmentUnavailableError,
)


def _live_git(
    repository: Path,
    *args: str,
) -> str:
    result = subprocess.run(
        [
            "git",
            "-C",
            str(repository),
            *args,
        ],
        check=True,
        capture_output=True,
        text=True,
    )

    return result.stdout.strip()


def _require_live_provider() -> None:
    capability = probe_linux_namespace_sandbox()

    if not capability.available:
        pytest.skip(capability.reason or ("linux namespace sandbox unavailable"))


def _setup_live_audit_cycle(
    tmp_path: Path,
) -> tuple[
    Path,
    Path,
]:
    repository = tmp_path / "live-repository"

    task_directory = tmp_path / "live-task"

    repository.mkdir()

    _live_git(
        repository,
        "init",
        "-q",
    )

    _live_git(
        repository,
        "config",
        "user.email",
        "live@example.com",
    )

    _live_git(
        repository,
        "config",
        "user.name",
        "Live Test",
    )

    (repository / "README.md").write_text(
        "# live controlled execution\n",
        encoding="utf-8",
    )

    requirement_source = repository / "requirements.md"

    requirement_source.write_text(
        """\\
# Authoritative Requirements

## Functional Requirements

### REQ-001 — Example behavior

Required: yes
Verification: auto

Requirement:
Perform the required behavior.

Preconditions:
- The system is ready.

Acceptance:
- The primary behavior is observable.
- The resulting state is correct.

Failure Behavior:
- Invalid input fails safely.

Verification Constraints:
- Verification must inspect the externally observable result.
""",
        encoding="utf-8",
    )

    _live_git(
        repository,
        "add",
        "README.md",
        "requirements.md",
    )

    _live_git(
        repository,
        "commit",
        "-q",
        "-m",
        "initial",
    )

    revision = create_requirement_revision(
        repository_path=repository,
        task_directory=task_directory,
        source_paths=[
            requirement_source,
        ],
    )

    activate_requirement_revision(
        task_directory=task_directory,
        requirement_revision_id=(revision.requirement_revision_id),
    )

    bootstrap = bootstrap_audit_runtime(
        repository_path=repository,
        task_directory=task_directory,
    )

    assert bootstrap is not None
    assert bootstrap.audit_context.audit_cycle == 1

    candidate = parse_candidate_audit_plan(
        {
            "schema_version": 1,
            "requirements": {
                "REQ-001": {
                    "checks": [
                        {
                            "covers": [
                                "REQ",
                                "ACC-1",
                            ],
                            "applies_preconditions": [
                                "PRE-1",
                            ],
                            "verification_constraints": [
                                "VC-1",
                            ],
                            "role": "normal",
                            "preferred_method": ("runtime_interaction"),
                            "intent": ("Verify the primary required behavior."),
                        },
                        {
                            "covers": [
                                "ACC-2",
                                "FAIL-1",
                            ],
                            "applies_preconditions": [
                                "PRE-1",
                            ],
                            "verification_constraints": [
                                "VC-1",
                            ],
                            "role": "challenge",
                            "preferred_method": ("runtime_interaction"),
                            "intent": ("Exercise an invalid or conflicting path."),
                        },
                    ]
                }
            },
        }
    )

    create_audit_plan(
        task_id="live-task",
        task_directory=task_directory,
        audit_cycle=1,
        candidate=candidate,
    )

    return (
        repository,
        task_directory,
    )


def _turn(
    *,
    check_id: str = "CHK-000001",
) -> CandidatePhaseBTurn:
    return parse_candidate_phase_b_turn(
        {
            "schema_version": 1,
            "execution_requests": [
                {
                    "check_id": check_id,
                    "requested_method": ("test_execution"),
                    "executor": "command",
                    "request": ("Run the requested behavior check."),
                    "argv": [
                        "python3",
                        "-V",
                    ],
                }
            ],
            "phase_complete": False,
        }
    )


def _install_runtime(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> tuple[
    Path,
    Path,
    Path,
    list[object],
]:
    repository = tmp_path / "repository"
    task = tmp_path / "task"
    workspace_path = tmp_path / "workspace"

    repository.mkdir()
    task.mkdir()

    phase_a_check = SimpleNamespace(check_id="CHK-000001")

    plan = SimpleNamespace(
        task_id="task-1",
        requirements={"REQ-001": SimpleNamespace(checks=(phase_a_check,))},
    )

    context = SimpleNamespace(
        requirement_revision_id=("REQREV-000001"),
        project_snapshot_id=("SNAP-000001"),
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
        lambda *args, **kwargs: task / "checks" / (str(kwargs["check_id"]) + ".json"),
    )

    approved = ApprovedControlledExecutionCommand(
        policy_version=("system_runtime_v1"),
        dependency_policy=("system_runtime_only"),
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

    monkeypatch.setattr(
        service,
        "next_execution_id",
        lambda _: "EXEC-000001",
    )

    def materialize(
        **_: object,
    ) -> AuditExecutionWorkspace:
        workspace_path.mkdir()

        (workspace_path / "snapshot.txt").write_text(
            "snapshot\n",
            encoding="utf-8",
        )

        return AuditExecutionWorkspace(
            audit_cycle=1,
            project_snapshot_id=("SNAP-000001"),
            project_fingerprint=("sha256:" + ("a" * 64)),
            path=workspace_path,
            file_count=1,
        )

    monkeypatch.setattr(
        service,
        "materialize_audit_execution_workspace",
        materialize,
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
            "2026-08-04T16:00:00+00:00",
            "2026-08-04T16:00:01+00:00",
        )
    )

    monkeypatch.setattr(
        service,
        "_utc_now_iso",
        lambda: next(times),
    )

    persisted: list[object] = []

    def persist(
        *,
        task_directory: Path,
        document: object,
    ) -> object:
        assert task_directory == task

        persisted.append(document)

        return document

    monkeypatch.setattr(
        service,
        "persist_execution_provenance",
        persist,
    )

    return (
        repository,
        task,
        workspace_path,
        persisted,
    )


def test_phase_a_request_executes_and_persists_provenance(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    (
        repository,
        task,
        workspace,
        persisted,
    ) = _install_runtime(
        monkeypatch,
        tmp_path,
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

    assert document.execution_id == ("EXEC-000001")
    assert document.requirement_id == ("REQ-001")
    assert document.check_id == ("CHK-000001")

    assert document.execution_request_index == 1

    assert len(document.candidate_digest) == 64

    assert document.requested_argv == (
        "python3",
        "-V",
    )

    assert document.approved_argv == (
        "/usr/bin/python3",
        "-V",
    )

    assert document.actual_argv == (document.approved_argv)

    assert document.status == "passed"
    assert len(persisted) == 1

    assert not workspace.exists()


def test_reserved_execution_id_must_match_next_persistable_identity(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    (
        repository,
        task,
        workspace,
        persisted,
    ) = _install_runtime(
        monkeypatch,
        tmp_path,
    )

    with pytest.raises(
        ControlledExecutionBindingError,
        match=(
            "reserved execution_id is not "
            "the next persistable EXEC identity"
        ),
    ):
        execute_candidate_controlled_request(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            turn=_turn(),
            execution_request_index=1,
            expected_execution_id=(
                "EXEC-000002"
            ),
        )

    assert persisted == []
    assert not workspace.exists()


def test_phase_b_added_check_is_resolved(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    (
        repository,
        task,
        _workspace,
        _persisted,
    ) = _install_runtime(
        monkeypatch,
        tmp_path,
    )

    monkeypatch.setattr(
        service,
        "list_phase_b_added_checks",
        lambda **_: (
            SimpleNamespace(
                check_id=("CHK-000002"),
                requirement_id=("REQ-002"),
            ),
        ),
    )

    document = execute_candidate_controlled_request(
        repository_path=repository,
        task_directory=task,
        audit_cycle=1,
        expected_task_id="task-1",
        turn=_turn(check_id="CHK-000002"),
        execution_request_index=1,
        expected_execution_id="EXEC-000001",
    )

    assert document.requirement_id == ("REQ-002")

    assert document.check_id == ("CHK-000002")


def test_unknown_check_fails_before_execution(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    (
        repository,
        task,
        workspace,
        persisted,
    ) = _install_runtime(
        monkeypatch,
        tmp_path,
    )

    with pytest.raises(
        ControlledExecutionUnknownCheckError,
        match="unknown current-cycle",
    ):
        execute_candidate_controlled_request(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            turn=_turn(check_id="CHK-999999"),
            execution_request_index=1,
            expected_execution_id="EXEC-000001",
        )

    assert not workspace.exists()
    assert persisted == []


def test_finalized_check_fails_before_execution(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    (
        repository,
        task,
        workspace,
        persisted,
    ) = _install_runtime(
        monkeypatch,
        tmp_path,
    )

    result = task / "checks" / "CHK-000001.json"

    result.parent.mkdir()
    result.write_text(
        "{}",
        encoding="utf-8",
    )

    with pytest.raises(
        ControlledExecutionFinalizedCheckError,
        match="already-finalized",
    ):
        execute_candidate_controlled_request(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            turn=_turn(),
            execution_request_index=1,
            expected_execution_id="EXEC-000001",
        )

    assert not workspace.exists()
    assert persisted == []


@pytest.mark.parametrize(
    "index",
    (
        0,
        2,
    ),
)
def test_invalid_request_index_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    index: int,
) -> None:
    (
        repository,
        task,
        workspace,
        persisted,
    ) = _install_runtime(
        monkeypatch,
        tmp_path,
    )

    with pytest.raises(
        ControlledExecutionRequestIndexError,
    ):
        execute_candidate_controlled_request(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            turn=_turn(),
            execution_request_index=index,
            expected_execution_id=(
                "EXEC-000001"
            ),
        )

    assert not workspace.exists()
    assert persisted == []


def test_failed_command_is_still_durable_provenance(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    (
        repository,
        task,
        workspace,
        persisted,
    ) = _install_runtime(
        monkeypatch,
        tmp_path,
    )

    def failed_run(
        **_: object,
    ) -> SandboxExecutionResult:
        return SandboxExecutionResult(
            provider=("linux_namespace_v1"),
            status="failed",
            argv=(
                "/usr/bin/python3",
                "-V",
            ),
            workspace=workspace,
            exit_code=1,
            stdout="",
            stderr="failure\n",
            duration_seconds=0.2,
        )

    monkeypatch.setattr(
        service,
        "run_linux_namespace_command",
        failed_run,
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

    assert document.status == "failed"
    assert document.exit_code == 1
    assert len(persisted) == 1
    assert not workspace.exists()


def test_launcher_exception_creates_no_provenance_and_cleans_workspace(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    (
        repository,
        task,
        workspace,
        persisted,
    ) = _install_runtime(
        monkeypatch,
        tmp_path,
    )

    def unavailable(
        **_: object,
    ) -> SandboxExecutionResult:
        raise (ControlledExecutionSandboxUnavailable("unavailable"))

    monkeypatch.setattr(
        service,
        "run_linux_namespace_command",
        unavailable,
    )

    # Phase 4: sandbox-provider unavailability is a verification-environment
    # fact, never an unstructured crash and never a product failure. For a
    # completion-required Check it escalates through the structured
    # verification-environment error. The original invariants hold: no EXEC
    # provenance is created and the disposable workspace is cleaned up.
    with pytest.raises(
        VerificationEnvironmentUnavailableError,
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
        == "execution_policy_unavailable"
    )

    assert persisted == []
    assert not workspace.exists()


def test_launcher_argv_drift_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    (
        repository,
        task,
        workspace,
        persisted,
    ) = _install_runtime(
        monkeypatch,
        tmp_path,
    )

    def drifted_run(
        **_: object,
    ) -> SandboxExecutionResult:
        return SandboxExecutionResult(
            provider=("linux_namespace_v1"),
            status="passed",
            argv=(
                "/usr/bin/python3",
                "-c",
                "print('drift')",
            ),
            workspace=workspace,
            exit_code=0,
            stdout="drift\n",
            stderr="",
            duration_seconds=0.1,
        )

    monkeypatch.setattr(
        service,
        "run_linux_namespace_command",
        drifted_run,
    )

    with pytest.raises(
        ControlledExecutionBindingError,
        match="argv",
    ):
        execute_candidate_controlled_request(
            repository_path=repository,
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            turn=_turn(),
            execution_request_index=1,
            expected_execution_id="EXEC-000001",
        )

    # An execution occurred but authoritative provenance could not be bound.
    # Keep the workspace in place so later execution fails closed.
    assert workspace.exists()
    assert persisted == []


@pytest.mark.skipif(
    os.name != "posix",
    reason=("linux namespace sandbox requires POSIX"),
)
def test_live_controlled_execution_vertical_slice(
    tmp_path: Path,
) -> None:
    """Exercise real Snapshot -> sandbox -> immutable EXEC provenance."""

    _require_live_provider()

    (
        repository,
        task_directory,
    ) = _setup_live_audit_cycle(tmp_path)

    turn = parse_candidate_phase_b_turn(
        {
            "schema_version": 1,
            "execution_requests": [
                {
                    "check_id": ("CHK-000001"),
                    "requested_method": ("runtime_interaction"),
                    "executor": "command",
                    "request": ("Read README.md from the frozen Project Snapshot."),
                    "argv": [
                        "cat",
                        "README.md",
                    ],
                }
            ],
            "phase_complete": False,
        }
    )

    document = execute_candidate_controlled_request(
        repository_path=repository,
        task_directory=task_directory,
        audit_cycle=1,
        expected_task_id="live-task",
        turn=turn,
        execution_request_index=1,
        expected_execution_id="EXEC-000001",
    )

    loaded = load_execution_provenance(
        task_directory=task_directory,
        audit_cycle=1,
        execution_id=(document.execution_id),
    )

    workspace = audit_execution_workspace_path(
        task_directory,
        1,
    )

    assert document.execution_id == ("EXEC-000001")

    assert document.requirement_id == ("REQ-001")

    assert document.check_id == ("CHK-000001")

    assert document.status == "passed"
    assert document.exit_code == 0

    assert document.sandbox_provider == ("linux_namespace_v1")

    assert document.requested_argv == (
        "cat",
        "README.md",
    )

    assert Path(document.approved_argv[0]).is_absolute()

    assert document.actual_argv == document.approved_argv

    assert document.project_fingerprint.startswith("sha256:")

    assert "# live controlled execution" in document.stdout

    assert loaded == document

    assert not workspace.exists()
