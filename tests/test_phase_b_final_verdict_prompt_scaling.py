from types import SimpleNamespace
from typing import cast

from long_agent_orchestrator.phase_b_audit_context import (
    PhaseBAuditContext,
)
from long_agent_orchestrator.phase_b_final_verdict_prompt import (
    build_phase_b_final_verdict_prompt,
)


class _Dumpable:
    def __init__(
        self,
        payload: object,
    ) -> None:
        self.payload = payload

    def model_dump(
        self,
        *,
        mode: str,
    ) -> object:
        assert mode == "json"
        return self.payload


class _Snapshot:
    schema_version = 1
    project_snapshot_id = "SNAP-000001"
    created_at = "2026-08-11T00:00:00+00:00"
    head_commit = "a" * 40
    fingerprint = "sha256:" + ("b" * 64)

    def __init__(
        self,
        file_count: int,
    ) -> None:
        self.files = [
            object()
            for _ in range(file_count)
        ]

    def model_dump(
        self,
        *,
        mode: str,
    ) -> object:
        assert mode == "json"

        return {
            "schema_version": self.schema_version,
            "project_snapshot_id": self.project_snapshot_id,
            "created_at": self.created_at,
            "head_commit": self.head_commit,
            "fingerprint": self.fingerprint,
            "files": [
                {
                    "path": f"sentinel/path/{index:06d}.txt",
                    "kind": "file",
                    "size": 1,
                    "fingerprint": (
                        "sha256:"
                        + f"{index:064x}"[-64:]
                    ),
                }
                for index in range(len(self.files))
            ],
        }


def _context(
    file_count: int,
    *,
    executions: tuple[
        _Dumpable,
        ...
    ] = (),
) -> PhaseBAuditContext:
    return cast(
        PhaseBAuditContext,
        SimpleNamespace(
            task_id="scaling-test",
            audit_context=SimpleNamespace(
                audit_cycle=1,
                requirement_revision_id=(
                    "REQREV-000001"
                ),
                project_snapshot_id=(
                    "SNAP-000001"
                ),
            ),
            frozen_requirements=(),
            project_snapshot=_Snapshot(
                file_count
            ),
            audit_plan=_Dumpable({}),
            added_checks=(),
            evidence=(),
            check_results=(),
            executions=executions,
        ),
    )


def test_final_verdict_snapshot_projection_is_constant_size() -> None:
    small = build_phase_b_final_verdict_prompt(
        context=_context(1),
        requirements={},
    )

    large = build_phase_b_final_verdict_prompt(
        context=_context(5000),
        requirements={},
    )

    assert (
        '"project_snapshot_id": "SNAP-000001"'
        in large
    )
    assert '"file_count": 5000' in large
    assert "sentinel/path/" not in large
    assert '"files":' not in large

    assert len(large) - len(small) < 32


def test_final_verdict_execution_projection_omits_raw_output() -> None:
    execution_facts = {
        "execution_id": "EXEC-000001",
        "requirement_id": "REQ-001",
        "check_id": "CHK-000001",
        "requested_method": "command",
        "candidate_request": "uv run pytest -q",
        "actual_argv": ["uv", "run", "pytest", "-q"],
        "status": "executed",
        "exit_code": 0,
        "duration_seconds": 1.25,
    }
    small = build_phase_b_final_verdict_prompt(
        context=_context(
            1,
            executions=(_Dumpable(execution_facts),),
        ),
        requirements={},
    )
    stdout_sentinel = "STDOUT-SENTINEL-" + ("x" * 500_000)
    stderr_sentinel = "STDERR-SENTINEL-" + ("y" * 500_000)
    large = build_phase_b_final_verdict_prompt(
        context=_context(
            1,
            executions=(
                _Dumpable(
                    {
                        **execution_facts,
                        "stdout": stdout_sentinel,
                        "stderr": stderr_sentinel,
                    }
                ),
            ),
        ),
        requirements={},
    )
    assert "STDOUT-SENTINEL-" not in large
    assert "STDERR-SENTINEL-" not in large
    assert '"execution_id": "EXEC-000001"' in large
    assert '"check_id": "CHK-000001"' in large
    assert '"exit_code": 0' in large
    assert len(large) == len(small)