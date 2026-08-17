import json
from pathlib import Path

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanStage,
)
from long_agent_orchestrator.autonomous_runtime import (
    AutonomousInvocationContext,
)
from long_agent_orchestrator.autonomous_stage_execution import (
    StageExecutionService,
)
from long_agent_orchestrator.autonomous_state import AutonomousState
from long_agent_orchestrator.handoff_docs import (
    handoff_md_path,
)
from long_agent_orchestrator.stage_result import (
    load_stage_result,
    stage_result_path,
)
from long_agent_orchestrator.structured_finalizer import (
    StructuredFinalizerService,
    build_structured_finalizer_prompt,
    collect_structured_finalizer_evidence,
)
from long_agent_orchestrator.verification import (
    VerificationCommandResult,
    VerificationRunResult,
)


def _state(repository: Path) -> AutonomousState:
    return AutonomousState(
        task_id="task-001",
        repository_path=str(repository),
        task_description="Test structured finalizer",
        base_commit="abc123",
        plan_required=True,
        plan_revision=1,
        plan_stage_count=2,
        completed_plan_stages=0,
        current_plan_stage_id="stage-001",
        current_plan_stage_title="Inspect implementation",
    )


def _plan_stage() -> AutonomousPlanStage:
    return AutonomousPlanStage(
        stage_id="stage-001",
        title="Inspect implementation",
        objective="Produce a truthful technical handoff.",
        acceptance_criteria=[
            "The handoff reflects current evidence."
        ],
        verification_commands=[
            "uv run pytest -q"
        ],
        status="in_progress",
        attempts=1,
    )


def _verification() -> VerificationRunResult:
    return VerificationRunResult(
        schema_version=1,
        stage_id="stage-001",
        repository_path="/tmp/repository",
        started_at="2026-07-31T08:00:00+00:00",
        completed_at="2026-07-31T08:05:00+00:00",
        status="failed",
        passed=False,
        commands=(
            VerificationCommandResult(
                command="uv run pytest -q",
                executed_command="uv run pytest -q",
                status="failed",
                exit_code=1,
                stdout="",
                stderr="one test failed",
                duration_seconds=5.0,
            ),
        ),
    )


def _valid_output() -> dict[str, object]:
    """A model-authored semantic proposal (new model-facing contract)."""

    return {
        "summary": (
            "The current stage requires another development attempt."
        ),
        "sections": [
            {
                "target": "known_issues",
                "title": "Verification failure",
                "markdown": (
                    "Authoritative verification did not pass."
                ),
            }
        ],
        "acceptance_status": "incomplete",
        "acceptance_gap_reason": (
            "The external verification report failed."
        ),
        "human_request_needed": False,
    }


def _write_fake_claude(
    *,
    executable: Path,
    captured_arguments: Path,
    structured_output: object | None,
) -> None:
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
    }

    if structured_output is not None:
        payload["structured_output"] = structured_output

    executable.write_text(
        f"""#!/usr/bin/env python3
import json
import sys
from pathlib import Path

Path({str(captured_arguments)!r}).write_text(
    json.dumps(sys.argv[1:]),
    encoding="utf-8",
)

print(json.dumps({payload!r}))
""",
        encoding="utf-8",
    )
    executable.chmod(0o755)


def _create_repository(
    tmp_path: Path,
) -> tuple[
    Path,
    Path,
    dict[Path, bytes],
]:
    repository = tmp_path / "repository"
    task_directory = tmp_path / "task"

    agent_directory = repository / "docs" / "agent"
    agent_directory.mkdir(parents=True)
    task_directory.mkdir()

    files = {
        agent_directory / "TASK.md": (
            b"# Task\nInspect implementation.\n"
        ),
        agent_directory / "PLAN.json": (
            b'{"schema_version":1,"task_id":"task-001"}\n'
        ),
        agent_directory / "HANDOFF.md": (
            b"# Handoff\nExisting handoff.\n"
        ),
        agent_directory / "DECISIONS.md": (
            b"# Decisions\nExisting decision.\n"
        ),
        repository / "untracked.py": (
            b"VALUE = 1\n"
        ),
    }

    for path, content in files.items():
        path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )
        path.write_bytes(content)

    (
        task_directory / "verification-result.json"
    ).write_text(
        json.dumps(
            {
                "schema_version": 1,
                "stage_id": "stage-001",
                "status": "failed",
                "passed": False,
            }
        ),
        encoding="utf-8",
    )

    return repository, task_directory, files


def _service(
    *,
    repository: Path,
    task_directory: Path,
    fake_claude: Path,
) -> StructuredFinalizerService:
    runtime = AutonomousInvocationContext(
        task_directory=task_directory,
        repository_path=repository,
        claude_executable=str(fake_claude),
    )

    stage_execution = StageExecutionService(
        runtime=runtime,
        utc_now_iso=(
            lambda: "2026-07-31T08:06:00+00:00"
        ),
        seconds_since=lambda _value: 0.0,
        repository_latest_mtime=lambda _path: 0.0,
        development_completed=None,
    )

    return StructuredFinalizerService(
        runtime=runtime,
        stage_execution=stage_execution,
    )


def test_service_uses_unified_accounting_and_persists_documents(
    tmp_path: Path,
) -> None:
    (
        repository,
        task_directory,
        original_files,
    ) = _create_repository(tmp_path)

    captured_arguments = tmp_path / "arguments.json"
    fake_claude = tmp_path / "fake-claude.py"

    _write_fake_claude(
        executable=fake_claude,
        captured_arguments=captured_arguments,
        structured_output=_valid_output(),
    )

    state = _state(repository)

    result = _service(
        repository=repository,
        task_directory=task_directory,
        fake_claude=fake_claude,
    ).run(
        state=state,
        plan_stage=_plan_stage(),
        verification=_verification(),
        all_plan_stages_completed=False,
        max_turns=5,
        interruption_context=(
            "Previous development session reached max_turns."
        ),
        recovery_failure=None,
        updated_at="2026-07-31T08:06:00+00:00",
    )

    assert result.stage_result.is_no_marker
    assert result.stage_document is not None
    assert result.finalizer_document is not None
    assert result.finalizer_document.current_stage_acceptance_incomplete is True

    assert state.segment_count == 1
    assert state.stage_count == 0
    assert state.handoff_ready is False
    assert state.last_stage_result == "no_marker"
    assert state.last_finalizer_session_id == (
        "structured-finalizer-session"
    )
    assert state.active_call is False
    assert state.active_call_sequence == 1
    assert state.last_call_kind == "finalizer"
    assert state.budget_usage.calls == 1

    for path, expected in original_files.items():
        if path.name in {
            "HANDOFF.md",
        }:
            continue

        assert path.read_bytes() == expected

    handoff = handoff_md_path(repository).read_text(
        encoding="utf-8"
    )
    assert "## Verification" in handoff
    assert "- Passed: `false`" in handoff
    assert "Verification failure" in handoff

    loaded = load_stage_result(
        repository,
        expected_stage_number=1,
    )
    assert loaded.verification.passed is False
    assert loaded.outcome == "stage_complete"

    arguments = json.loads(
        captured_arguments.read_text(encoding="utf-8")
    )

    assert "--json-schema" in arguments
    assert "--permission-mode" in arguments
    assert "--allowedTools" in arguments

    tools_position = (
        arguments.index("--allowedTools") + 1
    )
    assert arguments[tools_position] == "Read,Glob,Grep"

    prompt = arguments[arguments.index("-p") + 1]

    assert "sections may be empty" in prompt
    assert (
        "Structured Stage Result Protocol"
        not in prompt
    )
    assert (
        "Do not reconstruct, repair, or rewrite PLAN.json."
        in prompt
    )


def test_invalid_structured_output_is_accounted_and_writes_nothing(
    tmp_path: Path,
) -> None:
    repository, task_directory, original_files = (
        _create_repository(tmp_path)
    )

    original_handoff = handoff_md_path(
        repository
    ).read_bytes()

    captured_arguments = tmp_path / "arguments-invalid.json"
    fake_claude = tmp_path / "fake-invalid.py"

    _write_fake_claude(
        executable=fake_claude,
        captured_arguments=captured_arguments,
        structured_output={
            "schema_version": 1,
            "outcome": "task_complete",
        },
    )

    state = _state(repository)

    result = _service(
        repository=repository,
        task_directory=task_directory,
        fake_claude=fake_claude,
    ).run(
        state=state,
        plan_stage=_plan_stage(),
        verification=_verification(),
        all_plan_stages_completed=False,
        max_turns=5,
        interruption_context="Previous session ended.",
        recovery_failure=None,
        updated_at="2026-07-31T08:06:00+00:00",
    )

    assert result.stage_result.is_stage_result_invalid
    assert result.stage_document is None
    assert result.finalizer_document is None

    assert state.segment_count == 1
    assert state.stage_count == 0
    assert state.handoff_ready is False
    assert state.last_stage_result == "stage_result_invalid"
    assert state.active_call is False
    assert state.last_finalizer_session_id == (
        "structured-finalizer-session"
    )
    assert state.last_error is not None
    assert "invalid structured finalizer output" in (
        state.last_error
    )

    assert handoff_md_path(
        repository
    ).read_bytes() == original_handoff
    assert stage_result_path(repository).exists() is False

    for path, expected in original_files.items():
        assert path.read_bytes() == expected


def test_missing_structured_output_is_accounted(
    tmp_path: Path,
) -> None:
    repository, task_directory, _ = _create_repository(
        tmp_path
    )

    captured_arguments = tmp_path / "arguments-missing.json"
    fake_claude = tmp_path / "fake-missing.py"

    _write_fake_claude(
        executable=fake_claude,
        captured_arguments=captured_arguments,
        structured_output=None,
    )

    state = _state(repository)

    result = _service(
        repository=repository,
        task_directory=task_directory,
        fake_claude=fake_claude,
    ).run(
        state=state,
        plan_stage=_plan_stage(),
        verification=_verification(),
        all_plan_stages_completed=False,
        max_turns=5,
        interruption_context="Previous session ended.",
        recovery_failure=None,
        updated_at="2026-07-31T08:06:00+00:00",
    )

    assert result.stage_result.is_stage_result_invalid
    assert state.segment_count == 1
    assert state.stage_count == 0
    assert state.active_call is False
    assert state.last_error == (
        "structured finalizer returned no structured_output"
    )


def test_evidence_collection_is_bounded_and_graceful(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "not-a-git-repository"
    task_directory = tmp_path / "task"

    repository.mkdir()
    task_directory.mkdir()

    evidence = collect_structured_finalizer_evidence(
        repository_path=repository,
        verification=_verification(),
    )

    assert "Evidence unavailable:" in evidence.git_status
    assert "Evidence unavailable:" in evidence.git_diff

    assert '"stage_id": "stage-001"' in (
        evidence.verification_report
    )
    assert '"passed": false' in (
        evidence.verification_report
    )
    assert '"stderr_tail": "one test failed"' in (
        evidence.verification_report
    )


def test_prompt_does_not_require_fixed_narrative_categories(
    tmp_path: Path,
) -> None:
    evidence = collect_structured_finalizer_evidence(
        repository_path=tmp_path,
        verification=_verification(),
    )

    prompt = build_structured_finalizer_prompt(
        repository_path=tmp_path,
        plan_stage=_plan_stage(),
        evidence=evidence,
        interruption_context="Previous session ended.",
        recovery_failure=None,
    )

    assert "sections may be empty" in prompt
    assert "You may omit categories" in prompt
    assert "You may use the same target more than once" in prompt
    assert (
        'acceptance_status="incomplete" and '
        "human_request_needed=true are mutually exclusive"
        in prompt
    )
    assert (
        "human_request_needed=true only for a genuine "
        "unresolved human decision, and only when authoritative "
        "external verification passed"
        in prompt
    )
    assert (
        'Set acceptance_status="incomplete" ONLY when'
        in prompt
    )
    assert (
        "acceptance gap MUST belong to the current stage"
        in prompt
    )
    assert "future PLAN stages" in prompt
    assert (
        "they do not block acceptance of the current stage"
        in prompt
    )
    assert "must provide architecture" not in prompt.lower()



def test_prompt_uses_validated_verification_object_instead_of_rereading_file(
    tmp_path: Path,
) -> None:
    repository, task_directory, _ = _create_repository(
        tmp_path
    )

    # Deliberately diverges from the validated object passed
    # into StructuredFinalizerService.run().
    (
        task_directory / "verification-result.json"
    ).write_text(
        json.dumps(
            {
                "schema_version": 1,
                "stage_id": "stage-999",
                "status": "passed",
                "passed": True,
            }
        ),
        encoding="utf-8",
    )

    captured_arguments = tmp_path / "arguments-evidence.json"
    fake_claude = tmp_path / "fake-evidence.py"

    _write_fake_claude(
        executable=fake_claude,
        captured_arguments=captured_arguments,
        structured_output=_valid_output(),
    )

    _service(
        repository=repository,
        task_directory=task_directory,
        fake_claude=fake_claude,
    ).run(
        state=_state(repository),
        plan_stage=_plan_stage(),
        verification=_verification(),
        all_plan_stages_completed=False,
        max_turns=5,
        interruption_context="Previous session ended.",
        recovery_failure=None,
        updated_at="2026-07-31T08:06:00+00:00",
    )

    arguments = json.loads(
        captured_arguments.read_text(encoding="utf-8")
    )
    prompt = arguments[arguments.index("-p") + 1]

    assert '"stage_id": "stage-001"' in prompt
    assert '"passed": false' in prompt
    assert "stage-999" not in prompt



def test_human_request_is_rejected_when_external_verification_failed(
    tmp_path: Path,
) -> None:
    repository, task_directory, _ = _create_repository(
        tmp_path
    )

    original_handoff = handoff_md_path(
        repository
    ).read_bytes()

    output = _valid_output()
    output["acceptance_status"] = "satisfied"
    del output["acceptance_gap_reason"]
    output["human_request_needed"] = True
    output["human_request"] = {
        "question": "Which fallback should be used?",
        "recommendation": "Use the safer fallback.",
        "fallback": "Pause before changing behavior.",
    }

    captured_arguments = (
        tmp_path / "arguments-human-request.json"
    )
    fake_claude = tmp_path / "fake-human-request.py"

    _write_fake_claude(
        executable=fake_claude,
        captured_arguments=captured_arguments,
        structured_output=output,
    )

    state = _state(repository)

    result = _service(
        repository=repository,
        task_directory=task_directory,
        fake_claude=fake_claude,
    ).run(
        state=state,
        plan_stage=_plan_stage(),
        verification=_verification(),
        all_plan_stages_completed=False,
        max_turns=5,
        interruption_context="Previous session ended.",
        recovery_failure=None,
        updated_at="2026-07-31T08:06:00+00:00",
    )

    assert result.stage_result.is_stage_result_invalid
    assert result.stage_document is None
    assert state.stage_count == 0
    assert state.handoff_ready is False
    assert state.last_error is not None
    assert (
        "requires passed external verification"
        in state.last_error
    )

    assert handoff_md_path(
        repository
    ).read_bytes() == original_handoff
    assert stage_result_path(repository).exists() is False


def test_prompt_documents_human_request_semantics_without_json_null(
    tmp_path: Path,
) -> None:
    evidence = collect_structured_finalizer_evidence(
        repository_path=tmp_path,
        verification=_verification(),
    )

    prompt = build_structured_finalizer_prompt(
        repository_path=tmp_path,
        plan_stage=_plan_stage(),
        evidence=evidence,
        interruption_context="Previous session ended.",
        recovery_failure=None,
    )

    # The semantic proposal contract never demands JSON null: optional
    # fields are omitted or left empty instead.
    assert (
        "You never need to emit JSON null values in this "
        "contract"
        in prompt
    )
    assert '"human_request": null' not in prompt
    assert "required TOP-LEVEL FIELD" not in prompt

    # The no-decision representation is a plain boolean plus omitted
    # fields, and placeholder sentinel text stays forbidden.
    assert (
        "When human_request_needed=false, omit the "
        "human_request fields entirely"
        in prompt
    )
    assert (
        "placeholder sentinel strings"
        in prompt
    )
    assert '"None"' in prompt
    assert '"N/A"' in prompt

    # Semantic coupling: an incomplete current stage excludes a human
    # request, and a satisfied verdict excludes an invented gap.
    assert (
        'When acceptance_status="incomplete", '
        "acceptance_gap_reason "
        "MUST be a specific non-empty explanation"
        in prompt
    )
    assert (
        'When acceptance_status="satisfied", omit '
        "acceptance_gap_reason entirely"
        in prompt
    )


def test_prompt_includes_protocol_correction_section(
    tmp_path: Path,
) -> None:
    evidence = collect_structured_finalizer_evidence(
        repository_path=tmp_path,
        verification=_verification(),
    )

    prompt = build_structured_finalizer_prompt(
        repository_path=tmp_path,
        plan_stage=_plan_stage(),
        evidence=evidence,
        interruption_context="Previous session ended.",
        recovery_failure=(
            "invalid structured finalizer output: "
            "human_request must be null when "
            "current_stage_acceptance_incomplete is true"
        ),
        protocol_correction_error=(
            "human_request must be null when "
            "current_stage_acceptance_incomplete is true"
        ),
    )

    assert "## Structured protocol correction" in prompt
    assert "Previous structured output was rejected:" in prompt
    assert (
        "human_request must be null when "
        "current_stage_acceptance_incomplete is true"
        in prompt
    )
    assert (
        "protocol correction, not development"
        in prompt.lower()
    )
    assert (
        "Use the authoritative external verification evidence "
        "exactly as-is"
        in prompt
    )
    assert "do not modify any product file" in prompt.lower()
    assert (
        "Do not reinterpret a failing verification result into "
        "success merely to satisfy the schema"
        in prompt
    )


def test_prompt_omits_protocol_correction_section_by_default(
    tmp_path: Path,
) -> None:
    evidence = collect_structured_finalizer_evidence(
        repository_path=tmp_path,
        verification=_verification(),
    )

    prompt = build_structured_finalizer_prompt(
        repository_path=tmp_path,
        plan_stage=_plan_stage(),
        evidence=evidence,
        interruption_context="Previous session ended.",
        recovery_failure=None,
    )

    assert "## Structured protocol correction" not in prompt
    assert "Previous structured output was rejected:" not in prompt
