"""Checkpoint C wiring: bounded automatic structural splitting.

Covers the lifecycle wiring in ``cli`` that connects the Development
max-turn exhaustion chain to the deterministic split authority in
``plan_stage_split``:

* the first max_turns-family recovery exhaustion authorizes exactly
  ONE context-enriched Development retry, durably keyed by PLAN stage
  ID (``context_enriched_retry_stage_id``);
* a repeated exhaustion over the SAME stage routes to the bounded
  automatic structural split path — never a second reroute;
* a valid fresh-session split applies automatically and the lifecycle
  continues from the approved-revision continuation shape;
* semantic/reworded proposals, proposer failures, unloadable PLANs and
  missing source stages fail closed to
  HUMAN_REQUIRED(development_blocked) with
  ``FailureSignalProvenance(producer_domain="plan_stage_split")``;
* the three-attempt hard budget is never exceeded through the split
  seam;
* the one-shot retry marker is cleared at both fresh-incarnation seams
  (structural split, human-approved PLAN revision);
* the context-enriched retry prompt carries bounded changed-file and
  log-reference facts, never unbounded logs.
"""

import subprocess
from pathlib import Path

import pytest
from pydantic import ValidationError

from long_agent_orchestrator import cli as cli_module
from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanStage,
    PlanExecutionPolicy,
    get_plan_stage,
    load_autonomous_plan,
    plan_content_fingerprint,
    save_autonomous_plan,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
)
from long_agent_orchestrator.plan_revision_resolution import (
    _sync_state_to_plan,
)
from long_agent_orchestrator.plan_stage_split import (
    StageSplitAuditRecord,
    stage_split_history_directory,
)
from long_agent_orchestrator.stage_split_proposer import (
    StageSplitCandidate,
    StageSplitProposerInvocationError,
    StageSplitProposerRunResult,
    StageSplitSliceCandidate,
    build_stage_split_proposer_prompt,
    stamp_stage_split_proposal,
)

TASK_ID = "split-task"


# ──────────────────────────────────────────────────────────────────
# Fixtures
# ──────────────────────────────────────────────────────────────────


def _split_plan(*, attempts: int = 2) -> AutonomousPlanDocument:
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
                attempts=attempts,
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
    context_enriched_retry_stage_id: str | None = None,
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
        recovery_attempt_count=2,
        recovery_attempted_stage=2,
        stage_attempt_retry_pending=False,
        context_enriched_retry_stage_id=context_enriched_retry_stage_id,
        initial_plan_approval_required=True,
        approved_plan_revision=plan.revision,
        approved_plan_fingerprint=plan_content_fingerprint(plan),
        approved_plan_at="2026-08-29T00:00:00+00:00",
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


def _valid_candidate() -> StageSplitCandidate:
    return StageSplitCandidate(
        reason=(
            "stage-002 repeatedly exhausted its Development max-turn "
            "fuse; parser and serializer are independently buildable"
        ),
        replacement_slices=[
            StageSplitSliceCandidate(
                title="Parser core",
                objective="Implement the parser half of the core module.",
                acceptance_criteria=["Implement the parser."],
                verification_commands=[
                    "uv run pytest tests/test_parser.py -q"
                ],
            ),
            StageSplitSliceCandidate(
                title="Serializer",
                objective=(
                    "Implement the serializer half of the core module."
                ),
                acceptance_criteria=["Implement the serializer."],
                verification_commands=[
                    "uv run pytest tests/test_serializer.py -q"
                ],
            ),
        ],
    )


def _valid_behavior(*, state, plan, source_stage):
    candidate = _valid_candidate()
    proposal = stamp_stage_split_proposal(
        candidate=candidate,
        state=state,
        plan=plan,
        source_stage=source_stage,
    )
    return StageSplitProposerRunResult(
        state=state.model_copy(deep=True),
        candidate=candidate,
        proposal=proposal,
        invocation=None,
    )


def _reworded_behavior(*, state, plan, source_stage):
    """Semantic edit: the first criterion is reworded, not partitioned."""

    candidate = StageSplitCandidate(
        reason="make the stage smaller",
        replacement_slices=[
            StageSplitSliceCandidate(
                title="Parser core",
                objective="Implement the parser half of the core module.",
                acceptance_criteria=["Implement the parser cleanly."],
                verification_commands=[
                    "uv run pytest tests/test_parser.py -q"
                ],
            ),
            StageSplitSliceCandidate(
                title="Serializer",
                objective=(
                    "Implement the serializer half of the core module."
                ),
                acceptance_criteria=["Implement the serializer."],
                verification_commands=[
                    "uv run pytest tests/test_serializer.py -q"
                ],
            ),
        ],
    )
    proposal = stamp_stage_split_proposal(
        candidate=candidate,
        state=state,
        plan=plan,
        source_stage=source_stage,
    )
    return StageSplitProposerRunResult(
        state=state.model_copy(deep=True),
        candidate=candidate,
        proposal=proposal,
        invocation=None,
    )


def _error_behavior(*, state, plan, source_stage):
    raise StageSplitProposerInvocationError(
        "split proposer invocation did not complete successfully: "
        "max_turns"
    )


class _StubSplitProposer:
    """Test double standing in for ``cli.StageSplitProposerService``."""

    def __init__(self, behavior):
        self._behavior = behavior
        self.calls: list[dict[str, object]] = []

    def run(self, *, state, plan, source_stage):
        self.calls.append(
            {
                "state": state,
                "plan": plan,
                "source_stage": source_stage,
            }
        )
        return self._behavior(
            state=state,
            plan=plan,
            source_stage=source_stage,
        )


def _install_proposer(monkeypatch, stub) -> None:
    monkeypatch.setattr(
        cli_module,
        "StageSplitProposerService",
        lambda invocation: stub,
    )


def _assert_development_blocked_escalation(
    state: AutonomousState,
    *,
    stage_id: str,
    attempts_used: int,
    max_attempts: int,
    detail_contains: str,
) -> None:
    assert state.status == "human_required"
    assert state.human_required_reason == "development_blocked"
    assert state.last_stage_result == "human_required"
    assert state.handoff_ready is False
    assert state.human_required_detail is not None
    assert detail_contains in state.human_required_detail

    provenance = state.failure_signal_provenance
    assert provenance is not None
    assert provenance.signal == "development_blocked"
    assert provenance.producer_domain == "plan_stage_split"
    assert provenance.cause == "automatic_split_unavailable"
    assert provenance.stage_id == stage_id
    assert provenance.attempts_used == attempts_used
    assert provenance.max_attempts == max_attempts


# ──────────────────────────────────────────────────────────────────
# 1. First exhaustion -> exactly ONE context-enriched retry
# ──────────────────────────────────────────────────────────────────


def test_first_max_turns_exhaustion_authorizes_exactly_one_retry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan = _split_plan(attempts=1)
    repository, task_directory = _setup(tmp_path, plan)
    state = _split_state(repository_path=repository, plan=plan)
    state.recovery_required = True
    state.recovery_attempt_count = 2
    state.recovery_attempted_stage = 2

    def _fail_if_split_called(**kwargs):
        raise AssertionError(
            "the split path must not run on the first exhaustion"
        )

    monkeypatch.setattr(
        cli_module,
        "_attempt_automatic_stage_split",
        _fail_if_split_called,
    )

    continued = cli_module._continue_development_after_recovery_exhaustion(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="claude",
    )

    assert continued is True
    # The reroute authorizes attempt N+1 through the existing
    # stage-attempt seam; it never increments PLAN attempts itself.
    assert state.stage_attempt_retry_pending is True
    assert state.context_enriched_retry_stage_id == "stage-002"
    # The exhausted recovery epoch is retired (local chain cleared,
    # monotonic per-stage totals preserved).
    assert state.recovery_required is False
    assert state.recovery_attempt_count == 0
    assert state.recovery_attempted_stage is None
    # Monotonic per-stage totals are preserved (fixture carried none).
    assert state.recovery_attempt_totals_by_stage == {}
    assert load_autonomous_plan(repository).revision == 1

    persisted = load_autonomous_state(task_directory)
    assert persisted is not None
    assert persisted.stage_attempt_retry_pending is True
    assert persisted.context_enriched_retry_stage_id == "stage-002"
    # No attempt was committed by the reroute itself.
    assert (
        get_plan_stage(
            load_autonomous_plan(repository), "stage-002"
        ).attempts
        == 1
    )


@pytest.mark.parametrize(
    "last_stage_result",
    [
        "context_limit",
        "api_retry_exhausted",
        "structured_finalizer_invalid",
    ],
)
def test_non_max_turns_failure_retries_without_split_eligibility(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    last_stage_result: str,
) -> None:
    plan = _split_plan(attempts=1)
    repository, task_directory = _setup(tmp_path, plan)
    state = _split_state(
        repository_path=repository,
        plan=plan,
        last_stage_result=last_stage_result,
    )

    def _fail_if_split_called(**kwargs):
        raise AssertionError("non-max-turn failures must never split")

    monkeypatch.setattr(
        cli_module,
        "_attempt_automatic_stage_split",
        _fail_if_split_called,
    )

    continued = cli_module._continue_development_after_recovery_exhaustion(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="claude",
    )

    assert continued is True
    assert state.stage_attempt_retry_pending is True
    assert state.context_enriched_retry_stage_id is None
    assert load_autonomous_plan(repository).revision == 1


def test_stale_marker_for_another_stage_is_superseded(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A fresh logical stage implicitly supersedes an old marker."""

    plan = _split_plan(attempts=1)
    repository, task_directory = _setup(tmp_path, plan)
    state = _split_state(
        repository_path=repository,
        plan=plan,
        context_enriched_retry_stage_id="stage-001",
    )

    def _fail_if_split_called(**kwargs):
        raise AssertionError(
            "a marker for a different stage must reroute, not split"
        )

    monkeypatch.setattr(
        cli_module,
        "_attempt_automatic_stage_split",
        _fail_if_split_called,
    )

    continued = cli_module._continue_development_after_recovery_exhaustion(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="claude",
    )

    assert continued is True
    assert state.stage_attempt_retry_pending is True
    assert state.context_enriched_retry_stage_id == "stage-002"


# ──────────────────────────────────────────────────────────────────
# 2. Repeated exhaustion -> bounded automatic structural split
# ──────────────────────────────────────────────────────────────────


def test_repeated_max_turns_applies_valid_automatic_split(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan = _split_plan(attempts=2)
    repository, task_directory = _setup(tmp_path, plan)
    state = _split_state(
        repository_path=repository,
        plan=plan,
        context_enriched_retry_stage_id="stage-002",
    )

    stub = _StubSplitProposer(_valid_behavior)
    _install_proposer(monkeypatch, stub)

    continued = cli_module._continue_development_after_recovery_exhaustion(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="claude",
    )

    assert continued is True
    assert len(stub.calls) == 1
    assert stub.calls[0]["source_stage"].stage_id == "stage-002"
    assert stub.calls[0]["source_stage"].attempts == 2

    # The authoritative PLAN on disk is the split result: revision +1,
    # contiguous IDs, fuse untouched, slice 1 a fresh incarnation.
    resulting = load_autonomous_plan(repository)
    assert resulting.revision == 2
    assert [stage.stage_id for stage in resulting.stages] == [
        f"stage-{index:03d}" for index in range(1, 6)
    ]
    assert resulting.execution_policy == plan.execution_policy
    assert (
        resulting.execution_policy is not None
        and resulting.execution_policy.development_max_turns == 17
    )
    slice_one = resulting.stages[1]
    assert slice_one.title == "Parser core"
    assert slice_one.status == "pending"
    assert slice_one.attempts == 0
    assert slice_one.max_attempts == 3
    assert slice_one.dependencies == ["stage-001"]
    assert slice_one.repair_for == ["REQ-7"]
    slice_two = resulting.stages[2]
    assert slice_two.title == "Serializer"
    assert slice_two.dependencies == ["stage-002"]
    # Completed stages survive untouched.
    assert resulting.stages[0].model_dump(
        mode="json"
    ) == plan.stages[0].model_dump(mode="json")

    # The caller's live state mirrors the approved-revision
    # continuation shape (NOT a second reroute: no retry pending), and
    # the fresh incarnation owns its own one-shot retry authorization.
    assert state.status == "paused"
    assert state.handoff_ready is True
    assert state.last_stage_result == "stage_complete"
    assert state.plan_revision == 2
    assert state.plan_stage_count == 5
    assert state.completed_plan_stages == 1
    assert state.current_plan_stage_id is None
    assert state.stage_attempt_retry_pending is False
    assert state.context_enriched_retry_stage_id is None

    persisted_state = load_autonomous_state(task_directory)
    assert persisted_state is not None
    assert persisted_state.plan_revision == 2
    assert persisted_state.context_enriched_retry_stage_id is None
    assert persisted_state.stage_attempt_retry_pending is False

    # The split audit was persisted before the mutation and proves the
    # hard budget was respected (split at attempt 2 of max 3).
    history = list(
        stage_split_history_directory(task_directory).glob("*.json")
    )
    assert len(history) == 1
    record = StageSplitAuditRecord.model_validate_json(
        history[0].read_text(encoding="utf-8")
    )
    assert record.proposal.prior_attempt_count == 2
    assert record.proposal.source_stage_id == "stage-002"
    assert record.proposal.trigger_last_stage_result == "max_turns"
    assert record.current_plan == plan
    assert record.resulting_plan == resulting


def test_exhausted_hard_budget_never_reaches_the_split_seam(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """attempts == max_attempts: the reroute predicate answers False.

    The seam neither reroutes nor splits; the upstream
    ``enforce_exhausted_stage_attempt_boundary`` owns the
    HUMAN_REQUIRED(development_blocked) escalation for this shape.
    """

    plan = _split_plan(attempts=3)
    repository, task_directory = _setup(tmp_path, plan)
    state = _split_state(
        repository_path=repository,
        plan=plan,
        context_enriched_retry_stage_id="stage-002",
    )

    stub = _StubSplitProposer(_valid_behavior)
    _install_proposer(monkeypatch, stub)

    continued = cli_module._continue_development_after_recovery_exhaustion(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="claude",
    )

    assert continued is False
    assert stub.calls == []
    # No reroute authorization was stamped.
    assert state.stage_attempt_retry_pending is False
    assert state.status == "paused"
    # PLAN untouched.
    assert load_autonomous_plan(repository).revision == 1
    assert (
        load_autonomous_plan(repository).execution_policy
        == plan.execution_policy
    )


# ──────────────────────────────────────────────────────────────────
# 3. Fail-closed paths -> HUMAN_REQUIRED(development_blocked)
# ──────────────────────────────────────────────────────────────────


def test_reworded_split_proposal_fails_closed_to_human_required(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan = _split_plan(attempts=2)
    repository, task_directory = _setup(tmp_path, plan)
    state = _split_state(
        repository_path=repository,
        plan=plan,
        context_enriched_retry_stage_id="stage-002",
    )

    stub = _StubSplitProposer(_reworded_behavior)
    _install_proposer(monkeypatch, stub)

    continued = cli_module._continue_development_after_recovery_exhaustion(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="claude",
    )

    assert continued is False
    assert len(stub.calls) == 1
    _assert_development_blocked_escalation(
        state,
        stage_id="stage-002",
        attempts_used=2,
        max_attempts=3,
        detail_contains="rejected by deterministic validation",
    )

    # PLAN untouched; escalation persisted.
    assert load_autonomous_plan(repository) == plan
    persisted = load_autonomous_state(task_directory)
    assert persisted is not None
    assert persisted.status == "human_required"
    assert persisted.human_required_reason == "development_blocked"
    assert persisted.failure_signal_provenance is not None
    assert (
        persisted.failure_signal_provenance.producer_domain
        == "plan_stage_split"
    )


def test_proposer_error_fails_closed_to_human_required(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan = _split_plan(attempts=2)
    repository, task_directory = _setup(tmp_path, plan)
    state = _split_state(
        repository_path=repository,
        plan=plan,
        context_enriched_retry_stage_id="stage-002",
    )

    stub = _StubSplitProposer(_error_behavior)
    _install_proposer(monkeypatch, stub)

    continued = cli_module._continue_development_after_recovery_exhaustion(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="claude",
    )

    assert continued is False
    _assert_development_blocked_escalation(
        state,
        stage_id="stage-002",
        attempts_used=2,
        max_attempts=3,
        detail_contains="split proposer failed",
    )
    assert load_autonomous_plan(repository) == plan


def test_unloadable_plan_fails_closed_without_proposer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Split seam with no authoritative PLAN.json escalates directly."""

    plan = _split_plan(attempts=2)
    repository = tmp_path / "repo"
    (repository / "docs" / "agent").mkdir(parents=True)
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    state = _split_state(
        repository_path=repository,
        plan=plan,
        context_enriched_retry_stage_id="stage-002",
    )

    stub = _StubSplitProposer(_valid_behavior)
    _install_proposer(monkeypatch, stub)

    continued = cli_module._attempt_automatic_stage_split(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="claude",
    )

    assert continued is False
    assert stub.calls == []
    _assert_development_blocked_escalation(
        state,
        stage_id="stage-002",
        attempts_used=0,
        max_attempts=1,
        detail_contains="cannot load the authoritative PLAN",
    )


def test_missing_source_stage_fails_closed_without_proposer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan = _split_plan(attempts=2)
    repository, task_directory = _setup(tmp_path, plan)
    state = _split_state(
        repository_path=repository,
        plan=plan,
        current_plan_stage_id="stage-009",
        context_enriched_retry_stage_id="stage-009",
    )

    stub = _StubSplitProposer(_valid_behavior)
    _install_proposer(monkeypatch, stub)

    continued = cli_module._attempt_automatic_stage_split(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="claude",
    )

    assert continued is False
    assert stub.calls == []
    _assert_development_blocked_escalation(
        state,
        stage_id="stage-009",
        attempts_used=0,
        max_attempts=1,
        detail_contains="cannot resolve source stage",
    )
    assert load_autonomous_plan(repository) == plan


# ──────────────────────────────────────────────────────────────────
# 4. Fresh-incarnation seams clear the one-shot retry marker
# ──────────────────────────────────────────────────────────────────


def test_approved_revision_sync_clears_retry_marker(
    tmp_path: Path,
) -> None:
    plan = _split_plan(attempts=2)
    repository = tmp_path / "repo"
    (repository / "docs" / "agent").mkdir(parents=True)

    state = _split_state(
        repository_path=repository,
        plan=plan,
        context_enriched_retry_stage_id="stage-002",
    )

    _sync_state_to_plan(
        state=state,
        repository_path=repository,
        plan=plan,
    )

    assert state.context_enriched_retry_stage_id is None
    assert state.current_plan_stage_id is None
    assert state.status == "paused"


def test_applied_split_clears_retry_marker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan = _split_plan(attempts=2)
    repository, task_directory = _setup(tmp_path, plan)
    state = _split_state(
        repository_path=repository,
        plan=plan,
        context_enriched_retry_stage_id="stage-002",
    )

    stub = _StubSplitProposer(_valid_behavior)
    _install_proposer(monkeypatch, stub)

    continued = cli_module._attempt_automatic_stage_split(
        state=state,
        task_directory=task_directory,
        repository_path=repository,
        claude_executable="claude",
    )

    assert continued is True
    assert state.context_enriched_retry_stage_id is None
    assert state.stage_attempt_retry_pending is False
    persisted = load_autonomous_state(task_directory)
    assert persisted is not None
    assert persisted.context_enriched_retry_stage_id is None


# ──────────────────────────────────────────────────────────────────
# 5. Proposer prompt and Controller stamp unit coverage
# ──────────────────────────────────────────────────────────────────


def test_split_proposer_prompt_is_read_only_and_authority_bound() -> None:
    plan = _split_plan(attempts=2)
    state = _split_state(repository_path=Path("repo"), plan=plan)
    source_stage = get_plan_stage(plan, "stage-002")

    prompt = build_stage_split_proposer_prompt(
        state=state,
        plan=plan,
        source_stage=source_stage,
    )

    assert "read-only PLAN analysis agent" in prompt
    assert "Do not modify files" in prompt
    assert "Stage ID: stage-002" in prompt
    assert "Development attempts used: 2 of 3" in prompt
    assert "Final termination reason: max_turns" in prompt
    # The failed stage's semantic definition is quoted verbatim.
    assert "Implement the parser." in prompt
    assert "Implement the serializer." in prompt
    assert "uv run pytest tests/test_parser.py -q" in prompt
    # The coverage-preserving authority boundary is explicit.
    assert "VERBATIM" in prompt
    assert "repeat an original criterion or command" in prompt
    assert "add focused verification commands" in prompt
    assert "canonical command admission" in prompt
    assert "2 to 8" in prompt
    assert "You have NO authority over anything else" in prompt


def test_stamp_rejects_non_terminated_trigger() -> None:
    plan = _split_plan(attempts=2)
    state = _split_state(
        repository_path=Path("repo"),
        plan=plan,
        last_stage_result="stage_complete",
    )
    source_stage = get_plan_stage(plan, "stage-002")

    with pytest.raises(ValidationError):
        stamp_stage_split_proposal(
            candidate=_valid_candidate(),
            state=state,
            plan=plan,
            source_stage=source_stage,
        )


@pytest.mark.parametrize(
    "last_stage_result",
    ["context_limit", "api_retry_exhausted", "structured_finalizer_invalid"],
)
def test_stamp_rejects_non_max_turns_terminated_trigger(
    last_stage_result: str,
) -> None:
    plan = _split_plan(attempts=2)
    state = _split_state(
        repository_path=Path("repo"),
        plan=plan,
        last_stage_result=last_stage_result,
    )
    source_stage = get_plan_stage(plan, "stage-002")

    with pytest.raises(ValidationError):
        stamp_stage_split_proposal(
            candidate=_valid_candidate(),
            state=state,
            plan=plan,
            source_stage=source_stage,
        )


def test_stamp_rejects_zero_prior_attempts() -> None:
    plan = _split_plan(attempts=0)
    state = _split_state(repository_path=Path("repo"), plan=plan)
    source_stage = get_plan_stage(plan, "stage-002")

    with pytest.raises(ValidationError):
        stamp_stage_split_proposal(
            candidate=_valid_candidate(),
            state=state,
            plan=plan,
            source_stage=source_stage,
        )


def test_split_candidate_requires_at_least_two_slices() -> None:
    single = StageSplitSliceCandidate(
        title="Only slice",
        objective="Everything.",
        acceptance_criteria=["Implement the parser."],
        verification_commands=["uv run pytest tests/test_parser.py -q"],
    )
    with pytest.raises(ValidationError):
        StageSplitCandidate(
            reason="one slice is not a split",
            replacement_slices=[single],
        )


# ──────────────────────────────────────────────────────────────────
# 6. Context-enriched retry prompt: bounded progress facts
# ──────────────────────────────────────────────────────────────────


def _git(repository: Path, *arguments: str) -> None:
    subprocess.run(
        ["git", *arguments],
        cwd=repository,
        check=True,
        capture_output=True,
        text=True,
    )


def _git_repository(tmp_path: Path) -> Path:
    repository = tmp_path / "git-repo"
    repository.mkdir()
    _git(repository, "init", "-q")
    _git(repository, "config", "user.email", "test@example.com")
    _git(repository, "config", "user.name", "Test")
    (repository / "module.py").write_text("value = 1\n", encoding="utf-8")
    _git(repository, "add", "module.py")
    _git(repository, "commit", "-qm", "foundation")
    return repository


def test_retry_context_carries_bounded_changed_files_and_log_reference(
    tmp_path: Path,
) -> None:
    repository = _git_repository(tmp_path)
    # Prior-attempt progress: one modified tracked file, one untracked.
    (repository / "module.py").write_text("value = 2\n", encoding="utf-8")
    (repository / "new_file.py").write_text(
        "added = True\n", encoding="utf-8"
    )

    task_directory = tmp_path / "task"
    task_directory.mkdir()

    plan = _split_plan(attempts=2)
    state = _split_state(repository_path=repository, plan=plan)
    state.latest_log_path = str(task_directory / "logs" / "run-42.jsonl")

    plan_stage = get_plan_stage(plan, "stage-002")

    context = cli_module._build_retry_failure_context(
        state=state,
        task_directory=task_directory,
        expected_stage_id="stage-002",
        human_diagnosis=None,
        plan_stage=plan_stage,
        repository_path=repository,
    )

    assert "Retry reason: max_turns" in context
    assert "Stage attempt: 2 of 3 for stage-002." in context
    assert "## Changed Files Since Last Commit" in context
    assert "module.py" in context
    assert "new_file.py" in context
    assert "Diff stat:" in context
    # Only a pointer to the log — never the log content itself.
    assert "## Prior Attempt Log Reference" in context
    assert "run-42.jsonl" in context
    assert (
        "No persisted verification-result.json is available." in context
    )


def test_retry_context_omits_progress_sections_without_sources(
    tmp_path: Path,
) -> None:
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    plan = _split_plan(attempts=2)
    state = _split_state(
        repository_path=tmp_path / "repo",
        plan=plan,
    )
    state.latest_log_path = ""

    context = cli_module._build_retry_failure_context(
        state=state,
        task_directory=task_directory,
        expected_stage_id="stage-002",
        human_diagnosis=None,
        plan_stage=None,
        repository_path=None,
    )

    assert "Retry reason: max_turns" in context
    assert "## Changed Files Since Last Commit" not in context
    assert "## Prior Attempt Log Reference" not in context


def test_retry_bound_lines_truncates_with_explicit_marker() -> None:
    value = "\n".join(f"line {index}" for index in range(50))
    bounded = cli_module._retry_bound_lines(value, limit=40)
    assert bounded.endswith("...[truncated; 10 more lines]")
    assert bounded.count("\n") == 40
