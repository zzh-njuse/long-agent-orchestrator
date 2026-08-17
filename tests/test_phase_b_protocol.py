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



def test_empty_non_terminal_turn_is_structurally_valid(
) -> None:
    turn = parse_candidate_phase_b_turn(
        {
            "schema_version": 1,
            "add_check_proposals": [],
            "observations": [],
            "execution_requests": [],
            "check_result_proposals": [],
            "phase_complete": False,
        }
    )

    assert turn.phase_complete is False


def test_terminal_turn_with_actions_is_structurally_valid(
) -> None:
    turn = parse_candidate_phase_b_turn(
        {
            "schema_version": 1,
            "add_check_proposals": [
                {
                    "requirement_id": "REQ-001",
                    "check_spec": _check_spec(),
                }
            ],
            "phase_complete": True,
        }
    )

    assert turn.phase_complete is True
    assert len(turn.add_check_proposals) == 1

def test_added_check_proposal_rejects_controller_owned_fields(
) -> None:
    forbidden_fields = {
        "check_id": "CHK-999999",
        "task_id": "task-1",
        "audit_cycle": 1,
        "requirement_revision_id": "REQREV-000001",
        "project_snapshot_id": "SNAP-000001",
        "origin": "phase_b_added",
        "evidence_id": "EVID-000001",
        "producer": "task_auditor",
    }

    for forbidden_field, value in forbidden_fields.items():
        payload = {
            "schema_version": 1,
            "add_check_proposals": [
                {
                    "requirement_id": "REQ-001",
                    "check_spec": _check_spec(),
                    forbidden_field: value,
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



def test_executed_result_without_evidence_is_structurally_valid(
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
                    "execution_id": None,
                    "outcome": "supports",
                    "evidence_ids": [],
                }
            ],
            "phase_complete": False,
        }
    )

    assert (
        turn.check_result_proposals[0].evidence_ids
        == ()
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



def test_nonexecuted_result_semantics_are_not_parser_rules(
) -> None:
    missing_reason = parse_candidate_phase_b_turn(
        {
            "schema_version": 1,
            "check_result_proposals": [
                {
                    "check_id": "CHK-000001",
                    "disposition": "not_applicable",
                    "disposition_reason": None,
                    "related_check_ids": [],
                    "execution_id": None,
                    "outcome": None,
                    "evidence_ids": [],
                }
            ],
            "phase_complete": False,
        }
    )

    has_outcome = parse_candidate_phase_b_turn(
        {
            "schema_version": 1,
            "check_result_proposals": [
                {
                    "check_id": "CHK-000001",
                    "disposition": "redundant",
                    "disposition_reason": (
                        "Equivalent Check exists."
                    ),
                    "related_check_ids": [],
                    "execution_id": None,
                    "outcome": "supports",
                    "evidence_ids": [],
                }
            ],
            "phase_complete": False,
        }
    )

    assert (
        missing_reason
        .check_result_proposals[0]
        .disposition_reason
        is None
    )
    assert (
        has_outcome
        .check_result_proposals[0]
        .outcome
        == "supports"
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



def test_executed_result_allows_nonblank_disposition_reason() -> None:
    from long_agent_orchestrator.phase_b_protocol import (
        CandidateCheckResultProposal,
    )

    result = CandidateCheckResultProposal.model_validate(
        {
            "check_id": "CHK-000001",
            "disposition": "executed",
            "disposition_reason": (
                "The attempted verification had a material "
                "environment limitation."
            ),
            "execution_id": None,
            "outcome": "inconclusive",
            "evidence_ids": ["EVID-000001"],
        }
    )

    assert result.disposition == "executed"
    assert result.disposition_reason is not None


def test_phase_b_observation_schema_rejects_human_observation() -> None:
    import pytest
    from pydantic import ValidationError

    from long_agent_orchestrator.phase_b_protocol import (
        CandidateTaskAuditorObservation,
    )

    with pytest.raises(ValidationError):
        CandidateTaskAuditorObservation.model_validate(
            {
                "check_id": "CHK-000001",
                "evidence_type": "human_observation",
                "result": "supports",
                "summary": "not valid Phase B Auditor evidence",
            }
        )


def test_provider_schema_exposes_local_structural_constraints(
) -> None:
    from long_agent_orchestrator.phase_b_protocol import (
        candidate_phase_b_turn_json_schema,
    )

    schema = (
        candidate_phase_b_turn_json_schema()
    )
    definitions = schema["$defs"]

    assert isinstance(
        definitions,
        dict,
    )

    def field(
        model: str,
        name: str,
    ) -> dict[str, object]:
        definition = definitions[model]
        assert isinstance(
            definition,
            dict,
        )

        properties = definition[
            "properties"
        ]
        assert isinstance(
            properties,
            dict,
        )

        value = properties[name]
        assert isinstance(
            value,
            dict,
        )

        return value

    def string_branch(
        value: dict[str, object],
    ) -> dict[str, object]:
        if value.get("type") == "string":
            return value

        branches = value.get(
            "anyOf",
            value.get("oneOf"),
        )
        assert isinstance(
            branches,
            list,
        )

        for branch in branches:
            if (
                isinstance(branch, dict)
                and branch.get("type")
                == "string"
            ):
                return branch

        raise AssertionError(
            "string branch not found"
        )

    root_properties = schema[
        "properties"
    ]
    assert isinstance(
        root_properties,
        dict,
    )

    # schema_version is a Controller-owned constant: the provider-facing
    # schema omits it entirely instead of pinning it with const.
    assert (
        "schema_version"
        not in root_properties
    )
    assert (
        "schema_version"
        not in schema.get(
            "required",
            [],
        )
    )

    assert (
        string_branch(
            field(
                "CandidateTaskAuditorObservation",
                "check_id",
            )
        )["pattern"]
        == r"^CHK-[0-9]{6}$"
    )

    assert (
        string_branch(
            field(
                "CandidateTaskAuditorObservation",
                "source_execution_id",
            )
        )["pattern"]
        == r"^EXEC-[0-9]{6}$"
    )

    assert (
        string_branch(
            field(
                "CandidateCheckResultProposal",
                "execution_id",
            )
        )["pattern"]
        == r"^EXEC-[0-9]{6}$"
    )

    related = field(
        "CandidateCheckResultProposal",
        "related_check_ids",
    )
    evidence = field(
        "CandidateCheckResultProposal",
        "evidence_ids",
    )
    artifacts = field(
        "CandidateTaskAuditorObservation",
        "artifacts",
    )

    assert related["uniqueItems"] is True
    assert evidence["uniqueItems"] is True
    assert artifacts["uniqueItems"] is True

    for name in (
        "covers",
        "applies_preconditions",
        "verification_constraints",
    ):
        assert (
            field(
                "CandidateCheckSpec",
                name,
            )["uniqueItems"]
            is True
        )

    for model, name in (
        (
            "CandidateTaskAuditorObservation",
            "summary",
        ),
        (
            "CandidateControlledExecutionRequest",
            "request",
        ),
        (
            "CandidateCheckResultProposal",
            "disposition_reason",
        ),
        (
            "CandidateCheckSpec",
            "intent",
        ),
    ):
        assert (
            string_branch(
                field(
                    model,
                    name,
                )
            ).get("pattern")
            == r"\S"
        )



def test_provider_schema_bounds_phase_b_action_batches() -> None:
    from long_agent_orchestrator.phase_b_protocol import (
        candidate_phase_b_turn_json_schema,
    )

    schema = candidate_phase_b_turn_json_schema()
    properties = schema["properties"]

    assert (
        properties["add_check_proposals"]["maxItems"]
        == 2
    )
    assert (
        properties["observations"]["maxItems"]
        == 8
    )
    assert (
        properties["execution_requests"]["maxItems"]
        == 4
    )
    assert (
        properties["check_result_proposals"]["maxItems"]
        == 10
    )

def test_local_candidate_parser_preserves_legacy_oversized_batch_compatibility(
) -> None:
    observation = {
        "check_id": "CHK-000001",
        "evidence_type": "static_inspection",
        "result": "supports",
        "summary": "Historical static inspection evidence.",
        "artifacts": [
            "src/example.py",
        ],
    }

    turn = parse_candidate_phase_b_turn(
        {
            "schema_version": 1,
            "observations": [
                observation
                for _ in range(19)
            ],
            "phase_complete": False,
        }
    )

    assert len(turn.observations) == 19
