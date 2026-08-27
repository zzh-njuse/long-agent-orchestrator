"""Neutral opaque session identity drives resume (post-review F3).

``(backend_id, opaque_session_ref, backend_contract_version)`` is the
canonical resume identity for the active Backend path: a populated
opaque ref **must** be selected for resume, legacy archives without
one fall back to ``claude_session_id`` under the Claude/v0 default,
and every rotation/reset path clears both identities consistently —
no scattered dual assignments, no stale resumable ref.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

from long_agent_orchestrator.autonomous_invocation import (
    AutonomousInvocationService,
)
from long_agent_orchestrator.autonomous_runtime import (
    AutonomousInvocationContext,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    clear_durable_session_identity,
    effective_resume_session_id,
    load_autonomous_state,
    save_autonomous_state,
    set_durable_session_identity,
)
from long_agent_orchestrator.cli import (
    _should_resume_interrupted_plan_session,
)

_SRC = (
    Path(__file__).parent.parent
    / "src"
    / "long_agent_orchestrator"
)


def _state(
    *,
    opaque: str | None,
    claude: str | None,
    **overrides: object,
) -> AutonomousState:
    values: dict[str, object] = {
        "task_id": "identity-task",
        "repository_path": "/tmp/repository",
        "task_description": "Session identity test.",
        "base_commit": "abc123",
        "status": "blocked",
        "failure_kind": "idle_timeout",
        "stage_count": 2,
        "claude_session_id": claude,
        "opaque_session_ref": opaque,
    }
    values.update(overrides)
    return AutonomousState(**values)  # type: ignore[arg-type]


# ── Selection precedence ──


def test_populated_opaque_ref_wins_over_legacy_mirror() -> None:
    state = _state(
        opaque="opaque-current",
        claude="legacy-stale",
    )

    assert (
        effective_resume_session_id(state)
        == "opaque-current"
    )


def test_legacy_archive_falls_back_to_claude_session_id() -> None:
    state = _state(opaque=None, claude="legacy-session")

    assert (
        effective_resume_session_id(state)
        == "legacy-session"
    )


def test_no_identity_means_fresh_session() -> None:
    state = _state(opaque=None, claude=None)

    assert effective_resume_session_id(state) is None


def test_interrupted_session_decision_reads_opaque_identity() -> None:
    opaque_only = _state(
        opaque="opaque-only",
        claude=None,
    )
    legacy_only = _state(
        opaque=None,
        claude="legacy-only",
    )
    cleared = _state(opaque=None, claude=None)

    assert (
        _should_resume_interrupted_plan_session(opaque_only)
        is True
    )
    assert (
        _should_resume_interrupted_plan_session(legacy_only)
        is True
    )
    assert (
        _should_resume_interrupted_plan_session(cleared)
        is False
    )


# ── Consistent set/clear ──


def test_set_and_clear_keep_both_identities_in_sync() -> None:
    state = _state(opaque=None, claude="legacy-session")

    set_durable_session_identity(state, "opaque-new")
    assert state.claude_session_id == "opaque-new"
    assert state.opaque_session_ref == "opaque-new"

    clear_durable_session_identity(state)
    assert state.claude_session_id is None
    assert state.opaque_session_ref is None
    assert effective_resume_session_id(state) is None


def test_identity_survives_save_and_reload(tmp_path: Path) -> None:
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    state = _state(
        opaque="opaque-durable",
        claude="opaque-durable",
        status="paused",
    )
    save_autonomous_state(state, task_directory)

    reloaded = load_autonomous_state(task_directory)

    assert reloaded is not None
    assert reloaded.opaque_session_ref == "opaque-durable"
    assert (
        effective_resume_session_id(reloaded)
        == "opaque-durable"
    )


# ── The selected identity reaches the actual invocation ──


def test_selected_opaque_ref_is_passed_to_the_invocation(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    task_directory = tmp_path / "task"
    repository.mkdir()
    task_directory.mkdir()

    captured = tmp_path / "argv.json"
    executable = tmp_path / "fake-claude.py"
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
    "session_id": "next-session",
}}))
""",
        encoding="utf-8",
    )
    executable.chmod(0o755)

    from long_agent_orchestrator.autonomous_environment_capabilities import (
        EnvironmentCapabilitySnapshot,
    )

    service = AutonomousInvocationService(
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

    state = _state(
        opaque="opaque-resume-9",
        claude="legacy-resume-9",
        status="running",
    )

    result = service.run(
        state=state,
        max_turns=3,
        prompt="Resume with the canonical identity.",
        call_kind="development",
        resume_session_id=effective_resume_session_id(state),
    )

    assert result.outcome.success is True

    arguments = json.loads(
        captured.read_text(encoding="utf-8")
    )

    assert "--resume" in arguments
    assert (
        arguments[arguments.index("--resume") + 1]
        == "opaque-resume-9"
    )


# ── Rotation keeps the identities synchronized ──


def test_update_state_after_stage_rotates_both_identities() -> None:
    from long_agent_orchestrator.budget import BudgetUsage
    from long_agent_orchestrator.stage_runner import (
        STAGE_COMPLETE_RESULT,
        update_state_after_stage,
    )

    state = _state(
        opaque="opaque-old",
        claude="opaque-old",
        status="running",
    )

    update_state_after_stage(
        state,
        stage_result=STAGE_COMPLETE_RESULT,
        session_id="rotated-session",
        is_new_session=True,
        budget_usage=BudgetUsage(),
        log_path="/tmp/log.json",
        result_text="done",
        failure_kind=None,
        last_error=None,
    )

    assert state.claude_session_id == "rotated-session"
    assert state.opaque_session_ref == "rotated-session"
    assert (
        state.current_stage_session_id == "rotated-session"
    )
    assert (
        effective_resume_session_id(state)
        == "rotated-session"
    )


# ── Mechanical guard: no scattered dual assignments remain ──


def test_no_direct_session_identity_assignments_outside_helpers() -> None:
    """Every set/clear goes through the narrow helpers.

    An AST walk over production modules: assignments to
    ``<something>.claude_session_id`` or
    ``<something>.opaque_session_ref`` may exist only inside
    ``autonomous_state.py`` (the helper definitions). This mechanically
    prevents a reset path from clearing only the legacy mirror and
    leaving a stale opaque ref resumable — or writing the two
    identities inconsistently.
    """

    violations: list[str] = []

    for path in sorted(_SRC.rglob("*.py")):
        relative = path.relative_to(_SRC).as_posix()

        if relative == "autonomous_state.py":
            continue

        if relative.startswith("backends/"):
            continue

        tree = ast.parse(path.read_text(encoding="utf-8"))

        for node in ast.walk(tree):
            if not isinstance(node, ast.Assign):
                continue

            for target in node.targets:
                if (
                    isinstance(target, ast.Attribute)
                    and target.attr
                    in {
                        "claude_session_id",
                        "opaque_session_ref",
                    }
                ):
                    violations.append(
                        f"{relative}: {target.attr}"
                    )

    assert not violations, (
        "direct session-identity assignments outside the "
        "autonomous_state helpers: " + "; ".join(violations)
    )
