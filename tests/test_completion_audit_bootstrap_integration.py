"""Integration seam tests for vNext audit bootstrap before legacy completion audit."""

import subprocess
from pathlib import Path
from typing import Any

import pytest

import long_agent_orchestrator.cli as cli
from long_agent_orchestrator.audit_runtime import (
    ActiveRequirementRevisionError,
    activate_requirement_revision,
    audit_context_path,
)
from long_agent_orchestrator.requirement_revision import (
    create_requirement_revision,
)
from long_agent_orchestrator.requirement_state import (
    load_requirement_state,
)


def _git(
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


def _make_repo(
    tmp_path: Path,
) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()

    _git(
        repo,
        "init",
        "-q",
    )
    _git(
        repo,
        "config",
        "user.email",
        "test@example.com",
    )
    _git(
        repo,
        "config",
        "user.name",
        "Test User",
    )

    (repo / "README.md").write_text(
        "# test\n",
        encoding="utf-8",
    )

    _git(
        repo,
        "add",
        "README.md",
    )
    _git(
        repo,
        "commit",
        "-q",
        "-m",
        "initial",
    )

    return repo


def _activate_requirement(
    *,
    repo: Path,
    task: Path,
) -> None:
    source = repo / "requirements.md"

    source.write_text(
        """\
# Authoritative Requirements

## Functional Requirements

### REQ-001 — Example

Required: yes
Verification: auto

Requirement:
Perform the required behavior.

Acceptance:
- The behavior is externally observable.

Failure Behavior:
- The operation fails safely.
""",
        encoding="utf-8",
    )

    revision = create_requirement_revision(
        repository_path=repo,
        task_directory=task,
        source_paths=[source],
    )

    activate_requirement_revision(
        task_directory=task,
        requirement_revision_id=(
            revision.requirement_revision_id
        ),
    )


class _FakeCompletionAuditService:
    def __init__(
        self,
        *,
        on_run: Any,
    ) -> None:
        self._on_run = on_run

    def run_once(
        self,
        *,
        state: Any,
        max_turns: int,
        human_wait_minutes: int,
    ) -> tuple[Any, None]:
        self._on_run(
            state=state,
            max_turns=max_turns,
            human_wait_minutes=human_wait_minutes,
        )
        return state, None


def test_legacy_completion_audit_still_runs_without_active_revision(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    events: list[str] = []

    real_bootstrap = (
        cli.bootstrap_audit_runtime
    )

    def tracked_bootstrap(
        *,
        repository_path: Path,
        task_directory: Path,
    ):
        events.append("bootstrap")
        return real_bootstrap(
            repository_path=repository_path,
            task_directory=task_directory,
        )

    def on_run(
        **_: Any,
    ) -> None:
        events.append("legacy_completion_audit")

    monkeypatch.setattr(
        cli,
        "bootstrap_audit_runtime",
        tracked_bootstrap,
    )
    monkeypatch.setattr(
        cli,
        "_create_completion_audit_service",
        lambda **_: _FakeCompletionAuditService(
            on_run=on_run
        ),
    )

    sentinel = object()

    returned_state, document = (
        cli._run_completion_audit_once(
            state=sentinel,  # type: ignore[arg-type]
            task_directory=task,
            repository_path=repo,
            claude_executable="unused",
            max_turns=10,
            human_wait_minutes=15,
        )
    )

    assert returned_state is sentinel
    assert document is None
    assert events == [
        "bootstrap",
        "legacy_completion_audit",
    ]

    # No active revision means bootstrap is a strict no-op.
    assert not (
        task / "audit"
    ).exists()


def test_vnext_bootstrap_completes_before_legacy_audit_runs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    _activate_requirement(
        repo=repo,
        task=task,
    )

    observed = {
        "ran": False,
    }

    def on_run(
        **_: Any,
    ) -> None:
        observed["ran"] = True

        context = audit_context_path(
            task,
            1,
        )

        assert context.is_file()

        state = load_requirement_state(
            task_directory=task
        )

        assert state.audit_cycle == 1
        assert (
            state.requirement_revision_id
            == "REQREV-000001"
        )
        assert (
            state.project_snapshot_id
            == "SNAP-000001"
        )
        assert set(
            state.requirements
        ) == {
            "REQ-001",
        }

    monkeypatch.setattr(
        cli,
        "_create_completion_audit_service",
        lambda **_: _FakeCompletionAuditService(
            on_run=on_run
        ),
    )

    sentinel = object()

    returned_state, document = (
        cli._run_completion_audit_once(
            state=sentinel,  # type: ignore[arg-type]
            task_directory=task,
            repository_path=repo,
            claude_executable="unused",
            max_turns=10,
            human_wait_minutes=15,
        )
    )

    assert observed["ran"]
    assert returned_state is sentinel
    assert document is None


def test_invalid_active_pointer_fails_before_legacy_audit_runs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    active = (
        task
        / "requirements"
        / "active.json"
    )
    active.parent.mkdir(
        parents=True,
    )

    active.write_text(
        """\
{
  "schema_version": 1,
  "requirement_revision_id": "REQREV-000001",
  "activated_at": "invalid"
}
""",
        encoding="utf-8",
    )

    ran = False

    def on_run(
        **_: Any,
    ) -> None:
        nonlocal ran
        ran = True

    monkeypatch.setattr(
        cli,
        "_create_completion_audit_service",
        lambda **_: _FakeCompletionAuditService(
            on_run=on_run
        ),
    )

    with pytest.raises(
        ActiveRequirementRevisionError,
    ):
        cli._run_completion_audit_once(
            state=object(),  # type: ignore[arg-type]
            task_directory=task,
            repository_path=repo,
            claude_executable="unused",
            max_turns=10,
            human_wait_minutes=15,
        )

    assert not ran
    assert not (
        task / "audit"
    ).exists()
