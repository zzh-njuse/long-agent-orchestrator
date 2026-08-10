"""Independent Phase B Auditor prompt contract tests."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from long_agent_orchestrator.phase_b_audit_context import (
    PhaseBAuditContext,
)
from long_agent_orchestrator.phase_b_audit_prompt import (
    build_phase_b_audit_prompt,
)


class _Dumpable:
    def __init__(
        self,
        payload: dict[
            str,
            object,
        ],
        **attributes: object,
    ) -> None:
        self.payload = payload

        for (
            name,
            value,
        ) in attributes.items():
            setattr(
                self,
                name,
                value,
            )

    def model_dump(
        self,
        *,
        mode: str,
        exclude: set[str] | None = None,
    ) -> dict[
        str,
        object,
    ]:
        assert mode == "json"

        result = dict(
            self.payload
        )

        if exclude:
            for key in exclude:
                result.pop(
                    key,
                    None,
                )

        return result


def _context() -> PhaseBAuditContext:
    check = _Dumpable(
        {
            "check_id": "CHK-000001",
            "covers": [
                "REQ",
            ],
            "applies_preconditions": [],
            "verification_constraints": [],
            "role": "challenge",
            "preferred_method": (
                "runtime_interaction"
            ),
            "intent": (
                "Verify observable behavior."
            ),
        },
        check_id="CHK-000001",
    )

    requirement_plan = (
        SimpleNamespace(
            checks=(
                check,
            )
        )
    )

    audit_plan = _Dumpable(
        {
            "schema_version": 1,
            "task_id": "task-1",
            "audit_cycle": 1,
            "requirement_revision_id": (
                "REQREV-000001"
            ),
            "project_snapshot_id": (
                "SNAP-000001"
            ),
            "requirements": {
                "REQ-001": {
                    "checks": [
                        check.payload,
                    ]
                }
            },
        },
        requirements={
            "REQ-001": (
                requirement_plan
            )
        },
    )

    evidence = _Dumpable(
        {
            "schema_version": 1,
            "evidence_id": (
                "EVID-000001"
            ),
            "audit_cycle": 1,
            "requirement_id": (
                "REQ-001"
            ),
            "requirement_revision_id": (
                "REQREV-000001"
            ),
            "project_snapshot_id": (
                "SNAP-000001"
            ),
            "source_execution_id": (
                "EXEC-000001"
            ),
            "producer": "task_auditor",
            "type": (
                "runtime_interaction"
            ),
            "result": "supports",
            "created_at": (
                "2026-08-04T10:01:00+00:00"
            ),
            "summary": (
                "Observed runtime output."
            ),
            "details": {},
            "artifacts": [],
        }
    )

    execution = SimpleNamespace(
        execution_id="EXEC-000001",
        requirement_id="REQ-001",
        check_id="CHK-000001",
        requested_method=(
            "runtime_interaction"
        ),
        candidate_request=(
            "Exercise the observable behavior."
        ),
        requested_argv=(
            "python3",
            "-m",
            "example",
        ),
        actual_argv=(
            "/usr/bin/python3",
            "-m",
            "example",
        ),
        executable_path=(
            "/usr/bin/python3"
        ),
        status="completed",
        exit_code=0,
        stdout=(
            "RAW_EXEC_STDOUT_MARKER"
        ),
        stderr="",
        started_at=(
            "2026-08-04T10:00:00+00:00"
        ),
        completed_at=(
            "2026-08-04T10:01:00+00:00"
        ),
        duration_seconds=60.0,
    )

    return cast(
        PhaseBAuditContext,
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
            frozen_requirements=(
                SimpleNamespace(
                    source_path=(
                        "requirements.md"
                    ),
                    source_role=(
                        "requirement_contract"
                    ),
                    markdown=(
                        "REQUIREMENT_MARKER: "
                        "observable product behavior"
                    ),
                ),
            ),
            project_snapshot=(
                SimpleNamespace(
                    project_snapshot_id=(
                        "SNAP-000001"
                    ),
                    head_commit=(
                        "a" * 40
                    ),
                    fingerprint=(
                        "sha256:"
                        + "b" * 64
                    ),
                    files=(
                        object(),
                    ),
                )
            ),
            audit_plan=audit_plan,
            added_checks=(),
            evidence=(
                evidence,
            ),
            check_results=(),
            executions=(
                execution,
            ),
            finalized_check_ids=(),
            outstanding_check_ids=(
                "CHK-000001",
            ),
        ),
    )


def test_prompt_contains_authoritative_inputs_and_raw_exec_facts(
    tmp_path: Path,
) -> None:
    repository = (
        tmp_path / "repository"
    )
    repository.mkdir()

    prompt = build_phase_b_audit_prompt(
        context=_context(),
        product_view=repository,
    )

    assert (
        "REQUIREMENT_MARKER"
        in prompt
    )

    assert (
        "CHK-000001"
        in prompt
    )

    assert (
        "EVID-000001"
        in prompt
    )

    assert (
        "EXEC-000001"
        in prompt
    )

    assert (
        "RAW_EXEC_STDOUT_MARKER"
        in prompt
    )

    assert (
        str(
            repository.resolve()
        )
        in prompt
    )

    assert (
        "verified snapshot-only product view"
        in prompt
    )

    assert (
        "The product repository is exposed"
        not in prompt
    )


def test_prompt_preserves_semantic_separation(
    tmp_path: Path,
) -> None:
    repository = (
        tmp_path / "repository"
    )
    repository.mkdir()

    prompt = build_phase_b_audit_prompt(
        context=_context(),
        product_view=repository,
    )

    assert (
        "zero exit code"
        in prompt
    )

    assert (
        "does not automatically prove"
        in prompt
    )
    assert (
        "do not combine Evidence from different EXEC identities"
        in prompt
    )
    assert (
        "propose separate Phase B-added Checks"
        in prompt
    )
    assert (
        "superseded or redundant"
        in prompt
    )


    assert (
        "phase_complete=true"
        in prompt
    )

    assert (
        "TASK_COMPLETE"
        in prompt
    )


def test_prompt_explicitly_excludes_development_authority(
    tmp_path: Path,
) -> None:
    repository = (
        tmp_path / "repository"
    )
    repository.mkdir()

    prompt = build_phase_b_audit_prompt(
        context=_context(),
        product_view=repository,
    )

    for artifact in (
        "TASK.md",
        "PLAN.json",
        "HANDOFF.md",
        "STAGE_RESULT.json",
        "DECISIONS.md",
        ".agent",
    ):
        assert artifact in prompt

    # The prompt must describe the mechanical boundary, not merely ask the
    # Auditor to ignore control artifacts.
    assert (
        "mechanically removed Development "
        "and Controller control-plane artifacts"
        in prompt
    )

    assert (
        "sole semantic authority"
        in prompt
    )


def test_prompt_does_not_render_full_snapshot_file_manifest(
    tmp_path: Path,
) -> None:
    repository = (
        tmp_path / "repository"
    )
    repository.mkdir()

    prompt = build_phase_b_audit_prompt(
        context=_context(),
        product_view=repository,
    )

    assert (
        '"file_count": 1'
        in prompt
    )


def test_prompt_renders_protocol_correction_feedback(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    feedback = (
        "- type: premature_phase_complete; "
        "check_id: CHK-000001"
    )

    prompt = build_phase_b_audit_prompt(
        context=_context(),
        product_view=repository,
        protocol_correction_feedback=feedback,
    )

    assert (
        "## Controller protocol correction"
        in prompt
    )
    assert feedback in prompt
    assert (
        "rejected before Phase B persistence"
        in prompt
    )


def test_prompt_rejects_blank_protocol_correction_feedback(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    with pytest.raises(
        ValueError,
        match="protocol_correction_feedback",
    ):
        build_phase_b_audit_prompt(
            context=_context(),
            product_view=repository,
            protocol_correction_feedback="   ",
        )
