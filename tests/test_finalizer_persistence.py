from pathlib import Path

import pytest

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanStage,
)
from long_agent_orchestrator.autonomous_state import AutonomousState
from long_agent_orchestrator.finalizer_persistence import (
    FinalizerPersistenceError,
    persist_recovery_finalizer_artifacts,
)
from long_agent_orchestrator.finalizer_rendering import (
    FinalizerRenderingError,
)
from long_agent_orchestrator.finalizer_result import (
    FinalizerResultDocument,
    validate_finalizer_result_document,
)
from long_agent_orchestrator.handoff_docs import (
    handoff_md_path,
    take_dev_docs_snapshot,
    validate_handoff,
)
from long_agent_orchestrator.stage_result import (
    load_stage_result,
    stage_result_path,
)
from long_agent_orchestrator.verification import (
    VerificationCommandResult,
    VerificationRunResult,
)


def _state(repository_path: Path) -> AutonomousState:
    return AutonomousState(
        task_id="task-001",
        repository_path=str(repository_path),
        task_description="Test controlled finalizer persistence",
        base_commit="abc123",
        plan_required=True,
        plan_revision=1,
        plan_stage_count=17,
        completed_plan_stages=15,
        current_plan_stage_id="stage-016",
        current_plan_stage_title="E2E tests with Playwright",
        stage_count=15,
    )


def _plan_stage() -> AutonomousPlanStage:
    return AutonomousPlanStage(
        stage_id="stage-016",
        title="E2E tests with Playwright",
        objective="Add stable browser workflow coverage.",
        dependencies=["stage-015"],
        acceptance_criteria=[
            "The main browser workflow passes."
        ],
        verification_commands=[
            "npx playwright test"
        ],
        status="in_progress",
        attempts=3,
        max_attempts=4,
    )


def _verification(
    *,
    stage_id: str = "stage-016",
) -> VerificationRunResult:
    return VerificationRunResult(
        schema_version=1,
        stage_id=stage_id,
        repository_path="/tmp/repository",
        started_at="2026-07-31T08:00:00+00:00",
        completed_at="2026-07-31T08:05:00+00:00",
        status="timeout",
        passed=False,
        commands=(
            VerificationCommandResult(
                command="npx playwright test",
                executed_command="npx playwright test",
                status="timeout",
                exit_code=124,
                stdout="",
                stderr="waiting for #loot-ui-root",
                duration_seconds=300.0,
            ),
        ),
    )


def _finalizer_result() -> FinalizerResultDocument:
    return validate_finalizer_result_document(
        {
            "schema_version": 1,
            "summary": (
                "The browser tests exist, but external verification "
                "timed out."
            ),
            "sections": [
                {
                    "target": "completed_work",
                    "title": None,
                    "markdown": (
                        "- Added Playwright configuration.\\n"
                        "- Added four browser tests."
                    ),
                },
                {
                    "target": "architecture",
                    "title": None,
                    "markdown": (
                        "`e2e/player-workflow.spec.ts` "
                        "covers the workflow."
                    ),
                },
                {
                    "target": "known_issues",
                    "title": None,
                    "markdown": (
                        "The loot UI does not appear after pressing F."
                    ),
                },
                {
                    "target": "next_actions",
                    "title": None,
                    "markdown": (
                        "Return to development and inspect "
                        "keyboard handling."
                    ),
                },
            ],
            "current_stage_acceptance_incomplete": True,
            "acceptance_gap_reason": (
                "External browser verification did not pass."
            ),
            "human_request": None,
        }
    )


def _create_control_documents(
    repository_path: Path,
) -> dict[str, bytes]:
    agent_directory = repository_path / "docs" / "agent"
    agent_directory.mkdir(
        parents=True,
        exist_ok=True,
    )

    contents = {
        "TASK.md": b"# Task\nDo not change this task.\n",
        "PLAN.json": (
            b'{"schema_version":1,"task_id":"task-001",'
            b'"objective":"test","revision":1,"stages":[]}\n'
        ),
        "DECISIONS.md": (
            b"# Decisions\nExisting decisions are append-only.\n"
        ),
    }

    for filename, content in contents.items():
        (agent_directory / filename).write_bytes(content)

    return contents


def _assert_control_documents_unchanged(
    repository_path: Path,
    expected: dict[str, bytes],
) -> None:
    agent_directory = repository_path / "docs" / "agent"

    for filename, content in expected.items():
        assert (agent_directory / filename).read_bytes() == content


def test_persistence_writes_only_handoff_and_stage_result(
    tmp_path: Path,
) -> None:
    repository_path = tmp_path / "repository"
    protected = _create_control_documents(repository_path)

    handoff_md_path(repository_path).write_text(
        "# Handoff\nOld handoff.\n",
        encoding="utf-8",
    )
    stage_result_path(repository_path).write_text(
        '{"old":true}\n',
        encoding="utf-8",
    )

    snapshot = take_dev_docs_snapshot(repository_path)

    before = {
        path.relative_to(repository_path): path.read_bytes()
        for path in repository_path.rglob("*")
        if path.is_file()
    }

    persisted = persist_recovery_finalizer_artifacts(
        repository_path=repository_path,
        state=_state(repository_path),
        plan_stage=_plan_stage(),
        verification=_verification(),
        finalizer_result=_finalizer_result(),
        stage_number=16,
        all_plan_stages_completed=False,
        updated_at="2026-07-31T08:06:00+00:00",
    )

    after = {
        path.relative_to(repository_path): path.read_bytes()
        for path in repository_path.rglob("*")
        if path.is_file()
    }

    changed = {
        path
        for path in before | after
        if before.get(path) != after.get(path)
    }

    assert changed == {
        Path("docs/agent/HANDOFF.md"),
        Path("docs/agent/STAGE_RESULT.json"),
    }
    assert persisted.handoff_path == handoff_md_path(
        repository_path
    )
    assert persisted.stage_result_path == stage_result_path(
        repository_path
    )

    loaded = load_stage_result(
        repository_path,
        expected_stage_number=16,
    )
    assert loaded.outcome == "stage_complete"
    assert loaded.verification.passed is False

    validation = validate_handoff(
        repository_path,
        snapshot,
        stage_completed=True,
    )
    assert validation.passed is True

    _assert_control_documents_unchanged(
        repository_path,
        protected,
    )


def test_stage_result_failure_rolls_back_existing_handoff(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository_path = tmp_path / "repository"
    protected = _create_control_documents(repository_path)

    original_handoff = b"# Handoff\nOriginal bytes.\n"
    original_stage_result = b'{"old":true}\n'

    handoff_md_path(repository_path).write_bytes(
        original_handoff
    )
    stage_result_path(repository_path).write_bytes(
        original_stage_result
    )

    def fail_stage_result(*args: object, **kwargs: object) -> None:
        raise OSError("simulated stage result failure")

    monkeypatch.setattr(
        "long_agent_orchestrator.finalizer_persistence."
        "save_stage_result",
        fail_stage_result,
    )

    with pytest.raises(
        FinalizerPersistenceError,
        match=(
            "STAGE_RESULT persistence failed; "
            "HANDOFF was rolled back"
        ),
    ):
        persist_recovery_finalizer_artifacts(
            repository_path=repository_path,
            state=_state(repository_path),
            plan_stage=_plan_stage(),
            verification=_verification(),
            finalizer_result=_finalizer_result(),
            stage_number=16,
            all_plan_stages_completed=False,
            updated_at="2026-07-31T08:06:00+00:00",
        )

    assert handoff_md_path(
        repository_path
    ).read_bytes() == original_handoff
    assert stage_result_path(
        repository_path
    ).read_bytes() == original_stage_result

    _assert_control_documents_unchanged(
        repository_path,
        protected,
    )


def test_stage_result_failure_removes_new_handoff(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository_path = tmp_path / "repository"
    _create_control_documents(repository_path)

    def fail_stage_result(*args: object, **kwargs: object) -> None:
        raise OSError("simulated stage result failure")

    monkeypatch.setattr(
        "long_agent_orchestrator.finalizer_persistence."
        "save_stage_result",
        fail_stage_result,
    )

    with pytest.raises(FinalizerPersistenceError):
        persist_recovery_finalizer_artifacts(
            repository_path=repository_path,
            state=_state(repository_path),
            plan_stage=_plan_stage(),
            verification=_verification(),
            finalizer_result=_finalizer_result(),
            stage_number=16,
            all_plan_stages_completed=False,
            updated_at="2026-07-31T08:06:00+00:00",
        )

    assert handoff_md_path(repository_path).exists() is False
    assert stage_result_path(repository_path).exists() is False


def test_binding_failure_writes_nothing(
    tmp_path: Path,
) -> None:
    repository_path = tmp_path / "repository"
    protected = _create_control_documents(repository_path)

    with pytest.raises(
        FinalizerRenderingError,
        match="expected stage-016, got stage-001",
    ):
        persist_recovery_finalizer_artifacts(
            repository_path=repository_path,
            state=_state(repository_path),
            plan_stage=_plan_stage(),
            verification=_verification(
                stage_id="stage-001"
            ),
            finalizer_result=_finalizer_result(),
            stage_number=16,
            all_plan_stages_completed=False,
            updated_at="2026-07-31T08:06:00+00:00",
        )

    assert handoff_md_path(repository_path).exists() is False
    assert stage_result_path(repository_path).exists() is False

    _assert_control_documents_unchanged(
        repository_path,
        protected,
    )


def test_success_leaves_no_temporary_artifact_files(
    tmp_path: Path,
) -> None:
    repository_path = tmp_path / "repository"
    _create_control_documents(repository_path)

    persist_recovery_finalizer_artifacts(
        repository_path=repository_path,
        state=_state(repository_path),
        plan_stage=_plan_stage(),
        verification=_verification(),
        finalizer_result=_finalizer_result(),
        stage_number=16,
        all_plan_stages_completed=False,
        updated_at="2026-07-31T08:06:00+00:00",
    )

    temporary_files = [
        path
        for path in (
            repository_path / "docs" / "agent"
        ).iterdir()
        if path.name.endswith(".tmp")
    ]

    assert temporary_files == []
