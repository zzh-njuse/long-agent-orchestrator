import hashlib
from pathlib import Path

import pytest

from long_agent_orchestrator.autonomous_state import AutonomousState
from long_agent_orchestrator.human_authorization import (
    HumanAuthorizationError,
    build_requirement_revision_authorization_request,
    load_human_authorization_request,
    save_human_authorization_request,
)
from long_agent_orchestrator.human_input import (
    PendingHumanInput,
    TypedDecisionOption,
    TypedDecisionPayload,
)
from long_agent_orchestrator.human_request_semantics import (
    phase_g_timeout_eligible,
    project_human_request,
)
from long_agent_orchestrator.requirement_revision import (
    RequirementRevisionFile,
    RequirementRevisionManifest,
    RequirementSourceDriftEntry,
)


def _state(**updates: object) -> AutonomousState:
    state = AutonomousState(
        task_id="task-1",
        repository_path="/repo",
        task_description="human semantics",
        base_commit="abc123",
    )
    return state.model_copy(update=updates)


def _pending(input_type: str, *, deadline: str | None) -> PendingHumanInput:
    return PendingHumanInput(
        schema_version=1,
        request_id="request-1",
        task_id="task-1",
        question="Choose an implementation detail.",
        recommendation="Choose A.",
        fallback="Choose A.",
        created_at="2026-08-24T00:00:00+00:00",
        deadline=deadline,
        stage_number=1,
        input_type=input_type,  # type: ignore[arg-type]
    )


def _authorization(tmp_path: Path):
    repository = tmp_path / "repo"
    task_directory = tmp_path / "state"
    repository.mkdir()
    source = repository / "requirements.md"
    source.write_text("proposed requirement\n", encoding="utf-8")
    current_digest = "sha256:" + hashlib.sha256(b"current requirement\n").hexdigest()
    manifest = RequirementRevisionManifest(
        schema_version=2,
        requirement_revision_id="REQREV-000001",
        created_at="2026-08-24T00:00:00+00:00",
        fingerprint="sha256:" + "0" * 64,
        files=[
            RequirementRevisionFile(
                source_path="requirements.md",
                frozen_path="files/requirements.md",
                fingerprint=current_digest,
                source_role="requirement_contract",
            )
        ],
    )
    request = build_requirement_revision_authorization_request(
        task_id="task-1",
        task_directory=task_directory,
        repository_path=repository,
        manifest=manifest,
        drift_entries=(
            RequirementSourceDriftEntry(
                source_path="requirements.md",
                drift_type="modified",
            ),
        ),
        reason="The authoritative Requirement source changed.",
        created_at="2026-08-24T00:01:00+00:00",
    )
    return task_directory, request


def test_projection_matrix_keeps_hard_stops_distinct(tmp_path: Path) -> None:
    task_directory, authorization = _authorization(tmp_path)
    save_human_authorization_request(authorization, task_directory)

    failure = project_human_request(
        _state(
            status="human_required",
            human_required_reason="development_blocked",
        )
    )
    assert failure.semantic == "FAILURE_ESCALATION"
    assert failure.timeout_policy == "FORBIDDEN"

    auth = project_human_request(
        _state(
            status="human_required",
            human_required_reason="requirement_revision_required",
        ),
        authorization=authorization,
    )
    assert auth.semantic == "HUMAN_AUTHORIZATION_REQUIRED"
    assert auth.protocol == "REQUIREMENT_REVISION"
    assert auth.timeout_policy == "FORBIDDEN"
    assert authorization.request_id in (auth.request_reference or "")

    verification = project_human_request(
        _state(
            status="waiting_input",
            pending_input_type="requirement_verification",
        )
    )
    assert verification.semantic == "NONE"
    assert verification.protocol == "HUMAN_VERIFICATION"
    assert verification.timeout_policy == "FORBIDDEN"


def test_stage_decision_is_explicitly_not_yet_phase_g_eligible() -> None:
    pending = _pending(
        "stage_decision",
        deadline="2026-08-24T00:15:00+00:00",
    )
    projection = project_human_request(
        _state(status="waiting_input", pending_input_type="stage_decision"),
        pending=pending,
    )

    assert projection.semantic == "HUMAN_DECISION_REQUIRED"
    assert projection.timeout_policy == "LEGACY_DECLARED_FALLBACK"
    assert projection.authority_validation == "UNPROVEN_LEGACY"
    assert not phase_g_timeout_eligible(projection)
    assert "Phase G" in projection.reason


def _typed_pending(deadline: str | None) -> PendingHumanInput:
    return PendingHumanInput(
        schema_version=1,
        request_id="request-1",
        task_id="task-1",
        question="Which execution model should this stage use?",
        recommendation="",
        fallback="sync",
        created_at="2026-08-24T00:00:00+00:00",
        deadline=deadline,
        stage_number=1,
        input_type="stage_decision",
        typed_decision=TypedDecisionPayload(
            request_schema="capability_v1",
            kind="engineering_tradeoff",
            options=(
                TypedDecisionOption(id="sync", summary="Keep synchronous"),
                TypedDecisionOption(id="async", summary="Switch to async"),
            ),
            fallback_option_id="sync",
            authority_validation="CONTROLLER_SEPARATED",
        ),
    )


def test_typed_stage_decision_passes_the_phase_g_gate() -> None:
    """2.4 Step D: the validated typed payload is the authority proof."""
    pending = _typed_pending(deadline="2026-08-24T00:30:00+00:00")
    projection = project_human_request(
        _state(status="waiting_input", pending_input_type="stage_decision"),
        pending=pending,
    )

    assert projection.semantic == "HUMAN_DECISION_REQUIRED"
    assert projection.protocol == "STAGE_DECISION"
    assert projection.timeout_policy == "LEGACY_DECLARED_FALLBACK"
    assert projection.authority_validation == "CONTROLLER_SEPARATED"
    assert projection.request_reference == "pending-human-input.json#request-1"
    assert phase_g_timeout_eligible(projection)


def test_waiting_input_without_pending_record_stays_unproven() -> None:
    """Typed facts only exist on the validated pending record; without it
    the projection has nothing to certify and keeps the legacy verdict."""
    projection = project_human_request(
        _state(status="waiting_input", pending_input_type="stage_decision"),
        pending=None,
    )

    assert projection.authority_validation == "UNPROVEN_LEGACY"
    assert not phase_g_timeout_eligible(projection)


def test_plan_revision_is_authorization_without_timeout() -> None:
    pending = _pending("plan_revision", deadline=None)
    projection = project_human_request(
        _state(status="waiting_input", pending_input_type="plan_revision"),
        pending=pending,
    )

    assert projection.semantic == "HUMAN_AUTHORIZATION_REQUIRED"
    assert projection.protocol == "PLAN_REVISION"
    assert projection.timeout_policy == "FORBIDDEN"


def test_dead_human_decision_reason_remains_a_hard_stop() -> None:
    projection = project_human_request(
        _state(
            status="human_required",
            human_required_reason="human_decision_required",
        )
    )
    assert projection.semantic == "FAILURE_ESCALATION"
    assert projection.timeout_policy == "FORBIDDEN"


def test_authorization_round_trip_has_no_deadline_or_fallback(
    tmp_path: Path,
) -> None:
    task_directory, request = _authorization(tmp_path)
    save_human_authorization_request(request, task_directory)
    loaded = load_human_authorization_request(task_directory)

    assert loaded == request
    assert loaded is not None
    assert loaded.deadline is None
    assert loaded.fallback is None
    assert loaded.current_authoritative_value[0].value_digest != (
        loaded.proposed_value[0].value_digest
    )
    assert loaded.affected_authority_surfaces == ("REQUIREMENTS",)


def test_pending_authorization_cannot_be_overwritten(tmp_path: Path) -> None:
    task_directory, request = _authorization(tmp_path)
    save_human_authorization_request(request, task_directory)
    changed = request.model_copy(
        update={
            "request_id": "HAUTH-" + "1" * 64,
            "reason": "Different proposal.",
        }
    )
    with pytest.raises(HumanAuthorizationError, match="already pending"):
        save_human_authorization_request(changed, task_directory)
