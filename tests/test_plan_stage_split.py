"""Bounded automatic structural stage splitting (Checkpoint B).

Covers the deterministic split authority in ``plan_stage_split``:

* a valid structural split preserves every source criterion/command,
  while allowing repeated source proof and admitted focused commands,
  and applies
  automatically with Controller-assigned IDs/deps/repair coverage;
* acceptance/verification/repair_for/deps/provenance/completed stages
  and the approved Development max-turn fuse can never be weakened;
* semantic or rewording proposals fail closed;
* stale, replayed, malformed, and crash-interrupted splits stay safe
  and idempotent;
* the split-loop bounds (no re-split, lifetime budget) hold;
* the approved-PLAN binding is re-stamped by the split itself.
"""

from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanStage,
    PlanExecutionPolicy,
    load_autonomous_plan,
    plan_content_fingerprint,
    save_autonomous_plan,
)
from long_agent_orchestrator.autonomous_state import AutonomousState
from long_agent_orchestrator.initial_plan_approval import (
    ensure_plan_approved_for_development,
)
from long_agent_orchestrator.plan_stage_split import (
    MAX_STAGE_SPLITS_PER_PLAN,
    StageSplitAuditRecord,
    StageSplitProposal,
    StageSplitSlice,
    apply_structural_stage_split,
    build_split_resulting_plan,
    save_stage_split_audit,
    stage_split_history_directory,
    stage_split_proposal_id,
    validate_structural_stage_split,
)

FIXED_NOW = datetime(2026, 8, 30, 12, 0, 0, tzinfo=UTC)
TASK_ID = "split-task"


def _utc_now() -> datetime:
    return FIXED_NOW


def _parser_slice() -> StageSplitSlice:
    return StageSplitSlice(
        title="Parser core",
        objective="Implement the parser half of the core module.",
        acceptance_criteria=["Implement the parser."],
        verification_commands=[
            "uv run pytest tests/test_parser.py -q"
        ],
    )


def _serializer_slice() -> StageSplitSlice:
    return StageSplitSlice(
        title="Serializer",
        objective="Implement the serializer half of the core module.",
        acceptance_criteria=["Implement the serializer."],
        verification_commands=[
            "uv run pytest tests/test_serializer.py -q"
        ],
    )


def _split_plan() -> AutonomousPlanDocument:
    """Four-stage PLAN: one completed, one failed in-progress, suffix."""

    return AutonomousPlanDocument(
        task_id=TASK_ID,
        objective="Build the core module end to end.",
        revision=1,
        execution_policy=PlanExecutionPolicy(
            development_max_turns=17,
            rationale="fixture fuse",
        ),
        requirement_revision_id="REQREV-000004",
        stages=[
            AutonomousPlanStage(
                stage_id="stage-001",
                title="Foundation",
                objective="Lay the foundation.",
                dependencies=[],
                acceptance_criteria=["Foundation passes."],
                verification_commands=[
                    "uv run pytest tests/test_foundation.py -q"
                ],
                status="completed",
                attempts=1,
                completed_stage_number=1,
                last_summary="Foundation done.",
            ),
            AutonomousPlanStage(
                stage_id="stage-002",
                title="Core module",
                objective="Implement parser and serializer.",
                dependencies=["stage-001"],
                acceptance_criteria=[
                    "Implement the parser.",
                    "Implement the serializer.",
                ],
                verification_commands=[
                    "uv run pytest tests/test_parser.py -q",
                    "uv run pytest tests/test_serializer.py -q",
                ],
                repair_for=["REQ-7"],
                status="in_progress",
                attempts=2,
                max_attempts=3,
            ),
            AutonomousPlanStage(
                stage_id="stage-003",
                title="Integration",
                objective="Integrate the core module.",
                dependencies=["stage-002"],
                acceptance_criteria=["Integration passes."],
                verification_commands=[
                    "uv run pytest tests/test_integration.py -q"
                ],
            ),
            AutonomousPlanStage(
                stage_id="stage-004",
                title="Final verification",
                objective="Verify everything.",
                dependencies=["stage-003"],
                acceptance_criteria=["Final verification passes."],
                verification_commands=[
                    "uv run pytest tests/test_final.py -q"
                ],
            ),
        ],
    )


def _split_state(
    *,
    repository_path: Path,
    plan: AutonomousPlanDocument,
    last_stage_result: str | None = "max_turns",
    current_plan_stage_id: str | None = "stage-002",
    approved: bool = True,
) -> AutonomousState:
    return AutonomousState(
        task_id=TASK_ID,
        repository_path=str(repository_path),
        task_description="Split fixture task",
        base_commit="abc123",
        status="paused",
        plan_required=True,
        plan_revision=plan.revision,
        plan_stage_count=len(plan.stages),
        completed_plan_stages=1,
        current_plan_stage_id=current_plan_stage_id,
        current_plan_stage_title="Core module",
        stage_count=2,
        handoff_ready=False,
        last_stage_result=last_stage_result,
        recovery_required=True,
        recovery_attempt_count=1,
        recovery_attempted_stage=1,
        stage_attempt_retry_pending=False,
        initial_plan_approval_required=approved,
        approved_plan_revision=plan.revision if approved else None,
        approved_plan_fingerprint=(
            plan_content_fingerprint(plan) if approved else None
        ),
        approved_plan_at=(
            "2026-08-29T00:00:00+00:00" if approved else None
        ),
    )


def _setup(
    tmp_path: Path,
    plan: AutonomousPlanDocument,
) -> tuple[Path, Path]:
    repository = tmp_path / "repo"
    (repository / "docs" / "agent").mkdir(parents=True)
    save_autonomous_plan(repository, plan)

    task_directory = tmp_path / "task"
    task_directory.mkdir()
    return repository, task_directory


def _valid_proposal(
    plan: AutonomousPlanDocument,
) -> StageSplitProposal:
    return StageSplitProposal(
        task_id=TASK_ID,
        source_plan_revision=plan.revision,
        source_stage_id="stage-002",
        source_plan_fingerprint=plan_content_fingerprint(plan),
        reason=(
            "stage-002 exhausted its Development max-turn fuse twice"
        ),
        prior_attempt_count=2,
        trigger_last_stage_result="max_turns",
        replacement_slices=[_parser_slice(), _serializer_slice()],
    )


def test_valid_structural_split_applies_and_reshapes_the_plan(
    tmp_path: Path,
) -> None:
    plan = _split_plan()
    repository, task_directory = _setup(tmp_path, plan)
    state = _split_state(repository_path=repository, plan=plan)
    proposal = _valid_proposal(plan)

    result = apply_structural_stage_split(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
        proposal=proposal,
        utc_now=_utc_now,
    )

    assert result.action == "applied"
    assert result.reasons == ()
    assert result.replayed is False
    resulting = result.resulting_plan
    assert resulting is not None

    # Revision increments exactly once; IDs stay contiguous.
    assert resulting.revision == 2
    assert [stage.stage_id for stage in resulting.stages] == [
        f"stage-{index:03d}" for index in range(1, 6)
    ]

    # Slice 1 keeps the source ID, deps, repair coverage and attempt
    # policy as a FRESH incarnation.
    slice_one = resulting.stages[1]
    assert slice_one.title == "Parser core"
    assert slice_one.dependencies == ["stage-001"]
    assert slice_one.repair_for == ["REQ-7"]
    assert slice_one.max_attempts == 3
    assert slice_one.status == "pending"
    assert slice_one.attempts == 0
    assert slice_one.completed_stage_number is None

    # Slice 2 is Controller-inserted with chained dependency and
    # mechanically copied repair coverage.
    slice_two = resulting.stages[2]
    assert slice_two.title == "Serializer"
    assert slice_two.dependencies == ["stage-002"]
    assert slice_two.repair_for == ["REQ-7"]
    assert slice_two.status == "pending"
    assert slice_two.attempts == 0

    # The pristine suffix is mechanically renumbered with translated
    # dependencies and preserved semantics.
    shifted_integration = resulting.stages[3]
    assert shifted_integration.title == "Integration"
    assert shifted_integration.dependencies == ["stage-003"]
    shifted_final = resulting.stages[4]
    assert shifted_final.title == "Final verification"
    assert shifted_final.dependencies == ["stage-004"]

    # The split audit was persisted before the mutation.
    history_files = list(
        stage_split_history_directory(task_directory).glob("*.json")
    )
    assert len(history_files) == 1

    # The authoritative PLAN on disk is the split result.
    persisted = load_autonomous_plan(repository)
    assert persisted == resulting

    # State mirrors the continuation shape of an approved revision.
    assert state.status == "paused"
    assert state.handoff_ready is True
    assert state.last_stage_result == "stage_complete"
    assert state.plan_revision == 2
    assert state.plan_stage_count == 5
    assert state.completed_plan_stages == 1
    assert state.current_plan_stage_id is None
    assert state.current_plan_stage_title is None
    assert state.recovery_required is False
    assert state.recovery_attempt_count == 0
    assert state.recovery_attempted_stage is None
    assert state.stage_attempt_retry_pending is False
    assert state.failure_kind is None
    assert state.last_error is None


def test_split_preserves_fuse_provenance_and_completed_stages(
    tmp_path: Path,
) -> None:
    plan = _split_plan()
    repository, task_directory = _setup(tmp_path, plan)
    state = _split_state(repository_path=repository, plan=plan)

    result = apply_structural_stage_split(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
        proposal=_valid_proposal(plan),
        utc_now=_utc_now,
    )

    assert result.action == "applied"
    resulting = result.resulting_plan
    assert resulting is not None

    # The approved Development max-turn fuse is untouched: a split
    # never changes the global max-turn value.
    assert resulting.execution_policy == plan.execution_policy
    assert (
        resulting.execution_policy is not None
        and resulting.execution_policy.development_max_turns == 17
    )

    # Objective, provenance and task identity are preserved.
    assert resulting.objective == plan.objective
    assert resulting.requirement_revision_id == "REQREV-000004"
    assert resulting.task_id == TASK_ID

    # The completed stage survives byte-identically.
    assert resulting.stages[0].model_dump(
        mode="json"
    ) == plan.stages[0].model_dump(mode="json")


def test_reworded_acceptance_criterion_fails_closed(
    tmp_path: Path,
) -> None:
    plan = _split_plan()
    repository, task_directory = _setup(tmp_path, plan)
    state = _split_state(repository_path=repository, plan=plan)

    proposal = _valid_proposal(plan)
    reworded = _parser_slice()
    reworded.acceptance_criteria = [
        "Implement a reasonable parser."
    ]
    proposal.replacement_slices[0] = reworded

    result = apply_structural_stage_split(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
        proposal=proposal,
        utc_now=_utc_now,
    )

    assert result.action == "rejected"
    assert any(
        "preserve all source" in reason for reason in result.reasons
    )
    # Nothing durable changed: PLAN revision 1, no split audit.
    assert load_autonomous_plan(repository).revision == 1
    assert not stage_split_history_directory(task_directory).exists()
    # The failed stage is still the current stage.
    assert state.current_plan_stage_id == "stage-002"


def test_dropped_verification_command_fails_closed(
    tmp_path: Path,
) -> None:
    plan = _split_plan()
    repository, task_directory = _setup(tmp_path, plan)
    state = _split_state(repository_path=repository, plan=plan)

    proposal = _valid_proposal(plan)
    weakened = _serializer_slice()
    weakened.verification_commands = []
    proposal.replacement_slices[1] = weakened

    with pytest.raises(ValidationError):
        StageSplitProposal.model_validate(
            proposal.model_dump(mode="json")
        )

    # Even if a slice kept one command, dropping the other from the
    # partition fails the deterministic validator.
    proposal_two = _valid_proposal(plan)
    half = _serializer_slice()
    half.verification_commands = [
        "uv run pytest tests/test_serializer.py -q --fast"
    ]
    proposal_two.replacement_slices[1] = half

    result = apply_structural_stage_split(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
        proposal=proposal_two,
        utc_now=_utc_now,
    )
    assert result.action == "rejected"
    assert any(
        "verification_commands" in reason
        for reason in result.reasons
    )


def test_added_criterion_fails_closed(tmp_path: Path) -> None:
    plan = _split_plan()
    repository, task_directory = _setup(tmp_path, plan)
    state = _split_state(repository_path=repository, plan=plan)

    proposal = _valid_proposal(plan)
    padded = _parser_slice()
    padded.acceptance_criteria = [
        "Implement the parser.",
        "Also document the parser.",
    ]
    proposal.replacement_slices[0] = padded

    result = apply_structural_stage_split(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
        proposal=proposal,
        utc_now=_utc_now,
    )

    assert result.action == "rejected"
    assert any(
        "added or reworded" in reason for reason in result.reasons
    )


def test_single_source_command_can_be_repeated_with_focused_checks(
    tmp_path: Path,
) -> None:
    """A full-suite-only source stage remains mechanically splittable."""

    plan = _split_plan()
    source = plan.stages[1]
    source.acceptance_criteria = ["Core module works end to end."]
    source.verification_commands = ["uv run pytest -q"]
    repository, task_directory = _setup(tmp_path, plan)
    state = _split_state(repository_path=repository, plan=plan)

    proposal = _valid_proposal(plan)
    for slice_model in proposal.replacement_slices:
        slice_model.acceptance_criteria = [
            "Core module works end to end."
        ]
    proposal.replacement_slices[0].verification_commands = [
        "uv run pytest -q",
        "uv run pytest tests/test_parser.py -q",
    ]
    proposal.replacement_slices[1].verification_commands = [
        "uv run pytest -q",
        "uv run pytest tests/test_serializer.py -q",
    ]

    result = apply_structural_stage_split(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
        proposal=proposal,
        utc_now=_utc_now,
    )

    assert result.action == "applied"
    resulting = load_autonomous_plan(repository)
    replacement_commands = [
        stage.verification_commands for stage in resulting.stages[1:3]
    ]
    assert all(
        "uv run pytest -q" in commands
        for commands in replacement_commands
    )
    assert "uv run pytest tests/test_parser.py -q" in replacement_commands[0]
    assert (
        "uv run pytest tests/test_serializer.py -q"
        in replacement_commands[1]
    )


def test_stale_revision_fails_closed(tmp_path: Path) -> None:
    plan = _split_plan()
    repository, task_directory = _setup(tmp_path, plan)
    state = _split_state(repository_path=repository, plan=plan)

    proposal = _valid_proposal(plan)
    # Simulate the PLAN having advanced past the proposal's base.
    newer = plan.model_copy(deep=True)
    newer.revision = 2
    save_autonomous_plan(repository, newer)

    result = apply_structural_stage_split(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
        proposal=proposal,
        utc_now=_utc_now,
    )

    assert result.action == "rejected"
    assert any("stale" in reason for reason in result.reasons)


def test_stale_fingerprint_fails_closed(tmp_path: Path) -> None:
    plan = _split_plan()
    repository, task_directory = _setup(tmp_path, plan)
    state = _split_state(repository_path=repository, plan=plan)

    proposal = _valid_proposal(plan)
    proposal.source_plan_fingerprint = "sha256:" + "0" * 64

    result = apply_structural_stage_split(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
        proposal=proposal,
        utc_now=_utc_now,
    )

    assert result.action == "rejected"
    assert any(
        "fingerprint" in reason for reason in result.reasons
    )


def test_non_terminated_result_fails_closed(tmp_path: Path) -> None:
    plan = _split_plan()
    repository, task_directory = _setup(tmp_path, plan)

    proposal = _valid_proposal(plan)
    proposal.trigger_last_stage_result = "verification_failed"

    # A non-terminated trigger is schema-invalid for a split proposal.
    with pytest.raises(ValidationError):
        StageSplitProposal.model_validate(
            proposal.model_dump(mode="json")
        )

    # A terminated but mismatched recorded result also fails closed.
    state_two = _split_state(
        repository_path=repository,
        plan=plan,
        last_stage_result="no_marker",
    )
    result = apply_structural_stage_split(
        state=state_two,
        repository_path=repository,
        task_directory=task_directory,
        proposal=_valid_proposal(plan),
        utc_now=_utc_now,
    )
    assert result.action == "rejected"


def test_wrong_current_stage_fails_closed(tmp_path: Path) -> None:
    plan = _split_plan()
    repository, task_directory = _setup(tmp_path, plan)
    state = _split_state(
        repository_path=repository,
        plan=plan,
        current_plan_stage_id="stage-003",
    )

    result = apply_structural_stage_split(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
        proposal=_valid_proposal(plan),
        utc_now=_utc_now,
    )

    assert result.action == "rejected"
    assert any(
        "current stage" in reason for reason in result.reasons
    )


def test_attempt_lineage_mismatch_fails_closed(
    tmp_path: Path,
) -> None:
    plan = _split_plan()
    repository, task_directory = _setup(tmp_path, plan)
    state = _split_state(repository_path=repository, plan=plan)

    proposal = _valid_proposal(plan)
    proposal.prior_attempt_count = 1

    result = apply_structural_stage_split(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
        proposal=proposal,
        utc_now=_utc_now,
    )

    assert result.action == "rejected"
    assert any(
        "prior_attempt_count" in reason for reason in result.reasons
    )


def test_pending_source_stage_fails_closed(tmp_path: Path) -> None:
    plan = _split_plan()
    plan.stages[1].status = "pending"
    plan.stages[1].attempts = 2
    repository, task_directory = _setup(tmp_path, plan)
    state = _split_state(repository_path=repository, plan=plan)

    result = apply_structural_stage_split(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
        proposal=_valid_proposal(plan),
        utc_now=_utc_now,
    )

    assert result.action == "rejected"
    assert any(
        "in-progress" in reason for reason in result.reasons
    )


def test_non_pristine_suffix_fails_closed(tmp_path: Path) -> None:
    plan = _split_plan()
    plan.stages[2].attempts = 1
    repository, task_directory = _setup(tmp_path, plan)
    state = _split_state(repository_path=repository, plan=plan)

    result = apply_structural_stage_split(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
        proposal=_valid_proposal(plan),
        utc_now=_utc_now,
    )

    assert result.action == "rejected"
    assert any(
        "cannot be renumbered" in reason for reason in result.reasons
    )


def test_single_slice_proposal_is_schema_invalid() -> None:
    plan = _split_plan()
    proposal = _valid_proposal(plan)
    payload = proposal.model_dump(mode="json")
    payload["replacement_slices"] = payload["replacement_slices"][:1]

    with pytest.raises(ValidationError):
        StageSplitProposal.model_validate(payload)


def test_unknown_fields_and_schema_version_are_rejected() -> None:
    plan = _split_plan()
    proposal = _valid_proposal(plan)

    payload = proposal.model_dump(mode="json")
    payload["objective_rewrite"] = "new objective"
    with pytest.raises(ValidationError):
        StageSplitProposal.model_validate(payload)

    payload = proposal.model_dump(mode="json")
    payload["schema_version"] = 2
    with pytest.raises(ValidationError):
        StageSplitProposal.model_validate(payload)


def test_replay_after_apply_is_idempotent(tmp_path: Path) -> None:
    plan = _split_plan()
    repository, task_directory = _setup(tmp_path, plan)
    state = _split_state(repository_path=repository, plan=plan)
    proposal = _valid_proposal(plan)

    first = apply_structural_stage_split(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
        proposal=proposal,
        utc_now=_utc_now,
    )
    assert first.action == "applied"
    assert first.replayed is False

    # A crash-replay reruns the identical proposal.
    replay_state = _split_state(repository_path=repository, plan=plan)
    second = apply_structural_stage_split(
        state=replay_state,
        repository_path=repository,
        task_directory=task_directory,
        proposal=proposal,
        utc_now=_utc_now,
    )

    assert second.action == "applied"
    assert second.replayed is True
    assert second.resulting_plan == first.resulting_plan

    # Exactly one immutable audit record exists.
    history_files = list(
        stage_split_history_directory(task_directory).glob("*.json")
    )
    assert len(history_files) == 1

    # The proposal identity is content-bound and stable.
    assert stage_split_proposal_id(
        proposal
    ) == stage_split_proposal_id(_valid_proposal(plan))


def test_crash_interrupted_split_completes_from_audit(
    tmp_path: Path,
) -> None:
    plan = _split_plan()
    repository, task_directory = _setup(tmp_path, plan)
    state = _split_state(repository_path=repository, plan=plan)
    proposal = _valid_proposal(plan)

    first = apply_structural_stage_split(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
        proposal=proposal,
        utc_now=_utc_now,
    )
    assert first.action == "applied"

    # Simulate a crash that lost the PLAN write but kept the audit:
    # restore the pre-split PLAN.
    save_autonomous_plan(repository, plan)

    replay_state = _split_state(repository_path=repository, plan=plan)
    second = apply_structural_stage_split(
        state=replay_state,
        repository_path=repository,
        task_directory=task_directory,
        proposal=proposal,
        utc_now=_utc_now,
    )

    assert second.action == "applied"
    assert second.replayed is True
    assert load_autonomous_plan(repository) == first.resulting_plan

    history_files = list(
        stage_split_history_directory(task_directory).glob("*.json")
    )
    assert len(history_files) == 1


def test_split_over_diverged_plan_fails_closed(tmp_path: Path) -> None:
    plan = _split_plan()
    repository, task_directory = _setup(tmp_path, plan)
    state = _split_state(repository_path=repository, plan=plan)
    proposal = _valid_proposal(plan)

    first = apply_structural_stage_split(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
        proposal=proposal,
        utc_now=_utc_now,
    )
    assert first.action == "applied"

    # An unrelated third PLAN version appears (neither the audit's
    # current_plan nor resulting_plan).
    diverged = plan.model_copy(deep=True)
    diverged.objective = "Something else entirely."
    save_autonomous_plan(repository, diverged)

    replay_state = _split_state(repository_path=repository, plan=plan)
    second = apply_structural_stage_split(
        state=replay_state,
        repository_path=repository,
        task_directory=task_directory,
        proposal=proposal,
        utc_now=_utc_now,
    )

    assert second.action == "rejected"
    assert any(
        "matches neither" in reason for reason in second.reasons
    )


def test_malformed_split_history_fails_closed(tmp_path: Path) -> None:
    plan = _split_plan()
    repository, task_directory = _setup(tmp_path, plan)
    state = _split_state(repository_path=repository, plan=plan)

    history_dir = stage_split_history_directory(task_directory)
    history_dir.mkdir(parents=True)
    (history_dir / "deadbeef.json").write_text(
        "{not valid json",
        encoding="utf-8",
    )

    result = apply_structural_stage_split(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
        proposal=_valid_proposal(plan),
        utc_now=_utc_now,
    )

    assert result.action == "rejected"
    assert any(
        "split history" in reason for reason in result.reasons
    )


def test_already_split_stage_cannot_be_split_again(
    tmp_path: Path,
) -> None:
    plan = _split_plan()
    repository, task_directory = _setup(tmp_path, plan)
    state = _split_state(repository_path=repository, plan=plan)

    first = apply_structural_stage_split(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
        proposal=_valid_proposal(plan),
        utc_now=_utc_now,
    )
    assert first.action == "applied"
    resulting = first.resulting_plan
    assert resulting is not None

    # Exhaust the slice-1 replacement and try to split the SAME ID.
    current = load_autonomous_plan(repository)
    exhausted = current.model_copy(deep=True)
    exhausted.stages[1].status = "in_progress"
    exhausted.stages[1].attempts = 2
    save_autonomous_plan(repository, exhausted)

    retry_state = _split_state(repository_path=repository, plan=current)
    retry_state.status = "paused"

    # Slice 1 now owns one criterion and one command; no exact
    # two-slice partition of them exists, so any constructible retry
    # must duplicate or reword semantics. Both slices below duplicate
    # the whole content: constructible, but never a valid partition.
    retry_slices = [
        StageSplitSlice(
            title="Parser front half",
            objective="Split the parser work further.",
            acceptance_criteria=["Implement the parser."],
            verification_commands=[
                "uv run pytest tests/test_parser.py -q"
            ],
        ),
        StageSplitSlice(
            title="Parser back half",
            objective="Finish the parser work.",
            acceptance_criteria=["Implement the parser."],
            verification_commands=[
                "uv run pytest tests/test_parser.py -q"
            ],
        ),
    ]
    retry_proposal = StageSplitProposal(
        task_id=TASK_ID,
        source_plan_revision=exhausted.revision,
        source_stage_id="stage-002",
        source_plan_fingerprint=plan_content_fingerprint(exhausted),
        reason="slice 1 exhausted the fuse again",
        prior_attempt_count=2,
        trigger_last_stage_result="max_turns",
        replacement_slices=retry_slices,
    )

    result = apply_structural_stage_split(
        state=retry_state,
        repository_path=repository,
        task_directory=task_directory,
        proposal=retry_proposal,
        utc_now=_utc_now,
    )

    assert result.action == "rejected"
    assert any(
        "already split" in reason for reason in result.reasons
    )


def test_lifetime_split_budget_is_enforced(tmp_path: Path) -> None:
    assert MAX_STAGE_SPLITS_PER_PLAN == 3

    plan = _split_plan()
    repository, task_directory = _setup(tmp_path, plan)
    state = _split_state(repository_path=repository, plan=plan)

    # Fabricate a full split history: MAX_STAGE_SPLITS_PER_PLAN
    # applied splits over small fixture plans.
    for index in range(MAX_STAGE_SPLITS_PER_PLAN):
        history_plan = AutonomousPlanDocument(
            task_id=TASK_ID,
            objective=f"History fixture {index}.",
            revision=1,
            stages=[
                AutonomousPlanStage(
                    stage_id="stage-001",
                    title=f"History stage {index}",
                    objective="Exhausted stage.",
                    dependencies=[],
                    acceptance_criteria=[
                        f"Criterion A {index}.",
                        f"Criterion B {index}.",
                    ],
                    verification_commands=[
                        f"uv run pytest tests/test_a{index}.py -q",
                        f"uv run pytest tests/test_b{index}.py -q",
                    ],
                    status="in_progress",
                    attempts=2,
                ),
            ],
        )
        history_proposal = StageSplitProposal(
            task_id=TASK_ID,
            source_plan_revision=1,
            source_stage_id="stage-001",
            source_plan_fingerprint=plan_content_fingerprint(
                history_plan
            ),
            reason=f"history split {index}",
            prior_attempt_count=2,
            trigger_last_stage_result="max_turns",
            replacement_slices=[
                StageSplitSlice(
                    title=f"History slice A {index}",
                    objective="First half.",
                    acceptance_criteria=[f"Criterion A {index}."],
                    verification_commands=[
                        f"uv run pytest tests/test_a{index}.py -q"
                    ],
                ),
                StageSplitSlice(
                    title=f"History slice B {index}",
                    objective="Second half.",
                    verification_commands=[
                        f"uv run pytest tests/test_b{index}.py -q"
                    ],
                    acceptance_criteria=[f"Criterion B {index}."],
                ),
            ],
        )
        save_stage_split_audit(
            task_directory,
            StageSplitAuditRecord(
                proposal_id=stage_split_proposal_id(history_proposal),
                task_id=TASK_ID,
                applied_at=FIXED_NOW,
                proposal=history_proposal,
                current_plan=history_plan,
                resulting_plan=build_split_resulting_plan(
                    plan=history_plan,
                    proposal=history_proposal,
                ),
            ),
        )

    result = apply_structural_stage_split(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
        proposal=_valid_proposal(plan),
        utc_now=_utc_now,
    )

    assert result.action == "rejected"
    assert any(
        "split budget is exhausted" in reason
        for reason in result.reasons
    )


def test_capacity_bound_is_enforced(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import long_agent_orchestrator.plan_stage_split as split_module

    plan = _split_plan()
    repository, task_directory = _setup(tmp_path, plan)
    state = _split_state(repository_path=repository, plan=plan)

    # With a tiny namespace capacity, inserting one stage overflows.
    monkeypatch.setattr(split_module, "MAX_PLAN_STAGES", 4)

    result = apply_structural_stage_split(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
        proposal=_valid_proposal(plan),
        utc_now=_utc_now,
    )

    assert result.action == "rejected"
    assert any(
        "lifetime PLAN capacity" in reason
        for reason in result.reasons
    )


def test_approval_binding_is_restamped_by_the_split(
    tmp_path: Path,
) -> None:
    plan = _split_plan()
    repository, task_directory = _setup(tmp_path, plan)
    state = _split_state(repository_path=repository, plan=plan)
    original_fingerprint = state.approved_plan_fingerprint

    result = apply_structural_stage_split(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
        proposal=_valid_proposal(plan),
        utc_now=_utc_now,
    )

    assert result.action == "applied"
    resulting = result.resulting_plan
    assert resulting is not None

    assert state.approved_plan_revision == 2
    assert state.approved_plan_fingerprint == (
        plan_content_fingerprint(resulting)
    )
    assert state.approved_plan_fingerprint != original_fingerprint
    assert state.approved_plan_at == FIXED_NOW.isoformat()

    # Development may continue without another human gate.
    assert (
        ensure_plan_approved_for_development(state, resulting) is None
    )


def test_legacy_task_keeps_approval_fields_untouched(
    tmp_path: Path,
) -> None:
    plan = _split_plan()
    repository, task_directory = _setup(tmp_path, plan)
    state = _split_state(
        repository_path=repository,
        plan=plan,
        approved=False,
    )

    result = apply_structural_stage_split(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
        proposal=_valid_proposal(plan),
        utc_now=_utc_now,
    )

    assert result.action == "applied"
    assert state.initial_plan_approval_required is False
    assert state.approved_plan_revision is None
    assert state.approved_plan_fingerprint is None
    assert state.approved_plan_at is None


def test_validator_is_pure_and_reports_every_reason() -> None:
    plan = _split_plan()
    state = _split_state(
        repository_path=Path("/repo"),
        plan=plan,
    )

    proposal = _valid_proposal(plan)
    proposal.source_plan_revision = 99
    proposal.prior_attempt_count = 5

    reasons = validate_structural_stage_split(
        plan=plan,
        state=state,
        proposal=proposal,
        history=(),
    )

    assert any("stale" in reason for reason in reasons)
    assert any(
        "prior_attempt_count" in reason for reason in reasons
    )

    clean = validate_structural_stage_split(
        plan=plan,
        state=state,
        proposal=_valid_proposal(plan),
        history=(),
    )
    assert clean == ()
