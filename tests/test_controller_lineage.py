"""Controller protocol-lineage observability tests.

Covers the diagnostic lineage seam that links persisted protocol
results back to the exact existing ``run_id`` / run log / events
NDJSON that produced them, at the model-backed protocol boundaries
MB-003 / MB-006 / MB-007 / MB-008 / MB-009 / MB-010.

Lineage is diagnostic only: every test here also asserts that the
authority path (protocol outcome, persisted documents, state
transitions) is unchanged by lineage success or failure.
"""

from __future__ import annotations

import json
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

import long_agent_orchestrator.controller_lineage as controller_lineage_module
import long_agent_orchestrator.phase_b_auditor_turn_service as turn_module
import long_agent_orchestrator.phase_b_final_verdict_service as verdict_module
import long_agent_orchestrator.structured_finalizer as finalizer_module
from long_agent_orchestrator.audit_result import AuditResultDocument
from long_agent_orchestrator.audit_result_canonicalization import (
    SemanticVerdictProposalSchemaError,
)
from long_agent_orchestrator.audit_runtime import (
    audit_cycle_directory,
    create_audit_context,
)
from long_agent_orchestrator.autonomous_invocation import (
    AutonomousInvocationService,
)
from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanStage,
    save_autonomous_plan,
)
from long_agent_orchestrator.autonomous_runtime import (
    AutonomousInvocationContext,
)
from long_agent_orchestrator.autonomous_stage_execution import (
    StageExecutionService,
)
from long_agent_orchestrator.autonomous_state import AutonomousState
from long_agent_orchestrator.controller_lineage import (
    CONTROLLER_LINEAGE_SCHEMA_VERSION,
    ERROR_FAMILY_CANONICAL_DOCUMENT,
    ERROR_FAMILY_MISSING_STRUCTURED_OUTPUT,
    ERROR_FAMILY_PROPOSAL_SCHEMA,
    ERROR_FAMILY_PROPOSAL_SEMANTIC,
    EVENT_CANONICAL_DOCUMENT_REJECTED,
    EVENT_CANONICALIZATION_SUCCEEDED,
    EVENT_PROPOSAL_REJECTED,
    EVENT_PROTOCOL_PERSISTED,
    EVENT_PROVIDER_STRUCTURED_OUTPUT_EXHAUSTED,
    MAX_LINEAGE_WARNING_CHARACTERS,
    append_controller_lineage_event,
    bound_error_detail,
    build_controller_lineage_event,
    canonical_protocol_digest,
    controller_protocol_events_path,
    events_log_path_for_run_log,
    read_controller_lineage_events,
    run_id_from_run_log_path,
    run_linkage_fields,
)
from long_agent_orchestrator.finalizer_result import (
    FinalizerResultSchemaError,
)
from long_agent_orchestrator.handoff_docs import handoff_md_path
from long_agent_orchestrator.phase_b_product_view import (
    PhaseBProductView,
)
from long_agent_orchestrator.repair_plan_application import (
    repair_plan_proposal_digest,
)
from long_agent_orchestrator.repair_request import (
    RepairRequestBlocker,
    RepairRequestDocument,
    repair_request_path,
)
from long_agent_orchestrator.requirement_revision import (
    create_requirement_revision,
)
from long_agent_orchestrator.stage_result import stage_result_path
from long_agent_orchestrator.structured_finalizer import (
    STRUCTURED_OUTPUT_RETRY_EXHAUSTED_TERMINAL_REASON,
    StructuredFinalizerService,
    _finalizer_document_digest,
)
from long_agent_orchestrator.verification import (
    VerificationCommandResult,
    VerificationRunResult,
)

# ══════════════════════════════════════════════════════════════════
# Shared helpers
# ══════════════════════════════════════════════════════════════════


def _lineage_events(
    task_directory: Path,
) -> list[dict[str, Any]]:
    return read_controller_lineage_events(task_directory)


def _write_fake_run_log(
    task_directory: Path,
    *,
    structured_output: object = None,
    with_events_log: bool = True,
) -> Path:
    """Create a real-looking run log pair inside ``logs/``.

    The file names use the exact ``RunLogger`` convention so the
    lineage helpers can parse the existing ``run_id`` back out.
    """

    logs = task_directory / "logs"
    logs.mkdir(parents=True, exist_ok=True)

    run_id = uuid.uuid4().hex
    base = f"20260817T000000.000000Z_{run_id}"

    record: dict[str, object] = {
        "schema_version": 1,
        "run_id": run_id,
        "created_at_utc": "2026-08-17T00:00:00+00:00",
        "task_id": "task-1",
        "node_name": "unit-test",
        "metadata": {},
        "result": {
            "exit_code": 0,
            "structured_output": structured_output,
        },
    }

    json_path = logs / f"{base}.json"
    json_path.write_text(
        json.dumps(record, ensure_ascii=False),
        encoding="utf-8",
    )

    if with_events_log:
        events_path = logs / f"{base}.events.ndjson"
        events_path.write_text(
            '{"type":"system","subtype":"init"}\n',
            encoding="utf-8",
        )

    return json_path


class _LoggedFakeInvocation:
    """Fake invocation wrapper whose outcome carries a real log_path."""

    def __init__(
        self,
        *,
        task_directory: Path,
        repository_path: Path,
        structured_output: object,
        success: bool = True,
        with_events_log: bool = True,
    ) -> None:
        self.runtime = AutonomousInvocationContext(
            task_directory=task_directory,
            repository_path=repository_path,
            claude_executable="fake-claude",
        )

        self.log_path = _write_fake_run_log(
            task_directory,
            structured_output=structured_output,
            with_events_log=with_events_log,
        )

        self.structured_output = structured_output
        self.success = success
        self.calls: list[dict[str, Any]] = []

    def run(self, **kwargs: Any) -> object:
        self.calls.append(dict(kwargs))

        model_result = SimpleNamespace(
            success=self.success,
            structured_output=self.structured_output,
            terminal_reason=None if self.success else "api_error",
            failure_kind=None if self.success else "api_error",
        )

        return SimpleNamespace(
            state=kwargs["state"],
            outcome=SimpleNamespace(
                result=model_result,
                log_path=self.log_path,
            ),
        )


# ══════════════════════════════════════════════════════════════════
# Unit: identifier reuse, digests, append/read mechanics
# ══════════════════════════════════════════════════════════════════


def test_run_id_is_reused_from_run_log_filename_not_minted(
    tmp_path: Path,
) -> None:
    run_id = uuid.uuid4().hex
    log_path = tmp_path / "logs" / f"20260817T060606.123456Z_{run_id}.json"

    assert run_id_from_run_log_path(log_path) == run_id

    # Lineage never guesses an identifier for foreign file names.
    assert run_id_from_run_log_path(tmp_path / "logs" / "not-a-run-log.json") is None
    assert (
        run_id_from_run_log_path(tmp_path / "logs" / "20260817T060606.123456Z_short.json") is None
    )


def test_run_linkage_fields_point_at_run_json_and_events_only_when_present(
    tmp_path: Path,
) -> None:
    log_path = _write_fake_run_log(
        tmp_path,
        with_events_log=True,
    )

    fields = run_linkage_fields(log_path)

    assert fields["run_log_path"] == str(log_path)
    assert fields["run_id"] == run_id_from_run_log_path(log_path)

    events_path = events_log_path_for_run_log(log_path)
    assert fields["events_log_path"] == str(events_path)
    assert events_path.is_file()

    # Without a streamed events file the pointer is simply absent.
    lonely = _write_fake_run_log(
        tmp_path,
        with_events_log=False,
    )
    assert "events_log_path" not in run_linkage_fields(lonely)

    assert run_linkage_fields(None) == {}


def test_canonical_digest_is_deterministic_and_meaningful() -> None:
    payload: dict[str, object] = {
        "summary": "Same semantics.",
        "flags": {"b": 1, "a": 2},
    }

    first = canonical_protocol_digest(payload)
    second = canonical_protocol_digest(payload)

    assert first == second
    assert len(first) == 64

    changed = dict(payload)
    changed["summary"] = "Different semantics."

    assert canonical_protocol_digest(changed) != first


def test_error_detail_is_bounded() -> None:
    huge = "x" * 10_000

    bounded = bound_error_detail(huge)

    assert bounded is not None
    assert len(bounded) == 500
    assert bound_error_detail(None) is None
    assert bound_error_detail("   ") is None


def test_builder_omits_null_and_blank_but_keeps_falsy_values() -> None:
    event = build_controller_lineage_event(
        task_id="task-1",
        error_detail=None,
        blank="",
        flag=False,
        count=0,
    )

    assert event["schema_version"] == CONTROLLER_LINEAGE_SCHEMA_VERSION
    assert "timestamp" in event
    assert "error_detail" not in event
    assert "blank" not in event
    assert event["flag"] is False
    assert event["count"] == 0


def test_multiple_appended_events_are_valid_ndjson(
    tmp_path: Path,
) -> None:
    for index in range(5):
        append_controller_lineage_event(
            tmp_path,
            build_controller_lineage_event(
                task_id="task-1",
                event_kind=EVENT_PROTOCOL_PERSISTED,
                sequence=index,
            ),
        )

    path = controller_protocol_events_path(tmp_path)

    lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    assert len(lines) == 5

    parsed = [json.loads(line) for line in lines]

    assert [event["sequence"] for event in parsed] == [0, 1, 2, 3, 4]


def test_malformed_lineage_file_is_diagnostic_only(
    tmp_path: Path,
) -> None:
    path = controller_protocol_events_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    # A valid record, a torn partial record (crash mid-write), a
    # non-JSON line, and a blank line.
    path.write_text(
        json.dumps({"schema_version": 1, "task_id": "task-1"})
        + "\n"
        + '{"schema_version": 1, "task_id": "tor\n'
        + "not-json-at-all\n"
        + "\n",
        encoding="utf-8",
    )

    events = read_controller_lineage_events(tmp_path)

    assert len(events) == 1
    assert events[0]["task_id"] == "task-1"

    # Appending after damage still works and never repairs or rewrites
    # the partial line: diagnostics never become a replay authority.
    append_controller_lineage_event(
        tmp_path,
        build_controller_lineage_event(
            task_id="task-1",
            event_kind=EVENT_PROPOSAL_REJECTED,
        ),
    )

    reparsed = read_controller_lineage_events(tmp_path)

    assert len(reparsed) == 2
    assert reparsed[1]["event_kind"] == EVENT_PROPOSAL_REJECTED


def test_reader_filters_by_existing_lineage_spine(
    tmp_path: Path,
) -> None:
    append_controller_lineage_event(
        tmp_path,
        build_controller_lineage_event(
            task_id="task-1",
            run_id="a" * 32,
            node_name="structured_finalizer",
            call_kind="finalizer",
            active_call_sequence=7,
        ),
    )
    append_controller_lineage_event(
        tmp_path,
        build_controller_lineage_event(
            task_id="task-1",
            run_id="b" * 32,
            node_name="task_audit_phase_a",
            call_kind="task_audit_phase_a",
            active_call_sequence=8,
        ),
    )

    assert len(read_controller_lineage_events(tmp_path)) == 2
    assert len(_lineage_events(tmp_path)) == 2

    by_run = read_controller_lineage_events(
        tmp_path,
        run_id="b" * 32,
    )
    assert len(by_run) == 1
    assert by_run[0]["node_name"] == "task_audit_phase_a"

    by_node = read_controller_lineage_events(
        tmp_path,
        node_name="structured_finalizer",
    )
    assert len(by_node) == 1

    by_sequence = read_controller_lineage_events(
        tmp_path,
        active_call_sequence=8,
    )
    assert len(by_sequence) == 1


def test_concurrent_appends_never_interleave_records(
    tmp_path: Path,
) -> None:
    thread_count = 8
    appends_per_thread = 25

    def worker(index: int) -> None:
        for counter in range(appends_per_thread):
            append_controller_lineage_event(
                tmp_path,
                build_controller_lineage_event(
                    task_id="task-1",
                    worker=index,
                    counter=counter,
                ),
            )

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(thread_count)]

    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    path = controller_protocol_events_path(tmp_path)

    lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    # Every line is one whole valid JSON object: no torn writes.
    parsed = [json.loads(line) for line in lines]

    assert len(parsed) == thread_count * appends_per_thread

    seen = {(event["worker"], event["counter"]) for event in parsed}
    assert len(seen) == thread_count * appends_per_thread


def test_append_fails_open_without_raising(
    tmp_path: Path,
) -> None:
    # Block the lineage target with a directory: os.open must fail.
    path = controller_protocol_events_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.mkdir()

    result = append_controller_lineage_event(
        tmp_path,
        build_controller_lineage_event(
            task_id="task-1",
            event_kind=EVENT_PROTOCOL_PERSISTED,
        ),
    )

    assert result is None


def test_no_preexisting_lineage_file_is_required(
    tmp_path: Path,
) -> None:
    # A task directory that predates lineage (no migration) reads as
    # empty and appends without any setup.
    assert read_controller_lineage_events(tmp_path) == []

    returned = append_controller_lineage_event(
        tmp_path,
        build_controller_lineage_event(task_id="task-1"),
    )

    assert returned == controller_protocol_events_path(tmp_path)
    assert len(read_controller_lineage_events(tmp_path)) == 1


def _blocked_lineage_directory(
    tmp_path: Path,
) -> None:
    """Block the lineage target with a directory: os.open must fail."""

    path = controller_protocol_events_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.mkdir()


def test_append_failure_emits_one_bounded_stderr_warning(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _blocked_lineage_directory(tmp_path)

    result = append_controller_lineage_event(
        tmp_path,
        build_controller_lineage_event(
            task_id="task-1",
            event_kind=EVENT_PROTOCOL_PERSISTED,
        ),
    )

    # Still fail-open: no exception escapes, no path is returned.
    assert result is None

    stderr = capsys.readouterr().err

    warning_lines = [
        line
        for line in stderr.splitlines()
        if "controller lineage append failed"
        in line
    ]

    # Exactly one visible, bounded diagnostic line — never a record in
    # the lineage channel itself.
    assert len(warning_lines) == 1

    warning = warning_lines[0]

    assert "diagnostic only" in warning
    assert (
        len(warning)
        <= MAX_LINEAGE_WARNING_CHARACTERS
    )


def test_append_failure_warning_never_writes_lineage(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _blocked_lineage_directory(tmp_path)

    append_controller_lineage_event(
        tmp_path,
        build_controller_lineage_event(task_id="task-1"),
    )

    # No recursion: the warning never attempts another lineage write,
    # so a failing append still leaves the diagnostic channel as the
    # only output and the lineage reader empty.
    assert read_controller_lineage_events(tmp_path) == []

    stderr = capsys.readouterr().err

    assert stderr.count(
        "controller lineage append failed"
    ) == 1


def test_append_failure_warning_is_bounded_for_huge_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _blocked_lineage_directory(tmp_path)

    def exploding_path(
        task_directory: Path,
    ) -> Path:
        raise OSError("x" * 10_000)

    monkeypatch.setattr(
        controller_lineage_module,
        "controller_protocol_events_path",
        exploding_path,
    )

    result = append_controller_lineage_event(
        tmp_path,
        build_controller_lineage_event(task_id="task-1"),
    )

    assert result is None

    stderr_lines = capsys.readouterr().err.splitlines()

    assert len(stderr_lines) == 1
    assert (
        len(stderr_lines[0])
        <= MAX_LINEAGE_WARNING_CHARACTERS
    )


def test_successful_append_emits_no_warning(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    returned = append_controller_lineage_event(
        tmp_path,
        build_controller_lineage_event(task_id="task-1"),
    )

    assert returned == controller_protocol_events_path(tmp_path)
    assert capsys.readouterr().err == ""


# ══════════════════════════════════════════════════════════════════
# MB-003: structured finalizer boundary (real runner logging)
# ══════════════════════════════════════════════════════════════════


def _finalizer_state(repository: Path) -> AutonomousState:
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


def _finalizer_plan_stage() -> AutonomousPlanStage:
    return AutonomousPlanStage(
        stage_id="stage-001",
        title="Inspect implementation",
        objective="Produce a truthful technical handoff.",
        acceptance_criteria=["The handoff reflects current evidence."],
        verification_commands=["uv run pytest -q"],
        status="in_progress",
        attempts=1,
    )


def _finalizer_verification(
    *,
    passed: bool,
) -> VerificationRunResult:
    return VerificationRunResult(
        schema_version=1,
        stage_id="stage-001",
        repository_path="/tmp/repository",
        started_at="2026-08-17T08:00:00+00:00",
        completed_at="2026-08-17T08:05:00+00:00",
        status="passed" if passed else "failed",
        passed=passed,
        commands=(
            VerificationCommandResult(
                command="uv run pytest -q",
                executed_command="uv run pytest -q",
                status="passed" if passed else "failed",
                exit_code=0 if passed else 1,
                stdout="",
                stderr="" if passed else "one test failed",
                duration_seconds=5.0,
            ),
        ),
    )


def _satisfied_proposal() -> dict[str, object]:
    return {
        "summary": (
            "The current persistent-plan stage objective is met and "
            "the external verification report passed."
        ),
        "sections": [],
        "acceptance_status": "satisfied",
        "human_request_needed": False,
    }


def _incomplete_proposal() -> dict[str, object]:
    return {
        "summary": ("The current stage requires another development attempt."),
        "sections": [
            {
                "target": "known_issues",
                "title": "Verification failure",
                "markdown": ("Authoritative verification did not pass."),
            }
        ],
        "acceptance_status": "incomplete",
        "acceptance_gap_reason": ("The external verification report failed."),
        "human_request_needed": False,
    }


def _write_finalizer_fake_claude(
    *,
    executable: Path,
    structured_output: object | None,
    exhausted: bool = False,
) -> None:
    payload: dict[str, object] = {
        "is_error": exhausted,
        "terminal_reason": (
            STRUCTURED_OUTPUT_RETRY_EXHAUSTED_TERMINAL_REASON if exhausted else "completed"
        ),
        "subtype": ("error_structured_output" if exhausted else "success"),
        "session_id": "finalizer-session",
        "num_turns": 2,
        "total_cost_usd": 0.01,
        "usage": {"input_tokens": 100, "output_tokens": 50},
        "result": "completed",
    }

    if structured_output is not None:
        payload["structured_output"] = structured_output

    executable.write_text(
        "#!/usr/bin/env python3\n"
        "import json\n"
        f"print(json.dumps({payload!r}))\n" + ("import sys; sys.exit(2)\n" if exhausted else ""),
        encoding="utf-8",
    )
    executable.chmod(0o755)


def _finalizer_repository(
    tmp_path: Path,
) -> tuple[Path, Path]:
    repository = tmp_path / "repository"
    task_directory = tmp_path / "task"

    agent_directory = repository / "docs" / "agent"
    agent_directory.mkdir(parents=True)
    task_directory.mkdir()

    (agent_directory / "TASK.md").write_text(
        "# Task\nInspect implementation.\n",
        encoding="utf-8",
    )
    (agent_directory / "PLAN.json").write_text(
        '{"schema_version":1,"task_id":"task-001"}\n',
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

    (task_directory / "verification-result.json").write_text(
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

    return repository, task_directory


def _finalizer_service(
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
        utc_now_iso=lambda: "2026-08-17T08:06:00+00:00",
        seconds_since=lambda _value: 0.0,
        repository_latest_mtime=lambda _path: 0.0,
        development_completed=None,
    )

    return StructuredFinalizerService(
        runtime=runtime,
        stage_execution=stage_execution,
    )


def _run_finalizer(
    tmp_path: Path,
    *,
    structured_output: object | None,
    passed: bool = True,
    exhausted: bool = False,
) -> tuple[
    Path,
    Path,
    object,
]:
    repository, task_directory = _finalizer_repository(tmp_path)

    fake_claude = tmp_path / "fake-claude.py"
    _write_finalizer_fake_claude(
        executable=fake_claude,
        structured_output=structured_output,
        exhausted=exhausted,
    )

    result = _finalizer_service(
        repository=repository,
        task_directory=task_directory,
        fake_claude=fake_claude,
    ).run(
        state=_finalizer_state(repository),
        plan_stage=_finalizer_plan_stage(),
        verification=_finalizer_verification(passed=passed),
        all_plan_stages_completed=False,
        max_turns=5,
        interruption_context="Previous session ended.",
        recovery_failure=None,
        updated_at="2026-08-17T08:06:00+00:00",
    )

    return repository, task_directory, result


def test_finalizer_satisfied_proposal_lineage_links_run_to_persistence(
    tmp_path: Path,
) -> None:
    repository, task_directory, result = _run_finalizer(
        tmp_path,
        structured_output=_satisfied_proposal(),
        passed=True,
    )

    assert result.stage_result.is_stage_complete

    events = _lineage_events(task_directory)

    assert len(events) == 1
    event = events[0]

    assert event["event_kind"] == EVENT_PROTOCOL_PERSISTED
    assert event["task_id"] == "task-001"
    assert event["node_name"] == "structured_finalizer"
    assert event["call_kind"] == "finalizer"
    assert event["stage_id"] == "stage-001"
    assert event["active_call_sequence"] == 1
    assert event["proposal_type"] == "FinalizerSemanticProposal"
    assert event["canonical_protocol_type"] == "FinalizerResultDocument"
    assert event["acceptance_status"] == "satisfied"
    assert event["stage_result"] == "stage_complete"
    assert event["source_status"] == "running"
    assert event["target_status"] == "paused"

    # Persistence targets point at the authoritative artifacts.
    assert event["persistence_targets"] == [
        "docs/agent/HANDOFF.md",
        "docs/agent/STAGE_RESULT.json",
    ]
    assert handoff_md_path(repository).is_file()
    assert stage_result_path(repository).is_file()

    # The digest identifies the exact canonical document produced.
    assert event["canonical_digest"] == _finalizer_document_digest(
        result.finalizer_document,
    )

    # The run_id is the one inside the existing run log, not a new ID.
    run_record = json.loads(Path(event["run_log_path"]).read_text(encoding="utf-8"))

    assert event["run_id"] == run_record["run_id"]

    # The run log path is the real finalizer run JSON.
    assert Path(event["run_log_path"]).is_file()
    assert Path(event["run_log_path"]).name.endswith(".json")
    assert "logs" in Path(event["run_log_path"]).parts

    # The streamed raw events NDJSON is linked when it exists.
    events_log = Path(event["events_log_path"])
    assert events_log.is_file()
    assert events_log.name.endswith(".events.ndjson")


def test_finalizer_accepted_proposal_stays_recoverable_from_run_log(
    tmp_path: Path,
) -> None:
    _repository, task_directory, _result = _run_finalizer(
        tmp_path,
        structured_output=_incomplete_proposal(),
        passed=False,
    )

    event = _lineage_events(task_directory)[0]

    run_record = json.loads(Path(event["run_log_path"]).read_text(encoding="utf-8"))

    structured_output = run_record["result"]["structured_output"]

    # The full accepted semantic proposal remains in the run log.
    assert structured_output["acceptance_status"] == "incomplete"
    assert structured_output["acceptance_gap_reason"] == "The external verification report failed."
    assert structured_output["sections"][0]["markdown"] == (
        "Authoritative verification did not pass."
    )

    # ...and lineage does NOT duplicate that payload: neither the
    # narrative summary nor section content appears in the event.
    serialized = json.dumps(event, ensure_ascii=False)

    assert "another development attempt" not in serialized
    assert "Authoritative verification did not pass." not in serialized
    assert "sections" not in serialized


def test_finalizer_incomplete_proposal_produces_lineage_event(
    tmp_path: Path,
) -> None:
    _repository, task_directory, result = _run_finalizer(
        tmp_path,
        structured_output=_incomplete_proposal(),
        passed=False,
    )

    assert result.stage_result.is_no_marker

    event = _lineage_events(task_directory)[0]

    assert event["event_kind"] == EVENT_PROTOCOL_PERSISTED
    assert event["acceptance_status"] == "incomplete"
    assert event["stage_result"] == "no_marker"
    assert event["target_status"] == "paused"
    # Incomplete acceptance still persisted both artifacts first.
    assert event["persistence_targets"] == [
        "docs/agent/HANDOFF.md",
        "docs/agent/STAGE_RESULT.json",
    ]


def test_finalizer_semantic_rejection_records_exact_controller_reason(
    tmp_path: Path,
) -> None:
    # A human request proposed while authoritative verification
    # failed: an exact Controller-side semantic rejection.
    output = _satisfied_proposal()
    output["human_request_needed"] = True
    output["human_request"] = {
        "question": "Which fallback should be used?",
        "recommendation": "Use the safer fallback.",
        "fallback": "Pause before changing behavior.",
    }

    repository, task_directory, result = _run_finalizer(
        tmp_path,
        structured_output=output,
        passed=False,
    )

    assert result.stage_result.is_stage_result_invalid
    assert stage_result_path(repository).exists() is False

    event = _lineage_events(task_directory)[0]

    assert event["event_kind"] == EVENT_PROPOSAL_REJECTED
    assert event["error_family"] == ERROR_FAMILY_PROPOSAL_SEMANTIC
    assert event["error_detail"] is not None
    assert "requires passed external verification" in event["error_detail"]
    assert event["run_log_path"]
    assert "canonical_digest" not in event


def test_finalizer_schema_rejection_is_distinguishable(
    tmp_path: Path,
) -> None:
    _repository, task_directory, result = _run_finalizer(
        tmp_path,
        structured_output={"schema_version": 1},
    )

    assert result.stage_result.is_stage_result_invalid

    event = _lineage_events(task_directory)[0]

    assert event["event_kind"] == EVENT_PROPOSAL_REJECTED
    assert event["error_family"] == ERROR_FAMILY_PROPOSAL_SCHEMA
    assert "semantic proposal schema violated" in (event["error_detail"])


def test_finalizer_canonical_document_rejection_is_distinguishable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def canonicalizer_defect(
        **_kwargs: object,
    ) -> None:
        # The strict internal validator catching a canonicalizer
        # defect — never reachable from model output alone.
        raise FinalizerResultSchemaError(
            "canonical finalizer document rejected: schema_version must be integer 1"
        )

    monkeypatch.setattr(
        finalizer_module,
        "canonicalize_finalizer_proposal",
        canonicalizer_defect,
    )

    _repository, task_directory, result = _run_finalizer(
        tmp_path,
        structured_output=_satisfied_proposal(),
    )

    assert result.stage_result.is_stage_result_invalid

    event = _lineage_events(task_directory)[0]

    # A canonicalizer defect is NOT a model proposal rejection.
    assert event["event_kind"] == EVENT_CANONICAL_DOCUMENT_REJECTED
    assert event["error_family"] == ERROR_FAMILY_CANONICAL_DOCUMENT
    assert "schema_version must be integer 1" in (event["error_detail"])


def test_finalizer_provider_exhaustion_records_no_proposal_crossed(
    tmp_path: Path,
) -> None:
    repository, task_directory, result = _run_finalizer(
        tmp_path,
        structured_output=None,
        exhausted=True,
    )

    assert result.stage_result.is_stage_result_invalid
    assert stage_result_path(repository).exists() is False

    event = _lineage_events(task_directory)[0]

    # Truthful classification: the provider exhausted its bounded
    # structured-output retries; no semantic proposal ever crossed
    # the process boundary, so no Controller rejection happened.
    assert event["event_kind"] == (EVENT_PROVIDER_STRUCTURED_OUTPUT_EXHAUSTED)
    assert event["provider_terminal_reason"] == STRUCTURED_OUTPUT_RETRY_EXHAUSTED_TERMINAL_REASON
    assert "error_family" not in event
    assert "canonical_digest" not in event
    assert "canonical_protocol_type" not in event
    assert "persistence_targets" not in event

    # Exhaustion still carries the exact run/log linkage.
    assert Path(event["run_log_path"]).is_file()
    assert event["run_id"] == run_id_from_run_log_path(Path(event["run_log_path"]))
    assert Path(event["events_log_path"]).is_file()
    assert event["error_detail"] is not None


def test_finalizer_missing_structured_output_lineage(
    tmp_path: Path,
) -> None:
    _repository, task_directory, result = _run_finalizer(
        tmp_path,
        structured_output=None,
        exhausted=False,
    )

    assert result.stage_result.is_stage_result_invalid

    event = _lineage_events(task_directory)[0]

    assert event["event_kind"] == EVENT_PROPOSAL_REJECTED
    assert event["error_family"] == (ERROR_FAMILY_MISSING_STRUCTURED_OUTPUT)


def test_finalizer_lineage_failure_does_not_change_semantic_outcome(
    tmp_path: Path,
) -> None:
    repository, task_directory = _finalizer_repository(tmp_path)

    # Block the lineage append with a directory: every append fails.
    lineage_path = controller_protocol_events_path(task_directory)
    lineage_path.parent.mkdir(parents=True, exist_ok=True)
    lineage_path.mkdir()

    fake_claude = tmp_path / "fake-claude.py"
    _write_finalizer_fake_claude(
        executable=fake_claude,
        structured_output=_satisfied_proposal(),
    )

    state = _finalizer_state(repository)

    result = _finalizer_service(
        repository=repository,
        task_directory=task_directory,
        fake_claude=fake_claude,
    ).run(
        state=state,
        plan_stage=_finalizer_plan_stage(),
        verification=_finalizer_verification(passed=True),
        all_plan_stages_completed=False,
        max_turns=5,
        interruption_context="Previous session ended.",
        recovery_failure=None,
        updated_at="2026-08-17T08:06:00+00:00",
    )

    # The semantic outcome is exactly the unblocked success outcome.
    assert result.stage_result.is_stage_complete
    assert result.stage_document is not None
    assert result.finalizer_document is not None
    assert state.status == "paused"
    assert state.last_stage_result == "stage_complete"
    assert state.stage_count == 1
    assert state.last_error is None
    assert handoff_md_path(repository).is_file()
    assert stage_result_path(repository).is_file()

    # No lineage event could be written, and nothing else was harmed.
    assert read_controller_lineage_events(task_directory) == []


# ══════════════════════════════════════════════════════════════════
# MB-008: final audit verdict boundary
# ══════════════════════════════════════════════════════════════════


def _verdict_state() -> AutonomousState:
    return cast(
        AutonomousState,
        SimpleNamespace(task_id="task-1"),
    )


_VERDICT_PAYLOAD: dict[str, object] = {
    "schema_version": 1,
    "requirements": {
        "REQ-001": {
            "automated_verdict": "insufficient_evidence",
            "verdict_evidence_ids": [],
            "clause_support": [],
            "verification_constraints": {},
            "evidence_exclusions": [],
            "material_uncertainties": ["Verification is incomplete."],
            "rationale": ("Current Evidence cannot satisfy the Verified Gate."),
        }
    },
}


def _verdict_document() -> AuditResultDocument:
    from long_agent_orchestrator.audit_result import (
        CandidateRequirementAuditResult,
    )

    requirement = CandidateRequirementAuditResult(
        automated_verdict="insufficient_evidence",
        material_uncertainties=("Verification is incomplete.",),
        rationale=("Current Evidence cannot satisfy the Verified Gate."),
    )

    return AuditResultDocument(
        schema_version=1,
        task_id="task-1",
        audit_cycle=1,
        requirement_revision_id="REQREV-000001",
        project_snapshot_id="SNAP-000001",
        audit_input_fingerprint="sha256:" + "a" * 64,
        audit_plan_fingerprint="sha256:" + "b" * 64,
        requirements={"REQ-001": requirement},
    )


def _install_verdict_dependencies(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> Path:
    context = SimpleNamespace(
        task_id="task-1",
        audit_context=SimpleNamespace(
            audit_cycle=1,
            requirement_revision_id="REQREV-000001",
            project_snapshot_id="SNAP-000001",
        ),
        outstanding_check_ids=(),
        finalized_check_ids=("CHK-000001",),
        frozen_requirements=(),
        project_snapshot=SimpleNamespace(),
        audit_plan=SimpleNamespace(),
        added_checks=(),
        evidence=(),
        check_results=(),
        executions=(),
    )

    monkeypatch.setattr(
        verdict_module,
        "build_phase_b_audit_context",
        lambda **_: context,
    )
    monkeypatch.setattr(
        verdict_module,
        "parse_frozen_requirement_revision",
        lambda **_: {
            "REQ-001": SimpleNamespace(
                requirement_id="REQ-001",
                required=True,
                verification="auto",
                clause_refs=(),
            )
        },
    )

    product_view_path = tmp_path / "phase-b-product-view"
    product_view_path.mkdir(parents=True, exist_ok=True)

    profile = SimpleNamespace(
        project_snapshot_id="SNAP-000001",
        product_view=SimpleNamespace(path=product_view_path),
        permission_mode="default",
        allowed_tools=("Read", "Glob", "Grep"),
        available_tools=("Read", "Glob", "Grep"),
        safe_mode=True,
        additional_directories=(),
        include_environment_capabilities=False,
        working_directory=tmp_path / "isolated",
    )

    monkeypatch.setattr(
        verdict_module,
        "build_phase_b_invocation_profile",
        lambda **_: profile,
    )
    monkeypatch.setattr(
        verdict_module,
        "build_phase_b_final_verdict_prompt",
        lambda **_: "FINAL VERDICT PROMPT",
    )
    monkeypatch.setattr(
        verdict_module,
        "cleanup_phase_b_product_view",
        lambda **_: None,
    )

    document = _verdict_document()

    task_directory = tmp_path / "task"
    task_directory.mkdir(exist_ok=True)

    monkeypatch.setattr(
        verdict_module,
        "validate_candidate_audit_result",
        lambda **_: document,
    )

    application = SimpleNamespace(
        audit_result=document,
        requirement_state=SimpleNamespace(),
        audit_result_path=(task_directory / "audit" / "cycle-001" / "audit-result.json"),
        audit_result_created=True,
        requirement_state_changed=True,
    )

    monkeypatch.setattr(
        verdict_module,
        "persist_audit_result_and_apply_requirement_state",
        lambda **_: application,
    )

    return task_directory


def test_final_verdict_lineage_traces_run_to_audit_result(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from long_agent_orchestrator.phase_b_final_verdict_service import (
        PhaseBFinalVerdictService,
    )
    from long_agent_orchestrator.phase_b_orchestration_service import (
        PhaseBOrchestrationRunResult,
    )

    task_directory = _install_verdict_dependencies(
        monkeypatch,
        tmp_path,
    )

    fake = _LoggedFakeInvocation(
        task_directory=task_directory,
        repository_path=tmp_path / "repository",
        structured_output=_VERDICT_PAYLOAD,
    )

    orchestration = cast(
        PhaseBOrchestrationRunResult,
        SimpleNamespace(
            state=_verdict_state(),
            phase_complete_requested=True,
            final_turn=SimpleNamespace(phase_complete=True),
        ),
    )

    result = PhaseBFinalVerdictService(
        invocation=cast(AutonomousInvocationService, fake),
    ).run(
        orchestration=orchestration,
        audit_cycle=1,
        max_turns=5,
    )

    assert result.audit_result == _verdict_document()

    event = _lineage_events(task_directory)[-1]

    assert event["event_kind"] == EVENT_PROTOCOL_PERSISTED
    assert event["run_id"] == run_id_from_run_log_path(fake.log_path)
    assert event["audit_cycle"] == 1
    assert event["task_id"] == "task-1"
    assert event["canonical_protocol_type"] == "AuditResultDocument"
    assert event["canonical_digest"] == canonical_protocol_digest(
        _verdict_document().model_dump(mode="json")
    )
    assert event["persistence_targets"] == ["audit/cycle-001/audit-result.json"]
    assert event["requirement_state_changed"] is True


def test_final_verdict_schema_rejection_keeps_protocol_and_records_lineage(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from long_agent_orchestrator.phase_b_final_verdict_service import (
        PhaseBFinalVerdictService,
    )
    from long_agent_orchestrator.phase_b_orchestration_service import (
        PhaseBOrchestrationRunResult,
    )

    task_directory = _install_verdict_dependencies(
        monkeypatch,
        tmp_path,
    )

    fake = _LoggedFakeInvocation(
        task_directory=task_directory,
        repository_path=tmp_path / "repository",
        structured_output={"unexpected": True},
    )

    orchestration = cast(
        PhaseBOrchestrationRunResult,
        SimpleNamespace(
            state=_verdict_state(),
            phase_complete_requested=True,
            final_turn=SimpleNamespace(phase_complete=True),
        ),
    )

    service = PhaseBFinalVerdictService(
        invocation=cast(AutonomousInvocationService, fake),
    )

    # The strict protocol error type is unchanged by lineage.
    with pytest.raises(SemanticVerdictProposalSchemaError):
        service.run(
            orchestration=orchestration,
            audit_cycle=1,
            max_turns=5,
        )

    event = _lineage_events(task_directory)[-1]

    assert event["event_kind"] == EVENT_PROPOSAL_REJECTED
    assert event["error_family"] == ERROR_FAMILY_PROPOSAL_SCHEMA
    assert event["run_id"] == run_id_from_run_log_path(fake.log_path)


# ══════════════════════════════════════════════════════════════════
# MB-009: current-stage PLAN revision planning boundary
# ══════════════════════════════════════════════════════════════════


def _revision_plan() -> AutonomousPlanDocument:
    return AutonomousPlanDocument(
        task_id="task-1",
        objective="Complete the task.",
        revision=1,
        stages=[
            AutonomousPlanStage(
                stage_id="stage-001",
                title="Foundation",
                objective="Complete foundation.",
                acceptance_criteria=["Foundation passes."],
                verification_commands=["pytest foundation"],
                status="completed",
                attempts=1,
                completed_stage_number=1,
                last_summary="Done.",
            ),
            AutonomousPlanStage(
                stage_id="stage-002",
                title="Old integration repair",
                objective="Repair integration.",
                dependencies=["stage-001"],
                acceptance_criteria=["Integration passes."],
                verification_commands=["pytest integration"],
                status="in_progress",
                attempts=3,
                max_attempts=3,
            ),
        ],
    )


def _revision_state(
    repository: Path,
) -> AutonomousState:
    return AutonomousState(
        task_id="task-1",
        repository_path=str(repository),
        task_description="Test task.",
        base_commit="deadbeef",
        status="human_required",
        plan_required=True,
        plan_revision=1,
        plan_stage_count=2,
        completed_plan_stages=1,
        current_plan_stage_id="stage-002",
        current_plan_stage_title="Old integration repair",
        stage_count=1,
        handoff_ready=False,
        last_stage_result="human_required",
        human_required_reason="development_blocked",
        human_required_detail=("Stage stage-002 exhausted its Development attempt budget."),
        stage_attempt_retry_pending=False,
    )


_REVISION_CANDIDATE: dict[str, object] = {
    "summary": ("Replace the exhausted integration repair with bounded navigation repair."),
    "rationale": ("Human diagnosis identified an open-loop E2E navigation flaw."),
    "title": "E2E Navigation Reliability Repair",
    "objective": ("Repair E2E navigation reliability without broadening scope."),
    "acceptance_criteria": [
        "Navigation E2E tests are stable.",
    ],
    "verification_commands": [
        "npm run typecheck",
    ],
}


def _revision_setup(
    tmp_path: Path,
    *,
    structured_output: object,
) -> tuple[
    Path,
    Path,
    AutonomousState,
    _LoggedFakeInvocation,
]:
    repository = tmp_path / "repo"
    task_directory = tmp_path / "task"

    (repository / "docs" / "agent").mkdir(parents=True)
    task_directory.mkdir()

    (repository / "docs" / "agent" / "TASK.md").write_text(
        "# Task\n",
        encoding="utf-8",
    )

    save_autonomous_plan(repository, _revision_plan())

    fake = _LoggedFakeInvocation(
        task_directory=task_directory,
        repository_path=repository,
        structured_output=structured_output,
    )

    return repository, task_directory, _revision_state(repository), fake


def test_plan_revision_candidate_traces_to_originating_run(
    tmp_path: Path,
) -> None:
    from long_agent_orchestrator.human_required_plan_revision_planning import (
        HumanRequiredPlanRevisionPlanningService,
    )

    (
        repository,
        task_directory,
        state,
        fake,
    ) = _revision_setup(
        tmp_path,
        structured_output=_REVISION_CANDIDATE,
    )

    service = HumanRequiredPlanRevisionPlanningService(
        invocation=cast(AutonomousInvocationService, fake),
        request_id_factory=lambda: "human-revision-001",
        utc_now=lambda: datetime(2026, 8, 17, 12, 0, tzinfo=UTC),
    )

    result = service.run(
        state=state,
        diagnosis="The previous E2E harness used open-loop navigation.",
        max_turns=7,
    )

    # Revision semantics unchanged: read-only proposal, PLAN intact.
    assert result.request.request_id == "human-revision-001"
    assert result.request.origin == "human_required_development_blocked"

    from long_agent_orchestrator.autonomous_plan import (
        load_autonomous_plan,
    )

    # The authoritative PLAN itself is untouched by planning.
    assert load_autonomous_plan(repository).revision == 1

    event = _lineage_events(task_directory)[-1]

    assert event["event_kind"] == EVENT_CANONICALIZATION_SUCCEEDED
    assert event["run_id"] == run_id_from_run_log_path(fake.log_path)
    assert event["stage_id"] == "stage-002"
    assert event["plan_revision"] == 1
    assert event["request_id"] == "human-revision-001"
    assert event["proposed_plan_revision"] == 2
    assert event["canonical_protocol_type"] == "PlanRevisionRequest"
    assert event["canonical_digest"] == canonical_protocol_digest(
        result.request.model_dump(mode="json")
    )
    # The boundary does not persist; no persistence targets claimed.
    assert "persistence_targets" not in event


def test_plan_revision_invalid_candidate_records_rejection(
    tmp_path: Path,
) -> None:
    from long_agent_orchestrator.human_required_plan_revision_planning import (
        HumanRequiredPlanRevisionPlanningService,
        HumanRequiredPlanRevisionProtocolError,
    )

    (
        _repository,
        task_directory,
        state,
        fake,
    ) = _revision_setup(
        tmp_path,
        structured_output={"summary": "Missing required fields."},
    )

    service = HumanRequiredPlanRevisionPlanningService(
        invocation=cast(AutonomousInvocationService, fake),
        request_id_factory=lambda: "human-revision-002",
        utc_now=lambda: datetime(2026, 8, 17, 12, 0, tzinfo=UTC),
    )

    with pytest.raises(HumanRequiredPlanRevisionProtocolError):
        service.run(
            state=state,
            diagnosis="Diagnosis.",
            max_turns=7,
        )

    event = _lineage_events(task_directory)[-1]

    assert event["event_kind"] == EVENT_PROPOSAL_REJECTED
    assert event["error_family"] == ERROR_FAMILY_PROPOSAL_SCHEMA
    assert event["run_id"] == run_id_from_run_log_path(fake.log_path)


# ══════════════════════════════════════════════════════════════════
# MB-010: repair planning boundary
# ══════════════════════════════════════════════════════════════════


def _repair_plan() -> AutonomousPlanDocument:
    return AutonomousPlanDocument(
        task_id="task-1",
        objective="Complete the task.",
        revision=1,
        stages=[
            AutonomousPlanStage(
                stage_id="stage-001",
                title="Initial implementation",
                objective="Implement the initial task.",
                acceptance_criteria=["Initial implementation works."],
                verification_commands=["pytest -q"],
                status="completed",
                attempts=1,
                completed_stage_number=1,
                last_summary="Initial stage completed.",
            ),
        ],
    )


def _repair_request() -> RepairRequestDocument:
    return RepairRequestDocument(
        repair_request_id="RRQ-000001",
        task_id="task-1",
        repair_round=1,
        requirement_revision_id="REQREV-000001",
        source_project_snapshot_id="SNAP-000001",
        source_audit_cycle=1,
        source_audit_result="audit/cycle-001/audit-result.json",
        blocking_requirements=(
            RepairRequestBlocker(
                requirement_id="REQ-001",
                blocker_type="confirmed_gap",
                source="task_auditor",
                check_ids=("CHK-000001",),
                evidence_ids=("EVID-000001",),
            ),
        ),
    )


_REPAIR_PROPOSAL: dict[str, object] = {
    "proposed_stages": [
        {
            "title": "Repair requirement",
            "objective": "Repair the blocking requirement.",
            "dependencies": ["stage-001"],
            "acceptance_criteria": [
                "The blocking behavior is repaired.",
            ],
            "verification_commands": ["pytest -q"],
            "repair_for": ["REQ-001"],
        }
    ],
}


def _repair_setup(
    tmp_path: Path,
    *,
    structured_output: object,
) -> tuple[
    Path,
    Path,
    AutonomousState,
    _LoggedFakeInvocation,
]:
    repository = tmp_path / "repo"
    task_directory = tmp_path / "task"

    repository.mkdir()
    task_directory.mkdir()

    save_autonomous_plan(repository, _repair_plan())

    request = _repair_request()
    request_path = repair_request_path(
        task_directory,
        repair_request_id=request.repair_request_id,
    )
    request_path.parent.mkdir(parents=True, exist_ok=True)
    request_path.write_text(
        json.dumps(request.model_dump(mode="json"), indent=2),
        encoding="utf-8",
    )

    state = AutonomousState(
        task_id="task-1",
        repository_path=str(repository),
        task_description="Test repair planning.",
        base_commit="deadbeef",
        status="paused",
        handoff_ready=False,
        last_stage_result="plan_exhausted",
        plan_required=True,
        plan_revision=1,
        plan_stage_count=1,
        completed_plan_stages=1,
    )

    fake = _LoggedFakeInvocation(
        task_directory=task_directory,
        repository_path=repository,
        structured_output=structured_output,
    )

    return repository, task_directory, state, fake


def test_repair_proposal_traces_to_originating_run_and_existing_digest(
    tmp_path: Path,
) -> None:
    from long_agent_orchestrator.repair_planning_invocation import (
        RepairPlanningService,
    )

    (
        _repository,
        task_directory,
        state,
        fake,
    ) = _repair_setup(
        tmp_path,
        structured_output=_REPAIR_PROPOSAL,
    )

    result = RepairPlanningService(
        invocation=cast(AutonomousInvocationService, fake),
    ).run(
        state=state,
        max_turns=5,
    )

    event = _lineage_events(task_directory)[-1]

    assert event["event_kind"] == EVENT_CANONICALIZATION_SUCCEEDED
    assert event["run_id"] == run_id_from_run_log_path(fake.log_path)
    assert event["repair_request_id"] == "RRQ-000001"
    assert event["repair_round"] == 1
    assert event["plan_revision"] == 1
    assert event["proposed_plan_revision"] == 2
    assert event["appended_stage_ids"] == ["stage-002"]

    # The lineage digest REUSES the exact existing digest semantics
    # that intent.json / commit.json bind durably.
    assert event["canonical_digest"] == repair_plan_proposal_digest(result.proposal)


def test_repair_semantic_rejection_records_controller_reason(
    tmp_path: Path,
) -> None:
    from long_agent_orchestrator.repair_planning_invocation import (
        RepairPlanningProtocolError,
        RepairPlanningService,
    )

    invalid: dict[str, object] = {
        "proposed_stages": [
            {
                "title": "Repair requirement",
                "objective": "Repair the blocking requirement.",
                "dependencies": ["stage-001"],
                "acceptance_criteria": [
                    "The blocking behavior is repaired.",
                ],
                "verification_commands": ["pytest -q"],
                # Missing repair_for: fails Controller repair coverage.
            }
        ],
    }

    (
        _repository,
        task_directory,
        state,
        fake,
    ) = _repair_setup(
        tmp_path,
        structured_output=invalid,
    )

    with pytest.raises(RepairPlanningProtocolError):
        RepairPlanningService(
            invocation=cast(AutonomousInvocationService, fake),
        ).run(
            state=state,
            max_turns=5,
        )

    event = _lineage_events(task_directory)[-1]

    assert event["event_kind"] == EVENT_PROPOSAL_REJECTED
    assert event["error_family"] == ERROR_FAMILY_PROPOSAL_SCHEMA
    assert event["repair_request_id"] == "RRQ-000001"
    assert event["run_id"] == run_id_from_run_log_path(fake.log_path)


# ══════════════════════════════════════════════════════════════════
# MB-006: audit Phase A planning boundary
# ══════════════════════════════════════════════════════════════════


_PHASE_A_REQUIREMENT = """\
# Authoritative Requirements

## Functional Requirements

### REQ-001 — Example behavior

Required: yes
Verification: auto

Requirement:
Perform the original behavior.

Preconditions:
- The system is ready.

Acceptance:
- The observable result is correct.

Failure Behavior:
- Invalid input fails safely.

Verification Constraints:
- Verify the externally observable result.
"""

_PHASE_A_CANDIDATE: dict[str, object] = {
    "schema_version": 1,
    "requirements": {
        "REQ-001": {
            "checks": [
                {
                    "covers": ["REQ", "ACC-1", "FAIL-1"],
                    "applies_preconditions": ["PRE-1"],
                    "verification_constraints": ["VC-1"],
                    "role": "challenge",
                    "preferred_method": "runtime_interaction",
                    "intent": ("Exercise the required observable behavior."),
                }
            ]
        }
    },
}


def test_phase_a_plan_traces_to_originating_run(
    tmp_path: Path,
) -> None:
    from long_agent_orchestrator.audit_plan import audit_plan_path
    from long_agent_orchestrator.phase_a_planning_service import (
        PhaseAPlanningService,
    )

    repository = tmp_path / "repository"
    repository.mkdir()

    task_directory = tmp_path / "state" / "task"

    source = repository / "requirements.md"
    source.write_text(_PHASE_A_REQUIREMENT, encoding="utf-8")

    revision = create_requirement_revision(
        repository_path=repository,
        task_directory=task_directory,
        source_paths=[source],
    )

    audit_cycle_directory(task_directory, 1).mkdir(parents=True)

    create_audit_context(
        task_directory=task_directory,
        audit_cycle=1,
        requirement_revision_id=revision.requirement_revision_id,
        project_snapshot_id="SNAP-000001",
    )

    state = cast(
        AutonomousState,
        SimpleNamespace(task_id="task-1"),
    )

    fake = _LoggedFakeInvocation(
        task_directory=task_directory,
        repository_path=repository,
        structured_output=_PHASE_A_CANDIDATE,
    )

    result = PhaseAPlanningService(
        invocation=cast(AutonomousInvocationService, fake),
    ).run(
        state=state,
        audit_cycle=1,
        max_turns=7,
    )

    assert audit_plan_path(task_directory, 1).is_file()

    event = _lineage_events(task_directory)[-1]

    assert event["event_kind"] == EVENT_PROTOCOL_PERSISTED
    assert event["run_id"] == run_id_from_run_log_path(fake.log_path)
    assert event["audit_cycle"] == 1
    assert event["canonical_protocol_type"] == "AuditPlanDocument"
    assert event["canonical_digest"] == canonical_protocol_digest(
        result.audit_plan.model_dump(mode="json")
    )
    assert event["persistence_targets"] == ["audit/cycle-001/audit-plan.json"]


# ══════════════════════════════════════════════════════════════════
# MB-007: audit Phase B candidate turn boundary
# ══════════════════════════════════════════════════════════════════


def test_phase_b_turn_traces_to_originating_run_via_existing_digest(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from long_agent_orchestrator.phase_b_candidate_digest import (
        candidate_phase_b_turn_digest,
    )
    from long_agent_orchestrator.phase_b_protocol import (
        parse_candidate_phase_b_turn,
    )

    repository = tmp_path / "repository"
    repository.mkdir()

    task_directory = tmp_path / "task"
    task_directory.mkdir()

    workspace = tmp_path / "phase-b-workspace"
    workspace.mkdir()

    product_view_path = tmp_path / "phase-b-product-view"
    product_view_path.mkdir()

    product_view = PhaseBProductView(
        audit_cycle=1,
        project_snapshot_id="SNAP-000001",
        project_fingerprint="sha256:" + "a" * 64,
        path=product_view_path,
        file_count=1,
    )

    context = SimpleNamespace(
        task_id="task-1",
        audit_context=SimpleNamespace(
            audit_cycle=1,
            requirement_revision_id="REQREV-000001",
            project_snapshot_id="SNAP-000001",
        ),
        outstanding_check_ids=(),
        finalized_check_ids=("CHK-000001",),
    )

    monkeypatch.setattr(
        turn_module,
        "build_phase_b_audit_context",
        lambda **_: context,
    )

    profile = SimpleNamespace(
        project_snapshot_id="SNAP-000001",
        product_view=product_view,
        permission_mode="default",
        allowed_tools=("Read", "Glob", "Grep"),
        available_tools=("Read", "Glob", "Grep"),
        safe_mode=True,
        additional_directories=(product_view_path,),
        include_environment_capabilities=False,
        working_directory=workspace,
    )

    monkeypatch.setattr(
        turn_module,
        "build_phase_b_invocation_profile",
        lambda **_: profile,
    )
    monkeypatch.setattr(
        turn_module,
        "build_phase_b_audit_prompt",
        lambda **_: "PHASE_B_PROMPT",
    )
    monkeypatch.setattr(
        turn_module,
        "cleanup_phase_b_product_view",
        lambda **_: None,
    )

    payload: dict[str, object] = {
        "schema_version": 1,
        "add_check_proposals": [],
        "observations": [],
        "execution_requests": [],
        "check_result_proposals": [],
        "phase_complete": True,
    }

    fake = _LoggedFakeInvocation(
        task_directory=task_directory,
        repository_path=repository,
        structured_output=payload,
    )

    state = cast(
        AutonomousState,
        SimpleNamespace(task_id="task-1"),
    )

    result = turn_module.PhaseBAuditorTurnService(
        invocation=cast(AutonomousInvocationService, fake),
    ).run(
        state=state,
        audit_cycle=1,
        max_turns=5,
    )

    event = _lineage_events(task_directory)[-1]

    assert event["event_kind"] == EVENT_CANONICALIZATION_SUCCEEDED
    assert event["run_id"] == run_id_from_run_log_path(fake.log_path)
    assert event["audit_cycle"] == 1
    assert event["canonical_protocol_type"] == "CandidatePhaseBTurn"
    assert event["canonical_digest"] == candidate_phase_b_turn_digest(
        parse_candidate_phase_b_turn(payload)
    )
    assert event["canonical_digest"] == candidate_phase_b_turn_digest(result.candidate_turn)
    assert event["phase_complete_requested"] is True
    # Full candidate content stays in PBTXN artifacts, not in lineage.
    serialized = json.dumps(event, ensure_ascii=False)
    assert "add_check_proposals" not in serialized
    assert "execution_requests" not in serialized
