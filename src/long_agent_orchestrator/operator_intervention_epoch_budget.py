"""Controller-owned Autonomy Epoch budget accounting.

Historical counters remain untouched.

An active Operator Intervention may establish immutable baselines for
bounded-autonomy counters. The effective usage in the current epoch is:

    cumulative_current - intervention_baseline

When no intervention is active, existing cumulative semantics are
preserved exactly.

A missing baseline means the durable counter scope did not exist when
the intervention was activated and therefore starts from zero inside
the epoch. Existing scopes are comprehensively snapshotted at activation.

Global task resource accounting such as model calls, tokens, cost, and
runtime is intentionally absent from this module and is never reset by
an Operator Intervention.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import ValidationError

from long_agent_orchestrator.audit_protocol_budget import (
    AuditProtocolCorrectionRecord,
)
from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanError,
    load_autonomous_plan,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.operator_intervention import (
    OperatorInterventionIntegrityError,
    epoch_budget_used,
    load_operator_intervention_intent,
)
from long_agent_orchestrator.repair_budget import (
    current_repair_round,
)

type AuditProtocolPhase = Literal[
    "phase_a",
    "phase_b",
    "audit_result",
]

AUDIT_REPAIR_ROUND_BUDGET_KEY = (
    "audit_repair_round"
)

_PROTOCOL_CORRECTION_FILENAME = (
    "protocol-corrections.json"
)


class OperatorEpochBudgetError(
    RuntimeError
):
    """Autonomy Epoch budget state is unsafe or inconsistent."""


def audit_protocol_budget_key(
    *,
    audit_cycle: int,
    phase: AuditProtocolPhase,
) -> str:
    if audit_cycle < 1:
        raise ValueError(
            "audit_cycle must be >= 1"
        )

    return (
        f"audit_protocol:"
        f"{audit_cycle}:"
        f"{phase}"
    )


def stage_attempt_budget_key(
    *,
    plan_revision: int,
    stage_id: str,
) -> str:
    if plan_revision < 0:
        raise ValueError(
            "plan_revision must be >= 0"
        )

    if not stage_id.strip():
        raise ValueError(
            "stage_id must not be blank"
        )

    return (
        f"stage_attempt:"
        f"{plan_revision}:"
        f"{stage_id}"
    )


def stage_attempt_usage_in_epoch(
    *,
    task_directory: Path,
    state: AutonomousState,
    plan_revision: int,
    stage_id: str,
    cumulative_total: int,
) -> int:
    """Return effective Development-attempt usage in this epoch."""

    return epoch_budget_usage(
        task_directory=task_directory,
        state=state,
        counter_name=stage_attempt_budget_key(
            plan_revision=plan_revision,
            stage_id=stage_id,
        ),
        current_total=cumulative_total,
    )

def recovery_budget_key(
    *,
    stage_count: int,
) -> str:
    if stage_count < 0:
        raise ValueError(
            "stage_count must be >= 0"
        )

    return (
        f"recovery:"
        f"{stage_count}"
    )


def epoch_budget_usage(
    *,
    task_directory: Path,
    state: AutonomousState,
    counter_name: str,
    current_total: int,
) -> int:
    """Return effective bounded-autonomy usage for the current epoch."""

    if not counter_name.strip():
        raise ValueError(
            "counter_name must not be blank"
        )

    if (
        isinstance(current_total, bool)
        or not isinstance(
            current_total,
            int,
        )
        or current_total < 0
    ):
        raise ValueError(
            "current_total must be a "
            "non-negative integer"
        )

    intervention_id = getattr(
        state,
        "active_operator_intervention_id",
        None,
    )

    if intervention_id is None:
        return current_total

    intent = (
        load_operator_intervention_intent(
            task_directory,
            intervention_id=(
                intervention_id
            ),
            expected_task_id=(
                state.task_id
            ),
        )
    )

    if (
        counter_name
        not in intent.budget_baselines
    ):
        # This counter scope was created after the intervention.
        # Existing scopes are comprehensively captured at activation.
        return current_total

    try:
        used = epoch_budget_used(
            intent,
            counter_name=counter_name,
            current_total=current_total,
        )
    except (
        OperatorInterventionIntegrityError,
        ValueError,
    ) as exc:
        raise OperatorEpochBudgetError(
            "invalid Autonomy Epoch budget "
            f"accounting for {counter_name!r}"
        ) from exc

    if (
        isinstance(used, bool)
        or not isinstance(
            used,
            int,
        )
    ):
        raise OperatorEpochBudgetError(
            "integer bounded-autonomy "
            "counter produced a non-integer "
            "epoch usage"
        )

    return used


def audit_repair_usage_in_epoch(
    *,
    task_directory: Path,
    state: AutonomousState,
    cumulative_total: int,
) -> int:
    """Return effective Audit Repair usage in the current epoch."""

    intervention_id = getattr(
        state,
        "active_operator_intervention_id",
        None,
    )

    if intervention_id is not None:
        intent = load_operator_intervention_intent(
            task_directory,
            intervention_id=intervention_id,
            expected_task_id=state.task_id,
        )

        if (
            AUDIT_REPAIR_ROUND_BUDGET_KEY
            not in intent.budget_baselines
        ):
            raise OperatorEpochBudgetError(
                "active Autonomy Epoch is missing "
                "required Audit Repair baseline"
            )

    return epoch_budget_usage(
        task_directory=task_directory,
        state=state,
        counter_name=(
            AUDIT_REPAIR_ROUND_BUDGET_KEY
        ),
        current_total=cumulative_total,
    )


def protocol_correction_usage_in_epoch(
    *,
    task_directory: Path,
    state: AutonomousState,
    audit_cycle: int,
    phase: AuditProtocolPhase,
    cumulative_total: int,
) -> int:
    """Return effective protocol-correction usage in current epoch."""

    return epoch_budget_usage(
        task_directory=task_directory,
        state=state,
        counter_name=audit_protocol_budget_key(
            audit_cycle=audit_cycle,
            phase=phase,
        ),
        current_total=cumulative_total,
    )




def recovery_cumulative_total(
    *,
    state: AutonomousState,
) -> int:
    """Return monotonic historical Recovery attempts for current stage."""

    stage_count = state.stage_count
    stage_key = str(stage_count)

    totals = getattr(
        state,
        "recovery_attempt_totals_by_stage",
        {},
    )

    if not isinstance(totals, dict):
        raise OperatorEpochBudgetError(
            "Recovery historical totals are invalid"
        )

    raw_total = totals.get(stage_key, 0)

    if (
        isinstance(raw_total, bool)
        or not isinstance(raw_total, int)
        or raw_total < 0
    ):
        raise OperatorEpochBudgetError(
            "Recovery historical total must be "
            "a non-negative integer"
        )

    attempted_stage = getattr(
        state,
        "recovery_attempted_stage",
        None,
    )
    local_count = getattr(
        state,
        "recovery_attempt_count",
        0,
    )

    if (
        isinstance(local_count, bool)
        or not isinstance(local_count, int)
        or local_count < 0
    ):
        raise OperatorEpochBudgetError(
            "Recovery local count must be "
            "a non-negative integer"
        )

    # Legacy states predate the monotonic history map. While their local
    # Recovery chain is still active, it is an authoritative lower bound.
    if attempted_stage == stage_count:
        return max(
            raw_total,
            local_count,
        )

    return raw_total


def recovery_usage_in_epoch(
    *,
    task_directory: Path,
    state: AutonomousState,
) -> int:
    """Return effective Recovery usage for the current logical stage."""

    attempted_stage = getattr(
        state,
        "recovery_attempted_stage",
        None,
    )
    local_count = getattr(
        state,
        "recovery_attempt_count",
        0,
    )

    if attempted_stage == state.stage_count:
        legacy_local_usage = local_count
    else:
        legacy_local_usage = 0

    intervention_id = getattr(
        state,
        "active_operator_intervention_id",
        None,
    )

    # No INT means absolutely no semantic change to legacy Recovery.
    if intervention_id is None:
        return legacy_local_usage

    return epoch_budget_usage(
        task_directory=task_directory,
        state=state,
        counter_name=recovery_budget_key(
            stage_count=state.stage_count,
        ),
        current_total=recovery_cumulative_total(
            state=state,
        ),
    )



def _collect_protocol_baselines(
    *,
    task_directory: Path,
    state: AutonomousState,
) -> dict[str, int]:
    baselines: dict[str, int] = {}

    paths = sorted(
        task_directory.rglob(
            _PROTOCOL_CORRECTION_FILENAME
        )
    )

    seen_cycles: set[int] = set()

    for path in paths:
        try:
            record = (
                AuditProtocolCorrectionRecord
                .model_validate_json(
                    path.read_text(
                        encoding="utf-8"
                    )
                )
            )
        except (
            OSError,
            ValidationError,
        ) as exc:
            raise OperatorEpochBudgetError(
                "invalid existing Auditor "
                "protocol correction record: "
                f"{path}"
            ) from exc

        if record.task_id != state.task_id:
            raise OperatorEpochBudgetError(
                "Auditor protocol correction "
                "record task identity mismatch: "
                f"{path}"
            )

        if record.audit_cycle in seen_cycles:
            raise OperatorEpochBudgetError(
                "multiple protocol correction "
                "records claim Audit Cycle "
                f"{record.audit_cycle}"
            )

        seen_cycles.add(
            record.audit_cycle
        )

        baselines[
            audit_protocol_budget_key(
                audit_cycle=(
                    record.audit_cycle
                ),
                phase="phase_a",
            )
        ] = (
            record
            .phase_a_protocol_corrections
        )

        baselines[
            audit_protocol_budget_key(
                audit_cycle=(
                    record.audit_cycle
                ),
                phase="phase_b",
            )
        ] = (
            record
            .phase_b_protocol_corrections
        )

        baselines[
            audit_protocol_budget_key(
                audit_cycle=(
                    record.audit_cycle
                ),
                phase="audit_result",
            )
        ] = (
            record
            .audit_result_protocol_corrections
        )

    return baselines


def _collect_plan_stage_baselines(
    *,
    repository_path: Path,
    state: AutonomousState,
) -> dict[str, int]:
    if not state.plan_required:
        return {}

    try:
        plan = load_autonomous_plan(
            repository_path,
            expected_task_id=(
                state.task_id
            ),
        )
    except FileNotFoundError as exc:
        # A persistent-plan task may be interrupted before PLAN creation.
        # No stage-attempt counter exists yet in that state.
        if (
            state.current_plan_stage_id
            is None
        ):
            return {}

        raise OperatorEpochBudgetError(
            "active persistent PLAN stage "
            "exists but PLAN.json is missing"
        ) from exc
    except AutonomousPlanError as exc:
        raise OperatorEpochBudgetError(
            "persistent PLAN is invalid while "
            "capturing Autonomy Epoch budgets"
        ) from exc

    return {
        stage_attempt_budget_key(
            plan_revision=(
                state.plan_revision
            ),
            stage_id=stage.stage_id,
        ): stage.attempts
        for stage in plan.stages
    }


def collect_operator_intervention_budget_baselines(
    *,
    task_directory: Path,
    repository_path: Path,
    state: AutonomousState,
) -> dict[str, int]:
    """Snapshot all existing bounded-autonomy counters.

    This function deliberately does not include:
    - model call totals;
    - cost;
    - tokens;
    - runtime;
    - segment_count;
    - max_stages.

    Those are cumulative task/resource accounting, not renewable
    retry/repair/protocol authority.
    """

    baselines = (
        _collect_protocol_baselines(
            task_directory=task_directory,
            state=state,
        )
    )

    plan_baselines = (
        _collect_plan_stage_baselines(
            repository_path=repository_path,
            state=state,
        )
    )

    overlap = (
        set(baselines)
        & set(plan_baselines)
    )

    if overlap:
        raise OperatorEpochBudgetError(
            "Autonomy Epoch budget key "
            "collision: "
            + ", ".join(
                sorted(overlap)
            )
        )

    baselines.update(
        plan_baselines
    )

    try:
        repair_round = (
            current_repair_round(
                task_directory=(
                    task_directory
                ),
                expected_task_id=(
                    state.task_id
                ),
            )
        )
    except Exception as exc:
        raise OperatorEpochBudgetError(
            "cannot derive durable Audit "
            "Repair round baseline"
        ) from exc

    baselines[
        AUDIT_REPAIR_ROUND_BUDGET_KEY
    ] = repair_round

    baselines[
        recovery_budget_key(
            stage_count=(
                state.stage_count
            )
        )
    ] = recovery_cumulative_total(
        state=state,
    )

    return baselines


__all__ = [
    "AUDIT_REPAIR_ROUND_BUDGET_KEY",
    "AuditProtocolPhase",
    "OperatorEpochBudgetError",
    "audit_protocol_budget_key",
    "audit_repair_usage_in_epoch",
    "collect_operator_intervention_budget_baselines",
    "epoch_budget_usage",
    "protocol_correction_usage_in_epoch",
    "recovery_budget_key",
    "recovery_cumulative_total",
    "recovery_usage_in_epoch",
    "stage_attempt_budget_key",
    "stage_attempt_usage_in_epoch",
]
