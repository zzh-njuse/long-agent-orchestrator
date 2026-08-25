"""Frozen decision capability registry pins (D2 / D2a rulings, 2026-08-25)."""

from long_agent_orchestrator.decision_capability import (
    DECISION_KIND_REGISTRY,
    DECISION_KIND_VALUES,
    PRESERVED_USER_SEMANTICS,
    REQUEST_SCHEMA_CAPABILITY_V1,
)


def test_registry_is_exactly_the_three_approved_kinds() -> None:
    assert DECISION_KIND_VALUES == (
        "implementation_strategy_choice",
        "engineering_tradeoff",
        "resource_allocation",
    )
    assert tuple(DECISION_KIND_REGISTRY) == DECISION_KIND_VALUES


def test_schema_discriminator_is_frozen() -> None:
    assert REQUEST_SCHEMA_CAPABILITY_V1 == "capability_v1"


def test_preserved_semantics_are_the_five_user_owned_facts() -> None:
    assert PRESERVED_USER_SEMANTICS == (
        "requirements",
        "acceptance_criteria",
        "user_goals",
        "scope",
        "safety",
    )


def test_every_kind_declares_full_preservation_and_nonempty_contract() -> None:
    for kind, capability in DECISION_KIND_REGISTRY.items():
        assert capability.kind == kind
        assert capability.preserved == PRESERVED_USER_SEMANTICS, kind
        assert capability.decision_scope.strip(), kind
        assert capability.constraints, kind
        assert all(
            constraint.strip() for constraint in capability.constraints
        ), kind
