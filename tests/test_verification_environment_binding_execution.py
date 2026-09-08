"""Live-sandbox tests for verified verification-environment bindings.

Covers Phase 4 TEST 2 (live binding), TEST 6, TEST 7, TEST 13, TEST 14,
TEST 20, and the live portions of TEST 3/TEST 5/TEST 18.

These tests run real ``linux_namespace_v1`` controlled executions against a
realistic Node-like disposable workspace plus a real Python project
environment. They skip when the sandbox provider is unavailable.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from long_agent_orchestrator.audit_execution_workspace import (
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
from long_agent_orchestrator.controlled_execution_environment_unavailable import (
    EnvironmentUnavailableExecutionDocument,
    load_environment_unavailable_execution,
)
from long_agent_orchestrator.controlled_execution_provenance import (
    load_execution_provenance,
    next_execution_id,
)
from long_agent_orchestrator.controlled_execution_sandbox import (
    probe_linux_namespace_sandbox,
)
from long_agent_orchestrator.controlled_execution_service import (
    execute_candidate_controlled_request,
)
from long_agent_orchestrator.phase_b_protocol import (
    parse_candidate_phase_b_turn,
)
from long_agent_orchestrator.project_snapshot import (
    current_project_fingerprint,
    load_project_snapshot,
)
from long_agent_orchestrator.requirement_revision import (
    create_requirement_revision,
)
from long_agent_orchestrator.requirement_state import (
    load_requirement_state,
)
from long_agent_orchestrator.verification_environment_capabilities import (
    VerificationEnvironmentUnavailableError,
    structural_directory_digest,
)

_REQUIREMENT_TEMPLATE = """\
# Authoritative Requirements

## Functional Requirements

### REQ-001 — Example behavior

Required: {required}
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
"""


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
        pytest.skip(
            capability.reason
            or ("linux namespace sandbox unavailable")
        )


def _write_node_product_files(
    repository: Path,
    *,
    failing: bool = False,
) -> None:
    (repository / ".gitignore").write_text(
        "node_modules/\n",
        encoding="utf-8",
    )

    (repository / "package.json").write_text(
        json.dumps(
            {
                "name": "delta-app",
                "version": "1.0.0",
                "scripts": {
                    "test": "node tests/run.js",
                },
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    (repository / "package-lock.json").write_text(
        json.dumps(
            {
                "name": "delta-app",
                "version": "1.0.0",
                "lockfileVersion": 3,
                "packages": {},
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    source = repository / "src"
    source.mkdir()

    (source / "index.js").write_text(
        "module.exports = 42;\n",
        encoding="utf-8",
    )

    tests = repository / "tests"
    tests.mkdir()

    if failing:
        (tests / "run.js").write_text(
            "console.error('ASSERT-FAIL: wrong value');\n"
            "process.exit(1);\n",
            encoding="utf-8",
        )
    else:
        (tests / "run.js").write_text(
            "const fs = require('fs');\n"
            "const greet = require('greet');\n"
            "fs.mkdirSync('node_modules/.vite', { recursive: true });\n"
            "fs.writeFileSync("
            "'node_modules/.vite/cache.marker', "
            "'sandbox-only\\\\n'"
            ");\n"
            "if (greet() !== 'hello') {\n"
            "  console.error('ASSERT-FAIL');\n"
            "  process.exit(1);\n"
            "}\n"
            "console.log('GREET-OK');\n",
            encoding="utf-8",
        )


def _write_node_modules(
    repository: Path,
) -> None:
    """Create a hand-built gitignored dependency surface.

    No package installation runs here: dependencies are verification
    environment fixtures, supplied exactly like a human-provisioned
    node_modules would be.
    """

    greet = repository / "node_modules" / "greet"
    greet.mkdir(parents=True)

    (greet / "package.json").write_text(
        json.dumps(
            {
                "name": "greet",
                "version": "1.0.0",
                "main": "index.js",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    (greet / "index.js").write_text(
        "module.exports = () => 'hello';\n",
        encoding="utf-8",
    )


def _setup_live_node_audit_cycle(
    tmp_path: Path,
    *,
    failing: bool = False,
    with_node_modules: bool = True,
    required: str = "yes",
) -> tuple[
    Path,
    Path,
]:
    repository = tmp_path / "node-repository"
    task_directory = tmp_path / "node-task"

    repository.mkdir()

    _live_git(repository, "init", "-q")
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

    _write_node_product_files(
        repository,
        failing=failing,
    )

    if with_node_modules:
        _write_node_modules(repository)

    requirement_source = repository / "requirements.md"

    requirement_source.write_text(
        _REQUIREMENT_TEMPLATE.format(required=required),
        encoding="utf-8",
    )

    _live_git(repository, "add", "-A")
    _live_git(repository, "commit", "-q", "-m", "initial")

    revision = create_requirement_revision(
        repository_path=repository,
        task_directory=task_directory,
        source_paths=[
            requirement_source,
        ],
    )

    activate_requirement_revision(
        task_directory=task_directory,
        requirement_revision_id=(
            revision.requirement_revision_id
        ),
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
                            "preferred_method": (
                                "test_execution"
                            ),
                            "intent": (
                                "Run the project test suite."
                            ),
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
                            "preferred_method": (
                                "test_execution"
                            ),
                            "intent": (
                                "Exercise an invalid or "
                                "conflicting path."
                            ),
                        }
                    ]
                }
            },
        }
    )

    create_audit_plan(
        task_id="node-task",
        task_directory=task_directory,
        audit_cycle=1,
        candidate=candidate,
    )

    return (
        repository,
        task_directory,
    )


def _npm_test_turn() -> object:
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
                        "Run the Node project test suite."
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


def _npm_prefix_test_turn(repository: Path) -> object:
    return parse_candidate_phase_b_turn(
        {
            "schema_version": 1,
            "execution_requests": [
                {
                    "check_id": "CHK-000001",
                    "requested_method": "test_execution",
                    "executor": "command",
                    "request": "Run the Node project test suite.",
                    "argv": [
                        "npm",
                        "--prefix",
                        str(repository),
                        "test",
                    ],
                }
            ],
            "phase_complete": False,
        }
    )


@pytest.mark.skipif(
    os.name != "posix",
    reason=("linux namespace sandbox requires POSIX"),
)
def test_live_npm_test_executes_with_verified_binding(
    tmp_path: Path,
) -> None:
    """TEST 6 / TEST 14 / TEST 20: dependency environment supplied
    outside the Product Snapshot executes npm test in a disposable
    workspace with recorded environment identity."""

    _require_live_provider()

    if shutil.which("npm") is None:
        pytest.skip("npm is not installed on this host")

    (
        repository,
        task_directory,
    ) = _setup_live_node_audit_cycle(tmp_path)

    # The dependency surface is not Product State.
    from long_agent_orchestrator.audit_runtime import (
        load_audit_context,
    )

    context = load_audit_context(
        task_directory=task_directory,
        audit_cycle=1,
    )

    manifest = load_project_snapshot(
        task_directory=task_directory,
        project_snapshot_id=(
            context.project_snapshot_id
        ),
    )

    assert not any(
        entry.path.startswith("node_modules/")
        or entry.path == "node_modules"
        for entry in manifest.files
    )

    product_file_count = len(manifest.files)

    host_dependency_surface = (
        repository / "node_modules"
    )
    dependency_digest_before, _ = (
        structural_directory_digest(
            host_dependency_surface
        )
    )

    document = execute_candidate_controlled_request(
        repository_path=repository,
        task_directory=task_directory,
        audit_cycle=1,
        expected_task_id="node-task",
        turn=_npm_test_turn(),
        execution_request_index=1,
        expected_execution_id="EXEC-000001",
    )

    assert document.execution_id == "EXEC-000001"
    assert document.status == "passed"
    assert document.exit_code == 0
    assert "GREET-OK" in document.stdout

    dependency_digest_after, _ = (
        structural_directory_digest(
            host_dependency_surface
        )
    )

    assert dependency_digest_after == (
        dependency_digest_before
    )
    assert not (
        host_dependency_surface
        / ".vite"
    ).exists()

    # Product files stayed isolated: the disposable workspace materialized
    # exactly the Product Snapshot; dependencies came through a separate
    # verified sandbox-local COW binding.
    assert document.workspace_file_count == (
        product_file_count
    )

    assert document.command_policy_version == (
        "system_runtime_v1"
    )
    assert document.dependency_policy == (
        "system_runtime_only"
    )

    assert document.filesystem_policy == (
        "snapshot_workspace_chroot_ephemeral_dependencies_v2"
    )

    # TEST 14: environment identity is part of EXEC provenance.
    environment = document.environment

    assert environment is not None
    assert len(environment.environment_snapshot_digest) == (
        64
    )

    surface_bindings = [
        binding
        for binding in environment.bindings
        if binding.kind == "node_dependency_surface"
    ]

    assert len(surface_bindings) == 1

    binding = surface_bindings[0]

    assert binding.target_path == (
        "/workspace/node_modules"
    )
    assert binding.source_path == str(
        (repository / "node_modules").resolve()
    )
    assert binding.structural_digest is not None
    assert binding.structural_digest.startswith(
        "sha256:"
    )

    loaded = load_execution_provenance(
        task_directory=task_directory,
        audit_cycle=1,
        execution_id="EXEC-000001",
    )

    assert loaded == document

    workspace = audit_execution_workspace_path(
        task_directory,
        1,
    )

    assert not workspace.exists()


@pytest.mark.skipif(
    os.name != "posix",
    reason=("linux namespace sandbox requires POSIX"),
)
def test_live_npm_prefix_host_path_maps_to_workspace(
    tmp_path: Path,
) -> None:
    """A host repository prefix becomes /workspace with dependencies bound."""

    _require_live_provider()

    if shutil.which("npm") is None:
        pytest.skip("npm is not installed on this host")

    repository, task_directory = _setup_live_node_audit_cycle(tmp_path)

    document = execute_candidate_controlled_request(
        repository_path=repository,
        task_directory=task_directory,
        audit_cycle=1,
        expected_task_id="node-task",
        turn=_npm_prefix_test_turn(repository),
        execution_request_index=1,
        expected_execution_id="EXEC-000001",
    )

    assert document.status == "passed"
    assert document.exit_code == 0
    assert "GREET-OK" in document.stdout
    assert document.requested_argv[1:3] == (
        "--prefix",
        str(repository),
    )
    assert document.actual_argv[1:3] == (
        "--prefix",
        "/workspace",
    )
    assert document.environment is not None
    assert [
        binding.target_path
        for binding in document.environment.bindings
    ] == ["/workspace/node_modules"]


@pytest.mark.skipif(
    os.name != "posix",
    reason=("linux namespace sandbox requires POSIX"),
)
def test_live_npm_test_assertion_failure_is_product_failure(
    tmp_path: Path,
) -> None:
    """TEST 7: a real assertion failure is product_command_failed,
    never verification_environment_unavailable."""

    _require_live_provider()

    if shutil.which("npm") is None:
        pytest.skip("npm is not installed on this host")

    (
        repository,
        task_directory,
    ) = _setup_live_node_audit_cycle(
        tmp_path,
        failing=True,
    )

    document = execute_candidate_controlled_request(
        repository_path=repository,
        task_directory=task_directory,
        audit_cycle=1,
        expected_task_id="node-task",
        turn=_npm_test_turn(),
        execution_request_index=1,
        expected_execution_id="EXEC-000001",
    )

    assert document.status == "failed"
    assert document.exit_code != 0
    assert "ASSERT-FAIL" in (
        document.stderr + document.stdout
    )

    # A factual failed EXEC is product evidence; no environment
    # escalation happened.
    workspace = audit_execution_workspace_path(
        task_directory,
        1,
    )

    assert not workspace.exists()


@pytest.mark.skipif(
    os.name != "posix",
    reason=("linux namespace sandbox requires POSIX"),
)
def test_live_missing_node_modules_is_environment_unavailable(
    tmp_path: Path,
) -> None:
    """Delta scenario: dependency source absent ->
    verification_environment_unavailable, not Requirement failed."""

    _require_live_provider()

    if shutil.which("npm") is None:
        pytest.skip("npm is not installed on this host")

    (
        repository,
        task_directory,
    ) = _setup_live_node_audit_cycle(
        tmp_path,
        with_node_modules=False,
    )

    with pytest.raises(
        VerificationEnvironmentUnavailableError
    ) as excinfo:
        execute_candidate_controlled_request(
            repository_path=repository,
            task_directory=task_directory,
            audit_cycle=1,
            expected_task_id="node-task",
            turn=_npm_test_turn(),
            execution_request_index=1,
            expected_execution_id="EXEC-000001",
        )

    error = excinfo.value

    assert (
        error.classification
        == "project_dependency_unavailable"
    )
    assert error.check_id == "CHK-000001"
    assert error.requirement_id == "REQ-001"

    # No EXEC provenance was fabricated; the reservation identity is
    # still the next task-global EXEC.
    assert next_execution_id(task_directory) == (
        "EXEC-000001"
    )

    workspace = audit_execution_workspace_path(
        task_directory,
        1,
    )

    assert not workspace.exists()


@pytest.mark.skipif(
    os.name != "posix",
    reason=("linux namespace sandbox requires POSIX"),
)
def test_live_optional_check_records_environment_gap(
    tmp_path: Path,
) -> None:
    """TEST 18: for a non-blocking Requirement the environment gap
    produces one immutable record instead of HUMAN_REQUIRED."""

    _require_live_provider()

    if shutil.which("npm") is None:
        pytest.skip("npm is not installed on this host")

    (
        repository,
        task_directory,
    ) = _setup_live_node_audit_cycle(
        tmp_path,
        with_node_modules=False,
        required="no",
    )

    requirement_state = load_requirement_state(
        task_directory=task_directory
    )

    assert not requirement_state.requirements[
        "REQ-001"
    ].required

    outcome = execute_candidate_controlled_request(
        repository_path=repository,
        task_directory=task_directory,
        audit_cycle=1,
        expected_task_id="node-task",
        turn=_npm_test_turn(),
        execution_request_index=1,
        expected_execution_id="EXEC-000001",
    )

    assert isinstance(
        outcome,
        EnvironmentUnavailableExecutionDocument,
    )
    assert outcome.execution_id == "EXEC-000001"
    assert outcome.check_id == "CHK-000001"
    assert outcome.requirement_id == "REQ-001"
    assert (
        outcome.classification
        == "project_dependency_unavailable"
    )
    assert outcome.requested_argv == ("npm", "test")

    loaded = load_environment_unavailable_execution(
        task_directory=task_directory,
        audit_cycle=1,
        execution_id="EXEC-000001",
    )

    assert loaded == outcome

    # The reservation identity is consumed: it can never be reused.
    assert next_execution_id(task_directory) == (
        "EXEC-000002"
    )

    # No EXEC provenance exists for the blocked reservation.
    executions_directory = (
        task_directory
        / "audit"
        / "cycle-001"
        / "executions"
    )

    assert not (
        executions_directory / "EXEC-000001.json"
    ).exists()


@pytest.mark.skipif(
    os.name != "posix",
    reason=("linux namespace sandbox requires POSIX"),
)
def test_dependency_cache_does_not_move_product_fingerprint(
    tmp_path: Path,
) -> None:
    """TEST 13: dependency-environment changes never drift the Product
    Snapshot fingerprint."""

    (
        repository,
        task_directory,
    ) = _setup_live_node_audit_cycle(tmp_path)

    fingerprint_before = current_project_fingerprint(
        repository
    )

    greet = repository / "node_modules" / "greet"

    (greet / "extra.js").write_text(
        "// dependency cache churn\n",
        encoding="utf-8",
    )

    (repository / "node_modules" / ".cache").mkdir()

    (
        repository
        / "node_modules"
        / ".cache"
        / "blob"
    ).write_bytes(b"\x00" * 4096)

    fingerprint_after = current_project_fingerprint(
        repository
    )

    assert fingerprint_before == fingerprint_after


@pytest.mark.skipif(
    os.name != "posix",
    reason=("linux namespace sandbox requires POSIX"),
)
def test_live_project_venv_binding_executes(
    tmp_path: Path,
) -> None:
    """TEST 2 live: a real project Python environment is safely bound
    into the sandbox and executed through its invocation path."""

    _require_live_provider()

    if shutil.which("python3") is None:
        pytest.skip("python3 is not available")

    repository = tmp_path / "python-repository"
    task_directory = tmp_path / "python-task"

    repository.mkdir()

    _live_git(repository, "init", "-q")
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

    (repository / ".gitignore").write_text(
        ".venv/\n",
        encoding="utf-8",
    )

    (repository / "app.py").write_text(
        "VALUE = 7\n",
        encoding="utf-8",
    )

    requirement_source = repository / "requirements.md"

    requirement_source.write_text(
        _REQUIREMENT_TEMPLATE.format(required="yes"),
        encoding="utf-8",
    )

    _live_git(repository, "add", "-A")
    _live_git(repository, "commit", "-q", "-m", "initial")

    completed = subprocess.run(
        [
            sys.executable
            if Path(sys.executable).name
            != "python"
            else "python3",
            "-m",
            "venv",
            "--without-pip",
            str(repository / ".venv"),
        ],
        capture_output=True,
        text=True,
    )

    if completed.returncode != 0:
        pytest.skip(
            "python3 -m venv is unavailable: "
            + completed.stderr.strip()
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
        requirement_revision_id=(
            revision.requirement_revision_id
        ),
    )

    bootstrap = bootstrap_audit_runtime(
        repository_path=repository,
        task_directory=task_directory,
    )

    assert bootstrap is not None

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
                            "preferred_method": (
                                "test_execution"
                            ),
                            "intent": (
                                "Run the project environment."
                            ),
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
                            "preferred_method": (
                                "test_execution"
                            ),
                            "intent": (
                                "Exercise an invalid or "
                                "conflicting path."
                            ),
                        }
                    ]
                }
            },
        }
    )

    create_audit_plan(
        task_id="python-task",
        task_directory=task_directory,
        audit_cycle=1,
        candidate=candidate,
    )

    venv_python = repository / ".venv" / "bin" / "python"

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
                        "Run through the project "
                        "environment."
                    ),
                    "argv": [
                        str(venv_python),
                        "-c",
                        "import sys; print(sys.prefix)",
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
        expected_task_id="python-task",
        turn=turn,
        execution_request_index=1,
        expected_execution_id="EXEC-000001",
    )

    assert document.status == "passed"
    assert document.exit_code == 0

    # The interpreter ran with the project environment prefix, proving
    # the invocation path and pyvenv.cfg survived the binding.
    assert str(
        (repository / ".venv").resolve()
    ) in document.stdout

    assert document.command_policy_version == (
        "environment_binding_v1"
    )
    assert document.dependency_policy == (
        "verified_dependency_binding_v1"
    )

    environment = document.environment

    assert environment is not None

    python_bindings = [
        binding
        for binding in environment.bindings
        if binding.kind == "python_project_environment"
    ]

    assert len(python_bindings) == 1

    assert python_bindings[0].source_path == str(
        (repository / ".venv").resolve()
    )


@pytest.mark.skipif(
    os.name != "posix",
    reason=("linux namespace sandbox requires POSIX"),
)
def test_live_missing_venv_is_environment_unavailable(
    tmp_path: Path,
) -> None:
    """TEST 3 live: missing .venv -> environment unavailable, never a
    product Requirement failure."""

    _require_live_provider()

    repository = tmp_path / "python-repository"
    task_directory = tmp_path / "python-task"

    repository.mkdir()

    _live_git(repository, "init", "-q")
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

    (repository / "app.py").write_text(
        "VALUE = 7\n",
        encoding="utf-8",
    )

    requirement_source = repository / "requirements.md"

    requirement_source.write_text(
        _REQUIREMENT_TEMPLATE.format(required="yes"),
        encoding="utf-8",
    )

    _live_git(repository, "add", "-A")
    _live_git(repository, "commit", "-q", "-m", "initial")

    revision = create_requirement_revision(
        repository_path=repository,
        task_directory=task_directory,
        source_paths=[
            requirement_source,
        ],
    )

    activate_requirement_revision(
        task_directory=task_directory,
        requirement_revision_id=(
            revision.requirement_revision_id
        ),
    )

    bootstrap = bootstrap_audit_runtime(
        repository_path=repository,
        task_directory=task_directory,
    )

    assert bootstrap is not None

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
                            "preferred_method": (
                                "test_execution"
                            ),
                            "intent": (
                                "Run the project environment."
                            ),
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
                            "preferred_method": (
                                "test_execution"
                            ),
                            "intent": (
                                "Exercise an invalid or "
                                "conflicting path."
                            ),
                        }
                    ]
                }
            },
        }
    )

    create_audit_plan(
        task_id="python-task",
        task_directory=task_directory,
        audit_cycle=1,
        candidate=candidate,
    )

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
                        "Run through the project "
                        "environment."
                    ),
                    "argv": [
                        str(
                            repository
                            / ".venv"
                            / "bin"
                            / "python"
                        ),
                        "-V",
                    ],
                }
            ],
            "phase_complete": False,
        }
    )

    with pytest.raises(
        VerificationEnvironmentUnavailableError
    ) as excinfo:
        execute_candidate_controlled_request(
            repository_path=repository,
            task_directory=task_directory,
            audit_cycle=1,
            expected_task_id="python-task",
            turn=turn,
            execution_request_index=1,
            expected_execution_id="EXEC-000001",
        )

    assert excinfo.value.classification in {
        "executable_unavailable",
        "project_dependency_unavailable",
        "execution_policy_unavailable",
    }


def test_playwright_browser_cache_is_projected_into_sandbox_default_home(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Host browser discovery must produce a realizable sandbox binding."""
    import shutil

    from long_agent_orchestrator.verification_environment_capabilities import (
        classify_execution_environment,
        discover_verification_environment,
    )

    if shutil.which("node") is None or shutil.which("npx") is None:
        pytest.skip("Node/npx unavailable")

    repository = tmp_path / "browser-repository"
    task_directory = tmp_path / "task"
    home = tmp_path / "home"

    repository.mkdir()
    task_directory.mkdir()

    (
        repository
        / "node_modules"
        / "playwright"
    ).mkdir(
        parents=True
    )

    browser = (
        home
        / ".cache"
        / "ms-playwright"
        / "chromium-1234"
        / "chrome-linux64"
        / "chrome"
    )

    browser.parent.mkdir(
        parents=True
    )

    browser.write_text(
        "#!/bin/sh\nexit 0\n",
        encoding="utf-8",
    )

    browser.chmod(0o755)

    monkeypatch.setenv(
        "HOME",
        str(home),
    )
    monkeypatch.delenv(
        "PLAYWRIGHT_BROWSERS_PATH",
        raising=False,
    )

    snapshot = discover_verification_environment(
        repository,
        task_directory=task_directory,
    )

    assert snapshot.available(
        "browser_execution"
    )

    decision = classify_execution_environment(
        argv=(
            "npx",
            "playwright",
            "test",
        ),
        snapshot=snapshot,
        repository_path=repository,
    )

    assert decision.available

    browser_bindings = [
        binding
        for binding in decision.bindings
        if binding.kind
        == "playwright_browser_cache"
    ]

    assert len(browser_bindings) == 1

    binding = browser_bindings[0]

    assert binding.source_path == str(
        (
            home
            / ".cache"
            / "ms-playwright"
        ).resolve()
    )
    assert binding.target_path == (
        "/tmp/.cache/ms-playwright"
    )
    assert binding.structural_digest is not None
    assert binding.structural_digest.startswith(
        "sha256:"
    )


@pytest.mark.skipif(
    os.name != "posix",
    reason="linux namespace sandbox requires POSIX",
)
def test_live_playwright_browser_cache_read_only_binding_is_visible(
    tmp_path: Path,
) -> None:
    """The browser-cache target must exist inside the real sandbox."""
    from long_agent_orchestrator.controlled_execution_launcher import (
        SandboxReadOnlyBindMount,
        run_linux_namespace_command,
    )

    _require_live_provider()

    workspace = tmp_path / "workspace"
    cache = tmp_path / "ms-playwright"

    workspace.mkdir()
    cache.mkdir()

    marker = cache / "browser-cache-marker"
    marker.write_text(
        "present\n",
        encoding="utf-8",
    )

    result = run_linux_namespace_command(
        workspace=workspace,
        argv=(
            "/usr/bin/test",
            "-r",
            (
                "/tmp/.cache/ms-playwright/"
                "browser-cache-marker"
            ),
        ),
        timeout_seconds=5.0,
        read_only_binds=(
            SandboxReadOnlyBindMount(
                source=cache,
                target=(
                    "/tmp/.cache/ms-playwright"
                ),
            ),
        ),
    )

    assert result.status == "passed"
    assert result.exit_code == 0
