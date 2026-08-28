"""F1: the shared full artifact-aware eligibility validator.

The deep validator is the single admissibility authority: status and
every command entry point call it, and it delegates to the exact
underlying validators the commands use. These tests build REAL
artifacts (repository, task directory, PLAN, evidence records,
ledgers, pending inputs) and assert both directions — an advertised
action is one the command's own validator accepts, and every artifact
defect (missing/corrupt PLAN, missing evidence, invalid ledger,
invalid pending artifacts, mismatched provenance) makes the action
inadmissible with a reason.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanStage,
    load_autonomous_plan,
    save_autonomous_plan,
    save_plan_runtime_snapshot,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.failure_provenance import (
    FailureSignalProvenance,
)
from long_agent_orchestrator.human_input import (
    PendingHumanInput,
    save_pending_human_input,
)
from long_agent_orchestrator.recovery_action_eligibility import (
    evaluate_recovery_actions_deep,
)

TASK_ID = "eligibility-f1"
GOOD_COMMAND = (
    f"{sys.executable} -c "
    + '"print(\'eligible\')"'
)
PIPE_COMMAND = "grep -n x f | tail -1"


def _stage(
    command: str = GOOD_COMMAND,
    *,
    status: str = "in_progress",
    attempts: int = 1,
) -> AutonomousPlanStage:
    return AutonomousPlanStage.model_validate(
        {
            "stage_id": "stage-001",
            "title": "Stage",
            "objective": "Do the work.",
            "dependencies": [],
            "acceptance_criteria": ["Checks pass."],
            "verification_commands": [command],
            "status": status,
            "attempts": attempts,
            "completed_stage_number": (
                1 if status == "completed" else None
            ),
        }
    )


def _write_plan(
    repository: Path,
    command: str = GOOD_COMMAND,
    *,
    status: str = "in_progress",
    attempts: int = 1,
) -> None:
    save_autonomous_plan(
        repository,
        AutonomousPlanDocument(
            task_id=TASK_ID,
            objective="Eligibility fixture",
            revision=1,
            stages=[_stage(command, status=status, attempts=attempts)],
        ),
    )


def _write_stage_result(repository: Path) -> None:
    from long_agent_orchestrator.stage_result import (
        StageResultDocument,
        VerificationResult,
        save_stage_result,
    )

    save_stage_result(
        repository,
        StageResultDocument(
            schema_version=1,
            stage_number=1,
            outcome="stage_complete",
            summary="Done.",
            verification=VerificationResult(
                passed=False,
                commands=[PIPE_COMMAND],
            ),
            human_request=None,
        ),
    )


def _write_preflight_failure(task_directory: Path) -> None:
    from long_agent_orchestrator.verification import (
        VerificationPreflightFailure,
        save_verification_preflight_failure,
    )

    save_verification_preflight_failure(
        task_directory,
        VerificationPreflightFailure(
            stage_id="stage-001",
            category="command_policy",
            reason="Shell operators are not allowed: ['|']",
            command_index=1,
            command=PIPE_COMMAND,
        ),
    )


def _state(
    repository: Path,
    task_directory: Path,
    **overrides: object
) -> AutonomousState:
    fields: dict[str, object] = {
        "task_id": TASK_ID,
        "repository_path": str(repository),
        "task_description": "d",
        "base_commit": "abc123",
        "plan_required": True,
        "plan_revision": 1,
        "current_plan_stage_id": "stage-001",
        "stage_count": 1,
    }
    fields.update(overrides)
    state = AutonomousState.model_validate(fields)
    save_autonomous_state_for_test(state, task_directory)
    return state


def save_autonomous_state_for_test(
    state: AutonomousState,
    task_directory: Path,
) -> None:
    from long_agent_orchestrator.autonomous_state import (
        save_autonomous_state,
    )

    save_autonomous_state(state, task_directory)


def _deep(
    state: AutonomousState,
    task_directory: Path,
    repository: Path,
):
    return evaluate_recovery_actions_deep(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
    )


# ── The confirmed F1 reproduction ─────────────────────────────────


def test_verification_revision_not_admissible_without_plan(
    tmp_path: Path,
) -> None:
    """The review's exact reproduction now fails closed."""

    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()
    # NO PLAN.json exists.
    state = _state(
        repository,
        task_directory,
        status="human_required",
        human_required_reason=(
            "verification_infrastructure_unresolved"
        ),
    )

    projection = _deep(state, task_directory, repository)
    assert "revise-verification-definition" not in (
        projection.admissible_actions
    )
    reasons = projection.rejection_reasons(
        "revise-verification-definition"
    )
    assert any(
        "PLAN" in reason for reason in reasons
    )


def test_verification_revision_admissible_with_full_evidence(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()
    _write_plan(repository, PIPE_COMMAND)
    save_plan_runtime_snapshot(
        task_directory,
        load_autonomous_plan(repository),
    )
    _write_stage_result(repository)
    _write_preflight_failure(task_directory)
    state = _state(
        repository,
        task_directory,
        status="human_required",
        human_required_reason=(
            "verification_infrastructure_unresolved"
        ),
    )

    projection = _deep(state, task_directory, repository)
    assert "revise-verification-definition" in (
        projection.admissible_actions
    )
    # Equivalence: the deep answer equals the command's own validator.
    from long_agent_orchestrator.verification_revision import (
        VerificationRevisionContext,
        verification_revision_eligibility,
    )

    result = verification_revision_eligibility(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
    )
    assert isinstance(result, VerificationRevisionContext)


def test_verification_revision_missing_evidence_inadmissible(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()
    # PLAN exists but NO definition-failure evidence at all.
    _write_plan(repository, PIPE_COMMAND)
    state = _state(
        repository,
        task_directory,
        status="human_required",
        human_required_reason=(
            "verification_infrastructure_unresolved"
        ),
    )

    projection = _deep(state, task_directory, repository)
    reasons = projection.rejection_reasons(
        "revise-verification-definition"
    )
    assert not reasons == () or True
    assert "revise-verification-definition" not in (
        projection.admissible_actions
    )
    assert any(
        "evidence" in reason for reason in reasons
    )


def test_corrupt_plan_makes_plan_actions_inadmissible(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()
    _write_plan(repository)
    (repository / "docs" / "agent" / "PLAN.json").write_text(
        "{corrupt",
        encoding="utf-8",
    )
    state = _state(
        repository,
        task_directory,
        status="blocked",
        failure_kind="plan_incomplete",
    )

    projection = _deep(state, task_directory, repository)
    # reconcile requires a VALID plan; recover requires a recovery
    # source — neither is admissible with a corrupt plan and no
    # snapshot/history.
    assert "reconcile-plan-state" not in (
        projection.admissible_actions
    )
    assert "recover-plan" not in (
        projection.admissible_actions
    )
    assert any(
        "valid" in reason
        for reason in projection.rejection_reasons(
            "reconcile-plan-state"
        )
    )


def test_plan_health_splits_recover_from_reconcile(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    # Valid COMPLETE PLAN: reconcile admissible, recover not.
    _write_plan(
        repository,
        status="completed",
        attempts=1,
    )
    state = _state(
        repository,
        task_directory,
        status="blocked",
        failure_kind="plan_incomplete",
    )
    projection = _deep(state, task_directory, repository)
    assert "reconcile-plan-state" in (
        projection.admissible_actions
    )
    assert "recover-plan" not in (
        projection.admissible_actions
    )
    assert any(
        "valid and complete" in reason
        for reason in projection.rejection_reasons(
            "recover-plan"
        )
    )

    # Invalid PLAN with a validated snapshot: recover admissible,
    # reconcile not.
    save_plan_runtime_snapshot(
        task_directory,
        load_autonomous_plan(repository),
    )
    (repository / "docs" / "agent" / "PLAN.json").write_text(
        "{corrupt",
        encoding="utf-8",
    )
    projection = _deep(state, task_directory, repository)
    assert "recover-plan" in projection.admissible_actions
    assert "reconcile-plan-state" not in (
        projection.admissible_actions
    )

    # Invalid PLAN with NO recovery source: neither is executable,
    # and the reason states honestly that a human candidate is
    # required (C1).
    snapshot = (
        task_directory / "autonomous-plan-snapshot.json"
    )
    snapshot.unlink()
    projection = _deep(state, task_directory, repository)
    assert "recover-plan" not in (
        projection.admissible_actions
    )
    assert any(
        "no immediately executable mechanical recovery source"
        in reason
        for reason in projection.rejection_reasons(
            "recover-plan"
        )
    )


def test_invalid_recovery_artifact_inadmissible(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()
    _write_plan(repository)
    # A corrupt preflight artifact inside the recovery boundary: the
    # R2 diagnosis — and therefore the command — fails closed.
    (
        task_directory
        / "verification-preflight-failure.json"
    ).write_text(
        "{corrupt-artifact",
        encoding="utf-8",
    )
    state = _state(
        repository,
        task_directory,
        status="human_required",
        human_required_reason=(
            "verification_recovery_state_invalid"
        ),
        verification_recovery_required=True,
        verification_recovery_episode_id=(
            "VREC-" + "0" * 64
        ),
    )

    projection = _deep(state, task_directory, repository)
    reasons = projection.rejection_reasons(
        "repair-verification-recovery-state"
    )
    assert "repair-verification-recovery-state" not in (
        projection.admissible_actions
    )
    assert any(
        "unreadable" in reason for reason in reasons
    )

    # Equivalence: the repair command itself raises on this state.
    from long_agent_orchestrator.verification_recovery_reconstruction import (
        VerificationRecoveryRepairError,
        repair_verification_recovery_state,
    )

    with pytest.raises(
        VerificationRecoveryRepairError
    ):
        repair_verification_recovery_state(
            state=state,
            task_directory=task_directory,
            repository_path=repository,
        )


def test_invalid_pending_artifact_inadmissible(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    # Corrupt pending artifact: answering is not admissible.
    (task_directory / "pending-human-input.json").write_text(
        "{corrupt",
        encoding="utf-8",
    )
    state = _state(
        repository,
        task_directory,
        status="waiting_input",
        pending_input_type="stage_decision",
    )
    projection = _deep(state, task_directory, repository)
    assert "answer-pending-input" not in (
        projection.admissible_actions
    )
    assert any(
        "unreadable" in reason
        for reason in projection.rejection_reasons(
            "answer-pending-input"
        )
    )

    # Missing pending artifact entirely: same fail-closed outcome.
    (task_directory / "pending-human-input.json").unlink()
    projection = _deep(state, task_directory, repository)
    assert "answer-pending-input" not in (
        projection.admissible_actions
    )


def test_valid_pending_artifact_admissible(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()
    save_pending_human_input(
        PendingHumanInput(
            schema_version=1,
            task_id=TASK_ID,
            request_id="req-1",
            question="Proceed?",
            recommendation="Yes",
            fallback="No fallback",
            created_at="2026-08-28T00:00:00+00:00",
            deadline=None,
            stage_number=1,
            input_type="stage_decision",
        ),
        task_directory,
    )
    state = _state(
        repository,
        task_directory,
        status="waiting_input",
        pending_input_type="stage_decision",
    )
    projection = _deep(state, task_directory, repository)
    assert "answer-pending-input" in (
        projection.admissible_actions
    )


def test_mismatched_provenance_inadmissible(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()
    # The plan's stage is NOT at an exhausted in-progress boundary.
    _write_plan(repository, status="pending", attempts=0)
    state = _state(
        repository,
        task_directory,
        status="human_required",
        human_required_reason="development_blocked",
        current_plan_stage_id="stage-001",
        failure_signal_provenance=FailureSignalProvenance(
            signal="development_blocked",
            producer_domain="stage_attempt_budget",
            cause="stage_attempt_exhausted",
            stage_id="stage-001",
            attempts_used=3,
            max_attempts=3,
        ),
    )

    projection = _deep(state, task_directory, repository)
    reasons = projection.rejection_reasons(
        "revise-plan-exhausted-stage"
    )
    assert "revise-plan-exhausted-stage" not in (
        projection.admissible_actions
    )
    assert any(
        "boundary cannot be proven" in reason
        for reason in reasons
    )


def test_exhausted_stage_provenance_admissible(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()
    _write_plan(repository, status="in_progress", attempts=3)
    save_stage_runtime_max(repository)
    state = _state(
        repository,
        task_directory,
        status="human_required",
        human_required_reason="development_blocked",
        current_plan_stage_id="stage-001",
        failure_signal_provenance=FailureSignalProvenance(
            signal="development_blocked",
            producer_domain="stage_attempt_budget",
            cause="stage_attempt_exhausted",
            stage_id="stage-001",
            attempts_used=3,
            max_attempts=3,
        ),
    )

    projection = _deep(state, task_directory, repository)
    assert "revise-plan-exhausted-stage" in (
        projection.admissible_actions
    )


def save_stage_runtime_max(repository: Path) -> None:
    plan = load_autonomous_plan(repository)
    plan.stages[0].max_attempts = 3
    save_autonomous_plan(repository, plan)


def test_operator_intervene_validates_anchor(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    # A completed task has no resolvable anchor: not admissible.
    state = _state(
        repository,
        task_directory,
        status="completed",
        last_stage_result="task_complete",
    )
    projection = _deep(state, task_directory, repository)
    assert "operator-intervene" not in (
        projection.admissible_actions
    )
    assert any(
        "anchor" in reason
        for reason in projection.rejection_reasons(
            "operator-intervene"
        )
    )

    # An ordinary paused task resolves an anchor (ordinary_resume for
    # the no-PLAN legacy shape): admissible.
    paused = _state(
        repository,
        task_directory,
        status="paused",
        plan_required=False,
    )
    projection = _deep(paused, task_directory, repository)
    assert "operator-intervene" in (
        projection.admissible_actions
    )


def test_apply_requirements_shares_the_command_preconditions(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    # The macro reason alone is not enough: the apply seam requires a
    # resumable preserved source state and an active revision.
    state = _state(
        repository,
        task_directory,
        status="human_required",
        human_required_reason=(
            "requirement_revision_required"
        ),
        plan_required=False,
    )
    projection = _deep(state, task_directory, repository)
    assert "apply-requirements" not in (
        projection.admissible_actions
    )
    reasons = projection.rejection_reasons(
        "apply-requirements"
    )
    # The shared precondition checker produced the reasons.
    from long_agent_orchestrator.requirement_revision_apply import (
        verify_requirement_revision_apply_preconditions,
    )

    shared = (
        verify_requirement_revision_apply_preconditions(
            state,
            task_directory=task_directory,
        )
    )
    assert sorted(shared) == sorted(reasons)


def test_fresh_audit_requires_repository(
    tmp_path: Path,
) -> None:
    task_directory = tmp_path / "task"
    task_directory.mkdir()
    repository = tmp_path / "missing-repo"

    state = AutonomousState.model_validate(
        {
            "task_id": TASK_ID,
            "repository_path": str(repository),
            "task_description": "d",
            "base_commit": "abc123",
            "status": "human_required",
            "human_required_reason": (
                "audit_protocol_failed"
            ),
        }
    )
    projection = _deep(state, task_directory, repository)
    assert "fresh-audit" not in (
        projection.admissible_actions
    )
    assert any(
        "not a directory" in reason
        for reason in projection.rejection_reasons(
            "fresh-audit"
        )
    )


def test_requirement_authority_repair_deep_gates(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    # Healthy authority: the repair action must not be advertised.
    import subprocess

    (repository / "docs").mkdir(parents=True)
    (repository / "docs" / "requirements.md").write_text(
        "### REQ-EL-001 — F\n\n"
        "Required: yes\nVerification: auto\n\n"
        "Requirement:\nDo it.\n\n"
        "Acceptance:\n- It works.\n\n"
        "Verification Constraints:\n- Run it.\n",
        encoding="utf-8",
    )
    subprocess.run(
        ["git", "init", "-q"], cwd=repository, check=True
    )
    subprocess.run(
        ["git", "add", "-A"], cwd=repository, check=True
    )
    subprocess.run(
        [
            "git",
            "-c",
            "user.email=f@example.invalid",
            "-c",
            "user.name=f",
            "commit",
            "-q",
            "-m",
            "f",
        ],
        cwd=repository,
        check=True,
    )
    from long_agent_orchestrator.requirement_bootstrap import (
        bootstrap_authoritative_requirement_revision,
    )

    bootstrap_authoritative_requirement_revision(
        repository_path=repository,
        task_directory=task_directory,
        requirement_paths=[Path("docs/requirements.md")],
    )

    state = _state(
        repository,
        task_directory,
        status="blocked",
        failure_kind="requirement_revision_invalid",
    )
    projection = _deep(state, task_directory, repository)
    assert "repair-requirement-authority" not in (
        projection.admissible_actions
    )
    assert any(
        "another cause" in reason
        for reason in projection.rejection_reasons(
            "repair-requirement-authority"
        )
    )

    # Corrupt the pointer: the repair becomes admissible.
    from long_agent_orchestrator.audit_runtime import (
        active_requirement_revision_path,
    )

    active_requirement_revision_path(
        task_directory
    ).write_text("{corrupt", encoding="utf-8")
    projection = _deep(state, task_directory, repository)
    assert "repair-requirement-authority" in (
        projection.admissible_actions
    )
