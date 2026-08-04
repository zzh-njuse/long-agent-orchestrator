"""Controller-owned Phase B-added Check registration tests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from long_agent_orchestrator.audit_plan import (
    CandidateCheckSpec,
    audit_plan_path,
    create_audit_plan,
    parse_candidate_audit_plan,
)
from long_agent_orchestrator.audit_runtime import (
    create_audit_context,
)
from long_agent_orchestrator.phase_b_check_registry import (
    PhaseBCheckConflictError,
    PhaseBCheckIntegrityError,
    PhaseBCheckValidationError,
    list_phase_b_added_checks,
    load_phase_b_added_check,
    persist_reserved_phase_b_added_check,
    phase_b_added_check_path,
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
Perform the primary behavior.

Preconditions:
- The system is ready.

Acceptance:
- The visible result is correct.

Failure Behavior:
- Invalid input fails safely.

Verification Constraints:
- Exercise the externally visible path.

### REQ-002 — Secondary behavior

Required: no
Verification: manual

Requirement:
Perform the secondary behavior.

Acceptance:
- The secondary result is visible.
"""


def _setup_cycle(
    tmp_path: Path,
) -> Path:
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

    revision = (
        create_requirement_revision(
            repository_path=repository,
            task_directory=task,
            source_paths=[source],
        )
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
                                    "Verify the primary "
                                    "observable path."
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
                                ],
                                "applies_preconditions": [],
                                "verification_constraints": [],
                                "role": "normal",
                                "preferred_method": (
                                    "static_inspection"
                                ),
                                "intent": (
                                    "Optional manual Requirement "
                                    "supporting inspection."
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

    return task


def _added_spec(
    *,
    covers: tuple[str, ...] = (
        "REQ",
        "ACC-1",
    ),
    preconditions: tuple[
        str,
        ...
    ] = (
        "PRE-1",
    ),
    constraints: tuple[
        str,
        ...
    ] = (
        "VC-1",
    ),
    role: str = "challenge",
) -> CandidateCheckSpec:
    return CandidateCheckSpec(
        covers=covers,
        applies_preconditions=(
            preconditions
        ),
        verification_constraints=(
            constraints
        ),
        role=role,
        preferred_method=(
            "runtime_interaction"
        ),
        intent=(
            "Exercise an implementation-discovered "
            "integration risk."
        ),
    )


def test_register_phase_b_check_starts_after_phase_a_ids(
    tmp_path: Path,
) -> None:
    task = _setup_cycle(
        tmp_path
    )

    plan_before = (
        audit_plan_path(
            task,
            1,
        ).read_bytes()
    )

    added = (
        register_phase_b_added_check(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            requirement_id="REQ-001",
            check_spec=_added_spec(),
        )
    )

    assert (
        added.check_id
        == "CHK-000004"
    )
    assert (
        added.origin
        == "phase_b_added"
    )
    assert (
        added.requirement_id
        == "REQ-001"
    )
    assert (
        added.requirement_revision_id
        == "REQREV-000001"
    )
    assert (
        added.project_snapshot_id
        == "SNAP-000001"
    )

    assert (
        audit_plan_path(
            task,
            1,
        ).read_bytes()
        == plan_before
    )

    assert (
        load_phase_b_added_check(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            check_id="CHK-000004",
        )
        == added
    )


def test_multiple_phase_b_checks_receive_contiguous_ids(
    tmp_path: Path,
) -> None:
    task = _setup_cycle(
        tmp_path
    )

    first = (
        register_phase_b_added_check(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            requirement_id="REQ-001",
            check_spec=_added_spec(),
        )
    )

    second = (
        register_phase_b_added_check(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            requirement_id="REQ-001",
            check_spec=(
                CandidateCheckSpec(
                    covers=(
                        "FAIL-1",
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
                        "Exercise a second "
                        "implementation-discovered risk."
                    ),
                )
            ),
        )
    )

    assert (
        first.check_id,
        second.check_id,
    ) == (
        "CHK-000004",
        "CHK-000005",
    )

    assert tuple(
        item.check_id
        for item in (
            list_phase_b_added_checks(
                task_directory=task,
                audit_cycle=1,
                expected_task_id="task-1",
            )
        )
    ) == (
        "CHK-000004",
        "CHK-000005",
    )


def test_unknown_requirement_is_rejected(
    tmp_path: Path,
) -> None:
    task = _setup_cycle(
        tmp_path
    )

    with pytest.raises(
        PhaseBCheckValidationError,
        match="unknown Requirement",
    ):
        register_phase_b_added_check(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            requirement_id="REQ-999",
            check_spec=_added_spec(),
        )


@pytest.mark.parametrize(
    "spec,issue_type",
    [
        (
            _added_spec(
                covers=(
                    "ACC-999",
                )
            ),
            "invalid_clause_reference",
        ),
        (
            _added_spec(
                covers=(
                    "PRE-1",
                )
            ),
            "wrong_clause_field",
        ),
        (
            _added_spec(
                preconditions=(
                    "ACC-1",
                )
            ),
            "wrong_clause_field",
        ),
        (
            _added_spec(
                constraints=(
                    "FAIL-1",
                )
            ),
            "wrong_clause_field",
        ),
    ],
)
def test_phase_b_check_reuses_phase_a_clause_validation(
    tmp_path: Path,
    spec: CandidateCheckSpec,
    issue_type: str,
) -> None:
    task = _setup_cycle(
        tmp_path
    )

    with pytest.raises(
        PhaseBCheckValidationError,
    ) as caught:
        register_phase_b_added_check(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            requirement_id="REQ-001",
            check_spec=spec,
        )

    assert issue_type in {
        issue.type
        for issue in (
            caught.value.issues
        )
    }


def test_phase_b_registration_allows_manual_requirement_check(
    tmp_path: Path,
) -> None:
    task = _setup_cycle(
        tmp_path
    )

    added = (
        register_phase_b_added_check(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            requirement_id="REQ-002",
            check_spec=(
                CandidateCheckSpec(
                    covers=(
                        "REQ",
                        "ACC-1",
                    ),
                    applies_preconditions=(),
                    verification_constraints=(),
                    role="normal",
                    preferred_method=(
                        "static_inspection"
                    ),
                    intent=(
                        "Collect supporting automated "
                        "information without replacing "
                        "required human verification."
                    ),
                )
            ),
        )
    )

    assert (
        added.check_id
        == "CHK-000004"
    )
    assert (
        added.requirement_id
        == "REQ-002"
    )


def test_tampered_registration_is_rejected_on_load(
    tmp_path: Path,
) -> None:
    task = _setup_cycle(
        tmp_path
    )

    added = (
        register_phase_b_added_check(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            requirement_id="REQ-001",
            check_spec=_added_spec(),
        )
    )

    path = (
        phase_b_added_check_path(
            task,
            audit_cycle=1,
            check_id=(
                added.check_id
            ),
        )
    )

    payload = json.loads(
        path.read_text(
            encoding="utf-8"
        )
    )

    payload[
        "check_spec"
    ][
        "covers"
    ] = [
        "PRE-1"
    ]

    path.write_text(
        json.dumps(
            payload,
            indent=2,
        ),
        encoding="utf-8",
    )

    with pytest.raises(
        PhaseBCheckValidationError,
    ):
        load_phase_b_added_check(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            check_id="CHK-000004",
        )


def test_added_check_sequence_gap_is_integrity_error(
    tmp_path: Path,
) -> None:
    task = _setup_cycle(
        tmp_path
    )

    added = (
        register_phase_b_added_check(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            requirement_id="REQ-001",
            check_spec=_added_spec(),
        )
    )

    original = (
        phase_b_added_check_path(
            task,
            audit_cycle=1,
            check_id=(
                added.check_id
            ),
        )
    )

    payload = json.loads(
        original.read_text(
            encoding="utf-8"
        )
    )

    original.unlink()

    payload[
        "check_id"
    ] = "CHK-000005"

    renamed = (
        phase_b_added_check_path(
            task,
            audit_cycle=1,
            check_id="CHK-000005",
        )
    )
    renamed.parent.mkdir(
        parents=True,
        exist_ok=True,
    )
    renamed.write_text(
        json.dumps(
            payload,
            indent=2,
        ),
        encoding="utf-8",
    )

    with pytest.raises(
        PhaseBCheckIntegrityError,
        match="contiguous sequence",
    ):
        list_phase_b_added_checks(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
        )



def test_reserved_phase_b_check_persists_exact_next_identity(
    tmp_path: Path,
) -> None:
    task = _setup_cycle(
        tmp_path
    )

    created = (
        persist_reserved_phase_b_added_check(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            check_id="CHK-000004",
            requirement_id="REQ-001",
            check_spec=_added_spec(),
        )
    )

    assert (
        created.check_id
        == "CHK-000004"
    )

    assert tuple(
        item.check_id
        for item in (
            list_phase_b_added_checks(
                task_directory=task,
                audit_cycle=1,
                expected_task_id=(
                    "task-1"
                ),
            )
        )
    ) == (
        "CHK-000004",
    )


def test_reserved_phase_b_check_rejects_non_next_identity(
    tmp_path: Path,
) -> None:
    task = _setup_cycle(
        tmp_path
    )

    with pytest.raises(
        PhaseBCheckConflictError,
        match=(
            "exact next contiguous "
            "Phase B Check identity"
        ),
    ):
        persist_reserved_phase_b_added_check(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            check_id="CHK-000005",
            requirement_id="REQ-001",
            check_spec=_added_spec(),
        )

    assert (
        list_phase_b_added_checks(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
        )
        == ()
    )


def test_reserved_phase_b_checks_remain_contiguous(
    tmp_path: Path,
) -> None:
    task = _setup_cycle(
        tmp_path
    )

    first = (
        persist_reserved_phase_b_added_check(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            check_id="CHK-000004",
            requirement_id="REQ-001",
            check_spec=_added_spec(),
        )
    )

    second = (
        persist_reserved_phase_b_added_check(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
            check_id="CHK-000005",
            requirement_id="REQ-001",
            check_spec=(
                CandidateCheckSpec(
                    covers=(
                        "FAIL-1",
                    ),
                    applies_preconditions=(
                        "PRE-1",
                    ),
                    verification_constraints=(
                        "VC-1",
                    ),
                    role="challenge",
                    preferred_method=(
                        "static_inspection"
                    ),
                    intent=(
                        "Inspect another "
                        "implementation-discovered path."
                    ),
                )
            ),
        )
    )

    assert (
        first.check_id,
        second.check_id,
    ) == (
        "CHK-000004",
        "CHK-000005",
    )
