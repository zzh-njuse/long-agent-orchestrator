import json
import subprocess
from pathlib import Path

import pytest

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanStage,
    load_autonomous_plan,
    save_autonomous_plan,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
    save_autonomous_state,
)
from long_agent_orchestrator.cli import (
    _task_directory,
    main,
)
from long_agent_orchestrator.human_input import (
    load_pending_human_input,
)
from long_agent_orchestrator.plan_revision import (
    load_plan_revision_request,
)


def _run_git(
    repository: Path,
    *arguments: str,
) -> str:
    completed = subprocess.run(
        [
            "git",
            *arguments,
        ],
        cwd=repository,
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout.strip()


def _initialize_repository(
    repository: Path,
) -> None:
    repository.mkdir()

    _run_git(
        repository,
        "init",
    )
    _run_git(
        repository,
        "config",
        "user.email",
        "test@example.com",
    )
    _run_git(
        repository,
        "config",
        "user.name",
        "Test",
    )

    docs = (
        repository
        / "docs"
        / "agent"
    )
    docs.mkdir(
        parents=True
    )

    (
        repository
        / "README.md"
    ).write_text(
        "# test\n",
        encoding="utf-8",
    )

    (
        docs
        / "TASK.md"
    ).write_text(
        "# Task\n",
        encoding="utf-8",
    )

    _run_git(
        repository,
        "add",
        ".",
    )
    _run_git(
        repository,
        "commit",
        "-m",
        "Initial commit",
    )


def _plan() -> AutonomousPlanDocument:
    return AutonomousPlanDocument(
        task_id="revision-cli",
        objective="Complete the task.",
        revision=1,
        stages=[
            AutonomousPlanStage(
                stage_id="stage-001",
                title="Foundation",
                objective="Complete foundation.",
                acceptance_criteria=[
                    "Foundation passes.",
                ],
                verification_commands=[
                    "pytest foundation",
                ],
                status="completed",
                attempts=1,
                completed_stage_number=1,
                last_summary="Done.",
            ),
            AutonomousPlanStage(
                stage_id="stage-002",
                title="Old integration repair",
                objective="Repair integration.",
                dependencies=[
                    "stage-001",
                ],
                acceptance_criteria=[
                    "Integration passes.",
                ],
                verification_commands=[
                    "pytest integration",
                ],
                status="in_progress",
                attempts=3,
                max_attempts=3,
                last_summary=(
                    "Third bounded Development "
                    "attempt failed."
                ),
            ),
            AutonomousPlanStage(
                stage_id="stage-003",
                title="Final validation",
                objective="Validate final behavior.",
                dependencies=[
                    "stage-002",
                ],
                acceptance_criteria=[
                    "Final validation passes.",
                ],
                verification_commands=[
                    "pytest final",
                ],
            ),
        ],
    )


def _state(
    repository: Path,
) -> AutonomousState:
    return AutonomousState(
        task_id="revision-cli",
        repository_path=str(
            repository
        ),
        task_description="Test task.",
        base_commit=(
            _run_git(
                repository,
                "rev-parse",
                "HEAD",
            )
        ),
        status="human_required",
        plan_required=True,
        plan_revision=1,
        plan_stage_count=3,
        completed_plan_stages=1,
        current_plan_stage_id=(
            "stage-002"
        ),
        current_plan_stage_title=(
            "Old integration repair"
        ),
        stage_count=1,
        handoff_ready=False,
        last_stage_result=(
            "human_required"
        ),
        human_required_reason=(
            "development_blocked"
        ),
        human_required_detail=(
            "Stage stage-002 exhausted "
            "its Development attempt "
            "budget: 3/3."
        ),
        stage_attempt_retry_pending=False,
        active_call=False,
        effort="max",
    )


def _write_success_fake(
    path: Path,
    *,
    captured_arguments: Path,
) -> Path:
    payload = {
        "is_error": False,
        "terminal_reason": "completed",
        "subtype": "success",
        "session_id": (
            "revision-planning-session"
        ),
        "num_turns": 1,
        "total_cost_usd": 0.01,
        "usage": {
            "input_tokens": 100,
            "output_tokens": 50,
        },
        "structured_output": {
            "summary": (
                "Replace the exhausted "
                "integration repair with a "
                "bounded E2E navigation repair."
            ),
            "rationale": (
                "Human diagnosis identified "
                "an open-loop E2E navigation "
                "reliability flaw."
            ),
            "title": (
                "E2E Navigation Reliability Repair"
            ),
            "objective": (
                "Repair E2E navigation reliability "
                "without broadening product scope."
            ),
            "acceptance_criteria": [
                (
                    "Navigation E2E tests are "
                    "stable."
                ),
                (
                    "The repair remains bounded."
                ),
            ],
            "verification_commands": [
                "npm run typecheck",
                (
                    "npm run test:e2e "
                    "-- --workers=1"
                ),
            ],
        },
        "result": "proposal",
        "errors": [],
    }

    script = f"""#!/usr/bin/env python3
import json
import sys
from pathlib import Path

Path({str(captured_arguments)!r}).write_text(
    json.dumps(sys.argv[1:]),
    encoding="utf-8",
)

print(json.dumps({payload!r}))
"""

    path.write_text(
        script,
        encoding="utf-8",
    )

    path.chmod(
        0o755
    )
    return path


def _write_failure_fake(
    path: Path,
    *,
    called: Path,
) -> Path:
    payload = {
        "is_error": True,
        "terminal_reason": "api_error",
        "subtype": "error_api",
        "session_id": None,
        "num_turns": 1,
        "total_cost_usd": 0,
        "usage": {
            "input_tokens": 0,
            "output_tokens": 0,
        },
        "result": "synthetic failure",
        "errors": [
            "synthetic failure",
        ],
    }

    script = f"""#!/usr/bin/env python3
import json
from pathlib import Path

Path({str(called)!r}).write_text(
    "called",
    encoding="utf-8",
)

print(json.dumps({payload!r}))
"""

    path.write_text(
        script,
        encoding="utf-8",
    )

    path.chmod(
        0o755
    )
    return path


def _setup(
    tmp_path: Path,
) -> tuple[
    Path,
    Path,
    Path,
    AutonomousState,
    AutonomousPlanDocument,
]:
    repository = (
        tmp_path
        / "repository"
    )

    state_root = (
        tmp_path
        / "state"
    )

    _initialize_repository(
        repository
    )

    plan = _plan()

    save_autonomous_plan(
        repository,
        plan,
    )

    task_directory = (
        _task_directory(
            state_root,
            "revision-cli",
        )
    )
    task_directory.mkdir(
        parents=True
    )

    state = _state(
        repository
    )

    save_autonomous_state(
        state,
        task_directory,
    )

    return (
        repository,
        state_root,
        task_directory,
        state,
        plan,
    )


def test_cli_success_enters_plan_revision_review_only(
    tmp_path: Path,
) -> None:
    (
        repository,
        state_root,
        task_directory,
        _state_value,
        original_plan,
    ) = _setup(tmp_path)

    captured_arguments = (
        tmp_path
        / "arguments.json"
    )

    fake = _write_success_fake(
        tmp_path
        / "fake-claude.py",
        captured_arguments=(
            captured_arguments
        ),
    )

    exit_code = main(
        [
            "autonomous-revise-plan",
            "--task-id",
            "revision-cli",
            "--state-root",
            str(state_root),
            "--diagnosis",
            (
                "The previous E2E harness "
                "used open-loop wall-clock "
                "navigation."
            ),
            "--claude-executable",
            str(fake),
            "--max-turns",
            "7",
            "--effort",
            "max",
        ]
    )

    # waiting_input is deliberately non-zero.
    assert exit_code == 1

    saved = load_autonomous_state(
        task_directory
    )
    assert saved is not None

    assert saved.status == "waiting_input"
    assert saved.pending_input_type == (
        "plan_revision"
    )
    assert saved.last_stage_result == (
        "plan_revision_pending_input"
    )

    pending = load_pending_human_input(
        task_directory
    )
    assert pending is not None
    assert pending.input_type == (
        "plan_revision"
    )

    request = load_plan_revision_request(
        repository
    )
    assert request is not None

    assert request.base_revision == 1
    assert (
        request.proposed_plan.revision
        == 2
    )
    assert (
        request.requested_by_stage_id
        == "stage-002"
    )

    proposed_stage = (
        request.proposed_plan.stages[1]
    )
    assert proposed_stage.title == (
        "E2E Navigation Reliability Repair"
    )
    assert proposed_stage.status == "pending"
    assert proposed_stage.attempts == 0

    # No approval/application has occurred.
    authoritative = load_autonomous_plan(
        repository
    )
    assert authoritative == original_plan

    exhausted = authoritative.stages[1]
    assert exhausted.status == "in_progress"
    assert exhausted.attempts == 3
    assert exhausted.max_attempts == 3

    arguments = json.loads(
        captured_arguments.read_text(
            encoding="utf-8"
        )
    )

    assert "--resume" not in arguments
    assert "--json-schema" in arguments

    assert "--allowedTools" in arguments
    tools_index = (
        arguments.index(
            "--allowedTools"
        )
        + 1
    )
    assert arguments[tools_index] == (
        "Read,Glob,Grep"
    )


def test_cli_json_reports_plan_revision_waiting(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (
        _repository,
        state_root,
        _task_directory_value,
        _state_value,
        _plan_value,
    ) = _setup(tmp_path)

    fake = _write_success_fake(
        tmp_path / "fake-json.py",
        captured_arguments=(
            tmp_path
            / "json-args.json"
        ),
    )

    exit_code = main(
        [
            "autonomous-revise-plan",
            "--task-id",
            "revision-cli",
            "--state-root",
            str(state_root),
            "--diagnosis",
            "Revise the exhausted stage.",
            "--claude-executable",
            str(fake),
            "--json",
        ]
    )

    assert exit_code == 1

    captured = capsys.readouterr()

    payload = json.loads(
        captured.out
    )

    assert payload["status"] == (
        "waiting_input"
    )
    assert payload[
        "waiting_input_type"
    ] == "plan_revision"
    assert payload[
        "waiting_for_input"
    ] is True


@pytest.mark.parametrize(
    (
        "status",
        "reason",
    ),
    [
        (
            "paused",
            "development_blocked",
        ),
        (
            "human_required",
            "repair_limit_reached",
        ),
    ],
)
def test_cli_rejects_ineligible_state_before_model(
    tmp_path: Path,
    status: str,
    reason: str,
) -> None:
    (
        _repository,
        state_root,
        task_directory,
        state,
        _plan_value,
    ) = _setup(tmp_path)

    state.status = status  # type: ignore[assignment]
    state.human_required_reason = reason  # type: ignore[assignment]

    save_autonomous_state(
        state,
        task_directory,
    )

    called = tmp_path / "called"

    fake = _write_failure_fake(
        tmp_path / "must-not-run.py",
        called=called,
    )

    exit_code = main(
        [
            "autonomous-revise-plan",
            "--task-id",
            "revision-cli",
            "--state-root",
            str(state_root),
            "--diagnosis",
            "Human diagnosis.",
            "--claude-executable",
            str(fake),
        ]
    )

    assert exit_code == 2
    assert not called.exists()


def test_cli_blank_diagnosis_rejected_before_model(
    tmp_path: Path,
) -> None:
    (
        _repository,
        state_root,
        _task_directory_value,
        _state_value,
        _plan_value,
    ) = _setup(tmp_path)

    called = tmp_path / "called"

    fake = _write_failure_fake(
        tmp_path / "must-not-run.py",
        called=called,
    )

    exit_code = main(
        [
            "autonomous-revise-plan",
            "--task-id",
            "revision-cli",
            "--state-root",
            str(state_root),
            "--diagnosis",
            "   ",
            "--claude-executable",
            str(fake),
        ]
    )

    assert exit_code == 2
    assert not called.exists()


def test_cli_planner_failure_preserves_human_required(
    tmp_path: Path,
) -> None:
    (
        repository,
        state_root,
        task_directory,
        _state_value,
        original_plan,
    ) = _setup(tmp_path)

    called = (
        tmp_path
        / "planner-called"
    )

    fake = _write_failure_fake(
        tmp_path / "failure.py",
        called=called,
    )

    exit_code = main(
        [
            "autonomous-revise-plan",
            "--task-id",
            "revision-cli",
            "--state-root",
            str(state_root),
            "--diagnosis",
            "Human diagnosis.",
            "--claude-executable",
            str(fake),
        ]
    )

    assert exit_code == 2
    assert called.exists()

    saved = load_autonomous_state(
        task_directory
    )
    assert saved is not None

    assert saved.status == "human_required"
    assert saved.human_required_reason == (
        "development_blocked"
    )
    assert saved.last_stage_result == (
        "human_required"
    )

    assert load_plan_revision_request(
        repository
    ) is None

    assert load_pending_human_input(
        task_directory
    ) is None

    assert load_autonomous_plan(
        repository
    ) == original_plan


def test_ordinary_resume_still_refuses_human_required(
    tmp_path: Path,
) -> None:
    (
        _repository,
        state_root,
        task_directory,
        _state_value,
        _plan_value,
    ) = _setup(tmp_path)

    before = load_autonomous_state(
        task_directory
    )
    assert before is not None

    exit_code = main(
        [
            "autonomous-resume",
            "--task-id",
            "revision-cli",
            "--state-root",
            str(state_root),
        ]
    )

    assert exit_code == 3

    after = load_autonomous_state(
        task_directory
    )
    assert after is not None

    assert after.status == "human_required"
    assert after.human_required_reason == (
        "development_blocked"
    )
    assert after.segment_count == (
        before.segment_count
    )


def test_cli_help_exposes_explicit_revision_command() -> None:
    from long_agent_orchestrator.cli import build_parser

    parser = build_parser()

    arguments = parser.parse_args(
        [
            "autonomous-revise-plan",
            "--task-id",
            "task",
            "--diagnosis",
            "diagnosis",
        ]
    )

    assert arguments.command == (
        "autonomous-revise-plan"
    )
    assert arguments.diagnosis == (
        "diagnosis"
    )
