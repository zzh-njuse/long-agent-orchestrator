"""Tests for repair orchestration + runtime-routing composition."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

import long_agent_orchestrator.repair_runtime_service as runtime_service
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.repair_orchestration import (
    RepairOrchestrationError,
    RepairOrchestrationRunResult,
    RepairOrchestrationService,
)
from long_agent_orchestrator.repair_runtime_routing import (
    RepairRuntimeRoutingError,
    RepairRuntimeRoutingResult,
)
from long_agent_orchestrator.repair_runtime_service import (
    RepairRuntimeService,
    RepairRuntimeServiceOrchestrationError,
    RepairRuntimeServiceRoutingError,
)


def _state(
    repository_path: Path,
) -> AutonomousState:
    return AutonomousState(
        task_id="task-1",
        repository_path=str(
            repository_path
        ),
        task_description="repair runtime service test",
        base_commit="deadbeef",
        status="paused",
        handoff_ready=False,
        last_stage_result="plan_exhausted",
        plan_required=True,
        plan_revision=2,
        plan_stage_count=2,
        completed_plan_stages=1,
    )


class _FakeOrchestration:
    def __init__(
        self,
        *,
        repository_path: Path,
        task_directory: Path,
        result: RepairOrchestrationRunResult | None,
        error: RepairOrchestrationError | None = None,
    ) -> None:
        self.planning = SimpleNamespace(
            invocation=SimpleNamespace(
                runtime=SimpleNamespace(
                    repository_path=repository_path,
                    task_directory=task_directory,
                )
            )
        )

        self.result = result
        self.error = error
        self.calls = 0
        self.max_turns: int | None = None

    def run(
        self,
        *,
        state: AutonomousState,
        model_max_turns: int,
    ) -> RepairOrchestrationRunResult:
        self.calls += 1
        self.max_turns = (
            model_max_turns
        )

        if self.error is not None:
            raise self.error

        if self.result is None:
            raise AssertionError(
                "missing fake orchestration result"
            )

        assert (
            self.result.state
            is state
        )

        return self.result


def _orchestration_result(
    state: AutonomousState,
) -> RepairOrchestrationRunResult:
    return cast(
        RepairOrchestrationRunResult,
        SimpleNamespace(
            state=state,
            application=SimpleNamespace(
                transaction=SimpleNamespace(
                    committed=True,
                )
            ),
        ),
    )


def _routing_result(
    state: AutonomousState,
    *,
    action: str = "routed",
) -> RepairRuntimeRoutingResult:
    return cast(
        RepairRuntimeRoutingResult,
        SimpleNamespace(
            state=state,
            action=action,
            development_ready=(
                action
                in {
                    "routed",
                    "already_routed",
                }
            ),
        ),
    )


def test_composes_orchestration_then_routing(
    monkeypatch: pytest.MonkeyPatch,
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

    state = _state(
        repository_path
    )

    orchestration_result = (
        _orchestration_result(
            state
        )
    )

    fake = _FakeOrchestration(
        repository_path=repository_path,
        task_directory=task_directory,
        result=orchestration_result,
    )

    calls: list[
        dict[str, object]
    ] = []

    def fake_route(
        **kwargs: object,
    ) -> RepairRuntimeRoutingResult:
        calls.append(
            kwargs
        )

        assert (
            kwargs["state"]
            is state
        )
        assert (
            kwargs["application"]
            is orchestration_result
            .application
        )

        return _routing_result(
            state
        )

    monkeypatch.setattr(
        runtime_service,
        "route_committed_repair_plan",
        fake_route,
    )

    result = RepairRuntimeService(
        orchestration=cast(
            RepairOrchestrationService,
            fake,
        )
    ).run(
        state=state,
        model_max_turns=9,
    )

    assert fake.calls == 1
    assert fake.max_turns == 9
    assert len(calls) == 1

    assert (
        calls[0][
            "repository_path"
        ]
        == repository_path
    )
    assert (
        calls[0][
            "task_directory"
        ]
        == task_directory
    )

    assert result.state is state
    assert (
        result.orchestration
        is orchestration_result
    )
    assert result.development_ready is True


def test_preserves_development_progressed_result(
    monkeypatch: pytest.MonkeyPatch,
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

    state = _state(
        repository_path
    )

    fake = _FakeOrchestration(
        repository_path=repository_path,
        task_directory=task_directory,
        result=(
            _orchestration_result(
                state
            )
        ),
    )

    monkeypatch.setattr(
        runtime_service,
        "route_committed_repair_plan",
        lambda **_kwargs: (
            _routing_result(
                state,
                action=(
                    "development_progressed"
                ),
            )
        ),
    )

    result = RepairRuntimeService(
        orchestration=cast(
            RepairOrchestrationService,
            fake,
        )
    ).run(
        state=state,
        model_max_turns=5,
    )

    assert (
        result.routing.action
        == "development_progressed"
    )
    assert (
        result.development_ready
        is False
    )


def test_wraps_orchestration_failure(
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

    state = _state(
        repository_path
    )

    fake = _FakeOrchestration(
        repository_path=repository_path,
        task_directory=task_directory,
        result=None,
        error=RepairOrchestrationError(
            "boom"
        ),
    )

    with pytest.raises(
        RepairRuntimeServiceOrchestrationError,
        match="repair orchestration failed",
    ):
        RepairRuntimeService(
            orchestration=cast(
                RepairOrchestrationService,
                fake,
            )
        ).run(
            state=state,
            model_max_turns=5,
        )


def test_wraps_routing_failure(
    monkeypatch: pytest.MonkeyPatch,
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

    state = _state(
        repository_path
    )

    fake = _FakeOrchestration(
        repository_path=repository_path,
        task_directory=task_directory,
        result=(
            _orchestration_result(
                state
            )
        ),
    )

    def fail_route(
        **_kwargs: object,
    ) -> RepairRuntimeRoutingResult:
        raise RepairRuntimeRoutingError(
            "boom"
        )

    monkeypatch.setattr(
        runtime_service,
        "route_committed_repair_plan",
        fail_route,
    )

    with pytest.raises(
        RepairRuntimeServiceRoutingError,
        match="repair runtime routing failed",
    ):
        RepairRuntimeService(
            orchestration=cast(
                RepairOrchestrationService,
                fake,
            )
        ).run(
            state=state,
            model_max_turns=5,
        )
