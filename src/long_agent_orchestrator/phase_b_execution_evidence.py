"""Controller-owned Evidence accounting for execution-bound Phase B Results.

The live cycle-011 R2 failure established the ownership split for a Check
Result proposal that is bound to a controlled execution:

    MODEL JUDGES
        check_id, disposition, execution_id, outcome,
        disposition_reason, related_check_ids.

    CONTROLLER ACCOUNTS / REPRESENTS
        the concrete execution-backed EVID identities. The Check identity,
        the EXEC binding, the Audit Cycle, the Requirement Revision, the
        Project Snapshot, and the authoritative Evidence store are already
        Controller-owned, so the supporting Evidence set for one bound EXEC
        is mechanically derivable and never a model memory task.

    VALIDATOR CHECKS
        ``phase_b_ingestion`` preflight rejects an execution-bound proposal
        with no eligible current-cycle Evidence, and ``check_result``
        persistence revalidates every authoritative Evidence binding
        independently of this module.

The Auditor historically echoed concrete EVID identifiers for these Results
and could echo a historical-cycle identity whose numeric suffix happened to
match. This module removes that authority: an execution-bound proposal's
``evidence_ids`` are ignored, and the authoritative identities are resolved
from the CURRENT Audit Cycle's Controller-committed Evidence store by the
full authority tuple. Historical-cycle Evidence is never eligible, no
nearest-ID or numeric-suffix repair exists, and no semantic outcome is ever
inferred from Evidence.

Static-only Results (``execution_id`` absent) keep the Auditor's semantic
Evidence selection: choosing among static-inspection observations is a
judgment, not a mechanical consequence of an EXEC binding.
"""

from __future__ import annotations

from pathlib import Path

from long_agent_orchestrator.evidence_store import (
    list_evidence,
)
from long_agent_orchestrator.phase_b_protocol import (
    CandidateCheckResultProposal,
)


class PhaseBExecutionEvidenceError(
    ValueError
):
    """Base error for Controller-owned execution-bound Evidence accounting."""


class PhaseBExecutionEvidenceResolutionError(
    PhaseBExecutionEvidenceError
):
    """No Controller-committed current-cycle Evidence satisfies the authority tuple."""


def resolve_execution_bound_evidence_ids(
    *,
    task_directory: Path,
    audit_cycle: int,
    requirement_id: str,
    requirement_revision_id: str,
    project_snapshot_id: str,
    execution_id: str,
) -> tuple[
    str,
    ...
]:
    """Return every current-cycle Evidence identity bound to one EXEC.

    Eligibility is the complete authority tuple: the Evidence record must be
    Controller-committed in the CURRENT Audit Cycle, belong to the Check's
    Requirement, carry the frozen Requirement Revision and Project Snapshot,
    and originate from exactly the proposed controlled execution.

    The result is deterministic: all eligible identities are retained in
    Evidence-ID order. Zero eligible identities is returned as an empty
    tuple; callers decide how to fail closed.

    This function never repairs, guesses, or crosses Audit Cycles, and never
    inspects a model-supplied Evidence identity.
    """

    eligible = [
        item.evidence_id
        for item in list_evidence(
            task_directory=(
                task_directory
            ),
            audit_cycle=(
                audit_cycle
            ),
        )
        if (
            item.requirement_id
            == requirement_id
            and (
                item
                .requirement_revision_id
                == requirement_revision_id
            )
            and (
                item
                .project_snapshot_id
                == project_snapshot_id
            )
            and (
                item
                .source_execution_id
                == execution_id
            )
        )
    ]

    return tuple(
        sorted(
            eligible
        )
    )


def authority_tuple_detail(
    *,
    check_id: str,
    execution_id: str,
    audit_cycle: int,
    requirement_id: str,
    requirement_revision_id: str,
    project_snapshot_id: str,
) -> str:
    """Render one precise fail-closed description of the authority tuple."""

    return (
        f"{check_id} / {execution_id}: "
        "no Controller-committed current-cycle "
        "Evidence matches the authority tuple "
        f"(audit_cycle={audit_cycle}, "
        f"requirement_id={requirement_id}, "
        f"requirement_revision_id="
        f"{requirement_revision_id}, "
        f"project_snapshot_id="
        f"{project_snapshot_id})"
    )


def authoritative_result_evidence_ids(
    *,
    task_directory: Path,
    audit_cycle: int,
    proposal: CandidateCheckResultProposal,
    requirement_id: str,
    requirement_revision_id: str,
    project_snapshot_id: str,
) -> tuple[
    str,
    ...
]:
    """Return the authoritative Evidence identities for one Result proposal.

    Static-only proposals keep the Auditor's semantic Evidence selection
    verbatim. Execution-bound proposals never trust model-echoed
    ``evidence_ids``: the identities are resolved mechanically from
    Controller-committed current-cycle Evidence, and a legacy model echo
    cannot make a stale or fabricated identity authoritative.

    Fails closed when an execution-bound proposal resolves to zero eligible
    current-cycle Evidence.
    """

    if (
        proposal.execution_id
        is None
    ):
        return (
            proposal
            .evidence_ids
        )

    resolved = (
        resolve_execution_bound_evidence_ids(
            task_directory=(
                task_directory
            ),
            audit_cycle=(
                audit_cycle
            ),
            requirement_id=(
                requirement_id
            ),
            requirement_revision_id=(
                requirement_revision_id
            ),
            project_snapshot_id=(
                project_snapshot_id
            ),
            execution_id=(
                proposal
                .execution_id
            ),
        )
    )

    if not resolved:
        raise (
            PhaseBExecutionEvidenceResolutionError(
                authority_tuple_detail(
                    check_id=(
                        proposal
                        .check_id
                    ),
                    execution_id=(
                        proposal
                        .execution_id
                    ),
                    audit_cycle=(
                        audit_cycle
                    ),
                    requirement_id=(
                        requirement_id
                    ),
                    requirement_revision_id=(
                        requirement_revision_id
                    ),
                    project_snapshot_id=(
                        project_snapshot_id
                    ),
                )
            )
        )

    return resolved


def canonical_result_candidate_payload(
    *,
    task_directory: Path,
    audit_cycle: int,
    proposal: CandidateCheckResultProposal,
    requirement_id: str,
    requirement_revision_id: str,
    project_snapshot_id: str,
) -> dict[
    str,
    object,
]:
    """Return one Result proposal's digest payload under Controller accounting.

    Identical to the proposal's own canonical JSON dump except that an
    execution-bound proposal's ``evidence_ids`` are replaced by the
    Controller-resolved authoritative identities. Durable transaction
    intent digests therefore bind exactly the semantic payload the
    Controller persists, while the stored candidate turn keeps the
    Auditor's verbatim output for recovery and audit trail.

    Digest callers must recompute this payload at validation time from the
    same Controller-owned state; a persisted artifact that disagrees with
    the canonical resolution fails closed.
    """

    payload: dict[
        str,
        object,
    ] = (
        proposal
        .model_dump(
            mode="json"
        )
    )

    if (
        proposal.execution_id
        is None
    ):
        return payload

    payload[
        "evidence_ids"
    ] = list(
        authoritative_result_evidence_ids(
            task_directory=(
                task_directory
            ),
            audit_cycle=(
                audit_cycle
            ),
            proposal=(
                proposal
            ),
            requirement_id=(
                requirement_id
            ),
            requirement_revision_id=(
                requirement_revision_id
            ),
            project_snapshot_id=(
                project_snapshot_id
            ),
        )
    )

    return payload
