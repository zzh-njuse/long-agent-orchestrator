"""Runtime wiring of the Verification Failure diagnosis authority boundary.

The diagnosis contract (Phase E) permits at most two unresolved diagnosis
occurrences per (task, plan revision, stage). An exhausted, unrepairable,
or structurally invalid diagnosis is a Failure Escalation: the Controller
must enter the durable HUMAN_REQUIRED macro-state with a typed reason and
persist atomically. It must never leave a retryable ``verification_failed``
signal behind, and it never becomes a Human Decision.

These tests pin the runtime seam in ``apply_plan_progress`` that the unit
contract tests cannot reach.
"""

from __future__ import annotations

import json
from pathlib import Path

from long_agent_orchestrator.autonomous_plan import (
    DEFAULT_MAX_STAGE_ATTEMPTS,
    AutonomousPlanDocument,
    AutonomousPlanStage,
    save_autonomous_plan,
)
from long_agent_orchestrator.autonomous_plan_runtime import (
    apply_plan_progress,
    prepare_next_plan_stage,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
)
from long_agent_orchestrator.failure_provenance import (
    FailureSignalProvenance,
)
from long_agent_orchestrator.stage_result import (
    StageResultDocument,
    VerificationResult,
)
from long_agent_orchestrator.stage_runner import STAGE_COMPLETE_RESULT
from long_agent_orchestrator.verification import (
    VerificationCommandResult,
    VerificationRunResult,
    save_verification_result,
)
from long_agent_orchestrator.verification_failure_diagnosis import (
    VerificationFailureDiagnosticEvidence,
    build_verification_failure_diagnosis_identity,
    record_verification_failure_diagnosis,
    verification_failure_diagnosis_path,
)

TASK_ID = "diagnosis-escalation"
STAGE_ID = "stage-001"
COMMAND = "uv run pytest -q"


def _plan_stage() -> AutonomousPlanStage:
    return AutonomousPlanStage.model_validate(
        {
            "stage_id": STAGE_ID,
            "title": "Stage stage-001",
            "objective": "Implement the planned stage.",
            "dependencies": [],
            "acceptance_criteria": ["External checks pass."],
            "verification_commands": [COMMAND],
        }
    )


def _write_plan(repository: Path) -> AutonomousPlanDocument:
    plan = AutonomousPlanDocument(
        task_id=TASK_ID,
        objective="Diagnosis escalation plan",
        revision=1,
        stages=[_plan_stage()],
    )
    save_autonomous_plan(repository, plan)
    return plan


def _state(repository: Path) -> AutonomousState:
    return AutonomousState.model_validate(
        {
            "task_id": TASK_ID,
            "repository_path": str(repository),
            "task_description": "Diagnosis escalation task.",
            "base_commit": "abc123",
            "status": "running",
            "plan_required": True,
            "plan_revision": 1,
            "plan_stage_count": 1,
            "completed_plan_stages": 0,
            "current_plan_stage_id": None,
            "stage_count": 1,
            "handoff_ready": False,
        }
    )


def _failed_verification(
    repository: Path,
    *,
    completed_at: str,
) -> VerificationRunResult:
    return VerificationRunResult(
        schema_version=1,
        stage_id=STAGE_ID,
        repository_path=str(repository),
        started_at="2026-08-24T00:00:00+00:00",
        completed_at=completed_at,
        status="failed",
        passed=False,
        commands=(
            VerificationCommandResult(
                command=COMMAND,
                executed_command=COMMAND,
                status="failed",
                exit_code=1,
                stdout="",
                stderr="",
                duration_seconds=1.0,
            ),
        ),
    )


def _write_failed_verification(
    task_directory: Path,
    repository: Path,
    *,
    completed_at: str,
) -> VerificationRunResult:
    result = _failed_verification(repository, completed_at=completed_at)
    save_verification_result(task_directory, result)
    return result


def _stage_document(state: AutonomousState) -> StageResultDocument:
    return StageResultDocument(
        schema_version=1,
        stage_number=state.stage_count + 1,
        outcome="stage_complete",
        summary="The stage ran but verification failed.",
        verification=VerificationResult(
            passed=False,
            commands=[COMMAND],
        ),
        human_request=None,
    )


def _run_one_failed_attempt(
    *,
    state: AutonomousState,
    repository: Path,
    task_directory: Path,
    completed_at: str,
) -> object:
    """One development cycle: commence, fail verification, apply progress."""

    commenced = prepare_next_plan_stage(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
    )
    assert commenced is not None
    _write_failed_verification(
        task_directory,
        repository,
        completed_at=completed_at,
    )
    return apply_plan_progress(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
        stage_result=STAGE_COMPLETE_RESULT,
        stage_document=_stage_document(state),
    )


def _assert_durable_failure_escalation(
    task_directory: Path,
    *,
    reason: str,
    detail_contains: str,
    expected_provenance: FailureSignalProvenance | None = None,
) -> None:
    persisted = load_autonomous_state(task_directory)
    assert persisted.status == "human_required"
    assert persisted.human_required_reason == reason
    assert persisted.human_required_detail is not None
    assert detail_contains in persisted.human_required_detail
    # The HUMAN_REQUIRED snapshot preserves the pre-escalation facts.
    assert persisted.human_required_source_status == "paused"
    assert (
        persisted.human_required_source_last_stage_result
        == "verification_failed"
    )
    assert persisted.pending_input_type == "stage_decision"
    # The ambiguous development_blocked signal keeps its producer and
    # cause facts; typed infrastructure escalations carry no provenance
    # kind of their own.
    assert persisted.failure_signal_provenance == expected_provenance


def test_first_unresolved_failure_stays_retryable(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()
    task_directory = tmp_path / "task"
    _write_plan(repository)
    state = _state(repository)

    _run_one_failed_attempt(
        state=state,
        repository=repository,
        task_directory=task_directory,
        completed_at="2026-08-24T00:01:00+00:00",
    )

    # Occurrence 1 maps to DIAGNOSIS_RETRY: no escalation, the legacy
    # retryable signal remains for the stage-attempt machinery.
    assert state.status == "paused"
    assert state.last_stage_result == "verification_failed"
    assert state.human_required_reason is None
    persisted = load_autonomous_state(task_directory)
    assert persisted.status != "human_required"


def test_second_unresolved_failure_escalates_failure_escalation(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()
    task_directory = tmp_path / "task"
    _write_plan(repository)
    state = _state(repository)

    _run_one_failed_attempt(
        state=state,
        repository=repository,
        task_directory=task_directory,
        completed_at="2026-08-24T00:01:00+00:00",
    )
    result = _run_one_failed_attempt(
        state=state,
        repository=repository,
        task_directory=task_directory,
        completed_at="2026-08-24T00:03:00+00:00",
    )

    assert result is STAGE_COMPLETE_RESULT
    assert state.status == "human_required"
    _assert_durable_failure_escalation(
        task_directory,
        reason="development_blocked",
        detail_contains="failure escalation",
        expected_provenance=FailureSignalProvenance(
            signal="development_blocked",
            producer_domain="verification_failure_diagnosis",
            cause="diagnosis_exhausted",
            stage_id=STAGE_ID,
            attempts_used=2,
            max_attempts=DEFAULT_MAX_STAGE_ATTEMPTS,
        ),
    )


def test_unrepairable_infrastructure_attribution_escalates(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()
    task_directory = tmp_path / "task"
    _write_plan(repository)
    state = _state(repository)

    commenced = prepare_next_plan_stage(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
    )
    assert commenced is not None

    # A separately validated diagnostician (future seam) already attributed
    # the exact executed failure to verification infrastructure. The
    # runtime offers no validated verifier repair for executed failures,
    # so the Controller must escalate instead of retrying Development.
    source_result = _write_failed_verification(
        task_directory,
        repository,
        completed_at="2026-08-24T00:01:00+00:00",
    )
    identity = build_verification_failure_diagnosis_identity(
        task_id=TASK_ID,
        plan_revision=1,
        stage_id=STAGE_ID,
        development_attempt=commenced.attempts,
        commands=[COMMAND],
        source_result=source_result,
    )
    record_verification_failure_diagnosis(
        task_directory=task_directory,
        identity=identity,
        attribution="VERIFICATION_INFRASTRUCTURE",
        evidence=(
            VerificationFailureDiagnosticEvidence(
                kind="command_result",
                reference="verification-result.json#commands/0",
                summary="The executed verifier failed before any "
                "product behavior was exercised.",
            ),
        ),
        rationale="Validated attribution to verification infrastructure.",
    )

    result = apply_plan_progress(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
        stage_result=STAGE_COMPLETE_RESULT,
        stage_document=_stage_document(state),
    )

    assert result is STAGE_COMPLETE_RESULT
    assert state.status == "human_required"
    # The typed infrastructure reason is not an ambiguous signal kind,
    # so no failure-signal provenance accompanies it.
    _assert_durable_failure_escalation(
        task_directory,
        reason="verification_infrastructure_unresolved",
        detail_contains="verification infrastructure",
    )


def test_invalid_diagnosis_history_escalates_instead_of_continuing(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()
    task_directory = tmp_path / "task"
    _write_plan(repository)
    state = _state(repository)

    commenced = prepare_next_plan_stage(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
    )
    assert commenced is not None
    _write_failed_verification(
        task_directory,
        repository,
        completed_at="2026-08-24T00:01:00+00:00",
    )

    # Corrupt the durable diagnosis history: a second attempt without a
    # first attempt violates the ordered, contiguous bound.
    task_directory.mkdir(parents=True, exist_ok=True)
    verification_failure_diagnosis_path(task_directory).write_text(
        json.dumps(
            {
                "schema_version": 1,
                "diagnoses": [
                    {
                        "schema_version": 1,
                        "diagnosis_id": "VFDIAG-" + "0" * 64,
                        "diagnosis_attempt": 2,
                        "identity": {
                            "task_id": TASK_ID,
                            "plan_revision": 1,
                            "stage_id": STAGE_ID,
                            "development_attempt": 1,
                            "verification_definition_digest": "0" * 64,
                            "source_result_digest": "0" * 64,
                        },
                        "attribution": "UNRESOLVED",
                        "evidence": [
                            {
                                "kind": "command_result",
                                "reference": "verification-result.json",
                                "summary": "Orphaned attempt.",
                            }
                        ],
                        "rationale": "Orphaned attempt.",
                        "created_at": "2026-08-24T00:00:30+00:00",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    result = apply_plan_progress(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
        stage_result=STAGE_COMPLETE_RESULT,
        stage_document=_stage_document(state),
    )

    assert result is STAGE_COMPLETE_RESULT
    assert state.status == "human_required"
    _assert_durable_failure_escalation(
        task_directory,
        reason="development_blocked",
        detail_contains="could not be validated",
        expected_provenance=FailureSignalProvenance(
            signal="development_blocked",
            producer_domain="verification_failure_diagnosis",
            cause="diagnosis_history_invalid",
            stage_id=STAGE_ID,
            attempts_used=1,
            max_attempts=DEFAULT_MAX_STAGE_ATTEMPTS,
        ),
    )
