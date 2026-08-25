"""Constrained semantic diagnostician (follow-up plan 2.3).

The diagnoser is evidence, not authority: one bounded, mechanically
read-only model invocation may attribute an executed verification failure,
its output fits one closed schema, and every failure mode fails closed to
UNRESOLVED while the Controller mapping alone selects a disposition. The
diagnosis seam without a diagnostician must stay byte-identical to the
historical UNRESOLVED-only runtime.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from long_agent_orchestrator.autonomous_invocation import (
    AutonomousInvocationRunResult,
    AutonomousInvocationService,
)
from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanStage,
    save_autonomous_plan,
)
from long_agent_orchestrator.autonomous_plan_runtime import (
    _diagnose_executed_verification_failure,
    apply_plan_progress,
    prepare_next_plan_stage,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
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
from long_agent_orchestrator.verification_failure_diagnoser import (
    DIAGNOSER_TOOLS,
    DIAGNOSIS_CALL_KIND,
    DIAGNOSIS_MAX_TURNS,
    DIAGNOSIS_NODE_NAME,
    SemanticDiagnosisProposal,
    SemanticDiagnosisProposalError,
    VerificationFailureDiagnoserService,
    VerificationFailureDiagnosisRequest,
    build_verification_failure_diagnosis_prompt,
    parse_semantic_diagnosis_proposal,
    semantic_diagnosis_proposal_json_schema,
)
from long_agent_orchestrator.verification_failure_diagnosis import (
    VerificationFailureDiagnosticEvidence,
    build_verification_failure_diagnosis_identity,
    load_verification_failure_diagnoses,
    record_verification_failure_diagnosis,
)

TASK_ID = "semantic-diagnoser"
STAGE_ID = "stage-001"
COMMAND = "uv run pytest -q"

# The historical Controller-authored rationale. The seam without a
# diagnostician must keep this wording byte-identically.
_LEGACY_UNRESOLVED_RATIONALE = (
    "Executed verifier facts establish failure but do not safely "
    "distinguish product behavior from verifier design."
)
_FAIL_CLOSED_RATIONALE = (
    "A constrained semantic diagnostician was attempted but produced no "
    "acceptable attribution; the executed failure remains unresolved."
)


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


def _state(repository: Path) -> AutonomousState:
    return AutonomousState.model_validate(
        {
            "task_id": TASK_ID,
            "repository_path": str(repository),
            "task_description": "Semantic diagnoser task.",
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


def _plan(repository: Path) -> AutonomousPlanDocument:
    plan = AutonomousPlanDocument(
        task_id=TASK_ID,
        objective="Semantic diagnoser plan",
        revision=1,
        stages=[_plan_stage()],
    )
    save_autonomous_plan(repository, plan)
    return plan


def _failed_result(
    repository: Path,
    *,
    completed_at: str,
    stdout: str = "",
    stderr: str = "",
) -> VerificationRunResult:
    return VerificationRunResult(
        schema_version=1,
        stage_id=STAGE_ID,
        repository_path=str(repository),
        started_at="2026-08-25T00:00:00+00:00",
        completed_at=completed_at,
        status="failed",
        passed=False,
        commands=(
            VerificationCommandResult(
                command=COMMAND,
                executed_command=COMMAND,
                status="failed",
                exit_code=1,
                stdout=stdout,
                stderr=stderr,
                duration_seconds=1.0,
            ),
        ),
    )


def _request(
    tmp_path: Path,
    *,
    completed_at: str = "2026-08-25T00:01:00+00:00",
    stdout: str = "",
    stderr: str = "",
) -> VerificationFailureDiagnosisRequest:
    repository = tmp_path / "repository"
    repository.mkdir(exist_ok=True)
    state = _state(repository)
    return VerificationFailureDiagnosisRequest(
        state=state,
        plan_revision=1,
        stage=_plan_stage(),
        development_attempt=1,
        verification_result=_failed_result(
            repository,
            completed_at=completed_at,
            stdout=stdout,
            stderr=stderr,
        ),
    )


# ──────────────────────────────────────────────────────────────────────
# Closed proposal schema
# ──────────────────────────────────────────────────────────────────────


def test_json_schema_is_closed() -> None:
    schema = semantic_diagnosis_proposal_json_schema()
    attribution = schema["properties"]["attribution"]
    assert attribution["enum"] == [
        "PRODUCT_DEFECT",
        "VERIFICATION_INFRASTRUCTURE",
        "UNRESOLVED",
    ]
    assert set(schema["properties"]) == {"attribution", "rationale"}
    assert set(schema.get("required", [])) == {"attribution", "rationale"}


def test_parse_accepts_valid_proposal() -> None:
    proposal = parse_semantic_diagnosis_proposal(
        {
            "attribution": "PRODUCT_DEFECT",
            "rationale": "The check is faithful; the product broke.",
        }
    )
    assert proposal.attribution == "PRODUCT_DEFECT"


@pytest.mark.parametrize(
    "payload",
    [
        {"attribution": "SOMETHING_ELSE", "rationale": "x"},
        {
            "attribution": "PRODUCT_DEFECT",
            "rationale": "x",
            "route": "retry",
        },
        {"attribution": "PRODUCT_DEFECT", "rationale": ""},
        {"attribution": "PRODUCT_DEFECT"},
        {
            "attribution": "PRODUCT_DEFECT",
            "rationale": "x" * 2001,
        },
    ],
    ids=[
        "unknown_attribution",
        "extra_route_field",
        "empty_rationale",
        "missing_rationale",
        "oversized_rationale",
    ],
)
def test_parse_rejects_schema_violations(payload: object) -> None:
    with pytest.raises(SemanticDiagnosisProposalError):
        parse_semantic_diagnosis_proposal(payload)


# ──────────────────────────────────────────────────────────────────────
# Prompt builder
# ──────────────────────────────────────────────────────────────────────


def test_prompt_contains_controller_owned_facts(tmp_path: Path) -> None:
    request = _request(
        tmp_path,
        stdout="assert 2 + 2 == 5",
        stderr="Traceback (most recent call last)",
    )
    prompt = build_verification_failure_diagnosis_prompt(request=request)

    for fact in (
        STAGE_ID,
        "Stage stage-001",
        "Implement the planned stage.",
        "External checks pass.",
        COMMAND,
        "plan_revision: 1",
        "development_attempt: 1",
        "verification_overall_status: failed",
        "exit_code: 1",
        "assert 2 + 2 == 5",
        "Traceback (most recent call last)",
    ):
        assert fact in prompt


def test_prompt_enforces_authority_rules(tmp_path: Path) -> None:
    prompt = build_verification_failure_diagnosis_prompt(
        request=_request(tmp_path),
    )
    lowered = prompt.lower()
    assert "read-only" in lowered
    assert "no routing authority" in lowered
    assert "product_defect" in lowered
    assert "verification_infrastructure" in lowered
    assert "unresolved" in lowered


def test_prompt_bounds_output_excerpts(tmp_path: Path) -> None:
    long_stream = "A" * 50 + "MARKER_TAIL"
    request = _request(tmp_path, stdout=long_stream, stderr=long_stream)
    prompt = build_verification_failure_diagnosis_prompt(
        request=request,
        output_excerpt_limit=20,
    )
    assert "MARKER_TAIL" in prompt
    assert "...[truncated]..." in prompt
    # The head of an over-long stream is dropped with its tail retained.
    assert "A" * 50 not in prompt


def test_prompt_caps_command_count(tmp_path: Path) -> None:
    request = _request(tmp_path)
    many_commands = tuple(
        VerificationCommandResult(
            command=f"check {index}",
            executed_command=f"check {index}",
            status="failed",
            exit_code=1,
            stdout="",
            stderr="",
            duration_seconds=1.0,
        )
        for index in range(25)
    )
    overloaded = request.verification_result
    request = VerificationFailureDiagnosisRequest(
        state=request.state,
        plan_revision=request.plan_revision,
        stage=request.stage,
        development_attempt=request.development_attempt,
        verification_result=VerificationRunResult(
            schema_version=overloaded.schema_version,
            stage_id=overloaded.stage_id,
            repository_path=overloaded.repository_path,
            started_at=overloaded.started_at,
            completed_at=overloaded.completed_at,
            status=overloaded.status,
            passed=overloaded.passed,
            commands=many_commands,
        ),
    )
    prompt = build_verification_failure_diagnosis_prompt(
        request=request,
        max_commands=20,
    )
    assert "check 19" in prompt
    assert "check 20" not in prompt
    assert "5 further command results omitted" in prompt


# ──────────────────────────────────────────────────────────────────────
# Fail-closed service
# ──────────────────────────────────────────────────────────────────────


class _FakeInvocation:
    """Minimal fake for the Controller-owned invocation wrapper."""

    def __init__(
        self,
        *,
        structured_output: object | None = None,
        success: bool = True,
        raises: Exception | None = None,
    ) -> None:
        self.structured_output = structured_output
        self.success = success
        self.raises = raises
        self.calls: list[dict[str, Any]] = []

    def run(self, **kwargs: Any) -> AutonomousInvocationRunResult:
        self.calls.append(dict(kwargs))
        if self.raises is not None:
            raise self.raises
        model_result = SimpleNamespace(
            success=self.success,
            structured_output=self.structured_output,
        )
        outcome = SimpleNamespace(result=model_result)
        return cast(
            AutonomousInvocationRunResult,
            SimpleNamespace(state=kwargs["state"], outcome=outcome),
        )


def _service(invocation: _FakeInvocation) -> VerificationFailureDiagnoserService:
    return VerificationFailureDiagnoserService(
        invocation=cast(AutonomousInvocationService, invocation),
    )


def test_service_returns_valid_proposal(tmp_path: Path) -> None:
    invocation = _FakeInvocation(
        structured_output={
            "attribution": "PRODUCT_DEFECT",
            "rationale": "The acceptance is clear; the product fails it.",
        },
    )
    request = _request(tmp_path)
    proposal = _service(invocation).diagnose(request)

    assert proposal == SemanticDiagnosisProposal(
        attribution="PRODUCT_DEFECT",
        rationale="The acceptance is clear; the product fails it.",
    )


def test_service_invocation_is_constrained(tmp_path: Path) -> None:
    invocation = _FakeInvocation(
        structured_output={
            "attribution": "UNRESOLVED",
            "rationale": "Uncertain.",
        },
    )
    request = _request(tmp_path)
    _service(invocation).diagnose(request)

    (call,) = invocation.calls
    assert call["call_kind"] == DIAGNOSIS_CALL_KIND
    assert call["node_name"] == DIAGNOSIS_NODE_NAME
    assert call["allowed_tools"] == DIAGNOSER_TOOLS
    assert call["available_tools"] == DIAGNOSER_TOOLS
    assert call["json_schema"] == semantic_diagnosis_proposal_json_schema()
    assert call["permission_mode"] == "default"
    assert call["include_environment_capabilities"] is False
    assert call["safe_mode"] is False
    assert call["max_turns"] == DIAGNOSIS_MAX_TURNS
    # Budget accounting runs on the very state object the seam owns.
    assert call["state"] is request.state
    assert call["metadata"]["stage_id"] == STAGE_ID
    assert call["metadata"]["plan_revision"] == 1
    assert call["metadata"]["development_attempt"] == 1


@pytest.mark.parametrize(
    "invocation",
    [
        _FakeInvocation(raises=RuntimeError("process failed")),
        _FakeInvocation(success=False),
        _FakeInvocation(structured_output=None),
        _FakeInvocation(
            structured_output={
                "attribution": "NOT_A_CLASS",
                "rationale": "x",
            }
        ),
        _FakeInvocation(
            structured_output={
                "attribution": "PRODUCT_DEFECT",
                "rationale": "x",
                "route": "retry",
            }
        ),
    ],
    ids=[
        "invocation_raises",
        "unsuccessful_result",
        "missing_structured_output",
        "out_of_vocabulary_attribution",
        "extra_field",
    ],
)
def test_service_fails_closed(
    tmp_path: Path,
    invocation: _FakeInvocation,
) -> None:
    assert _service(invocation).diagnose(_request(tmp_path)) is None


# ──────────────────────────────────────────────────────────────────────
# Runtime seam attribution matrix
# ──────────────────────────────────────────────────────────────────────


def _diagnose(
    tmp_path: Path,
    *,
    diagnoser: object = None,
    completed_at: str = "2026-08-25T00:01:00+00:00",
) -> tuple[object, AutonomousState, Path]:
    repository = tmp_path / "repository"
    repository.mkdir(exist_ok=True)
    task_directory = tmp_path / "task"
    state = _state(repository)
    plan = _plan(repository)
    result = _failed_result(repository, completed_at=completed_at)
    decision = _diagnose_executed_verification_failure(
        state=state,
        task_directory=task_directory,
        plan=plan,
        current=_plan_stage(),
        development_attempt=1,
        verification_result=result,
        semantic_diagnoser=diagnoser,
    )
    return decision, state, task_directory


def test_seam_without_diagnoser_keeps_legacy_rationale(
    tmp_path: Path,
) -> None:
    decision, _, task_directory = _diagnose(tmp_path)
    assert decision.disposition == "DIAGNOSIS_RETRY"
    assert decision.failure_class == "UNRESOLVED"
    document = load_verification_failure_diagnoses(task_directory)
    (recorded,) = document.diagnoses
    assert recorded.attribution == "UNRESOLVED"
    assert recorded.rationale == _LEGACY_UNRESOLVED_RATIONALE


def test_seam_accepts_product_defect_attribution(tmp_path: Path) -> None:
    proposal = SemanticDiagnosisProposal(
        attribution="PRODUCT_DEFECT",
        rationale="The check faithfully encodes acceptance; the product "
        "behavior is what broke.",
    )
    decision, _, task_directory = _diagnose(
        tmp_path,
        diagnoser=lambda request: proposal,
    )
    assert decision.disposition == "DEVELOPMENT_REPAIR"
    assert decision.failure_class == "PRODUCT_DEFECT"
    assert decision.automatic is True
    (recorded,) = load_verification_failure_diagnoses(
        task_directory
    ).diagnoses
    assert recorded.attribution == "PRODUCT_DEFECT"
    assert recorded.rationale == proposal.rationale


def test_seam_accepts_infrastructure_attribution(tmp_path: Path) -> None:
    proposal = SemanticDiagnosisProposal(
        attribution="VERIFICATION_INFRASTRUCTURE",
        rationale="The harness asserts something the acceptance does not "
        "require.",
    )
    decision, _, _ = _diagnose(
        tmp_path,
        diagnoser=lambda request: proposal,
    )
    assert decision.disposition == "VERIFICATION_REPAIR"
    assert decision.failure_class == "VERIFICATION_INFRASTRUCTURE"
    assert decision.automatic is True


def test_seam_diagnoser_none_fails_closed(tmp_path: Path) -> None:
    decision, _, task_directory = _diagnose(
        tmp_path,
        diagnoser=lambda request: None,
    )
    assert decision.disposition == "DIAGNOSIS_RETRY"
    assert decision.failure_class == "UNRESOLVED"
    (recorded,) = load_verification_failure_diagnoses(
        task_directory
    ).diagnoses
    assert recorded.attribution == "UNRESOLVED"
    assert recorded.rationale == _FAIL_CLOSED_RATIONALE


def test_seam_diagnoser_exception_fails_closed(tmp_path: Path) -> None:
    def _exploding_diagnoser(request: object) -> None:
        raise RuntimeError("invocation exploded")

    decision, _, task_directory = _diagnose(
        tmp_path,
        diagnoser=_exploding_diagnoser,
    )
    assert decision.failure_class == "UNRESOLVED"
    (recorded,) = load_verification_failure_diagnoses(
        task_directory
    ).diagnoses
    assert recorded.rationale == _FAIL_CLOSED_RATIONALE


def test_seam_accepts_diagnoser_unresolved_rationale(
    tmp_path: Path,
) -> None:
    proposal = SemanticDiagnosisProposal(
        attribution="UNRESOLVED",
        rationale="Acceptance and the check disagree; that is a human "
        "requirements question.",
    )
    decision, _, task_directory = _diagnose(
        tmp_path,
        diagnoser=lambda request: proposal,
    )
    assert decision.disposition == "DIAGNOSIS_RETRY"
    (recorded,) = load_verification_failure_diagnoses(
        task_directory
    ).diagnoses
    assert recorded.attribution == "UNRESOLVED"
    assert recorded.rationale == proposal.rationale


def test_seam_reuses_existing_diagnosis_without_invocation(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()
    task_directory = tmp_path / "task"
    state = _state(repository)
    plan = _plan(repository)
    stage = _plan_stage()
    result = _failed_result(repository, completed_at="2026-08-25T00:01:00+00:00")
    identity = build_verification_failure_diagnosis_identity(
        task_id=TASK_ID,
        plan_revision=1,
        stage_id=STAGE_ID,
        development_attempt=1,
        commands=[COMMAND],
        source_result=result,
    )
    record_verification_failure_diagnosis(
        task_directory=task_directory,
        identity=identity,
        attribution="PRODUCT_DEFECT",
        evidence=(
            VerificationFailureDiagnosticEvidence(
                kind="command_result",
                reference="verification-result.json#commands/0",
                summary="Earlier validated attribution.",
            ),
        ),
        rationale="Earlier validated attribution.",
    )

    def _forbidden_diagnoser(request: object) -> None:
        raise AssertionError("an existing diagnosis must not be re-diagnosed")

    decision = _diagnose_executed_verification_failure(
        state=state,
        task_directory=task_directory,
        plan=plan,
        current=stage,
        development_attempt=1,
        verification_result=result,
        semantic_diagnoser=_forbidden_diagnoser,
    )
    assert decision.disposition == "DEVELOPMENT_REPAIR"
    assert (
        len(load_verification_failure_diagnoses(task_directory).diagnoses)
        == 1
    )


def test_seam_conflict_surfaces_before_any_invocation(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()
    task_directory = tmp_path / "task"
    state = _state(repository)
    plan = _plan(repository)
    stage = _plan_stage()
    result = _failed_result(repository, completed_at="2026-08-25T00:01:00+00:00")
    identity = build_verification_failure_diagnosis_identity(
        task_id=TASK_ID,
        plan_revision=1,
        stage_id=STAGE_ID,
        development_attempt=1,
        commands=[COMMAND],
        source_result=result,
    )
    record_verification_failure_diagnosis(
        task_directory=task_directory,
        identity=identity,
        attribution="UNRESOLVED",
        evidence=(
            VerificationFailureDiagnosticEvidence(
                kind="command_result",
                reference="verification-result.json#commands/0",
                summary="Earlier occurrence.",
            ),
        ),
        rationale="Earlier occurrence.",
    )

    def _forbidden_diagnoser(request: object) -> None:
        raise AssertionError("a conflicting diagnosis must not be invoked")

    # Same executed failure but a different development attempt: the digest
    # matches while the identity does not.
    with pytest.raises(Exception, match="conflicts with diagnosis identity"):
        _diagnose_executed_verification_failure(
            state=state,
            task_directory=task_directory,
            plan=plan,
            current=stage,
            development_attempt=2,
            verification_result=result,
            semantic_diagnoser=_forbidden_diagnoser,
        )


def test_seam_bound_exhaustion_skips_diagnoser(tmp_path: Path) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()
    task_directory = tmp_path / "task"
    state = _state(repository)
    plan = _plan(repository)
    stage = _plan_stage()

    # Two prior diagnoses for two distinct executed failures fill the bound.
    for attempt, completed_at in (
        (1, "2026-08-25T00:01:00+00:00"),
        (2, "2026-08-25T00:03:00+00:00"),
    ):
        result = _failed_result(repository, completed_at=completed_at)
        identity = build_verification_failure_diagnosis_identity(
            task_id=TASK_ID,
            plan_revision=1,
            stage_id=STAGE_ID,
            development_attempt=attempt,
            commands=[COMMAND],
            source_result=result,
        )
        record_verification_failure_diagnosis(
            task_directory=task_directory,
            identity=identity,
            attribution="UNRESOLVED",
            evidence=(
                VerificationFailureDiagnosticEvidence(
                    kind="command_result",
                    reference="verification-result.json#commands/0",
                    summary=f"Occurrence {attempt}.",
                ),
            ),
            rationale=f"Occurrence {attempt}.",
        )

    def _forbidden_diagnoser(request: object) -> None:
        raise AssertionError("an exhausted bound must not invoke a diagnoser")

    third_result = _failed_result(
        repository, completed_at="2026-08-25T00:05:00+00:00"
    )
    with pytest.raises(Exception, match="bound is exhausted"):
        _diagnose_executed_verification_failure(
            state=state,
            task_directory=task_directory,
            plan=plan,
            current=stage,
            development_attempt=3,
            verification_result=third_result,
            semantic_diagnoser=_forbidden_diagnoser,
        )


# ──────────────────────────────────────────────────────────────────────
# End-to-end through apply_plan_progress
# ──────────────────────────────────────────────────────────────────────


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


def _run_failed_attempt_with_diagnoser(
    *,
    state: AutonomousState,
    repository: Path,
    task_directory: Path,
    completed_at: str,
    diagnoser: object,
) -> object:
    commenced = prepare_next_plan_stage(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
    )
    assert commenced is not None
    save_verification_result(
        task_directory,
        _failed_result(repository, completed_at=completed_at),
    )
    return apply_plan_progress(
        state=state,
        repository_path=repository,
        task_directory=task_directory,
        stage_result=STAGE_COMPLETE_RESULT,
        stage_document=_stage_document(state),
        semantic_diagnoser=diagnoser,
    )


def test_product_defect_diagnosis_keeps_stage_repairable(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()
    task_directory = tmp_path / "task"
    _plan(repository)
    state = _state(repository)

    proposal = SemanticDiagnosisProposal(
        attribution="PRODUCT_DEFECT",
        rationale="The product breaks a faithful check.",
    )
    _run_failed_attempt_with_diagnoser(
        state=state,
        repository=repository,
        task_directory=task_directory,
        completed_at="2026-08-25T00:01:00+00:00",
        diagnoser=lambda request: proposal,
    )

    # DEVELOPMENT_REPAIR keeps the stage retryable: no escalation.
    assert state.status == "paused"
    assert state.last_stage_result == "verification_failed"
    assert state.human_required_reason is None
    persisted = load_autonomous_state(task_directory)
    assert persisted.status != "human_required"
    (recorded,) = load_verification_failure_diagnoses(
        task_directory
    ).diagnoses
    assert recorded.attribution == "PRODUCT_DEFECT"


def test_infrastructure_diagnosis_escalates_without_development_retry(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()
    task_directory = tmp_path / "task"
    _plan(repository)
    state = _state(repository)

    proposal = SemanticDiagnosisProposal(
        attribution="VERIFICATION_INFRASTRUCTURE",
        rationale="The check asserts more than the acceptance requires.",
    )
    _run_failed_attempt_with_diagnoser(
        state=state,
        repository=repository,
        task_directory=task_directory,
        completed_at="2026-08-25T00:01:00+00:00",
        diagnoser=lambda request: proposal,
    )

    # A verifier-attributed executed failure escalates immediately with the
    # typed infrastructure reason instead of burning a development attempt.
    persisted = load_autonomous_state(task_directory)
    assert persisted.status == "human_required"
    assert (
        persisted.human_required_reason
        == "verification_infrastructure_unresolved"
    )
    assert persisted.human_required_detail is not None
    assert "verification infrastructure" in (
        persisted.human_required_detail
    )
    # Exactly one diagnosis was recorded and no development retry signal.
    (recorded,) = load_verification_failure_diagnoses(
        task_directory
    ).diagnoses
    assert recorded.attribution == "VERIFICATION_INFRASTRUCTURE"


def test_diagnoser_failure_stays_unresolved_and_retryable(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()
    task_directory = tmp_path / "task"
    _plan(repository)
    state = _state(repository)

    def _exploding_diagnoser(request: object) -> None:
        raise RuntimeError("no model available")

    _run_failed_attempt_with_diagnoser(
        state=state,
        repository=repository,
        task_directory=task_directory,
        completed_at="2026-08-25T00:01:00+00:00",
        diagnoser=_exploding_diagnoser,
    )

    assert state.status == "paused"
    persisted = load_autonomous_state(task_directory)
    assert persisted.status != "human_required"
    (recorded,) = load_verification_failure_diagnoses(
        task_directory
    ).diagnoses
    assert recorded.attribution == "UNRESOLVED"
    assert recorded.rationale == _FAIL_CLOSED_RATIONALE
