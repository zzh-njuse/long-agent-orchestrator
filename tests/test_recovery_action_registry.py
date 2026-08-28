"""Conformance suite for terminal recovery-action reachability.

R0 contract (docs/tasks/recovery_reachability_r0_r6_implementation_plan.md):
every production writer of the ``blocked`` macro state and every
escalation to ``human_required`` must carry a registered disposition —
an admissible Controller action, an explicit external repair, an
irreversible human choice, or an intentionally terminal declaration —
and an unavailable action is never advertised.
"""

from __future__ import annotations

import copy
import re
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

_BLOCKED_ASSIGNMENT = re.compile(
    r'\.status\s*=\s*"blocked"'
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


def _inventory_modules() -> frozenset[str]:
    modules: set[str] = set()
    for record in TERMINAL_PRODUCER_INVENTORY:
        prefix = record.producer.split("#")[0]
        for part in prefix.split("/"):
            module = part.split(".")[0]
            if module and not module.startswith("("):
                modules.add(module)
    return frozenset(modules)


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
    """Fail when a new blocked producer lacks an inventory row.

    Scans production modules for AutonomousState-style ``blocked``
    macro-state assignments and requires each writing module to appear
    in the producer inventory. PLAN-internal stage marks are excluded
    explicitly (their escalation seam is inventoried separately).
    """

    writer_modules: set[str] = set()
    for path in sorted(_SOURCE_ROOT.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        if _BLOCKED_ASSIGNMENT.search(text):
            writer_modules.add(path.stem)

    uncovered = (
        writer_modules
        - _BLOCKED_WRITE_EXCLUDED_MODULES
        - _inventory_modules()
    )
    assert not uncovered, (
        "modules writing status='blocked' without an inventory "
        f"record: {sorted(uncovered)}"
    )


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
