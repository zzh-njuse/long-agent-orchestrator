"""Final-verdict prompt contract tests for the semantic proposal boundary."""

from __future__ import annotations

import json
from collections.abc import Mapping
from types import SimpleNamespace
from typing import cast

from long_agent_orchestrator.audit_result_canonicalization import (
    SEMANTIC_SCHEMA_VERSION,
    parse_semantic_verdict_proposal,
    semantic_verdict_proposal_json_schema,
)
from long_agent_orchestrator.phase_b_audit_context import (
    PhaseBAuditContext,
)
from long_agent_orchestrator.phase_b_final_verdict_prompt import (
    build_phase_b_final_verdict_prompt,
)
from long_agent_orchestrator.requirement_contract_runtime import (
    ParsedRequirement,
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

        return (
            self.payload
        )


def _requirement(
    clause_refs: tuple[
        str,
        ...
    ],
) -> ParsedRequirement:
    return cast(
        ParsedRequirement,
        SimpleNamespace(
            requirement_id=(
                "REQ-001"
            ),
            required=True,
            verification="auto",
            clause_refs=(
                clause_refs
            ),
        ),
    )


def _evidence(
    evidence_id: str,
    *,
    result: str,
) -> object:
    payload = {
        "evidence_id": (
            evidence_id
        ),
        "requirement_id": (
            "REQ-001"
        ),
        "result": result,
        "summary": (
            "Synthetic summary."
        ),
    }

    return SimpleNamespace(
        evidence_id=(
            evidence_id
        ),
        requirement_id=(
            "REQ-001"
        ),
        result=result,
        model_dump=(
            lambda **_: (
                dict(
                    payload
                )
            )
        ),
    )


def _check(
    check_id: str,
    *,
    role: str,
) -> object:
    payload = {
        "check_id": (
            check_id
        ),
        "requirement_id": (
            "REQ-001"
        ),
        "disposition": (
            "executed"
        ),
        "check_spec": {
            "role": role,
        },
    }

    return SimpleNamespace(
        check_id=(
            check_id
        ),
        requirement_id=(
            "REQ-001"
        ),
        disposition=(
            "executed"
        ),
        check_spec=(
            SimpleNamespace(
                role=role,
            )
        ),
        model_dump=(
            lambda **_: (
                dict(
                    payload
                )
            )
        ),
    )


def _context(
    *,
    evidence: tuple[
        object,
        ...
    ] = (),
    checks: tuple[
        object,
        ...
    ] = (),
) -> PhaseBAuditContext:
    snapshot = SimpleNamespace(
        model_dump=(
            lambda **_: {
                "schema_version": 1,
                "project_snapshot_id": (
                    "SNAP-000001"
                ),
                "fingerprint": (
                    "sha256:"
                    + "a" * 64
                ),
                "files": [],
            }
        )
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
            frozen_requirements=(),
            project_snapshot=(
                snapshot
            ),
            audit_plan=(
                _Dumpable({})
            ),
            added_checks=(),
            evidence=evidence,
            check_results=(
                checks
            ),
            executions=(),
        ),
    )


def test_prompt_states_closed_identifier_contract_and_digest(
) -> None:
    prompt = (
        build_phase_b_final_verdict_prompt(
            context=(
                _context(
                    evidence=(
                        _evidence(
                            "EVID-000001",
                            result=(
                                "supports"
                            ),
                        ),
                        _evidence(
                            "EVID-000002",
                            result=(
                                "contradicts"
                            ),
                        ),
                    ),
                    checks=(
                        _check(
                            "CHK-000001",
                            role=(
                                "normal"
                            ),
                        ),
                        _check(
                            "CHK-000002",
                            role=(
                                "challenge"
                            ),
                        ),
                    ),
                )
            ),
            requirements={
                "REQ-001": (
                    _requirement(
                        (
                            "REQ",
                            "ACC-1",
                            "PRE-1",
                            "VC-1",
                        )
                    )
                ),
            },
        )
    )

    # Closed authoritative identity sets are shown per Requirement.
    assert (
        '"requirement_id": "REQ-001"'
        in prompt
    )

    assert (
        '"allowed_clause_ids": ['
        in prompt
    )

    assert (
        '"ACC-1"'
        in prompt
    )

    assert (
        '"allowed_precondition_ids": ['
        in prompt
    )

    assert (
        '"allowed_verification_constraint_ids": ['
        in prompt
    )

    assert (
        '"supports": ['
        in prompt
    )

    assert (
        '"contradicts": ['
        in prompt
    )

    assert (
        '"EVID-000002"'
        in prompt
    )

    # Identifier discipline is explicit.
    assert (
        "Never invent an identifier"
        in prompt
    )

    assert (
        "closed authoritative values"
        in prompt
    )

    # The worked example demonstrates the semantic proposal only.
    assert (
        "verdict_evidence_ids"
        in prompt
    )

    assert (
        "evidence_exclusions"
        in prompt
    )


def test_prompt_teaches_controller_owned_mechanics(
) -> None:
    prompt = (
        build_phase_b_final_verdict_prompt(
            context=(
                _context()
            ),
            requirements={},
        )
    )

    # The Controller compiles these; the model must not retype them.
    assert (
        "Never retype these"
        in prompt
    )

    assert (
        "challenge_check_ids"
        in prompt
    )

    assert (
        "precondition_usage"
        in prompt
    )


def test_prompt_correction_section_targets_semantic_proposal(
) -> None:
    prompt = (
        build_phase_b_final_verdict_prompt(
            context=(
                _context()
            ),
            requirements={},
            protocol_correction_feedback=(
                "- type: unknown_clause_support"
            ),
        )
    )

    assert (
        "semantic verdict proposal was rejected"
        in prompt
    )

    assert (
        "unknown_clause_support"
        in prompt
    )


def test_prompt_rejects_blank_correction_feedback(
) -> None:
    import pytest

    with pytest.raises(
        ValueError,
        match="blank",
    ):
        build_phase_b_final_verdict_prompt(
            context=(
                _context()
            ),
            requirements={},
            protocol_correction_feedback=(
                "   "
            ),
        )


def _resolve_schema(
    schema: object,
    root_schema: Mapping[
        str,
        object,
    ],
) -> Mapping[
    str,
    object,
]:
    """Resolve one local ``$ref`` against the provider schema root."""

    if (
        isinstance(
            schema,
            dict,
        )
        and "$ref" in schema
    ):
        reference = schema[
            "$ref"
        ]

        assert isinstance(
            reference,
            str,
        )

        assert reference.startswith(
            "#/$defs/"
        )

        definitions = root_schema[
            "$defs"
        ]

        assert isinstance(
            definitions,
            dict,
        )

        return _resolve_schema(
            definitions[
                reference[
                    len(
                        "#/$defs/"
                    ):
                ]
            ],
            root_schema,
        )

    assert isinstance(
        schema,
        dict,
    )

    return schema


def _assert_keys_legal(
    value: object,
    schema: object,
    root_schema: Mapping[
        str,
        object,
    ],
) -> None:
    """Fail when any taught object key is absent from its schema level."""

    resolved = _resolve_schema(
        schema,
        root_schema,
    )

    if isinstance(
        value,
        dict,
    ):
        properties = resolved.get(
            "properties"
        )

        if isinstance(
            properties,
            dict,
        ):
            taught = set(
                value
            )

            legal = set(
                properties
            )

            assert (
                taught <= legal
            ), (
                "worked example teaches "
                "fields absent from the "
                "provider schema: "
                + str(
                    taught - legal
                )
            )

            for (
                key,
                item,
            ) in (
                value.items()
            ):
                _assert_keys_legal(
                    item,
                    properties[
                        key
                    ],
                    root_schema,
                )

        map_values = resolved.get(
            "additionalProperties"
        )

        if isinstance(
            map_values,
            dict,
        ):
            for item in (
                value.values()
            ):
                _assert_keys_legal(
                    item,
                    map_values,
                    root_schema,
                )

    elif isinstance(
        value,
        list,
    ):
        items = resolved.get(
            "items"
        )

        if items is not None:
            for item in value:
                _assert_keys_legal(
                    item,
                    items,
                    root_schema,
                )


def _object_keys(
    value: object,
) -> set[
    str
]:
    keys: set[
        str
    ] = set()

    if isinstance(
        value,
        dict,
    ):
        for (
            key,
            item,
        ) in (
            value.items()
        ):
            keys.add(
                key
            )

            keys |= _object_keys(
                item
            )

    elif isinstance(
        value,
        list,
    ):
        for item in value:
            keys |= _object_keys(
                item
            )

    return keys


def test_worked_example_matches_provider_semantic_schema(
) -> None:
    """The taught example must be exactly emittable at the provider boundary.

    MB-008 regression: the provider-facing SemanticVerdictProposal
    schema is semantic-only with additionalProperties=false and no
    schema_version, so the worked example must never teach a
    Controller-owned field. A model following a stale example would
    emit representation-invalid output rejected before Controller
    canonicalization.
    """

    prompt = (
        build_phase_b_final_verdict_prompt(
            context=(
                _context()
            ),
            requirements={},
        )
    )

    example_section = (
        prompt
        .split(
            "## Worked semantic-proposal example"
        )[1]
        .split(
            "## Current audit identity"
        )[0]
    )

    example_text = (
        example_section
        .split(
            "The semantic proposal is exactly:\n\n"
        )[1]
        .split(
            "\nNote that EVID-000102"
        )[0]
    )

    example = json.loads(
        example_text
    )

    assert isinstance(
        example,
        dict,
    )

    provider_schema = (
        semantic_verdict_proposal_json_schema()
    )

    properties = provider_schema[
        "properties"
    ]

    assert isinstance(
        properties,
        dict,
    )

    # The provider-facing root stays semantic-only.
    assert set(
        properties
    ) == {
        "requirements",
    }

    assert (
        provider_schema[
            "additionalProperties"
        ]
        is False
    )

    # The taught root matches it exactly: no schema_version echo is
    # authored by the model.
    assert set(
        example
    ) == set(
        properties
    )

    assert (
        "schema_version"
        not in example
    )

    assert (
        '"schema_version"'
        not in example_section
    )

    # Every field taught at every nesting depth is legal under the
    # actual current provider-facing schema.
    _assert_keys_legal(
        example,
        provider_schema,
        provider_schema,
    )

    # Controller-owned AuditResult accounting fields are never taught
    # as example keys.
    assert not (
        {
            "schema_version",
            "check_ids",
            "challenge_check_ids",
            "precondition_usage",
            "clause_coverage",
            "excluded_evidence",
        }
        & _object_keys(
            example
        )
    )

    # The strict semantic protocol accepts the taught payload verbatim
    # and refills schema_version Controller-side after parsing.
    proposal = (
        parse_semantic_verdict_proposal(
            example
        )
    )

    assert (
        proposal.schema_version
        == SEMANTIC_SCHEMA_VERSION
    )
