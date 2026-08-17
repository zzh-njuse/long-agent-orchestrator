"""Tests for read-only Development repair-planning invocation."""

from __future__ import annotations

import json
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
    load_autonomous_plan,
    save_autonomous_plan,
)
from long_agent_orchestrator.autonomous_runtime import (
    AutonomousInvocationContext,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.repair_plan_semantic_proposal import (
    repair_plan_semantic_proposal_json_schema,
)
from long_agent_orchestrator.repair_planning_invocation import (
    RepairPlanningContextError,
    RepairPlanningInvocationError,
    RepairPlanningProtocolError,
    RepairPlanningService,
)
from long_agent_orchestrator.repair_planning_prompt import (
    build_repair_planning_prompt,
)
from long_agent_orchestrator.repair_request import (
    RepairRequestBlocker,
    RepairRequestDocument,
    repair_request_path,
)


class _FakeInvocation:
    """Minimal fake for the Controller-owned invocation wrapper."""

    def __init__(
        self,
        *,
        repository_path: Path,
        task_directory: Path,
        structured_output: object | None,
        success: bool = True,
        terminal_reason: str | None = None,
        failure_kind: str | None = None,
    ) -> None:
        self.runtime = (
            AutonomousInvocationContext(
                task_directory=(
                    task_directory
                ),
                repository_path=(
                    repository_path
                ),
                claude_executable="claude",
            )
        )

        self.structured_output = (
            structured_output
        )

        self.success = success

        self.terminal_reason = (
            terminal_reason
        )

        self.failure_kind = (
            failure_kind
        )

        self.calls: list[
            dict[str, Any]
        ] = []

    def run(
        self,
        **kwargs: Any,
    ) -> AutonomousInvocationRunResult:
        self.calls.append(
            dict(
                kwargs
            )
        )

        model_result = (
            SimpleNamespace(
                success=self.success,
                terminal_reason=(
                    self.terminal_reason
                ),
                failure_kind=(
                    self.failure_kind
                ),
                structured_output=(
                    self.structured_output
                ),
            )
        )

        outcome = (
            SimpleNamespace(
                result=model_result
            )
        )

        return cast(
            AutonomousInvocationRunResult,
            SimpleNamespace(
                state=kwargs[
                    "state"
                ],
                outcome=outcome,
            ),
        )


def _current_plan() -> AutonomousPlanDocument:
    return AutonomousPlanDocument(
        task_id="task-1",
        objective="Complete the task.",
        revision=1,
        stages=[
            AutonomousPlanStage(
                stage_id="stage-001",
                title="Initial implementation",
                objective=(
                    "Implement the initial task."
                ),
                acceptance_criteria=[
                    "Initial implementation works.",
                ],
                verification_commands=[
                    "pytest -q",
                ],
                status="completed",
                attempts=1,
                completed_stage_number=1,
                last_summary=(
                    "Initial stage completed."
                ),
            ),
        ],
    )


def _repair_request() -> RepairRequestDocument:
    return RepairRequestDocument(
        repair_request_id="RRQ-000001",
        task_id="task-1",
        repair_round=1,
        requirement_revision_id=(
            "REQREV-000001"
        ),
        source_project_snapshot_id=(
            "SNAP-000001"
        ),
        source_audit_cycle=1,
        source_audit_result=(
            "audit/cycle-001/"
            "audit-result.json"
        ),
        blocking_requirements=(
            RepairRequestBlocker(
                requirement_id="REQ-001",
                blocker_type=(
                    "confirmed_gap"
                ),
                source="task_auditor",
                check_ids=(
                    "CHK-000001",
                ),
                evidence_ids=(
                    "EVID-000001",
                ),
            ),
        ),
    )


def _proposal_payload(
    current: AutonomousPlanDocument,
) -> dict[str, object]:
    """Model-owned semantics only: no identity echo, no stage IDs."""

    return {
        "proposed_stages": [
            {
                "title": (
                    "Repair requirement"
                ),
                "objective": (
                    "Repair the blocking "
                    "requirement."
                ),
                "dependencies": [
                    "stage-001",
                ],
                "acceptance_criteria": [
                    "The blocking behavior "
                    "is repaired.",
                ],
                "verification_commands": [
                    "pytest -q",
                ],
                "repair_for": [
                    "REQ-001",
                ],
            },
        ],
    }

def _invalid_mechanical_payload(
    current: AutonomousPlanDocument,
) -> dict[str, object]:
    """Schema-valid semantics that fail strict Controller validation."""

    payload = _proposal_payload(
        current
    )

    stages = payload[
        "proposed_stages"
    ]

    assert isinstance(
        stages,
        list,
    )

    stages[0][
        "repair_for"
    ] = [
        "REQ-404",
    ]

    return payload

def _persist_repair_request(
    task_directory: Path,
    request: RepairRequestDocument,
) -> None:
    path = repair_request_path(
        task_directory,
        repair_request_id=(
            request.repair_request_id
        ),
    )

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    path.write_text(
        json.dumps(
            request.model_dump(
                mode="json"
            ),
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def _state(
    repository_path: Path,
    current: AutonomousPlanDocument,
) -> AutonomousState:
    return AutonomousState(
        task_id="task-1",
        repository_path=str(
            repository_path
        ),
        task_description=(
            "Test repair planning."
        ),
        base_commit="deadbeef",
        status="paused",
        handoff_ready=False,
        last_stage_result=(
            "plan_exhausted"
        ),
        plan_required=True,
        plan_path=str(
            repository_path
            / "docs"
            / "agent"
            / "PLAN.json"
        ),
        plan_revision=(
            current.revision
        ),
        plan_stage_count=len(
            current.stages
        ),
        completed_plan_stages=len(
            current.stages
        ),
    )


def _setup(
    tmp_path: Path,
) -> tuple[
    Path,
    Path,
    AutonomousPlanDocument,
    RepairRequestDocument,
    AutonomousState,
]:
    repository_path = (
        tmp_path
        / "repo"
    )

    task_directory = (
        tmp_path
        / "task"
    )

    repository_path.mkdir()
    task_directory.mkdir()

    current = _current_plan()

    save_autonomous_plan(
        repository_path,
        current,
    )

    request = _repair_request()

    _persist_repair_request(
        task_directory,
        request,
    )

    state = _state(
        repository_path,
        current,
    )

    return (
        repository_path,
        task_directory,
        current,
        request,
        state,
    )


def _service(
    fake: _FakeInvocation,
) -> RepairPlanningService:
    return RepairPlanningService(
        invocation=cast(
            AutonomousInvocationService,
            fake,
        )
    )


def test_prompt_contains_exact_repair_context_and_planning_boundary(
    tmp_path: Path,
) -> None:
    (
        _repository_path,
        _task_directory,
        current,
        request,
        _state_value,
    ) = _setup(
        tmp_path
    )

    prompt = (
        build_repair_planning_prompt(
            repair_request=request,
            current_plan=current,
        )
    )

    assert (
        '"repair_request_id": '
        '"RRQ-000001"'
        in prompt
    )

    assert (
        '"requirement_id": '
        '"REQ-001"'
        in prompt
    )

    assert (
        '"revision": 1'
        in prompt
    )

    assert (
        "You are planning only."
        in prompt
    )

    assert (
        "Do not edit files"
        in prompt
    )

    assert (
        "repair_for expresses "
        "intended repair coverage only"
        in prompt
    )

    assert (
        "Do not claim TASK_COMPLETE"
        in prompt
    )


def test_service_uses_fresh_read_only_structured_invocation_and_validates(
    tmp_path: Path,
) -> None:
    (
        repository_path,
        task_directory,
        current,
        request,
        state,
    ) = _setup(
        tmp_path
    )

    fake = _FakeInvocation(
        repository_path=(
            repository_path
        ),
        task_directory=(
            task_directory
        ),
        structured_output=(
            _proposal_payload(
                current
            )
        ),
    )

    result = _service(
        fake
    ).run(
        state=state,
        max_turns=7,
    )

    assert len(
        fake.calls
    ) == 1

    call = fake.calls[0]

    assert (
        call[
            "resume_session_id"
        ]
        is None
    )

    assert call[
        "call_kind"
    ] == (
        "development_repair_planning"
    )

    assert call[
        "node_name"
    ] == (
        "development_repair_planning"
    )

    assert call[
        "allowed_tools"
    ] == (
        "Read",
        "Glob",
        "Grep",
    )

    assert call[
        "available_tools"
    ] == (
        "Read",
        "Glob",
        "Grep",
    )

    assert call[
        "json_schema"
    ] == (
        repair_plan_semantic_proposal_json_schema()
    )

    assert call[
        "max_turns"
    ] == 7

    assert call[
        "include_environment_capabilities"
    ] is False

    assert (
        result.repair_request
        == request
    )

    assert (
        result.proposal
        == result
        .validated_proposal
        .proposal
    )

    assert result.state is state

    # Planning is read-only: the authoritative PLAN has not been applied.
    persisted = (
        load_autonomous_plan(
            repository_path,
            expected_task_id=(
                "task-1"
            ),
        )
    )

    assert persisted == current


def test_service_requires_repair_request_before_invocation(
    tmp_path: Path,
) -> None:
    repository_path = (
        tmp_path
        / "repo"
    )

    task_directory = (
        tmp_path
        / "task"
    )

    repository_path.mkdir()
    task_directory.mkdir()

    current = _current_plan()

    save_autonomous_plan(
        repository_path,
        current,
    )

    state = _state(
        repository_path,
        current,
    )

    fake = _FakeInvocation(
        repository_path=(
            repository_path
        ),
        task_directory=(
            task_directory
        ),
        structured_output=(
            _proposal_payload(
                current
            )
        ),
    )

    with pytest.raises(
        RepairPlanningContextError,
        match=(
            "requires at least one "
            "durable repair request"
        ),
    ):
        _service(
            fake
        ).run(
            state=state,
            max_turns=5,
        )

    assert fake.calls == []


def test_service_fails_closed_on_model_invocation_failure(
    tmp_path: Path,
) -> None:
    (
        repository_path,
        task_directory,
        current,
        _request,
        state,
    ) = _setup(
        tmp_path
    )

    fake = _FakeInvocation(
        repository_path=(
            repository_path
        ),
        task_directory=(
            task_directory
        ),
        structured_output=None,
        success=False,
        terminal_reason=(
            "max_turns"
        ),
    )

    with pytest.raises(
        RepairPlanningInvocationError,
        match="max_turns",
    ):
        _service(
            fake
        ).run(
            state=state,
            max_turns=5,
        )

    assert (
        load_autonomous_plan(
            repository_path,
            expected_task_id=(
                "task-1"
            ),
        )
        == current
    )


def test_service_fails_closed_without_structured_output(
    tmp_path: Path,
) -> None:
    (
        repository_path,
        task_directory,
        current,
        _request,
        state,
    ) = _setup(
        tmp_path
    )

    fake = _FakeInvocation(
        repository_path=(
            repository_path
        ),
        task_directory=(
            task_directory
        ),
        structured_output=None,
    )

    with pytest.raises(
        RepairPlanningProtocolError,
        match=(
            "without structured_output"
        ),
    ):
        _service(
            fake
        ).run(
            state=state,
            max_turns=5,
        )

    assert (
        load_autonomous_plan(
            repository_path,
            expected_task_id=(
                "task-1"
            ),
        )
        == current
    )


def test_service_rejects_model_attempt_to_reference_another_repair_request(
    tmp_path: Path,
) -> None:
    """Identity is Controller-bound; a model echo cannot pass.

    The model-facing schema has no repair_request_id field at all, so a
    residual attempt to reference a different repair request is an
    extra key and fails closed before canonicalization.
    """

    (
        repository_path,
        task_directory,
        current,
        _request,
        state,
    ) = _setup(
        tmp_path
    )

    payload = _proposal_payload(
        current
    )

    stages = payload[
        "proposed_stages"
    ]

    assert isinstance(
        stages,
        list,
    )

    stages[0][
        "repair_request_id"
    ] = (
        "RRQ-000002"
    )

    fake = _FakeInvocation(
        repository_path=(
            repository_path
        ),
        task_directory=(
            task_directory
        ),
        structured_output=(
            payload
        ),
    )

    with pytest.raises(
        RepairPlanningProtocolError,
        match=(
            "invalid "
            "RepairPlanSemanticProposal "
            "schema"
        ),
    ):
        _service(
            fake
        ).run(
            state=state,
            max_turns=5,
        )

    assert (
        load_autonomous_plan(
            repository_path,
            expected_task_id=(
                "task-1"
            ),
        )
        == current
    )


def test_service_delegates_semantic_candidate_to_controller_validator(
    tmp_path: Path,
) -> None:
    (
        repository_path,
        task_directory,
        current,
        _request,
        state,
    ) = _setup(
        tmp_path
    )

    fake = _FakeInvocation(
        repository_path=(
            repository_path
        ),
        task_directory=(
            task_directory
        ),
        structured_output=(
            _invalid_mechanical_payload(
                current
            )
        ),
    )

    with pytest.raises(
        RepairPlanningProtocolError,
        match=(
            "failed Controller validation"
        ),
    ):
        _service(
            fake
        ).run(
            state=state,
            max_turns=5,
        )

    assert (
        load_autonomous_plan(
            repository_path,
            expected_task_id=(
                "task-1"
            ),
        )
        == current
    )
