"""Closed capability registry for typed human decision requests.

Frozen by the D2 ruling (2026-08-25): the capability-driven schema is the
decision authority proof. A typed ``human_request`` in STAGE_RESULT.json may
name only a decision kind registered here; every kind carries a frozen
capability declaration — what it may decide (``decision_scope``), the
user-owned semantics every option must preserve (``preserved``), and the
constraints each option must satisfy (``constraints``).

The authority proof is structural: the typed request shape carries only a
kind id, display-only prose, a closed option list, and a fallback option id,
so no request can express a change to Requirements, Acceptance Criteria,
user goals, product scope, or safety constraints, and the closed option set
proves the preservation precondition for *all* answers at once. The registry
governs which semantic families may use the timeout-eligible decision
surface at all; admission is membership, and anything outside is
unrepresentable. Adding or changing a kind is a user-approved ruling, pinned
by tests.
"""

from __future__ import annotations

from dataclasses import dataclass

# Schema discriminator carried by every typed human_request.
REQUEST_SCHEMA_CAPABILITY_V1 = "capability_v1"

# Authority recorded on typed pending records (D2 ruling). The marker is
# bookkeeping, not a grant: a typed request projects CONTROLLER_SEPARATED
# because membership in the closed registry is the structural proof that
# the question, every option, and the persisted fallback preserve
# user-owned semantics. The marker is written only by the
# Controller-validated creation seam and re-checked on load.
AUTHORITY_CONTROLLER_SEPARATED = "CONTROLLER_SEPARATED"

# User-owned semantics preserved by every decision kind (boundary doc §2.2:
# a Human Decision leaves the objective untouched).
PRESERVED_USER_SEMANTICS: tuple[str, ...] = (
    "requirements",
    "acceptance_criteria",
    "user_goals",
    "scope",
    "safety",
)


@dataclass(frozen=True, slots=True)
class DecisionKindCapability:
    """Frozen capability declaration for one registered decision kind."""

    kind: str
    decision_scope: str
    preserved: tuple[str, ...]
    constraints: tuple[str, ...]


# Initial registry (user-approved 2026-08-25, ruling D2a): the three
# decision families named by boundary doc §2.2.
DECISION_KIND_REGISTRY: dict[str, DecisionKindCapability] = {
    "implementation_strategy_choice": DecisionKindCapability(
        kind="implementation_strategy_choice",
        decision_scope=(
            "Choice of implementation path within the current stage under "
            "unchanged acceptance criteria, e.g. library vs hand-rolled or "
            "rewrite vs extend."
        ),
        preserved=PRESERVED_USER_SEMANTICS,
        constraints=(
            "Every option is an alternative implementation path for the "
            "same acceptance criteria.",
            "No option may remove, defer, or weaken an acceptance "
            "criterion.",
        ),
    ),
    "engineering_tradeoff": DecisionKindCapability(
        kind="engineering_tradeoff",
        decision_scope=(
            "Non-functional trade-off under unchanged acceptance criteria, "
            "e.g. performance vs memory or sync vs async."
        ),
        preserved=PRESERVED_USER_SEMANTICS,
        constraints=(
            "All options satisfy the same acceptance criteria; the "
            "trade-off is only over quality attributes.",
            "No option may change the functional behavior boundary under "
            "the name of a trade-off.",
        ),
    ),
    "resource_allocation": DecisionKindCapability(
        kind="resource_allocation",
        decision_scope=(
            "Allocation of execution resources that does not change product "
            "scope, e.g. execution order, parallelism, or within-stage "
            "resource trade-offs."
        ),
        preserved=PRESERVED_USER_SEMANTICS,
        constraints=(
            "No option may expand or shrink the product scope.",
            "No option may add or remove deliverables.",
        ),
    ),
}

DECISION_KIND_VALUES: tuple[str, ...] = tuple(DECISION_KIND_REGISTRY)

__all__ = [
    "DECISION_KIND_REGISTRY",
    "DECISION_KIND_VALUES",
    "PRESERVED_USER_SEMANTICS",
    "REQUEST_SCHEMA_CAPABILITY_V1",
    "DecisionKindCapability",
]
