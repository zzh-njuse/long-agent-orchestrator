"""Controlled persistence of structured recovery-finalizer artifacts.

Only ``HANDOFF.md`` and ``STAGE_RESULT.json`` are written. HANDOFF is replaced
first and STAGE_RESULT is written last as the authoritative completion marker.
If STAGE_RESULT persistence fails, HANDOFF is restored to its original bytes.
"""

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from long_agent_orchestrator.autonomous_plan import AutonomousPlanStage
from long_agent_orchestrator.autonomous_state import AutonomousState
from long_agent_orchestrator.finalizer_rendering import (
    build_recovery_stage_result,
    render_recovery_handoff,
)
from long_agent_orchestrator.finalizer_result import (
    FinalizerResultDocument,
)
from long_agent_orchestrator.handoff_docs import handoff_md_path
from long_agent_orchestrator.stage_result import (
    StageResultDocument,
    save_stage_result,
    stage_result_path,
)
from long_agent_orchestrator.verification import VerificationRunResult


class FinalizerPersistenceError(RuntimeError):
    """Structured finalizer artifacts could not be persisted safely."""


@dataclass(frozen=True)
class PersistedFinalizerArtifacts:
    """Paths and authoritative document produced by one persistence call."""

    handoff_path: Path
    stage_result_path: Path
    stage_result: StageResultDocument


@dataclass(frozen=True)
class _FileSnapshot:
    existed: bool
    content: bytes | None


def _take_file_snapshot(path: Path) -> _FileSnapshot:
    if not path.exists():
        return _FileSnapshot(
            existed=False,
            content=None,
        )

    if not path.is_file():
        raise FinalizerPersistenceError(
            f"artifact path is not a regular file: {path}"
        )

    return _FileSnapshot(
        existed=True,
        content=path.read_bytes(),
    )


def _write_bytes_atomically(
    path: Path,
    content: bytes,
) -> None:
    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    descriptor, temporary_name = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    temporary_path = Path(temporary_name)

    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())

        os.replace(temporary_path, path)
    except BaseException:
        try:
            temporary_path.unlink()
        except FileNotFoundError:
            pass
        raise


def _restore_file(
    path: Path,
    snapshot: _FileSnapshot,
) -> None:
    if snapshot.existed:
        if snapshot.content is None:
            raise FinalizerPersistenceError(
                f"missing rollback bytes for {path}"
            )

        _write_bytes_atomically(
            path,
            snapshot.content,
        )
        return

    try:
        path.unlink()
    except FileNotFoundError:
        pass


def persist_recovery_finalizer_artifacts(
    *,
    repository_path: Path,
    state: AutonomousState,
    plan_stage: AutonomousPlanStage,
    verification: VerificationRunResult,
    finalizer_result: FinalizerResultDocument,
    stage_number: int,
    all_plan_stages_completed: bool,
    updated_at: str,
) -> PersistedFinalizerArtifacts:
    """Render and persist the two finalizer-owned output artifacts.

    Rendering and stage-binding validation complete before either file is
    touched. TASK.md, PLAN.json, DECISIONS.md, source code, tests, and Git
    metadata are outside this function's write set.
    """

    handoff_content = render_recovery_handoff(
        state=state,
        plan_stage=plan_stage,
        verification=verification,
        finalizer_result=finalizer_result,
        updated_at=updated_at,
    )
    stage_document = build_recovery_stage_result(
        stage_number=stage_number,
        plan_stage=plan_stage,
        verification=verification,
        finalizer_result=finalizer_result,
        all_plan_stages_completed=all_plan_stages_completed,
    )

    handoff_path = handoff_md_path(repository_path)
    result_path = stage_result_path(repository_path)
    handoff_snapshot = _take_file_snapshot(handoff_path)

    _write_bytes_atomically(
        handoff_path,
        handoff_content.encode("utf-8"),
    )

    try:
        save_stage_result(
            repository_path,
            stage_document,
        )
    except BaseException as exc:
        try:
            _restore_file(
                handoff_path,
                handoff_snapshot,
            )
        except BaseException as rollback_exc:
            raise FinalizerPersistenceError(
                "STAGE_RESULT persistence failed and HANDOFF rollback "
                f"also failed: {rollback_exc}"
            ) from exc

        raise FinalizerPersistenceError(
            "STAGE_RESULT persistence failed; HANDOFF was rolled back"
        ) from exc

    return PersistedFinalizerArtifacts(
        handoff_path=handoff_path,
        stage_result_path=result_path,
        stage_result=stage_document,
    )
