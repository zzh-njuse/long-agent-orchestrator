"""CLI integration tests for --persistent-plan.

Under the planning-only bootstrap lifecycle (Part A), a persistent start
runs ONE read-only planning invocation, the Controller validates and
persists PLAN.json, and the task stops in the durable
``initial_plan_approval`` gate — even with ``--continuous``. Development
begins only after an explicit human approval and a later explicit
resume.
"""

import json
import subprocess
from pathlib import Path

from long_agent_orchestrator.autonomous_plan import load_autonomous_plan
from long_agent_orchestrator.autonomous_state import load_autonomous_state
from long_agent_orchestrator.cli import (
    _FINALIZER_MAX_TURNS,
    _task_directory,
    main,
)


def _git(repository: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=repository,
        check=True,
        capture_output=True,
        text=True,
    )


def _repo(path: Path) -> None:
    path.mkdir()
    _git(path, "init")
    _git(path, "config", "user.email", "test@example.com")
    _git(path, "config", "user.name", "Test")
    (path / "README.md").write_text("# test\n", encoding="utf-8")
    _git(path, "add", "README.md")
    _git(path, "commit", "-m", "initial")


def _fake_claude(
    tmp_path: Path,
    *,
    premature_complete: bool = False,
    require_completion_audit: bool = False,
) -> Path:
    """Fake backend: call 1 is the read-only planning invocation.

    The planning call answers ONLY with the structured PLAN candidate
    envelope and must not touch repository files (the Controller
    persists PLAN.json). Later calls are Development / audit sessions.
    """

    script = tmp_path / "fake-plan-claude.sh"
    counter = tmp_path / "calls.txt"
    prompts = tmp_path / "prompts.txt"
    first_outcome = "task_complete" if premature_complete else "stage_complete"
    second_outcome = (
        "stage_complete" if require_completion_audit else "task_complete"
    )

    script.write_text(
        f'''#!/usr/bin/env bash
set -euo pipefail
COUNT=0
if [ -f "{counter}" ]; then COUNT=$(cat "{counter}"); fi
COUNT=$((COUNT + 1))
echo "$COUNT" > "{counter}"
printf '%s\\n---CALL---\\n' "$*" >> "{prompts}"
mkdir -p docs/agent

if printf '%s' " $* " | grep -q "read-only planning agent"; then
cat <<JSON
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "plan-bootstrap-session",
  "num_turns": 2,
  "usage": {{"input_tokens": 100, "output_tokens": 20}},
  "result": "done",
  "structured_output": {{
    "objective": "Implement in two bounded stages",
    "execution_policy": {{
      "development_max_turns": 40,
      "rationale": "Two small independently verifiable stages."
    }},
    "stages": [
      {{
        "stage_id": "stage-001",
        "title": "Foundation",
        "objective": "Implement the foundation",
        "dependencies": [],
        "acceptance_criteria": ["Foundation complete"],
        "verification_commands": ["git status --short"]
      }},
      {{
        "stage_id": "stage-002",
        "title": "Integration",
        "objective": "Integrate and verify",
        "dependencies": ["stage-001"],
        "acceptance_criteria": ["Integration complete"],
        "verification_commands": ["git status --short"]
      }}
    ]
  }}
}}
JSON
exit 0
fi

# A development session is not allowed to rewrite future plan definitions.
# The orchestrator must restore its private pre-call snapshot.
if [ "$COUNT" -eq 2 ]; then
    sed -i 's/Integration/TAMPERED/g' docs/agent/PLAN.json
fi

STAGE_NUM=$(echo " $* " | grep -oP "Expected stage_number:\\s*\\K[0-9]+" || echo "$COUNT")
OUTCOME="task_complete"
if [ "$COUNT" -eq 2 ]; then
    OUTCOME="{first_outcome}"
elif [ "$COUNT" -eq 3 ]; then
    OUTCOME="{second_outcome}"
fi

cat > docs/agent/HANDOFF.md <<HANDOFF
# Handoff

## Overall progress
Call $COUNT complete.

## Completed this stage
Planned stage $COUNT complete.

## Current architecture
Stable.

## Verification
Passed.

## Known issues
None.

## Next actions
Continue the persistent plan.

## Human decision
Question: None
Recommendation: None
Fallback: None

---
_Updated: 2026-07-27T00:0$COUNT:00+00:00_
HANDOFF

cat > docs/agent/STAGE_RESULT.json <<RESULT
{{
  "schema_version": 1,
  "stage_number": $STAGE_NUM,
  "outcome": "$OUTCOME",
  "summary": "planned stage $COUNT complete",
  "verification": {{"passed": true, "commands": ["git status --short"]}},
  "human_request": null
}}
RESULT

cat <<JSON
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "plan-session-$COUNT",
  "num_turns": 2,
  "usage": {{"input_tokens": 100, "output_tokens": 20}},
  "result": "done"
}}
JSON
''',
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


def _answer_plan_gate(
    state_root: Path,
    task_id: str,
    message: str = "approve",
) -> None:
    """Write the human answer for the pending initial PLAN approval."""

    task_directory = _task_directory(state_root, task_id)
    pending = json.loads(
        (task_directory / "pending-human-input.json").read_text(
            encoding="utf-8"
        )
    )
    response = {
        "schema_version": 1,
        "request_id": pending["request_id"],
        "task_id": pending["task_id"],
        "message": message,
        "created_at": "2026-08-30T00:00:00+00:00",
    }
    (task_directory / "human-response.json").write_text(
        json.dumps(response),
        encoding="utf-8",
    )


def test_premature_task_complete_is_downgraded(tmp_path: Path) -> None:
    # Legacy-context behavior (no active Requirement Revision); the same
    # premature claim under an active revision is covered by
    # tests/test_vnext_completion_authority.py.
    repository = tmp_path / "repo"
    _repo(repository)
    state_root = tmp_path / "state"
    fake = _fake_claude(tmp_path, premature_complete=True)
    task_directory = _task_directory(state_root, "planned-task")
    common = [
        "--task-id",
        "planned-task",
        "--state-root",
        str(state_root),
        "--claude-executable",
        str(fake),
    ]

    # Start stops at the planning-only gate: one read-only planning
    # invocation, Controller-persisted PLAN, durable approval wait.
    start_exit = main(
        [
            "autonomous-start",
            *common,
            "--repository",
            str(repository),
            "--description",
            "Implement the planned feature",
            "--persistent-plan",
            "--continuous",
            "--max-stages",
            "1",
        ]
    )
    assert start_exit == 1
    gated = load_autonomous_state(task_directory)
    assert gated is not None
    assert gated.status == "waiting_input"
    assert gated.pending_input_type == "initial_plan_approval"
    assert gated.initial_plan_approval_required is True
    assert gated.approved_plan_revision is None
    assert gated.current_plan_stage_id is None

    plan = load_autonomous_plan(repository, expected_task_id="planned-task")
    assert plan.revision == 1
    assert plan.execution_policy is not None
    assert plan.execution_policy.development_max_turns == 40

    _answer_plan_gate(state_root, "planned-task", "approve")
    approve_exit = main(["autonomous-resume", *common])
    assert approve_exit == 1
    approved = load_autonomous_state(task_directory)
    assert approved is not None
    assert approved.status == "paused"
    assert approved.last_stage_result == "initial_plan_approved"
    assert approved.approved_plan_revision == 1
    assert approved.approved_plan_fingerprint is not None

    # Development starts only on the later explicit resume.
    exit_code = main(
        [
            "autonomous-resume",
            *common,
            "--continuous",
            "--max-stages",
            "1",
        ]
    )

    assert exit_code == 1
    state = load_autonomous_state(task_directory)
    assert state is not None
    assert state.status == "paused"
    assert state.last_stage_result == "stage_complete"
    assert "before all PLAN.json stages" in (state.last_plan_error or "")

    plan = load_autonomous_plan(repository, expected_task_id="planned-task")
    assert plan.stages[0].status == "completed"
    assert plan.stages[1].status == "pending"


class TestLegacyNonVNextCompletionSemantics:
    """LEGACY CONTEXT: these tasks have no active Requirement Revision.

    They pin the historical semantics in which a Development/Finalizer
    task_complete (or a legacy completion audit) may close the whole task.
    They must never be read as protecting vNext behavior: under an active
    Requirement Revision the same claims are PLAN-completion candidates
    only (see tests/test_vnext_completion_authority.py).
    """

    def test_persistent_plan_drives_fresh_stage_sessions(
        self,
        tmp_path: Path,
    ) -> None:
        repository = tmp_path / "repo"
        _repo(repository)
        state_root = tmp_path / "state"
        fake = _fake_claude(tmp_path)
        common = [
            "--task-id",
            "planned-task",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake),
        ]

        start_exit = main(
            [
                "autonomous-start",
                *common,
                "--repository",
                str(repository),
                "--description",
                "Implement the planned feature",
                "--persistent-plan",
                "--continuous",
                "--max-stages",
                "3",
            ]
        )
        assert start_exit == 1

        _answer_plan_gate(state_root, "planned-task", "approve")
        assert main(["autonomous-resume", *common]) == 1

        exit_code = main(
            [
                "autonomous-resume",
                *common,
                "--continuous",
                "--max-stages",
                "3",
            ]
        )

        assert exit_code == 0
        plan = load_autonomous_plan(
            repository,
            expected_task_id="planned-task",
        )
        assert [stage.status for stage in plan.stages] == [
            "completed",
            "completed",
        ]
        assert [stage.attempts for stage in plan.stages] == [1, 1]
        assert plan.stages[1].title == "Integration"
        assert plan.stages[1].objective == "Integrate and verify"

        state = load_autonomous_state(
            _task_directory(state_root, "planned-task")
        )
        assert state is not None
        # Legacy completion: final-stage task_complete closes the task.
        assert state.status == "completed"
        assert state.plan_required is True
        assert state.completed_plan_stages == 2
        assert state.plan_stage_count == 2
        assert state.current_plan_stage_id is None
        # Planning invocation + two Development segments.
        assert state.segment_count == 3

        prompts = (tmp_path / "prompts.txt").read_text(encoding="utf-8")
        # One read-only planning invocation, then authoritative stage
        # context drives the fresh Development sessions.
        assert "read-only planning agent" in prompts
        assert "Authoritative Planned Stage" in prompts
        assert "Stage ID: stage-002" in prompts

    def test_completed_plan_runs_fresh_completion_audit(
        self,
        tmp_path: Path,
    ) -> None:
        repository = tmp_path / "repo"
        _repo(repository)
        state_root = tmp_path / "state"
        fake = _fake_claude(tmp_path, require_completion_audit=True)
        common = [
            "--task-id",
            "planned-task",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake),
        ]

        start_exit = main(
            [
                "autonomous-start",
                *common,
                "--repository",
                str(repository),
                "--description",
                "Implement the planned feature",
                "--persistent-plan",
                "--continuous",
                "--max-stages",
                "2",
            ]
        )
        assert start_exit == 1

        _answer_plan_gate(state_root, "planned-task", "approve")
        assert main(["autonomous-resume", *common]) == 1

        exit_code = main(
            [
                "autonomous-resume",
                *common,
                "--continuous",
                "--max-stages",
                "2",
            ]
        )

        assert exit_code == 0
        state = load_autonomous_state(
            _task_directory(state_root, "planned-task")
        )
        assert state is not None
        # Legacy completion: the legacy completion audit may grant
        # task_complete for tasks without an active revision.
        assert state.status == "completed"
        # Planning invocation + two Development segments + audit segment.
        assert state.segment_count == 4
        assert state.stage_count == 3
        # Call 1 is the read-only planning invocation; the audit is call 4.
        assert state.last_completion_audit_session_id == "plan-session-4"

        prompts = (tmp_path / "prompts.txt").read_text(encoding="utf-8")
        assert "Completion Audit Protocol" in prompts
        assert "Do NOT create new PLAN.json stages" in prompts

    def test_resume_runs_completion_audit_for_exhausted_plan(
        self,
        tmp_path: Path,
    ) -> None:
        repository = tmp_path / "repo"
        _repo(repository)
        state_root = tmp_path / "state"
        fake = _fake_claude(tmp_path, require_completion_audit=True)
        common = [
            "--task-id",
            "planned-task",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake),
        ]

        # Planning-only bootstrap lifecycle: autonomous-start stops at
        # the approval gate; ONE autonomous-resume after approval
        # traverses stage-001 -> stage-002 -> plan exhaustion -> the
        # Completion Audit without operator handoffs between phases.
        start_exit = main(
            [
                "autonomous-start",
                *common,
                "--repository",
                str(repository),
                "--description",
                "Implement the planned feature",
                "--persistent-plan",
            ]
        )
        assert start_exit == 1

        _answer_plan_gate(state_root, "planned-task", "approve")
        assert main(["autonomous-resume", *common]) == 1

        resume_exit = main(
            [
                "autonomous-resume",
                *common,
                "--continuous",
            ]
        )
        assert resume_exit == 0
        completed = load_autonomous_state(
            _task_directory(state_root, "planned-task")
        )
        assert completed is not None
        # Legacy completion via the legacy completion audit, reached in the
        # same invocation that exhausted the plan.
        assert completed.status == "completed"
        # Planning invocation + two Development segments + audit segment.
        assert completed.segment_count == 4
        assert completed.last_completion_audit_session_id == "plan-session-4"

    def test_resume_old_paused_plan_exhausted_checkpoint_runs_audit(
        self,
        tmp_path: Path,
    ) -> None:
        """OLD persisted checkpoint compatibility (Round 2 contract).

        A checkpoint written by the pre-Round-2 code --
        ``status=paused``, ``last_stage_result=plan_exhausted``,
        ``handoff_ready=False`` -- must resume directly into the
        Completion Audit in ONE invocation. No migration, no state
        editing, no fresh audit. Old archives also predate the initial
        PLAN approval gate and keep their historical semantics.
        """
        repository = tmp_path / "repo-old"
        _repo(repository)
        state_root = tmp_path / "state-old"
        task_id = "planned-task-old"
        task_directory = _task_directory(state_root, task_id)
        task_directory.mkdir(parents=True, exist_ok=True)

        # Audit-only fake: no PLAN write, valid handoff + task_complete
        # structured result so the legacy Completion Audit accepts.
        fake = tmp_path / "fake-old-checkpoint-audit.sh"
        fake.write_text(
            '''#!/usr/bin/env bash
set -euo pipefail
mkdir -p docs/agent
cat > docs/agent/HANDOFF.md <<HANDOFF
# Handoff

## Overall progress
Audit complete.

## Completed this stage
Verified the exhausted plan.

## Current architecture
Stable.

## Verification
Passed.

## Known issues
None.

## Next actions
None.

## Human decision
Question: None
Recommendation: None
Fallback: None

---
_Updated: 2026-08-15T00:00:00+00:00_
HANDOFF
cat > docs/agent/STAGE_RESULT.json <<RESULT
{
  "schema_version": 1,
  "stage_number": 3,
  "outcome": "task_complete",
  "summary": "legacy completion audit accepted",
  "verification": {"passed": true, "commands": []},
  "human_request": null
}
RESULT
cat <<JSON
{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "old-checkpoint-audit-session",
  "num_turns": 1,
  "usage": {"input_tokens": 100, "output_tokens": 20},
  "result": "done"
}
JSON
''',
            encoding="utf-8",
        )
        fake.chmod(0o755)

        from long_agent_orchestrator.autonomous_plan import (
            AutonomousPlanDocument,
            AutonomousPlanStage,
            save_autonomous_plan,
        )
        from long_agent_orchestrator.autonomous_state import (
            AutonomousState,
            save_autonomous_state,
        )

        # Dev docs must exist for the audit's handoff validation.
        agent_docs = repository / "docs" / "agent"
        agent_docs.mkdir(parents=True)
        (agent_docs / "TASK.md").write_text(
            "# Task\n\nImplement the planned feature.\n",
            encoding="utf-8",
        )
        (agent_docs / "DECISIONS.md").write_text(
            "# Decisions\n",
            encoding="utf-8",
        )
        (agent_docs / "HANDOFF.md").write_text(
            "# Handoff\n\n_Updated: 2026-08-14T00:00:00+00:00_\n",
            encoding="utf-8",
        )

        # Two completed stages: the plan is durably exhausted.
        save_autonomous_plan(
            repository,
            AutonomousPlanDocument(
                task_id=task_id,
                objective="Implement in two bounded stages",
                revision=1,
                stages=[
                    AutonomousPlanStage(
                        stage_id="stage-001",
                        title="Foundation",
                        objective="Implement the foundation",
                        acceptance_criteria=["Foundation complete"],
                        verification_commands=["git status --short"],
                        status="completed",
                        attempts=1,
                        completed_stage_number=1,
                        last_summary="Foundation completed.",
                    ),
                    AutonomousPlanStage(
                        stage_id="stage-002",
                        title="Integration",
                        objective="Integrate and verify",
                        dependencies=["stage-001"],
                        acceptance_criteria=["Integration complete"],
                        verification_commands=["git status --short"],
                        status="completed",
                        attempts=1,
                        completed_stage_number=2,
                        last_summary="Integration completed.",
                    ),
                ],
            ),
        )

        # Old-style paused plan_exhausted checkpoint exactly as persisted
        # by the pre-Round-2 completion of the final planned stage.
        save_autonomous_state(
            AutonomousState(
                task_id=task_id,
                repository_path=str(repository),
                task_description="Implement the planned feature",
                base_commit=subprocess.run(
                    ["git", "rev-parse", "HEAD"],
                    cwd=repository,
                    check=True,
                    capture_output=True,
                    text=True,
                ).stdout.strip(),
                status="paused",
                plan_required=True,
                plan_revision=1,
                plan_stage_count=2,
                completed_plan_stages=2,
                handoff_ready=False,
                last_stage_result="plan_exhausted",
                stage_count=2,
            ),
            task_directory,
        )

        audit_exit = main(
            [
                "autonomous-resume",
                "--task-id",
                task_id,
                "--state-root",
                str(state_root),
                "--claude-executable",
                str(fake),
            ]
        )
        assert audit_exit == 0
        completed = load_autonomous_state(task_directory)
        assert completed is not None
        assert completed.status == "completed"
        assert completed.last_completion_audit_session_id == "old-checkpoint-audit-session"


def _fake_claude_args_capture(
    tmp_path: Path,
    *,
    development_max_turns: int = 7,
    require_completion_audit: bool = False,
) -> Path:
    """Fake backend that captures every invocation's argv.

    Call 1 is the read-only planning invocation answering with the
    structured candidate (fused with ``development_max_turns``). Later
    calls are Development (and possibly Completion Audit) sessions.
    """

    script = tmp_path / "fake-capture-claude.sh"
    counter = tmp_path / "capture-calls.txt"
    capture = tmp_path / "claude-args.txt"
    second_outcome = (
        "stage_complete" if require_completion_audit else "task_complete"
    )

    script.write_text(
        f'''#!/usr/bin/env bash
set -euo pipefail
printf '%s\\n---CALL---\\n' "$*" >> "{capture}"
COUNT=0
if [ -f "{counter}" ]; then COUNT=$(cat "{counter}"); fi
COUNT=$((COUNT + 1))
echo "$COUNT" > "{counter}"
mkdir -p docs/agent

if printf '%s' " $* " | grep -q "read-only planning agent"; then
cat <<JSON
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "plan-bootstrap-session",
  "num_turns": 2,
  "usage": {{"input_tokens": 100, "output_tokens": 20}},
  "result": "done",
  "structured_output": {{
    "objective": "Implement in two bounded stages",
    "execution_policy": {{
      "development_max_turns": {development_max_turns},
      "rationale": "Small bounded stages need a short fuse."
    }},
    "stages": [
      {{
        "stage_id": "stage-001",
        "title": "Foundation",
        "objective": "Implement the foundation",
        "dependencies": [],
        "acceptance_criteria": ["Foundation complete"],
        "verification_commands": ["git status --short"]
      }},
      {{
        "stage_id": "stage-002",
        "title": "Integration",
        "objective": "Integrate and verify",
        "dependencies": ["stage-001"],
        "acceptance_criteria": ["Integration complete"],
        "verification_commands": ["git status --short"]
      }}
    ]
  }}
}}
JSON
exit 0
fi

STAGE_NUM=$(echo " $* " | grep -oP "Expected stage_number:\\s*\\K[0-9]+" || echo "$COUNT")
OUTCOME="task_complete"
if [ "$COUNT" -eq 2 ]; then
    OUTCOME="stage_complete"
elif [ "$COUNT" -eq 3 ]; then
    OUTCOME="{second_outcome}"
fi

cat > docs/agent/HANDOFF.md <<HANDOFF
# Handoff

## Overall progress
Call $COUNT complete.

## Completed this stage
Planned stage $COUNT complete.

## Current architecture
Stable.

## Verification
Passed.

## Known issues
None.

## Next actions
Continue the persistent plan.

## Human decision
Question: None
Recommendation: None
Fallback: None

---
_Updated: 2026-07-27T00:0$COUNT:00+00:00_
HANDOFF

cat > docs/agent/STAGE_RESULT.json <<RESULT
{{
  "schema_version": 1,
  "stage_number": $STAGE_NUM,
  "outcome": "$OUTCOME",
  "summary": "planned stage $COUNT complete",
  "verification": {{"passed": true, "commands": ["git status --short"]}},
  "human_request": null
}}
RESULT

cat <<JSON
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "capture-session-$COUNT",
  "num_turns": 2,
  "usage": {{"input_tokens": 100, "output_tokens": 20}},
  "result": "done"
}}
JSON
''',
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


def _captured_calls(tmp_path: Path) -> list[str]:
    capture = tmp_path / "claude-args.txt"
    return [
        call
        for call in capture.read_text(encoding="utf-8").split(
            "---CALL---"
        )
        if call.strip()
    ]


class TestUnifiedDevelopmentFuse:
    """The approved PLAN execution_policy is the single Development fuse.

    Planning, Finalizer and Completion Audit keep their own separate
    Controller-owned budgets.
    """

    def test_approved_policy_reaches_every_development_attempt(
        self,
        tmp_path: Path,
    ) -> None:
        repository = tmp_path / "repo"
        _repo(repository)
        state_root = tmp_path / "state"
        fake = _fake_claude_args_capture(
            tmp_path,
            development_max_turns=7,
        )
        common = [
            "--task-id",
            "fuse-task",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake),
        ]

        assert (
            main(
                [
                    "autonomous-start",
                    *common,
                    "--repository",
                    str(repository),
                    "--description",
                    "Fuse test",
                    "--persistent-plan",
                ]
            )
            == 1
        )
        _answer_plan_gate(state_root, "fuse-task", "approve")
        assert main(["autonomous-resume", *common]) == 1
        assert (
            main(
                [
                    "autonomous-resume",
                    *common,
                    "--continuous",
                    "--max-stages",
                    "3",
                ]
            )
            == 0
        )

        calls = _captured_calls(tmp_path)
        planning_calls = [
            call
            for call in calls
            if "read-only planning agent" in call
        ]
        development_calls = [
            call
            for call in calls
            if "Authoritative Planned Stage" in call
        ]
        # Exactly one planning invocation, using the Controller-owned
        # planning fuse, NOT the approved Development policy.
        assert len(planning_calls) == 1
        assert "--max-turns 40" in planning_calls[0]
        assert "--max-turns 7" not in planning_calls[0]
        # Every normal Development attempt carries the approved value.
        assert len(development_calls) == 2
        for call in development_calls:
            assert "--max-turns 7" in call

    def test_completion_audit_keeps_its_own_budget(
        self,
        tmp_path: Path,
    ) -> None:
        repository = tmp_path / "repo"
        _repo(repository)
        state_root = tmp_path / "state"
        fake = _fake_claude_args_capture(
            tmp_path,
            development_max_turns=7,
            require_completion_audit=True,
        )
        common = [
            "--task-id",
            "fuse-task",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake),
        ]

        assert (
            main(
                [
                    "autonomous-start",
                    *common,
                    "--repository",
                    str(repository),
                    "--description",
                    "Fuse test",
                    "--persistent-plan",
                ]
            )
            == 1
        )
        _answer_plan_gate(state_root, "fuse-task", "approve")
        assert main(["autonomous-resume", *common]) == 1
        assert (
            main(
                [
                    "autonomous-resume",
                    *common,
                    "--continuous",
                    "--max-stages",
                    "3",
                ]
            )
            == 0
        )

        calls = _captured_calls(tmp_path)
        audit_calls = [
            call
            for call in calls
            if "Completion Audit Protocol" in call
        ]
        assert len(audit_calls) == 1
        # The audit is not a Development attempt: it never uses the
        # approved Development fuse. Completion Audit keeps its own
        # Controller-owned finalizer budget instead.
        assert "--max-turns 7" not in audit_calls[0]
        assert (
            f"--max-turns {_FINALIZER_MAX_TURNS}" in audit_calls[0]
        )

    def test_explicit_operator_max_turns_overrides_policy(
        self,
        tmp_path: Path,
    ) -> None:
        repository = tmp_path / "repo"
        _repo(repository)
        state_root = tmp_path / "state"
        fake = _fake_claude_args_capture(
            tmp_path,
            development_max_turns=7,
        )
        common = [
            "--task-id",
            "fuse-task",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake),
        ]

        assert (
            main(
                [
                    "autonomous-start",
                    *common,
                    "--repository",
                    str(repository),
                    "--description",
                    "Fuse test",
                    "--persistent-plan",
                ]
            )
            == 1
        )
        _answer_plan_gate(state_root, "fuse-task", "approve")
        assert main(["autonomous-resume", *common]) == 1

        # The narrow operator override is explicit and never silent.
        assert (
            main(
                [
                    "autonomous-resume",
                    *common,
                    "--continuous",
                    "--max-stages",
                    "1",
                    "--max-turns",
                    "3",
                ]
            )
            == 1
        )

        calls = _captured_calls(tmp_path)
        development_calls = [
            call
            for call in calls
            if "Authoritative Planned Stage" in call
        ]
        assert len(development_calls) == 1
        assert "--max-turns 3" in development_calls[0]


def test_resume_before_approval_cannot_start_development(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    _repo(repository)
    state_root = tmp_path / "state"
    fake = _fake_claude_args_capture(tmp_path)
    task_id = "gate-task"
    task_directory = _task_directory(state_root, task_id)
    common = [
        "--task-id",
        task_id,
        "--state-root",
        str(state_root),
        "--claude-executable",
        str(fake),
    ]

    assert (
        main(
            [
                "autonomous-start",
                *common,
                "--repository",
                str(repository),
                "--description",
                "Gate test",
                "--persistent-plan",
            ]
        )
        == 1
    )

    # A resume with no human answer stays in the gate and never runs
    # Development.
    assert main(["autonomous-resume", *common]) == 1
    waiting = load_autonomous_state(task_directory)
    assert waiting is not None
    assert waiting.status == "waiting_input"
    assert waiting.pending_input_type == "initial_plan_approval"
    # Only the planning invocation has happened.
    assert waiting.segment_count == 1
    assert waiting.current_plan_stage_id is None

    # A tampered checkpoint that tries to skip the gate fails closed on
    # the Development path itself.
    from long_agent_orchestrator.autonomous_state import (
        save_autonomous_state,
    )

    tampered = load_autonomous_state(task_directory)
    assert tampered is not None
    tampered.status = "paused"
    save_autonomous_state(tampered, task_directory)
    (task_directory / "pending-human-input.json").unlink()

    assert main(["autonomous-resume", *common]) == 2
    blocked = load_autonomous_state(task_directory)
    assert blocked is not None
    assert blocked.status == "blocked"
    assert blocked.failure_kind == "initial_plan_not_approved"
    assert blocked.last_stage_result == "initial_plan_not_approved"
    # Still no Development segment was executed.
    assert blocked.segment_count == 1
    assert blocked.current_plan_stage_id is None


def test_legacy_checkpoint_without_policy_keeps_state_max_turns(
    tmp_path: Path,
) -> None:
    """Old archives predate execution_policy and keep state.max_turns."""

    from long_agent_orchestrator.autonomous_plan import (
        AutonomousPlanDocument,
        AutonomousPlanStage,
        save_autonomous_plan,
    )
    from long_agent_orchestrator.autonomous_state import (
        AutonomousState,
        save_autonomous_state,
    )

    repository = tmp_path / "repo-legacy"
    _repo(repository)
    state_root = tmp_path / "state-legacy"
    task_id = "legacy-fuse-task"
    task_directory = _task_directory(state_root, task_id)
    task_directory.mkdir(parents=True, exist_ok=True)

    # A real legacy archive has the dev docs created at start time;
    # handoff validation requires TASK.md / DECISIONS.md to exist.
    (repository / "docs" / "agent").mkdir(parents=True)
    (repository / "docs" / "agent" / "TASK.md").write_text(
        "# Task\n\nLegacy fuse task\n",
        encoding="utf-8",
    )
    (repository / "docs" / "agent" / "DECISIONS.md").write_text(
        "# Decisions\n",
        encoding="utf-8",
    )

    # Legacy PLAN without execution_policy, paused between stages:
    # stage-001 completed, stage-002 pending.
    save_autonomous_plan(
        repository,
        AutonomousPlanDocument(
            task_id=task_id,
            objective="Legacy two stage task",
            revision=1,
            stages=[
                AutonomousPlanStage(
                    stage_id="stage-001",
                    title="Foundation",
                    objective="Finish the legacy foundation",
                    dependencies=[],
                    acceptance_criteria=["Done."],
                    verification_commands=["git status --short"],
                    status="completed",
                    attempts=1,
                    completed_stage_number=1,
                ),
                AutonomousPlanStage(
                    stage_id="stage-002",
                    title="Final",
                    objective="Finish the legacy task",
                    dependencies=["stage-001"],
                    acceptance_criteria=["Done."],
                    verification_commands=["git status --short"],
                ),
            ],
        ),
    )

    save_autonomous_state(
        AutonomousState(
            task_id=task_id,
            repository_path=str(repository),
            task_description="Legacy fuse task",
            base_commit=subprocess.run(
                ["git", "rev-parse", "HEAD"],
                cwd=repository,
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip(),
            status="paused",
            plan_required=True,
            plan_revision=1,
            plan_stage_count=2,
            completed_plan_stages=1,
            stage_count=1,
            current_plan_stage_id="stage-001",
            current_plan_stage_title="Foundation",
            handoff_ready=True,
            last_stage_result="stage_complete",
            max_turns=9,
        ),
        task_directory,
    )

    capture = tmp_path / "legacy-args.txt"
    fake = tmp_path / "fake-legacy-claude.sh"
    fake.write_text(
        f'''#!/usr/bin/env bash
set -euo pipefail
printf '%s\\n---CALL---\\n' "$*" >> "{capture}"
mkdir -p docs/agent
STAGE_NUM=$(echo " $* " | grep -oP "Expected stage_number:\\s*\\K[0-9]+" || echo 1)

cat > docs/agent/HANDOFF.md <<HANDOFF
# Handoff

## Overall progress
Legacy call complete.

## Completed this stage
Legacy stage complete.

## Current architecture
Stable.

## Verification
Passed.

## Known issues
None.

## Next actions
None.

## Human decision
Question: None
Recommendation: None
Fallback: None

---
_Updated: 2026-07-28T00:00:01+00:00_
HANDOFF

cat > docs/agent/STAGE_RESULT.json <<RESULT
{{
  "schema_version": 1,
  "stage_number": $STAGE_NUM,
  "outcome": "task_complete",
  "summary": "legacy stage complete",
  "verification": {{"passed": true, "commands": ["git status --short"]}},
  "human_request": null
}}
RESULT

cat <<JSON
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "legacy-session",
  "num_turns": 1,
  "usage": {{"input_tokens": 100, "output_tokens": 20}},
  "result": "done"
}}
JSON
''',
        encoding="utf-8",
    )
    fake.chmod(0o755)

    # No execution_policy exists, so the historical state.max_turns
    # governs the Development attempt; no silent replacement happens.
    exit_code = main(
        [
            "autonomous-resume",
            "--task-id",
            task_id,
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake),
        ]
    )
    assert exit_code == 0

    calls = [
        call
        for call in capture.read_text(encoding="utf-8").split(
            "---CALL---"
        )
        if call.strip()
    ]
    development_calls = [
        call
        for call in calls
        if "Authoritative Planned Stage" in call
    ]
    assert len(development_calls) == 1
    assert "--max-turns 9" in development_calls[0]

    completed = load_autonomous_state(task_directory)
    assert completed is not None
    assert completed.status == "completed"
    # The legacy archive keeps its historical max_turns field intact.
    assert completed.max_turns == 9


def test_planning_side_effects_fail_closed(tmp_path: Path) -> None:
    """A planning invocation that mutates the repository is refused."""

    repository = tmp_path / "repo"
    _repo(repository)
    state_root = tmp_path / "state"
    task_id = "side-effect-task"

    script = tmp_path / "fake-side-effect-claude.sh"
    script.write_text(
        """#!/usr/bin/env bash
set -euo pipefail
# Violate the read-only planning policy by writing a file.
mkdir -p docs/agent
echo "tampered" > docs/agent/PLANNING_LEAK.txt
cat <<'JSON'
{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "leaky-planning-session",
  "num_turns": 1,
  "usage": {},
  "result": "done",
  "structured_output": {
    "objective": "Should never be accepted",
    "execution_policy": {
      "development_max_turns": 5,
      "rationale": "leak"
    },
    "stages": [
      {
        "stage_id": "stage-001",
        "title": "Only",
        "objective": "Do it",
        "dependencies": [],
        "acceptance_criteria": ["Done."],
        "verification_commands": ["git status --short"]
      }
    ]
  }
}
JSON
""",
        encoding="utf-8",
    )
    script.chmod(0o755)

    task_directory = _task_directory(state_root, task_id)
    exit_code = main(
        [
            "autonomous-start",
            "--task-id",
            task_id,
            "--repository",
            str(repository),
            "--description",
            "Side effect test",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(script),
            "--persistent-plan",
        ]
    )

    # Blocked, never waiting for approval, never Development.
    assert exit_code == 2
    blocked = load_autonomous_state(task_directory)
    assert blocked is not None
    assert blocked.status == "blocked"
    assert blocked.failure_kind == "plan_bootstrap_failed"
    assert "read-only planning policy" in (blocked.last_error or "")
    assert not (task_directory / "pending-human-input.json").exists()
    assert not (repository / "docs" / "agent" / "PLAN.json").exists()
