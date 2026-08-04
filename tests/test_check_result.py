"""Controller-owned Check Result runtime tests."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import long_agent_orchestrator.check_result as check_result_module
from long_agent_orchestrator.audit_plan import (
    CandidateCheckSpec,
    create_audit_plan,
    parse_candidate_audit_plan,
)
from long_agent_orchestrator.audit_runtime import (
    create_audit_context,
)
from long_agent_orchestrator.check_result import (
    CheckExecution,
    CheckResultConflictError,
    CheckResultSchemaError,
    CheckResultValidationError,
    check_result_path,
    list_check_results,
    load_check_result,
    persist_check_result,
    persist_phase_a_check_result,
)
from long_agent_orchestrator.evidence_store import (
    persist_evidence,
)
from long_agent_orchestrator.phase_b_check_registry import (
    register_phase_b_added_check,
)
from long_agent_orchestrator.requirement_revision import (
    create_requirement_revision,
)


def _requirements_text() -> str:
    return """\
# Authoritative Requirements

## Functional Requirements

### REQ-001 — Primary behavior

Required: yes
Verification: auto

Requirement:
Perform the required behavior.

Preconditions:
- The system is ready.

Acceptance:
- The observable result is correct.

Failure Behavior:
- Invalid input fails safely.

Verification Constraints:
- Inspect the externally observable result.

### REQ-002 — Secondary behavior

Required: no
Verification: auto

Requirement:
Perform the secondary behavior.

Acceptance:
- The secondary result is correct.

Failure Behavior:
- Invalid secondary input fails safely.
"""


def _setup_cycle(
    tmp_path: Path,
) -> tuple[
    Path,
    Path,
]:
    repository = (
        tmp_path / "repository"
    )
    repository.mkdir()

    task = (
        tmp_path / "task"
    )

    source = (
        repository
        / "requirements.md"
    )
    source.write_text(
        _requirements_text(),
        encoding="utf-8",
    )

    revision = create_requirement_revision(
        repository_path=repository,
        task_directory=task,
        source_paths=[source],
    )

    create_audit_context(
        task_directory=task,
        audit_cycle=1,
        requirement_revision_id=(
            revision
            .requirement_revision_id
        ),
        project_snapshot_id=(
            "SNAP-000001"
        ),
    )

    candidate = (
        parse_candidate_audit_plan(
            {
                "schema_version": 1,
                "requirements": {
                    "REQ-001": {
                        "checks": [
                            {
                                "covers": [
                                    "REQ",
                                    "ACC-1",
                                ],
                                "applies_preconditions": [
                                    "PRE-1",
                                ],
                                "verification_constraints": [
                                    "VC-1",
                                ],
                                "role": "normal",
                                "preferred_method": (
                                    "runtime_interaction"
                                ),
                                "intent": (
                                    "Verify the primary behavior."
                                ),
                            },
                            {
                                "covers": [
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
                                    "Challenge invalid input."
                                ),
                            },
                        ]
                    },
                    "REQ-002": {
                        "checks": [
                            {
                                "covers": [
                                    "REQ",
                                    "ACC-1",
                                    "FAIL-1",
                                ],
                                "applies_preconditions": [],
                                "verification_constraints": [],
                                "role": "challenge",
                                "preferred_method": (
                                    "test_execution"
                                ),
                                "intent": (
                                    "Exercise secondary behavior."
                                ),
                            }
                        ]
                    },
                },
            }
        )
    )

    create_audit_plan(
        task_id="task-1",
        task_directory=task,
        audit_cycle=1,
        candidate=candidate,
    )

    return repository, task


def _execution() -> CheckExecution:
    return CheckExecution(
        actual_method=(
            "runtime_interaction"
        ),
        tools=(
            "playwright",
        ),
        started_at=(
            "2026-08-03T10:30:00+00:00"
        ),
        completed_at=(
            "2026-08-03T10:31:00+00:00"
        ),
    )


def _evidence(
    task: Path,
    *,
    requirement_id: str = "REQ-001",
    result: str = "supports",
    source_execution_id: str | None = None,
):
    return persist_evidence(
        task_directory=task,
        audit_cycle=1,
        requirement_id=requirement_id,
        requirement_revision_id=(
            "REQREV-000001"
        ),
        project_snapshot_id=(
            "SNAP-000001"
        ),
        producer="task_auditor",
        evidence_type=(
            "runtime_interaction"
        ),
        result=result,
        created_at=(
            "2026-08-03T10:31:00+00:00"
        ),
        summary=(
            "Observed the audited behavior."
        ),
        source_execution_id=(
            source_execution_id
        ),
    )


def test_executed_phase_a_check_persists_controller_bound_result(
    tmp_path: Path,
) -> None:
    _, task = _setup_cycle(
        tmp_path
    )

    evidence_a = _evidence(
        task
    )
    evidence_b = _evidence(
        task,
        result="inconclusive",
    )

    result = (
        persist_phase_a_check_result(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            check_id="CHK-000001",
            disposition="executed",
            execution=_execution(),
            outcome="supports",
            evidence_ids=(
                evidence_a.evidence_id,
                evidence_b.evidence_id,
            ),
        )
    )

    assert result.task_id == "task-1"
    assert result.audit_cycle == 1
    assert (
        result.requirement_revision_id
        == "REQREV-000001"
    )
    assert (
        result.project_snapshot_id
        == "SNAP-000001"
    )
    assert result.requirement_id == "REQ-001"
    assert result.origin == "phase_a_planned"

    assert result.check_spec.covers == (
        "REQ",
        "ACC-1",
    )

    assert result.check_spec.role == "normal"

    assert result.evidence_ids == (
        evidence_a.evidence_id,
        evidence_b.evidence_id,
    )

    assert (
        load_check_result(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            check_id="CHK-000001",
        )
        == result
    )


@pytest.mark.parametrize(
    "kwargs,match",
    [
        (
            {
                "execution": None,
                "outcome": "supports",
                "evidence_ids": (
                    "EVID-000001",
                ),
            },
            "requires execution",
        ),
        (
            {
                "execution": _execution(),
                "outcome": None,
                "evidence_ids": (
                    "EVID-000001",
                ),
            },
            "requires outcome",
        ),
        (
            {
                "execution": _execution(),
                "outcome": "supports",
                "evidence_ids": (),
            },
            "at least one Evidence",
        ),
    ],
)
def test_executed_check_requires_execution_outcome_and_evidence(
    tmp_path: Path,
    kwargs: dict[str, object],
    match: str,
) -> None:
    _, task = _setup_cycle(
        tmp_path
    )

    with pytest.raises(
        CheckResultSchemaError,
        match=match,
    ):
        persist_phase_a_check_result(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            check_id="CHK-000001",
            disposition="executed",
            **kwargs,
        )


@pytest.mark.parametrize(
    "kwargs,match",
    [
        (
            {
                "disposition_reason": None,
            },
            "requires disposition_reason",
        ),
        (
            {
                "disposition_reason": (
                    "No longer applicable."
                ),
                "execution": _execution(),
            },
            "execution=null",
        ),
        (
            {
                "disposition_reason": (
                    "No longer applicable."
                ),
                "outcome": "supports",
            },
            "outcome=null",
        ),
    ],
)
def test_nonexecuted_check_requires_reason_and_null_execution_outcome(
    tmp_path: Path,
    kwargs: dict[str, object],
    match: str,
) -> None:
    _, task = _setup_cycle(
        tmp_path
    )

    with pytest.raises(
        CheckResultSchemaError,
        match=match,
    ):
        persist_phase_a_check_result(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            check_id="CHK-000001",
            disposition="not_applicable",
            **kwargs,
        )


def test_nonexecuted_result_can_be_persisted_without_evidence(
    tmp_path: Path,
) -> None:
    _, task = _setup_cycle(
        tmp_path
    )

    result = (
        persist_phase_a_check_result(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            check_id="CHK-000001",
            disposition="not_applicable",
            disposition_reason=(
                "Direct inspection established "
                "that the planned scenario does "
                "not apply."
            ),
        )
    )

    assert (
        result.disposition
        == "not_applicable"
    )
    assert result.execution is None
    assert result.outcome is None
    assert result.evidence_ids == ()


def test_related_check_ids_must_reference_known_current_cycle_check(
    tmp_path: Path,
) -> None:
    _, task = _setup_cycle(
        tmp_path
    )

    result = (
        persist_phase_a_check_result(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            check_id="CHK-000001",
            disposition="redundant",
            disposition_reason=(
                "The challenge check provides "
                "stronger coverage."
            ),
            related_check_ids=(
                "CHK-000002",
            ),
        )
    )

    assert (
        result.related_check_ids
        == ("CHK-000002",)
    )

    with pytest.raises(
        CheckResultValidationError,
        match="unknown current-cycle Check",
    ):
        persist_phase_a_check_result(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            check_id="CHK-000002",
            disposition="redundant",
            disposition_reason=(
                "Unknown replacement."
            ),
            related_check_ids=(
                "CHK-999999",
            ),
        )


def test_related_check_ids_reject_self_reference(
    tmp_path: Path,
) -> None:
    _, task = _setup_cycle(
        tmp_path
    )

    with pytest.raises(
        CheckResultSchemaError,
        match="must not reference the Check itself",
    ):
        persist_phase_a_check_result(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            check_id="CHK-000001",
            disposition="redundant",
            disposition_reason=(
                "Invalid self reference."
            ),
            related_check_ids=(
                "CHK-000001",
            ),
        )


def test_evidence_must_exist_and_match_requirement_context(
    tmp_path: Path,
) -> None:
    _, task = _setup_cycle(
        tmp_path
    )

    wrong_requirement = _evidence(
        task,
        requirement_id="REQ-002",
    )

    with pytest.raises(
        CheckResultValidationError,
        match="requirement_id",
    ):
        persist_phase_a_check_result(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            check_id="CHK-000001",
            disposition="executed",
            execution=_execution(),
            outcome="supports",
            evidence_ids=(
                wrong_requirement
                .evidence_id,
            ),
        )

    with pytest.raises(
        CheckResultValidationError,
        match="invalid Evidence",
    ):
        persist_phase_a_check_result(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            check_id="CHK-000001",
            disposition="executed",
            execution=_execution(),
            outcome="supports",
            evidence_ids=(
                "EVID-999999",
            ),
        )


def test_check_result_is_immutable(
    tmp_path: Path,
) -> None:
    _, task = _setup_cycle(
        tmp_path
    )

    persist_phase_a_check_result(
        task_directory=task,
        audit_cycle=1,
        expected_task_id="task-1",
        check_id="CHK-000001",
        disposition="not_applicable",
        disposition_reason=(
            "Scenario is not applicable."
        ),
    )

    with pytest.raises(
        CheckResultConflictError,
    ):
        persist_phase_a_check_result(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            check_id="CHK-000001",
            disposition="not_applicable",
            disposition_reason=(
                "Attempted overwrite."
            ),
        )


def test_load_rejects_tampered_frozen_phase_a_check_spec(
    tmp_path: Path,
) -> None:
    _, task = _setup_cycle(
        tmp_path
    )

    persist_phase_a_check_result(
        task_directory=task,
        audit_cycle=1,
        expected_task_id="task-1",
        check_id="CHK-000001",
        disposition="not_applicable",
        disposition_reason=(
            "Scenario is not applicable."
        ),
    )

    path = check_result_path(
        task,
        audit_cycle=1,
        check_id="CHK-000001",
    )

    payload = json.loads(
        path.read_text(
            encoding="utf-8"
        )
    )

    payload[
        "check_spec"
    ][
        "intent"
    ] = "Tampered intent."

    path.write_text(
        json.dumps(
            payload,
            indent=2,
        ),
        encoding="utf-8",
    )

    with pytest.raises(
        CheckResultValidationError,
        match="exactly match",
    ):
        load_check_result(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            check_id="CHK-000001",
        )


def test_list_check_results_is_check_id_ordered(
    tmp_path: Path,
) -> None:
    _, task = _setup_cycle(
        tmp_path
    )

    persist_phase_a_check_result(
        task_directory=task,
        audit_cycle=1,
        expected_task_id="task-1",
        check_id="CHK-000002",
        disposition="not_applicable",
        disposition_reason=(
            "Challenge scenario is not applicable."
        ),
    )

    persist_phase_a_check_result(
        task_directory=task,
        audit_cycle=1,
        expected_task_id="task-1",
        check_id="CHK-000001",
        disposition="redundant",
        disposition_reason=(
            "Covered by the stronger challenge."
        ),
        related_check_ids=(
            "CHK-000002",
        ),
    )

    assert tuple(
        result.check_id
        for result in list_check_results(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
        )
    ) == (
        "CHK-000001",
        "CHK-000002",
    )

def _register_added_check(
    task: Path,
):
    return register_phase_b_added_check(
        task_directory=task,
        audit_cycle=1,
        expected_task_id="task-1",
        requirement_id="REQ-001",
        check_spec=(
            CandidateCheckSpec(
                covers=(
                    "REQ",
                    "ACC-1",
                ),
                applies_preconditions=(
                    "PRE-1",
                ),
                verification_constraints=(
                    "VC-1",
                ),
                role="challenge",
                preferred_method=(
                    "runtime_interaction"
                ),
                intent=(
                    "Exercise an implementation-discovered "
                    "integration path."
                ),
            )
        ),
    )


def test_phase_b_added_check_can_persist_authoritative_result(
    tmp_path: Path,
) -> None:
    _, task = _setup_cycle(
        tmp_path
    )

    added = _register_added_check(
        task
    )

    evidence = _evidence(
        task
    )

    result = persist_check_result(
        task_directory=task,
        audit_cycle=1,
        expected_task_id="task-1",
        check_id=added.check_id,
        disposition="executed",
        execution=_execution(),
        outcome="supports",
        evidence_ids=(
            evidence.evidence_id,
        ),
    )

    assert (
        result.check_id
        == "CHK-000004"
    )
    assert (
        result.origin
        == "phase_b_added"
    )
    assert (
        result.requirement_id
        == "REQ-001"
    )
    assert (
        result.check_spec
        == added.check_spec
    )

    assert (
        load_check_result(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            check_id="CHK-000004",
        )
        == result
    )


def test_phase_a_result_can_reference_registered_phase_b_check(
    tmp_path: Path,
) -> None:
    _, task = _setup_cycle(
        tmp_path
    )

    added = _register_added_check(
        task
    )

    result = (
        persist_phase_a_check_result(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            check_id="CHK-000001",
            disposition="superseded",
            disposition_reason=(
                "Implementation inspection revealed "
                "a stronger direct challenge."
            ),
            related_check_ids=(
                added.check_id,
            ),
        )
    )

    assert (
        result.related_check_ids
        == ("CHK-000004",)
    )


def test_generic_result_rejects_unknown_current_cycle_check(
    tmp_path: Path,
) -> None:
    _, task = _setup_cycle(
        tmp_path
    )

    with pytest.raises(
        CheckResultValidationError,
        match="unknown current-cycle Check ID",
    ):
        persist_check_result(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            check_id="CHK-999999",
            disposition="not_applicable",
            disposition_reason=(
                "Unknown Check."
            ),
        )


def test_phase_a_wrapper_rejects_phase_b_added_check(
    tmp_path: Path,
) -> None:
    _, task = _setup_cycle(
        tmp_path
    )

    added = _register_added_check(
        task
    )

    with pytest.raises(
        CheckResultValidationError,
        match="unknown Phase A Check ID",
    ):
        persist_phase_a_check_result(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            check_id=added.check_id,
            disposition="not_applicable",
            disposition_reason=(
                "Wrong API surface."
            ),
        )


def test_load_rejects_tampered_phase_b_origin(
    tmp_path: Path,
) -> None:
    _, task = _setup_cycle(
        tmp_path
    )

    added = _register_added_check(
        task
    )

    persist_check_result(
        task_directory=task,
        audit_cycle=1,
        expected_task_id="task-1",
        check_id=added.check_id,
        disposition="not_applicable",
        disposition_reason=(
            "The discovered scenario does not apply."
        ),
    )

    path = check_result_path(
        task,
        audit_cycle=1,
        check_id=added.check_id,
    )

    payload = json.loads(
        path.read_text(
            encoding="utf-8"
        )
    )

    payload[
        "origin"
    ] = "phase_a_planned"

    path.write_text(
        json.dumps(
            payload,
            indent=2,
        ),
        encoding="utf-8",
    )

    with pytest.raises(
        CheckResultValidationError,
        match="origin",
    ):
        load_check_result(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            check_id=added.check_id,
        )


def test_load_rejects_tampered_phase_b_check_spec(
    tmp_path: Path,
) -> None:
    _, task = _setup_cycle(
        tmp_path
    )

    added = _register_added_check(
        task
    )

    persist_check_result(
        task_directory=task,
        audit_cycle=1,
        expected_task_id="task-1",
        check_id=added.check_id,
        disposition="not_applicable",
        disposition_reason=(
            "The discovered scenario does not apply."
        ),
    )

    path = check_result_path(
        task,
        audit_cycle=1,
        check_id=added.check_id,
    )

    payload = json.loads(
        path.read_text(
            encoding="utf-8"
        )
    )

    payload[
        "check_spec"
    ][
        "intent"
    ] = "Tampered Phase B intent."

    path.write_text(
        json.dumps(
            payload,
            indent=2,
        ),
        encoding="utf-8",
    )

    with pytest.raises(
        CheckResultValidationError,
        match="exactly match",
    ):
        load_check_result(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            check_id=added.check_id,
        )

def _bound_execution(
    execution_id: str = "EXEC-000001",
) -> CheckExecution:
    return CheckExecution(
        execution_id=execution_id,
        actual_method=(
            "runtime_interaction"
        ),
        tools=(
            "/usr/bin/python3",
        ),
        started_at=(
            "2026-08-03T10:30:00+00:00"
        ),
        completed_at=(
            "2026-08-03T10:31:00+00:00"
        ),
    )


def _matching_execution_provenance(
    execution_id: str = "EXEC-000001",
    **overrides: object,
) -> object:
    values: dict[str, object] = {
        "execution_id": execution_id,
        "task_id": "task-1",
        "audit_cycle": 1,
        "requirement_revision_id": (
            "REQREV-000001"
        ),
        "project_snapshot_id": (
            "SNAP-000001"
        ),
        "requirement_id": "REQ-001",
        "check_id": "CHK-000001",
        "requested_method": (
            "runtime_interaction"
        ),
        "executable_path": (
            "/usr/bin/python3"
        ),
        "started_at": (
            "2026-08-03T10:30:00+00:00"
        ),
        "completed_at": (
            "2026-08-03T10:31:00+00:00"
        ),
    }

    values.update(
        overrides
    )

    return SimpleNamespace(
        **values
    )


def test_execution_bound_check_result_revalidates_controlled_execution(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _, task = _setup_cycle(
        tmp_path
    )

    monkeypatch.setattr(
        check_result_module,
        "load_execution_provenance",
        lambda **kwargs: (
            _matching_execution_provenance(
                str(
                    kwargs[
                        "execution_id"
                    ]
                )
            )
        ),
    )

    evidence = _evidence(
        task,
        source_execution_id=(
            "EXEC-000001"
        ),
    )

    result = persist_phase_a_check_result(
        task_directory=task,
        audit_cycle=1,
        expected_task_id="task-1",
        check_id="CHK-000001",
        disposition="executed",
        execution=(
            _bound_execution()
        ),
        outcome="supports",
        evidence_ids=(
            evidence.evidence_id,
        ),
    )

    assert (
        result.execution
        is not None
    )

    assert (
        result.execution.execution_id
        == "EXEC-000001"
    )

    loaded = load_check_result(
        task_directory=task,
        audit_cycle=1,
        expected_task_id="task-1",
        check_id="CHK-000001",
    )

    assert loaded == result


@pytest.mark.parametrize(
    (
        "field",
        "wrong_value",
        "match",
    ),
    [
        (
            "task_id",
            "other-task",
            "task_id",
        ),
        (
            "check_id",
            "CHK-000002",
            "check_id",
        ),
        (
            "requested_method",
            "test_execution",
            "actual_method",
        ),
        (
            "started_at",
            "2026-08-03T10:29:00+00:00",
            "started_at",
        ),
        (
            "executable_path",
            "/usr/bin/other",
            "tools",
        ),
    ],
)
def test_execution_bound_result_rejects_wrong_exec_provenance(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    field: str,
    wrong_value: object,
    match: str,
) -> None:
    _, task = _setup_cycle(
        tmp_path
    )

    monkeypatch.setattr(
        check_result_module,
        "load_execution_provenance",
        lambda **kwargs: (
            _matching_execution_provenance(
                str(
                    kwargs[
                        "execution_id"
                    ]
                ),
                **{
                    field: wrong_value,
                },
            )
        ),
    )

    evidence = _evidence(
        task,
        source_execution_id=(
            "EXEC-000001"
        ),
    )

    with pytest.raises(
        CheckResultValidationError,
        match=match,
    ):
        persist_phase_a_check_result(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            check_id="CHK-000001",
            disposition="executed",
            execution=(
                _bound_execution()
            ),
            outcome="supports",
            evidence_ids=(
                evidence.evidence_id,
            ),
        )


def test_execution_bound_result_rejects_evidence_from_other_execution(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _, task = _setup_cycle(
        tmp_path
    )

    monkeypatch.setattr(
        check_result_module,
        "load_execution_provenance",
        lambda **kwargs: (
            _matching_execution_provenance(
                str(
                    kwargs[
                        "execution_id"
                    ]
                )
            )
        ),
    )

    evidence = _evidence(
        task,
        source_execution_id=(
            "EXEC-000002"
        ),
    )

    with pytest.raises(
        CheckResultValidationError,
        match="source_execution_id",
    ):
        persist_phase_a_check_result(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            check_id="CHK-000001",
            disposition="executed",
            execution=(
                _bound_execution(
                    "EXEC-000001"
                )
            ),
            outcome="supports",
            evidence_ids=(
                evidence.evidence_id,
            ),
        )


def test_legacy_execution_metadata_without_exec_identity_remains_supported(
    tmp_path: Path,
) -> None:
    _, task = _setup_cycle(
        tmp_path
    )

    evidence = _evidence(
        task
    )

    result = persist_phase_a_check_result(
        task_directory=task,
        audit_cycle=1,
        expected_task_id="task-1",
        check_id="CHK-000001",
        disposition="executed",
        execution=_execution(),
        outcome="supports",
        evidence_ids=(
            evidence.evidence_id,
        ),
    )

    assert (
        result.execution
        is not None
    )

    assert (
        result.execution.execution_id
        is None
    )
