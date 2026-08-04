"""Control-flow tests for repair orchestration."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

import long_agent_orchestrator.repair_orchestration as orchestration
from long_agent_orchestrator.autonomous_state import AutonomousState
from long_agent_orchestrator.repair_orchestration import (
    RepairOrchestrationContextError,
    RepairOrchestrationService,
)
from long_agent_orchestrator.repair_plan_application import (
    RepairPlanApplicationReconcileResult,
    repair_plan_application_commit_path,
    repair_plan_application_intent_path,
)
from long_agent_orchestrator.repair_plan_proposal import RepairPlanProposal
from long_agent_orchestrator.repair_planning_invocation import (
    RepairPlanningRunResult,
    RepairPlanningService,
)
from long_agent_orchestrator.repair_request import (
    RepairRequestBlocker,
    RepairRequestDocument,
)


def _request(
    request_id: str = "RRQ-000001",
    repair_round: int = 1,
) -> RepairRequestDocument:
    return RepairRequestDocument(
        repair_request_id=request_id,
        task_id="task-1",
        repair_round=repair_round,
        requirement_revision_id="REQREV-000001",
        source_project_snapshot_id="SNAP-000001",
        source_audit_cycle=repair_round,
        source_audit_result="audit-result.json",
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


def _state(repository_path: Path) -> AutonomousState:
    return AutonomousState(
        task_id="task-1",
        repository_path=str(repository_path),
        task_description="repair orchestration test",
        base_commit="deadbeef",
        status="paused",
        handoff_ready=False,
        last_stage_result="plan_exhausted",
        plan_required=True,
        plan_path=str(repository_path / "docs/agent/PLAN.json"),
        plan_revision=1,
        plan_stage_count=1,
        completed_plan_stages=1,
    )


class _FakePlanning:
    def __init__(
        self,
        *,
        repository_path: Path,
        task_directory: Path,
        result: RepairPlanningRunResult | None,
    ) -> None:
        self.invocation = SimpleNamespace(
            runtime=SimpleNamespace(
                repository_path=repository_path,
                task_directory=task_directory,
            )
        )
        self.result = result
        self.calls = 0

    def run(
        self,
        *,
        state: AutonomousState,
        max_turns: int,
    ) -> RepairPlanningRunResult:
        self.calls += 1

        if self.result is None:
            raise AssertionError("planning must not run")

        return self.result


def _planning_result(
    *,
    state: AutonomousState,
    request: RepairRequestDocument,
) -> RepairPlanningRunResult:
    return cast(
        RepairPlanningRunResult,
        SimpleNamespace(
            state=state,
            repair_request=request,
            proposal=cast(RepairPlanProposal, object()),
        ),
    )


def _application(
    *,
    request: RepairRequestDocument,
) -> RepairPlanApplicationReconcileResult:
    return cast(
        RepairPlanApplicationReconcileResult,
        SimpleNamespace(
            transaction=SimpleNamespace(
                committed=True,
                intent=SimpleNamespace(
                    repair_request_id=request.repair_request_id,
                    task_id=request.task_id,
                ),
            )
        ),
    )


def test_new_repair_plans_then_creates_intent_and_reconciles(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository_path = tmp_path / "repo"
    task_directory = tmp_path / "task"
    repository_path.mkdir()
    task_directory.mkdir()

    request = _request()
    state = _state(repository_path)

    fake = _FakePlanning(
        repository_path=repository_path,
        task_directory=task_directory,
        result=_planning_result(
            state=state,
            request=request,
        ),
    )

    monkeypatch.setattr(
        orchestration,
        "list_repair_requests",
        lambda **_kwargs: (request,),
    )

    created: list[str] = []
    reconciled: list[str] = []

    def fake_create(**kwargs: Any) -> Any:
        proposal = kwargs["proposal"]
        assert proposal is not None
        created.append(request.repair_request_id)
        return SimpleNamespace(
            repair_request_id=request.repair_request_id,
            task_id=request.task_id,
        )

    def fake_reconcile(**kwargs: Any) -> Any:
        reconciled.append(kwargs["repair_request_id"])
        return _application(request=request)

    monkeypatch.setattr(
        orchestration,
        "create_repair_plan_application_intent",
        fake_create,
    )
    monkeypatch.setattr(
        orchestration,
        "reconcile_repair_plan_application",
        fake_reconcile,
    )

    result = RepairOrchestrationService(
        planning=cast(RepairPlanningService, fake)
    ).run(
        state=state,
        model_max_turns=7,
    )

    assert fake.calls == 1
    assert created == ["RRQ-000001"]
    assert reconciled == ["RRQ-000001"]
    assert result.planning_ran is True
    assert result.recovered_existing_intent is False
    assert result.application_committed is True


def test_existing_intent_recovers_without_replanning(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository_path = tmp_path / "repo"
    task_directory = tmp_path / "task"
    repository_path.mkdir()
    task_directory.mkdir()

    request = _request()
    state = _state(repository_path)

    intent_path = repair_plan_application_intent_path(
        task_directory,
        repair_request_id=request.repair_request_id,
    )
    intent_path.parent.mkdir(parents=True)
    intent_path.touch()

    fake = _FakePlanning(
        repository_path=repository_path,
        task_directory=task_directory,
        result=None,
    )

    monkeypatch.setattr(
        orchestration,
        "list_repair_requests",
        lambda **_kwargs: (request,),
    )
    monkeypatch.setattr(
        orchestration,
        "reconcile_repair_plan_application",
        lambda **_kwargs: _application(request=request),
    )

    result = RepairOrchestrationService(
        planning=cast(RepairPlanningService, fake)
    ).run(
        state=state,
        model_max_turns=7,
    )

    assert fake.calls == 0
    assert result.planning is None
    assert result.planning_ran is False
    assert result.recovered_existing_intent is True
    assert result.application_committed is True


def test_commit_without_intent_fails_closed_before_planning(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository_path = tmp_path / "repo"
    task_directory = tmp_path / "task"
    repository_path.mkdir()
    task_directory.mkdir()

    request = _request()
    state = _state(repository_path)

    commit_path = repair_plan_application_commit_path(
        task_directory,
        repair_request_id=request.repair_request_id,
    )
    commit_path.parent.mkdir(parents=True)
    commit_path.touch()

    fake = _FakePlanning(
        repository_path=repository_path,
        task_directory=task_directory,
        result=None,
    )

    monkeypatch.setattr(
        orchestration,
        "list_repair_requests",
        lambda **_kwargs: (request,),
    )

    with pytest.raises(
        RepairOrchestrationContextError,
        match="commit exists without",
    ):
        RepairOrchestrationService(
            planning=cast(RepairPlanningService, fake)
        ).run(
            state=state,
            model_max_turns=7,
        )

    assert fake.calls == 0


def test_latest_repair_request_is_selected(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository_path = tmp_path / "repo"
    task_directory = tmp_path / "task"
    repository_path.mkdir()
    task_directory.mkdir()

    old = _request()
    latest = _request(
        "RRQ-000002",
        2,
    )
    state = _state(repository_path)

    fake = _FakePlanning(
        repository_path=repository_path,
        task_directory=task_directory,
        result=_planning_result(
            state=state,
            request=latest,
        ),
    )

    monkeypatch.setattr(
        orchestration,
        "list_repair_requests",
        lambda **_kwargs: (old, latest),
    )
    monkeypatch.setattr(
        orchestration,
        "create_repair_plan_application_intent",
        lambda **_kwargs: SimpleNamespace(
            repair_request_id=latest.repair_request_id,
            task_id=latest.task_id,
        ),
    )
    monkeypatch.setattr(
        orchestration,
        "reconcile_repair_plan_application",
        lambda **_kwargs: _application(request=latest),
    )

    result = RepairOrchestrationService(
        planning=cast(RepairPlanningService, fake)
    ).run(
        state=state,
        model_max_turns=7,
    )

    assert result.repair_request == latest


@pytest.mark.parametrize(
    "value",
    [
        0,
        -1,
        True,
    ],
)
def test_model_max_turns_must_be_positive_integer(
    tmp_path: Path,
    value: int,
) -> None:
    repository_path = tmp_path / "repo"
    task_directory = tmp_path / "task"

    fake = _FakePlanning(
        repository_path=repository_path,
        task_directory=task_directory,
        result=None,
    )

    with pytest.raises(
        ValueError,
        match="positive integer",
    ):
        RepairOrchestrationService(
            planning=cast(RepairPlanningService, fake)
        ).run(
            state=_state(repository_path),
            model_max_turns=value,
        )
