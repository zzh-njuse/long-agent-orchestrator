"""CLI integration tests for --persistent-plan."""

import subprocess
from pathlib import Path

from long_agent_orchestrator.autonomous_plan import load_autonomous_plan
from long_agent_orchestrator.autonomous_state import load_autonomous_state
from long_agent_orchestrator.cli import _task_directory, main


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
printf '%s\n---CALL---\n' "$*" >> "{prompts}"
mkdir -p docs/agent

if [ "$COUNT" -eq 1 ]; then
cat > docs/agent/PLAN.json <<'PLAN'
{{
  "schema_version": 1,
  "task_id": "planned-task",
  "objective": "Implement in two bounded stages",
  "revision": 1,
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
PLAN
fi

# A development session is not allowed to rewrite future plan definitions.
# The orchestrator must restore its private pre-call snapshot.
if [ "$COUNT" -eq 2 ]; then
    sed -i 's/Integration/TAMPERED/g' docs/agent/PLAN.json
fi

STAGE_NUM=$(echo " $* " | grep -oP "Expected stage_number:\\s*\\K[0-9]+" || echo "$COUNT")
OUTCOME="task_complete"
if [ "$COUNT" -eq 1 ]; then
    OUTCOME="{first_outcome}"
elif [ "$COUNT" -eq 2 ]; then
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


def test_premature_task_complete_is_downgraded(tmp_path: Path) -> None:
    # Legacy-context behavior (no active Requirement Revision); the same
    # premature claim under an active revision is covered by
    # tests/test_vnext_completion_authority.py.
    repository = tmp_path / "repo"
    _repo(repository)
    state_root = tmp_path / "state"
    fake = _fake_claude(tmp_path, premature_complete=True)

    exit_code = main(
        [
            "autonomous-start",
            "--task-id",
            "planned-task",
            "--repository",
            str(repository),
            "--description",
            "Implement the planned feature",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake),
            "--persistent-plan",
            "--continuous",
            "--max-stages",
            "1",
        ]
    )

    assert exit_code == 1
    state = load_autonomous_state(_task_directory(state_root, "planned-task"))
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

        exit_code = main(
            [
                "autonomous-start",
                "--task-id",
                "planned-task",
                "--repository",
                str(repository),
                "--description",
                "Implement the planned feature",
                "--state-root",
                str(state_root),
                "--claude-executable",
                str(fake),
                "--persistent-plan",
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
        assert state.segment_count == 2

        prompts = (tmp_path / "prompts.txt").read_text(encoding="utf-8")
        assert "Persistent Autonomous Plan (REQUIRED)" in prompts
        assert "Stage ID: stage-002" in prompts

    def test_completed_plan_runs_fresh_completion_audit(
        self,
        tmp_path: Path,
    ) -> None:
        repository = tmp_path / "repo"
        _repo(repository)
        state_root = tmp_path / "state"
        fake = _fake_claude(tmp_path, require_completion_audit=True)

        exit_code = main(
            [
                "autonomous-start",
                "--task-id",
                "planned-task",
                "--repository",
                str(repository),
                "--description",
                "Implement the planned feature",
                "--state-root",
                str(state_root),
                "--claude-executable",
                str(fake),
                "--persistent-plan",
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
        assert state.segment_count == 3
        assert state.stage_count == 3
        assert state.last_completion_audit_session_id == "plan-session-3"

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

        # Round 2 lifecycle contract: ONE autonomous-start invocation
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
        assert start_exit == 0
        completed = load_autonomous_state(
            _task_directory(state_root, "planned-task")
        )
        assert completed is not None
        # Legacy completion via the legacy completion audit, reached in the
        # same invocation that exhausted the plan.
        assert completed.status == "completed"
        assert completed.segment_count == 3
        assert completed.last_completion_audit_session_id == "plan-session-3"

    def test_resume_old_paused_plan_exhausted_checkpoint_runs_audit(
        self,
        tmp_path: Path,
    ) -> None:
        """OLD persisted checkpoint compatibility (Round 2 contract).

        A checkpoint written by the pre-Round-2 code --
        ``status=paused``, ``last_stage_result=plan_exhausted``,
        ``handoff_ready=False`` -- must resume directly into the
        Completion Audit in ONE invocation. No migration, no state
        editing, no fresh audit.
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
