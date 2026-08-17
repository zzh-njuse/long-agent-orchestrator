"""Focused tests for the isolated Phase B provider-schema hardening module.

The hardener is the provider representation layer: it derives the
StructuredOutput schema from the strict Pydantic protocol, removes
Controller-owned constant echoes, injects provider-enforced structural
constraints, and fails loudly when the Pydantic schema layout drifts so
that a constraint would silently stop applying.
"""

from __future__ import annotations

import copy
from typing import Any, cast

import pytest

import long_agent_orchestrator.phase_b_provider_schema as provider_module
from long_agent_orchestrator.phase_b_protocol import (
    SCHEMA_VERSION,
    CandidatePhaseBTurn,
    PhaseBProtocolSchemaError,
    parse_candidate_phase_b_turn,
)
from long_agent_orchestrator.phase_b_provider_schema import (
    _verify_provider_hardening,
    candidate_phase_b_turn_provider_json_schema,
)


def _definition(
    schema: dict[str, Any],
    model_name: str,
) -> dict[str, Any]:
    definitions = schema["$defs"]
    assert isinstance(definitions, dict)

    definition = definitions[model_name]
    assert isinstance(definition, dict)

    return definition


def _field(
    schema: dict[str, Any],
    model_name: str,
    field_name: str,
) -> dict[str, Any]:
    definition = (
        schema
        if model_name == "CandidatePhaseBTurn"
        else _definition(schema, model_name)
    )

    properties = definition["properties"]
    assert isinstance(properties, dict)

    field_schema = properties[field_name]
    assert isinstance(field_schema, dict)

    return field_schema


def _string_branch(
    field_schema: dict[str, Any],
) -> dict[str, Any]:
    if field_schema.get("type") == "string":
        return field_schema

    branches = field_schema.get(
        "anyOf",
        field_schema.get("oneOf"),
    )
    assert isinstance(branches, list)

    for branch in branches:
        if (
            isinstance(branch, dict)
            and branch.get("type") == "string"
        ):
            return cast(
                dict[str, Any],
                branch,
            )

    raise AssertionError(
        "string branch not found"
    )


def test_provider_schema_omits_controller_owned_schema_version() -> None:
    schema = (
        candidate_phase_b_turn_provider_json_schema()
    )

    properties = schema["properties"]
    assert isinstance(properties, dict)

    assert (
        "schema_version"
        not in properties
    )

    for field_schema in properties.values():
        assert isinstance(field_schema, dict)
        assert "const" not in field_schema

    assert (
        "schema_version"
        not in schema.get(
            "required",
            [],
        )
    )


def test_omitted_schema_version_refills_from_strict_default() -> None:
    turn = parse_candidate_phase_b_turn(
        {
            "phase_complete": True,
        }
    )

    assert (
        turn.schema_version
        == SCHEMA_VERSION
    )

    with pytest.raises(
        PhaseBProtocolSchemaError
    ):
        parse_candidate_phase_b_turn(
            {
                "schema_version": 2,
                "phase_complete": True,
            }
        )


def test_provider_schema_applies_every_batch_limit() -> None:
    schema = (
        candidate_phase_b_turn_provider_json_schema()
    )

    for field_name, expected in (
        provider_module
        ._PROVIDER_BATCH_LIMITS
    ):
        field_schema = _field(
            schema,
            "CandidatePhaseBTurn",
            field_name,
        )

        assert (
            field_schema["type"]
            == "array"
        )
        assert (
            field_schema["maxItems"]
            == expected
        )


def test_provider_schema_applies_every_string_pattern() -> None:
    schema = (
        candidate_phase_b_turn_provider_json_schema()
    )

    for (
        model_name,
        field_name,
        pattern,
    ) in (
        provider_module
        ._PROVIDER_STRING_PATTERNS
    ):
        field_schema = _field(
            schema,
            model_name,
            field_name,
        )

        assert (
            _string_branch(
                field_schema
            )["pattern"]
            == pattern
        )


def test_provider_schema_applies_every_array_rule() -> None:
    schema = (
        candidate_phase_b_turn_provider_json_schema()
    )

    for (
        model_name,
        field_name,
        item_pattern,
        unique,
    ) in (
        provider_module
        ._PROVIDER_ARRAY_RULES
    ):
        field_schema = _field(
            schema,
            model_name,
            field_name,
        )

        assert (
            field_schema["type"]
            == "array"
        )

        if unique:
            assert (
                field_schema[
                    "uniqueItems"
                ]
                is True
            )
        else:
            assert (
                "uniqueItems"
                not in field_schema
            )

        items = field_schema["items"]
        assert isinstance(items, dict)

        if item_pattern is None:
            assert (
                "pattern"
                not in items
            )
        else:
            assert (
                items["pattern"]
                == item_pattern
            )


def test_verification_pass_raises_when_a_rule_is_missing() -> None:
    schema = (
        candidate_phase_b_turn_provider_json_schema()
    )

    damaged = copy.deepcopy(
        schema
    )

    observation = _definition(
        damaged,
        "CandidateTaskAuditorObservation",
    )
    observation["properties"][
        "check_id"
    ].pop("pattern", None)

    with pytest.raises(
        RuntimeError,
        match="missing pattern",
    ):
        _verify_provider_hardening(
            damaged
        )


def test_verification_pass_raises_when_an_echo_returns() -> None:
    schema = (
        candidate_phase_b_turn_provider_json_schema()
    )

    damaged = copy.deepcopy(
        schema
    )
    damaged["properties"][
        "schema_version"
    ] = {"type": "integer"}

    with pytest.raises(
        RuntimeError,
        match="still exposes",
    ):
        _verify_provider_hardening(
            damaged
        )


def test_construction_fails_loudly_on_unexpected_pydantic_shape() -> None:
    original = (
        CandidatePhaseBTurn
        .model_json_schema
    )

    def broken_schema() -> dict[str, Any]:
        schema = original()
        # Simulate a future layout change: the root properties vanish
        # behind an unexpected node shape.
        schema["properties"] = cast(
            Any,
            [],
        )
        return schema

    with pytest.raises(RuntimeError):
        provider_module._strip_controller_owned_root_echoes(
            broken_schema()
        )

    def missing_definitions() -> dict[str, Any]:
        schema = original()
        del schema["$defs"]
        return schema

    with pytest.raises(RuntimeError):
        provider_module._verify_provider_hardening(
            missing_definitions()
        )


def test_construction_fails_loudly_when_echo_becomes_required() -> None:
    schema = (
        CandidatePhaseBTurn
        .model_json_schema()
    )
    schema["required"] = [
        *schema.get(
            "required",
            [],
        ),
        "schema_version",
    ]

    with pytest.raises(
        RuntimeError,
        match="must stay optional",
    ):
        provider_module._strip_controller_owned_root_echoes(
            schema
        )


def test_provider_rules_mirror_runtime_batch_limits() -> None:
    from long_agent_orchestrator.phase_b_protocol import (
        PHASE_B_MAX_ADD_CHECK_PROPOSALS,
        PHASE_B_MAX_CHECK_RESULT_PROPOSALS,
        PHASE_B_MAX_EXECUTION_REQUESTS,
        PHASE_B_MAX_OBSERVATIONS,
    )

    schema = (
        candidate_phase_b_turn_provider_json_schema()
    )

    runtime_limits = {
        "add_check_proposals": (
            PHASE_B_MAX_ADD_CHECK_PROPOSALS
        ),
        "observations": (
            PHASE_B_MAX_OBSERVATIONS
        ),
        "execution_requests": (
            PHASE_B_MAX_EXECUTION_REQUESTS
        ),
        "check_result_proposals": (
            PHASE_B_MAX_CHECK_RESULT_PROPOSALS
        ),
    }

    for (
        field_name,
        max_items,
    ) in (
        provider_module
        ._PROVIDER_BATCH_LIMITS
    ):
        # The provider-enforced limit is the same constant the
        # Controller-enforced preflight uses authoritatively.
        assert (
            runtime_limits[
                field_name
            ]
            == max_items
        )

        assert (
            _field(
                schema,
                "CandidatePhaseBTurn",
                field_name,
            )["maxItems"]
            == max_items
        )


def test_provider_schema_introduces_no_new_mechanical_branches() -> None:
    schema = (
        candidate_phase_b_turn_provider_json_schema()
    )

    root_properties = schema[
        "properties"
    ]
    assert isinstance(
        root_properties,
        dict,
    )

    assert set(
        root_properties
    ) == {
        "add_check_proposals",
        "observations",
        "execution_requests",
        "check_result_proposals",
        "phase_complete",
    }

    assert (
        schema[
            "additionalProperties"
        ]
        is False
    )

    # No root-level anyOf/oneOf branch discipline was introduced for
    # mechanical representation.
    assert (
        "anyOf" not in schema
    )
    assert (
        "oneOf" not in schema
    )

    # Semantic selection references stay model-owned and available.
    proposal = _definition(
        schema,
        "CandidateCheckResultProposal",
    )
    proposal_properties = (
        proposal["properties"]
    )
    assert isinstance(
        proposal_properties,
        dict,
    )

    assert (
        "check_id"
        in proposal_properties
    )
    assert (
        "evidence_ids"
        in proposal_properties
    )
    assert (
        "execution_id"
        in proposal_properties
    )
    assert (
        "related_check_ids"
        in proposal_properties
    )
