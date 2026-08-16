"""A resumed Development continuation must carry a committed attempt.

Live R2 proved the seam: after Recovery exhausted (stage-031 1/3,
recovery 2/2 over ``structured_finalizer_invalid``), ONE
``autonomous-resume`` started the same-stage Development continuation,
the call did real stage work and completed the Stage — but the final
authoritative PLAN still said ``completed 1/3``. The in-invocation
reroute (e4e7629) commits attempts correctly; the CLI resume entry's
legacy direct invocation did not. It ran the model call WITHOUT the
``stage_attempt_retry_pending`` -> ``commit_pending_stage_attempt``
seam, and the completion path then restored the orchestrator-owned
pre-call plan runtime snapshot of attempt 1, so ``finish_plan_stage``
wrote ``completed`` over the stale count.

These tests pin the fixed contract through the SAME production
persistence path the live run used (the ``autonomous-resume`` CLI
entry over a persisted checkpoint):

- the rerouted Development call observes authoritative PLAN attempts
  already incremented (1/3 -> 2/3) BEFORE the model call;
- completion durably records ``completed 2/3`` from freshly loaded
  PLAN.json, and no later operation rolls the count back;
- the committed-attempt crash window (commit done, model call not
  yet started) replays without a second increment;
- a crash between the reroute marker and the commit commits exactly
  once;
- a failed rerouted attempt keeps its attempt durably consumed, and
  recovery/finalizer calls never consume Development attempts;
- still-available recovery runs first on resume;
- crash replay of an in-flight committed attempt (``interrupted``)
  never increments;
- the exhausted 3/3 boundary still escalates HUMAN_REQUIRED with no
  attempt 4 — including from the post-commit crash window.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanStage,
    load_autonomous_plan,
    save_autonomous_plan,
    save_plan_runtime_snapshot,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
    save_autonomous_state,
)
from long_agent_orchestrator.cli import _task_directory, main
from long_agent_orchestrator.handoff_docs import (
    save_stage_snapshot,
    take_dev_docs_snapshot,
)
from long_agent_orchestrator.stage_attempt_budget import (
    uncommitted_development_continuation,
)
from long_agent_orchestrator.verification import (
    VerificationCommandResult,
    VerificationRunResult,
    save_verification_result,
)

TASK_ID = "resume-attempt-commencement"

FINALIZER_FAILURE = (
    "Invalid structured finalizer output: structured output "
    "retries exhausted (terminal_reason="
    "structured_output_retry_exhausted): schema validation failed"
)


# ──────────────────────────────────────────────────────────────────
# Fixtures: the durable real-R2 checkpoint
# ──────────────────────────────────────────────────────────────────


def _git(
    repository: Path,
    *arguments: str,
) -> str:
    completed = subprocess.run(
        ["git", *arguments],
        cwd=repository,
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout.strip()


def _repository(tmp_path: Path) -> Path:
    repository = tmp_path / "repository"
    repository.mkdir()
    _git(repository, "init")
    _git(repository, "config", "user.email", "test@example.com")
    _git(repository, "config", "user.name", "Test")

    agent_docs = repository / "docs" / "agent"
    agent_docs.mkdir(parents=True)
    (agent_docs / "TASK.md").write_text(
        "# Task\n\nComplete the planned work.\n",
        encoding="utf-8",
    )
    (agent_docs / "DECISIONS.md").write_text(
        "# Decisions\n",
        encoding="utf-8",
    )
    (agent_docs / "HANDOFF.md").write_text(
        "# Handoff\n\n_Updated: 2026-08-15T00:00:00+00:00_\n",
        encoding="utf-8",
    )
    _git(repository, "add", "docs")
    _git(repository, "commit", "-m", "dev docs")
    return repository


def _plan_stage(
    index: int,
    *,
    status: str,
    attempts: int,
) -> AutonomousPlanStage:
    return AutonomousPlanStage.model_validate(
        {
            "stage_id": f"stage-{index:03d}",
            "title": f"Stage {index}",
            "objective": f"Implement planned stage {index}",
            "dependencies": (
                [] if index == 1 else [f"stage-{index - 1:03d}"]
            ),
            "acceptance_criteria": ["External verification passes"],
            "verification_commands": ["true"],
            "status": status,
            "attempts": attempts,
            "max_attempts": 3,
            "completed_stage_number": (
                index if status == "completed" else None
            ),
            "last_summary": (
                f"Stage {index} completed"
                if status == "completed"
                else None
            ),
        }
    )


def _write_plan(
    repository: Path,
    *,
    current_attempts: int,
) -> None:
    """PLAN revision 7 mirroring the live R2 shape.

    stage-001..030 completed, stage-031 ``in_progress`` with the given
    attempt usage, stage-032/033 pending.
    """

    stages = [
        _plan_stage(
            index,
            status="completed",
            attempts=1,
        )
        for index in range(1, 31)
    ]
    stages.append(
        _plan_stage(
            31,
            status="in_progress",
            attempts=current_attempts,
        ),
    )
    stages.extend(
        _plan_stage(
            index,
            status="pending",
            attempts=0,
        )
        for index in (32, 33)
    )

    save_autonomous_plan(
        repository,
        AutonomousPlanDocument(
            task_id=TASK_ID,
            objective="Complete the planned work.",
            revision=7,
            stages=stages,
        ),
    )


def _checkpoint(
    tmp_path: Path,
    *,
    current_attempts: int = 1,
    last_stage_result: str = "structured_finalizer_invalid",
    marker: bool = False,
    recovery: str = "exhausted_live",
    seed_verification: bool = False,
) -> tuple[Path, Path, Path]:
    """Persist the R2-style checkpoint the operator resumed from.

    ``recovery`` selects the durable recovery-epoch shape:

    - ``exhausted_live``: the failed attempt's chain is recorded and
      spent (recovery_required=True, 2/2, attempted stage 30) — the
      exact live-R2 paused boundary;
    - ``remaining_live``: same chain with one attempt still available;
    - ``retired``: the epoch was retired by the recovery-exhaustion
      reroute (totals history intact, local chain cleared) — the
      post-reroute durable shape.
    """

    repository = _repository(tmp_path)
    state_root = tmp_path / "state"
    task_directory = _task_directory(state_root, TASK_ID)
    task_directory.mkdir(parents=True)

    _write_plan(repository, current_attempts=current_attempts)

    state = AutonomousState(
        task_id=TASK_ID,
        repository_path=str(repository),
        task_description="Complete the planned work.",
        base_commit=_git(repository, "rev-parse", "HEAD"),
        plan_required=True,
        plan_revision=7,
        plan_stage_count=33,
        completed_plan_stages=30,
        current_plan_stage_id="stage-031",
        current_plan_stage_title="Stage 31",
        stage_count=30,
    )
    state.status = "paused"
    state.handoff_ready = False
    state.last_stage_result = last_stage_result
    state.last_error = FINALIZER_FAILURE
    state.last_call_terminal_reason = (
        "structured_output_retry_exhausted"
    )
    state.failure_kind = None
    state.stage_attempt_retry_pending = marker
    state.claude_session_id = None
    state.current_stage_session_id = None

    if recovery == "exhausted_live":
        state.recovery_required = True
        state.recovery_attempted_stage = 30
        state.recovery_attempt_count = 2
        state.recovery_attempt_totals_by_stage = {"30": 2}
        state.recovery_last_failure = FINALIZER_FAILURE
    elif recovery == "remaining_live":
        state.recovery_required = True
        state.recovery_attempted_stage = 30
        state.recovery_attempt_count = 1
        state.recovery_attempt_totals_by_stage = {"30": 1}
        state.recovery_last_failure = FINALIZER_FAILURE
    elif recovery == "retired":
        state.recovery_required = False
        state.recovery_attempted_stage = None
        state.recovery_attempt_count = 0
        state.recovery_attempt_totals_by_stage = {"30": 2}
        state.recovery_last_failure = None
    else:
        raise ValueError(f"unknown recovery shape: {recovery}")

    save_autonomous_state(state, task_directory)

    # The orchestrator-owned snapshots left behind when the committed
    # attempt began (cleared only after accepted progress).
    save_plan_runtime_snapshot(
        task_directory,
        load_autonomous_plan(
            repository,
            expected_task_id=TASK_ID,
        ),
    )
    save_stage_snapshot(
        take_dev_docs_snapshot(repository),
        task_directory,
    )

    if seed_verification:
        save_verification_result(
            task_directory,
            VerificationRunResult(
                schema_version=1,
                stage_id="stage-031",
                repository_path=str(repository),
                started_at="2026-08-15T00:00:00+00:00",
                completed_at="2026-08-15T00:01:00+00:00",
                status="failed",
                passed=False,
                commands=(
                    VerificationCommandResult(
                        command="true",
                        executed_command="true",
                        status="failed",
                        exit_code=1,
                        stdout="",
                        stderr="one check failed",
                        duration_seconds=1.0,
                    ),
                ),
                error=None,
            ),
        )

    return repository, state_root, task_directory


# ──────────────────────────────────────────────────────────────────
# Fake Claude: scripted per-call behaviors over the real CLI entry
# ──────────────────────────────────────────────────────────────────


def _scripted_claude(
    tmp_path: Path,
    *,
    behaviors: list[str],
) -> Path:
    """A fake Claude executable driven by a per-call behavior script.

    Each model invocation consumes the next behavior:

    - ``stage_complete``: development call completing its prompted
      stage (STAGE_RESULT stage_complete; task_complete at the
      Completion Audit prompt);
    - ``max_turns``: development call hitting max_turns without a
      valid STAGE_RESULT update;
    - ``finalizer_acceptance_incomplete``: structured finalizer whose
      verdict sends the stage back to Development.

    Every call captures the authoritative PLAN.json it observed and a
    trace record (call kind + prompted stage number).
    """

    scenario = tmp_path / "scenario.json"
    scenario.write_text(
        json.dumps(behaviors),
        encoding="utf-8",
    )
    captures = tmp_path / "captures"
    trace = tmp_path / "trace.jsonl"

    script = tmp_path / "scripted-claude.py"
    script.write_text(
        f"""#!/usr/bin/env python3
import json
import re
import sys
from pathlib import Path

SCENARIO = Path({str(scenario)!r})
CAPTURES = Path({str(captures)!r})
TRACE = Path({str(trace)!r})

behaviors = json.loads(SCENARIO.read_text(encoding="utf-8"))

# The controller probes MCP availability with ``<executable> mcp list``
# before model calls; that is not a model invocation.
if sys.argv[1:3] == ["mcp", "list"]:
    print("mcp servers: none")
    raise SystemExit(0)

count = len(TRACE.read_text(encoding="utf-8").splitlines()) if TRACE.exists() else 0
if count >= len(behaviors):
    raise SystemExit("scenario exhausted")
behavior = behaviors[count]

arguments = " ".join(sys.argv[1:])
is_audit = "Completion Audit" in arguments
is_finalizer = (
    "recovery finalizer" in arguments
    or "independent stage finalizer" in arguments
)
if is_audit:
    kind = "completion_audit"
elif is_finalizer:
    kind = "finalizer"
else:
    kind = "development"

stage_match = re.search(r"Expected stage_number:\\s*(\\d+)", arguments)
if stage_match is None:
    stage_match = re.search(r"Stage ID: stage-(\\d+)", arguments)
stage_number = int(stage_match.group(1)) if stage_match else count + 1

CAPTURES.mkdir(parents=True, exist_ok=True)
plan = json.loads(Path("docs/agent/PLAN.json").read_text(encoding="utf-8"))
(CAPTURES / f"plan-at-call-{{count + 1}}.json").write_text(
    json.dumps(plan, indent=1),
    encoding="utf-8",
)
TRACE.parent.mkdir(parents=True, exist_ok=True)
with TRACE.open("a", encoding="utf-8") as handle:
    handle.write(json.dumps({{
        "call": count + 1,
        "kind": kind,
        "stage_number": stage_number,
        "behavior": behavior,
    }}) + "\\n")

if behavior == "max_turns":
    print(json.dumps({{
        "is_error": True,
        "terminal_reason": "max_turns",
        "subtype": "error_max_turns",
        "session_id": f"scripted-{{count + 1}}",
        "num_turns": 40,
        "usage": {{"input_tokens": 100, "output_tokens": 20}},
        "result": "max turns reached",
    }}))
    raise SystemExit(0)

if behavior == "finalizer_acceptance_incomplete":
    print(json.dumps({{
        "is_error": False,
        "terminal_reason": "completed",
        "subtype": "success",
        "session_id": f"scripted-{{count + 1}}",
        "num_turns": 2,
        "usage": {{"input_tokens": 100, "output_tokens": 20}},
        "result": "completed",
        "structured_output": {{
            "schema_version": 1,
            "summary": "The current stage requires another development attempt.",
            "sections": [
                {{
                    "target": "known_issues",
                    "title": "Verification failure",
                    "markdown": "Authoritative verification did not pass.",
                }}
            ],
            "current_stage_acceptance_incomplete": True,
            "acceptance_gap_reason": "The external verification report failed.",
            "human_request": None,
        }},
    }}))
    raise SystemExit(0)

# stage_complete
outcome = "task_complete" if is_audit else "stage_complete"
docs = Path("docs/agent")
docs.mkdir(parents=True, exist_ok=True)
(docs / "HANDOFF.md").write_text(
    "# Handoff\\n"
    "\\n"
    "## Overall progress\\n"
    f"Call {{count + 1}} complete.\\n"
    "\\n"
    "## Completed this stage\\n"
    f"Planned stage {{stage_number}} complete.\\n"
    "\\n"
    "## Current architecture\\n"
    "Stable.\\n"
    "\\n"
    "## Verification\\n"
    "Passed.\\n"
    "\\n"
    "## Known issues\\n"
    "None.\\n"
    "\\n"
    "## Next actions\\n"
    "Continue.\\n"
    "\\n"
    "## Human decision\\n"
    "Question: None\\n"
    "Recommendation: None\\n"
    "Fallback: None\\n"
    "\\n"
    "---\\n"
    f"_Updated: 2026-08-15T00:00:{{count + 1:02d}}:00+00:00_\\n",
    encoding="utf-8",
)
(docs / "STAGE_RESULT.json").write_text(
    json.dumps(
        {{
            "schema_version": 1,
            "stage_number": stage_number,
            "outcome": outcome,
            "summary": f"planned stage {{stage_number}} complete",
            "verification": {{"passed": True, "commands": ["true"]}},
            "human_request": None,
        }},
        indent=2,
    ),
    encoding="utf-8",
)
print(json.dumps({{
    "is_error": False,
    "terminal_reason": "completed",
    "subtype": "success",
    "session_id": f"scripted-{{count + 1}}",
    "num_turns": 1,
    "usage": {{"input_tokens": 100, "output_tokens": 20}},
    "result": "done",
}}))
""",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


def _resume(
    *,
    state_root: Path,
    fake: Path,
) -> int:
    return main(
        [
            "autonomous-resume",
            "--task-id",
            TASK_ID,
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake),
        ]
    )


def _trace(tmp_path: Path) -> list[dict[str, Any]]:
    trace = tmp_path / "trace.jsonl"
    if not trace.exists():
        return []
    return [
        json.loads(line)
        for line in trace.read_text(encoding="utf-8").splitlines()
    ]


def _plan_at_call(
    tmp_path: Path,
    call: int,
    stage_id: str,
) -> dict[str, Any]:
    plan = json.loads(
        (
            tmp_path / "captures" / f"plan-at-call-{call}.json"
        ).read_text(encoding="utf-8"),
    )
    return next(
        stage
        for stage in plan["stages"]
        if stage["stage_id"] == stage_id
    )


def _stage_from_disk(
    repository: Path,
    stage_id: str,
) -> AutonomousPlanStage:
    return next(
        stage
        for stage in load_autonomous_plan(
            repository,
            expected_task_id=TASK_ID,
        ).stages
        if stage.stage_id == stage_id
    )


# ──────────────────────────────────────────────────────────────────
# Predicate shapes
# ──────────────────────────────────────────────────────────────────


def test_predicate_names_the_unauthorized_continuation_shapes(
    tmp_path: Path,
) -> None:
    repository, _state_root, task_directory = _checkpoint(tmp_path)

    # The live-R2 shape: terminated attempt, recovery epoch live.
    state = load_autonomous_state(task_directory)
    assert state is not None
    assert uncommitted_development_continuation(
        state,
        repository,
        task_directory,
    )

    # A pending marker (crash between the reroute marker and the
    # commit) still awaits its commencement commit.
    marker_state = state.model_copy(deep=True)
    marker_state.stage_attempt_retry_pending = True
    assert uncommitted_development_continuation(
        marker_state,
        repository,
        task_directory,
    )

    # A live epoch with remaining recovery budget is equally
    # uncommitted — recovery just owns the continuation first.
    remaining = state.model_copy(deep=True)
    remaining.recovery_attempt_count = 1
    remaining.recovery_attempt_totals_by_stage = {"30": 1}
    assert uncommitted_development_continuation(
        remaining,
        repository,
        task_directory,
    )

    # The committed-attempt crash window: retired epoch, cleared
    # marker — attempt N+1 is already committed; replay must not
    # increment again.
    committed = state.model_copy(deep=True)
    committed.recovery_required = False
    committed.recovery_attempt_count = 0
    committed.recovery_attempted_stage = None
    committed.recovery_last_failure = None
    assert not uncommitted_development_continuation(
        committed,
        repository,
        task_directory,
    )

    # Crash replay of an in-flight committed attempt is not an
    # attempt N+1 commencement.
    interrupted = state.model_copy(deep=True)
    interrupted.last_stage_result = "interrupted"
    assert not uncommitted_development_continuation(
        interrupted,
        repository,
        task_directory,
    )

    # Same-stage retry results own their own commit seam.
    retry = state.model_copy(deep=True)
    retry.last_stage_result = "verification_failed"
    assert not uncommitted_development_continuation(
        retry,
        repository,
        task_directory,
    )

    # Legacy no-PLAN tasks keep the historical resume semantics.
    legacy = state.model_copy(deep=True)
    legacy.plan_required = False
    assert not uncommitted_development_continuation(
        legacy,
        repository,
        task_directory,
    )


# ──────────────────────────────────────────────────────────────────
# Test A (+ C): the real R2 sequence through the CLI resume entry
# ──────────────────────────────────────────────────────────────────


def test_resume_commits_rerouted_attempt_before_model_call(
    tmp_path: Path,
) -> None:
    """The exact real-R2 boundary, ONE autonomous-resume.

    stage-031 ``in_progress`` 1/3, recovery 2/2 exhausted over
    ``structured_finalizer_invalid``: the resumed Development
    continuation must observe authoritative PLAN attempts == 2 at call
    time, keep 2 after the call, and complete the Stage at durably 2/3
    — freshly loaded from disk after the lifecycle finished.
    """

    repository, state_root, task_directory = _checkpoint(tmp_path)

    fake = _scripted_claude(
        tmp_path,
        behaviors=["stage_complete"] * 4,
    )

    exit_code = _resume(state_root=state_root, fake=fake)

    assert exit_code == 0

    saved = load_autonomous_state(task_directory)
    assert saved is not None
    assert saved.status == "completed"
    assert saved.completed_plan_stages == 33

    trace = _trace(tmp_path)
    assert [record["kind"] for record in trace] == [
        "development",
        "development",
        "development",
        "completion_audit",
    ]

    # BEFORE the model call: the Development continuation already saw
    # the committed attempt 2/3 (never the stale 1/3).
    first_call = _plan_at_call(tmp_path, 1, "stage-031")
    assert first_call["attempts"] == 2
    assert first_call["status"] == "in_progress"

    # AFTER completion: stage-031 stays completed 2/3 while the next
    # stage starts its own attempt 1/3 — no rollback, no leak.
    second_call = _plan_at_call(tmp_path, 2, "stage-031")
    assert second_call["status"] == "completed"
    assert second_call["attempts"] == 2
    second_call_next = _plan_at_call(tmp_path, 2, "stage-032")
    assert second_call_next["status"] == "in_progress"
    assert second_call_next["attempts"] == 1

    # The authoritative PLAN freshly loaded from disk after lifecycle
    # completion carries the full durable verdict.
    stage_thirty_one = _stage_from_disk(repository, "stage-031")
    assert stage_thirty_one.status == "completed"
    assert stage_thirty_one.attempts == 2
    assert stage_thirty_one.max_attempts == 3
    assert stage_thirty_one.completed_stage_number == 31

    for stage_id in ("stage-032", "stage-033"):
        stage = _stage_from_disk(repository, stage_id)
        assert stage.status == "completed"
        assert stage.attempts == 1

    # The exhausted recovery epoch ended retired; the monotonic
    # per-stage history preserves the two spent finalizer attempts.
    assert saved.recovery_required is False
    assert saved.recovery_attempt_count == 0
    assert saved.recovery_attempted_stage is None
    assert saved.recovery_attempt_totals_by_stage == {"30": 2}
    assert saved.stage_attempt_retry_pending is False


# ──────────────────────────────────────────────────────────────────
# Test B: crash/reload after the durable commit, before the model call
# ──────────────────────────────────────────────────────────────────


def test_crash_after_attempt_commit_resumes_without_second_increment(
    tmp_path: Path,
) -> None:
    """The committed-attempt crash window replays the committed attempt.

    Durable state: the reroute retired the recovery epoch and the
    commencement seam committed attempt 2/3 (marker cleared) — then the
    process died before the model call. The resume continues THAT
    attempt: PLAN stays 2/3 through the call and completion, never 3.
    """

    repository, state_root, task_directory = _checkpoint(
        tmp_path,
        current_attempts=2,
        recovery="retired",
    )

    fake = _scripted_claude(
        tmp_path,
        behaviors=["stage_complete"] * 4,
    )

    exit_code = _resume(state_root=state_root, fake=fake)

    assert exit_code == 0

    first_call = _plan_at_call(tmp_path, 1, "stage-031")
    assert first_call["attempts"] == 2
    assert first_call["status"] == "in_progress"

    stage_thirty_one = _stage_from_disk(repository, "stage-031")
    assert stage_thirty_one.status == "completed"
    assert stage_thirty_one.attempts == 2


def test_crash_after_reroute_marker_commits_exactly_once(
    tmp_path: Path,
) -> None:
    """Crash between the reroute marker and its commit.

    Durable state: ``stage_attempt_retry_pending`` set, recovery epoch
    retired, PLAN still 1/3. The resume routes through the commencement
    seam exactly once: the Development call observes 2/3 and completion
    durably records 2/3 — never 3.
    """

    repository, state_root, task_directory = _checkpoint(
        tmp_path,
        current_attempts=1,
        marker=True,
        recovery="retired",
    )

    fake = _scripted_claude(
        tmp_path,
        behaviors=["stage_complete"] * 4,
    )

    exit_code = _resume(state_root=state_root, fake=fake)

    assert exit_code == 0

    first_call = _plan_at_call(tmp_path, 1, "stage-031")
    assert first_call["attempts"] == 2
    assert first_call["status"] == "in_progress"

    stage_thirty_one = _stage_from_disk(repository, "stage-031")
    assert stage_thirty_one.status == "completed"
    assert stage_thirty_one.attempts == 2


# ──────────────────────────────────────────────────────────────────
# Test D (+ E): failing rerouted attempt; finalizers never consume
# ──────────────────────────────────────────────────────────────────


def test_failed_rerouted_attempt_keeps_attempt_consumed(
    tmp_path: Path,
) -> None:
    """A failed rerouted Development attempt is durably spent.

    attempt 2/3 runs and hits max_turns; the fresh recovery chain of
    the new attempt finalizes acceptance-incomplete; the next
    commencement commits 3/3 which then completes the Stage. Every
    real Development invocation consumed exactly one attempt, the
    finalizer consumed none, and no operation rolled anything back.
    """

    repository, state_root, task_directory = _checkpoint(tmp_path)

    fake = _scripted_claude(
        tmp_path,
        behaviors=[
            "max_turns",
            "finalizer_acceptance_incomplete",
            "stage_complete",
            "stage_complete",
            "stage_complete",
            "stage_complete",
        ],
    )

    exit_code = _resume(state_root=state_root, fake=fake)

    assert exit_code == 0

    trace = _trace(tmp_path)
    assert [record["kind"] for record in trace] == [
        "development",
        "finalizer",
        "development",
        "development",
        "development",
        "completion_audit",
    ]

    # Attempt 2/3 was committed BEFORE the failing model call.
    first_call = _plan_at_call(tmp_path, 1, "stage-031")
    assert first_call["attempts"] == 2

    # The finalizer call consumed no Development attempt.
    finalizer_call = _plan_at_call(tmp_path, 2, "stage-031")
    assert finalizer_call["attempts"] == 2
    assert finalizer_call["status"] == "in_progress"

    # The third Development invocation observed its committed 3/3.
    third_call = _plan_at_call(tmp_path, 3, "stage-031")
    assert third_call["attempts"] == 3

    stage_thirty_one = _stage_from_disk(repository, "stage-031")
    assert stage_thirty_one.status == "completed"
    assert stage_thirty_one.attempts == 3
    assert stage_thirty_one.max_attempts == 3


def test_available_recovery_runs_first_without_consuming_attempt(
    tmp_path: Path,
) -> None:
    """A live recovery budget runs its finalizer before Development.

    Resuming a terminated attempt whose recovery chain still has one
    attempt available must run that finalizer FIRST (the reroute never
    skips eligible recovery) and without consuming a Development
    attempt. The finalizer's acceptance-incomplete verdict records the
    durable retry authorization; the NEXT resume's redevelopment then
    observes its committed 2/3 before the model call.
    """

    repository, state_root, task_directory = _checkpoint(
        tmp_path,
        last_stage_result="max_turns",
        recovery="remaining_live",
        seed_verification=True,
    )

    fake = _scripted_claude(
        tmp_path,
        behaviors=[
            "finalizer_acceptance_incomplete",
            "stage_complete",
            "stage_complete",
            "stage_complete",
            "stage_complete",
        ],
    )

    first_exit = _resume(state_root=state_root, fake=fake)

    # Recovery ran first and its verdict paused the task for the
    # operator (the recovery node's existing acceptance-incomplete
    # boundary); no Development invocation has happened yet.
    assert first_exit == 1

    trace = _trace(tmp_path)
    assert [record["kind"] for record in trace] == ["finalizer"]

    # The finalizer ran over the still-uncommitted 1/3 and consumed no
    # Development attempt.
    finalizer_call = _plan_at_call(tmp_path, 1, "stage-031")
    assert finalizer_call["attempts"] == 1
    assert finalizer_call["status"] == "in_progress"

    paused = load_autonomous_state(task_directory)
    assert paused is not None
    assert paused.status == "paused"
    assert (
        paused.last_stage_result
        == "finalizer_stage_acceptance_incomplete"
    )
    assert paused.stage_attempt_retry_pending is True
    assert _stage_from_disk(repository, "stage-031").attempts == 1

    # The next resume authorizes the redevelopment through the marker:
    # the Development call observes 2/3 and completes at durably 2/3.
    second_exit = _resume(state_root=state_root, fake=fake)

    assert second_exit == 0

    trace = _trace(tmp_path)
    assert [record["kind"] for record in trace] == [
        "finalizer",
        "development",
        "development",
        "development",
        "completion_audit",
    ]

    development_call = _plan_at_call(tmp_path, 2, "stage-031")
    assert development_call["attempts"] == 2
    assert development_call["status"] == "in_progress"

    stage_thirty_one = _stage_from_disk(repository, "stage-031")
    assert stage_thirty_one.status == "completed"
    assert stage_thirty_one.attempts == 2


# ──────────────────────────────────────────────────────────────────
# Crash replay of an in-flight committed attempt never increments
# ──────────────────────────────────────────────────────────────────


def test_interrupted_crash_replay_continues_committed_attempt(
    tmp_path: Path,
) -> None:
    """``interrupted`` is replay of the in-flight committed attempt.

    The attempt was already committed at its commencement; the resume
    continuation must complete the stage at the SAME count, with no
    new authorization and no increment.
    """

    repository, state_root, task_directory = _checkpoint(
        tmp_path,
        current_attempts=1,
        last_stage_result="interrupted",
        recovery="retired",
    )

    fake = _scripted_claude(
        tmp_path,
        behaviors=["stage_complete"] * 4,
    )

    exit_code = _resume(state_root=state_root, fake=fake)

    assert exit_code == 0

    first_call = _plan_at_call(tmp_path, 1, "stage-031")
    assert first_call["attempts"] == 1
    assert first_call["status"] == "in_progress"

    stage_thirty_one = _stage_from_disk(repository, "stage-031")
    assert stage_thirty_one.status == "completed"
    assert stage_thirty_one.attempts == 1


# ──────────────────────────────────────────────────────────────────
# Test G: the exhausted 3/3 boundary, including the crash window
# ──────────────────────────────────────────────────────────────────


def test_exhausted_budget_from_crash_window_escalates_without_attempt_four(
    tmp_path: Path,
) -> None:
    """3/3 committed + terminated attempt: no attempt 4, ever.

    Durable state: the reroute committed the final 3/3 attempt and the
    process died before the model call. The resume must never start an
    uncounted attempt 4: the existing HUMAN_REQUIRED(development_
    blocked) authority wins durably and the PLAN budget is untouched.
    """

    repository, state_root, task_directory = _checkpoint(
        tmp_path,
        current_attempts=3,
        recovery="retired",
        seed_verification=True,
    )

    fake = _scripted_claude(
        tmp_path,
        behaviors=["finalizer_acceptance_incomplete"],
    )

    exit_code = _resume(state_root=state_root, fake=fake)

    # HUMAN_REQUIRED uses its dedicated exit code (3).
    assert exit_code == 3

    saved = load_autonomous_state(task_directory)
    assert saved is not None
    assert saved.status == "human_required"
    assert saved.human_required_reason == "development_blocked"

    trace = _trace(tmp_path)
    assert [record["kind"] for record in trace] == ["finalizer"]
    assert all(
        record["kind"] != "development" for record in trace
    )

    stage_thirty_one = _stage_from_disk(repository, "stage-031")
    assert stage_thirty_one.attempts == 3
    assert stage_thirty_one.max_attempts == 3
    assert stage_thirty_one.status == "in_progress"
