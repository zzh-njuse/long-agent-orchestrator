"""Idempotent terminal replay for backend invocations (Stage A3).

ADR-0001 §2.3/§2.7: the ``(invocation_id, attempt_ordinal)`` pair is
persisted before each backend execution attempt, and the first
delivery of a terminal outcome wins — later deliveries of the same
attempt's terminal are recorded as replay evidence only, with no
second state transition or budget entry. Distinct Controller-visible
attempts each remain billable and counted.
"""

from __future__ import annotations

import json
from pathlib import Path

from long_agent_orchestrator.autonomous_environment_capabilities import (
    EnvironmentCapabilitySnapshot,
)
from long_agent_orchestrator.autonomous_invocation import (
    AutonomousInvocationService,
    apply_invocation_terminal,
    terminal_attempt_key,
)
from long_agent_orchestrator.autonomous_runtime import (
    AutonomousInvocationContext,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
    save_autonomous_state,
)
from long_agent_orchestrator.backend_invoker import (
    BackendAttemptResult,
    BackendInvoker,
    BudgetedRunResult,
)
from long_agent_orchestrator.budget import (
    BudgetDecision,
    BudgetUsage,
)


def _outcome(
    *,
    invocation_id: str,
    attempt_count: int = 1,
    calls: int = 1,
) -> BudgetedRunResult:
    return BudgetedRunResult(
        result=BackendAttemptResult(
            exit_code=0,
            duration_seconds=1.5,
            is_error=False,
            terminal_reason="completed",
            subtype="success",
            session_id="replay-session",
            num_turns=2,
        ),
        log_path=Path("/tmp/replay-log.json"),
        budget_usage=BudgetUsage(
            calls=calls,
            input_tokens=100 * calls,
            output_tokens=10 * calls,
        ),
        budget_decision=BudgetDecision(allowed=True),
        invocation_id=invocation_id,
        attempt_count=attempt_count,
    )


def _state() -> AutonomousState:
    return AutonomousState(
        task_id="replay-task",
        repository_path="/tmp/repository",
        task_description="Replay ledger test.",
        base_commit="abc123",
        status="running",
    )


# ── First-wins terminal ledger ──


def test_first_terminal_delivery_applies_once() -> None:
    state = _state()
    outcome = _outcome(
        invocation_id="inv-001",
        attempt_count=1,
        calls=1,
    )

    applied = apply_invocation_terminal(
        state,
        outcome=outcome,
        call_kind="development",
        utc_now_iso=lambda: "2026-08-27T00:00:01+00:00",
    )

    assert applied is True
    assert state.segment_count == 1
    assert state.budget_usage.calls == 1
    assert state.applied_terminal_attempts == ["inv-001#1"]
    assert state.last_terminal_invocation_id == "inv-001"
    assert state.last_terminal_attempt_ordinal == 1
    assert state.terminal_replay_count == 0
    assert state.active_invocation_id is None
    assert state.active_attempt_ordinal == 0


def test_non_adjacent_duplicate_is_rejected_for_task_lifetime() -> None:
    """The local reproduction ``A -> B -> A`` must not re-apply A."""

    state = _state()

    first_a = apply_invocation_terminal(
        state,
        outcome=_outcome(
            invocation_id="inv-A",
            attempt_count=1,
            calls=1,
        ),
        call_kind="development",
        utc_now_iso=lambda: "2026-08-27T00:00:01+00:00",
    )
    b = apply_invocation_terminal(
        state,
        outcome=_outcome(
            invocation_id="inv-B",
            attempt_count=1,
            calls=2,
        ),
        call_kind="development",
        utc_now_iso=lambda: "2026-08-27T00:00:02+00:00",
    )
    replayed_a = apply_invocation_terminal(
        state,
        outcome=_outcome(
            invocation_id="inv-A",
            attempt_count=1,
            calls=1,
        ),
        call_kind="development",
        utc_now_iso=lambda: "2026-08-27T00:00:03+00:00",
    )

    assert first_a is True
    assert b is True
    assert replayed_a is False

    assert state.segment_count == 2
    assert state.budget_usage.calls == 2
    assert state.terminal_replay_count == 1
    assert state.applied_terminal_attempts == [
        "inv-A#1",
        "inv-B#1",
    ]

    # The compatibility mirror still names the latest *applied*
    # terminal, not the rejected replay.
    assert state.last_terminal_invocation_id == "inv-B"


def test_duplicate_rejected_after_real_state_file_reload(
    tmp_path: Path,
) -> None:
    """The ledger survives a save/load round trip (restart replay)."""

    task_directory = tmp_path / "task"
    task_directory.mkdir()

    state = _state()
    apply_invocation_terminal(
        state,
        outcome=_outcome(
            invocation_id="inv-restart",
            attempt_count=2,
            calls=2,
        ),
        call_kind="development",
        utc_now_iso=lambda: "2026-08-27T00:00:01+00:00",
    )

    save_autonomous_state(state, task_directory)
    reloaded = load_autonomous_state(task_directory)

    assert reloaded is not None
    assert reloaded.applied_terminal_attempts == [
        "inv-restart#2"
    ]

    replayed = apply_invocation_terminal(
        reloaded,
        outcome=_outcome(
            invocation_id="inv-restart",
            attempt_count=2,
            calls=2,
        ),
        call_kind="development",
        utc_now_iso=lambda: "2026-08-27T09:00:00+00:00",
    )

    assert replayed is False
    assert reloaded.segment_count == 1
    assert reloaded.budget_usage.calls == 2
    assert reloaded.terminal_replay_count == 1


def test_distinct_attempts_of_one_logical_invocation_accounted_once(
    tmp_path: Path,
) -> None:
    """Two real attempts of one logical call: each billed, one terminal."""

    from long_agent_orchestrator.backends.scripted import (
        ScriptedAttempt,
        ScriptedBackend,
        ScriptedFailure,
    )
    from long_agent_orchestrator.harness_backend import Usage

    backend = ScriptedBackend(
        script=[
            ScriptedAttempt(
                status="failed",
                failure=ScriptedFailure(
                    kind="api_error",
                    terminal_reason="api_error",
                    stderr_excerpt=(
                        "temporary upstream api error"
                    ),
                ),
                usage=Usage(
                    input_tokens=10,
                    output_tokens=1,
                    cost_usd=0.1,
                ),
                terminal_reason="api_error",
            ),
            ScriptedAttempt(
                status="completed",
                usage=Usage(
                    input_tokens=20,
                    output_tokens=2,
                    cost_usd=0.2,
                ),
                session_id="ledger-session",
                terminal_reason="completed",
            ),
        ],
        run_directory=tmp_path / "runs",
    )

    invoker = BackendInvoker(
        run_directory=tmp_path / "runs",
        sleep_fn=lambda _seconds: None,
        backend=backend,
    )

    outcome = invoker.run(
        "Retry then succeed.",
        call_kind="development",
    )

    assert outcome.success is True
    assert outcome.attempt_count == 2
    assert outcome.budget_usage.calls == 2
    assert outcome.budget_usage.input_tokens == 30
    assert outcome.invocation_id

    state = _state()

    first = apply_invocation_terminal(
        state,
        outcome=outcome,
        call_kind="development",
        utc_now_iso=lambda: "2026-08-27T00:00:01+00:00",
    )
    duplicate = apply_invocation_terminal(
        state,
        outcome=outcome,
        call_kind="development",
        utc_now_iso=lambda: "2026-08-27T00:00:02+00:00",
    )

    assert first is True
    assert duplicate is False
    assert state.segment_count == 1
    assert state.budget_usage.calls == 2
    assert state.terminal_replay_count == 1
    assert state.applied_terminal_attempts == [
        terminal_attempt_key(outcome.invocation_id, 2),
    ]


def test_budget_refusal_keeps_identity_and_dedupes() -> None:
    """Refusals after real attempts: stable identity, explicit replay."""

    state = _state()

    # One real attempt terminal applied.
    apply_invocation_terminal(
        state,
        outcome=_outcome(
            invocation_id="inv-budget",
            attempt_count=1,
            calls=1,
        ),
        call_kind="development",
        utc_now_iso=lambda: "2026-08-27T00:00:01+00:00",
    )

    # The next attempt is refused by the budget before launch: the
    # refusal outcome carries the same logical invocation identity and
    # the attempt count reached before the refusal.
    refusal = BudgetedRunResult(
        result=BackendAttemptResult(
            exit_code=2,
            duration_seconds=0,
            is_error=True,
            terminal_reason="budget_exhausted",
            subtype="error_budget_exhausted",
            failure_kind="budget_exhausted",
        ),
        log_path=Path("/tmp/refusal-log.json"),
        budget_usage=BudgetUsage(
            calls=1,
            input_tokens=100,
            output_tokens=10,
        ),
        budget_decision=BudgetDecision(
            allowed=False,
            reasons=["total_tokens limit reached"],
        ),
        invocation_id="inv-budget",
        attempt_count=1,
    )

    first = apply_invocation_terminal(
        state,
        outcome=refusal,
        call_kind="development",
        utc_now_iso=lambda: "2026-08-27T00:00:02+00:00",
    )
    duplicate = apply_invocation_terminal(
        state,
        outcome=refusal,
        call_kind="development",
        utc_now_iso=lambda: "2026-08-27T00:00:03+00:00",
    )

    # The refusal shares the attempt-1 terminal identity of the real
    # attempt already applied, so it is replay evidence — never a
    # second application.
    assert first is False
    assert duplicate is False
    assert state.segment_count == 1
    assert state.terminal_replay_count == 2


def test_budget_refusal_before_any_attempt_dedupes_on_ordinal_zero() -> None:
    """A refusal that launched nothing keys itself as ordinal 0."""

    state = _state()

    refusal = BudgetedRunResult(
        result=BackendAttemptResult(
            exit_code=2,
            duration_seconds=0,
            is_error=True,
            terminal_reason="budget_exhausted",
            subtype="error_budget_exhausted",
            failure_kind="budget_exhausted",
        ),
        log_path=Path("/tmp/refusal-log.json"),
        budget_usage=BudgetUsage(),
        budget_decision=BudgetDecision(
            allowed=False,
            reasons=["calls limit reached: 1 >= 1"],
        ),
        invocation_id="inv-refused",
        attempt_count=0,
    )

    first = apply_invocation_terminal(
        state,
        outcome=refusal,
        call_kind="development",
        utc_now_iso=lambda: "2026-08-27T00:00:01+00:00",
    )
    duplicate = apply_invocation_terminal(
        state,
        outcome=refusal,
        call_kind="development",
        utc_now_iso=lambda: "2026-08-27T00:00:02+00:00",
    )

    assert first is True
    assert duplicate is False
    assert state.segment_count == 1
    assert state.terminal_replay_count == 1
    assert state.applied_terminal_attempts == ["inv-refused#0"]


def test_duplicate_terminal_delivery_is_replay_evidence_only() -> None:
    state = _state()
    outcome = _outcome(
        invocation_id="inv-001",
        attempt_count=1,
        calls=1,
    )

    first = apply_invocation_terminal(
        state,
        outcome=outcome,
        call_kind="development",
        utc_now_iso=lambda: "2026-08-27T00:00:01+00:00",
    )
    assert first is True

    segment_after_first = state.segment_count
    budget_after_first = state.budget_usage.model_copy(deep=True)
    result_after_first = state.last_result

    duplicate = apply_invocation_terminal(
        state,
        outcome=outcome,
        call_kind="development",
        utc_now_iso=lambda: "2026-08-27T00:00:02+00:00",
    )

    assert duplicate is False
    assert state.terminal_replay_count == 1
    assert state.segment_count == segment_after_first
    assert state.budget_usage == budget_after_first
    assert state.last_result == result_after_first


def test_distinct_attempts_are_each_applied_and_counted() -> None:
    state = _state()

    first = apply_invocation_terminal(
        state,
        outcome=_outcome(
            invocation_id="inv-001",
            attempt_count=1,
            calls=1,
        ),
        call_kind="development",
        utc_now_iso=lambda: "2026-08-27T00:00:01+00:00",
    )
    second = apply_invocation_terminal(
        state,
        outcome=_outcome(
            invocation_id="inv-002",
            attempt_count=2,
            calls=2,
        ),
        call_kind="development",
        utc_now_iso=lambda: "2026-08-27T00:00:02+00:00",
    )

    assert first is True
    assert second is True
    assert state.segment_count == 2
    assert state.budget_usage.calls == 2
    assert state.terminal_replay_count == 0
    assert state.last_terminal_invocation_id == "inv-002"
    assert state.last_terminal_attempt_ordinal == 2


def test_replayed_delivery_cannot_double_apply_usage() -> None:
    state = _state()

    apply_invocation_terminal(
        state,
        outcome=_outcome(
            invocation_id="inv-001",
            attempt_count=1,
            calls=1,
        ),
        call_kind="development",
        utc_now_iso=lambda: "2026-08-27T00:00:01+00:00",
    )

    # A re-delivery claims a doubled usage snapshot; the ledger must
    # refuse to apply it — the recorded budget stays at one attempt.
    doubled = _outcome(
        invocation_id="inv-001",
        attempt_count=1,
        calls=2,
    )

    applied = apply_invocation_terminal(
        state,
        outcome=doubled,
        call_kind="development",
        utc_now_iso=lambda: "2026-08-27T00:00:03+00:00",
    )

    assert applied is False
    assert state.budget_usage.calls == 1
    assert state.budget_usage.input_tokens == 100
    assert state.terminal_replay_count == 1


# ── Attempt identity persisted before the backend attempt ──


def _write_state_capturing_claude(
    executable: Path,
    state_snapshot: Path,
) -> None:
    executable.write_text(
        f"""#!/usr/bin/env python3
import json
import shutil
from pathlib import Path

# Capture the persisted state at the moment the backend attempt is
# executing: the replay identity must already be durable.
source = Path({str(state_snapshot.parent)!r}) / "task" / "autonomous-state.json"
if source.is_file():
    shutil.copyfile(source, {str(state_snapshot)!r})

print(json.dumps({{
    "is_error": False,
    "terminal_reason": "completed",
    "subtype": "success",
    "session_id": "replay-session",
    "num_turns": 1,
}}))
""",
        encoding="utf-8",
    )
    executable.chmod(0o755)


def test_attempt_identity_is_persisted_before_backend_attempt(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    task_directory = tmp_path / "task"
    repository.mkdir()
    task_directory.mkdir()

    snapshot = tmp_path / "mid-attempt-state.json"
    executable = tmp_path / "fake-claude.py"
    _write_state_capturing_claude(executable, snapshot)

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

    result = service.run(
        state=_state_with_repository(repository),
        max_turns=3,
        prompt="Persist replay identity before launch.",
        call_kind="development",
    )

    assert result.outcome.success is True

    mid_attempt = json.loads(
        snapshot.read_text(encoding="utf-8")
    )["invocation"]

    assert mid_attempt["active_call"] is True
    assert mid_attempt["active_invocation_id"]
    assert mid_attempt["active_attempt_ordinal"] == 1

    # After the terminal application the durable state records the
    # applied attempt and clears the active identity.
    final_state = load_autonomous_state(task_directory)
    assert final_state is not None
    assert final_state.active_invocation_id is None
    assert final_state.active_attempt_ordinal == 0
    assert (
        final_state.last_terminal_invocation_id
        == result.outcome.invocation_id
    )
    assert final_state.last_terminal_attempt_ordinal == 1
    assert final_state.terminal_replay_count == 0
    assert final_state.budget_usage.calls == 1


def _state_with_repository(
    repository: Path,
) -> AutonomousState:
    return AutonomousState(
        task_id="replay-task",
        repository_path=str(repository),
        task_description="Replay identity test.",
        base_commit="abc123",
        status="running",
    )


def test_distinct_real_attempts_each_counted_in_budget(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    task_directory = tmp_path / "task"
    repository.mkdir()
    task_directory.mkdir()

    executable = tmp_path / "fake-claude.py"
    executable.write_text(
        """#!/usr/bin/env python3
import json
print(json.dumps({
    "is_error": False,
    "terminal_reason": "completed",
    "subtype": "success",
    "session_id": "counting-session",
    "num_turns": 1,
    "usage": {"input_tokens": 10, "output_tokens": 2},
}))
""",
        encoding="utf-8",
    )
    executable.chmod(0o755)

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

    first = service.run(
        state=_state_with_repository(repository),
        max_turns=3,
        prompt="First logical call.",
        call_kind="development",
    )
    second = service.run(
        state=first.state,
        max_turns=3,
        prompt="Second logical call.",
        call_kind="development",
    )

    # Distinct logical calls: distinct invocation ids, both applied,
    # every real backend attempt billed exactly once.
    assert first.outcome.invocation_id != second.outcome.invocation_id
    assert second.state.segment_count == 2
    assert second.state.budget_usage.calls == 2
    assert second.state.terminal_replay_count == 0
    assert (
        second.state.last_terminal_invocation_id
        == second.outcome.invocation_id
    )


def test_replayed_delivery_of_saved_terminal_does_not_transition(
    tmp_path: Path,
) -> None:
    """重启后重放已应用的终态：只记证据，不二次转换。"""

    repository = tmp_path / "repository"
    task_directory = tmp_path / "task"
    repository.mkdir()
    task_directory.mkdir()

    executable = tmp_path / "fake-claude.py"
    executable.write_text(
        """#!/usr/bin/env python3
import json
print(json.dumps({
    "is_error": False,
    "terminal_reason": "completed",
    "subtype": "success",
    "session_id": "restart-session",
    "num_turns": 1,
    "usage": {"input_tokens": 7, "output_tokens": 3},
}))
""",
        encoding="utf-8",
    )
    executable.chmod(0o755)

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

    result = service.run(
        state=_state_with_repository(repository),
        max_turns=3,
        prompt="Original delivery.",
        call_kind="development",
    )

    state = result.state
    assert state.segment_count == 1
    assert state.terminal_replay_count == 0

    # Restart re-read: the same terminal outcome is re-presented to
    # the application ledger (no new backend attempt is launched).
    reapplied = apply_invocation_terminal(
        state,
        outcome=result.outcome,
        call_kind="development",
        utc_now_iso=lambda: "2026-08-27T00:09:00+00:00",
    )

    assert reapplied is False
    assert state.segment_count == 1
    assert state.budget_usage.calls == 1
    assert state.terminal_replay_count == 1
    assert state.status == "running"
