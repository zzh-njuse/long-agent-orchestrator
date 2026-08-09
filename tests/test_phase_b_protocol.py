"""Candidate Phase B Auditor interaction protocol tests."""

from __future__ import annotations

import pytest

from long_agent_orchestrator.phase_b_protocol import (
    PhaseBProtocolSchemaError,
    candidate_phase_b_turn_json_schema,
    parse_candidate_phase_b_turn,
)


def _check_spec() -> dict[
    str,
    object,
]:
    return {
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
        "role": "challenge",
        "preferred_method": (
            "runtime_interaction"
        ),
        "intent": (
            "Exercise an implementation-"
            "discovered integration risk."
        ),
    }


def test_candidate_turn_accepts_all_non_authoritative_action_types(
) -> None:
    turn = parse_candidate_phase_b_turn(
        {
            "schema_version": 1,
            "add_check_proposals": [
                {
                    "requirement_id": (
                        "REQ-001"
                    ),
                    "check_spec": (
                        _check_spec()
                    ),
                }
            ],
            "observations": [
                {
                    "check_id": (
                        "CHK-000001"
                    ),
                    "evidence_type": (
                        "static_inspection"
                    ),
                    "result": "supports",
                    "summary": (
                        "The inspected integration "
                        "path is connected."
                    ),
                    "details": {
                        "source": (
                            "src/example.py"
                        )
                    },
                }
            ],
            "execution_requests": [
                {
                    "check_id": (
                        "CHK-000002"
                    ),
                    "requested_method": (
                        "test_execution"
                    ),
                    "request": (
                        "Run the focused regression "
                        "for the public behavior."
                    ),
                    "argv": [
                        "uv",
                        "run",
                        "pytest",
                        "-q",
                        "tests/test_public_behavior.py",
                    ],
                }
            ],
            "check_result_proposals": [
                {
                    "check_id": (
                        "CHK-000003"
                    ),
                    "disposition": (
                        "superseded"
                    ),
                    "disposition_reason": (
                        "A stronger current-cycle "
                        "Check covers this path."
                    ),
                    "related_check_ids": [
                        "CHK-000004"
                    ],
                    "outcome": None,
                    "evidence_ids": [],
                }
            ],
            "phase_complete": False,
        }
    )

    assert len(
        turn.add_check_proposals
    ) == 1

    assert len(
        turn.observations
    ) == 1

    assert len(
        turn.execution_requests
    ) == 1

    assert len(
        turn.check_result_proposals
    ) == 1


def test_terminal_turn_is_action_free(
) -> None:
    turn = parse_candidate_phase_b_turn(
        {
            "schema_version": 1,
            "add_check_proposals": [],
            "observations": [],
            "execution_requests": [],
            "check_result_proposals": [],
            "phase_complete": True,
        }
    )

    assert turn.phase_complete is True


def test_empty_non_terminal_turn_is_invalid(
) -> None:
    with pytest.raises(
        PhaseBProtocolSchemaError,
        match="must contain at least one action",
    ):
        parse_candidate_phase_b_turn(
            {
                "schema_version": 1,
                "add_check_proposals": [],
                "observations": [],
                "execution_requests": [],
                "check_result_proposals": [],
                "phase_complete": False,
            }
        )


def test_terminal_turn_cannot_hide_actions(
) -> None:
    with pytest.raises(
        PhaseBProtocolSchemaError,
        match="action-free terminal turn",
    ):
        parse_candidate_phase_b_turn(
            {
                "schema_version": 1,
                "add_check_proposals": [
                    {
                        "requirement_id": (
                            "REQ-001"
                        ),
                        "check_spec": (
                            _check_spec()
                        ),
                    }
                ],
                "phase_complete": True,
            }
        )


@pytest.mark.parametrize(
    "forbidden_field,value",
    [
        (
            "check_id",
            "CHK-999999",
        ),
        (
            "task_id",
            "task-1",
        ),
        (
            "audit_cycle",
            1,
        ),
        (
            "requirement_revision_id",
            "REQREV-000001",
        ),
        (
            "project_snapshot_id",
            "SNAP-000001",
        ),
        (
            "origin",
            "phase_b_added",
        ),
    ],
)
def test_added_check_proposal_rejects_controller_owned_fields(
    forbidden_field: str,
    value: object,
) -> None:
    proposal: dict[
        str,
        object,
    ] = {
        "requirement_id": (
            "REQ-001"
        ),
        "check_spec": (
            _check_spec()
        ),
        forbidden_field: value,
    }

    with pytest.raises(
        PhaseBProtocolSchemaError,
    ):
        parse_candidate_phase_b_turn(
            {
                "schema_version": 1,
                "add_check_proposals": [
                    proposal
                ],
                "phase_complete": False,
            }
        )


@pytest.mark.parametrize(
    "forbidden_field,value",
    [
        (
            "evidence_id",
            "EVID-000999",
        ),
        (
            "producer",
            "task_auditor",
        ),
        (
            "created_at",
            "2026-08-03T00:00:00Z",
        ),
        (
            "requirement_id",
            "REQ-001",
        ),
        (
            "requirement_revision_id",
            "REQREV-000001",
        ),
        (
            "project_snapshot_id",
            "SNAP-000001",
        ),
        (
            "audit_cycle",
            1,
        ),
    ],
)
def test_observation_rejects_controller_owned_evidence_fields(
    forbidden_field: str,
    value: object,
) -> None:
    observation: dict[
        str,
        object,
    ] = {
        "check_id": (
            "CHK-000001"
        ),
        "evidence_type": (
            "static_inspection"
        ),
        "result": "supports",
        "summary": (
            "Observed source behavior."
        ),
        "details": {},
        forbidden_field: value,
    }

    with pytest.raises(
        PhaseBProtocolSchemaError,
    ):
        parse_candidate_phase_b_turn(
            {
                "schema_version": 1,
                "observations": [
                    observation
                ],
                "phase_complete": False,
            }
        )


def test_execution_request_cannot_request_static_inspection(
) -> None:
    with pytest.raises(
        PhaseBProtocolSchemaError,
    ):
        parse_candidate_phase_b_turn(
            {
                "schema_version": 1,
                "execution_requests": [
                    {
                        "check_id": (
                            "CHK-000001"
                        ),
                        "requested_method": (
                            "static_inspection"
                        ),
                        "request": (
                            "Inspect the source."
                        ),
                        "argv": [
                            "pytest",
                            "-q",
                        ],
                    }
                ],
                "phase_complete": False,
            }
        )


def test_execution_request_contains_no_shell_command_surface(
) -> None:
    with pytest.raises(
        PhaseBProtocolSchemaError,
    ):
        parse_candidate_phase_b_turn(
            {
                "schema_version": 1,
                "execution_requests": [
                    {
                        "check_id": (
                            "CHK-000001"
                        ),
                        "requested_method": (
                            "test_execution"
                        ),
                        "request": (
                            "Run the focused test."
                        ),
                        "argv": [
                            "pytest",
                            "-q",
                        ],
                        "command": (
                            "rm -rf ."
                        ),
                    }
                ],
                "phase_complete": False,
            }
        )


def test_executed_result_requires_controller_assigned_evidence(
) -> None:
    with pytest.raises(
        PhaseBProtocolSchemaError,
        match=(
            "requires at least one "
            "Controller-assigned Evidence ID"
        ),
    ):
        parse_candidate_phase_b_turn(
            {
                "schema_version": 1,
                "check_result_proposals": [
                    {
                        "check_id": (
                            "CHK-000001"
                        ),
                        "disposition": (
                            "executed"
                        ),
                        "disposition_reason": None,
                        "related_check_ids": [],
                "execution_id": (
                    "EXEC-000001"
                ),
                        "outcome": "supports",
                        "evidence_ids": [],
                    }
                ],
                "phase_complete": False,
            }
        )


def test_executed_result_accepts_existing_evidence_ids(
) -> None:
    turn = parse_candidate_phase_b_turn(
        {
            "schema_version": 1,
            "check_result_proposals": [
                {
                    "check_id": (
                        "CHK-000001"
                    ),
                    "disposition": (
                        "executed"
                    ),
                    "disposition_reason": None,
                    "related_check_ids": [],
                "execution_id": (
                    "EXEC-000001"
                ),
                    "outcome": (
                        "contradicts"
                    ),
                    "evidence_ids": [
                        "EVID-000041"
                    ],
                }
            ],
            "phase_complete": False,
        }
    )

    proposal = (
        turn
        .check_result_proposals[
            0
        ]
    )

    assert (
        proposal.evidence_ids
        == (
            "EVID-000041",
        )
    )


def test_nonexecuted_result_requires_reason_and_no_outcome(
) -> None:
    with pytest.raises(
        PhaseBProtocolSchemaError,
    ):
        parse_candidate_phase_b_turn(
            {
                "schema_version": 1,
                "check_result_proposals": [
                    {
                        "check_id": (
                            "CHK-000001"
                        ),
                        "disposition": (
                            "not_applicable"
                        ),
                        "disposition_reason": None,
                        "related_check_ids": [],
                        "outcome": None,
                        "evidence_ids": [],
                    }
                ],
                "phase_complete": False,
            }
        )

    with pytest.raises(
        PhaseBProtocolSchemaError,
    ):
        parse_candidate_phase_b_turn(
            {
                "schema_version": 1,
                "check_result_proposals": [
                    {
                        "check_id": (
                            "CHK-000001"
                        ),
                        "disposition": (
                            "redundant"
                        ),
                        "disposition_reason": (
                            "Equivalent Check exists."
                        ),
                        "related_check_ids": [
                            "CHK-000002"
                        ],
                        "outcome": (
                            "supports"
                        ),
                        "evidence_ids": [],
                    }
                ],
                "phase_complete": False,
            }
        )


def test_json_schema_exposes_candidate_actions_without_authoritative_creation(
) -> None:
    schema = (
        candidate_phase_b_turn_json_schema()
    )

    rendered = str(
        schema
    )

    assert (
        "add_check_proposals"
        in rendered
    )
    assert (
        "observations"
        in rendered
    )
    assert (
        "execution_requests"
        in rendered
    )
    assert (
        "check_result_proposals"
        in rendered
    )

def test_observation_details_must_be_json_compatible(
) -> None:
    with pytest.raises(
        PhaseBProtocolSchemaError,
    ):
        parse_candidate_phase_b_turn(
            {
                "schema_version": 1,
                "observations": [
                    {
                        "check_id": (
                            "CHK-000001"
                        ),
                        "evidence_type": (
                            "static_inspection"
                        ),
                        "result": "supports",
                        "summary": (
                            "Observed source behavior."
                        ),
                        "details": {
                            "invalid": object(),
                        },
                        "artifacts": [],
                    }
                ],
                "phase_complete": False,
            }
        )


def test_observation_accepts_unique_nonblank_artifacts(
) -> None:
    turn = parse_candidate_phase_b_turn(
        {
            "schema_version": 1,
            "observations": [
                {
                    "check_id": (
                        "CHK-000001"
                    ),
                    "evidence_type": (
                        "static_inspection"
                    ),
                    "result": "supports",
                    "summary": (
                        "Observed source behavior."
                    ),
                    "details": {
                        "line": 42,
                    },
                    "artifacts": [
                        "src/example.py",
                        "logs/runtime.txt",
                    ],
                }
            ],
            "phase_complete": False,
        }
    )

    assert (
        turn.observations[0].artifacts
        == (
            "src/example.py",
            "logs/runtime.txt",
        )
    )


@pytest.mark.parametrize(
    "artifacts",
    [
        [
            "",
        ],
        [
            "src/example.py",
            "src/example.py",
        ],
    ],
)
def test_observation_rejects_invalid_artifacts(
    artifacts: list[str],
) -> None:
    with pytest.raises(
        PhaseBProtocolSchemaError,
    ):
        parse_candidate_phase_b_turn(
            {
                "schema_version": 1,
                "observations": [
                    {
                        "check_id": (
                            "CHK-000001"
                        ),
                        "evidence_type": (
                            "static_inspection"
                        ),
                        "result": "supports",
                        "summary": (
                            "Observed source behavior."
                        ),
                        "details": {},
                        "artifacts": artifacts,
                    }
                ],
                "phase_complete": False,
            }
        )


def test_execution_request_requires_structured_argv(
) -> None:
    with pytest.raises(
        PhaseBProtocolSchemaError,
    ):
        parse_candidate_phase_b_turn(
            {
                "schema_version": 1,
                "execution_requests": [
                    {
                        "check_id": (
                            "CHK-000001"
                        ),
                        "requested_method": (
                            "test_execution"
                        ),
                        "request": (
                            "Run the focused test."
                        ),
                    }
                ],
                "phase_complete": False,
            }
        )


def test_execution_request_accepts_command_argv_without_shell_string(
) -> None:
    turn = (
        parse_candidate_phase_b_turn(
            {
                "schema_version": 1,
                "execution_requests": [
                    {
                        "check_id": (
                            "CHK-000001"
                        ),
                        "requested_method": (
                            "test_execution"
                        ),
                        "executor": (
                            "command"
                        ),
                        "request": (
                            "Run the focused "
                            "Requirement test."
                        ),
                        "argv": [
                            "uv",
                            "run",
                            "pytest",
                            "-q",
                            (
                                "tests/"
                                "test_requirement.py"
                            ),
                        ],
                    }
                ],
                "phase_complete": False,
            }
        )
    )

    request = (
        turn.execution_requests[
            0
        ]
    )

    assert (
        request.executor
        == "command"
    )

    assert request.argv == (
        "uv",
        "run",
        "pytest",
        "-q",
        "tests/test_requirement.py",
    )


def test_execution_request_rejects_blank_argv_argument(
) -> None:
    with pytest.raises(
        PhaseBProtocolSchemaError,
    ):
        parse_candidate_phase_b_turn(
            {
                "schema_version": 1,
                "execution_requests": [
                    {
                        "check_id": (
                            "CHK-000001"
                        ),
                        "requested_method": (
                            "test_execution"
                        ),
                        "request": (
                            "Run a test."
                        ),
                        "argv": [
                            "pytest",
                            "   ",
                        ],
                    }
                ],
                "phase_complete": False,
            }
        )


def test_execution_request_rejects_controller_surface_fields(
) -> None:
    forbidden_fields = (
        (
            "cwd",
            "/tmp/example",
        ),
        (
            "timeout_seconds",
            999,
        ),
        (
            "environment",
            {
                "X": "Y",
            },
        ),
        (
            "command",
            "pytest -q",
        ),
    )

    for field_name, field_value in (
        forbidden_fields
    ):
        payload = {
            "schema_version": 1,
            "execution_requests": [
                {
                    "check_id": (
                        "CHK-000001"
                    ),
                    "requested_method": (
                        "test_execution"
                    ),
                    "request": (
                        "Run a test."
                    ),
                    "argv": [
                        "pytest",
                        "-q",
                    ],
                    field_name: (
                        field_value
                    ),
                }
            ],
            "phase_complete": False,
        }

        with pytest.raises(
            PhaseBProtocolSchemaError,
        ):
            parse_candidate_phase_b_turn(
                payload
            )


def test_executed_result_accepts_static_evidence_without_execution_id(
) -> None:
    turn = parse_candidate_phase_b_turn(
        {
            "schema_version": 1,
            "check_result_proposals": [
                {
                    "check_id": "CHK-000001",
                    "disposition": "executed",
                    "disposition_reason": None,
                    "related_check_ids": [],
                    "outcome": "supports",
                    "evidence_ids": [
                        "EVID-000001",
                    ],
                }
            ],
            "phase_complete": False,
        }
    )

    proposal = turn.check_result_proposals[0]

    assert proposal.execution_id is None
    assert proposal.outcome == "supports"
    assert proposal.evidence_ids == (
        "EVID-000001",
    )


def test_phase_b_schema_explains_static_result_execution_id(
) -> None:
    schema = candidate_phase_b_turn_json_schema()

    definitions = schema["$defs"]
    assert isinstance(definitions, dict)

    proposal_schema = definitions[
        "CandidateCheckResultProposal"
    ]
    assert isinstance(proposal_schema, dict)

    properties = proposal_schema["properties"]
    assert isinstance(properties, dict)

    execution_schema = properties["execution_id"]
    assert isinstance(execution_schema, dict)

    description = execution_schema.get(
        "description",
        "",
    )

    assert "static-inspection" in description
    assert "null" in description
