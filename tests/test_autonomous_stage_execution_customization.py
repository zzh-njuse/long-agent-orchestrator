import json
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from long_agent_orchestrator.autonomous_environment_capabilities import (
    EnvironmentCapabilitySnapshot,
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
from long_agent_orchestrator.budget import BudgetUsage
from long_agent_orchestrator.budgeted_claude_runner import (
    BudgetedRunResult,
)
from long_agent_orchestrator.stage_result import (
    StageResultDocument,
    VerificationResult,
)
from long_agent_orchestrator.stage_runner import (
    STAGE_COMPLETE_RESULT,
    StageResult,
)


def _write_fake_claude(
    *,
    executable: Path,
    captured_arguments: Path,
) -> None:
    payload = {
        "is_error": False,
        "terminal_reason": "completed",
        "subtype": "success",
        "session_id": "read-only-finalizer-session",
        "num_turns": 2,
        "total_cost_usd": 0.01,
        "usage": {
            "input_tokens": 100,
            "output_tokens": 50,
        },
        "structured_output": {
            "status": "ok",
        },
        "result": "structured result returned",
    }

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


def _state(repository: Path) -> AutonomousState:
    return AutonomousState(
        task_id="custom-stage-execution",
        repository_path=str(repository),
        task_description="Test customizable Claude invocation.",
        base_commit="abc123",
        plan_required=True,
        current_plan_stage_id="stage-001",
        current_plan_stage_title="Inspect current work",
    )


def test_custom_outcome_resolver_keeps_call_accounting(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    task_directory = tmp_path / "task"
    repository.mkdir()
    task_directory.mkdir()

    captured_arguments = tmp_path / "arguments.json"
    fake_claude = tmp_path / "fake-claude.py"

    _write_fake_claude(
        executable=fake_claude,
        captured_arguments=captured_arguments,
    )

    service = StageExecutionService(
        runtime=AutonomousInvocationContext(
            task_directory=task_directory,
            repository_path=repository,
            claude_executable=str(fake_claude),
        ),
        utc_now_iso=(
            lambda: "2026-07-31T09:00:00+00:00"
        ),
        seconds_since=lambda _value: 0.0,
        repository_latest_mtime=lambda _path: 0.0,
        development_completed=None,
    )

    resolved_document = StageResultDocument(
        schema_version=1,
        stage_number=1,
        outcome="stage_complete",
        summary="Controller resolved the structured output.",
        verification=VerificationResult(
            passed=False,
            commands=["external verification"],
        ),
        human_request=None,
    )

    seen_outcomes: list[BudgetedRunResult] = []

    def resolve_outcome(
        outcome: BudgetedRunResult,
    ) -> tuple[
        StageResult,
        StageResultDocument | None,
        str | None,
        str | None,
    ]:
        seen_outcomes.append(outcome)

        assert outcome.result.structured_output == {
            "status": "ok"
        }

        return (
            STAGE_COMPLETE_RESULT,
            resolved_document,
            None,
            None,
        )

    state, result, document, outcome = service.run(
        state=_state(repository),
        max_turns=5,
        prompt="Return structured read-only analysis.",
        resume_session_id=None,
        is_new_session=True,
        call_kind="finalizer",
        json_schema={
            "type": "object",
            "additionalProperties": False,
            "required": ["status"],
            "properties": {
                "status": {
                    "type": "string",
                }
            },
        },
        permission_mode="default",
        allowed_tools=(
            "Read",
            "Glob",
            "Grep",
        ),
        append_stage_result_contract=False,
        node_name="structured_finalizer",
        outcome_resolver=resolve_outcome,
    )

    assert result is STAGE_COMPLETE_RESULT
    assert document is resolved_document
    assert outcome is seen_outcomes[0]

    assert state.segment_count == 1
    assert state.stage_count == 1
    assert state.session_generation == 1
    assert state.handoff_ready is True
    assert state.last_stage_result == "stage_complete"
    assert state.last_finalizer_session_id == (
        "read-only-finalizer-session"
    )
    assert state.active_call is False
    assert state.active_call_sequence == 1
    assert state.last_call_kind == "finalizer"
    assert state.budget_usage.calls == 1

    assert (
        repository / "docs" / "agent" / "STAGE_RESULT.json"
    ).exists() is False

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

    assert "Return structured read-only analysis." in prompt
    assert (
        "Structured Stage Result Protocol"
        not in prompt
    )
    assert (
        "Before sending your final response"
        not in prompt
    )



def test_custom_outcome_resolver_exception_clears_active_call(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    task_directory = tmp_path / "task"
    repository.mkdir()
    task_directory.mkdir()

    captured_arguments = tmp_path / "arguments-error.json"
    fake_claude = tmp_path / "fake-error.py"

    _write_fake_claude(
        executable=fake_claude,
        captured_arguments=captured_arguments,
    )

    service = StageExecutionService(
        runtime=AutonomousInvocationContext(
            task_directory=task_directory,
            repository_path=repository,
            claude_executable=str(fake_claude),
        ),
        utc_now_iso=(
            lambda: "2026-07-31T09:00:00+00:00"
        ),
        seconds_since=lambda _value: 0.0,
        repository_latest_mtime=lambda _path: 0.0,
        development_completed=None,
    )

    def explode(
        _outcome: BudgetedRunResult,
    ) -> tuple[
        StageResult,
        StageResultDocument | None,
        str | None,
        str | None,
    ]:
        raise RuntimeError("resolver exploded")

    with pytest.raises(
        RuntimeError,
        match="resolver exploded",
    ):
        service.run(
            state=_state(repository),
            max_turns=5,
            prompt="Return structured output.",
            is_new_session=True,
            call_kind="finalizer",
            json_schema={
                "type": "object",
            },
            permission_mode="default",
            allowed_tools=("Read",),
            append_stage_result_contract=False,
            node_name="structured_finalizer",
            outcome_resolver=explode,
        )

    saved = load_autonomous_state(task_directory)
    assert saved is not None

    assert saved.active_call is False
    assert saved.active_call_pid is None
    assert saved.active_call_kind is None
    assert saved.orchestrator_pid is None
    assert saved.status == "blocked"
    assert saved.failure_kind == "process_error"
    assert saved.last_stage_result == (
        "error:process_error"
    )
    assert saved.last_call_kind == "finalizer"

    provenance = saved.failure_signal_provenance
    assert provenance is not None
    assert provenance.signal == "process_error"
    assert provenance.producer_domain == "stage_outcome_resolver"
    assert provenance.cause == "outcome_resolution_exception"
    assert provenance.call_kind == "finalizer"
    assert provenance.runner_subtype is None


def test_invocation_exception_records_typed_provenance(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    task_directory = tmp_path / "task"
    repository.mkdir()
    task_directory.mkdir()

    class RaisingRunner:
        def run(
            self,
            *_args: object,
            **_kwargs: object,
        ) -> object:
            raise RuntimeError("runner boundary exploded")

    runtime = cast(
        AutonomousInvocationContext,
        SimpleNamespace(
            task_directory=task_directory,
            repository_path=repository,
            claude_executable="fake-claude",
            probe_environment_capabilities=lambda: (
                EnvironmentCapabilitySnapshot(
                    probe_status="success",
                )
            ),
            create_runner=lambda _state: RaisingRunner(),
            create_context_monitor=lambda _state: None,
        ),
    )

    service = StageExecutionService(
        runtime=runtime,
        utc_now_iso=(
            lambda: "2026-08-24T09:00:00+00:00"
        ),
        seconds_since=lambda _value: 0.0,
        repository_latest_mtime=lambda _path: 0.0,
        development_completed=None,
    )

    with pytest.raises(
        RuntimeError,
        match="runner boundary exploded",
    ):
        service.run(
            state=_state(repository),
            max_turns=5,
            prompt="Run development.",
            call_kind="development",
            require_stage_result_update=False,
        )

    saved = load_autonomous_state(task_directory)
    assert saved is not None
    assert saved.status == "blocked"
    assert saved.failure_kind == "process_error"
    assert saved.last_stage_result == "error:process_error"
    assert saved.last_call_kind == "development"
    assert saved.active_call is False

    provenance = saved.failure_signal_provenance
    assert provenance is not None
    assert provenance.signal == "process_error"
    assert provenance.producer_domain == "autonomous_invocation"
    assert provenance.cause == "invocation_exception"
    assert provenance.call_kind == "development"
    assert provenance.runner_subtype is None

    assert saved.budget_usage == BudgetUsage()
