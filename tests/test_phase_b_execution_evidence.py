"""Regression: Controller-owned Evidence accounting for execution-bound Results.

Reproduces the live cycle-011 R2 failure shape:

- historical cycle-003 holds EVID-000084;
- the current cycle holds Check CHK-X bound to EXEC-X;
- the Controller committed an Observation from EXEC-X whose authoritative
  current Evidence became EVID-001084;
- the model turn proposed an execution-bound Result echoing the stale
  historical EVID-000084.

The authoritative Result must carry the Controller-resolved EVID-001084 and
must never carry EVID-000084, proving resolution comes from current
Controller authority rather than numeric-suffix matching.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

import long_agent_orchestrator.phase_b_ingestion as ingestion
import long_agent_orchestrator.phase_b_transaction as transaction
from long_agent_orchestrator.audit_plan import (
    create_audit_plan,
    parse_candidate_audit_plan,
)
from long_agent_orchestrator.audit_runtime import (
    create_audit_context,
)
from long_agent_orchestrator.check_result import (
    load_check_result,
)
from long_agent_orchestrator.controlled_execution_provenance import (
    ControlledExecutionProvenanceDocument,
    execution_provenance_path,
)
from long_agent_orchestrator.evidence_store import (
    EvidenceDocument,
    evidence_path,
)
from long_agent_orchestrator.phase_b_ingestion import (
    PhaseBPreflightValidationError,
    preflight_phase_b_turn,
)
from long_agent_orchestrator.phase_b_protocol import (
    parse_candidate_phase_b_turn,
)
from long_agent_orchestrator.phase_b_transaction import (
    create_phase_b_transaction_intent,
    reconcile_phase_b_transaction,
)
from long_agent_orchestrator.requirement_revision import (
    create_requirement_revision,
)
from long_agent_orchestrator.runtime_json import (
    atomic_write_json,
)

TASK_ID = "task-1"

AUDIT_CYCLE = 11

HISTORICAL_CYCLE = 3

REQUIREMENT_REVISION_ID = (
    "REQREV-000001"
)

PROJECT_SNAPSHOT_ID = (
    "SNAP-000011"
)

CHECK_ID = "CHK-000001"

OTHER_CHECK_ID = "CHK-000002"

EXECUTION_ID = "EXEC-000606"

_CURRENT_EVIDENCE_ID = (
    "EVID-001084"
)

HISTORICAL_EVIDENCE_ID = (
    "EVID-000084"
)

_SHA256_ZERO = (
    "0" * 64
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


def _provenance_document(
    *,
    execution_id: str = EXECUTION_ID,
    check_id: str = CHECK_ID,
    requirement_id: str = "REQ-001",
    requirement_revision_id: str = REQUIREMENT_REVISION_ID,
    project_snapshot_id: str = PROJECT_SNAPSHOT_ID,
) -> ControlledExecutionProvenanceDocument:
    return (
        ControlledExecutionProvenanceDocument(
            schema_version=1,
            execution_id=(
                execution_id
            ),
            task_id=TASK_ID,
            audit_cycle=(
                AUDIT_CYCLE
            ),
            requirement_revision_id=(
                requirement_revision_id
            ),
            project_snapshot_id=(
                project_snapshot_id
            ),
            requirement_id=(
                requirement_id
            ),
            check_id=(
                check_id
            ),
            candidate_digest=(
                _SHA256_ZERO
            ),
            execution_request_index=1,
            candidate_request=(
                "Exercise the primary behavior."
            ),
            requested_method=(
                "runtime_interaction"
            ),
            command_policy_version=(
                "system_runtime_v1"
            ),
            dependency_policy=(
                "system_runtime_only"
            ),
            requested_argv=(
                "/usr/bin/python3",
                "-c",
                "print('ok')",
            ),
            approved_argv=(
                "/usr/bin/python3",
                "-c",
                "print('ok')",
            ),
            executable_path=(
                "/usr/bin/python3"
            ),
            project_fingerprint=(
                "sha256:"
                + _SHA256_ZERO
            ),
            workspace_file_count=0,
            sandbox_provider=(
                "linux_namespace_v1"
            ),
            filesystem_policy=(
                "snapshot_workspace_chroot_v1"
            ),
            network_policy=(
                "isolated_network_namespace_v1"
            ),
            privilege_policy=(
                "drop_all_caps_no_new_privs_v1"
            ),
            actual_argv=(
                "/usr/bin/python3",
                "-c",
                "print('ok')",
            ),
            timeout_seconds=30.0,
            max_output_characters=(
                10000
            ),
            started_at=(
                "2026-08-05T10:00:00+00:00"
            ),
            completed_at=(
                "2026-08-05T10:00:05+00:00"
            ),
            status="passed",
            exit_code=0,
            stdout="ok\n",
            stderr="",
            duration_seconds=5.0,
        )
    )


def _evidence_document(
    *,
    evidence_id: str,
    audit_cycle: int,
    requirement_id: str = "REQ-001",
    requirement_revision_id: str = REQUIREMENT_REVISION_ID,
    project_snapshot_id: str = PROJECT_SNAPSHOT_ID,
    source_execution_id: (
        str | None
    ) = EXECUTION_ID,
    evidence_type: str = (
        "runtime_interaction"
    ),
) -> EvidenceDocument:
    return (
        EvidenceDocument(
            schema_version=1,
            evidence_id=(
                evidence_id
            ),
            audit_cycle=(
                audit_cycle
            ),
            requirement_id=(
                requirement_id
            ),
            requirement_revision_id=(
                requirement_revision_id
            ),
            project_snapshot_id=(
                project_snapshot_id
            ),
            source_execution_id=(
                source_execution_id
            ),
            producer=(
                "task_auditor"
            ),
            type=(
                evidence_type
            ),
            result="supports",
            created_at=(
                "2026-08-05T10:01:00+00:00"
            ),
            summary=(
                "Observed the controlled behavior."
            ),
        )
    )


def _commit_execution(
    task: Path,
    document: (
        ControlledExecutionProvenanceDocument
    ),
) -> None:
    atomic_write_json(
        execution_provenance_path(
            task,
            audit_cycle=(
                AUDIT_CYCLE
            ),
            execution_id=(
                document
                .execution_id
            ),
        ),
        document.model_dump(
            mode="json"
        ),
    )


def _install_real_audit_state(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> tuple[
    Path,
    Path,
]:
    """Build one real current Audit Cycle with real runtime artifacts.

    Only the snapshot stability guard is substituted: it asserts a Git
    worktree fingerprint contract that is irrelevant to Evidence
    ownership, and every Phase B module imports it into its own
    namespace.
    """

    repository = (
        tmp_path
        / "repository"
    )
    task = (
        tmp_path
        / "task"
    )

    repository.mkdir()
    task.mkdir()

    source = (
        repository
        / "requirements.md"
    )
    source.write_text(
        _requirements_text(),
        encoding="utf-8",
    )

    create_requirement_revision(
        repository_path=(
            repository
        ),
        task_directory=(
            task
        ),
        source_paths=[
            source
        ],
    )

    create_audit_context(
        task_directory=(
            task
        ),
        audit_cycle=(
            AUDIT_CYCLE
        ),
        requirement_revision_id=(
            REQUIREMENT_REVISION_ID
        ),
        project_snapshot_id=(
            PROJECT_SNAPSHOT_ID
        ),
    )

    create_audit_plan(
        task_id=TASK_ID,
        task_directory=(
            task
        ),
        audit_cycle=(
            AUDIT_CYCLE
        ),
        candidate=(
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
        ),
    )

    snapshot_stub = (
        SimpleNamespace(
            project_snapshot_id=(
                PROJECT_SNAPSHOT_ID
            )
        )
    )

    monkeypatch.setattr(
        ingestion,
        "assert_audit_cycle_snapshot_current",
        lambda **kwargs: (
            snapshot_stub
        ),
    )

    monkeypatch.setattr(
        transaction,
        "assert_audit_cycle_snapshot_current",
        lambda **kwargs: (
            snapshot_stub
        ),
    )

    return (
        repository,
        task,
    )


def _commit_historical_evidence(
    task: Path,
    *,
    source_execution_id: (
        str | None
    ) = EXECUTION_ID,
) -> None:
    """Plant the historical cycle-003 Evidence record."""

    atomic_write_json(
        evidence_path(
            task,
            audit_cycle=(
                HISTORICAL_CYCLE
            ),
            evidence_id=(
                HISTORICAL_EVIDENCE_ID
            ),
        ),
        _evidence_document(
            evidence_id=(
                HISTORICAL_EVIDENCE_ID
            ),
            audit_cycle=(
                HISTORICAL_CYCLE
            ),
            project_snapshot_id=(
                "SNAP-000003"
            ),
            source_execution_id=(
                source_execution_id
            ),
        ).model_dump(
            mode="json"
        ),
    )


def _commit_current_evidence(
    task: Path,
    *,
    evidence_id: str = (
        _CURRENT_EVIDENCE_ID
    ),
    requirement_id: str = (
        "REQ-001"
    ),
    requirement_revision_id: str = (
        REQUIREMENT_REVISION_ID
    ),
    project_snapshot_id: str = (
        PROJECT_SNAPSHOT_ID
    ),
    source_execution_id: (
        str | None
    ) = EXECUTION_ID,
    evidence_type: str = (
        "runtime_interaction"
    ),
) -> None:
    """Commit one Controller-owned current-cycle Evidence record."""

    atomic_write_json(
        evidence_path(
            task,
            audit_cycle=(
                AUDIT_CYCLE
            ),
            evidence_id=(
                evidence_id
            ),
        ),
        _evidence_document(
            evidence_id=(
                evidence_id
            ),
            audit_cycle=(
                AUDIT_CYCLE
            ),
            requirement_id=(
                requirement_id
            ),
            requirement_revision_id=(
                requirement_revision_id
            ),
            project_snapshot_id=(
                project_snapshot_id
            ),
            source_execution_id=(
                source_execution_id
            ),
            evidence_type=(
                evidence_type
            ),
        ).model_dump(
            mode="json"
        ),
    )


def _execution_bound_turn(
    *,
    evidence_ids: (
        list[str]
        | None
    ) = None,
    check_id: str = (
        CHECK_ID
    ),
    execution_id: str = (
        EXECUTION_ID
    ),
):
    proposal: dict[
        str,
        object,
    ] = {
        "check_id": (
            check_id
        ),
        "disposition": (
            "executed"
        ),
        "disposition_reason": None,
        "related_check_ids": [],
        "execution_id": (
            execution_id
        ),
        "outcome": "supports",
    }

    if (
        evidence_ids
        is not None
    ):
        proposal[
            "evidence_ids"
        ] = evidence_ids

    return (
        parse_candidate_phase_b_turn(
            {
                "schema_version": 1,
                "check_result_proposals": [
                    proposal
                ],
                "phase_complete": False,
            }
        )
    )


def _run_authoritative_pipeline(
    *,
    repository: Path,
    task: Path,
    turn,
):
    preflight = (
        preflight_phase_b_turn(
            repository_path=(
                repository
            ),
            task_directory=(
                task
            ),
            audit_cycle=(
                AUDIT_CYCLE
            ),
            expected_task_id=(
                TASK_ID
            ),
            turn=turn,
        )
    )

    intent = (
        create_phase_b_transaction_intent(
            repository_path=(
                repository
            ),
            task_directory=(
                task
            ),
            audit_cycle=(
                AUDIT_CYCLE
            ),
            expected_task_id=(
                TASK_ID
            ),
            turn=turn,
            preflight=(
                preflight
            ),
            created_at=(
                "2026-08-05T11:00:00+00:00"
            ),
        )
    )

    reconcile_phase_b_transaction(
        repository_path=(
            repository
        ),
        task_directory=(
            task
        ),
        audit_cycle=(
            AUDIT_CYCLE
        ),
        expected_task_id=(
            TASK_ID
        ),
        transaction_id=(
            intent
            .transaction_id
        ),
        committed_at=(
            "2026-08-05T11:00:01+00:00"
        ),
    )

    return (
        load_check_result(
            task_directory=(
                task
            ),
            audit_cycle=(
                AUDIT_CYCLE
            ),
            expected_task_id=(
                TASK_ID
            ),
            check_id=(
                turn
                .check_result_proposals[
                    0
                ]
                .check_id
            ),
        )
    )


@pytest.mark.parametrize(
    "echoed_evidence_ids",
    [
        pytest.param(
            None,
            id="omitted",
        ),
        pytest.param(
            [
                HISTORICAL_EVIDENCE_ID
            ],
            id="stale-historical-echo",
        ),
    ],
)
def test_execution_bound_result_resolves_current_controller_evidence(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    echoed_evidence_ids: (
        list[str]
        | None
    ),
) -> None:
    """The authoritative Result carries EVID-001084, never EVID-000084.

    Covers the exact live failure shape whether the model omits
    evidence_ids (expected shape) or echoes the stale historical identity
    (legacy compatibility): Controller ownership takes precedence in
    both cases, and the persisted Result still revalidates through the
    strict authoritative Check Result contract.
    """

    repository, task = (
        _install_real_audit_state(
            monkeypatch,
            tmp_path,
        )
    )

    _commit_execution(
        task,
        _provenance_document(),
    )

    _commit_historical_evidence(
        task
    )

    _commit_current_evidence(
        task
    )

    result = (
        _run_authoritative_pipeline(
            repository=(
                repository
            ),
            task=task,
            turn=(
                _execution_bound_turn(
                    evidence_ids=(
                        echoed_evidence_ids
                    ),
                )
            ),
        )
    )

    assert (
        result
        .evidence_ids
        == (
            _CURRENT_EVIDENCE_ID,
        )
    )

    assert (
        HISTORICAL_EVIDENCE_ID
        not in (
            result
            .evidence_ids
        )
    )

    assert (
        result
        .outcome
        == "supports"
    )

    assert (
        result
        .execution
        is not None
    )

    assert (
        result
        .execution
        .execution_id
        == EXECUTION_ID
    )

    assert (
        result
        .disposition
        == "executed"
    )


def test_zero_eligible_current_evidence_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """No current-cycle Evidence for the bound EXEC rejects the turn."""

    repository, task = (
        _install_real_audit_state(
            monkeypatch,
            tmp_path,
        )
    )

    _commit_execution(
        task,
        _provenance_document(),
    )

    with pytest.raises(
        PhaseBPreflightValidationError,
    ) as exc_info:
        preflight_phase_b_turn(
            repository_path=(
                repository
            ),
            task_directory=(
                task
            ),
            audit_cycle=(
                AUDIT_CYCLE
            ),
            expected_task_id=(
                TASK_ID
            ),
            turn=(
                _execution_bound_turn()
            ),
        )

    issues = (
        exc_info
        .value
        .issues
    )

    assert [
        issue.type
        for issue in issues
    ] == [
        "executed_result_no_bound_evidence"
    ]

    detail = (
        issues[
            0
        ]
        .detail
    )

    assert (
        detail
        is not None
    )

    assert (
        EXECUTION_ID
        in detail
    )

    assert (
        REQUIREMENT_REVISION_ID
        in detail
    )

    assert (
        PROJECT_SNAPSHOT_ID
        in detail
    )


def test_historical_cycle_evidence_is_never_imported(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Historical Evidence alone fails closed even with a matching EXEC.

    The historical record cites the same EXEC and Requirement as the
    proposal; only its Audit Cycle disqualifies it. The Controller never
    imports it and never falls back to the model's matching-suffix echo.
    """

    repository, task = (
        _install_real_audit_state(
            monkeypatch,
            tmp_path,
        )
    )

    _commit_execution(
        task,
        _provenance_document(),
    )

    _commit_historical_evidence(
        task,
        source_execution_id=(
            EXECUTION_ID
        ),
    )

    with pytest.raises(
        PhaseBPreflightValidationError,
    ) as exc_info:
        preflight_phase_b_turn(
            repository_path=(
                repository
            ),
            task_directory=(
                task
            ),
            audit_cycle=(
                AUDIT_CYCLE
            ),
            expected_task_id=(
                TASK_ID
            ),
            turn=(
                _execution_bound_turn(
                    evidence_ids=[
                        HISTORICAL_EVIDENCE_ID
                    ],
                )
            ),
        )

    assert (
        "executed_result_no_bound_evidence"
        in {
            issue.type
            for issue in (
                exc_info
                .value
                .issues
            )
        }
    )


def test_execution_bound_to_different_check_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """An EXEC bound to another Check can never finalize this Check."""

    repository, task = (
        _install_real_audit_state(
            monkeypatch,
            tmp_path,
        )
    )

    _commit_execution(
        task,
        _provenance_document(
            execution_id=(
                "EXEC-000607"
            ),
            check_id=(
                OTHER_CHECK_ID
            ),
        ),
    )

    _commit_current_evidence(
        task,
        evidence_id=(
            "EVID-001085"
        ),
        source_execution_id=(
            "EXEC-000607"
        ),
    )

    with pytest.raises(
        PhaseBPreflightValidationError,
    ) as exc_info:
        preflight_phase_b_turn(
            repository_path=(
                repository
            ),
            task_directory=(
                task
            ),
            audit_cycle=(
                AUDIT_CYCLE
            ),
            expected_task_id=(
                TASK_ID
            ),
            turn=(
                _execution_bound_turn(
                    execution_id=(
                        "EXEC-000607"
                    ),
                )
            ),
        )

    assert (
        "execution_check_mismatch"
        in {
            issue.type
            for issue in (
                exc_info
                .value
                .issues
            )
        }
    )


@pytest.mark.parametrize(
    (
        "kwargs",
        "expected_issue",
    ),
    [
        pytest.param(
            {
                "requirement_id": (
                    "REQ-002"
                ),
            },
            "execution_requirement_mismatch",
            id="requirement",
        ),
        pytest.param(
            {
                "requirement_revision_id": (
                    "REQREV-000002"
                ),
            },
            "execution_revision_mismatch",
            id="revision",
        ),
        pytest.param(
            {
                "project_snapshot_id": (
                    "SNAP-000012"
                ),
            },
            "execution_snapshot_mismatch",
            id="snapshot",
        ),
    ],
)
def test_execution_authority_mismatches_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    kwargs: dict[
        str,
        str,
    ],
    expected_issue: str,
) -> None:
    """Wrong Requirement / Revision / Snapshot EXEC provenance is rejected."""

    repository, task = (
        _install_real_audit_state(
            monkeypatch,
            tmp_path,
        )
    )

    _commit_execution(
        task,
        _provenance_document(
            **kwargs
        ),
    )

    with pytest.raises(
        PhaseBPreflightValidationError,
    ) as exc_info:
        preflight_phase_b_turn(
            repository_path=(
                repository
            ),
            task_directory=(
                task
            ),
            audit_cycle=(
                AUDIT_CYCLE
            ),
            expected_task_id=(
                TASK_ID
            ),
            turn=(
                _execution_bound_turn()
            ),
        )

    assert (
        expected_issue
        in {
            issue.type
            for issue in (
                exc_info
                .value
                .issues
            )
        }
    )


def test_current_evidence_with_wrong_authority_tuple_is_not_eligible(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Current-cycle Evidence fails the tuple filter and is never used.

    Three current-cycle records cite the bound EXEC but carry a wrong
    Requirement, Revision, or Snapshot. None is eligible, and the
    Controller fails closed instead of importing any of them.
    """

    repository, task = (
        _install_real_audit_state(
            monkeypatch,
            tmp_path,
        )
    )

    _commit_execution(
        task,
        _provenance_document(),
    )

    _commit_current_evidence(
        task,
        evidence_id=(
            "EVID-001085"
        ),
        requirement_id=(
            "REQ-002"
        ),
    )

    _commit_current_evidence(
        task,
        evidence_id=(
            "EVID-001086"
        ),
        requirement_revision_id=(
            "REQREV-000002"
        ),
    )

    _commit_current_evidence(
        task,
        evidence_id=(
            "EVID-001087"
        ),
        project_snapshot_id=(
            "SNAP-000012"
        ),
    )

    with pytest.raises(
        PhaseBPreflightValidationError,
    ) as exc_info:
        preflight_phase_b_turn(
            repository_path=(
                repository
            ),
            task_directory=(
                task
            ),
            audit_cycle=(
                AUDIT_CYCLE
            ),
            expected_task_id=(
                TASK_ID
            ),
            turn=(
                _execution_bound_turn()
            ),
        )

    assert (
        "executed_result_no_bound_evidence"
        in {
            issue.type
            for issue in (
                exc_info
                .value
                .issues
            )
        }
    )


def test_multiple_legitimate_current_evidence_is_retained_deterministically(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """All legitimately bound current Evidence is retained, sorted."""

    repository, task = (
        _install_real_audit_state(
            monkeypatch,
            tmp_path,
        )
    )

    _commit_execution(
        task,
        _provenance_document(),
    )

    _commit_current_evidence(
        task,
        evidence_id=(
            "EVID-001085"
        ),
    )

    _commit_current_evidence(
        task,
        evidence_id=(
            _CURRENT_EVIDENCE_ID
        ),
    )

    result = (
        _run_authoritative_pipeline(
            repository=(
                repository
            ),
            task=task,
            turn=(
                _execution_bound_turn()
            ),
        )
    )

    assert (
        result
        .evidence_ids
        == (
            _CURRENT_EVIDENCE_ID,
            "EVID-001085",
        )
    )


def test_static_only_result_keeps_model_evidence_selection(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Static-only executed Results keep the Auditor's semantic selection."""

    repository, task = (
        _install_real_audit_state(
            monkeypatch,
            tmp_path,
        )
    )

    _commit_current_evidence(
        task,
        evidence_id=(
            "EVID-000001"
        ),
        source_execution_id=(
            None
        ),
        evidence_type=(
            "static_inspection"
        ),
    )

    turn = (
        parse_candidate_phase_b_turn(
            {
                "schema_version": 1,
                "check_result_proposals": [
                    {
                        "check_id": (
                            CHECK_ID
                        ),
                        "disposition": (
                            "executed"
                        ),
                        "disposition_reason": None,
                        "related_check_ids": [],
                        "outcome": (
                            "supports"
                        ),
                        "evidence_ids": [
                            "EVID-000001",
                        ],
                    }
                ],
                "phase_complete": False,
            }
        )
    )

    result = (
        _run_authoritative_pipeline(
            repository=(
                repository
            ),
            task=task,
            turn=turn,
        )
    )

    assert (
        result
        .evidence_ids
        == (
            "EVID-000001",
        )
    )

    assert (
        result
        .execution
        is not None
    )

    assert (
        result
        .execution
        .execution_id
        is None
    )

    assert (
        result
        .execution
        .actual_method
        == "static_inspection"
    )


def test_persisted_result_carrying_model_echoed_evidence_fails_validation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A persisted Result cannot carry the model's echoed stale identity.

    The durable intent digest binds the Controller-canonical semantic
    payload, so even a fabricated authoritative artifact carrying the
    historical EVID-000084 is rejected by transaction revalidation.
    """

    repository, task = (
        _install_real_audit_state(
            monkeypatch,
            tmp_path,
        )
    )

    _commit_execution(
        task,
        _provenance_document(),
    )

    _commit_historical_evidence(
        task
    )

    _commit_current_evidence(
        task
    )

    turn = (
        _execution_bound_turn(
            evidence_ids=[
                HISTORICAL_EVIDENCE_ID
            ],
        )
    )

    preflight = (
        preflight_phase_b_turn(
            repository_path=(
                repository
            ),
            task_directory=(
                task
            ),
            audit_cycle=(
                AUDIT_CYCLE
            ),
            expected_task_id=(
                TASK_ID
            ),
            turn=turn,
        )
    )

    intent = (
        create_phase_b_transaction_intent(
            repository_path=(
                repository
            ),
            task_directory=(
                task
            ),
            audit_cycle=(
                AUDIT_CYCLE
            ),
            expected_task_id=(
                TASK_ID
            ),
            turn=turn,
            preflight=(
                preflight
            ),
            created_at=(
                "2026-08-05T11:00:00+00:00"
            ),
        )
    )

    monkeypatch.setattr(
        transaction,
        "load_check_result",
        lambda **kwargs: (
            SimpleNamespace(
                requirement_id=(
                    "REQ-001"
                ),
                check_id=(
                    CHECK_ID
                ),
                disposition=(
                    "executed"
                ),
                disposition_reason=(
                    None
                ),
                related_check_ids=(),
                execution=(
                    SimpleNamespace(
                        execution_id=(
                            EXECUTION_ID
                        )
                    )
                ),
                outcome=(
                    "supports"
                ),
                evidence_ids=(
                    HISTORICAL_EVIDENCE_ID,
                ),
            )
        ),
    )

    with pytest.raises(
        transaction
        .PhaseBTransactionIntegrityError
    ):
        transaction._validate_planned_artifact(
            task_directory=(
                task
            ),
            audit_cycle=(
                AUDIT_CYCLE
            ),
            expected_task_id=(
                TASK_ID
            ),
            intent=(
                intent
            ),
            write=(
                intent
                .planned_writes[
                    0
                ]
            ),
        )
