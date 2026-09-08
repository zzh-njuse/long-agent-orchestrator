"""Single-turn independent Phase B Auditor invocation tests."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

import long_agent_orchestrator.phase_b_auditor_turn_service as service_module
from long_agent_orchestrator.autonomous_invocation import (
    AutonomousInvocationService,
)
from long_agent_orchestrator.autonomous_runtime import (
    AutonomousInvocationContext,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.phase_b_auditor_turn_service import (
    PhaseBAuditorTurnBindingError,
    PhaseBAuditorTurnInvocationError,
    PhaseBAuditorTurnProtocolError,
    PhaseBAuditorTurnService,
)
from long_agent_orchestrator.phase_b_product_view import (
    PhaseBProductView,
)


def _state(
    repository: Path,
) -> AutonomousState:
    return cast(
        AutonomousState,
        SimpleNamespace(
            task_id="task-1",
            repository_path=str(
                repository
            ),
        ),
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
        raise_error: bool = False,
        events: list[str] | None = None,
    ) -> None:
        self.runtime = runtime
        self.structured_output = (
            structured_output
        )
        self.success = success
        self.raise_error = raise_error
        self.events = (
            events
            if events is not None
            else []
        )
        self.calls: list[
            dict[str, Any]
        ] = []

    def run(
        self,
        **kwargs: Any,
    ) -> object:
        self.events.append(
            "invoke"
        )

        self.calls.append(
            dict(kwargs)
        )

        if self.raise_error:
            raise RuntimeError(
                "runner exploded"
            )

        model_result = (
            SimpleNamespace(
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
        )

        return SimpleNamespace(
            state=kwargs[
                "state"
            ],
            outcome=SimpleNamespace(
                result=model_result
            ),
        )


def _terminal_payload() -> dict[
    str,
    object,
]:
    return {
        "schema_version": 1,
        "add_check_proposals": [],
        "observations": [],
        "execution_requests": [],
        "check_result_proposals": [],
        "phase_complete": True,
    }


def _install_boundary(
    *,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    snapshot_id: str = (
        "SNAP-000001"
    ),
    events: list[str] | None = None,
) -> tuple[
    Path,
    Path,
    PhaseBProductView,
]:
    repository = (
        tmp_path / "repository"
    )
    repository.mkdir()

    task_directory = (
        tmp_path / "task"
    )
    task_directory.mkdir()

    workspace = (
        tmp_path / "phase-b-workspace"
    )
    workspace.mkdir()

    product_view_path = (
        tmp_path / "phase-b-product-view"
    )
    product_view_path.mkdir()

    (
        product_view_path
        / "product.txt"
    ).write_text(
        "snapshot-only product\n",
        encoding="utf-8",
    )

    product_view = (
        PhaseBProductView(
            audit_cycle=1,
            project_snapshot_id=(
                snapshot_id
            ),
            project_fingerprint=(
                "sha256:"
                + "a" * 64
            ),
            path=(
                product_view_path.resolve()
            ),
            file_count=1,
        )
    )

    context = (
        SimpleNamespace(
            task_id="task-1",
            audit_context=(
                SimpleNamespace(
                    audit_cycle=1,
                    requirement_revision_id=(
                        "REQREV-000001"
                    ),
                    project_snapshot_id=(
                        "SNAP-000001"
                    ),
                )
            ),
            outstanding_check_ids=(
                "CHK-000001",
            ),
            finalized_check_ids=(),
        )
    )

    profile = (
        SimpleNamespace(
            audit_cycle=1,
            project_snapshot_id=(
                snapshot_id
            ),
            working_directory=(
                workspace.resolve()
            ),
            product_view=product_view,
            safe_mode=True,
            additional_directories=(
                product_view.path,
            ),
            permission_mode="default",
            allowed_tools=(
                "Read",
                "Glob",
                "Grep",
            ),
            available_tools=(
                "Read",
                "Glob",
                "Grep",
            ),
            include_environment_capabilities=False,
        )
    )

    monkeypatch.setattr(
        service_module,
        "build_phase_b_audit_context",
        lambda **_: context,
    )

    monkeypatch.setattr(
        service_module,
        "build_phase_b_invocation_profile",
        lambda **_: profile,
    )

    def build_prompt(
        **kwargs: object,
    ) -> str:
        assert (
            kwargs[
                "product_view"
            ]
            == product_view.path
        )

        assert (
            "protocol_correction_feedback"
            in kwargs
        )

        return (
            "PHASE_B_AUTHORITATIVE_PROMPT"
        )

    monkeypatch.setattr(
        service_module,
        "build_phase_b_audit_prompt",
        build_prompt,
    )

    def cleanup(
        **kwargs: object,
    ) -> None:
        if events is not None:
            events.append(
                "cleanup"
            )

        assert (
            kwargs[
                "task_directory"
            ]
            == task_directory
        )
        assert (
            kwargs[
                "view"
            ]
            == product_view
        )

    monkeypatch.setattr(
        service_module,
        "cleanup_phase_b_product_view",
        cleanup,
    )

    return (
        repository,
        task_directory,
        product_view,
    )


def _service(
    *,
    repository: Path,
    task_directory: Path,
    structured_output: (
        dict[str, Any] | None
    ),
    success: bool = True,
    raise_error: bool = False,
    events: list[str] | None = None,
) -> tuple[
    PhaseBAuditorTurnService,
    _FakeInvocation,
]:
    fake = (
        _FakeInvocation(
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
            raise_error=raise_error,
            events=events,
        )
    )

    service = (
        PhaseBAuditorTurnService(
            invocation=cast(
                AutonomousInvocationService,
                fake,
            )
        )
    )

    return (
        service,
        fake,
    )


def test_single_turn_uses_independent_snapshot_only_invocation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    events: list[str] = []

    (
        repository,
        task_directory,
        product_view,
    ) = _install_boundary(
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        events=events,
    )

    service, fake = _service(
        repository=repository,
        task_directory=task_directory,
        structured_output=(
            _terminal_payload()
        ),
        events=events,
    )

    result = service.run(
        state=_state(
            repository
        ),
        audit_cycle=1,
        max_turns=9,
    )

    assert (
        result.candidate_turn
        .phase_complete
        is True
    )

    assert len(
        fake.calls
    ) == 1

    call = fake.calls[0]

    assert (
        call[
            "call_kind"
        ]
        == "task_audit_phase_b"
    )

    assert (
        call[
            "resume_session_id"
        ]
        is None
    )

    assert (
        call[
            "prompt"
        ]
        == "PHASE_B_AUTHORITATIVE_PROMPT"
    )

    assert (
        call[
            "max_turns"
        ]
        == 9
    )

    assert (
        call[
            "permission_mode"
        ]
        == "default"
    )

    assert (
        call[
            "allowed_tools"
        ]
        == (
            "Read",
            "Glob",
            "Grep",
        )
    )

    assert (
        call[
            "available_tools"
        ]
        == (
            "Read",
            "Glob",
            "Grep",
        )
    )

    assert (
        call[
            "safe_mode"
        ]
        is True
    )

    assert (
        call[
            "additional_directories"
        ]
        == (
            product_view.path,
        )
    )

    assert (
        repository.resolve()
        not in call[
            "additional_directories"
        ]
    )

    assert (
        call[
            "include_environment_capabilities"
        ]
        is False
    )

    assert (
        call[
            "working_directory"
        ]
        != repository.resolve()
    )

    assert (
        call[
            "node_name"
        ]
        == "task_audit_phase_b"
    )

    schema = call[
        "json_schema"
    ]

    assert isinstance(
        schema,
        dict,
    )

    assert (
        "phase_complete"
        in schema[
            "properties"
        ]
    )

    metadata = call[
        "metadata"
    ]

    assert metadata == {
        "audit_cycle": 1,
        "requirement_revision_id": (
            "REQREV-000001"
        ),
        "project_snapshot_id": (
            "SNAP-000001"
        ),
        "outstanding_check_count": 1,
        "finalized_check_count": 0,
    }

    assert events == [
        "invoke",
        "cleanup",
    ]


def test_model_failure_still_cleans_product_view(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    events: list[str] = []

    repository, task_directory, _ = (
        _install_boundary(
            monkeypatch=monkeypatch,
            tmp_path=tmp_path,
            events=events,
        )
    )

    service, _ = _service(
        repository=repository,
        task_directory=task_directory,
        structured_output=None,
        success=False,
        events=events,
    )

    with pytest.raises(
        PhaseBAuditorTurnInvocationError,
        match="process_error",
    ):
        service.run(
            state=_state(
                repository
            ),
            audit_cycle=1,
            max_turns=5,
        )

    assert events == [
        "invoke",
        "cleanup",
    ]


def test_missing_structured_output_still_cleans_product_view(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    events: list[str] = []

    repository, task_directory, _ = (
        _install_boundary(
            monkeypatch=monkeypatch,
            tmp_path=tmp_path,
            events=events,
        )
    )

    service, _ = _service(
        repository=repository,
        task_directory=task_directory,
        structured_output=None,
        events=events,
    )

    with pytest.raises(
        PhaseBAuditorTurnProtocolError,
        match="without structured_output",
    ):
        service.run(
            state=_state(
                repository
            ),
            audit_cycle=1,
            max_turns=5,
        )

    assert events == [
        "invoke",
        "cleanup",
    ]


def test_invalid_candidate_schema_still_cleans_product_view(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    events: list[str] = []

    repository, task_directory, _ = (
        _install_boundary(
            monkeypatch=monkeypatch,
            tmp_path=tmp_path,
            events=events,
        )
    )

    service, _ = _service(
        repository=repository,
        task_directory=task_directory,
        structured_output={
            "schema_version": 1,
            "phase_complete": False,
            "unexpected_controller_field": True,
        },
        events=events,
    )

    with pytest.raises(
        PhaseBAuditorTurnProtocolError,
        match="invalid candidate turn schema",
    ):
        service.run(
            state=_state(
                repository
            ),
            audit_cycle=1,
            max_turns=5,
        )

    assert events == [
        "invoke",
        "cleanup",
    ]


def test_runner_exception_still_cleans_product_view(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    events: list[str] = []

    repository, task_directory, _ = (
        _install_boundary(
            monkeypatch=monkeypatch,
            tmp_path=tmp_path,
            events=events,
        )
    )

    service, _ = _service(
        repository=repository,
        task_directory=task_directory,
        structured_output=None,
        raise_error=True,
        events=events,
    )

    with pytest.raises(
        RuntimeError,
        match="runner exploded",
    ):
        service.run(
            state=_state(
                repository
            ),
            audit_cycle=1,
            max_turns=5,
        )

    assert events == [
        "invoke",
        "cleanup",
    ]


def test_snapshot_identity_mismatch_fails_before_model_and_cleans_view(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    events: list[str] = []

    repository, task_directory, _ = (
        _install_boundary(
            monkeypatch=monkeypatch,
            tmp_path=tmp_path,
            snapshot_id=(
                "SNAP-000002"
            ),
            events=events,
        )
    )

    service, fake = _service(
        repository=repository,
        task_directory=task_directory,
        structured_output=(
            _terminal_payload()
        ),
        events=events,
    )

    with pytest.raises(
        PhaseBAuditorTurnBindingError,
        match="does not match",
    ):
        service.run(
            state=_state(
                repository
            ),
            audit_cycle=1,
            max_turns=5,
        )

    assert fake.calls == []

    assert events == [
        "cleanup",
    ]


def test_protocol_correction_can_resume_rejected_session(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repository, task_directory, _ = _install_boundary(
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
    )
    service, fake = _service(
        repository=repository,
        task_directory=task_directory,
        structured_output=_terminal_payload(),
    )
    service.run(
        state=_state(repository),
        audit_cycle=1,
        max_turns=4,
        protocol_correction_feedback=(
            "empty_nonterminal_turn"
        ),
        resume_session_id="rejected-session",
    )
    assert fake.calls[0][
        "resume_session_id"
    ] == "rejected-session"
