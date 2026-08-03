"""Tests for Controller-owned Phase A audit-plan validation."""

import json
import subprocess
from pathlib import Path

import pytest

from long_agent_orchestrator.audit_plan import (
    AuditPlanImmutableError,
    AuditPlanSchemaError,
    AuditPlanValidationError,
    CandidateAuditPlan,
    audit_plan_path,
    create_audit_plan,
    load_audit_plan,
    parse_candidate_audit_plan,
)
from long_agent_orchestrator.audit_runtime import (
    activate_requirement_revision,
    bootstrap_audit_runtime,
)
from long_agent_orchestrator.requirement_revision import (
    create_requirement_revision,
)


def _git(
    repository: Path,
    *args: str,
) -> str:
    result = subprocess.run(
        [
            "git",
            "-C",
            str(repository),
            *args,
        ],
        check=True,
        capture_output=True,
        text=True,
    )

    return result.stdout.strip()


def _make_repo(
    tmp_path: Path,
) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()

    _git(
        repo,
        "init",
        "-q",
    )
    _git(
        repo,
        "config",
        "user.email",
        "test@example.com",
    )
    _git(
        repo,
        "config",
        "user.name",
        "Test User",
    )

    (repo / "README.md").write_text(
        "# test\n",
        encoding="utf-8",
    )

    _git(
        repo,
        "add",
        "README.md",
    )
    _git(
        repo,
        "commit",
        "-q",
        "-m",
        "initial",
    )

    return repo


def _requirement_text(
    *,
    verification: str = "auto",
) -> str:
    return f"""\
# Authoritative Requirements

## Functional Requirements

### REQ-001 — Example behavior

Required: yes
Verification: {verification}

Requirement:
Perform the required behavior.

Preconditions:
- The system is ready.

Acceptance:
- The primary behavior is observable.
- The resulting state is correct.

Failure Behavior:
- Invalid input fails safely.

Verification Constraints:
- Verification must inspect the externally observable result.
"""


def _setup_cycle(
    tmp_path: Path,
    *,
    verification: str = "auto",
) -> tuple[Path, Path]:
    repo = _make_repo(
        tmp_path
    )
    task = tmp_path / "task"

    source = repo / "requirements.md"

    source.write_text(
        _requirement_text(
            verification=verification,
        ),
        encoding="utf-8",
    )

    revision = create_requirement_revision(
        repository_path=repo,
        task_directory=task,
        source_paths=[source],
    )

    activate_requirement_revision(
        task_directory=task,
        requirement_revision_id=(
            revision.requirement_revision_id
        ),
    )

    bootstrap = bootstrap_audit_runtime(
        repository_path=repo,
        task_directory=task,
    )

    assert bootstrap is not None
    assert (
        bootstrap.audit_context.audit_cycle
        == 1
    )

    return repo, task


def _valid_candidate_payload() -> dict[
    str,
    object,
]:
    return {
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
                            "required behavior."
                        ),
                    },
                    {
                        "covers": [
                            "ACC-2",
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
                            "Exercise an invalid "
                            "or conflicting path."
                        ),
                    },
                ]
            }
        },
    }


def _valid_candidate() -> CandidateAuditPlan:
    return parse_candidate_audit_plan(
        _valid_candidate_payload()
    )


def _issue_types(
    error: AuditPlanValidationError,
) -> set[str]:
    return {
        issue.type
        for issue in error.issues
    }


def test_candidate_rejects_controller_owned_identity_fields(
) -> None:
    payload = _valid_candidate_payload()

    payload["task_id"] = "forged"
    payload["audit_cycle"] = 99
    payload[
        "requirement_revision_id"
    ] = "REQREV-999999"
    payload[
        "project_snapshot_id"
    ] = "SNAP-999999"

    with pytest.raises(
        AuditPlanSchemaError,
        match="extra",
    ):
        parse_candidate_audit_plan(
            payload
        )


def test_candidate_rejects_model_supplied_check_id(
) -> None:
    payload = _valid_candidate_payload()

    requirements = payload[
        "requirements"
    ]
    assert isinstance(
        requirements,
        dict,
    )

    requirement_plan = requirements[
        "REQ-001"
    ]
    assert isinstance(
        requirement_plan,
        dict,
    )

    checks = requirement_plan[
        "checks"
    ]
    assert isinstance(
        checks,
        list,
    )

    first = checks[0]
    assert isinstance(
        first,
        dict,
    )

    first["check_id"] = (
        "CHK-999999"
    )

    with pytest.raises(
        AuditPlanSchemaError,
        match="check_id",
    ):
        parse_candidate_audit_plan(
            payload
        )


@pytest.mark.parametrize(
    "verification",
    [
        "auto",
        "hybrid",
    ],
)
def test_automated_requirement_requires_phase_a_plan(
    tmp_path: Path,
    verification: str,
) -> None:
    _, task = _setup_cycle(
        tmp_path,
        verification=verification,
    )

    candidate = (
        parse_candidate_audit_plan(
            {
                "schema_version": 1,
                "requirements": {},
            }
        )
    )

    with pytest.raises(
        AuditPlanValidationError,
    ) as raised:
        create_audit_plan(
            task_id="task-1",
            task_directory=task,
            audit_cycle=1,
            candidate=candidate,
        )

    assert (
        "missing_requirement_plan"
        in _issue_types(
            raised.value
        )
    )


def test_manual_requirement_does_not_require_phase_a_checks(
    tmp_path: Path,
) -> None:
    _, task = _setup_cycle(
        tmp_path,
        verification="manual",
    )

    candidate = (
        parse_candidate_audit_plan(
            {
                "schema_version": 1,
                "requirements": {},
            }
        )
    )

    plan = create_audit_plan(
        task_id="task-1",
        task_directory=task,
        audit_cycle=1,
        candidate=candidate,
    )

    assert plan.requirements == {}


def test_unknown_requirement_is_rejected(
    tmp_path: Path,
) -> None:
    _, task = _setup_cycle(
        tmp_path
    )

    payload = _valid_candidate_payload()

    requirements = payload[
        "requirements"
    ]
    assert isinstance(
        requirements,
        dict,
    )

    requirements[
        "REQ-UNKNOWN"
    ] = requirements.pop(
        "REQ-001"
    )

    candidate = (
        parse_candidate_audit_plan(
            payload
        )
    )

    with pytest.raises(
        AuditPlanValidationError,
    ) as raised:
        create_audit_plan(
            task_id="task-1",
            task_directory=task,
            audit_cycle=1,
            candidate=candidate,
        )

    assert (
        "unknown_requirement"
        in _issue_types(
            raised.value
        )
    )


def test_unknown_clause_reference_is_rejected(
    tmp_path: Path,
) -> None:
    _, task = _setup_cycle(
        tmp_path
    )

    payload = _valid_candidate_payload()

    requirements = payload[
        "requirements"
    ]
    assert isinstance(
        requirements,
        dict,
    )

    requirement_plan = requirements[
        "REQ-001"
    ]
    assert isinstance(
        requirement_plan,
        dict,
    )

    checks = requirement_plan[
        "checks"
    ]
    assert isinstance(
        checks,
        list,
    )

    first = checks[0]
    assert isinstance(
        first,
        dict,
    )

    covers = first[
        "covers"
    ]
    assert isinstance(
        covers,
        list,
    )

    covers.append(
        "ACC-999"
    )

    candidate = (
        parse_candidate_audit_plan(
            payload
        )
    )

    with pytest.raises(
        AuditPlanValidationError,
    ) as raised:
        create_audit_plan(
            task_id="task-1",
            task_directory=task,
            audit_cycle=1,
            candidate=candidate,
        )

    issues = raised.value.issues

    assert any(
        issue.type
        == "invalid_clause_reference"
        and issue.clauses
        == ("ACC-999",)
        and issue.field_name
        == "covers"
        for issue in issues
    )


@pytest.mark.parametrize(
    (
        "field_name",
        "wrong_ref",
    ),
    [
        (
            "covers",
            "PRE-1",
        ),
        (
            "applies_preconditions",
            "ACC-1",
        ),
        (
            "verification_constraints",
            "FAIL-1",
        ),
    ],
)
def test_existing_clause_in_wrong_field_is_rejected(
    tmp_path: Path,
    field_name: str,
    wrong_ref: str,
) -> None:
    _, task = _setup_cycle(
        tmp_path
    )

    payload = _valid_candidate_payload()

    requirements = payload[
        "requirements"
    ]
    assert isinstance(
        requirements,
        dict,
    )

    requirement_plan = requirements[
        "REQ-001"
    ]
    assert isinstance(
        requirement_plan,
        dict,
    )

    checks = requirement_plan[
        "checks"
    ]
    assert isinstance(
        checks,
        list,
    )

    first = checks[0]
    assert isinstance(
        first,
        dict,
    )

    refs = first[
        field_name
    ]
    assert isinstance(
        refs,
        list,
    )

    refs.append(
        wrong_ref
    )

    candidate = (
        parse_candidate_audit_plan(
            payload
        )
    )

    with pytest.raises(
        AuditPlanValidationError,
    ) as raised:
        create_audit_plan(
            task_id="task-1",
            task_directory=task,
            audit_cycle=1,
            candidate=candidate,
        )

    assert any(
        issue.type
        == "wrong_clause_field"
        and issue.field_name
        == field_name
        and wrong_ref
        in issue.clauses
        for issue in (
            raised.value.issues
        )
    )


def test_missing_req_acc_fail_coverage_is_rejected(
    tmp_path: Path,
) -> None:
    _, task = _setup_cycle(
        tmp_path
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
                                ],
                                "applies_preconditions": [],
                                "verification_constraints": [],
                                "role": "challenge",
                                "preferred_method": (
                                    "test_execution"
                                ),
                                "intent": (
                                    "Challenge the "
                                    "primary behavior."
                                ),
                            }
                        ]
                    }
                },
            }
        )
    )

    with pytest.raises(
        AuditPlanValidationError,
    ) as raised:
        create_audit_plan(
            task_id="task-1",
            task_directory=task,
            audit_cycle=1,
            candidate=candidate,
        )

    matching = [
        issue
        for issue in (
            raised.value.issues
        )
        if (
            issue.type
            == "missing_clause_coverage"
        )
    ]

    assert len(matching) == 1

    assert matching[0].clauses == (
        "ACC-1",
        "ACC-2",
        "FAIL-1",
    )


def test_missing_challenge_is_rejected(
    tmp_path: Path,
) -> None:
    _, task = _setup_cycle(
        tmp_path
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
                                    "ACC-2",
                                    "FAIL-1",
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
                                    "Exercise all "
                                    "required clauses."
                                ),
                            }
                        ]
                    }
                },
            }
        )
    )

    with pytest.raises(
        AuditPlanValidationError,
    ) as raised:
        create_audit_plan(
            task_id="task-1",
            task_directory=task,
            audit_cycle=1,
            candidate=candidate,
        )

    assert (
        "missing_challenge"
        in _issue_types(
            raised.value
        )
    )


def test_controller_assigns_ids_and_binds_audit_context(
    tmp_path: Path,
) -> None:
    _, task = _setup_cycle(
        tmp_path
    )

    plan = create_audit_plan(
        task_id="task-1",
        task_directory=task,
        audit_cycle=1,
        candidate=_valid_candidate(),
    )

    assert plan.task_id == "task-1"
    assert plan.audit_cycle == 1

    assert (
        plan.requirement_revision_id
        == "REQREV-000001"
    )
    assert (
        plan.project_snapshot_id
        == "SNAP-000001"
    )

    checks = (
        plan.requirements[
            "REQ-001"
        ].checks
    )

    assert [
        check.check_id
        for check in checks
    ] == [
        "CHK-000001",
        "CHK-000002",
    ]

    persisted = json.loads(
        audit_plan_path(
            task,
            1,
        ).read_text(
            encoding="utf-8"
        )
    )

    assert persisted[
        "audit_cycle"
    ] == 1

    assert (
        persisted[
            "requirement_revision_id"
        ]
        == "REQREV-000001"
    )

    assert (
        persisted[
            "project_snapshot_id"
        ]
        == "SNAP-000001"
    )


def test_audit_plan_is_immutable_for_cycle(
    tmp_path: Path,
) -> None:
    _, task = _setup_cycle(
        tmp_path
    )

    candidate = _valid_candidate()

    create_audit_plan(
        task_id="task-1",
        task_directory=task,
        audit_cycle=1,
        candidate=candidate,
    )

    with pytest.raises(
        AuditPlanImmutableError,
        match="immutable",
    ):
        create_audit_plan(
            task_id="task-1",
            task_directory=task,
            audit_cycle=1,
            candidate=candidate,
        )


def test_load_rejects_audit_context_identity_tampering(
    tmp_path: Path,
) -> None:
    _, task = _setup_cycle(
        tmp_path
    )

    create_audit_plan(
        task_id="task-1",
        task_directory=task,
        audit_cycle=1,
        candidate=_valid_candidate(),
    )

    path = audit_plan_path(
        task,
        1,
    )

    payload = json.loads(
        path.read_text(
            encoding="utf-8"
        )
    )

    payload[
        "project_snapshot_id"
    ] = "SNAP-999999"

    path.write_text(
        json.dumps(
            payload,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    with pytest.raises(
        AuditPlanValidationError,
    ) as raised:
        load_audit_plan(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
        )

    assert any(
        issue.type
        == "audit_context_mismatch"
        and issue.field_name
        == "project_snapshot_id"
        for issue in (
            raised.value.issues
        )
    )


def test_load_rejects_check_id_tampering(
    tmp_path: Path,
) -> None:
    _, task = _setup_cycle(
        tmp_path
    )

    create_audit_plan(
        task_id="task-1",
        task_directory=task,
        audit_cycle=1,
        candidate=_valid_candidate(),
    )

    path = audit_plan_path(
        task,
        1,
    )

    payload = json.loads(
        path.read_text(
            encoding="utf-8"
        )
    )

    payload[
        "requirements"
    ][
        "REQ-001"
    ][
        "checks"
    ][0][
        "check_id"
    ] = "CHK-000009"

    path.write_text(
        json.dumps(
            payload,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    with pytest.raises(
        AuditPlanValidationError,
    ) as raised:
        load_audit_plan(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
        )

    assert any(
        issue.type
        == "check_id_mismatch"
        and issue.expected
        == "CHK-000001"
        and issue.actual
        == "CHK-000009"
        for issue in (
            raised.value.issues
        )
    )

def test_load_rejects_task_id_tampering(
    tmp_path: Path,
) -> None:
    _, task = _setup_cycle(
        tmp_path
    )

    create_audit_plan(
        task_id="task-1",
        task_directory=task,
        audit_cycle=1,
        candidate=_valid_candidate(),
    )

    path = audit_plan_path(
        task,
        1,
    )

    payload = json.loads(
        path.read_text(
            encoding="utf-8"
        )
    )

    payload["task_id"] = "forged-task"

    path.write_text(
        json.dumps(
            payload,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    with pytest.raises(
        AuditPlanValidationError,
    ) as raised:
        load_audit_plan(
            task_directory=task,
            audit_cycle=1,
            expected_task_id="task-1",
        )

    assert any(
        issue.type
        == "task_id_mismatch"
        and issue.field_name
        == "task_id"
        and issue.expected
        == "task-1"
        and issue.actual
        == "forged-task"
        for issue in (
            raised.value.issues
        )
    )

