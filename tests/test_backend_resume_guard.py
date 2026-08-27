"""Backend resume compatibility guard (Stage A3, ADR-0001 §2.6).

An incompatible persisted backend identity fails closed with the
deterministic ``BackendCompatibilityError`` before any invocation or
state write: the state file stays byte-identical, no lifecycle
transition is claimed, and no unrelated HUMAN_REQUIRED reason is
reused. Legacy archives missing the additive fields default to
``backend_id="claude"`` / contract v0 and proceed normally.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from long_agent_orchestrator.autonomous_environment_capabilities import (
    EnvironmentCapabilitySnapshot,
)
from long_agent_orchestrator.autonomous_invocation import (
    AutonomousInvocationService,
)
from long_agent_orchestrator.autonomous_runtime import (
    AutonomousInvocationContext,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
)
from long_agent_orchestrator.backends.resume_guard import (
    ensure_backend_resume_compatibility,
)
from long_agent_orchestrator.cli import main as cli_main
from long_agent_orchestrator.harness_backend import (
    BackendCompatibilityError,
)

_FIXTURE = (
    Path(__file__).parent
    / "fixtures"
    / "autonomous_state_v2_pre_a3.json"
)


def _write_fake_claude(
    executable: Path,
    captured: Path,
) -> None:
    executable.write_text(
        f"""#!/usr/bin/env python3
import json
import sys
from pathlib import Path
Path({str(captured)!r}).write_text(
    json.dumps(sys.argv[1:]),
    encoding="utf-8",
)
print(json.dumps({{
    "is_error": False,
    "terminal_reason": "completed",
    "subtype": "success",
    "session_id": "guard-session",
    "num_turns": 1,
}}))
""",
        encoding="utf-8",
    )
    executable.chmod(0o755)


def _state(
    repository: Path,
    *,
    backend_id: str | None = "claude",
    backend_contract_version: int | None = 0,
) -> AutonomousState:
    return AutonomousState(
        task_id="guard-task",
        repository_path=str(repository),
        task_description="Resume guard test.",
        base_commit="abc123",
        status="paused",
        claude_session_id="existing-session",
        backend_id=(
            backend_id
            if backend_id is not None
            else "claude"
        ),
        backend_contract_version=(
            backend_contract_version
            if backend_contract_version is not None
            else 0
        ),
    )


def _service(
    *,
    repository: Path,
    task_directory: Path,
    executable: Path,
) -> AutonomousInvocationService:
    return AutonomousInvocationService(
        runtime=AutonomousInvocationContext(
            task_directory=task_directory,
            repository_path=repository,
            claude_executable=str(executable),
            environment_capability_probe=(
                lambda: EnvironmentCapabilitySnapshot(
                    probe_status="unknown",
                )
            ),
        ),
        utc_now_iso=lambda: "2026-08-27T00:00:00+00:00",
        seconds_since=lambda _value: 0.0,
        repository_latest_mtime=lambda _path: 0.0,
    )


# ── Guard unit semantics ──


def test_negative_contract_version_is_rejected_at_model_boundary() -> None:
    import pytest as _pytest
    from pydantic import ValidationError

    with _pytest.raises(ValidationError):
        AutonomousState(
            task_id="negative-version",
            repository_path="/tmp/repository",
            task_description="Negative contract version.",
            base_commit="abc123",
            backend_contract_version=-1,
        )

    from long_agent_orchestrator.autonomous_state_v2 import (
        InvocationAccountingBlock,
    )

    with _pytest.raises(ValidationError):
        InvocationAccountingBlock(backend_contract_version=-1)


def test_unknown_backend_id_is_refused() -> None:
    with pytest.raises(BackendCompatibilityError) as excinfo:
        ensure_backend_resume_compatibility(
            backend_id="gpt-harness",
            backend_contract_version=0,
        )

    assert "gpt-harness" in str(excinfo.value)


def test_future_contract_version_is_refused() -> None:
    with pytest.raises(BackendCompatibilityError) as excinfo:
        ensure_backend_resume_compatibility(
            backend_id="claude",
            backend_contract_version=1,
        )

    assert "contract version 1" in str(excinfo.value)


def test_legacy_missing_fields_default_to_claude_v0() -> None:
    ensure_backend_resume_compatibility(
        backend_id=None,
        backend_contract_version=None,
    )

    ensure_backend_resume_compatibility(
        backend_id="claude",
        backend_contract_version=0,
    )


# ── Invocation-level fail-closed behavior ──


def test_unknown_backend_state_fails_closed_before_invocation(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    task_directory = tmp_path / "task"
    repository.mkdir()
    task_directory.mkdir()

    captured = tmp_path / "arguments.json"
    executable = tmp_path / "fake-claude.py"
    _write_fake_claude(executable, captured)

    state = _state(
        repository,
        backend_id="gpt-harness",
    )

    # Persist the incompatible state; the refusal must leave these
    # exact bytes untouched.
    from long_agent_orchestrator.autonomous_state import (
        save_autonomous_state,
    )

    state_file = save_autonomous_state(state, task_directory)
    bytes_before = state_file.read_bytes()

    with pytest.raises(BackendCompatibilityError):
        _service(
            repository=repository,
            task_directory=task_directory,
            executable=executable,
        ).run(
            state=state,
            max_turns=3,
            prompt="Must not reach the backend.",
            call_kind="development",
            resume_session_id="existing-session",
        )

    assert state_file.read_bytes() == bytes_before
    assert not captured.exists()


def test_future_contract_version_state_fails_closed_before_invocation(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    task_directory = tmp_path / "task"
    repository.mkdir()
    task_directory.mkdir()

    captured = tmp_path / "arguments.json"
    executable = tmp_path / "fake-claude.py"
    _write_fake_claude(executable, captured)

    state = _state(
        repository,
        backend_contract_version=99,
    )

    from long_agent_orchestrator.autonomous_state import (
        save_autonomous_state,
    )

    state_file = save_autonomous_state(state, task_directory)
    bytes_before = state_file.read_bytes()

    with pytest.raises(BackendCompatibilityError):
        _service(
            repository=repository,
            task_directory=task_directory,
            executable=executable,
        ).run(
            state=state,
            max_turns=3,
            prompt="Must not reach the backend.",
            call_kind="development",
        )

    assert state_file.read_bytes() == bytes_before
    assert not captured.exists()

    # No lifecycle claim: the on-disk macro state is unchanged.
    reloaded = load_autonomous_state(task_directory)
    assert reloaded is not None
    assert reloaded.status == "paused"
    assert reloaded.human_required_reason is None


def test_compatible_state_proceeds_normally(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    task_directory = tmp_path / "task"
    repository.mkdir()
    task_directory.mkdir()

    captured = tmp_path / "arguments.json"
    executable = tmp_path / "fake-claude.py"
    _write_fake_claude(executable, captured)

    result = _service(
        repository=repository,
        task_directory=task_directory,
        executable=executable,
    ).run(
        state=_state(repository),
        max_turns=3,
        prompt="Proceed normally.",
        call_kind="development",
        resume_session_id="existing-session",
    )

    assert result.outcome.success is True

    arguments = json.loads(
        captured.read_text(encoding="utf-8")
    )

    assert "--resume" in arguments


# ── CLI seam ──


def test_cli_resume_refuses_incompatible_backend_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from long_agent_orchestrator.cli import _task_directory

    state_root = tmp_path / "state"
    state_root.mkdir(parents=True)
    task_directory = _task_directory(state_root, "guard-task")
    task_directory.mkdir(parents=True)

    incompatible = _state(
        tmp_path,
        backend_id="gpt-harness",
    )

    from long_agent_orchestrator.autonomous_state import (
        save_autonomous_state,
    )

    state_file = save_autonomous_state(
        incompatible,
        task_directory,
    )
    bytes_before = state_file.read_bytes()

    monkeypatch.chdir(tmp_path)

    exit_code = cli_main(
        [
            "autonomous-resume",
            "--task-id",
            "guard-task",
            "--state-root",
            str(state_root),
        ],
    )

    assert exit_code != 0

    stderr = capsys.readouterr().err
    assert "unknown backend" in stderr.lower()

    assert state_file.read_bytes() == bytes_before


# ── Legacy archive loading (real v2 shape, pre-A3 fields absent) ──


def test_pre_a3_v2_archive_fixture_loads_with_claude_defaults(
    tmp_path: Path,
) -> None:
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    task_directory.joinpath("autonomous-state.json").write_text(
        _FIXTURE.read_text(encoding="utf-8"),
        encoding="utf-8",
    )

    state = load_autonomous_state(task_directory)

    assert state is not None
    assert state.backend_id == "claude"
    assert state.backend_contract_version == 0
    assert state.opaque_session_ref is None
    assert state.claude_session_id == "legacy-session-42"
    assert state.status == "paused"

    # The guard accepts the defaulted legacy identity.
    ensure_backend_resume_compatibility(
        backend_id=state.backend_id,
        backend_contract_version=(
            state.backend_contract_version
        ),
    )

    # A save/reload round trip keeps the task resumable and stamps the
    # additive fields with their legacy-default values.
    from long_agent_orchestrator.autonomous_state import (
        save_autonomous_state,
    )

    save_autonomous_state(state, task_directory)
    reloaded = load_autonomous_state(task_directory)

    assert reloaded is not None
    assert reloaded.backend_id == "claude"
    assert reloaded.backend_contract_version == 0
    assert reloaded.claude_session_id == "legacy-session-42"
