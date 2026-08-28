"""Conformance suite for terminal recovery-action reachability.

R0 contract (docs/tasks/recovery_reachability_r0_r6_implementation_plan.md):
every production writer of the ``blocked`` macro state and every
escalation to ``human_required`` must carry a registered disposition —
an admissible Controller action, an explicit external repair, an
irreversible human choice, or an intentionally terminal declaration —
and an unavailable action is never advertised.
"""

from __future__ import annotations

import ast
import copy
from pathlib import Path

import pytest
from pydantic import ValidationError

from long_agent_orchestrator.autonomous_state import (
    HUMAN_REQUIRED_REASON_VALUES,
    AutonomousState,
)
from long_agent_orchestrator.failure_provenance import (
    FailureSignalProvenance,
)
from long_agent_orchestrator.recovery_action_registry import (
    RECOVERY_ACTION_CONTRACTS,
    TERMINAL_PRODUCER_INVENTORY,
    RecoveryActionContract,
    TerminalProducerRecord,
    human_required_reasons_with_inventory,
    project_recovery_actions,
)

_SOURCE_ROOT = (
    Path(__file__).resolve().parent.parent
    / "src"
    / "long_agent_orchestrator"
)

# Modules that assign ``.status = "blocked"`` without writing the
# AutonomousState macro state: autonomous_plan marks a PLAN stage
# (escalated through the inventoried stage_attempt_budget seam).
_BLOCKED_WRITE_EXCLUDED_MODULES = frozenset({"autonomous_plan"})

_DECLARE_FUNCTION = "declare_terminal_producer"


def _is_blocked_status_write(node: ast.AST) -> bool:
    """An assignment whose target is ``<anything>.status`` set (or
    conditionally set) to the ``blocked`` macro state."""

    if not isinstance(
        node,
        (ast.Assign, ast.AnnAssign),
    ):
        return False
    targets = (
        node.targets
        if isinstance(node, ast.Assign)
        else [node.target]
    )
    if len(targets) != 1 or not isinstance(
        targets[0],
        ast.Attribute,
    ):
        return False
    if targets[0].attr != "status":
        return False
    value = node.value
    if isinstance(value, ast.Constant):
        return value.value == "blocked"
    if isinstance(value, ast.IfExp):
        return any(
            isinstance(branch, ast.Constant)
            and branch.value == "blocked"
            for branch in (value.body, value.orelse)
        )
    return False


def _declaration_id(node: ast.AST) -> str | None:
    """The producer ID of a ``declare_terminal_producer(...)`` call."""

    if (
        isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Name)
        and node.value.func.id == _DECLARE_FUNCTION
        and len(node.value.args) == 1
        and isinstance(node.value.args[0], ast.Constant)
        and isinstance(node.value.args[0].value, str)
    ):
        return node.value.args[0].value
    return None


def _child_blocks(node: ast.AST) -> list[list[ast.stmt]]:
    """The nested statement lists of one compound statement."""

    blocks: list[list[ast.stmt]] = []
    for field in (
        "body",
        "orelse",
        "finalbody",
    ):
        block = getattr(node, field, None)
        if isinstance(block, list):
            blocks.append(block)
    for handler in getattr(node, "handlers", []) or []:
        blocks.append(handler.body)
    return blocks


def _discover_blocked_producer_declarations(
    module_sources: dict[str, str],
) -> tuple[dict[str, set[str]], list[str]]:
    """Per-site producer declarations for every blocked write.

    Returns the declared producer IDs mapped to their write sites
    and the list of undeclared write sites. A declaration binds the
    nearest ``declare_terminal_producer`` call preceding the write
    within the same statement block — so a second, undeclared
    blocked branch inside an already-inventoried module is caught
    exactly like a writer in a fresh module.
    """

    declared: dict[str, set[str]] = {}
    undeclared: list[str] = []

    def scan_block(
        module: str,
        statements: list[ast.stmt],
    ) -> None:
        declaration_before: str | None = None
        for statement in statements:
            producer_id = _declaration_id(statement)
            if producer_id is not None:
                declaration_before = producer_id
                continue
            if _is_blocked_status_write(statement):
                location = (
                    f"{module}:{statement.lineno}"
                )
                if declaration_before is None:
                    undeclared.append(location)
                else:
                    declared.setdefault(
                        declaration_before,
                        set(),
                    ).add(location)
                # Consume on use: a declaration covers exactly the
                # next blocked write in its block, never a second
                # undeclared branch appended later.
                declaration_before = None
            for block in _child_blocks(statement):
                scan_block(module, block)

    for module, source in module_sources.items():
        tree = ast.parse(source)
        scan_block(module, tree.body)

    return declared, undeclared


def _production_module_sources() -> dict[str, str]:
    return {
        path.stem: path.read_text(encoding="utf-8")
        for path in sorted(_SOURCE_ROOT.glob("*.py"))
        if path.stem
        not in _BLOCKED_WRITE_EXCLUDED_MODULES
    }


def _blocked_inventory_producers() -> frozenset[str]:
    return frozenset(
        record.producer
        for record in TERMINAL_PRODUCER_INVENTORY
        if record.macro_state == "blocked"
    )


def _state(**overrides: object) -> AutonomousState:
    fields: dict[str, object] = {
        "task_id": "task-x",
        "repository_path": "/tmp/repo-x",
        "base_commit": "commit-x",
        "task_description": "description",
        "plan_required": True,
    }
    fields.update(overrides)
    return AutonomousState.model_validate(fields)


def _human_required(
    reason: str,
    **overrides: object,
) -> AutonomousState:
    return _state(
        status="human_required",
        human_required_reason=reason,
        **overrides,
    )


def test_action_contracts_are_complete_and_unique() -> None:
    ids = sorted(
        contract.action_id
        for contract in RECOVERY_ACTION_CONTRACTS.values()
    )
    assert ids == sorted(RECOVERY_ACTION_CONTRACTS)
    for action_id, contract in (
        RECOVERY_ACTION_CONTRACTS.items()
    ):
        assert contract.action_id == action_id
        assert contract.summary.strip()
        assert contract.root_artifact.strip()
        assert contract.postcondition.strip()
        assert contract.replay_identity.strip()
        assert contract.audit_artifact.strip()
        assert contract.entry_point.strip()


def test_every_terminal_producer_has_a_registered_disposition() -> None:
    for record in TERMINAL_PRODUCER_INVENTORY:
        assert record.macro_state in {
            "blocked",
            "human_required",
        }
        if record.macro_state == "human_required":
            assert (
                record.human_required_reason
                in HUMAN_REQUIRED_REASON_VALUES
            )
            assert record.failure_kind is None
        if record.disposition == "executable":
            assert record.action_ids, (
                f"{record.key} claims an executable disposition "
                "but names no action"
            )
        assert record.root_artifact.strip()
        for action_id in record.action_ids:
            assert action_id in RECOVERY_ACTION_CONTRACTS, (
                f"{record.key} references unknown action {action_id}"
            )


def test_every_human_required_reason_is_inventoried() -> None:
    covered = human_required_reasons_with_inventory()
    assert covered == HUMAN_REQUIRED_REASON_VALUES


def test_blocked_macro_state_writers_are_inventoried() -> None:
    """Per-site producer conformance for the blocked macro state.

    Every production ``.status = "blocked"`` write must declare a
    stable producer ID, and the discovered IDs must match the
    inventory's blocked producers EXACTLY in both directions — a
    new unregistered blocked branch fails even inside an
    already-inventoried module, and a stale inventory row whose
    writer was removed fails too.
    """

    declared, undeclared = (
        _discover_blocked_producer_declarations(
            _production_module_sources()
        )
    )
    assert not undeclared, (
        "blocked macro-state writes without a producer "
        f"declaration: {sorted(undeclared)}"
    )
    inventory = _blocked_inventory_producers()
    unregistered = set(declared) - inventory
    assert not unregistered, (
        "declared blocked producers missing from "
        f"TERMINAL_PRODUCER_INVENTORY: {sorted(unregistered)}"
    )
    unwritten = inventory - set(declared)
    assert not unwritten, (
        "inventory blocked producers with no declaring write "
        f"site: {sorted(unwritten)}"
    )


def test_second_unregistered_writer_in_inventoried_module_fails() -> None:
    """Mutation check: a new blocked branch cannot slip through.

    Injects a second blocked write into a copy of an
    already-inventoried module — first without any declaration,
    then with a declaration whose producer ID is not in the
    inventory. Both mutations must violate conformance.
    """

    sources = _production_module_sources()
    module = "autonomous_plan_runtime"
    original = sources[module]
    anchor = 'state.status = "blocked"\n'
    assert anchor in original

    mutated = original.replace(
        anchor,
        (
            anchor
            + (
                "            if True:\n"
                "                state.status"
                ' = "blocked"\n'
            )
        ),
        1,
    )
    declared, undeclared = (
        _discover_blocked_producer_declarations(
            {module: mutated}
        )
    )
    assert undeclared, (
        "an undeclared second blocked write inside an "
        "inventoried module passed conformance"
    )

    declared_id = (
        "autonomous_plan_runtime"
        ".some_new_branch#unregistered_cause"
    )
    declared_mutated = original.replace(
        anchor,
        (
            anchor
            + (
                "            if True:\n"
                "                declare_terminal_producer(\n"
                f'                    "{declared_id}"\n'
                "                )\n"
                "                state.status"
                ' = "blocked"\n'
            )
        ),
        1,
    )
    declared, undeclared = (
        _discover_blocked_producer_declarations(
            {module: declared_mutated}
        )
    )
    assert not undeclared
    assert declared_id in declared
    assert (
        declared_id not in _blocked_inventory_producers()
    ), "the mutation's producer ID must not already be registered"


def test_unavailable_actions_are_never_advertised() -> None:
    unavailable = {
        action_id
        for action_id, contract in (
            RECOVERY_ACTION_CONTRACTS.items()
        )
        if not contract.available
    }
    # After R4 every registered action is implemented: the registry
    # intentionally holds no staged-unavailable entry anymore.
    assert unavailable == set()

    states = (
        _human_required("verification_infrastructure_unresolved"),
        _human_required("verification_recovery_state_invalid"),
        _human_required("requirement_revision_required"),
        _human_required("development_blocked"),
        _human_required("audit_protocol_failed"),
        _state(status="blocked", failure_kind="plan_invalid"),
        _state(status="blocked", failure_kind="plan_incomplete"),
        _state(
            status="blocked",
            failure_kind="requirement_revision_invalid",
        ),
        _state(status="waiting_input"),
    )
    for state in states:
        projection = project_recovery_actions(state)
        advertised = set(projection.candidate_actions)
        assert not advertised & unavailable, (
            f"unavailable actions advertised for {state.status}/"
            f"{state.human_required_reason}: "
            f"{sorted(advertised & unavailable)}"
        )


def test_eligibility_gates_match_command_state_facts() -> None:
    # fresh-audit / apply-requirements / revise-plan: exact reason gate.
    assert set(
        project_recovery_actions(
            _human_required("audit_protocol_failed")
        ).candidate_actions
    ) == {"fresh-audit", "operator-intervene"}
    assert set(
        project_recovery_actions(
            _human_required("requirement_revision_required")
        ).candidate_actions
    ) == {"apply-requirements", "operator-intervene"}
    # development_blocked: the exhausted-stage revision is advertised
    # only when the typed provenance proves the exactly-exhausted
    # current stage (R5).
    assert set(
        project_recovery_actions(
            _human_required("development_blocked")
        ).candidate_actions
    ) == {"operator-intervene"}
    exhausted = _human_required(
        "development_blocked",
        current_plan_stage_id="stage-001",
        failure_signal_provenance=FailureSignalProvenance(
            signal="development_blocked",
            producer_domain="stage_attempt_budget",
            cause="stage_attempt_exhausted",
            stage_id="stage-001",
            attempts_used=3,
            max_attempts=3,
        ),
    )
    assert set(
        project_recovery_actions(
            exhausted
        ).candidate_actions
    ) == {
        "operator-intervene",
        "revise-plan-exhausted-stage",
    }
    # A producer proving a NOT-yet-exhausted stage must not advertise
    # the exhausted-stage revision.
    not_exhausted = _human_required(
        "development_blocked",
        current_plan_stage_id="stage-001",
        failure_signal_provenance=FailureSignalProvenance(
            signal="development_blocked",
            producer_domain=(
                "verification_failure_diagnosis"
            ),
            cause="diagnosis_exhausted",
            stage_id="stage-001",
            attempts_used=1,
            max_attempts=3,
        ),
    )
    projection = project_recovery_actions(not_exhausted)
    assert "revise-plan-exhausted-stage" not in (
        projection.candidate_actions
    )
    rejection = {
        item.action_id: item
        for item in projection.candidate_rejections
    }["revise-plan-exhausted-stage"]
    assert any(
        "only an exactly-exhausted stage" in reason
        for reason in rejection.rejection_reasons
    )
    # The same producer at an exhausted budget proves the boundary.
    exhausted_diagnosis = _human_required(
        "development_blocked",
        current_plan_stage_id="stage-001",
        failure_signal_provenance=FailureSignalProvenance(
            signal="development_blocked",
            producer_domain=(
                "verification_failure_diagnosis"
            ),
            cause="diagnosis_exhausted",
            stage_id="stage-001",
            attempts_used=3,
            max_attempts=3,
        ),
    )
    assert "revise-plan-exhausted-stage" in (
        project_recovery_actions(
            exhausted_diagnosis
        ).candidate_actions
    )
    assert set(
        project_recovery_actions(
            _human_required("repair_limit_reached")
        ).candidate_actions
    ) == {"operator-intervene"}

    # The reserved reason has no reason-specific action; only the
    # generic intervention epoch remains.
    assert set(
        project_recovery_actions(
            _human_required("human_decision_required")
        ).candidate_actions
    ) == {"operator-intervene"}

    # A mismatched reason is rejected with a typed reason, not silence.
    projection = project_recovery_actions(
        _human_required("verification_environment_unavailable")
    )
    assert set(projection.candidate_actions) == {
        "operator-intervene"
    }
    rejections = {
        item.action_id: item.rejection_reasons
        for item in projection.candidate_rejections
    }
    assert any(
        "human_required_reason" in reason
        for reasons in rejections.values()
        for reason in reasons
    )


def test_waiting_input_gates() -> None:
    assert set(
        project_recovery_actions(
            _state(status="waiting_input")
        ).candidate_actions
    ) == {"answer-pending-input", "operator-intervene"}
    assert set(
        project_recovery_actions(
            _state(
                status="waiting_input",
                pending_input_type=(
                    "requirement_verification"
                ),
            )
        ).candidate_actions
    ) == {
        "operator-intervene",
        "submit-human-verification",
    }
    assert set(
        project_recovery_actions(
            _state(
                status="waiting_input",
                pending_input_type="plan_revision",
            )
        ).candidate_actions
    ) == {"answer-pending-input", "operator-intervene"}


def test_operator_intervene_rejects_terminal_and_live_states() -> None:
    assert "operator-intervene" in project_recovery_actions(
        _state(status="paused")
    ).candidate_actions
    assert "operator-intervene" in project_recovery_actions(
        _state(status="blocked")
    ).candidate_actions
    projection = project_recovery_actions(
        _state(status="completed")
    )
    assert "operator-intervene" not in (
        projection.candidate_actions
    )
    projection = project_recovery_actions(_state(status="running"))
    assert "operator-intervene" not in (
        projection.candidate_actions
    )


def test_projection_is_read_only() -> None:
    state = _human_required(
        "development_blocked",
        failure_signal_provenance=FailureSignalProvenance(
            signal="development_blocked",
            producer_domain="stage_attempt_budget",
            cause="stage_attempt_exhausted",
            stage_id="stage-001",
            attempts_used=3,
            max_attempts=3,
        ),
    )
    before = copy.deepcopy(
        state.model_dump(mode="json")
    )
    projection = project_recovery_actions(state)
    assert projection.macro_state == "human_required"
    assert projection.human_required_reason == "development_blocked"
    assert projection.typed_cause == (
        "stage_attempt_budget:stage_attempt_exhausted"
    )
    assert state.model_dump(mode="json") == before


def test_registry_models_are_frozen() -> None:
    contract = RecoveryActionContract(
        action_id="operator-intervene",
        summary="s",
        disposition="executable",
        root_artifact="a",
        postcondition="p",
        replay_identity="r",
        audit_artifact="au",
        entry_point="e",
        available=True,
        introduced_by="existing",
    )
    with pytest.raises(ValidationError):
        contract.available = False  # type: ignore[misc]

    record = TerminalProducerRecord(
        producer="m#f",
        macro_state="blocked",
        root_artifact="a",
        disposition="terminal",
    )
    with pytest.raises(ValidationError):
        record.disposition = "human"  # type: ignore[misc]
