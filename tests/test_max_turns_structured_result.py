"""max_turns 与结构化阶段结果的交互测试。"""

from pathlib import Path

from long_agent_orchestrator.cli import _resolve_stage_result_after_run
from long_agent_orchestrator.stage_result import (
    StageResultDocument,
    VerificationResult,
    save_stage_result,
    take_stage_result_snapshot,
)


def _task_complete_document(stage_number: int) -> StageResultDocument:
    return StageResultDocument(
        schema_version=1,
        stage_number=stage_number,
        outcome="task_complete",
        summary="Task finished before the turn limit was reported.",
        verification=VerificationResult(
            passed=True,
            commands=["python3 -m unittest -v"],
        ),
        human_request=None,
    )


def test_max_turns_accepts_result_written_by_same_call(
    tmp_path: Path,
) -> None:
    snapshot = take_stage_result_snapshot(tmp_path)
    save_stage_result(tmp_path, _task_complete_document(1))

    result, document, last_error, effective_failure = (
        _resolve_stage_result_after_run(
            repository_path=tmp_path,
            expected_stage_number=1,
            snapshot=snapshot,
            outcome_success=False,
            failure_kind="max_turns",
            error_text="Reached max turns",
        )
    )

    assert result.is_task_complete
    assert document is not None
    assert document.outcome == "task_complete"
    assert last_error is None
    assert effective_failure is None


def test_max_turns_with_stale_result_still_requires_recovery(
    tmp_path: Path,
) -> None:
    save_stage_result(tmp_path, _task_complete_document(1))
    snapshot = take_stage_result_snapshot(tmp_path)

    result, document, last_error, effective_failure = (
        _resolve_stage_result_after_run(
            repository_path=tmp_path,
            expected_stage_number=1,
            snapshot=snapshot,
            outcome_success=False,
            failure_kind="max_turns",
            error_text="Reached max turns",
        )
    )

    assert result.is_no_marker
    assert document is None
    assert last_error is None
    assert effective_failure == "max_turns"
