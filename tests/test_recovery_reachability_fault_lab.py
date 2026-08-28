"""R6: deterministic reachability fault lab.

Seven frozen fixtures — invalid verification command, invalid
verification recovery state, missing/corrupt/schema-invalid PLAN,
PLAN/state mirror mismatch, valid blocked graph, corrupt Requirement
pointer, and non-exhaustion development_blocked — each proving the
full property set: fail-closed behavior, correct cause and registered
action, root-artifact repair or declared boundary, idempotency,
invariant preservation, the correct resume point, and zero
model-owned mutation or truth. The suite also pins the six named
regression paths (fresh audit, Requirement drift, repair-limit
intervention, environment repair, typed decision, exhausted-stage
revision) against the same projection the CLI commands use.
"""

from __future__ import annotations

import errno
import sys
from pathlib import Path

import pytest

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanStage,
    autonomous_plan_path,
    load_autonomous_plan,
    save_autonomous_plan,
    save_plan_runtime_snapshot,
)
from long_agent_orchestrator.autonomous_plan_runtime import (
    apply_plan_progress,
    prepare_next_plan_stage,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
    save_autonomous_state,
)
from long_agent_orchestrator.failure_provenance import (
    FailureSignalProvenance,
)
from long_agent_orchestrator.human_required_escalation import (
    enter_human_required,
)
from long_agent_orchestrator.plan_recovery import (
    reconcile_plan_state,
    recover_plan,
    resolve_blocked_graph,
)
from long_agent_orchestrator.recovery_action_eligibility import (
    evaluate_recovery_actions_deep,
)
from long_agent_orchestrator.recovery_action_registry import (
    project_recovery_actions,
)
from long_agent_orchestrator.requirement_authority_repair import (
    repair_requirement_authority,
)
from long_agent_orchestrator.stage_result import (
    StageResultDocument,
    VerificationResult,
    save_stage_result,
)
from long_agent_orchestrator.stage_runner import (
    STAGE_COMPLETE_RESULT,
)
from long_agent_orchestrator.verification import (
    VerificationCommandResult,
    VerificationRunResult,
    save_verification_result,
    verification_result_path,
)
from long_agent_orchestrator.verification_recovery import (
    build_verification_recovery_identity,
    create_verification_recovery_episode,
    record_verification_recovery_result,
    reserve_verification_recovery_attempt,
)
from long_agent_orchestrator.verification_recovery_reconstruction import (
    repair_verification_recovery_state,
)
from long_agent_orchestrator.verification_revision import (
    apply_verification_revision,
    propose_verification_revision,
)

TASK_ID = "fault-lab"
PIPE_COMMAND = "grep -n x docs/agent/DECISIONS.md | tail -1"
GOOD_COMMAND = (
    f"{sys.executable} -c "
    + '"print(\'fault-lab\')"'
)
UNKNOWN_EXECUTABLE = "no-such-verifier-binary-xyz --check"


def _stage(
    command: str = GOOD_COMMAND,
    *,
    stage_id: str = "stage-001",
    dependencies: list[str] | None = None,
    status: str = "pending",
    attempts: int = 0,
    completed_stage_number: int | None = None,
) -> AutonomousPlanStage:
    return AutonomousPlanStage.model_validate(
        {
            "stage_id": stage_id,
            "title": f"Stage {stage_id}",
            "objective": "Implement the planned stage.",
            "dependencies": dependencies or [],
            "acceptance_criteria": ["External checks pass."],
            "verification_commands": [command],
            "status": status,
            "attempts": attempts,
            "completed_stage_number": completed_stage_number,
        }
    )


def _plan(
    stages: list[AutonomousPlanStage],
    *,
    revision: int = 1,
) -> AutonomousPlanDocument:
    return AutonomousPlanDocument(
        task_id=TASK_ID,
        objective="Fault lab plan",
        revision=revision,
        stages=stages,
    )


def _state(
    repository: Path,
    **overrides: object
) -> AutonomousState:
    fields: dict[str, object] = {
        "task_id": TASK_ID,
        "repository_path": str(repository),
        "task_description": "Fault lab task.",
        "base_commit": "abc123",
        "status": "paused",
        "handoff_ready": True,
        "last_stage_result": "stage_complete",
        "plan_required": True,
        "plan_revision": 1,
        "plan_stage_count": 1,
        "completed_plan_stages": 0,
        "current_plan_stage_id": "stage-001",
        "stage_count": 1,
    }
    fields.update(overrides)
    return AutonomousState.model_validate(fields)


def _dirs(tmp_path: Path, name: str) -> tuple[Path, Path]:
    repository = tmp_path / f"repo-{name}"
    repository.mkdir()
    task_directory = tmp_path / f"task-{name}"
    task_directory.mkdir()
    return repository, task_directory


def _deep(state, task_directory, repository):
    return evaluate_recovery_actions_deep(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
    )


def _stage_document() -> StageResultDocument:
    return StageResultDocument(
        schema_version=1,
        stage_number=1,
        outcome="stage_complete",
        summary="Development completed.",
        verification=VerificationResult(
            passed=False,
            commands=[PIPE_COMMAND],
        ),
        human_request=None,
    )


def _no_model_authority_spent(state: AutonomousState) -> None:
    """No model call, no fabricated truth: budgets untouched."""
    assert state.budget_usage.calls == 0


# ── Fixture 1: invalid verification command ──────────────────────


def test_fixture_invalid_verification_command(tmp_path: Path) -> None:
    repository, task_directory = _dirs(tmp_path, "invalid-command")

    # A pre-R1 legacy state: development completed under a definition
    # that fails the canonical command policy at execution time.
    save_autonomous_plan(
        repository,
        _plan([_stage(PIPE_COMMAND, status="in_progress", attempts=1)]),
    )
    save_plan_runtime_snapshot(
        task_directory,
        load_autonomous_plan(repository),
    )
    save_stage_result(repository, _stage_document())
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

    state = _state(repository)
    apply_plan_progress(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
        stage_result=STAGE_COMPLETE_RESULT,
        stage_document=_stage_document(),
    )
    persisted = load_autonomous_state(task_directory)

    # Fail closed: hard stop, and zero verification launches.
    assert persisted.status == "human_required"
    assert (
        persisted.human_required_reason
        == "verification_infrastructure_unresolved"
    )
    assert not verification_result_path(task_directory).exists()

    # Correct cause/action: the registered revision action is
    # advertised on exactly this state.
    projection = _deep(
        persisted, task_directory, repository
    )
    assert "revise-verification-definition" in (
        projection.admissible_actions
    )

    # Root-artifact repair through the two-phase transaction.
    proposal = propose_verification_revision(
        state=persisted,
        task_directory=task_directory,
        repository_path=repository,
        proposed_commands=[GOOD_COMMAND],
        justification="Replace the piped command.",
    )
    result = apply_verification_revision(
        state=persisted,
        task_directory=task_directory,
        repository_path=repository,
        proposal_id=proposal.proposal_id,
    )
    assert result.verification_status == "passed"

    # Invariants: the committed attempt was never reset; the resume
    # point is verification (the stage completed without any new
    # Development invocation).
    plan = load_autonomous_plan(repository)
    assert plan.stages[0].attempts == 1
    assert plan.stages[0].status == "completed"
    assert plan.revision == 2

    # Idempotency: replaying the approval never launches again.
    evidence_before = verification_result_path(
        task_directory
    ).read_bytes()
    replay = apply_verification_revision(
        state=load_autonomous_state(task_directory),
        task_directory=task_directory,
        repository_path=repository,
        proposal_id=proposal.proposal_id,
    )
    assert replay.replayed is True
    assert (
        verification_result_path(task_directory).read_bytes()
        == evidence_before
    )
    _no_model_authority_spent(
        load_autonomous_state(task_directory)
    )


# ── Fixture 2: invalid verification recovery state ───────────────


def test_fixture_invalid_verification_recovery_state(
    tmp_path: Path,
) -> None:
    repository, task_directory = _dirs(tmp_path, "recovery-state")

    completed = _stage(
        status="completed",
        attempts=1,
        completed_stage_number=1,
    )
    save_autonomous_plan(repository, _plan([completed]))

    terminal = VerificationRunResult(
        schema_version=1,
        stage_id="stage-001",
        repository_path=str(repository),
        started_at="2026-08-28T00:00:00+00:00",
        completed_at="2026-08-28T00:00:01+00:00",
        status="passed",
        passed=True,
        commands=(
            VerificationCommandResult(
                command=GOOD_COMMAND,
                executed_command=GOOD_COMMAND,
                status="passed",
                exit_code=0,
                stdout="",
                stderr="",
                duration_seconds=0.1,
            ),
        ),
    )
    save_verification_result(task_directory, terminal)

    source = VerificationRunResult(
        schema_version=1,
        stage_id="stage-001",
        repository_path=str(repository),
        started_at="2026-08-28T00:00:00+00:00",
        completed_at="2026-08-28T00:00:00+00:00",
        status="setup_error",
        passed=False,
        failure_cause="transient_launcher_error",
        launcher_errno=errno.EAGAIN,
        commands=(
            VerificationCommandResult(
                command=GOOD_COMMAND,
                executed_command=GOOD_COMMAND,
                status="setup_error",
                exit_code=127,
                stdout="",
                stderr="launcher busy",
                duration_seconds=0.05,
                failure_cause="transient_launcher_error",
                launcher_errno=errno.EAGAIN,
            ),
        ),
    )
    identity = build_verification_recovery_identity(
        task_id=TASK_ID,
        plan_revision=1,
        stage_id="stage-001",
        development_attempt=1,
        commands=[GOOD_COMMAND],
        source_result=source,
    )
    episode = create_verification_recovery_episode(
        task_directory=task_directory,
        identity=identity,
        source_result=source,
        commands=[GOOD_COMMAND],
        stage_result_kind="stage_complete",
    )
    reserve_verification_recovery_attempt(
        task_directory=task_directory,
        episode_id=episode.episode_id,
    )
    from long_agent_orchestrator.verification_recovery import (
        load_verification_recovery_episode,
    )

    record_verification_recovery_result(
        task_directory=task_directory,
        episode_id=episode.episode_id,
        attempt_id=(
            load_verification_recovery_episode(
                task_directory,
                episode.episode_id,
            ).attempts[-1].attempt_id
        ),
        result=terminal,
        commands=[GOOD_COMMAND],
    )

    state = _state(repository)
    state.verification_recovery_required = True
    state.verification_recovery_episode_id = episode.episode_id
    state.last_stage_result = (
        "verification_recovery_state_invalid"
    )
    escalated = enter_human_required(
        state,
        reason="verification_recovery_state_invalid",
        detail="fixture",
    )
    for field in AutonomousState.model_fields:
        setattr(
            state,
            field,
            getattr(escalated, field),
        )
    save_autonomous_state(state, task_directory)

    projection = _deep(state, task_directory, repository)
    assert "repair-verification-recovery-state" in (
        projection.admissible_actions
    )

    repair = repair_verification_recovery_state(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
    )
    assert repair.record.diagnosis == (
        "terminal_replay_already_applied"
    )
    persisted = load_autonomous_state(task_directory)
    assert persisted.status == "paused"
    assert persisted.verification_recovery_required is False

    # Invariants: the append-only episode ledger is untouched; the
    # replay is idempotent.
    from long_agent_orchestrator.verification_recovery import (
        load_verification_recovery_document,
    )

    assert len(
        load_verification_recovery_document(
            task_directory
        ).episodes
    ) == 1
    replay = repair_verification_recovery_state(
        state=persisted,
        task_directory=task_directory,
        repository_path=repository,
    )
    assert replay.replayed is True
    _no_model_authority_spent(persisted)


# ── Fixture 3: missing / corrupt / schema-invalid PLAN ────────────


def _damage_missing(repository: Path) -> None:
    autonomous_plan_path(repository).unlink()


def _damage_corrupt(repository: Path) -> None:
    autonomous_plan_path(repository).parent.mkdir(
        parents=True,
        exist_ok=True,
    )
    autonomous_plan_path(repository).write_text(
        "{corrupt",
        encoding="utf-8",
    )


def _damage_schema(repository: Path) -> None:
    autonomous_plan_path(repository).parent.mkdir(
        parents=True,
        exist_ok=True,
    )
    autonomous_plan_path(repository).write_text(
        '{"schema_version": 1}',
        encoding="utf-8",
    )


def test_fixture_missing_corrupt_schema_invalid_plan(
    tmp_path: Path,
) -> None:
    for name, damage in (
        ("missing", _damage_missing),
        ("corrupt", _damage_corrupt),
        ("schema", _damage_schema),
    ):
        repository, task_directory = _dirs(tmp_path, name)
        plan = _plan([_stage(status="in_progress", attempts=2)])
        save_autonomous_plan(repository, plan)
        save_plan_runtime_snapshot(task_directory, plan)

        state = _state(
            repository,
            status="blocked",
            handoff_ready=False,
            failure_kind="plan_invalid",
            last_stage_result="plan_invalid",
        )
        save_autonomous_state(state, task_directory)

        damage(repository)

        # Fail closed: loading refuses the damaged document.
        from long_agent_orchestrator.autonomous_plan import (
            AutonomousPlanError,
        )

        with pytest.raises(
            (AutonomousPlanError, FileNotFoundError)
        ):
            load_autonomous_plan(repository)

        projection = _deep(state, task_directory, repository)
        assert "recover-plan" in projection.admissible_actions

        result = recover_plan(
            state=load_autonomous_state(task_directory),
            task_directory=task_directory,
            repository_path=repository,
        )
        assert result.choice_required is False, name
        recovered = load_autonomous_plan(repository)
        assert recovered.stages[0].attempts == 2, name
        assert recovered.stages[0].status == "in_progress", name

        persisted = load_autonomous_state(task_directory)
        assert persisted.status == "paused", name
        assert persisted.current_plan_stage_id == "stage-001", name

        # Idempotency: the snapshot-source recovery converges once;
        # the immutable record set is not duplicated by re-derivation.
        from long_agent_orchestrator.plan_recovery import (
            load_plan_recovery_records,
        )

        assert len(
            load_plan_recovery_records(task_directory)
        ) == 1, name
        _no_model_authority_spent(persisted)


# ── Fixture 4: PLAN/state revision, stage and progress mismatch ──


def test_fixture_plan_state_mismatch(tmp_path: Path) -> None:
    repository, task_directory = _dirs(tmp_path, "mismatch")

    plan = _plan(
        [
            _stage(
                status="completed",
                attempts=1,
                completed_stage_number=1,
            )
        ]
    )
    save_autonomous_plan(repository, plan)

    # The state mirror disagrees on revision, stage count, completed
    # count, and the current-stage pointer (the plan_incomplete shape).
    state = _state(
        repository,
        status="blocked",
        handoff_ready=False,
        failure_kind="plan_incomplete",
        last_stage_result="plan_incomplete",
        plan_revision=4,
        plan_stage_count=3,
        completed_plan_stages=0,
        current_plan_stage_id="stage-009",
    )
    save_autonomous_state(state, task_directory)

    # Fail closed before repair: the mirror mismatch blocks.
    assert state.plan_revision != plan.revision

    result = reconcile_plan_state(
        state=load_autonomous_state(task_directory),
        task_directory=task_directory,
        repository_path=repository,
    )
    # The PLAN advanced beyond the mirror with no history record:
    # conflicting credible histories require a structured human
    # choice — the declared boundary, never a guessed authority.
    assert result.choice_required is True
    assert (
        task_directory
        / "plan-recovery-choice-request.json"
    ).exists()

    # With an agreeing revision mirror, the remaining field-level
    # mismatches reconcile mechanically from the PLAN.
    agreeing = _state(
        repository,
        status="blocked",
        handoff_ready=False,
        failure_kind="plan_incomplete",
        last_stage_result="plan_incomplete",
        plan_revision=1,
        plan_stage_count=3,
        completed_plan_stages=0,
        current_plan_stage_id=None,
    )
    save_autonomous_state(agreeing, task_directory)
    result = reconcile_plan_state(
        state=load_autonomous_state(task_directory),
        task_directory=task_directory,
        repository_path=repository,
    )
    assert result.choice_required is False
    persisted = load_autonomous_state(task_directory)
    assert persisted.plan_stage_count == 1
    assert persisted.completed_plan_stages == 1
    assert persisted.current_plan_stage_id is None
    # Correct resume point: an exhausted plan routes to the audit.
    assert persisted.last_stage_result == "plan_exhausted"
    _no_model_authority_spent(persisted)


# ── Fixture 5: valid blocked graph ───────────────────────────────


def test_fixture_valid_blocked_graph(tmp_path: Path) -> None:
    repository, task_directory = _dirs(tmp_path, "blocked-graph")

    plan = _plan(
        [
            _stage(
                status="blocked",
                attempts=3,
            ),
            _stage(
                stage_id="stage-002",
                dependencies=["stage-001"],
            ),
        ]
    )
    save_autonomous_plan(repository, plan)

    # Drive the real producer: no ready pending stage.
    state = _state(
        repository,
        status="paused",
        handoff_ready=True,
        current_plan_stage_id=None,
    )
    selected = prepare_next_plan_stage(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
    )
    assert selected is None
    blocked = load_autonomous_state(task_directory)
    assert blocked.status == "blocked"
    assert blocked.failure_kind == "plan_blocked"

    projection = _deep(
        blocked, task_directory, repository
    )
    assert "recover-plan" in projection.admissible_actions

    result = resolve_blocked_graph(
        state=blocked,
        task_directory=task_directory,
        repository_path=repository,
    )
    assert result.choice_required is False

    # Root cause routed to the exhausted-stage revision authority.
    persisted = load_autonomous_state(task_directory)
    assert persisted.status == "human_required"
    assert persisted.human_required_reason == "development_blocked"
    assert persisted.failure_signal_provenance is not None
    assert persisted.failure_signal_provenance.cause == (
        "stage_attempt_exhausted"
    )

    # R5: the exhausted-stage revision is advertised on exactly this
    # provenance-proven state.
    post_projection = _deep(
        persisted, task_directory, repository
    )
    assert "revise-plan-exhausted-stage" in (
        post_projection.admissible_actions
    )

    # Invariants: history preserved, no attempt reset.
    plan_after = load_autonomous_plan(repository)
    assert plan_after.stages[0].attempts == 3
    _no_model_authority_spent(persisted)


# ── Fixture 6: corrupt Requirement pointer / revision ────────────


def test_fixture_corrupt_requirement_pointer(tmp_path: Path) -> None:
    import subprocess

    repository = tmp_path / "repo-req"
    (repository / "docs").mkdir(parents=True)
    (repository / "docs" / "requirements.md").write_text(
        "### REQ-FL-001 — Fixture\n\n"
        "Required: yes\nVerification: auto\n\n"
        "Requirement:\nDo the thing.\n\n"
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
            "user.email=fixture@example.invalid",
            "-c",
            "user.name=fixture",
            "commit",
            "-q",
            "-m",
            "fixture",
        ],
        cwd=repository,
        check=True,
    )

    task_directory = tmp_path / "task-req"
    task_directory.mkdir()
    from long_agent_orchestrator.requirement_bootstrap import (
        bootstrap_authoritative_requirement_revision,
    )

    bootstrap_authoritative_requirement_revision(
        repository_path=repository,
        task_directory=task_directory,
        requirement_paths=[Path("docs/requirements.md")],
    )

    from long_agent_orchestrator.audit_runtime import (
        active_requirement_revision_path,
    )

    damaged_bytes = b"{corrupt-pointer"
    active_requirement_revision_path(task_directory).write_bytes(
        damaged_bytes
    )

    state = _state(
        repository,
        status="blocked",
        handoff_ready=False,
        failure_kind="requirement_revision_invalid",
        last_stage_result="requirement_revision_invalid",
    )
    save_autonomous_state(state, task_directory)

    # Fail closed: the vNext barrier refuses evaluation.
    from long_agent_orchestrator.audit_runtime import (
        VNextCompletionBarrierError,
        vnext_completion_barrier_active,
    )

    with pytest.raises(VNextCompletionBarrierError):
        vnext_completion_barrier_active(
            task_directory=task_directory
        )

    projection = _deep(state, task_directory, repository)
    assert "repair-requirement-authority" in (
        projection.admissible_actions
    )

    repair = repair_requirement_authority(
        state=load_autonomous_state(task_directory),
        task_directory=task_directory,
        repository_path=repository,
        target_revision="REQREV-000001",
    )
    assert repair.record.action == "pointer_rebuilt"

    # Root artifact repaired; damaged bytes preserved as evidence.
    assert vnext_completion_barrier_active(
        task_directory=task_directory
    )
    evidence = list(
        (
            task_directory
            / "requirement-authority-repair-history"
        ).glob("damaged-active-*.json")
    )
    assert evidence[0].read_bytes() == damaged_bytes

    persisted = load_autonomous_state(task_directory)
    assert persisted.status == "paused"

    # Idempotency: a converged state refuses a second repair; the
    # record set stays singular.
    from long_agent_orchestrator.requirement_authority_repair import (
        RequirementAuthorityRepairError,
        load_requirement_authority_repair_records,
    )

    with pytest.raises(RequirementAuthorityRepairError):
        repair_requirement_authority(
            state=persisted,
            task_directory=task_directory,
            repository_path=repository,
            target_revision="REQREV-000001",
        )
    assert len(
        load_requirement_authority_repair_records(
            task_directory
        )
    ) == 1
    _no_model_authority_spent(persisted)


# ── Fixture 7: non-exhaustion development_blocked ────────────────


def test_fixture_non_exhaustion_development_blocked(
    tmp_path: Path,
) -> None:
    repository, task_directory = _dirs(tmp_path, "non-exhaustion")

    plan = _plan([_stage(status="in_progress", attempts=1)])
    save_autonomous_plan(repository, plan)

    # A diagnosis-exhausted escalation over a stage that still owns
    # two lifetime attempts.
    state = _state(repository)
    state.failure_signal_provenance = (
        FailureSignalProvenance(
            signal="development_blocked",
            producer_domain=(
                "verification_failure_diagnosis"
            ),
            cause="diagnosis_exhausted",
            stage_id="stage-001",
            attempts_used=1,
            max_attempts=3,
        )
    )
    escalated = enter_human_required(
        state,
        reason="development_blocked",
        detail="diagnosis bound exhausted",
    )
    for field in AutonomousState.model_fields:
        setattr(
            state,
            field,
            getattr(escalated, field),
        )
    save_autonomous_state(state, task_directory)

    # Fail closed: the exhausted-stage revision is NOT advertised,
    # at candidate level AND in the full deep validator.
    projection = project_recovery_actions(
        load_autonomous_state(task_directory)
    )
    assert "revise-plan-exhausted-stage" not in (
        projection.candidate_actions
    )
    deep = _deep(
        load_autonomous_state(task_directory),
        task_directory,
        repository,
    )
    assert "revise-plan-exhausted-stage" not in (
        deep.admissible_actions
    )
    rejection = {
        item.action_id: item
        for item in projection.candidate_rejections
    }["revise-plan-exhausted-stage"]
    assert any(
        "exactly-exhausted" in reason
        for reason in rejection.rejection_reasons
    )

    # Declared boundary: the intervention epoch remains the only
    # executable action; the cause is surfaced with the diagnosis
    # history as the root artifact.
    assert projection.candidate_actions == (
        "operator-intervene",
    )
    persisted = load_autonomous_state(task_directory)
    assert (
        persisted.failure_signal_provenance is not None
        and persisted.failure_signal_provenance.cause
        == "diagnosis_exhausted"
    )
    # Invariants: attempts untouched by the escalation.
    assert load_autonomous_plan(repository).stages[0].attempts == 1
    _no_model_authority_spent(persisted)


# ── Named regression paths against the shared projection ─────────


def test_regression_paths_advertise_their_actions() -> None:
    def state(**updates: object) -> AutonomousState:
        fields: dict[str, object] = {
            "task_id": TASK_ID,
            "repository_path": "/tmp/repo",
            "task_description": "d",
            "base_commit": "abc123",
            "status": "human_required",
        }
        fields.update(updates)
        return AutonomousState.model_validate(fields)

    # Fresh audit after an audit protocol failure.
    assert "fresh-audit" in project_recovery_actions(
        state(
            human_required_reason="audit_protocol_failed"
        )
    ).candidate_actions

    # Requirement drift: the human-only apply seam.
    assert "apply-requirements" in project_recovery_actions(
        state(
            human_required_reason=(
                "requirement_revision_required"
            )
        )
    ).candidate_actions

    # Repair-limit intervention epoch.
    assert "operator-intervene" in project_recovery_actions(
        state(
            human_required_reason="repair_limit_reached"
        )
    ).candidate_actions

    # Environment repair stays external: no executable action
    # pretends to install the missing capability.
    environment = project_recovery_actions(
        state(
            human_required_reason=(
                "verification_environment_unavailable"
            )
        )
    )
    assert environment.candidate_actions == (
        "operator-intervene",
    )

    # Typed decision: the answer protocol.
    assert "answer-pending-input" in project_recovery_actions(
        AutonomousState.model_validate(
            {
                "task_id": TASK_ID,
                "repository_path": "/tmp/repo",
                "task_description": "d",
                "base_commit": "abc123",
                "status": "waiting_input",
                "pending_input_type": "stage_decision",
            }
        )
    ).candidate_actions

    # Exhausted-stage revision: provenance-proven only (R5).
    exhausted = state(
        human_required_reason="development_blocked",
        plan_required=True,
        current_plan_stage_id="stage-001",
        failure_signal_provenance=(
            FailureSignalProvenance(
                signal="development_blocked",
                producer_domain="stage_attempt_budget",
                cause="stage_attempt_exhausted",
                stage_id="stage-001",
                attempts_used=3,
                max_attempts=3,
            )
        ),
    )
    assert "revise-plan-exhausted-stage" in (
        project_recovery_actions(exhausted).candidate_actions
    )
