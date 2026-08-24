"""Phase 3B tests: Requirement Authority + Source Drift Enforcement.

Invariant under test:

    ACTIVE REVISION SOURCE SNAPSHOT
        !=
    CURRENT AUTHORITATIVE SOURCE BYTES
        ->
    REQUIREMENT SOURCE DRIFT
        ->
    fail closed: durable HUMAN_REQUIRED
    reason = requirement_revision_required

Covered scenarios:

- TEST 1   unchanged sources keep Development/Audit continuing normally
- TEST 2   modified source + explicit resume -> HUMAN_REQUIRED before any
           continuation, zero Agent invocations after detection
- TEST 3   deleted source -> HUMAN_REQUIRED(requirement_revision_required)
- TEST 4   multiple sources: only the changed path is reported
- TEST 5   unrelated repository changes never trigger Requirement drift
- TEST 6   Developer mutates the authoritative Requirement source during a
           stage -> next Controller boundary escalates instead of Audit or
           completion
- TEST 7   human edits the source while waiting for Requirement
           Verification -> explicit resume detects drift before applying the
           response
- TEST 8   durable repair-ready state + drift -> no Repair Development
           continuation
- TEST 9   Verified Gate allows completion but sources drifted ->
           TASK_COMPLETE is blocked before Completion Authority
- TEST 10  legacy task without active revision: guard does not apply,
           legacy semantics unchanged
- TEST 11  malformed active pointer / broken frozen revision keep the
           Phase 1 authority-corruption semantics (never reported as
           ordinary source drift)
- TEST 12  idempotency: repeated resume/status after drift escalation
           creates no revision, mutates no authority state, reason/detail
           stay stable
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

import long_agent_orchestrator.cli as cli
import long_agent_orchestrator.task_audit_completion_runtime as drift_completion_runtime
from long_agent_orchestrator.audit_runtime import (
    ActiveRequirementRevisionError,
    active_requirement_revision_path,
)
from long_agent_orchestrator.autonomous_development_stage import (
    DevelopmentStageService,
)
from long_agent_orchestrator.autonomous_graph_handlers import (
    create_autonomous_runtime_action_handlers,
)
from long_agent_orchestrator.autonomous_runtime import (
    AutonomousInvocationContext,
)
from long_agent_orchestrator.autonomous_stage_outcome import (
    StageOutcomeProcessor,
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
from long_agent_orchestrator.human_authorization import (
    load_human_authorization_request,
)
from long_agent_orchestrator.human_verification_application import (
    human_verification_application_path,
)
from long_agent_orchestrator.human_verification_request import (
    HumanVerificationRequestDocument,
    HumanVerificationRequirement,
    human_verification_request_path,
)
from long_agent_orchestrator.human_verification_response import (
    HumanVerificationResponseDocument,
    HumanVerificationResponseEntry,
    persist_human_verification_response,
)
from long_agent_orchestrator.requirement_bootstrap import (
    bootstrap_authoritative_requirement_revision,
)
from long_agent_orchestrator.requirement_revision import (
    RequirementRevisionIntegrityError,
    compare_requirement_sources,
    requirement_revision_path,
)
from long_agent_orchestrator.requirement_source_authority import (
    RequirementSourceDriftError,
    assert_active_requirement_sources_unchanged,
    enforce_requirement_source_authority,
)
from long_agent_orchestrator.requirement_state import (
    RequirementStateDocument,
    RequirementStateEntry,
    load_requirement_state,
    save_requirement_state,
)
from long_agent_orchestrator.runtime_json import atomic_write_json
from long_agent_orchestrator.stage_runner import (
    NO_MARKER_RESULT,
    StageResult,
)
from long_agent_orchestrator.task_audit_completion_runtime import (
    TaskAuditCompletionRuntimeService,
)
from long_agent_orchestrator.task_audit_coordinator import (
    TaskAuditCoordinator,
    TaskAuditCoordinatorRunResult,
)
from long_agent_orchestrator.task_audit_runtime_decision import (
    TaskAuditRuntimeDecision,
)

_REQREV = "REQREV-000001"
_SNAP = "SNAP-000001"
_REQ_ID = "REQ-DRIFT"


# ══════════════════════════════════════════════════════════════════
# Shared builders
# ══════════════════════════════════════════════════════════════════


def _requirement_markdown(
    requirement_id: str,
    *,
    behavior: str = "Perform the behavior.",
) -> str:
    return f"""\
### {requirement_id} — Example

Required: yes
Verification: auto

Requirement:
{behavior}

Acceptance:
- The behavior is observable.

Verification Constraints:
- Exercise the real runtime path.
"""


def _write_source(
    repo: Path,
    relative: str,
    requirement_id: str,
    *,
    behavior: str = "Perform the behavior.",
) -> Path:
    path = repo / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        _requirement_markdown(
            requirement_id,
            behavior=behavior,
        ),
        encoding="utf-8",
    )
    return path


def _bootstrap_vnext_task(
    tmp_path: Path,
    *,
    task_id: str = "task-1",
    sources: tuple[str, ...] = (
        "docs/requirements.md",
    ),
    status: str = "paused",
    handoff_ready: bool = True,
    last_stage_result: str | None = "stage_complete",
) -> tuple[Path, Path, Path, AutonomousState]:
    """Create a repo + bootstrapped vNext task and persist its state."""

    repo = tmp_path / "repo"
    repo.mkdir()

    for index, relative in enumerate(sources):
        _write_source(
            repo,
            relative,
            f"REQ-{index + 1:03d}",
        )

    state_root = tmp_path / "state"
    task_directory = _task_directory(
        state_root,
        task_id,
    )
    task_directory.mkdir(parents=True, exist_ok=True)

    bootstrap_authoritative_requirement_revision(
        repository_path=repo,
        task_directory=task_directory,
        source_paths=[Path(item) for item in sources],
    )

    state = AutonomousState(
        task_id=task_id,
        repository_path=str(repo),
        task_description="phase 3b source drift",
        base_commit="abc123",
        status=cast(Any, status),
        plan_required=True,
        handoff_ready=handoff_ready,
        last_stage_result=last_stage_result,
    )
    save_autonomous_state(state, task_directory)

    return repo, state_root, task_directory, state


def _resume_argv(
    state_root: Path,
    task_id: str = "task-1",
) -> list[str]:
    return [
        "autonomous-resume",
        "--task-id",
        task_id,
        "--state-root",
        str(state_root),
    ]


def _patch_resume_reachability(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Let resume reach the drift guard without a real git repository."""

    monkeypatch.setattr(
        cli,
        "_validate_repository",
        lambda *_args, **_kwargs: "abc123",
    )
    monkeypatch.setattr(
        cli,
        "_resolve_claude_executable",
        lambda *_args: "fake-claude",
    )


def _forbid_agent_invocations(
    monkeypatch: pytest.MonkeyPatch,
) -> list[str]:
    """Every model/continuation seam records instead of running."""

    invocations: list[str] = []

    def record(name: str) -> Any:
        def _record(*_args: object, **_kwargs: object) -> Any:
            invocations.append(name)
            raise AssertionError(
                f"agent/continuation seam reached after drift: {name}"
            )

        return _record

    monkeypatch.setattr(
        cli,
        "_run_single_stage",
        record("development_stage"),
    )
    monkeypatch.setattr(
        cli,
        "_run_completion_audit_once",
        record("completion_audit"),
    )
    monkeypatch.setattr(
        cli,
        "_recover_stage_once",
        record("recovery"),
    )
    return invocations


def _revisions_on_disk(task_directory: Path) -> list[str]:
    root = task_directory / "requirements"
    if not root.exists():
        return []
    return sorted(
        path.name
        for path in root.iterdir()
        if path.is_dir() and path.name.startswith("REQREV-")
    )


def _mutated_requirement(
    requirement_id: str,
) -> str:
    return _requirement_markdown(
        requirement_id,
        behavior="Changed behavior after freeze.",
    )


# ══════════════════════════════════════════════════════════════════
# Guard unit semantics
# ══════════════════════════════════════════════════════════════════


def test_drift_entries_classify_modified_missing_not_file_escape(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    task = tmp_path / "task"

    modified = _write_source(repo, "a.md", "REQ-001")
    missing = _write_source(repo, "b.md", "REQ-002")
    not_file = _write_source(repo, "c.md", "REQ-003")
    escaping = _write_source(repo, "d.md", "REQ-004")

    bootstrap_authoritative_requirement_revision(
        repository_path=repo,
        task_directory=task,
        source_paths=[
            Path("a.md"),
            Path("b.md"),
            Path("c.md"),
            Path("d.md"),
        ],
    )

    modified.write_text(
        _mutated_requirement("REQ-001"),
        encoding="utf-8",
    )
    missing.unlink()
    not_file.unlink()
    not_file.mkdir()

    outside = tmp_path / "outside.md"
    outside.write_text("outside", encoding="utf-8")
    escaping.unlink()
    escaping.symlink_to(outside)

    comparison = compare_requirement_sources(
        repository_path=repo,
        task_directory=task,
        requirement_revision_id=_REQREV,
    )

    assert comparison.matches is False
    by_path = {
        entry.source_path: entry.drift_type
        for entry in comparison.drift_entries
    }
    assert by_path == {
        "a.md": "modified",
        "b.md": "missing",
        "c.md": "not_regular_file",
        "d.md": "path_escape",
    }
    # Backwards-compatible coarse views remain consistent.
    assert comparison.changed_paths == ("a.md",)
    assert comparison.unavailable_paths == (
        "b.md",
        "c.md",
        "d.md",
    )


def test_mtime_change_without_content_change_is_not_drift(
    tmp_path: Path,
) -> None:
    repo, _state_root, task_directory, _state = (
        _bootstrap_vnext_task(tmp_path)
    )

    source = repo / "docs" / "requirements.md"
    original = source.read_bytes()

    os.utime(source, (1_000_000_000, 1_000_000_000))
    source.write_bytes(original)

    assert_active_requirement_sources_unchanged(
        repository_path=repo,
        task_directory=task_directory,
    )
    assert (
        enforce_requirement_source_authority(
            _state,
            task_directory,
            repository_path=repo,
        )
        is None
    )


def test_missing_repository_reports_drift_not_corruption(
    tmp_path: Path,
) -> None:
    repo, _state_root, task_directory, _state = (
        _bootstrap_vnext_task(tmp_path)
    )

    shutil.rmtree(repo)

    with pytest.raises(RequirementSourceDriftError) as exc_info:
        assert_active_requirement_sources_unchanged(
            repository_path=repo,
            task_directory=task_directory,
        )

    assert (
        exc_info.value.requirement_revision_id
        == _REQREV
    )
    assert "repository unavailable" in str(exc_info.value)
    assert "missing: docs/requirements.md" in str(
        exc_info.value
    )


def test_drift_detail_never_contains_requirement_content(
    tmp_path: Path,
) -> None:
    repo, _state_root, task_directory, _state = (
        _bootstrap_vnext_task(tmp_path)
    )

    secret_marker = "UNIQUE_SECRET_BEHAVIOR_TEXT"
    (repo / "docs" / "requirements.md").write_text(
        _requirement_markdown(
            "REQ-001",
            behavior=secret_marker,
        ),
        encoding="utf-8",
    )

    with pytest.raises(RequirementSourceDriftError) as exc_info:
        assert_active_requirement_sources_unchanged(
            repository_path=repo,
            task_directory=task_directory,
        )

    detail = str(exc_info.value)
    assert secret_marker not in detail
    assert "docs/requirements.md" in detail
    assert "modified" in detail


# ══════════════════════════════════════════════════════════════════
# TEST 1 — unchanged sources continue normally
# ══════════════════════════════════════════════════════════════════


def test_unchanged_sources_keep_completion_continuing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repo, _state_root, task_directory, state = (
        _bootstrap_vnext_task(
            tmp_path,
            last_stage_result="plan_exhausted",
            handoff_ready=False,
        )
    )

    assert (
        enforce_requirement_source_authority(
            state,
            task_directory,
            repository_path=repo,
        )
        is None
    )

    gate = object()
    decision = TaskAuditRuntimeDecision(
        action="complete",
        task_id="task-1",
        audit_cycle=1,
        requirement_revision_id=_REQREV,
        project_snapshot_id=_SNAP,
        blocking_requirement_ids=(),
        pending_requirement_ids=(),
    )

    coordinator_result = cast(
        TaskAuditCoordinatorRunResult,
        SimpleNamespace(
            state=state,
            is_legacy=False,
            gate_decision=gate,
        ),
    )

    runtime_context = AutonomousInvocationContext(
        task_directory=task_directory,
        repository_path=repo,
        claude_executable="fake-claude",
    )

    class _Coordinator:
        runtime = runtime_context

        def run(self, **_kwargs: object) -> Any:
            return coordinator_result

    service = TaskAuditCompletionRuntimeService(
        coordinator=cast(TaskAuditCoordinator, _Coordinator()),
        repair_runtime=cast(Any, object()),
    )

    monkeypatch.setattr(
        drift_completion_runtime,
        "decide_task_audit_runtime",
        lambda observed_gate: (
            decision
            if observed_gate is gate
            else pytest.fail("wrong gate")
        ),
    )

    completed = state.model_copy(deep=True)
    completed.status = "completed"
    completed.last_stage_result = "task_complete"

    monkeypatch.setattr(
        drift_completion_runtime,
        "apply_task_completion_authority",
        lambda **_kwargs: completed,
    )

    result = service.run(
        state=state,
        model_max_turns=5,
        phase_b_max_interactions=2,
    )

    assert result.mode == "complete"
    assert result.state.status == "completed"


# ══════════════════════════════════════════════════════════════════
# TEST 2 — modified source + explicit resume
# ══════════════════════════════════════════════════════════════════


def test_modified_source_resume_escalates_with_zero_invocations(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repo, state_root, task_directory, _state = (
        _bootstrap_vnext_task(tmp_path)
    )

    active_pointer_path = (
        active_requirement_revision_path(task_directory)
    )
    active_before = active_pointer_path.read_bytes()
    frozen_before = (
        requirement_revision_path(
            task_directory,
            _REQREV,
        )
        / "manifest.json"
    ).read_bytes()

    (repo / "docs" / "requirements.md").write_text(
        _mutated_requirement("REQ-001"),
        encoding="utf-8",
    )

    _patch_resume_reachability(monkeypatch)
    invocations = _forbid_agent_invocations(monkeypatch)

    exit_code = main(_resume_argv(state_root))

    assert exit_code == 3
    assert invocations == []

    reloaded = load_autonomous_state(task_directory)
    assert reloaded is not None
    assert reloaded.status == "human_required"
    assert (
        reloaded.human_required_reason
        == "requirement_revision_required"
    )
    detail = reloaded.human_required_detail
    assert detail is not None
    assert "modified: docs/requirements.md" in detail
    assert reloaded.human_required_at is not None

    # Zero Agent invocations: no call was started or counted.
    assert reloaded.active_call_sequence == 0
    assert reloaded.budget_usage.calls == 0
    assert reloaded.active_call is False

    # Authority untouched: no new revision, pointer/frozen bytes stable.
    assert _revisions_on_disk(task_directory) == [
        _REQREV,
    ]
    assert (
        active_pointer_path.read_bytes()
        == active_before
    )
    assert (
        requirement_revision_path(
            task_directory,
            _REQREV,
        )
        / "manifest.json"
    ).read_bytes() == frozen_before


# ══════════════════════════════════════════════════════════════════
# TEST 3 — deleted source
# ══════════════════════════════════════════════════════════════════


def test_deleted_source_resume_escalates(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repo, state_root, task_directory, _state = (
        _bootstrap_vnext_task(tmp_path)
    )

    (repo / "docs" / "requirements.md").unlink()

    _patch_resume_reachability(monkeypatch)
    invocations = _forbid_agent_invocations(monkeypatch)

    exit_code = main(_resume_argv(state_root))

    assert exit_code == 3
    assert invocations == []

    reloaded = load_autonomous_state(task_directory)
    assert reloaded is not None
    assert reloaded.status == "human_required"
    assert (
        reloaded.human_required_reason
        == "requirement_revision_required"
    )
    assert (
        "missing: docs/requirements.md"
        in (reloaded.human_required_detail or "")
    )


# ══════════════════════════════════════════════════════════════════
# TEST 4 — multiple sources: precise changed path
# ══════════════════════════════════════════════════════════════════


def test_multiple_sources_report_only_changed_path(
    tmp_path: Path,
) -> None:
    repo, _state_root, task_directory, state = (
        _bootstrap_vnext_task(
            tmp_path,
            sources=(
                "docs/req-a.md",
                "docs/req-b.md",
            ),
        )
    )

    (repo / "docs" / "req-b.md").write_text(
        _mutated_requirement("REQ-002"),
        encoding="utf-8",
    )

    escalated = enforce_requirement_source_authority(
        state,
        task_directory,
        repository_path=repo,
    )

    assert escalated is not None
    assert escalated.status == "human_required"
    assert (
        escalated.human_required_reason
        == "requirement_revision_required"
    )
    detail = escalated.human_required_detail or ""
    assert "modified: docs/req-b.md" in detail
    assert "req-a.md" not in detail


# ══════════════════════════════════════════════════════════════════
# TEST 5 — unrelated changes are not Requirement drift
# ══════════════════════════════════════════════════════════════════


def _recording_outcome_processor(
    *,
    repo: Path,
    task_directory: Path,
    records: list[str],
) -> StageOutcomeProcessor:
    runtime = AutonomousInvocationContext(
        task_directory=task_directory,
        repository_path=repo,
        claude_executable="fake-claude",
    )

    def validate_handoff(
        _repo: Path,
        _task: Path,
        stage_result: StageResult,
    ) -> tuple[StageResult, None]:
        records.append("validate_stage_handoff")
        return stage_result, None

    def apply_plan_progress(
        _state: AutonomousState,
        _repo: Path,
        _task: Path,
        stage_result: StageResult,
        _document: object,
    ) -> StageResult:
        records.append("apply_plan_progress")
        return stage_result

    def process_human_requests(
        *_args: object,
        **_kwargs: object,
    ) -> str:
        records.append("post_stage_human_requests")
        return "continue"

    def can_attempt_recovery(
        *_args: object,
        **_kwargs: object,
    ) -> bool:
        return False

    def recover_stage_once(
        *_args: object,
        **_kwargs: object,
    ) -> Any:
        raise AssertionError("recovery reached")

    def create_pending(
        *_args: object,
        **_kwargs: object,
    ) -> bool:
        return False

    return StageOutcomeProcessor(
        runtime=runtime,
        validate_stage_handoff=validate_handoff,
        format_validation_errors=lambda _v: "",
        apply_plan_progress=apply_plan_progress,
        process_post_stage_human_requests=(
            process_human_requests
        ),
        can_attempt_recovery=can_attempt_recovery,
        recover_stage_once=recover_stage_once,
        create_pending=create_pending,
    )


def test_unrelated_file_change_does_not_trigger_drift(
    tmp_path: Path,
) -> None:
    repo, _state_root, task_directory, state = (
        _bootstrap_vnext_task(tmp_path)
    )

    # Ordinary product files, README, docs outside the authoritative set.
    (repo / "README.md").write_text("changed", encoding="utf-8")
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text(
        "print('changed')",
        encoding="utf-8",
    )
    (repo / "docs" / "notes.md").write_text(
        "not authoritative",
        encoding="utf-8",
    )

    assert (
        enforce_requirement_source_authority(
            state,
            task_directory,
            repository_path=repo,
        )
        is None
    )

    records: list[str] = []
    processor = _recording_outcome_processor(
        repo=repo,
        task_directory=task_directory,
        records=records,
    )

    processed = processor.process(
        state=state,
        stage_result=StageResult("stage_complete"),
        stage_document=None,
        max_turns=5,
        human_wait_minutes=15,
        allow_incomplete_result=True,
    )

    assert processed.action != "human_required"
    assert processed.state.status != "human_required"
    assert "validate_stage_handoff" in records


# ══════════════════════════════════════════════════════════════════
# TEST 6 — Developer modifies the Requirement source
# ══════════════════════════════════════════════════════════════════


@pytest.mark.parametrize(
    "marker",
    ["stage_complete", "task_complete"],
)
def test_developer_requirement_mutation_escalates_at_next_boundary(
    tmp_path: Path,
    marker: str,
) -> None:
    repo, _state_root, task_directory, state = (
        _bootstrap_vnext_task(tmp_path)
    )

    records: list[str] = []
    processor = _recording_outcome_processor(
        repo=repo,
        task_directory=task_directory,
        records=records,
    )

    processed = processor.process(
        state=state,
        stage_result=StageResult(marker),
        stage_document=None,
        max_turns=5,
        human_wait_minutes=15,
        allow_incomplete_result=True,
    )

    # Baseline sanity: without mutation the same stage result continues.
    assert processed.action != "human_required"

    # The Development stage now mutates the authoritative source and
    # returns the same completion claim.
    (repo / "docs" / "requirements.md").write_text(
        _mutated_requirement("REQ-001"),
        encoding="utf-8",
    )

    records.clear()

    reloaded = load_autonomous_state(task_directory)
    assert reloaded is not None

    drifted = processor.process(
        state=reloaded,
        stage_result=StageResult(marker),
        stage_document=None,
        max_turns=5,
        human_wait_minutes=15,
        allow_incomplete_result=True,
    )

    # No normal PLAN completion / Audit continuation.
    assert drifted.action == "human_required"
    assert records == []
    assert drifted.state.status == "human_required"
    assert (
        drifted.state.human_required_reason
        == "requirement_revision_required"
    )
    assert (
        "modified: docs/requirements.md"
        in (drifted.state.human_required_detail or "")
    )

    persisted = load_autonomous_state(task_directory)
    assert persisted is not None
    assert persisted.status == "human_required"


class _MutatingStageExecution:
    """Fake StageExecutionService whose invocation mutates the source."""

    def __init__(self, target: Path) -> None:
        self.target = target
        self.calls = 0

    def run(self, **kwargs: object) -> Any:
        self.calls += 1
        self.target.write_text(
            _mutated_requirement("REQ-001"),
            encoding="utf-8",
        )
        state = cast(AutonomousState, kwargs["state"])
        return (
            state,
            StageResult("task_complete"),
            None,
            SimpleNamespace(),
        )


def test_development_stage_service_stops_after_developer_drift(
    tmp_path: Path,
) -> None:
    repo, _state_root, task_directory, state = (
        _bootstrap_vnext_task(
            tmp_path,
            status="paused",
        )
    )
    state.plan_required = False

    records: list[str] = []
    processor = _recording_outcome_processor(
        repo=repo,
        task_directory=task_directory,
        records=records,
    )

    stage_execution = _MutatingStageExecution(
        repo / "docs" / "requirements.md",
    )

    service = DevelopmentStageService(
        runtime=AutonomousInvocationContext(
            task_directory=task_directory,
            repository_path=repo,
            claude_executable="fake-claude",
        ),
        stage_execution=cast(Any, stage_execution),
        outcome_processor=processor,
        prepare_next_plan_stage=(
            lambda *_args: None
        ),
        prepare_stage=(
            lambda *_args: records.append("prepare_stage")
        ),
    )

    updated, stages_started, directive = service.run_once(
        state=state,
        stages_started=0,
        max_turns=5,
        human_wait_minutes=15,
    )

    assert stage_execution.calls == 1
    assert directive == "break"
    assert updated.status == "human_required"
    assert (
        updated.human_required_reason
        == "requirement_revision_required"
    )
    # No Audit / completion continuation ran after the mutation.
    assert "validate_stage_handoff" not in records


def test_development_stage_service_guard_blocks_entry_on_drift(
    tmp_path: Path,
) -> None:
    repo, _state_root, task_directory, state = (
        _bootstrap_vnext_task(tmp_path)
    )

    (repo / "docs" / "requirements.md").write_text(
        _mutated_requirement("REQ-001"),
        encoding="utf-8",
    )

    records: list[str] = []
    processor = _recording_outcome_processor(
        repo=repo,
        task_directory=task_directory,
        records=records,
    )

    stage_execution = _MutatingStageExecution(
        repo / "docs" / "requirements.md",
    )

    service = DevelopmentStageService(
        runtime=AutonomousInvocationContext(
            task_directory=task_directory,
            repository_path=repo,
            claude_executable="fake-claude",
        ),
        stage_execution=cast(Any, stage_execution),
        outcome_processor=processor,
        prepare_next_plan_stage=(
            lambda *_args: None
        ),
        prepare_stage=lambda *_args: None,
    )

    updated, _stages_started, directive = service.run_once(
        state=state,
        stages_started=0,
        max_turns=5,
        human_wait_minutes=15,
    )

    # The entry guard fires before any Development invocation.
    assert stage_execution.calls == 0
    assert directive == "break"
    assert updated.status == "human_required"


# ══════════════════════════════════════════════════════════════════
# TEST 7 — human edits while waiting for Requirement Verification
# ══════════════════════════════════════════════════════════════════


def _write_hvrq_artifacts(
    task_directory: Path,
    *,
    task_id: str = "task-1",
    audit_cycle: int = 1,
) -> None:
    save_requirement_state(
        task_directory=task_directory,
        state=RequirementStateDocument(
            schema_version=1,
            requirement_revision_id=_REQREV,
            project_snapshot_id=_SNAP,
            audit_cycle=audit_cycle,
            requirements={
                _REQ_ID: RequirementStateEntry(
                    requirement_id=_REQ_ID,
                    required=True,
                    verification="manual",
                    automated_status="not_required",
                    human_status=cast(Any, "pending"),
                    final_status="pending",
                )
            },
        ),
    )

    request = HumanVerificationRequestDocument(
        schema_version=1,
        request_id=f"HVRQ-{audit_cycle:06d}",
        task_id=task_id,
        audit_cycle=audit_cycle,
        requirement_revision_id=_REQREV,
        project_snapshot_id=_SNAP,
        requirements=(
            HumanVerificationRequirement(
                requirement_id=_REQ_ID,
                verification="manual",
            ),
        ),
        created_at="2026-08-06T00:00:00+00:00",
    )

    atomic_write_json(
        human_verification_request_path(
            task_directory,
            audit_cycle=audit_cycle,
        ),
        request.model_dump(mode="json"),
    )

    response = HumanVerificationResponseDocument(
        schema_version=1,
        request_id=f"HVRQ-{audit_cycle:06d}",
        task_id=task_id,
        audit_cycle=audit_cycle,
        requirement_revision_id=_REQREV,
        project_snapshot_id=_SNAP,
        responses=(
            HumanVerificationResponseEntry(
                requirement_id=_REQ_ID,
                status=cast(Any, "verified"),
                summary="Checked by a human",
            ),
        ),
        created_at="2026-08-06T00:05:00+00:00",
    )
    persist_human_verification_response(
        task_directory=task_directory,
        document=response,
    )


def test_human_edit_while_waiting_detected_before_response_application(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repo, state_root, task_directory, state = (
        _bootstrap_vnext_task(
            tmp_path,
            status="waiting_input",
            handoff_ready=False,
            last_stage_result=(
                "human_verification_pending_input"
            ),
        )
    )

    state.pending_input_type = "requirement_verification"
    state.pending_human_verification_cycle = 1
    save_autonomous_state(state, task_directory)

    _write_hvrq_artifacts(task_directory)

    # Human edits the authoritative source while the task waits.
    (repo / "docs" / "requirements.md").write_text(
        _mutated_requirement("REQ-001"),
        encoding="utf-8",
    )

    _patch_resume_reachability(monkeypatch)
    invocations = _forbid_agent_invocations(monkeypatch)

    exit_code = main(_resume_argv(state_root))

    assert exit_code == 3
    assert invocations == []

    reloaded = load_autonomous_state(task_directory)
    assert reloaded is not None
    assert reloaded.status == "human_required"
    assert (
        reloaded.human_required_reason
        == "requirement_revision_required"
    )

    # The immutable response was never applied and Requirement State is
    # unchanged.
    assert not (
        human_verification_application_path(
            task_directory,
            audit_cycle=1,
        ).exists()
    )

    requirement_state = load_requirement_state(
        task_directory=task_directory
    )
    entry = requirement_state.requirements[_REQ_ID]
    assert entry.human_status == "pending"
    assert entry.final_status == "pending"


def test_continuous_waiting_node_escalates_on_drift(
    tmp_path: Path,
) -> None:
    repo, _state_root, task_directory, state = (
        _bootstrap_vnext_task(
            tmp_path,
            status="waiting_input",
            handoff_ready=False,
            last_stage_result=(
                "human_verification_pending_input"
            ),
        )
    )
    state.pending_input_type = "requirement_verification"
    state.pending_human_verification_cycle = 1
    save_autonomous_state(state, task_directory)

    (repo / "docs" / "requirements.md").write_text(
        _mutated_requirement("REQ-001"),
        encoding="utf-8",
    )

    def forbidden_handler(*_args: object, **_kwargs: object) -> Any:
        raise AssertionError(
            "waiting-input resolution ran after drift"
        )

    handlers = create_autonomous_runtime_action_handlers(
        task_directory=task_directory,
        repository_path=repo,
        waiting_input_handler=forbidden_handler,
        human_verification_waiting_handler=(
            forbidden_handler
        ),
        claude_executable="fake-claude",
        max_turns=5,
    )

    result = handlers.handle_waiting_input(
        {
            "autonomous_state": state,
            "stages_started": 0,
            "max_stages": 5,
            "next_action": None,
            "reached_node": None,
            "loop_directive": "break",
        }
    )

    assert result["loop_directive"] == "break"
    escalated = cast(AutonomousState, result["autonomous_state"])
    assert escalated.status == "human_required"
    assert (
        escalated.human_required_reason
        == "requirement_revision_required"
    )


# ══════════════════════════════════════════════════════════════════
# TEST 8 — durable repair state + drift: no Repair Development
# ══════════════════════════════════════════════════════════════════


def test_repair_ready_resume_with_drift_does_not_continue(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repo, state_root, task_directory, state = (
        _bootstrap_vnext_task(
            tmp_path,
            status="paused",
            handoff_ready=True,
            last_stage_result="stage_complete",
        )
    )

    # Post-repair-routing durable shape: Development-ready state with no
    # active PLAN stage selected.
    state.current_plan_stage_id = None
    state.current_plan_stage_title = None
    state.pending_input_type = "stage_decision"
    save_autonomous_state(state, task_directory)

    (repo / "docs" / "requirements.md").write_text(
        _mutated_requirement("REQ-001"),
        encoding="utf-8",
    )

    _patch_resume_reachability(monkeypatch)
    invocations = _forbid_agent_invocations(monkeypatch)

    exit_code = main(_resume_argv(state_root))

    assert exit_code == 3
    assert invocations == []

    reloaded = load_autonomous_state(task_directory)
    assert reloaded is not None
    assert reloaded.status == "human_required"
    assert (
        reloaded.human_required_reason
        == "requirement_revision_required"
    )
    assert _revisions_on_disk(task_directory) == [
        _REQREV,
    ]


# ══════════════════════════════════════════════════════════════════
# TEST 9 — completion authority blocked by drift
# ══════════════════════════════════════════════════════════════════


def _completion_service(
    *,
    repo: Path,
    task_directory: Path,
    state: AutonomousState,
    gate: object,
    coordinator_side_effect: Any = None,
) -> TaskAuditCompletionRuntimeService:
    coordinator_result = cast(
        TaskAuditCoordinatorRunResult,
        SimpleNamespace(
            state=state,
            is_legacy=False,
            gate_decision=gate,
        ),
    )

    runtime_context = AutonomousInvocationContext(
        task_directory=task_directory,
        repository_path=repo,
        claude_executable="fake-claude",
    )

    class _Coordinator:
        runtime = runtime_context

        def run(self, **_kwargs: object) -> Any:
            if coordinator_side_effect is not None:
                coordinator_side_effect()
            return coordinator_result

    return TaskAuditCompletionRuntimeService(
        coordinator=cast(TaskAuditCoordinator, _Coordinator()),
        repair_runtime=cast(Any, object()),
    )


def test_completion_authority_blocked_when_sources_drifted(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repo, _state_root, task_directory, state = (
        _bootstrap_vnext_task(
            tmp_path,
            last_stage_result="plan_exhausted",
            handoff_ready=False,
        )
    )

    (repo / "docs" / "requirements.md").write_text(
        _mutated_requirement("REQ-001"),
        encoding="utf-8",
    )

    gate = object()
    service = _completion_service(
        repo=repo,
        task_directory=task_directory,
        state=state,
        gate=gate,
    )

    decision = TaskAuditRuntimeDecision(
        action="complete",
        task_id="task-1",
        audit_cycle=1,
        requirement_revision_id=_REQREV,
        project_snapshot_id=_SNAP,
        blocking_requirement_ids=(),
        pending_requirement_ids=(),
    )

    monkeypatch.setattr(
        drift_completion_runtime,
        "decide_task_audit_runtime",
        lambda _gate: decision,
    )

    def forbidden_completion(**_kwargs: object) -> Any:
        raise AssertionError(
            "Completion Authority ran despite source drift"
        )

    monkeypatch.setattr(
        drift_completion_runtime,
        "apply_task_completion_authority",
        forbidden_completion,
    )

    result = service.run(
        state=state,
        model_max_turns=5,
        phase_b_max_interactions=2,
    )

    assert result.mode == "human_required"
    assert result.state.status == "human_required"
    assert (
        result.state.human_required_reason
        == "requirement_revision_required"
    )

    persisted = load_autonomous_state(task_directory)
    assert persisted is not None
    assert persisted.status == "human_required"
    assert persisted.last_stage_result != "task_complete"


def test_drift_during_audit_still_blocks_completion(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repo, _state_root, task_directory, state = (
        _bootstrap_vnext_task(
            tmp_path,
            last_stage_result="plan_exhausted",
            handoff_ready=False,
        )
    )

    source = repo / "docs" / "requirements.md"

    def mutate_during_audit() -> None:
        source.write_text(
            _mutated_requirement("REQ-001"),
            encoding="utf-8",
        )

    gate = object()
    service = _completion_service(
        repo=repo,
        task_directory=task_directory,
        state=state,
        gate=gate,
        coordinator_side_effect=mutate_during_audit,
    )

    decision = TaskAuditRuntimeDecision(
        action="complete",
        task_id="task-1",
        audit_cycle=1,
        requirement_revision_id=_REQREV,
        project_snapshot_id=_SNAP,
        blocking_requirement_ids=(),
        pending_requirement_ids=(),
    )

    monkeypatch.setattr(
        drift_completion_runtime,
        "decide_task_audit_runtime",
        lambda _gate: decision,
    )

    def forbidden_completion(**_kwargs: object) -> Any:
        raise AssertionError(
            "Completion Authority ran despite source drift"
        )

    monkeypatch.setattr(
        drift_completion_runtime,
        "apply_task_completion_authority",
        forbidden_completion,
    )

    result = service.run(
        state=state,
        model_max_turns=5,
        phase_b_max_interactions=2,
    )

    assert result.mode == "human_required"
    assert (
        result.state.human_required_reason
        == "requirement_revision_required"
    )


# ══════════════════════════════════════════════════════════════════
# TEST 10 — legacy compatibility
# ══════════════════════════════════════════════════════════════════


def test_legacy_task_guard_is_noop_and_resume_semantics_unchanged(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "README.md").write_text("legacy", encoding="utf-8")

    state_root = tmp_path / "state"
    task_directory = _task_directory(state_root, "legacy-1")
    task_directory.mkdir(parents=True, exist_ok=True)

    state = AutonomousState(
        task_id="legacy-1",
        repository_path=str(repo),
        task_description="legacy task",
        base_commit="abc123",
        status="paused",
        plan_required=False,
        handoff_ready=False,
        last_stage_result=None,
    )
    save_autonomous_state(state, task_directory)

    # No active revision: guard never applies, even with file changes.
    (repo / "README.md").write_text("changed", encoding="utf-8")
    assert (
        enforce_requirement_source_authority(
            state,
            task_directory,
            repository_path=repo,
        )
        is None
    )

    _patch_resume_reachability(monkeypatch)

    stage_calls: list[bool] = []

    def fake_run_single_stage(**kwargs: object) -> Any:
        stage_calls.append(True)
        current = cast(AutonomousState, kwargs["state"])
        current.status = "paused"
        current.handoff_ready = False
        current.last_stage_result = "no_marker"
        save_autonomous_state(current, task_directory)
        return (
            current,
            NO_MARKER_RESULT,
            None,
            SimpleNamespace(),
        )

    monkeypatch.setattr(
        cli,
        "_run_single_stage",
        fake_run_single_stage,
    )
    monkeypatch.setattr(
        cli,
        "_prepare_stage",
        lambda **_kwargs: None,
    )
    monkeypatch.setattr(
        cli,
        "_load_current_plan_stage",
        lambda **_kwargs: None,
    )

    recovery_calls: list[bool] = []

    def fake_recover_stage_once(**kwargs: object) -> Any:
        recovery_calls.append(True)
        current = cast(AutonomousState, kwargs["state"])
        current.status = "paused"
        current.last_stage_result = "recovery_incomplete"
        save_autonomous_state(current, task_directory)
        return current, None

    monkeypatch.setattr(
        cli,
        "_recover_stage_once",
        fake_recover_stage_once,
    )

    exit_code = main(
        _resume_argv(state_root, task_id="legacy-1")
    )

    # Legacy resume continues to a Development invocation as before.
    assert stage_calls == [True]
    # Round 2: the no_marker result continues into the bounded recovery
    # seam in the SAME invocation instead of returning to the operator.
    assert recovery_calls == [True]
    assert exit_code == 1

    reloaded = load_autonomous_state(task_directory)
    assert reloaded is not None
    assert reloaded.status == "paused"
    assert reloaded.human_required_reason is None


# ══════════════════════════════════════════════════════════════════
# TEST 11 — malformed authority keeps Phase 1 semantics
# ══════════════════════════════════════════════════════════════════


def test_malformed_active_pointer_is_authority_failure_not_drift(
    tmp_path: Path,
) -> None:
    repo, _state_root, task_directory, state = (
        _bootstrap_vnext_task(tmp_path)
    )

    active_pointer_path = (
        active_requirement_revision_path(task_directory)
    )
    active_pointer_path.write_text("{not json", encoding="utf-8")

    with pytest.raises(ActiveRequirementRevisionError):
        assert_active_requirement_sources_unchanged(
            repository_path=repo,
            task_directory=task_directory,
        )

    fail_closed = enforce_requirement_source_authority(
        state,
        task_directory,
        repository_path=repo,
    )

    assert fail_closed is not None
    assert fail_closed.status == "blocked"
    assert (
        fail_closed.failure_kind
        == "requirement_revision_invalid"
    )
    assert (
        fail_closed.last_stage_result
        == "requirement_revision_invalid"
    )
    # Never misreported as ordinary source drift.
    assert fail_closed.human_required_reason is None
    assert fail_closed.status != "human_required"

    persisted = load_autonomous_state(task_directory)
    assert persisted is not None
    assert persisted.status == "blocked"


def test_broken_frozen_revision_is_authority_failure_not_drift(
    tmp_path: Path,
) -> None:
    repo, _state_root, task_directory, state = (
        _bootstrap_vnext_task(tmp_path)
    )

    frozen = (
        requirement_revision_path(
            task_directory,
            _REQREV,
        )
        / "files"
        / "docs"
        / "requirements.md"
    )
    frozen.write_bytes(b"corrupted frozen bytes")

    with pytest.raises(RequirementRevisionIntegrityError):
        assert_active_requirement_sources_unchanged(
            repository_path=repo,
            task_directory=task_directory,
        )

    fail_closed = enforce_requirement_source_authority(
        state,
        task_directory,
        repository_path=repo,
    )

    assert fail_closed is not None
    assert fail_closed.status == "blocked"
    assert (
        fail_closed.failure_kind
        == "requirement_revision_invalid"
    )
    assert fail_closed.human_required_reason is None


# ══════════════════════════════════════════════════════════════════
# TEST 12 — idempotency after drift escalation
# ══════════════════════════════════════════════════════════════════


def test_repeated_resume_after_drift_is_stable_and_revision_free(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo, state_root, task_directory, _state = (
        _bootstrap_vnext_task(tmp_path)
    )

    (repo / "docs" / "requirements.md").write_text(
        _mutated_requirement("REQ-001"),
        encoding="utf-8",
    )

    _patch_resume_reachability(monkeypatch)
    _forbid_agent_invocations(monkeypatch)

    first_exit = main(_resume_argv(state_root))
    assert first_exit == 3

    first = load_autonomous_state(task_directory)
    assert first is not None
    assert first.status == "human_required"

    active_bytes = (
        active_requirement_revision_path(task_directory)
        .read_bytes()
    )
    revisions = _revisions_on_disk(task_directory)

    # Repeated resume: refused before any guard/continuation; state stable.
    second_exit = main(_resume_argv(state_root))
    assert second_exit == 3

    second = load_autonomous_state(task_directory)
    assert second is not None
    assert second.status == "human_required"
    assert (
        second.human_required_reason
        == "requirement_revision_required"
    )
    assert (
        second.human_required_detail
        == first.human_required_detail
    )
    assert (
        second.human_required_at
        == first.human_required_at
    )

    # No new revision, no authority mutation.
    assert _revisions_on_disk(task_directory) == revisions
    assert (
        active_requirement_revision_path(task_directory)
        .read_bytes()
        == active_bytes
    )

    # Status observability shows the structured reason.
    status_exit = main(
        [
            "autonomous-status",
            "--task-id",
            "task-1",
            "--state-root",
            str(state_root),
        ]
    )
    captured = capsys.readouterr()
    assert "requirement_revision_required" in captured.out
    assert (
        "modified: docs/requirements.md"
        in captured.out
    )
    assert status_exit == 0

    # The guard itself is write-free: another enforcement against the same
    # drifted sources never creates revisions or touches active.json.
    probe = load_autonomous_state(task_directory)
    assert probe is not None
    probe.status = "paused"
    again = enforce_requirement_source_authority(
        probe,
        task_directory,
        repository_path=repo,
    )
    assert again is not None
    assert again.status == "human_required"
    assert _revisions_on_disk(task_directory) == revisions
    assert (
        active_requirement_revision_path(task_directory)
        .read_bytes()
        == active_bytes
    )


# ══════════════════════════════════════════════════════════════════
# Controller seam guards (completion audit / recovery entry)
# ══════════════════════════════════════════════════════════════════


def test_completion_audit_entry_guard_blocks_task_audit(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repo, _state_root, task_directory, state = (
        _bootstrap_vnext_task(
            tmp_path,
            last_stage_result="plan_exhausted",
            handoff_ready=False,
        )
    )

    (repo / "docs" / "requirements.md").write_text(
        _mutated_requirement("REQ-001"),
        encoding="utf-8",
    )

    constructions: list[bool] = []

    def forbidden_factory(**_kwargs: object) -> Any:
        constructions.append(True)
        raise AssertionError(
            "Task Audit runtime constructed despite drift"
        )

    monkeypatch.setattr(
        cli,
        "_create_task_audit_completion_runtime_service",
        forbidden_factory,
    )
    monkeypatch.setattr(
        cli,
        "_create_completion_audit_service",
        forbidden_factory,
    )

    result_state, document = cli._run_completion_audit_once(
        state=state,
        task_directory=task_directory,
        repository_path=repo,
        claude_executable="fake-claude",
        max_turns=5,
        human_wait_minutes=15,
    )

    assert constructions == []
    assert document is None
    assert result_state.status == "human_required"
    assert (
        result_state.human_required_reason
        == "requirement_revision_required"
    )


def test_recovery_entry_guard_blocks_finalizer(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repo, _state_root, task_directory, state = (
        _bootstrap_vnext_task(
            tmp_path,
            status="paused",
            handoff_ready=False,
            last_stage_result="no_marker",
        )
    )

    (repo / "docs" / "requirements.md").write_text(
        _mutated_requirement("REQ-001"),
        encoding="utf-8",
    )

    def forbidden(*_args: object, **_kwargs: object) -> Any:
        raise AssertionError("recovery ran despite drift")

    monkeypatch.setattr(
        cli,
        "_can_attempt_recovery",
        forbidden,
    )
    monkeypatch.setattr(
        cli,
        "_recover_stage_once",
        forbidden,
    )

    result_state, directive = cli._run_recovery_once(
        state=state,
        task_directory=task_directory,
        repository_path=repo,
        claude_executable="fake-claude",
        max_turns=5,
        human_wait_minutes=15,
    )

    assert directive == "break"
    assert result_state.status == "human_required"
    assert (
        result_state.human_required_reason
        == "requirement_revision_required"
    )


def test_requirement_drift_persists_no_timeout_authorization_proposal(
    tmp_path: Path,
) -> None:
    repo, _, task_directory, state = _bootstrap_vnext_task(tmp_path)
    source = repo / "docs" / "requirements.md"
    source.write_text(
        _requirement_markdown(
            "REQ-001",
            behavior="Perform changed behavior.",
        ),
        encoding="utf-8",
    )

    escalated = enforce_requirement_source_authority(
        state,
        task_directory,
        repository_path=repo,
    )

    assert escalated is not None
    assert escalated.human_required_reason == "requirement_revision_required"
    request = load_human_authorization_request(task_directory)
    assert request is not None
    assert request.task_id == state.task_id
    assert request.deadline is None
    assert request.fallback is None
    assert request.status == "PENDING"
    assert request.affected_authority_surfaces == ("REQUIREMENTS",)
    assert request.current_authoritative_value[0].source_path == (
        "docs/requirements.md"
    )
    assert request.current_authoritative_value[0].value_digest != (
        request.proposed_value[0].value_digest
    )

    repeated = enforce_requirement_source_authority(
        state,
        task_directory,
        repository_path=repo,
    )
    assert repeated is not None
    assert load_human_authorization_request(task_directory) == request
