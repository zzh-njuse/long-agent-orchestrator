"""Final whole-cycle Task Auditor verdict prompt.

This prompt is used only after Phase B interaction has terminated and every
current Check has an authoritative final disposition.

It asks a fresh independent Task Auditor invocation to produce only the
non-authoritative CandidateAuditResult required by the strict JSON schema.

No further audit action is available in this phase.
"""

from __future__ import annotations

import json

from long_agent_orchestrator.phase_b_audit_context import (
    PhaseBAuditContext,
)


def _json_block(
    payload: object,
) -> str:
    return json.dumps(
        payload,
        ensure_ascii=False,
        indent=2,
        sort_keys=True,
    )


def _model_payloads(
    values: tuple[
        object,
        ...
    ],
) -> list[
    object
]:
    payloads: list[
        object
    ] = []

    for value in values:
        model_dump = getattr(
            value,
            "model_dump",
            None,
        )

        if model_dump is None:
            raise TypeError(
                "authoritative context value "
                "does not support model_dump"
            )

        payloads.append(
            model_dump(
                mode="json"
            )
        )

    return payloads


def _compact_execution_payloads(
    values: tuple[
        object,
        ...
    ],
) -> list[
    dict[
        str,
        object,
    ]
]:
    """Project executions for the final prompt without raw command output.

    Controlled execution provenance remains authoritative on disk. This is a
    deliberately bounded prompt-only view: raw stdout and stderr are omitted
    because repeated test output is not semantic audit evidence and can make
    the final auditor invocation exceed its context limit.
    """

    required_fields = (
        "execution_id",
        "requirement_id",
        "check_id",
        "requested_method",
        "candidate_request",
        "actual_argv",
        "status",
        "exit_code",
        "duration_seconds",
    )

    payloads = _model_payloads(
        values
    )
    compact_payloads: list[
        dict[
            str,
            object,
        ]
    ] = []

    for payload in payloads:
        if not isinstance(payload, dict):
            raise TypeError(
                "Controlled execution payload must be an object"
            )

        compact_payloads.append(
            {
                field: payload[field]
                for field in required_fields
            }
        )

    return compact_payloads

def build_phase_b_final_verdict_prompt(
    *,
    context: PhaseBAuditContext,
    protocol_correction_feedback: (
        str
        | None
    ) = None,
) -> str:
    """Render authoritative input for one fresh final verdict invocation.

    ``protocol_correction_feedback`` is Controller-owned structured
    protocol-error feedback supplied only on a bounded correction attempt
    after a previous candidate Audit Result was rejected.
    """

    if (
        protocol_correction_feedback
        is not None
        and not protocol_correction_feedback.strip()
    ):
        raise ValueError(
            "protocol_correction_feedback must not "
            "be blank when provided"
        )

    identity = {
        "task_id": (
            context.task_id
        ),
        "audit_cycle": (
            context.audit_context
            .audit_cycle
        ),
        "requirement_revision_id": (
            context.audit_context
            .requirement_revision_id
        ),
        "project_snapshot_id": (
            context.audit_context
            .project_snapshot_id
        ),
    }

    frozen_sources = [
        {
            "source_path": (
                source.source_path
            ),
            "source_role": (
                source.source_role
            ),
            "markdown": (
                source.markdown
            ),
        }
        for source in (
            context.frozen_requirements
        )
    ]

    snapshot_payload = (
        context.project_snapshot
        .model_dump(
            mode="json"
        )
    )

    if not isinstance(snapshot_payload, dict):
        raise TypeError(
            "Project Snapshot payload must be an object"
        )

    snapshot_files = snapshot_payload.get(
        "files",
        [],
    )

    snapshot = {
        "schema_version": snapshot_payload.get(
            "schema_version"
        ),
        "project_snapshot_id": snapshot_payload.get(
            "project_snapshot_id"
        ),
        "created_at": snapshot_payload.get(
            "created_at"
        ),
        "head_commit": snapshot_payload.get(
            "head_commit"
        ),
        "fingerprint": snapshot_payload.get(
            "fingerprint"
        ),
        "file_count": (
            len(snapshot_files)
            if isinstance(snapshot_files, list)
            else 0
        ),
    }

    audit_plan = (
        context.audit_plan
        .model_dump(
            mode="json"
        )
    )

    added_checks = (
        _model_payloads(
            tuple(
                context.added_checks
            )
        )
    )

    evidence = (
        _model_payloads(
            tuple(
                context.evidence
            )
        )
    )

    check_results = (
        _model_payloads(
            tuple(
                context.check_results
            )
        )
    )

    executions = _compact_execution_payloads(
        tuple(
            context.executions
        )
    )

    correction_section = ""

    if protocol_correction_feedback is not None:
        correction_section = (
            "\n\n## Protocol correction\n"
            "\n"
            "Your previous candidate Audit Result was rejected by the "
            "Controller as protocol-invalid. The structured protocol "
            "errors are supplied below. Correct exactly these protocol "
            "issues and resubmit a complete candidate Audit Result. Do "
            "not change verdict semantics beyond what the authoritative "
            "Evidence supports, and do not omit Requirements, Checks, or "
            "contradictory Evidence.\n"
            "\n"
            "----- BEGIN CONTROLLER PROTOCOL ERRORS -----\n"
            + protocol_correction_feedback.strip()
            + "\n"
            "----- END CONTROLLER PROTOCOL ERRORS -----\n"
        )

    return (
        "You are the independent Task Auditor producing the final structured "
        "automated Requirement verdict for one completed Audit Cycle.\n"
        "\n"
        "## Authority\n"
        "\n"
        "Two classes of frozen authoritative sources are supplied below, each "
        "entry labeled with its source_role. Sources with source_role "
        "'requirement_contract' define the tracked Requirements and are the "
        "sole semantic product authority for Requirement IDs, Required flags, "
        "and Verification modes. Sources with source_role "
        "'authoritative_reference' are binding supporting specification: they "
        "explain and refine interpretation and acceptance context, but they "
        "can never create a Requirement ID or alter Required / Verification "
        "authority. Base every Requirement verdict only on tracked "
        "Requirements defined by the requirement_contract sources.\n"
        "\n"
        "The immutable Audit Plan is verification strategy, not proof.\n"
        "\n"
        "Existing Evidence and Check Results are authoritative audit artifacts "
        "for this exact Requirement Revision, Project Snapshot, and Audit "
        "Cycle. Compact controlled-execution facts are factual machine output "
        "and must not be treated as semantic Requirement satisfaction by "
        "themselves.\n"
        "\n"
        "You own the unavoidable semantic judgment of whether current Evidence "
        "actually demonstrates the behavior required by the original "
        "Requirement. The Controller will separately enforce mechanical "
        "validation rules.\n"
        "\n"
        "## Isolation\n"
        "\n"
        "This is a fresh final-verdict invocation. Do not rely on Development "
        "Agent history, PLAN completion claims, HANDOFF content, prior "
        "conversation memory, legacy completion conclusions, or repair "
        "reasoning.\n"
        "\n"
        "A verified snapshot-only product view may be available through the "
        "Controller-provided read-only inspection tools. You must not modify "
        "the product.\n"
        "\n"
        "## Final-verdict rules\n"
        "\n"
        "- Return only the structure required by the supplied JSON Schema.\n"
        "- Include every tracked Requirement exactly once.\n"
        "- Pure manual Requirements use automated_verdict=not_required.\n"
        "- Auto and hybrid Requirements require a real automated verdict: "
        "verified, confirmed_gap, or insufficient_evidence.\n"
        "- Do not propose new Checks, Evidence, executions, repairs, or other "
        "audit actions in this phase.\n"
        "- check_ids must identify Checks materially considered in the final "
        "Requirement verdict.\n"
        "- evidence_ids must identify Evidence materially considered in the "
        "final Requirement verdict.\n"
        "- clause_coverage must map authoritative REQ / ACC / FAIL clauses to "
        "actual Evidence IDs when automated verification is claimed.\n"
        "- precondition_usage must record materially relevant authoritative "
        "PRE clauses and the Checks that exercised or depended on them.\n"
        "- every authoritative Verification Constraint must be represented "
        "when proposing verified.\n"
        "- challenge_check_ids must identify actually executed challenge "
        "Checks used by the verdict.\n"
        "- Current contradictory Evidence cannot be silently omitted.\n"
        "- Evidence exclusion is exceptional and must use the explicit "
        "exclusion structure with supporting Evidence.\n"
        "- Any material uncertainty that could change Requirement satisfaction "
        "must be reported.\n"
        "- If material uncertainty remains, use insufficient_evidence rather "
        "than verified.\n"
        "- confirmed_gap requires current valid Evidence directly "
        "demonstrating a Requirement violation.\n"
        "- A passing command, zero exit code, successful test suite, or "
        "supporting Evidence item does not independently make a Requirement "
        "verified.\n"
        "- Do not claim TASK_COMPLETE. This output is only a candidate Audit "
        "Result for Controller validation.\n"
        "\n"
        "## Current audit identity\n"
        "\n"
        + _json_block(
            identity
        )
        + "\n\n"
        "## Frozen authoritative sources (contracts and references)\n"
        "\n"
        + _json_block(
            frozen_sources
        )
        + "\n\n"
        "## Current Project Snapshot\n"
        "\n"
        + _json_block(
            snapshot
        )
        + "\n\n"
        "## Immutable Phase A Audit Plan\n"
        "\n"
        + _json_block(
            audit_plan
        )
        + "\n\n"
        "## Phase B added Checks\n"
        "\n"
        + _json_block(
            added_checks
        )
        + "\n\n"
        "## Authoritative Evidence\n"
        "\n"
        + _json_block(
            evidence
        )
        + "\n\n"
        "## Authoritative Check Results\n"
        "\n"
        + _json_block(
            check_results
        )
        + "\n\n"
        "## Controlled execution compact facts\n"
        "\n"
        + _json_block(
            executions
        )
        + correction_section
    )
