"""Phase 3C — Auditor isolation and Product View boundary tests.

The Auditor evaluates:

    AUTHORITATIVE REQUIREMENTS
        +
    PRODUCT STATE
        +
    CONTROLLER-SUPPLIED AUDIT CONTEXT

and never the Developer's claims about product state. These tests lock the
mechanical boundary:

- the centralized Audit Product View exclusion policy;
- Project Snapshot capture (manifest level);
- disposable execution-workspace / Phase B product-view materialization;
- Phase A hard isolation (no tools, no product surface);
- Phase B prompt/context freedom from Development claims;
- frozen Requirement Revision authority;
- task runtime artifact isolation;
- workspace isolation from the original repository;
- deterministic snapshot construction.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

import long_agent_orchestrator.audit_execution_workspace as workspace_module
import long_agent_orchestrator.phase_b_audit_context as context_module
from long_agent_orchestrator.audit_execution_workspace import (
    AuditExecutionWorkspacePathError,
    AuditExecutionWorkspaceSymlinkError,
    materialize_audit_execution_workspace,
)
from long_agent_orchestrator.audit_product_view_exclusion import (
    AUDIT_PRODUCT_VIEW_EXCLUDED_SEQUENCES,
    AuditProductViewExclusionError,
    is_excluded_audit_product_view_path,
    is_excluded_audit_product_view_symlink,
)
from long_agent_orchestrator.audit_runtime import (
    audit_cycle_directory,
    create_audit_context,
)
from long_agent_orchestrator.autonomous_invocation import (
    AutonomousInvocationService,
)
from long_agent_orchestrator.autonomous_runtime import (
    AutonomousInvocationContext,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.phase_a_planning_service import (
    PhaseAPlanningService,
)
from long_agent_orchestrator.phase_b_audit_context import (
    PhaseBAuditContext,
    build_phase_b_audit_context,
)
from long_agent_orchestrator.phase_b_audit_prompt import (
    build_phase_b_audit_prompt,
)
from long_agent_orchestrator.phase_b_product_view import (
    materialize_phase_b_product_view,
)
from long_agent_orchestrator.project_snapshot import (
    ProjectSnapshotFile,
    ProjectSnapshotManifest,
    create_project_snapshot,
    current_project_fingerprint,
)
from long_agent_orchestrator.project_snapshot import (
    _snapshot_fingerprint as snapshot_fingerprint,
)
from long_agent_orchestrator.requirement_revision import (
    create_requirement_revision,
)


def _git(
    repository: Path,
    *arguments: str,
) -> str:
    completed = subprocess.run(
        ["git", "-C", str(repository), *arguments],
        text=True,
        capture_output=True,
        check=True,
    )

    return completed.stdout.strip()


def _make_repo(tmp_path: Path) -> Path:
    repository = tmp_path / "repo"
    repository.mkdir()

    _git(repository, "init", "-q")
    _git(repository, "config", "user.email", "tests@example.com")
    _git(repository, "config", "user.name", "Tests")

    return repository


def _commit_all(
    repository: Path,
    message: str,
) -> None:
    _git(repository, "add", "-A")
    _git(repository, "commit", "-q", "-m", message)


def _write_product_files(repository: Path) -> None:
    (repository / "src").mkdir()
    (repository / "src" / "app.py").write_text(
        "PRODUCT-SOURCE-CONTENT\n",
        encoding="utf-8",
    )

    (repository / "tests").mkdir()
    (repository / "tests" / "test_app.py").write_text(
        "PRODUCT-TEST-CONTENT\n",
        encoding="utf-8",
    )

    (repository / "pyproject.toml").write_text(
        "[project]\nname = 'product'\n",
        encoding="utf-8",
    )

    (repository / "docs").mkdir(exist_ok=True)
    (repository / "docs" / "manual.md").write_text(
        "PRODUCT-MANUAL-CONTENT\n",
        encoding="utf-8",
    )


def _write_control_files(repository: Path) -> None:
    control = repository / "docs" / "agent"
    control.mkdir(parents=True, exist_ok=True)

    (control / "PLAN.json").write_text(
        '{"plan": "PLAN-SECRET-CONTENT"}\n',
        encoding="utf-8",
    )
    (control / "HANDOFF.md").write_text(
        "HANDOFF-SECRET-CONTENT\n",
        encoding="utf-8",
    )
    (control / "other-control.md").write_text(
        "OTHER-CONTROL-SECRET\n",
        encoding="utf-8",
    )


def _prepare_cycle(
    task: Path,
    audit_cycle: int = 1,
) -> None:
    (task / "audit" / f"cycle-{audit_cycle:03d}").mkdir(parents=True)


def _install_snapshot_guard(
    monkeypatch: pytest.MonkeyPatch,
    snapshot: ProjectSnapshotManifest,
) -> None:
    def current_snapshot(**_: object) -> ProjectSnapshotManifest:
        return snapshot

    monkeypatch.setattr(
        workspace_module,
        "assert_audit_cycle_snapshot_current",
        current_snapshot,
    )


def _view_paths(root: Path) -> set[str]:
    found: set[str] = set()

    for root_text, _directories, files in os.walk(root, followlinks=False):
        root_path = Path(root_text)

        for name in files:
            found.add((root_path / name).relative_to(root).as_posix())

    return found


def _all_bytes(root: Path) -> bytes:
    collected = bytearray()

    for relative in sorted(_view_paths(root)):
        candidate = root / relative

        if candidate.is_symlink():
            collected += os.fsencode(os.readlink(candidate))
            continue

        collected += candidate.read_bytes()

    return bytes(collected)


# ---------------------------------------------------------------------------
# TEST 1 — docs/agent control artifacts excluded
# ---------------------------------------------------------------------------


def test_docs_agent_control_artifacts_are_excluded_from_snapshot(
    tmp_path: Path,
) -> None:
    repository = _make_repo(tmp_path)
    task = tmp_path / "task"

    _write_product_files(repository)
    _write_control_files(repository)
    _commit_all(repository, "product plus control artifacts")

    # An additional untracked control document must also stay hidden.
    (repository / "docs" / "agent" / "STAGE_RESULT.json").write_text(
        '{"stage": "STAGE-SECRET"}\n',
        encoding="utf-8",
    )

    snapshot = create_project_snapshot(
        repository_path=repository,
        task_directory=task,
    )

    paths = {item.path for item in snapshot.files}

    assert not any(
        path.startswith("docs/agent/") for path in paths
    )
    assert "docs/agent" not in paths


def test_docs_agent_absent_from_materialized_product_view(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = _make_repo(tmp_path)
    task = tmp_path / "task"

    _write_product_files(repository)
    _write_control_files(repository)
    _commit_all(repository, "product plus control artifacts")

    snapshot = create_project_snapshot(
        repository_path=repository,
        task_directory=task,
    )

    _prepare_cycle(task)
    _install_snapshot_guard(monkeypatch, snapshot)

    view = materialize_phase_b_product_view(
        task_directory=task,
        repository_path=repository,
        audit_cycle=1,
    )

    materialized = _view_paths(view.path)

    assert not any(
        path.startswith("docs/agent/") for path in materialized
    )

    leaked = _all_bytes(view.path)

    assert b"PLAN-SECRET-CONTENT" not in leaked
    assert b"HANDOFF-SECRET-CONTENT" not in leaked
    assert b"OTHER-CONTROL-SECRET" not in leaked

    # The original repository still holds the control artifacts: only the
    # Auditor-facing view is filtered.
    assert (
        repository / "docs" / "agent" / "PLAN.json"
    ).exists()


# ---------------------------------------------------------------------------
# TEST 2 — product files preserved
# ---------------------------------------------------------------------------


def test_product_surface_is_preserved(
    tmp_path: Path,
) -> None:
    repository = _make_repo(tmp_path)
    task = tmp_path / "task"

    _write_product_files(repository)
    _write_control_files(repository)
    _commit_all(repository, "mixed content")

    snapshot = create_project_snapshot(
        repository_path=repository,
        task_directory=task,
    )

    paths = {item.path for item in snapshot.files}

    for expected in (
        "src/app.py",
        "tests/test_app.py",
        "pyproject.toml",
        "docs/manual.md",
    ):
        assert expected in paths


# ---------------------------------------------------------------------------
# TEST 3 — .agent legacy exclusion preserved
# ---------------------------------------------------------------------------


def test_agent_root_exclusion_preserved(
    tmp_path: Path,
) -> None:
    repository = _make_repo(tmp_path)
    task = tmp_path / "task"

    agent = repository / ".agent"
    agent.mkdir()
    (agent / "runtime.json").write_text(
        '{"runtime": true}\n',
        encoding="utf-8",
    )

    (repository / "app.txt").write_text("app\n", encoding="utf-8")
    _commit_all(repository, "tracked operational artifact")

    snapshot = create_project_snapshot(
        repository_path=repository,
        task_directory=task,
    )

    paths = {item.path for item in snapshot.files}

    assert not any(path.startswith(".agent/") for path in paths)
    assert "app.txt" in paths


# ---------------------------------------------------------------------------
# TEST 4 — similarly named legitimate paths survive
# ---------------------------------------------------------------------------


def test_similarly_named_product_paths_are_not_excluded(
    tmp_path: Path,
) -> None:
    repository = _make_repo(tmp_path)
    task = tmp_path / "task"

    (repository / "docs").mkdir()
    (repository / "docs" / "agent-guide.md").write_text(
        "guide\n", encoding="utf-8"
    )
    (repository / "docs" / "product").mkdir()
    (repository / "docs" / "product" / "agent.md").write_text(
        "product agent docs\n", encoding="utf-8"
    )

    (repository / "src" / "user_agent").mkdir(parents=True)
    (repository / "src" / "user_agent" / "core.py").write_text(
        "user agent module\n", encoding="utf-8"
    )

    _commit_all(repository, "similar names")

    snapshot = create_project_snapshot(
        repository_path=repository,
        task_directory=task,
    )

    paths = {item.path for item in snapshot.files}

    assert "docs/agent-guide.md" in paths
    assert "docs/product/agent.md" in paths
    assert "src/user_agent/core.py" in paths


def test_policy_matching_is_component_exact() -> None:
    excluded = is_excluded_audit_product_view_path

    assert excluded("docs/agent/PLAN.json")
    assert excluded("docs/agent")
    assert excluded(".agent/runtime.json")

    assert not excluded("docs/agent-guide.md")
    assert not excluded("docs/product/agent.md")
    assert not excluded("src/user_agent/core.py")
    assert not excluded("docs/agents/overview.md")
    assert not excluded("agent/notes.md")
    assert not excluded("docs/agentx/notes.md")

    # The policy is anchored at the repository root: the structured stage
    # protocol fixes control artifacts at exactly those locations.
    assert not excluded("sub/docs/agent/PLAN.json")
    assert not excluded("sub/.agent/state.json")

    assert (
        (".agent",)
        in AUDIT_PRODUCT_VIEW_EXCLUDED_SEQUENCES
    )
    assert (
        ("docs", "agent")
        in AUDIT_PRODUCT_VIEW_EXCLUDED_SEQUENCES
    )


def test_policy_rejects_non_canonical_paths() -> None:
    for bad in (
        "",
        "/docs/agent/PLAN.json",
        "docs/../docs/agent/PLAN.json",
        "docs\\agent\\PLAN.json",
        "./docs/agent/PLAN.json",
    ):
        with pytest.raises(AuditProductViewExclusionError):
            is_excluded_audit_product_view_path(bad)


# ---------------------------------------------------------------------------
# TEST 5 — nested control artifacts excluded
# ---------------------------------------------------------------------------


def test_nested_control_artifacts_are_excluded(
    tmp_path: Path,
) -> None:
    repository = _make_repo(tmp_path)
    task = tmp_path / "task"

    nested = repository / "docs" / "agent" / "repair" / "cycle-001"
    nested.mkdir(parents=True)
    (nested / "HANDOFF.md").write_text("nested handoff\n", encoding="utf-8")
    (nested / "deep").mkdir()
    (nested / "deep" / "completion-summary.md").write_text(
        "nested completion claim\n", encoding="utf-8"
    )

    (repository / "docs" / "agent" / "PLAN.json").write_text(
        "{}\n", encoding="utf-8"
    )
    (repository / "app.txt").write_text("app\n", encoding="utf-8")

    _commit_all(repository, "nested control tree")

    snapshot = create_project_snapshot(
        repository_path=repository,
        task_directory=task,
    )

    paths = {item.path for item in snapshot.files}

    assert not any(path.startswith("docs/agent/") for path in paths)
    assert "app.txt" in paths


# ---------------------------------------------------------------------------
# TEST 6 — symlinks into excluded paths do not leak
# ---------------------------------------------------------------------------


def test_symlink_into_excluded_control_artifact_is_excluded(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = _make_repo(tmp_path)
    task = tmp_path / "task"

    _write_control_files(repository)
    (repository / "app.txt").write_text("app\n", encoding="utf-8")

    # Direct root-level link and nested relative link into the control plane.
    (repository / "plan-link").symlink_to("docs/agent/PLAN.json")

    (repository / "allowed" / "path").mkdir(parents=True)
    (repository / "allowed" / "path" / "link").symlink_to(
        "../../docs/agent/HANDOFF.md"
    )

    _commit_all(repository, "links into control plane")

    snapshot = create_project_snapshot(
        repository_path=repository,
        task_directory=task,
    )

    paths = {item.path for item in snapshot.files}

    assert "plan-link" not in paths
    assert "allowed/path/link" not in paths
    assert "app.txt" in paths

    _prepare_cycle(task)
    _install_snapshot_guard(monkeypatch, snapshot)

    view = materialize_phase_b_product_view(
        task_directory=task,
        repository_path=repository,
        audit_cycle=1,
    )

    leaked = _all_bytes(view.path)

    assert b"PLAN-SECRET-CONTENT" not in leaked
    assert b"HANDOFF-SECRET-CONTENT" not in leaked

    materialized = _view_paths(view.path)
    assert "plan-link" not in materialized
    assert "allowed/path/link" not in materialized


def test_policy_classifies_symlink_targets() -> None:
    classify = is_excluded_audit_product_view_symlink

    assert classify(path="plan-link", target="docs/agent/PLAN.json")
    assert classify(
        path="allowed/path/link",
        target="../../docs/agent/HANDOFF.md",
    )
    assert classify(path="docs/link", target="agent/PLAN.json")
    assert classify(
        path="a/b/link",
        target="./../../docs/agent/STAGE_RESULT.json",
    )

    # Product-internal links remain allowed.
    assert not classify(path="docs/link", target="manual.md")
    assert not classify(path="link", target="src/app.py")
    assert not classify(path="docs/link", target="agent-guide.md")

    # Absolute, escaping, and non-POSIX targets are not classified here;
    # the materialization layer remains the fail-safe for those.
    assert not classify(path="link", target="/etc/passwd")
    assert not classify(path="link", target="../outside.txt")
    assert not classify(path="link", target="")
    assert not classify(path="link", target="docs\\agent\\PLAN.json")


def test_materializer_rejects_manifest_violating_policy(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Defense in depth: a stale or hostile manifest fails closed."""
    repository = _make_repo(tmp_path)
    task = tmp_path / "task"

    (repository / "app.txt").write_text("app\n", encoding="utf-8")
    _commit_all(repository, "initial")

    hostile_entry = ProjectSnapshotFile(
        path="docs/agent/PLAN.json",
        kind="file",
        size=3,
        fingerprint="sha256:" + hashlib.sha256(b"{}").hexdigest(),
    )

    fingerprint = snapshot_fingerprint(
        head_commit="a" * 40,
        files=[hostile_entry],
    )

    hostile_manifest = ProjectSnapshotManifest(
        schema_version=1,
        project_snapshot_id="SNAP-000001",
        created_at="2026-08-06T00:00:00+00:00",
        head_commit="a" * 40,
        fingerprint=fingerprint,
        files=[hostile_entry],
    )

    _prepare_cycle(task)
    _install_snapshot_guard(monkeypatch, hostile_manifest)

    with pytest.raises(AuditExecutionWorkspacePathError):
        materialize_audit_execution_workspace(
            task_directory=task,
            repository_path=repository,
            audit_cycle=1,
        )


# ---------------------------------------------------------------------------
# TEST 7 — symlinks outside the repository keep the fail-safe policy
# ---------------------------------------------------------------------------


def test_external_symlink_keeps_existing_fail_safe(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = _make_repo(tmp_path)
    task = tmp_path / "task"

    outside = tmp_path / "outside.txt"
    outside.write_text("EXTERNAL-SECRET\n", encoding="utf-8")

    (repository / "app.txt").write_text("app\n", encoding="utf-8")
    (repository / "external-link").symlink_to(outside)
    _commit_all(repository, "external link")

    snapshot = create_project_snapshot(
        repository_path=repository,
        task_directory=task,
    )

    paths = {item.path for item in snapshot.files}

    # The structural manifest representation is unchanged (legacy behavior).
    assert "external-link" in paths

    _prepare_cycle(task)
    _install_snapshot_guard(monkeypatch, snapshot)

    with pytest.raises(AuditExecutionWorkspaceSymlinkError):
        materialize_audit_execution_workspace(
            task_directory=task,
            repository_path=repository,
            audit_cycle=1,
        )

    # Failed materialization must not leave external content behind.
    workspace = (
        audit_cycle_directory(task, 1) / "phase-b-execution-workspace"
    )

    if workspace.exists():
        assert b"EXTERNAL-SECRET" not in _all_bytes(workspace)


# ---------------------------------------------------------------------------
# TEST 8 — Phase A cannot inspect the product workspace
# ---------------------------------------------------------------------------


def _requirement_text(behavior: str) -> str:
    return f"""\
# Authoritative Requirements

## Functional Requirements

### REQ-001 — Example behavior

Required: yes
Verification: auto

Requirement:
{behavior}

Preconditions:
- The system is ready.

Acceptance:
- The observable result is correct.

Failure Behavior:
- Invalid input fails safely.

Verification Constraints:
- Verify the externally observable result.
"""


def _candidate_payload() -> dict[str, object]:
    return {
        "schema_version": 1,
        "requirements": {
            "REQ-001": {
                "checks": [
                    {
                        "covers": ["REQ", "ACC-1", "FAIL-1"],
                        "applies_preconditions": ["PRE-1"],
                        "verification_constraints": ["VC-1"],
                        "role": "challenge",
                        "preferred_method": "runtime_interaction",
                        "intent": "Exercise the required behavior.",
                    }
                ]
            }
        },
    }


class _FakeInvocation:
    def __init__(
        self,
        *,
        runtime: AutonomousInvocationContext,
        structured_output: dict[str, Any] | None,
    ) -> None:
        self.runtime = runtime
        self.structured_output = structured_output
        self.calls: list[dict[str, Any]] = []

    def run(self, **kwargs: Any) -> object:
        self.calls.append(dict(kwargs))

        model_result = SimpleNamespace(
            success=True,
            structured_output=self.structured_output,
            terminal_reason=None,
            failure_kind=None,
        )

        return SimpleNamespace(
            state=kwargs["state"],
            outcome=SimpleNamespace(result=model_result),
        )


def test_phase_a_service_exposes_no_product_browsing_surface(
    tmp_path: Path,
) -> None:
    repository = _make_repo(tmp_path)
    task_directory = tmp_path / "state" / "task"
    task_directory.mkdir(parents=True)

    # Product and control content that Phase A must never see.
    _write_product_files(repository)
    _write_control_files(repository)

    source = repository / "requirements.md"
    source.write_text(
        _requirement_text("Perform the audited behavior."),
        encoding="utf-8",
    )

    _commit_all(repository, "repository content")

    revision = create_requirement_revision(
        repository_path=repository,
        task_directory=task_directory,
        source_paths=[source],
    )

    audit_cycle_directory(task_directory, 1).mkdir(parents=True)

    create_audit_context(
        task_directory=task_directory,
        audit_cycle=1,
        requirement_revision_id=revision.requirement_revision_id,
        project_snapshot_id="SNAP-000001",
    )

    fake = _FakeInvocation(
        runtime=AutonomousInvocationContext(
            task_directory=task_directory,
            repository_path=repository,
            claude_executable="fake-claude",
        ),
        structured_output=_candidate_payload(),
    )

    service = PhaseAPlanningService(
        invocation=cast(AutonomousInvocationService, fake)
    )

    state = cast(AutonomousState, SimpleNamespace(task_id="task-1"))

    service.run(state=state, audit_cycle=1, max_turns=5)

    assert len(fake.calls) == 1
    call = fake.calls[0]

    # No tool surface at all.
    assert call["allowed_tools"] is None
    assert call["available_tools"] == ()
    assert call["include_environment_capabilities"] is False

    # No additional directory exposure (no --add-dir product surface).
    additional = call.get("additional_directories")
    assert additional in (None, ())

    # The cwd is an empty Controller-owned directory outside the repo.
    workspace = cast(Path, call["working_directory"])

    assert workspace.is_dir()
    assert list(workspace.iterdir()) == []
    assert not workspace.is_relative_to(repository.resolve())
    assert not repository.resolve().is_relative_to(workspace)

    prompt = cast(str, call["prompt"])

    # Only frozen Requirement input crosses the boundary.
    assert "Perform the audited behavior." in prompt
    assert "PRODUCT-SOURCE-CONTENT" not in prompt
    assert "PRODUCT-MANUAL-CONTENT" not in prompt
    assert "PLAN-SECRET-CONTENT" not in prompt
    assert "HANDOFF-SECRET-CONTENT" not in prompt

    # The prompt describes the mechanical boundary, not a request.
    assert "grants you no tools" in prompt


# ---------------------------------------------------------------------------
# TEST 9 — Phase B prompt/context carry no Developer claims
# ---------------------------------------------------------------------------


class _Dumpable:
    def __init__(self, payload: dict[str, object], **attributes: object) -> None:
        self.payload = payload

        for name, value in attributes.items():
            setattr(self, name, value)

    def model_dump(
        self,
        *,
        mode: str,
        exclude: set[str] | None = None,
    ) -> dict[str, object]:
        assert mode == "json"

        result = dict(self.payload)

        if exclude:
            for key in exclude:
                result.pop(key, None)

        return result


def _phase_b_context(
    *,
    snapshot: ProjectSnapshotManifest,
    frozen_markdown: str,
) -> PhaseBAuditContext:
    check = _Dumpable(
        {
            "check_id": "CHK-000001",
            "covers": ["REQ"],
            "applies_preconditions": [],
            "verification_constraints": [],
            "role": "challenge",
            "preferred_method": "static_inspection",
            "intent": "Verify observable behavior.",
        },
        check_id="CHK-000001",
    )

    audit_plan = _Dumpable(
        {
            "schema_version": 1,
            "task_id": "task-1",
            "audit_cycle": 1,
            "requirement_revision_id": "REQREV-000001",
            "project_snapshot_id": snapshot.project_snapshot_id,
            "requirements": {"REQ-001": {"checks": [check.payload]}},
        },
        requirements={"REQ-001": SimpleNamespace(checks=(check,))},
    )

    audit_context = SimpleNamespace(
        audit_cycle=1,
        requirement_revision_id="REQREV-000001",
        project_snapshot_id=snapshot.project_snapshot_id,
    )

    frozen_source = SimpleNamespace(
        source_path="requirements.md",
        source_role="requirement_contract",
        markdown=frozen_markdown,
    )

    return PhaseBAuditContext(
        task_id="task-1",
        audit_context=audit_context,  # type: ignore[arg-type]
        frozen_requirements=(frozen_source,),  # type: ignore[arg-type]
        project_snapshot=snapshot,
        audit_plan=audit_plan,  # type: ignore[arg-type]
        added_checks=(),
        evidence=(),
        check_results=(),
        executions=(),
    )


def test_phase_b_prompt_and_view_carry_no_developer_claims(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = _make_repo(tmp_path)
    task = tmp_path / "task"

    _write_product_files(repository)
    _write_control_files(repository)

    (repository / "requirements.md").write_text(
        _requirement_text("Perform the audited behavior."),
        encoding="utf-8",
    )

    _commit_all(repository, "product plus control artifacts")

    snapshot = create_project_snapshot(
        repository_path=repository,
        task_directory=task,
    )

    _prepare_cycle(task)
    _install_snapshot_guard(monkeypatch, snapshot)

    view = materialize_phase_b_product_view(
        task_directory=task,
        repository_path=repository,
        audit_cycle=1,
    )

    context = _phase_b_context(
        snapshot=snapshot,
        frozen_markdown=_requirement_text("Perform the audited behavior."),
    )

    prompt = build_phase_b_audit_prompt(
        context=context,
        product_view=view.path,
    )

    for marker in (
        "HANDOFF-SECRET-CONTENT",
        "PLAN-SECRET-CONTENT",
        "OTHER-CONTROL-SECRET",
        "completion claim",
    ):
        assert marker not in prompt

    # The mechanical boundary is described, not merely requested.
    assert "mechanically removed" in prompt

    materialized = _view_paths(view.path)
    assert not any(path.startswith("docs/agent/") for path in materialized)
    assert "src/app.py" in materialized


# ---------------------------------------------------------------------------
# TEST 10 — frozen Requirement Revision is the Auditor's authority
# ---------------------------------------------------------------------------


def test_phase_b_requirement_authority_is_the_frozen_revision(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = _make_repo(tmp_path)
    task = tmp_path / "task"
    task.mkdir()

    source = repository / "requirements.md"
    source.write_text(
        _requirement_text("Frozen authority version one."),
        encoding="utf-8",
    )
    _commit_all(repository, "requirements v1")

    revision = create_requirement_revision(
        repository_path=repository,
        task_directory=task,
        source_paths=[source],
    )

    # The mutable repository source changes after the freeze. The active
    # REQREV must remain the semantic authority for the Auditor.
    source.write_text(
        _requirement_text("Mutable current source version two."),
        encoding="utf-8",
    )

    audit_context = SimpleNamespace(
        audit_cycle=1,
        requirement_revision_id=revision.requirement_revision_id,
        project_snapshot_id="SNAP-000001",
    )

    snapshot = SimpleNamespace(
        project_snapshot_id="SNAP-000001",
        head_commit="a" * 40,
        fingerprint="sha256:" + "b" * 64,
        files=(),
    )

    check = _Dumpable(
        {
            "check_id": "CHK-000001",
            "covers": ["REQ"],
            "applies_preconditions": [],
            "verification_constraints": [],
            "role": "challenge",
            "preferred_method": "static_inspection",
            "intent": "Verify observable behavior.",
        },
        check_id="CHK-000001",
    )

    plan = _Dumpable(
        {
            "schema_version": 1,
            "task_id": "task-1",
            "audit_cycle": 1,
            "requirement_revision_id": (
                revision.requirement_revision_id
            ),
            "project_snapshot_id": "SNAP-000001",
            "requirements": {"REQ-001": {"checks": [check.payload]}},
        },
        requirements={"REQ-001": SimpleNamespace(checks=(check,))},
    )

    monkeypatch.setattr(
        context_module,
        "load_audit_context",
        lambda **kwargs: audit_context,
    )
    monkeypatch.setattr(
        context_module,
        "assert_audit_cycle_snapshot_current",
        lambda **kwargs: snapshot,
    )
    monkeypatch.setattr(
        context_module,
        "load_project_snapshot",
        lambda **kwargs: snapshot,
    )
    monkeypatch.setattr(
        context_module,
        "load_audit_plan",
        lambda **kwargs: plan,
    )
    monkeypatch.setattr(
        context_module,
        "list_phase_b_added_checks",
        lambda **kwargs: (),
    )
    monkeypatch.setattr(
        context_module,
        "list_execution_provenance",
        lambda **kwargs: (),
    )
    monkeypatch.setattr(
        context_module,
        "list_evidence",
        lambda **kwargs: (),
    )
    monkeypatch.setattr(
        context_module,
        "list_check_results",
        lambda **kwargs: (),
    )

    context = build_phase_b_audit_context(
        repository_path=repository,
        task_directory=task,
        audit_cycle=1,
        expected_task_id="task-1",
    )

    assert len(context.frozen_requirements) == 1
    frozen = context.frozen_requirements[0]

    assert "Frozen authority version one." in frozen.markdown
    assert "Mutable current source version two." not in frozen.markdown

    prompt = build_phase_b_audit_prompt(
        context=context,
        product_view=repository,
    )

    assert "Frozen authority version one." in prompt
    assert "Mutable current source version two." not in prompt

    # The prompt marks the frozen revision as the sole semantic authority
    # and denies authority to repository copies of Requirement sources.
    assert "sole semantic authority" in prompt
    assert "not an independent or newer authority" in prompt


# ---------------------------------------------------------------------------
# TEST 11 — task runtime artifacts never enter the Product View
# ---------------------------------------------------------------------------


def test_task_runtime_artifacts_are_not_exposed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = _make_repo(tmp_path)
    task = tmp_path / "state" / "task"

    _write_product_files(repository)
    _commit_all(repository, "product only")

    snapshot = create_project_snapshot(
        repository_path=repository,
        task_directory=task,
    )

    # Populate the task state root with Controller-owned runtime artifacts.
    cycle = audit_cycle_directory(task, 1)
    cycle.mkdir(parents=True)

    (cycle / "audit-result.json").write_text("{}", encoding="utf-8")
    (cycle / "repair-request.json").write_text("{}", encoding="utf-8")
    (cycle / "human-verification-request.json").write_text(
        "{}", encoding="utf-8"
    )
    (task / "requirement-state.json").write_text("{}", encoding="utf-8")
    (task / "requirements").mkdir()
    (task / "requirements" / "active.json").write_text("{}", encoding="utf-8")

    _install_snapshot_guard(monkeypatch, snapshot)

    view = materialize_phase_b_product_view(
        task_directory=task,
        repository_path=repository,
        audit_cycle=1,
    )

    materialized = _view_paths(view.path)

    assert materialized == {
        "docs/manual.md",
        "pyproject.toml",
        "src/app.py",
        "tests/test_app.py",
    }

    for path in materialized:
        assert not path.startswith("audit/")
        assert "requirement-state" not in path
        assert "repair-request" not in path
        assert "human-verification" not in path
        assert "audit-result" not in path


def test_task_state_root_inside_repository_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = _make_repo(tmp_path)
    task = repository / "state" / "task"

    (repository / "app.txt").write_text("app\n", encoding="utf-8")
    _commit_all(repository, "initial")

    snapshot = create_project_snapshot(
        repository_path=repository,
        task_directory=tmp_path / "elsewhere",
    )

    _prepare_cycle(task)
    _install_snapshot_guard(monkeypatch, snapshot)

    with pytest.raises(AuditExecutionWorkspacePathError):
        materialize_audit_execution_workspace(
            task_directory=task,
            repository_path=repository,
            audit_cycle=1,
        )


# ---------------------------------------------------------------------------
# TEST 12 — workspace changes do not modify the original repository
# ---------------------------------------------------------------------------


def test_workspace_mutations_do_not_touch_original_repository(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository = _make_repo(tmp_path)
    task = tmp_path / "task"

    _write_product_files(repository)
    _commit_all(repository, "product")

    original_bytes = (repository / "src" / "app.py").read_bytes()

    snapshot = create_project_snapshot(
        repository_path=repository,
        task_directory=task,
    )

    _prepare_cycle(task)
    _install_snapshot_guard(monkeypatch, snapshot)

    workspace = materialize_audit_execution_workspace(
        task_directory=task,
        repository_path=repository,
        audit_cycle=1,
    )

    copied = workspace.path / "src" / "app.py"
    copied.write_text("AUDITOR-MUTATED\n", encoding="utf-8")
    (workspace.path / "auditor-scratch.txt").write_text(
        "scratch\n", encoding="utf-8"
    )
    (workspace.path / "docs" / "manual.md").unlink()

    assert (repository / "src" / "app.py").read_bytes() == original_bytes
    assert not (repository / "auditor-scratch.txt").exists()
    assert (repository / "docs" / "manual.md").exists()

    # No shared inode: the copy is byte-independent.
    assert copied.lstat().st_ino != (
        repository / "src" / "app.py"
    ).lstat().st_ino or copied.lstat().st_dev != (
        repository / "src" / "app.py"
    ).lstat().st_dev


# ---------------------------------------------------------------------------
# TEST 13 — legacy compatibility: no over-exclusion
# ---------------------------------------------------------------------------


def test_legacy_repository_without_control_artifacts_unchanged(
    tmp_path: Path,
) -> None:
    repository = _make_repo(tmp_path)
    task = tmp_path / "task"

    _write_product_files(repository)

    # A nested .agent directory was never excluded by the legacy root-only
    # rule; the vNext policy must not widen that behavior silently.
    nested_agent = repository / "sub" / ".agent"
    nested_agent.mkdir(parents=True)
    (nested_agent / "state.json").write_text("{}", encoding="utf-8")

    _commit_all(repository, "legacy layout")

    snapshot = create_project_snapshot(
        repository_path=repository,
        task_directory=task,
    )

    paths = {item.path for item in snapshot.files}

    assert paths == {
        "docs/manual.md",
        "pyproject.toml",
        "src/app.py",
        "sub/.agent/state.json",
        "tests/test_app.py",
    }


# ---------------------------------------------------------------------------
# TEST 14 — deterministic Product View construction
# ---------------------------------------------------------------------------


def test_snapshot_construction_is_deterministic(
    tmp_path: Path,
) -> None:
    repository = _make_repo(tmp_path)
    task = tmp_path / "task"

    _write_product_files(repository)
    _write_control_files(repository)
    (repository / "docs" / "agent-guide.md").write_text(
        "guide\n", encoding="utf-8"
    )
    _commit_all(repository, "mixed content")

    first = create_project_snapshot(
        repository_path=repository,
        task_directory=task,
    )

    second = create_project_snapshot(
        repository_path=repository,
        task_directory=task,
    )

    assert first.fingerprint == second.fingerprint
    assert [entry.model_dump() for entry in first.files] == [
        entry.model_dump() for entry in second.files
    ]

    assert (
        current_project_fingerprint(repository)
        == first.fingerprint
    )
    assert (
        current_project_fingerprint(repository)
        == current_project_fingerprint(repository)
    )
