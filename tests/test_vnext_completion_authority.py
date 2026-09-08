"""Cross-module regression tests for the vNext completion authority invariant.

Invariant under test:

    PLAN_COMPLETE != TASK_COMPLETE

For an active vNext Requirement Revision, Development / Stage Finalizer /
STAGE_RESULT.json / model claims must never grant TASK_COMPLETE. The only
legal completion chain is:

    PLAN_COMPLETE
    -> Task Audit
    -> Requirement State
    -> Verified Gate
    -> Controller Completion Authority
    -> TASK_COMPLETE

Legacy tasks (no active Requirement Revision) keep the historical
task_complete semantics; those cases live in explicitly legacy contexts.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

import long_agent_orchestrator.cli as cli
from long_agent_orchestrator.audit_runtime import (
    VNextCompletionBarrierError,
    bootstrap_audit_runtime,
    load_audit_context,
    vnext_completion_barrier_active,
)
from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    load_autonomous_plan,
    save_autonomous_plan,
    save_plan_runtime_snapshot,
)
from long_agent_orchestrator.autonomous_runtime import (
    AutonomousInvocationContext,
)
from long_agent_orchestrator.autonomous_stage_execution import (
    StageExecutionService,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
)
from long_agent_orchestrator.cli import _task_directory, main
from long_agent_orchestrator.handoff_docs import (
    save_stage_snapshot,
    take_dev_docs_snapshot,
)
from long_agent_orchestrator.requirement_bootstrap import (
    bootstrap_authoritative_requirement_revision,
)
from long_agent_orchestrator.requirement_revision import (
    load_frozen_requirement_sources,
    parse_frozen_requirement_revision,
    requirement_revision_path,
)
from long_agent_orchestrator.requirement_state import (
    load_requirement_state,
    save_requirement_state,
    set_automated_status,
)
from long_agent_orchestrator.stage_result import load_stage_result
from long_agent_orchestrator.task_audit_runtime_decision import (
    decide_task_audit_runtime,
)
from long_agent_orchestrator.task_completion_authority import (
    TaskCompletionAuthorityContextError,
    apply_task_completion_authority,
)
from long_agent_orchestrator.verified_gate import (
    VerifiedGateDecision,
)

# ══════════════════════════════════════════════════════════════════
# Shared fixtures / helpers
# ══════════════════════════════════════════════════════════════════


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


def _requirement_markdown(requirement_id: str) -> str:
    return (
        f"### {requirement_id} — Example behavior\n"
        "\n"
        "Required: yes\n"
        "Verification: auto\n"
        "\n"
        "Requirement:\n"
        "Perform the behavior.\n"
        "\n"
        "Acceptance:\n"
        "- The behavior is observable.\n"
        "\n"
        "Verification Constraints:\n"
        "- Exercise the real runtime path.\n"
    )


def _commit_requirement_file(
    repository: Path,
    *,
    relative_path: str,
    requirement_id: str,
) -> None:
    target = repository / relative_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        _requirement_markdown(requirement_id),
        encoding="utf-8",
    )
    _git(repository, "add", relative_path)
    _git(repository, "commit", "-m", f"add {relative_path}")


_HANDOFF_BODY = """# Handoff

## Overall progress
Call {count} complete.

## Completed this stage
Planned stage complete.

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
_Updated: 2026-08-06T00:0{count}:00+00:00_
"""


def _single_stage_plan(task_id: str) -> str:
    return json.dumps(
        {
            "schema_version": 1,
            "task_id": task_id,
            "objective": "Single bounded stage",
            "revision": 1,
            "stages": [
                {
                    "stage_id": "stage-001",
                    "title": "Only stage",
                    "objective": "Finish the only stage",
                    "dependencies": [],
                    "acceptance_criteria": ["Stage complete"],
                    "verification_commands": ["git status --short"],
                }
            ],
        },
        ensure_ascii=False,
        indent=2,
    )


def _planning_candidate_envelope() -> str:
    """JSON result envelope for the read-only planning invocation.

    ``structured_output`` mirrors the single-stage decomposition that the
    pre-lifecycle fake used to write into PLAN.json during Development.
    Under the planning-only bootstrap the Controller validates and
    persists PLAN.json itself, so the candidate carries only the six
    semantic stage fields — runtime fields stay Controller-owned.
    """

    plan_payload = json.loads(_single_stage_plan("planning-candidate"))
    payload = {
        "is_error": False,
        "terminal_reason": "completed",
        "subtype": "success",
        "session_id": "vnext-plan-session",
        "num_turns": 1,
        "total_cost_usd": 0,
        "usage": {},
        "result": "planned",
        "errors": [],
        "structured_output": {
            "objective": plan_payload["objective"],
            "execution_policy": {
                "development_max_turns": 40,
                "rationale": "test fixture fuse",
            },
            "stages": [
                {
                    "stage_id": stage["stage_id"],
                    "title": stage["title"],
                    "objective": stage["objective"],
                    "dependencies": stage["dependencies"],
                    "acceptance_criteria": (
                        stage["acceptance_criteria"]
                    ),
                    "verification_commands": (
                        stage["verification_commands"]
                    ),
                }
                for stage in plan_payload["stages"]
            ],
        },
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


def _fake_plan_claude(
    tmp_path: Path,
    *,
    outcome: str,
    marker_env: str | None = None,
    marker_file: Path | None = None,
) -> Path:
    """Fake Claude: planning envelope first, then a fixed stage outcome.

    Call 1 is the read-only planning invocation: it answers ONLY with
    the structured PLAN candidate envelope, touches no repository file
    and exits 0 (the Controller persists PLAN.json itself). Later calls
    are Development / audit sessions for the single planned stage.
    """

    script = tmp_path / "fake-vnext-claude.sh"
    counter = tmp_path / "calls.txt"
    prompts = tmp_path / "prompts.txt"

    marker_section = ""
    if marker_env and marker_file is not None:
        marker_section = f"""
if [ -f "${marker_env}" ]; then
    echo "ACTIVE_AT_CALL_$COUNT=yes" >> "{marker_file}"
else
    echo "ACTIVE_AT_CALL_$COUNT=no" >> "{marker_file}"
fi
"""

    script.write_text(
        f'''#!/usr/bin/env bash
set -euo pipefail
COUNT=0
if [ -f "{counter}" ]; then COUNT=$(cat "{counter}"); fi
COUNT=$((COUNT + 1))
echo "$COUNT" > "{counter}"
printf '%s\n---CALL---\n' "$*" >> "{prompts}"
{marker_section}
# Planning-only bootstrap: the read-only planning invocation answers ONLY
# with the structured PLAN candidate envelope and must not touch any
# repository file — the Controller persists PLAN.json itself.
if printf '%s' " $* " | grep -q "read-only planning agent"; then
cat <<'PLANCANDIDATE'
{_planning_candidate_envelope()}
PLANCANDIDATE
exit 0
fi

mkdir -p docs/agent
STAGE_NUM=$(echo " $* " | grep -oP "Expected stage_number:\\s*\\K[0-9]+" || echo "$COUNT")

cat > docs/agent/HANDOFF.md <<HANDOFF
{_HANDOFF_BODY.replace("{count}", "$COUNT")}
HANDOFF

cat > docs/agent/STAGE_RESULT.json <<RESULT
{{
  "schema_version": 1,
  "stage_number": $STAGE_NUM,
  "outcome": "{outcome}",
  "summary": "stage complete",
  "verification": {{"passed": true, "commands": ["git status --short"]}},
  "human_request": null
}}
RESULT

cat <<JSON
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "vnext-session-$COUNT",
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


def _start_arguments(
    *,
    tmp_path: Path,
    repository: Path,
    state_root: Path,
    fake: Path,
    task_id: str,
    requirement_files: tuple[str, ...] = (),
    persistent_plan: bool = True,
) -> list[str]:
    arguments = [
        "autonomous-start",
        "--task-id",
        task_id,
        "--repository",
        str(repository),
        "--description",
        "Implement the bounded feature",
        "--state-root",
        str(state_root),
        "--claude-executable",
        str(fake),
    ]
    if persistent_plan:
        arguments.append("--persistent-plan")
    for item in requirement_files:
        arguments.extend(["--requirement-file", item])
    return arguments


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


# ══════════════════════════════════════════════════════════════════
# Barrier helper semantics (legacy / vNext / fail closed)
# ══════════════════════════════════════════════════════════════════


def test_barrier_is_legacy_without_active_pointer(
    tmp_path: Path,
) -> None:
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    assert (
        vnext_completion_barrier_active(
            task_directory=task_directory,
        )
        is False
    )


def test_barrier_is_vnext_with_valid_active_pointer(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    _repo(repository)
    _commit_requirement_file(
        repository,
        relative_path="requirements/REQ.md",
        requirement_id="REQ-B1",
    )

    task_directory = tmp_path / "task"
    task_directory.mkdir()

    bootstrap_authoritative_requirement_revision(
        repository_path=repository,
        task_directory=task_directory,
        source_paths=[Path("requirements/REQ.md")],
    )

    assert (
        vnext_completion_barrier_active(
            task_directory=task_directory,
        )
        is True
    )


def test_barrier_fails_closed_on_malformed_pointer(
    tmp_path: Path,
) -> None:
    task_directory = tmp_path / "task"
    (task_directory / "requirements").mkdir(parents=True)
    (
        task_directory / "requirements" / "active.json"
    ).write_text("{not valid json", encoding="utf-8")

    with pytest.raises(VNextCompletionBarrierError):
        vnext_completion_barrier_active(
            task_directory=task_directory,
        )


def test_barrier_fails_closed_on_missing_referenced_revision(
    tmp_path: Path,
) -> None:
    task_directory = tmp_path / "task"
    (task_directory / "requirements").mkdir(parents=True)
    (
        task_directory / "requirements" / "active.json"
    ).write_text(
        json.dumps(
            {
                "schema_version": 1,
                "requirement_revision_id": "REQREV-000001",
                "activated_at": "2026-08-06T00:00:00+00:00",
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(VNextCompletionBarrierError):
        vnext_completion_barrier_active(
            task_directory=task_directory,
        )


def test_stage_execution_stops_explicitly_on_corrupted_pointer(
    tmp_path: Path,
) -> None:
    """A corrupted active pointer must stop the task before any Claude call.

    It must not fall back to legacy semantics and must not continue
    Development.
    """

    repository = tmp_path / "repo"
    repository.mkdir()

    task_directory = tmp_path / "task"
    (task_directory / "requirements").mkdir(parents=True)
    (
        task_directory / "requirements" / "active.json"
    ).write_text("{malformed", encoding="utf-8")

    counter = tmp_path / "claude-invocations.txt"
    fake = tmp_path / "fake-claude.sh"
    fake.write_text(
        f"""#!/usr/bin/env bash
echo called >> "{counter}"
cat <<JSON
{{"is_error": false, "terminal_reason": "completed",
 "subtype": "success", "session_id": "s", "num_turns": 1,
 "usage": {{"input_tokens": 1, "output_tokens": 1}},
 "result": "done"}}
JSON
""",
        encoding="utf-8",
    )
    fake.chmod(0o755)

    runtime = AutonomousInvocationContext(
        task_directory=task_directory,
        repository_path=repository,
        claude_executable=str(fake),
    )
    service = StageExecutionService(
        runtime=runtime,
        utc_now_iso=lambda: "2026-08-06T00:00:00+00:00",
        seconds_since=lambda _value: 0.0,
        repository_latest_mtime=lambda _path: 0.0,
        development_completed=None,
    )
    state = AutonomousState(
        task_id="barrier-stop",
        repository_path=str(repository),
        task_description="Barrier stop test",
        base_commit="abc123",
        status="paused",
        plan_required=True,
    )

    with pytest.raises(VNextCompletionBarrierError):
        service.run(
            state=state,
            max_turns=2,
            prompt="development",
            is_new_session=True,
        )

    # Explicit stop: blocked state persisted, Claude never invoked.
    assert state.status == "blocked"
    assert state.failure_kind == "requirement_revision_invalid"
    assert state.last_stage_result == "requirement_revision_invalid"
    assert not counter.exists()

    persisted = load_autonomous_state(task_directory)
    assert persisted is not None
    assert persisted.status == "blocked"


# ══════════════════════════════════════════════════════════════════
# TEST 1 — Development task_complete barrier
# ══════════════════════════════════════════════════════════════════


def test_vnext_development_task_complete_never_completes(
    tmp_path: Path,
) -> None:
    """Active revision + last PLAN stage + Development task_complete.

    The state must never become completed; it must land on the
    plan_exhausted / Task Audit seam while the Controller Completion
    Authority has not run.
    """

    repository = tmp_path / "repo"
    _repo(repository)
    _commit_requirement_file(
        repository,
        relative_path="requirements/REQ.md",
        requirement_id="REQ-T1",
    )

    state_root = tmp_path / "state"
    task_id = "vnext-dev-barrier"
    fake = _fake_plan_claude(
        tmp_path,
        outcome="task_complete",
    )
    common = [
        "--task-id",
        task_id,
        "--state-root",
        str(state_root),
        "--claude-executable",
        str(fake),
    ]

    # Planning-only bootstrap lifecycle: --requirement-file mechanically
    # implies a persistent PLAN, so start runs exactly ONE read-only
    # planning invocation, the Controller persists PLAN.json, and the
    # task stops at the durable approval gate — never Development.
    start_exit = main(
        _start_arguments(
            tmp_path=tmp_path,
            repository=repository,
            state_root=state_root,
            fake=fake,
            task_id=task_id,
            requirement_files=("requirements/REQ.md",),
            persistent_plan=False,
        )
    )

    task_directory = _task_directory(
        state_root,
        task_id,
    )
    assert start_exit == 1
    gated = load_autonomous_state(task_directory)
    assert gated is not None
    # --requirement-file mechanically implies a persistent PLAN.
    assert gated.plan_required is True
    assert gated.status == "waiting_input"
    assert gated.pending_input_type == "initial_plan_approval"

    # Human approval only records/freezes the PLAN identity; it NEVER
    # invokes Development.
    _answer_plan_gate(state_root, task_id, "approve")
    assert main(["autonomous-resume", *common]) == 1
    approved = load_autonomous_state(task_directory)
    assert approved is not None
    assert approved.status == "paused"
    assert approved.last_stage_result == "initial_plan_approved"

    # Development begins only on the later explicit resume — and the
    # completion barrier fires exactly there.
    exit_code = main(["autonomous-resume", *common])

    state = load_autonomous_state(task_directory)

    assert state is not None
    # The Development task_complete claim must not grant TASK_COMPLETE.
    assert state.status != "completed"

    # Round 2 lifecycle contract: plan exhaustion now hands off to the
    # Completion Audit in the SAME invocation. This fake cannot speak the
    # Auditor protocol, so the audit fails closed exactly as the bounded
    # audit-protocol policy prescribes: HUMAN_REQUIRED(audit_protocol_
    # failed), exit 3 — still never TASK_COMPLETE from Development.
    assert state.status == "human_required"
    assert state.human_required_reason == "audit_protocol_failed"
    assert exit_code == 3

    # PLAN is fully complete: this is PLAN_COMPLETE, not TASK_COMPLETE.
    plan = load_autonomous_plan(
        repository,
        expected_task_id=task_id,
    )
    assert [stage.status for stage in plan.stages] == ["completed"]

    # Controller Completion Authority WAS entered automatically (the
    # audit seam started without another operator resume); the audit
    # cycle bootstrap ran before the protocol failure.
    assert (task_directory / "audit").exists()

    # The structured result keeps the claim, but the state machine
    # downgraded its authority.
    document = load_stage_result(
        repository,
        expected_stage_number=1,
    )
    assert document.outcome == "task_complete"

    # Development prompts carried the vNext completion-authority contract.
    prompts = (tmp_path / "prompts.txt").read_text(encoding="utf-8")
    assert "vNext Completion Authority (REQUIRED)" in prompts


# ══════════════════════════════════════════════════════════════════
# TEST 2 — Structured Finalizer barrier
# ══════════════════════════════════════════════════════════════════


def _structured_finalizer_fake_claude(tmp_path: Path) -> Path:
    payload: dict[str, object] = {
        "is_error": False,
        "terminal_reason": "completed",
        "subtype": "success",
        "session_id": "structured-finalizer-session",
        "num_turns": 2,
        "total_cost_usd": 0.01,
        "usage": {
            "input_tokens": 100,
            "output_tokens": 50,
        },
        "result": "completed",
        "structured_output": {
            "summary": "The stage is complete under the evidence.",
            "sections": [],
            "acceptance_status": "satisfied",
            "human_request_needed": False,
        },
    }

    fake = tmp_path / "fake-structured-claude.py"
    fake.write_text(
        f"""#!/usr/bin/env python3
import json

print(json.dumps({payload!r}))
""",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    return fake


def test_vnext_structured_finalizer_task_complete_never_completes(
    tmp_path: Path,
) -> None:
    """Controller-rendered finalizer task_complete gets the same barrier.

    verification passed + all PLAN stages completed makes the structured
    finalizer render outcome=task_complete. Under an active revision the
    result must still land on plan_exhausted, never completed.
    """

    repository = tmp_path / "repo"
    _repo(repository)
    _commit_requirement_file(
        repository,
        relative_path="requirements/REQ.md",
        requirement_id="REQ-T2",
    )

    agent_directory = repository / "docs" / "agent"
    agent_directory.mkdir(parents=True)
    (agent_directory / "TASK.md").write_text(
        "# Task\nFinish the only stage.\n",
        encoding="utf-8",
    )
    (agent_directory / "HANDOFF.md").write_text(
        "# Handoff\nExisting handoff.\n",
        encoding="utf-8",
    )
    (agent_directory / "DECISIONS.md").write_text(
        "# Decisions\nExisting decision.\n",
        encoding="utf-8",
    )

    task_id = "vnext-finalizer-barrier"
    plan = AutonomousPlanDocument.model_validate(
        json.loads(_single_stage_plan(task_id))
    )
    plan.stages[0].status = "in_progress"
    plan.stages[0].attempts = 1
    save_autonomous_plan(repository, plan)

    task_directory = tmp_path / "task"
    task_directory.mkdir()

    bootstrap_authoritative_requirement_revision(
        repository_path=repository,
        task_directory=task_directory,
        source_paths=[Path("requirements/REQ.md")],
    )

    save_plan_runtime_snapshot(task_directory, plan)

    # The CLI reverify flow takes this snapshot via _prepare_stage before
    # the structured finalizer runs; handoff validation requires it.
    save_stage_snapshot(
        take_dev_docs_snapshot(repository),
        task_directory,
    )

    (
        task_directory / "verification-result.json"
    ).write_text(
        json.dumps(
            {
                "schema_version": 1,
                "stage_id": "stage-001",
                "repository_path": str(repository),
                "started_at": "2026-08-06T08:00:00+00:00",
                "completed_at": "2026-08-06T08:05:00+00:00",
                "status": "passed",
                "passed": True,
                "commands": [
                    {
                        "planned_command": "git status --short",
                        "executed_command": "git status --short",
                        "status": "passed",
                        "exit_code": 0,
                        "stdout_tail": "",
                        "stderr_tail": "",
                        "duration_seconds": 1.0,
                    }
                ],
                "error": None,
            }
        ),
        encoding="utf-8",
    )

    state = AutonomousState(
        task_id=task_id,
        repository_path=str(repository),
        task_description="Structured finalizer barrier",
        base_commit="abc123",
        plan_required=True,
        plan_revision=1,
        plan_stage_count=1,
        completed_plan_stages=0,
        current_plan_stage_id="stage-001",
        current_plan_stage_title="Only stage",
        stage_count=0,
        status="paused",
    )
    state.last_stage_result = "max_turns"

    fake = _structured_finalizer_fake_claude(tmp_path)

    service = cli._create_recovery_service(
        task_directory=task_directory,
        repository_path=repository,
        claude_executable=str(fake),
    )

    result_state, stage_document = (
        service.finalize_current_plan_stage_once(
            state=state,
            max_turns=5,
            interruption_context="structured finalizer barrier test",
        )
    )

    # The structured finalizer did render task_complete from authoritative
    # controller facts...
    assert stage_document is not None
    assert stage_document.outcome == "task_complete"

    # ...but the vNext barrier must route it to the completion-audit seam.
    assert result_state.status != "completed"
    assert result_state.status == "paused"
    assert result_state.handoff_ready is False
    assert result_state.last_stage_result == "plan_exhausted"

    final_plan = load_autonomous_plan(
        repository,
        expected_task_id=task_id,
    )
    assert [stage.status for stage in final_plan.stages] == ["completed"]
    assert not (task_directory / "audit").exists()


# ══════════════════════════════════════════════════════════════════
# TEST 3 — vNext bootstrap through the real autonomous-start surface
# ══════════════════════════════════════════════════════════════════


def test_vnext_bootstrap_creates_and_activates_before_development(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = tmp_path / "repo"
    _repo(repository)
    _commit_requirement_file(
        repository,
        relative_path="requirements/REQ-A.md",
        requirement_id="REQ-START-1",
    )
    _commit_requirement_file(
        repository,
        relative_path="requirements/REQ-B.md",
        requirement_id="REQ-START-2",
    )

    state_root = tmp_path / "state"
    task_id = "vnext-bootstrap"
    task_directory = _task_directory(state_root, task_id)
    active_path = (
        task_directory / "requirements" / "active.json"
    )

    marker_file = tmp_path / "active-markers.txt"
    marker_env = "VNEXT_ACTIVE_JSON_PROBE"
    monkeypatch.setenv(marker_env, str(active_path))
    monkeypatch.setenv(
        "VNEXT_MARKER_FILE_PROBE",
        str(marker_file),
    )

    fake = _fake_plan_claude(
        tmp_path,
        outcome="stage_complete",
        marker_env=marker_env,
        marker_file=marker_file,
    )

    exit_code = main(
        _start_arguments(
            tmp_path=tmp_path,
            repository=repository,
            state_root=state_root,
            fake=fake,
            task_id=task_id,
            requirement_files=(
                "requirements/REQ-A.md",
                "requirements/REQ-B.md",
            ),
            persistent_plan=False,
        )
    )

    # Planning-only bootstrap lifecycle: start runs exactly ONE read-only
    # planning invocation and stops at the durable approval gate. The
    # Controller creates and activates the Requirement Revision AND
    # persists the PLAN during start itself — before any Development
    # session exists.
    assert exit_code == 1

    # REQREV-000001 exists and active.json points exactly at it.
    revision_root = requirement_revision_path(
        task_directory,
        "REQREV-000001",
    )
    assert revision_root.is_dir()
    active_payload = json.loads(
        active_path.read_text(encoding="utf-8")
    )
    assert (
        active_payload["requirement_revision_id"]
        == "REQREV-000001"
    )

    # Frozen bytes are identical to the authoritative sources.
    frozen = load_frozen_requirement_sources(
        task_directory=task_directory,
        requirement_revision_id="REQREV-000001",
    )
    assert {item.source_path for item in frozen} == {
        "requirements/REQ-A.md",
        "requirements/REQ-B.md",
    }
    for item in frozen:
        source_bytes = (repository / item.source_path).read_bytes()
        frozen_bytes = (
            revision_root / "files" / item.source_path
        ).read_bytes()
        assert frozen_bytes == source_bytes
        assert item.markdown == source_bytes.decode("utf-8")

    # Parsed Requirement Contract is mechanically correct.
    parsed = parse_frozen_requirement_revision(
        task_directory=task_directory,
        requirement_revision_id="REQREV-000001",
    )
    assert set(parsed) == {"REQ-START-1", "REQ-START-2"}
    for requirement in parsed.values():
        assert requirement.required is True
        assert requirement.verification == "auto"

    # The revision already existed and was active at the only model
    # invocation start performs (the read-only planning call): exactly
    # one fake invocation happened, no Development session exists yet,
    # and no Development artifact was written.
    markers = marker_file.read_text(encoding="utf-8")
    assert "ACTIVE_AT_CALL_1=yes" in markers
    calls = (tmp_path / "calls.txt").read_text(encoding="utf-8")
    assert calls.strip() == "1"
    assert not (
        repository / "docs" / "agent" / "STAGE_RESULT.json"
    ).exists()

    # The Controller persisted the PLAN itself during start, with the
    # active Requirement Revision stamped as provenance and no stage
    # started yet.
    plan = load_autonomous_plan(
        repository,
        expected_task_id=task_id,
    )
    assert plan.revision == 1
    assert plan.requirement_revision_id == "REQREV-000001"
    assert plan.execution_policy is not None
    assert [stage.status for stage in plan.stages] == ["pending"]

    state = load_autonomous_state(task_directory)
    assert state is not None
    assert state.plan_required is True
    assert state.status == "waiting_input"
    assert state.pending_input_type == "initial_plan_approval"
    assert state.stage_count == 0
    assert state.current_plan_stage_id is None


def test_vnext_start_without_requirement_files_keeps_legacy(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    _repo(repository)

    state_root = tmp_path / "state"
    fake = _fake_plan_claude(
        tmp_path,
        outcome="stage_complete",
    )

    exit_code = main(
        _start_arguments(
            tmp_path=tmp_path,
            repository=repository,
            state_root=state_root,
            fake=fake,
            task_id="legacy-start",
            requirement_files=(),
        )
    )

    # --persistent-plan (implied here without any --requirement-file)
    # runs the same planning-only bootstrap lifecycle: ONE read-only
    # planning invocation, Controller-persisted PLAN, durable approval
    # gate — so start stops with the waiting_input exit code.
    assert exit_code == 1

    task_directory = _task_directory(state_root, "legacy-start")
    # No --requirement-file: no Requirement Revision is ever created...
    assert not (task_directory / "requirements").exists()
    state = load_autonomous_state(task_directory)
    assert state is not None
    assert state.plan_required is True
    assert state.status == "waiting_input"
    assert state.pending_input_type == "initial_plan_approval"
    assert state.stage_count == 0
    # ...so the vNext completion barrier stays inactive: the task keeps
    # the historical (legacy) completion authority semantics.
    assert (
        vnext_completion_barrier_active(
            task_directory=task_directory,
        )
        is False
    )

    # The planning-only invocation was the only model call.
    prompts = (tmp_path / "prompts.txt").read_text(encoding="utf-8")
    assert "read-only planning agent" in prompts


# ══════════════════════════════════════════════════════════════════
# TEST 4 — invalid Requirement contract fails closed
# ══════════════════════════════════════════════════════════════════


def test_invalid_requirement_contract_fails_closed_before_development(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    _repo(repository)

    invalid = repository / "requirements" / "INVALID.md"
    invalid.parent.mkdir(parents=True, exist_ok=True)
    invalid.write_text(
        "### REQ-BAD — Missing contract fields\n"
        "\n"
        "This file has no Required/Verification/Requirement fields.\n",
        encoding="utf-8",
    )
    _git(repository, "add", "requirements/INVALID.md")
    _git(repository, "commit", "-m", "add invalid requirement")

    state_root = tmp_path / "state"
    counter = tmp_path / "calls.txt"
    fake = _fake_plan_claude(
        tmp_path,
        outcome="stage_complete",
    )

    exit_code = main(
        _start_arguments(
            tmp_path=tmp_path,
            repository=repository,
            state_root=state_root,
            fake=fake,
            task_id="vnext-invalid",
            requirement_files=("requirements/INVALID.md",),
            persistent_plan=False,
        )
    )

    # Fail closed: non-zero exit before any Claude invocation.
    assert exit_code == 2
    assert not counter.exists()

    task_directory = _task_directory(state_root, "vnext-invalid")
    assert not (task_directory / "autonomous-state.json").exists()
    # No partial or orphaned revision runtime state survives.
    assert not (task_directory / "requirements").exists()


# ══════════════════════════════════════════════════════════════════
# TEST 5 — legacy compatibility (explicit legacy context)
# ══════════════════════════════════════════════════════════════════


class TestLegacyNonVNextCompletionSemantics:
    """LEGACY CONTEXT: no active Requirement Revision exists here.

    These tests pin the historical task_complete authority for tasks that
    were started without --requirement-file. They must never be reused to
    protect vNext behavior: under an active revision the same observable
    claims must land on plan_exhausted instead (see TEST 1 and TEST 2).
    """

    def test_legacy_persistent_plan_task_complete_completes(
        self,
        tmp_path: Path,
    ) -> None:
        repository = tmp_path / "repo"
        _repo(repository)

        state_root = tmp_path / "state"
        task_id = "legacy-plan-complete"
        fake = _fake_plan_claude(
            tmp_path,
            outcome="task_complete",
        )
        common = [
            "--task-id",
            task_id,
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake),
        ]
        task_directory = _task_directory(state_root, task_id)

        # Planning-only bootstrap lifecycle: start stops at the durable
        # initial PLAN approval gate — no Development.
        start_exit = main(
            _start_arguments(
                tmp_path=tmp_path,
                repository=repository,
                state_root=state_root,
                fake=fake,
                task_id=task_id,
                requirement_files=(),
            )
        )
        assert start_exit == 1
        gated = load_autonomous_state(task_directory)
        assert gated is not None
        assert gated.status == "waiting_input"
        assert gated.pending_input_type == "initial_plan_approval"

        # Human approval only records/freezes the PLAN identity.
        _answer_plan_gate(state_root, task_id, "approve")
        assert main(["autonomous-resume", *common]) == 1
        approved = load_autonomous_state(task_directory)
        assert approved is not None
        assert approved.status == "paused"
        assert approved.last_stage_result == "initial_plan_approved"

        # Development begins only on the later explicit resume.
        exit_code = main(["autonomous-resume", *common])

        assert exit_code == 0

        state = load_autonomous_state(task_directory)
        assert state is not None
        # LEGACY CONTEXT (no active Requirement Revision): Development
        # task_complete still closes the whole task — the historical
        # completion authority survives the planning-only bootstrap.
        assert state.status == "completed"
        assert state.last_stage_result == "task_complete"
        assert state.plan_required is True

    def test_legacy_no_plan_task_complete_completes(
        self,
        tmp_path: Path,
    ) -> None:
        repository = tmp_path / "repo"
        _repo(repository)

        state_root = tmp_path / "state"
        counter = tmp_path / "calls.txt"
        prompts = tmp_path / "prompts.txt"
        fake = tmp_path / "fake-legacy-claude.sh"
        fake.write_text(
            f'''#!/usr/bin/env bash
set -euo pipefail
COUNT=0
if [ -f "{counter}" ]; then COUNT=$(cat "{counter}"); fi
COUNT=$((COUNT + 1))
echo "$COUNT" > "{counter}"
printf '%s\n---CALL---\n' "$*" >> "{prompts}"
mkdir -p docs/agent

STAGE_NUM=$(echo " $* " | grep -oP "Expected stage_number:\\s*\\K[0-9]+" || echo "$COUNT")

cat > docs/agent/HANDOFF.md <<HANDOFF
{_HANDOFF_BODY.replace("{count}", "$COUNT")}
HANDOFF

cat > docs/agent/STAGE_RESULT.json <<RESULT
{{
  "schema_version": 1,
  "stage_number": $STAGE_NUM,
  "outcome": "task_complete",
  "summary": "legacy task complete",
  "verification": {{"passed": true, "commands": []}},
  "human_request": null
}}
RESULT

cat <<JSON
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "legacy-session-$COUNT",
  "num_turns": 2,
  "usage": {{"input_tokens": 100, "output_tokens": 20}},
  "result": "done"
}}
JSON
''',
            encoding="utf-8",
        )
        fake.chmod(0o755)

        exit_code = main(
            _start_arguments(
                tmp_path=tmp_path,
                repository=repository,
                state_root=state_root,
                fake=fake,
                task_id="legacy-no-plan",
                requirement_files=(),
                persistent_plan=False,
            )
        )

        assert exit_code == 0

        state = load_autonomous_state(
            _task_directory(state_root, "legacy-no-plan")
        )
        assert state is not None
        assert state.status == "completed"
        assert state.last_stage_result == "task_complete"
        assert state.plan_required is False


# ══════════════════════════════════════════════════════════════════
# TEST 6 — vNext completion authority chain
# ══════════════════════════════════════════════════════════════════


def _vnext_audit_environment(
    tmp_path: Path,
    *,
    task_id: str,
) -> tuple[Path, Path, str, str]:
    """Repository + task directory with active revision and audit cycle."""

    repository = tmp_path / "repo"
    _repo(repository)
    _commit_requirement_file(
        repository,
        relative_path="requirements/REQ.md",
        requirement_id="REQ-AUTH",
    )

    task_directory = tmp_path / "task"
    task_directory.mkdir()

    bootstrap_authoritative_requirement_revision(
        repository_path=repository,
        task_directory=task_directory,
        source_paths=[Path("requirements/REQ.md")],
    )

    bootstrap = bootstrap_audit_runtime(
        repository_path=repository,
        task_directory=task_directory,
    )
    assert bootstrap is not None

    return (
        repository,
        task_directory,
        bootstrap.audit_context.requirement_revision_id,
        bootstrap.audit_context.project_snapshot_id,
    )


def _exhausted_state(
    repository: Path,
    *,
    task_id: str,
) -> AutonomousState:
    return AutonomousState(
        task_id=task_id,
        repository_path=str(repository),
        task_description="Completion authority test",
        base_commit="abc123",
        status="paused",
        plan_required=True,
        handoff_ready=False,
        last_stage_result="plan_exhausted",
    )


def test_vnext_completion_requires_verified_gate_chain(
    tmp_path: Path,
) -> None:
    """Only Task Audit -> Verified Gate -> Completion Authority completes.

    While a Required Requirement is still pending the Completion Authority
    must refuse; once the Requirement State is fully verified the same
    chain grants TASK_COMPLETE.
    """

    task_id = "vnext-authority"
    (
        repository,
        task_directory,
        requirement_revision_id,
        project_snapshot_id,
    ) = _vnext_audit_environment(
        tmp_path,
        task_id=task_id,
    )
    context = load_audit_context(
        task_directory=task_directory,
        audit_cycle=1,
    )
    state = _exhausted_state(
        repository,
        task_id=task_id,
    )

    pending_gate = VerifiedGateDecision(
        status="pending",
        task_id=task_id,
        audit_cycle=context.audit_cycle,
        requirement_revision_id=(
            requirement_revision_id
        ),
        project_snapshot_id=(
            project_snapshot_id
        ),
        blocking_requirement_ids=(),
        pending_requirement_ids=("REQ-AUTH",),
    )
    pending_decision = decide_task_audit_runtime(pending_gate)
    assert pending_decision.action == "human_required"

    # A forged/incomplete "complete" decision cannot bypass the gate:
    # the authority independently revalidates Requirement State.
    forged_complete = pending_decision.__class__(
        action="complete",
        task_id=task_id,
        audit_cycle=context.audit_cycle,
        requirement_revision_id=(
            requirement_revision_id
        ),
        project_snapshot_id=(
            project_snapshot_id
        ),
        blocking_requirement_ids=(),
        pending_requirement_ids=("REQ-AUTH",),
    )
    with pytest.raises(TaskCompletionAuthorityContextError):
        apply_task_completion_authority(
            task_directory=task_directory,
            state=state,
            decision=forged_complete,
        )
    assert state.status != "completed"

    # Bring the Requirement State to fully verified through the mechanical
    # state functions, then run the exact chain end to end.
    requirement_state = load_requirement_state(
        task_directory=task_directory
    )
    verified_state = set_automated_status(
        state=requirement_state,
        requirement_id="REQ-AUTH",
        status="verified",
    )
    save_requirement_state(
        task_directory=task_directory,
        state=verified_state,
    )

    allowed_gate = VerifiedGateDecision(
        status="allowed",
        task_id=task_id,
        audit_cycle=context.audit_cycle,
        requirement_revision_id=(
            requirement_revision_id
        ),
        project_snapshot_id=(
            project_snapshot_id
        ),
        blocking_requirement_ids=(),
        pending_requirement_ids=(),
    )
    decision = decide_task_audit_runtime(allowed_gate)
    assert decision.action == "complete"

    completed = apply_task_completion_authority(
        task_directory=task_directory,
        state=state,
        decision=decision,
    )

    assert completed.status == "completed"
    assert completed.last_stage_result == "task_complete"
    assert completed.handoff_ready is True
    # The original seam state was not mutated in place.
    assert state.status == "paused"


def test_vnext_seam_never_delegates_to_legacy_completion(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """plan_exhausted + active revision routes through the vNext runtime."""

    from types import SimpleNamespace

    task_id = "vnext-seam"
    (
        repository,
        task_directory,
        requirement_revision_id,
        project_snapshot_id,
    ) = _vnext_audit_environment(
        tmp_path,
        task_id=task_id,
    )
    context = load_audit_context(
        task_directory=task_directory,
        audit_cycle=1,
    )

    requirement_state = load_requirement_state(
        task_directory=task_directory
    )
    verified_state = set_automated_status(
        state=requirement_state,
        requirement_id="REQ-AUTH",
        status="verified",
    )
    save_requirement_state(
        task_directory=task_directory,
        state=verified_state,
    )

    state = _exhausted_state(
        repository,
        task_id=task_id,
    )

    class _AuthorityTaskAuditRuntime:
        def __init__(self) -> None:
            self.calls = 0

        def run(
            self,
            *,
            state: AutonomousState,
            model_max_turns: int,
            phase_b_max_interactions: int,
        ) -> SimpleNamespace:
            self.calls += 1

            decision = decide_task_audit_runtime(
                VerifiedGateDecision(
                    status="allowed",
                    task_id=task_id,
                    audit_cycle=context.audit_cycle,
                    requirement_revision_id=(
                        requirement_revision_id
                    ),
                    project_snapshot_id=(
                        project_snapshot_id
                    ),
                    blocking_requirement_ids=(),
                    pending_requirement_ids=(),
                )
            )
            completed = apply_task_completion_authority(
                task_directory=task_directory,
                state=state,
                decision=decision,
            )
            return SimpleNamespace(
                state=completed,
                is_legacy=False,
            )

    task_audit = _AuthorityTaskAuditRuntime()

    monkeypatch.setattr(
        cli,
        "_create_task_audit_completion_runtime_service",
        lambda **_: task_audit,
    )

    def fail_legacy(**_: object) -> object:
        raise AssertionError(
            "legacy CompletionAuditService is unreachable "
            "while a Requirement Revision is active"
        )

    monkeypatch.setattr(
        cli,
        "_create_completion_audit_service",
        fail_legacy,
    )

    returned_state, document = cli._run_completion_audit_once(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="fake-claude",
        max_turns=7,
        human_wait_minutes=11,
    )

    assert task_audit.calls == 1
    assert document is None
    assert returned_state.status == "completed"
    assert returned_state.last_stage_result == "task_complete"
