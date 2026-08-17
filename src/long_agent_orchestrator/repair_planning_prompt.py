"""Development-owned planning prompt for one Task Audit repair round.

This prompt asks Development to design supplemental PLAN stages only.

The model may inspect the current repository but does not mutate it during this
planning invocation. Controller-side validation remains authoritative for PLAN
revision, append-only history, repair coverage, and runtime fields.
"""

from __future__ import annotations

import json

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
)
from long_agent_orchestrator.repair_request import (
    RepairRequestDocument,
)


def _json_block(
    value: object,
) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        indent=2,
    )


def build_repair_planning_prompt(
    *,
    repair_request: RepairRequestDocument,
    current_plan: AutonomousPlanDocument,
) -> str:
    """Build one fresh Development repair-planning prompt."""

    if (
        repair_request.task_id
        != current_plan.task_id
    ):
        raise ValueError(
            "repair request and current PLAN "
            "must reference the same task"
        )

    repair_payload = (
        repair_request.model_dump(
            mode="json"
        )
    )

    plan_payload = (
        current_plan.model_dump(
            mode="json"
        )
    )

    return (
        "You are the Development Agent planning one supplemental repair "
        "revision after an independent Task Audit found blocking "
        "Requirements.\n"
        "\n"
        "You are planning only. Do not edit files, run implementation "
        "commands, or claim that any Requirement is now satisfied.\n"
        "\n"
        "## Authority and responsibilities\n"
        "\n"
        "The Controller-owned Repair Request below identifies the exact "
        "blocking Requirement IDs that this repair round must address. "
        "Its check_ids and evidence_ids are provenance references, not root "
        "cause analysis or repair instructions.\n"
        "\n"
        "You own Development judgment about root cause, repair strategy, "
        "stage decomposition, dependencies, acceptance criteria, verification "
        "commands, and which blocking Requirements each new stage intends "
        "to address.\n"
        "\n"
        "Inspect the current repository, TASK.md, PLAN.json, HANDOFF.md, "
        "DECISIONS.md, relevant source files, and tests as needed before "
        "designing the repair PLAN.\n"
        "\n"
        "Do not invent or modify authoritative Requirement semantics. If the "
        "implementation cannot be repaired without changing the Requirement, "
        "do not silently redefine the Requirement.\n"
        "\n"
        "## Repair PLAN contract\n"
        "\n"
        "Return exactly one RepairPlanSemanticProposal matching the "
        "supplied JSON Schema.\n"
        "\n"
        "The proposal must:\n"
        "\n"
        "1. return one or more NEW supplemental repair stages in "
        "proposed_stages only, in execution order;\n"
        "2. give every proposed stage a non-empty repair_for list;\n"
        "3. use repair_for only for blocking Requirement IDs present in "
        "this Repair Request;\n"
        "4. cover every blocking Requirement ID in at least one proposed "
        "stage;\n"
        "5. express each dependency as either an exact existing PLAN "
        "stage ID from the current PLAN below, or proposed-N where N is "
        "the 1-based position of an earlier stage inside your own "
        "proposed_stages array;\n"
        "6. provide concrete acceptance criteria and verification "
        "commands for every proposed repair stage.\n"
        "\n"
        "You own repair semantics only. Do NOT return or echo any "
        "mechanical identity or runtime authority: no schema_version, "
        "repair_request_id, task_id, base_plan_revision, stage_id, PLAN "
        "objective, resulting PLAN revision, status, attempts, "
        "max_attempts, completed_stage_number, or last_summary. The "
        "Controller binds this repair request and task, records the "
        "current PLAN revision as the base, mints the final contiguous "
        "stage IDs, translates your dependency references, initializes "
        "all runtime fields, and constructs the full resulting PLAN by "
        "appending your canonicalized stages to the authoritative "
        "current PLAN.\n"
        "\n"
        "Do NOT reproduce, rewrite, summarize, or modify historical PLAN "
        "stages. Their runtime state is Controller-owned.\n"
        "\n"
        "repair_for expresses intended repair coverage only. It is not proof "
        "that a Requirement has been satisfied.\n"
        "\n"
        "Do not reopen completed historical stages. Do not create a separate "
        "repair-plan artifact. Do not propose PLAN_REVISION_REQUEST.json. "
        "Do not claim TASK_COMPLETE.\n"
        "\n"
        "## Controller-owned Repair Request\n"
        "\n"
        + _json_block(
            repair_payload
        )
        + "\n\n"
        "## Current authoritative PLAN\n"
        "\n"
        + _json_block(
            plan_payload
        )
    )
