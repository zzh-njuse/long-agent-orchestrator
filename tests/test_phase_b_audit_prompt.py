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
        parsed_requirements=(),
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
        "Evidence from different EXEC identities can never "
        "support one execution-bound Result"
        in prompt
    )
    assert (
        "the Controller accounts that EXEC's committed "
        "Evidence identities itself"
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


def test_prompt_excludes_verbose_finalized_history(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    namespace = cast(
        SimpleNamespace,
        _context(),
    )

    historical_evidence = tuple(
        _Dumpable(
            {
                "schema_version": 1,
                "evidence_id": f"EVID-HIST-{index:06d}",
                "requirement_id": "REQ-001",
                "requirement_revision_id": "REQREV-000001",
                "project_snapshot_id": "SNAP-000001",
                "source_execution_id": f"EXEC-HIST-{index:06d}",
                "summary": (
                    "HISTORICAL_EVIDENCE_SENTINEL_"
                    + ("x" * 10000)
                ),
            }
        )
        for index in range(50)
    )

    historical_results = tuple(
        _Dumpable(
            {
                "schema_version": 1,
                "requirement_id": "REQ-001",
                "disposition": "executed",
                "outcome": "supports",
                "evidence_ids": (
                    f"EVID-HIST-{index:06d}",
                ),
                "execution_id": (
                    f"EXEC-HIST-{index:06d}"
                ),
                "disposition_reason": (
                    "HISTORICAL_RESULT_SENTINEL_"
                    + ("y" * 10000)
                ),
            }
        )
        for index in range(50)
    )

    historical_executions = tuple(
        SimpleNamespace(
            check_id=f"CHK-HIST-{index:06d}",
            stdout=(
                "HISTORICAL_EXEC_STDOUT_SENTINEL_"
                + ("z" * 30000)
            ),
        )
        for index in range(50)
    )

    namespace.evidence = (
        tuple(namespace.evidence)
        + historical_evidence
    )
    namespace.check_results = (
        tuple(namespace.check_results)
        + historical_results
    )
    namespace.executions = (
        tuple(namespace.executions)
        + historical_executions
    )
    namespace.finalized_check_ids = tuple(
        f"CHK-HIST-{index:06d}"
        for index in range(50)
    )
    namespace.outstanding_check_ids = (
        "CHK-000001",
    )

    prompt = build_phase_b_audit_prompt(
        context=cast(
            PhaseBAuditContext,
            namespace,
        ),
        product_view=repository,
    )

    assert "CHK-000001" in prompt
    assert "RAW_EXEC_STDOUT_MARKER" in prompt

    assert (
        "HISTORICAL_EVIDENCE_SENTINEL_"
        not in prompt
    )
    assert (
        "HISTORICAL_RESULT_SENTINEL_"
        not in prompt
    )
    assert (
        "HISTORICAL_EXEC_STDOUT_SENTINEL_"
        not in prompt
    )

    assert len(prompt) < 150_000


def test_prompt_exposes_evidence_execution_check_binding(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    prompt = build_phase_b_audit_prompt(
        context=_context(),
        product_view=repository,
    )

    assert (
        "## Controller-derived Evidence binding index"
        in prompt
    )
    assert '"evidence_id": "EVID-000001"' in prompt
    assert (
        '"source_execution_id": "EXEC-000001"'
        in prompt
    )
    assert (
        '"execution_check_id": "CHK-000001"'
        in prompt
    )
    assert (
        '"phase_complete": "must_be_false_this_turn"'
        in prompt
    )


def test_prompt_allows_terminal_only_after_no_outstanding_checks(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    namespace = cast(
        SimpleNamespace,
        _context(),
    )
    namespace.outstanding_check_ids = ()

    prompt = build_phase_b_audit_prompt(
        context=cast(
            PhaseBAuditContext,
            namespace,
        ),
        product_view=repository,
    )

    assert (
        '"phase_complete": "may_be_true_only_if_action_free"'
        in prompt
    )


def test_prompt_exposes_authoritative_added_check_clause_refs(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    requirement = SimpleNamespace(
        requirement_id="REQ-001",
        clause_refs=(
            "REQ",
            "ACC-1",
            "FAIL-1",
            "PRE-1",
            "VC-1",
        ),
    )

    namespace = cast(
        SimpleNamespace,
        _context(),
    )
    namespace.parsed_requirements = (
        requirement,
    )
    context = cast(
        PhaseBAuditContext,
        namespace,
    )

    prompt = build_phase_b_audit_prompt(
        context=cast(
            PhaseBAuditContext,
            context,
        ),
        product_view=repository,
    )

    assert (
        "## Controller-derived Phase B added-Check clause contract"
        in prompt
    )
    assert '"requirement_id": "REQ-001"' in prompt
    assert '"REQ"' in prompt
    assert '"ACC-1"' in prompt
    assert '"FAIL-1"' in prompt
    assert '"PRE-1"' in prompt
    assert '"VC-1"' in prompt


def test_compact_finalized_result_preserves_nonexecuted_semantics(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    result = _Dumpable(
        {
            "check_id": "CHK-000099",
            "requirement_id": "REQ-UI-003",
            "origin": "phase_a_planned",
            "disposition": "not_applicable",
            "outcome": None,
            "related_check_ids": [],
            "disposition_reason": (
                "Browser verification unavailable because EAI_AGAIN; "
                "not a product defect."
            ),
            "check_spec": {
                "covers": ["REQ"],
                "role": "challenge",
                "preferred_method": "test_execution",
                "intent": (
                    "Verify the search magnifier behavior."
                ),
            },
        }
    )

    namespace = cast(
        SimpleNamespace,
        _context(),
    )
    namespace.check_results = (result,)
    namespace.finalized_check_ids = (
        "CHK-000099",
    )
    context = cast(
        PhaseBAuditContext,
        namespace,
    )

    prompt = build_phase_b_audit_prompt(
        context=context,
        product_view=repository,
    )

    assert "EAI_AGAIN" in prompt
    assert "not a product defect" in prompt
    assert "Verify the search magnifier behavior." in prompt
    assert '"preferred_method": "test_execution"' in prompt


def test_phase_b_prompt_requires_direct_structured_output_root(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    prompt = build_phase_b_audit_prompt(
        context=_context(),
        product_view=repository,
    )

    assert (
        "pass the Phase B candidate object "
        "directly as the tool-input root"
        in prompt
    )
    # The interaction rules no longer list schema_version as a model-authored
    # root field; authoritative context JSON may still embed its own
    # schema_version values elsewhere in the prompt.
    assert (
        "schema_version, "
        "add_check_proposals"
        not in prompt
    )
    assert (
        "add_check_proposals, observations, "
        "execution_requests, check_result_proposals, "
        "and phase_complete must "
        "be root-level fields"
        in prompt
    )
    assert (
        "Never wrap the candidate inside value"
        in prompt
    )
    assert (
        "input, output, result, data, payload"
        in prompt
    )


def test_phase_b_prompt_declares_controlled_execution_workspace(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    prompt = build_phase_b_audit_prompt(
        context=_context(),
        product_view=repository,
    )

    assert "working directory is /workspace" in prompt
    assert (
        "use workspace-relative paths or /workspace paths"
        in prompt
    )
    assert "never use the read-only inspection-view path" in prompt
    assert "npm run build without --prefix" in prompt


def test_phase_b_prompt_splits_incompatible_verification_provenance(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    prompt = build_phase_b_audit_prompt(
        context=_context(),
        product_view=repository,
    )

    assert (
        "A frozen Phase A Check can be too coarse "
        "for one legal Check Result."
        in prompt
    )
    assert (
        "a mixture of static-inspection and "
        "controlled-execution Evidence"
        in prompt
    )
    assert (
        "separate Phase B-added Checks, one per "
        "atomic verification action"
        in prompt
    )
    assert (
        "do not weaken, bypass, or work around "
        "the Evidence binding contract"
        in prompt
    )
    assert (
        "static-inspection Evidence "
        "cannot be mixed into it"
        in prompt
    )
    assert (
        "Never echo a concrete "
        "EVID identity inside an "
        "execution-bound Result"
        in prompt
    )
    assert (
        "finalize the coarse original Check as "
        "superseded or redundant"
        in prompt
    )


def test_phase_b_prompt_requires_exact_execution_request_check_binding(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repository"
    repository.mkdir()

    prompt = build_phase_b_audit_prompt(
        context=_context(),
        product_view=repository,
    )

    assert (
        "Every execution_request.check_id is a "
        "permanent provenance binding"
        in prompt
    )
    assert (
        "request and argv must faithfully verify "
        "that exact Check"
        in prompt
    )
    assert (
        "only for that same authoritative Check"
        in prompt
    )
    assert (
        "separate execution requests for the exact "
        "Checks"
        in prompt
    )
    assert (
        "even when their argv are identical or "
        "overlapping"
        in prompt
    )
    assert (
        "Never bind an execution to one Check"
        in prompt
    )
    assert (
        "reuse that EXEC for a sibling or otherwise "
        "different Check"
        in prompt
    )
