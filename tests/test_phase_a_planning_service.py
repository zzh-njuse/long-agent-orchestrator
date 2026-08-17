"""Independent Phase A planning service tests."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from long_agent_orchestrator.audit_plan import (
    audit_plan_path,
    load_audit_plan,
)
from long_agent_orchestrator.audit_runtime import (
    audit_cycle_directory,
    create_audit_context,
)
from long_agent_orchestrator.autonomous_invocation import (
    AutonomousInvocationService,
)
from long_agent_orchestrator.autonomous_runtime import (
    AutonomousInvocationContext,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.phase_a_planning_service import (
    PhaseAPlanningInvocationError,
    PhaseAPlanningProtocolError,
    PhaseAPlanningService,
    PhaseAPlanningWorkspaceError,
    phase_a_workspace_path,
)
from long_agent_orchestrator.requirement_revision import (
    create_requirement_revision,
)


def _requirement_text(
    behavior: str,
) -> str:
    return f"""\
# Authoritative Requirements

## Functional Requirements

### REQ-001 — Example behavior

Required: yes
Verification: auto

Requirement:
{behavior}

Preconditions:
- The system is ready.

Acceptance:
- The observable result is correct.

Failure Behavior:
- Invalid input fails safely.

Verification Constraints:
- Verify the externally observable result.
"""


def _candidate_payload() -> dict[
    str,
    object,
]:
    return {
        "schema_version": 1,
        "requirements": {
            "REQ-001": {
                "checks": [
                    {
                        "covers": [
                            "REQ",
                            "ACC-1",
                            "FAIL-1",
                        ],
                        "applies_preconditions": [
                            "PRE-1",
                        ],
                        "verification_constraints": [
                            "VC-1",
                        ],
                        "role": "challenge",
                        "preferred_method": (
                            "runtime_interaction"
                        ),
                        "intent": (
                            "Exercise the required "
                            "observable behavior and "
                            "challenge invalid input."
                        ),
                    }
                ]
            }
        },
    }


def _setup_cycle(
    tmp_path: Path,
    *,
    task_inside_repository: bool = False,
) -> tuple[
    Path,
    Path,
    AutonomousState,
]:
    repository = (
        tmp_path / "repository"
    )
    repository.mkdir()

    task_directory = (
        repository / "runtime" / "task"
        if task_inside_repository
        else tmp_path / "state" / "task"
    )
    task_directory.mkdir(
        parents=True
    )

    source = (
        repository / "requirements.md"
    )
    source.write_text(
        _requirement_text(
            "Perform the original behavior."
        ),
        encoding="utf-8",
    )

    revision = (
        create_requirement_revision(
            repository_path=repository,
            task_directory=task_directory,
            source_paths=[source],
        )
    )

    cycle_directory = (
        audit_cycle_directory(
            task_directory,
            1,
        )
    )
    cycle_directory.mkdir(
        parents=True,
        exist_ok=True,
    )

    create_audit_context(
        task_directory=task_directory,
        audit_cycle=1,
        requirement_revision_id=(
            revision
            .requirement_revision_id
        ),
        project_snapshot_id=(
            "SNAP-000001"
        ),
    )

    state = cast(
        AutonomousState,
        SimpleNamespace(
            task_id="task-1",
        ),
    )

    return (
        repository,
        task_directory,
        state,
    )


class _FakeInvocation:
    def __init__(
        self,
        *,
        runtime: AutonomousInvocationContext,
        structured_output: (
            dict[str, Any] | None
        ),
        success: bool = True,
    ) -> None:
        self.runtime = runtime
        self.structured_output = (
            structured_output
        )
        self.success = success
        self.calls: list[
            dict[str, Any]
        ] = []

    def run(
        self,
        **kwargs: Any,
    ) -> object:
        self.calls.append(
            dict(kwargs)
        )

        state = kwargs[
            "state"
        ]

        model_result = SimpleNamespace(
            success=self.success,
            structured_output=(
                self.structured_output
            ),
            terminal_reason=(
                None
                if self.success
                else "process_error"
            ),
            failure_kind=(
                None
                if self.success
                else "process_error"
            ),
        )

        return SimpleNamespace(
            state=state,
            outcome=SimpleNamespace(
                result=model_result
            ),
        )


def _service(
    *,
    repository: Path,
    task_directory: Path,
    structured_output: (
        dict[str, Any] | None
    ),
    success: bool = True,
) -> tuple[
    PhaseAPlanningService,
    _FakeInvocation,
]:
    fake = _FakeInvocation(
        runtime=(
            AutonomousInvocationContext(
                task_directory=(
                    task_directory
                ),
                repository_path=(
                    repository
                ),
                claude_executable=(
                    "fake-claude"
                ),
            )
        ),
        structured_output=(
            structured_output
        ),
        success=success,
    )

    service = PhaseAPlanningService(
        invocation=cast(
            AutonomousInvocationService,
            fake,
        )
    )

    return service, fake


def test_phase_a_service_runs_with_hard_isolation_and_persists_plan(
    tmp_path: Path,
) -> None:
    (
        repository,
        task_directory,
        state,
    ) = _setup_cycle(
        tmp_path
    )

    source = (
        repository / "requirements.md"
    )
    drifted = (
        _requirement_text(
            "Perform later repository drift."
        )
        .replace(
            "Acceptance:\n"
            "- The observable result is correct.\n",
            "Acceptance:\n"
            "- The observable result is correct.\n"
            "- Drift-only acceptance criterion.\n",
        )
    )

    source.write_text(
        drifted,
        encoding="utf-8",
    )

    service, fake = _service(
        repository=repository,
        task_directory=task_directory,
        structured_output=(
            _candidate_payload()
        ),
    )

    result = service.run(
        state=state,
        audit_cycle=1,
        max_turns=7,
    )

    assert len(fake.calls) == 1

    call = fake.calls[0]

    assert call[
        "call_kind"
    ] == "task_audit_phase_a"

    assert call[
        "resume_session_id"
    ] is None

    assert call[
        "permission_mode"
    ] == "default"

    assert call[
        "allowed_tools"
    ] is None

    assert call[
        "available_tools"
    ] == ()

    assert (
        call[
            "include_environment_capabilities"
        ]
        is False
    )

    assert call[
        "node_name"
    ] == "task_audit_phase_a"

    assert call[
        "max_turns"
    ] == 7

    workspace = cast(
        Path,
        call[
            "working_directory"
        ],
    )

    assert workspace == (
        phase_a_workspace_path(
            task_directory,
            1,
        ).resolve()
    )

    assert not (
        workspace
        .is_relative_to(
            repository.resolve()
        )
    )

    prompt = cast(
        str,
        call[
            "prompt"
        ],
    )

    assert (
        "Perform the original behavior."
        in prompt
    )
    assert (
        "Perform later repository drift."
        not in prompt
    )
    assert (
        "Drift-only acceptance criterion."
        not in prompt
    )

    index_text = prompt.split(
        "----- BEGIN CONTROLLER REQUIREMENT INDEX -----\n",
        1,
    )[1].split(
        "\n----- END CONTROLLER REQUIREMENT INDEX -----",
        1,
    )[0]

    assert '"ACC-1"' in index_text
    assert '"ACC-2"' not in index_text

    schema = call[
        "json_schema"
    ]
    assert isinstance(
        schema,
        dict,
    )
    assert set(
        schema["properties"]
    ) == {
        "requirements",
    }
    assert (
        "schema_version"
        not in schema.get(
            "required",
            [],
        )
    )

    plan = result.audit_plan

    assert plan.task_id == "task-1"
    assert plan.audit_cycle == 1
    assert (
        plan.requirement_revision_id
        == "REQREV-000001"
    )
    assert (
        plan.project_snapshot_id
        == "SNAP-000001"
    )

    assert (
        plan
        .requirements[
            "REQ-001"
        ]
        .checks[0]
        .check_id
        == "CHK-000001"
    )

    loaded = load_audit_plan(
        task_directory=task_directory,
        audit_cycle=1,
        expected_task_id="task-1",
    )

    assert loaded == plan


def test_phase_a_workspace_inside_product_repository_is_rejected(
    tmp_path: Path,
) -> None:
    (
        repository,
        task_directory,
        state,
    ) = _setup_cycle(
        tmp_path,
        task_inside_repository=True,
    )

    service, fake = _service(
        repository=repository,
        task_directory=task_directory,
        structured_output=(
            _candidate_payload()
        ),
    )

    with pytest.raises(
        PhaseAPlanningWorkspaceError,
        match="must not overlap",
    ):
        service.run(
            state=state,
            audit_cycle=1,
            max_turns=7,
        )

    assert fake.calls == []

    assert not audit_plan_path(
        task_directory,
        1,
    ).exists()


def test_phase_a_service_rejects_missing_structured_output(
    tmp_path: Path,
) -> None:
    (
        repository,
        task_directory,
        state,
    ) = _setup_cycle(
        tmp_path
    )

    service, fake = _service(
        repository=repository,
        task_directory=task_directory,
        structured_output=None,
    )

    with pytest.raises(
        PhaseAPlanningProtocolError,
        match="without structured_output",
    ):
        service.run(
            state=state,
            audit_cycle=1,
            max_turns=7,
        )

    assert len(fake.calls) == 1

    assert not audit_plan_path(
        task_directory,
        1,
    ).exists()


def test_phase_a_service_rejects_controller_invalid_candidate(
    tmp_path: Path,
) -> None:
    (
        repository,
        task_directory,
        state,
    ) = _setup_cycle(
        tmp_path
    )

    payload = (
        _candidate_payload()
    )

    requirements = cast(
        dict[str, Any],
        payload[
            "requirements"
        ],
    )
    checks = cast(
        list[dict[str, Any]],
        requirements[
            "REQ-001"
        ][
            "checks"
        ],
    )
    checks[0][
        "role"
    ] = "normal"

    service, _ = _service(
        repository=repository,
        task_directory=task_directory,
        structured_output=payload,
    )

    with pytest.raises(
        PhaseAPlanningProtocolError,
        match="Controller validation",
    ):
        service.run(
            state=state,
            audit_cycle=1,
            max_turns=7,
        )

    assert not audit_plan_path(
        task_directory,
        1,
    ).exists()


def test_phase_a_service_surfaces_invocation_failure(
    tmp_path: Path,
) -> None:
    (
        repository,
        task_directory,
        state,
    ) = _setup_cycle(
        tmp_path
    )

    service, fake = _service(
        repository=repository,
        task_directory=task_directory,
        structured_output=None,
        success=False,
    )

    with pytest.raises(
        PhaseAPlanningInvocationError,
        match="process_error",
    ):
        service.run(
            state=state,
            audit_cycle=1,
            max_turns=7,
        )

    assert len(fake.calls) == 1

    assert not audit_plan_path(
        task_directory,
        1,
    ).exists()
