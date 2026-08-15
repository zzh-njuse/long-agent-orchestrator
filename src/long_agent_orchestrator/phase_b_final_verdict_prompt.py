"""Final whole-cycle Task Auditor verdict prompt.

This prompt is used only after Phase B interaction has terminated and every
current Check has an authoritative final disposition.

It asks a fresh independent Task Auditor invocation to produce only the
bounded semantic verdict proposal required by the strict JSON schema. The
Controller separately owns every mechanical field of the final Audit
Result: canonical Evidence declarations, Check identity, challenge Check
identity, precondition traces, clause protocol keys, ordering, and audit
identity.

No further audit action is available in this phase.
"""

from __future__ import annotations

import json
from collections.abc import Mapping

from long_agent_orchestrator.audit_result import (
    _authoritative_clause_sets,
)
from long_agent_orchestrator.phase_b_audit_context import (
    PhaseBAuditContext,
)
from long_agent_orchestrator.requirement_contract_runtime import (
    ParsedRequirement,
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

def _requirement_digest(
    *,
    context: PhaseBAuditContext,
    requirements: Mapping[
        str,
        ParsedRequirement,
    ],
) -> list[
    dict[
        str,
        object,
    ]
]:
    """Render the closed authoritative identity sets per Requirement.

    Every identifier the Auditor may select is listed here exactly once.
    Evidence result and Check role/disposition are included because they
    are semantic judgment inputs; full Evidence payloads remain in the
    authoritative Evidence section below.
    """

    evidence_by_requirement: dict[
        str,
        dict[
            str,
            list[
                str,
            ],
        ],
    ] = {}

    for item in (
        context.evidence
    ):
        grouped = (
            evidence_by_requirement
            .setdefault(
                item.requirement_id,
                {},
            )
        )

        grouped.setdefault(
            item.result,
            [],
        ).append(
            item.evidence_id
        )

    checks_by_requirement: dict[
        str,
        list[
            dict[
                str,
                object,
            ],
        ],
    ] = {}

    for result in (
        context
        .check_results
    ):
        checks_by_requirement.setdefault(
            result.requirement_id,
            [],
        ).append(
            {
                "check_id": (
                    result
                    .check_id
                ),
                "role": (
                    result
                    .check_spec
                    .role
                ),
                "disposition": (
                    result
                    .disposition
                ),
            }
        )

    digest: list[
        dict[
            str,
            object,
        ]
    ] = []

    for requirement_id in sorted(
        requirements
    ):
        requirement = (
            requirements[
                requirement_id
            ]
        )

        (
            cover_refs,
            precondition_refs,
            constraint_refs,
        ) = _authoritative_clause_sets(
            requirement
        )

        digest.append(
            {
                "requirement_id": (
                    requirement_id
                ),
                "verification": (
                    requirement
                    .verification
                ),
                "allowed_clause_ids": (
                    sorted(
                        cover_refs
                    )
                ),
                "allowed_precondition_ids": (
                    sorted(
                        precondition_refs
                    )
                ),
                "allowed_verification_constraint_ids": (
                    sorted(
                        constraint_refs
                    )
                ),
                "available_evidence_ids_by_result": (
                    evidence_by_requirement
                    .get(
                        requirement_id,
                        {},
                    )
                ),
                "checks": (
                    checks_by_requirement
                    .get(
                        requirement_id,
                        [],
                    )
                ),
            }
        )

    return digest


def build_phase_b_final_verdict_prompt(
    *,
    context: PhaseBAuditContext,
    requirements: Mapping[
        str,
        ParsedRequirement,
    ],
    protocol_correction_feedback: (
        str
        | None
    ) = None,
) -> str:
    """Render authoritative input for one fresh final verdict invocation.

    ``protocol_correction_feedback`` is Controller-owned structured
    protocol-error feedback supplied only on a bounded correction attempt
    after a previous semantic verdict proposal was rejected.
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

    requirement_digest = (
        _requirement_digest(
            context=context,
            requirements=(
                requirements
            ),
        )
    )

    correction_section = ""

    if protocol_correction_feedback is not None:
        correction_section = (
            "\n\n## Protocol correction\n"
            "\n"
            "Your previous semantic verdict proposal was rejected by the "
            "Controller as protocol-invalid. The structured protocol "
            "errors are supplied below. Correct exactly these protocol "
            "issues and resubmit a complete semantic verdict proposal. Do "
            "not change verdict semantics beyond what the authoritative "
            "Evidence supports, and do not omit Requirements or select "
            "identifiers outside the authoritative sets.\n"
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
        "## Final-verdict responsibility split\n"
        "\n"
        "This invocation returns ONLY a semantic verdict proposal. You judge; "
        "the Controller accounts.\n"
        "\n"
        "You own and must provide:\n"
        "\n"
        "- automated_verdict for every tracked Requirement;\n"
        "- rationale and material_uncertainties;\n"
        "- clause_support: which authoritative clause each supporting "
        "Evidence item positively covers;\n"
        "- verification_constraints: whether each authoritative Verification "
        "Constraint is satisfied and by which Evidence;\n"
        "- evidence_exclusions: whether contradictory Evidence should be "
        "formally excluded, with reason_code, reason, and supporting "
        "Evidence;\n"
        "- verdict_evidence_ids: Evidence materially considered for the "
        "verdict that is not already referenced above (for example the "
        "contradiction carrying a confirmed_gap, or inconclusive context "
        "driving insufficient_evidence).\n"
        "\n"
        "The Controller derives mechanically. Never retype these:\n"
        "\n"
        "- final evidence_ids declarations;\n"
        "- check_ids and challenge_check_ids;\n"
        "- precondition_usage;\n"
        "- clause protocol keys and their spelling;\n"
        "- ordering, de-duplication, and audit identity.\n"
        "\n"
        "## Closed identifier rules\n"
        "\n"
        "- All identifiers are closed authoritative values provided by the "
        "Controller in the per-Requirement digest below.\n"
        "- Never invent an identifier. Never paraphrase, abbreviate, or "
        "substitute a descriptive name for a clause ID.\n"
        "- Descriptive wording belongs ONLY in rationale, reason, and "
        "material_uncertainties.\n"
        "- clause_support.clause_id must be selected from "
        "allowed_clause_ids; verification_constraints keys from "
        "allowed_verification_constraint_ids; every Evidence ID from the "
        "Requirement's available Evidence.\n"
        "- Selecting an unknown, cross-Requirement, or stale identifier is "
        "rejected fail-closed by the Controller; it is never auto-corrected.\n"
        "\n"
        "## Final-verdict rules\n"
        "\n"
        "- Return only the structure required by the supplied JSON Schema.\n"
        "- Include every tracked Requirement exactly once.\n"
        "- Pure manual Requirements use automated_verdict=not_required with "
        "no other artifacts.\n"
        "- Auto and hybrid Requirements require a real automated verdict: "
        "verified, confirmed_gap, or insufficient_evidence.\n"
        "- For verified, clause_support must positively cover every "
        "allowed_clause_id, and every allowed Verification Constraint must "
        "be represented as satisfied with supporting Evidence.\n"
        "- Only Evidence with result=supports may appear in clause_support "
        "or as satisfied Verification Constraint support.\n"
        "- Do not propose new Checks, Evidence, executions, repairs, or "
        "other audit actions in this phase.\n"
        "- Current contradictory Evidence blocks verified unless it is "
        "explicitly excluded with supporting Evidence; exclusion is "
        "exceptional and must use the exclusion structure.\n"
        "- Any material uncertainty that could change Requirement "
        "satisfaction must be reported; if material uncertainty remains, "
        "use insufficient_evidence rather than verified.\n"
        "- confirmed_gap requires current valid Evidence directly "
        "demonstrating a Requirement violation.\n"
        "- A passing command, zero exit code, successful test suite, or "
        "supporting Evidence item does not independently make a Requirement "
        "verified.\n"
        "- Do not claim TASK_COMPLETE. This output is only a semantic "
        "proposal for Controller canonicalization and validation.\n"
        "\n"
        "## Worked semantic-proposal example\n"
        "\n"
        "Requirement REQ-EXAMPLE-1 (verification=auto) has authoritative "
        "clauses [\"REQ\"], allowed Verification Constraints [], and "
        "available Evidence:\n"
        "\n"
        "- EVID-000101 (supports), EVID-000102 (contradicts), "
        "EVID-000103 (supports).\n"
        "\n"
        "Judgment: the Requirement is verified on EVID-000101 and "
        "EVID-000103; the EVID-000102 contradiction is a verification error "
        "superseded by EVID-000103. The semantic proposal is exactly:\n"
        "\n"
        + _json_block(
            {
                "schema_version": 1,
                "requirements": {
                    "REQ-EXAMPLE-1": {
                        "automated_verdict": (
                            "verified"
                        ),
                        "verdict_evidence_ids": [],
                        "clause_support": [
                            {
                                "clause_id": "REQ",
                                "evidence_ids": [
                                    "EVID-000101",
                                    "EVID-000103",
                                ],
                            }
                        ],
                        "verification_constraints": {},
                        "evidence_exclusions": [
                            {
                                "evidence_id": (
                                    "EVID-000102"
                                ),
                                "reason_code": (
                                    "verification_error"
                                ),
                                "reason": (
                                    "The failed verification run used "
                                    "a broken harness; EVID-000103 is "
                                    "a later complete passing run."
                                ),
                                "supporting_evidence_ids": [
                                    "EVID-000103",
                                ],
                            }
                        ],
                        "material_uncertainties": [],
                        "rationale": (
                            "Current complete verification covers the "
                            "Required behavior; the earlier failure is "
                            "attributable to the harness, not the product."
                        ),
                    }
                },
            }
        )
        + "\n"
        "Note that EVID-000102 is referenced only by the exclusion: the "
        "Controller declares it, binds Checks, and compiles every "
        "mechanical field. Never write clause keys, Check IDs, or "
        "declarations yourself.\n"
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
        "## Per-Requirement authoritative digest (closed identity sets)\n"
        "\n"
        "Each entry lists every identifier you may select for that "
        "Requirement: allowed clause IDs, allowed precondition IDs, allowed "
        "Verification Constraint IDs, the available Evidence IDs grouped by "
        "result, and the current Checks with role and disposition. Full "
        "Evidence summaries are in the Authoritative Evidence section "
        "below.\n"
        "\n"
        + _json_block(
            requirement_digest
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
