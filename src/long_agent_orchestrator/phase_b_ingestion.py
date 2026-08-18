"""Controller-side preflight for candidate Task Audit Phase B turns.

A Phase B turn is non-authoritative model output.

Before any candidate action may mutate authoritative audit runtime state, the
Controller preflights the entire turn against:

- the current Audit Cycle;
- the frozen Requirement Revision;
- the complete current-cycle Check universe;
- existing Evidence bindings;
- immutable Check Result state;
- the current Project Snapshot.

This module performs no authoritative persistence.

The purpose of this boundary is batch atomicity at the protocol layer: one bad
action rejects the whole candidate turn before any CHK, EVID, or Check Result
artifact can be created.

Controlled execution is split across Controller boundaries. Therefore:

- static-inspection observations are eligible for preflight;
- execution requests are resolved to authoritative current-cycle Checks but
  are not executed by this module;
- execution-backed observations and executed Check Result proposals must name
  immutable controlled-execution provenance already persisted by Controller.

Evidence ownership at this boundary follows the project ownership rule. An
execution-bound Check Result proposal carries only Auditor semantics; the
supporting Evidence identities are Controller-accounted from the current
Audit Cycle store (see ``phase_b_execution_evidence``), and a proposal whose
bound EXEC has no eligible current-cycle Evidence fails closed. Static-only
Results keep the Auditor's semantic Evidence selection.

A later persistence layer may consume only a successfully returned preflight
result.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from long_agent_orchestrator.audit_plan import (
    AuditPlanDocument,
    AuditPlanValidationIssue,
    load_audit_plan,
    validate_check_spec_against_requirement,
)
from long_agent_orchestrator.audit_runtime import (
    load_audit_context,
)
from long_agent_orchestrator.audit_snapshot_guard import (
    assert_audit_cycle_snapshot_current,
)
from long_agent_orchestrator.check_result import (
    check_result_path,
)
from long_agent_orchestrator.controlled_execution_provenance import (
    ControlledExecutionProvenanceError,
    load_execution_provenance,
)
from long_agent_orchestrator.evidence_store import (
    EvidenceStoreError,
    load_evidence,
)
from long_agent_orchestrator.phase_b_check_registry import (
    PhaseBAddedCheckDocument,
    list_phase_b_added_checks,
)
from long_agent_orchestrator.phase_b_execution_evidence import (
    authority_tuple_detail,
    resolve_execution_bound_evidence_ids,
)
from long_agent_orchestrator.phase_b_protocol import (
    PHASE_B_MAX_ADD_CHECK_PROPOSALS,
    PHASE_B_MAX_CHECK_RESULT_PROPOSALS,
    PHASE_B_MAX_EXECUTION_REQUESTS,
    PHASE_B_MAX_OBSERVATIONS,
    CandidateCheckResultProposal,
    CandidateControlledExecutionRequest,
    CandidatePhaseBAddedCheck,
    CandidatePhaseBTurn,
    CandidateTaskAuditorObservation,
)
from long_agent_orchestrator.requirement_revision import (
    parse_frozen_requirement_revision,
)

PhaseBPreflightActionKind = Literal[
    "add_check_proposal",
    "observation",
    "execution_request",
    "check_result_proposal",
    "phase_complete",
]

PhaseBPreflightIssueType = Literal[
    "unknown_requirement",
    "invalid_added_check_spec",
    "unknown_check",
    "check_already_finalized",
    "unsupported_observation_evidence_type",
    "invalid_static_inspection_result",
    "invalid_execution",
    "execution_identity_mismatch",
    "execution_task_mismatch",
    "execution_cycle_mismatch",
    "execution_requirement_mismatch",
    "execution_revision_mismatch",
    "execution_snapshot_mismatch",
    "execution_check_mismatch",
    "execution_method_mismatch",
    "duplicate_check_result_proposal",
    "observation_result_same_turn",
    "execution_result_same_turn",
    "terminal_turn_has_actions",
    "empty_nonterminal_turn",
    "premature_phase_complete",
    "controlled_observation_missing_execution",
    "static_observation_has_execution",
    "result_self_reference",
    "executed_result_missing_outcome",
    "executed_result_missing_evidence",
    "executed_result_no_bound_evidence",
    "non_executed_result_missing_reason",
    "non_executed_result_has_execution",
    "non_executed_result_has_outcome",
    "unknown_related_check",
    "invalid_evidence",
    "evidence_requirement_mismatch",
    "evidence_revision_mismatch",
    "evidence_snapshot_mismatch",
    "evidence_execution_mismatch",
    "batch_limit_exceeded",
]


class PhaseBPreflightError(
    ValueError
):
    """Base error for Controller-side Phase B preflight."""


@dataclass(
    frozen=True,
    slots=True,
)
class PhaseBPreflightIssue:
    """One mechanically actionable candidate-turn preflight issue."""

    action_kind: PhaseBPreflightActionKind
    action_index: int
    type: PhaseBPreflightIssueType
    check_id: str | None = None
    requirement_id: str | None = None
    detail: str | None = None


class PhaseBPreflightValidationError(
    PhaseBPreflightError
):
    """The candidate Phase B turn cannot safely enter persistence."""

    def __init__(
        self,
        issues: tuple[
            PhaseBPreflightIssue,
            ...
        ],
    ) -> None:
        if not issues:
            raise ValueError(
                "PhaseBPreflightValidationError "
                "requires at least one issue"
            )

        self.issues = issues

        summary = "; ".join(
            (
                issue.type
                + (
                    f"[{issue.check_id}]"
                    if issue.check_id
                    else ""
                )
                + (
                    f"[{issue.requirement_id}]"
                    if (
                        issue.requirement_id
                        and issue.check_id is None
                    )
                    else ""
                )
            )
            for issue in issues
        )

        super().__init__(
            "Phase B preflight failed: "
            + summary
        )


@dataclass(
    frozen=True,
    slots=True,
)
class ResolvedPhaseBObservation:
    """Observation with Controller-resolved authoritative Requirement identity."""

    requirement_id: str
    candidate: CandidateTaskAuditorObservation


@dataclass(
    frozen=True,
    slots=True,
)
class ResolvedPhaseBExecutionRequest:
    """Execution request with Controller-resolved Requirement identity."""

    requirement_id: str
    candidate: CandidateControlledExecutionRequest


@dataclass(
    frozen=True,
    slots=True,
)
class ResolvedPhaseBCheckResultProposal:
    """Result proposal with Controller-resolved Requirement identity."""

    requirement_id: str
    candidate: CandidateCheckResultProposal


@dataclass(
    frozen=True,
    slots=True,
)
class PhaseBPreflightResult:
    """Successfully validated, still non-authoritative Phase B candidate turn."""

    project_snapshot_id: str

    add_check_proposals: tuple[
        CandidatePhaseBAddedCheck,
        ...
    ]

    observations: tuple[
        ResolvedPhaseBObservation,
        ...
    ]

    check_result_proposals: tuple[
        ResolvedPhaseBCheckResultProposal,
        ...
    ]

    phase_complete_requested: bool

    execution_requests: tuple[
        ResolvedPhaseBExecutionRequest,
        ...
    ] = ()


@dataclass(
    frozen=True,
    slots=True,
)
class _CurrentCheck:
    requirement_id: str


def _phase_a_check_universe(
    plan: AuditPlanDocument,
) -> dict[
    str,
    _CurrentCheck,
]:
    """Extract Controller-owned Phase A Check → Requirement bindings."""
    result: dict[
        str,
        _CurrentCheck,
    ] = {}

    for (
        requirement_id,
        requirement_plan,
    ) in plan.requirements.items():
        for check in (
            requirement_plan.checks
        ):
            if check.check_id in result:
                raise PhaseBPreflightError(
                    "duplicate Check identity "
                    "in audit-plan.json: "
                    f"{check.check_id}"
                )

            result[
                check.check_id
            ] = _CurrentCheck(
                requirement_id=(
                    requirement_id
                )
            )

    return result


def _current_check_universe(
    *,
    plan: AuditPlanDocument,
    added_checks: tuple[
        PhaseBAddedCheckDocument,
        ...
    ],
) -> dict[
    str,
    _CurrentCheck,
]:
    """Combine frozen Phase A and Controller-registered Phase B Checks."""
    result = (
        _phase_a_check_universe(
            plan
        )
    )

    for added in added_checks:
        check_id = (
            added.check_id
        )
        requirement_id = (
            added.requirement_id
        )

        if check_id in result:
            raise PhaseBPreflightError(
                "duplicate current-cycle "
                "Check identity: "
                f"{check_id}"
            )

        result[
            check_id
        ] = _CurrentCheck(
            requirement_id=(
                requirement_id
            )
        )

    return result


def _check_is_finalized(
    *,
    task_directory: Path,
    audit_cycle: int,
    check_id: str,
) -> bool:
    path = check_result_path(
        task_directory,
        audit_cycle=audit_cycle,
        check_id=check_id,
    )

    return path.exists()


def _format_check_spec_issue(
    issue: AuditPlanValidationIssue,
) -> str:
    clauses = tuple(
        issue.clauses
    )
    field_name = (
        issue.field_name
    )

    parts = [
        str(
            issue.type
        ),
    ]

    if field_name:
        parts.append(
            f"field={field_name}"
        )

    if clauses:
        parts.append(
            "clauses="
            + ",".join(
                str(clause)
                for clause in clauses
            )
        )

    return "; ".join(
        parts
    )


def _preflight_observation_execution(
    *,
    task_directory: Path,
    audit_cycle: int,
    expected_task_id: str,
    check_id: str,
    requirement_id: str,
    requirement_revision_id: str,
    project_snapshot_id: str,
    evidence_type: str,
    execution_id: str,
    action_index: int,
) -> list[
    PhaseBPreflightIssue
]:
    """Validate one semantic Observation against immutable EXEC facts."""

    try:
        execution = (
            load_execution_provenance(
                task_directory=(
                    task_directory
                ),
                audit_cycle=audit_cycle,
                execution_id=(
                    execution_id
                ),
            )
        )
    except (
        ControlledExecutionProvenanceError,
        FileNotFoundError,
    ) as exc:
        return [
            PhaseBPreflightIssue(
                action_kind="observation",
                action_index=action_index,
                type="invalid_execution",
                check_id=check_id,
                requirement_id=(
                    requirement_id
                ),
                detail=(
                    f"{execution_id}: "
                    f"{exc}"
                ),
            )
        ]

    issues: list[
        PhaseBPreflightIssue
    ] = []

    def mismatch(
        *,
        issue_type: PhaseBPreflightIssueType,
        expected: object,
        actual: object,
    ) -> None:
        issues.append(
            PhaseBPreflightIssue(
                action_kind="observation",
                action_index=(
                    action_index
                ),
                type=issue_type,
                check_id=check_id,
                requirement_id=(
                    requirement_id
                ),
                detail=(
                    f"{execution_id}: "
                    f"expected {expected}, "
                    f"got {actual}"
                ),
            )
        )

    if (
        execution.execution_id
        != execution_id
    ):
        mismatch(
            issue_type=(
                "execution_identity_mismatch"
            ),
            expected=execution_id,
            actual=execution.execution_id,
        )

    if (
        execution.task_id
        != expected_task_id
    ):
        mismatch(
            issue_type=(
                "execution_task_mismatch"
            ),
            expected=expected_task_id,
            actual=execution.task_id,
        )

    if (
        execution.audit_cycle
        != audit_cycle
    ):
        mismatch(
            issue_type=(
                "execution_cycle_mismatch"
            ),
            expected=audit_cycle,
            actual=execution.audit_cycle,
        )

    if (
        execution.requirement_id
        != requirement_id
    ):
        mismatch(
            issue_type=(
                "execution_requirement_mismatch"
            ),
            expected=requirement_id,
            actual=(
                execution.requirement_id
            ),
        )

    if (
        execution.requirement_revision_id
        != requirement_revision_id
    ):
        mismatch(
            issue_type=(
                "execution_revision_mismatch"
            ),
            expected=(
                requirement_revision_id
            ),
            actual=(
                execution
                .requirement_revision_id
            ),
        )

    if (
        execution.project_snapshot_id
        != project_snapshot_id
    ):
        mismatch(
            issue_type=(
                "execution_snapshot_mismatch"
            ),
            expected=project_snapshot_id,
            actual=(
                execution
                .project_snapshot_id
            ),
        )

    if (
        execution.check_id
        != check_id
    ):
        mismatch(
            issue_type=(
                "execution_check_mismatch"
            ),
            expected=check_id,
            actual=execution.check_id,
        )

    if (
        execution.requested_method
        != evidence_type
    ):
        mismatch(
            issue_type=(
                "execution_method_mismatch"
            ),
            expected=evidence_type,
            actual=(
                execution.requested_method
            ),
        )

    return issues


def _preflight_result_execution(
    *,
    task_directory: Path,
    audit_cycle: int,
    expected_task_id: str,
    check_id: str,
    requirement_id: str,
    requirement_revision_id: str,
    project_snapshot_id: str,
    execution_id: str,
    action_index: int,
) -> list[
    PhaseBPreflightIssue
]:
    """Validate an executed Result proposal against immutable EXEC facts."""

    try:
        execution = (
            load_execution_provenance(
                task_directory=(
                    task_directory
                ),
                audit_cycle=audit_cycle,
                execution_id=(
                    execution_id
                ),
            )
        )
    except (
        ControlledExecutionProvenanceError,
        FileNotFoundError,
    ) as exc:
        return [
            PhaseBPreflightIssue(
                action_kind=(
                    "check_result_proposal"
                ),
                action_index=action_index,
                type="invalid_execution",
                check_id=check_id,
                requirement_id=(
                    requirement_id
                ),
                detail=(
                    f"{execution_id}: "
                    f"{exc}"
                ),
            )
        ]

    issues: list[
        PhaseBPreflightIssue
    ] = []

    def mismatch(
        *,
        issue_type: PhaseBPreflightIssueType,
        expected: object,
        actual: object,
    ) -> None:
        issues.append(
            PhaseBPreflightIssue(
                action_kind=(
                    "check_result_proposal"
                ),
                action_index=(
                    action_index
                ),
                type=issue_type,
                check_id=check_id,
                requirement_id=(
                    requirement_id
                ),
                detail=(
                    f"{execution_id}: "
                    f"expected {expected}, "
                    f"got {actual}"
                ),
            )
        )

    if (
        execution.execution_id
        != execution_id
    ):
        mismatch(
            issue_type=(
                "execution_identity_mismatch"
            ),
            expected=execution_id,
            actual=execution.execution_id,
        )

    if (
        execution.task_id
        != expected_task_id
    ):
        mismatch(
            issue_type=(
                "execution_task_mismatch"
            ),
            expected=expected_task_id,
            actual=execution.task_id,
        )

    if (
        execution.audit_cycle
        != audit_cycle
    ):
        mismatch(
            issue_type=(
                "execution_cycle_mismatch"
            ),
            expected=audit_cycle,
            actual=execution.audit_cycle,
        )

    if (
        execution.requirement_id
        != requirement_id
    ):
        mismatch(
            issue_type=(
                "execution_requirement_mismatch"
            ),
            expected=requirement_id,
            actual=(
                execution.requirement_id
            ),
        )

    if (
        execution.requirement_revision_id
        != requirement_revision_id
    ):
        mismatch(
            issue_type=(
                "execution_revision_mismatch"
            ),
            expected=(
                requirement_revision_id
            ),
            actual=(
                execution
                .requirement_revision_id
            ),
        )

    if (
        execution.project_snapshot_id
        != project_snapshot_id
    ):
        mismatch(
            issue_type=(
                "execution_snapshot_mismatch"
            ),
            expected=project_snapshot_id,
            actual=(
                execution
                .project_snapshot_id
            ),
        )

    if (
        execution.check_id
        != check_id
    ):
        mismatch(
            issue_type=(
                "execution_check_mismatch"
            ),
            expected=check_id,
            actual=execution.check_id,
        )

    return issues


def _preflight_existing_evidence(
    *,
    task_directory: Path,
    audit_cycle: int,
    check_id: str,
    requirement_id: str,
    requirement_revision_id: str,
    project_snapshot_id: str,
    expected_execution_id: (
        str | None
    ) = None,
    require_static_only: bool = False,
    evidence_ids: tuple[
        str,
        ...
    ],
    action_index: int,
) -> list[
    PhaseBPreflightIssue
]:
    issues: list[
        PhaseBPreflightIssue
    ] = []

    for evidence_id in evidence_ids:
        try:
            evidence = load_evidence(
                task_directory=(
                    task_directory
                ),
                audit_cycle=(
                    audit_cycle
                ),
                evidence_id=(
                    evidence_id
                ),
            )
        except (
            EvidenceStoreError,
            FileNotFoundError,
        ) as exc:
            issues.append(
                PhaseBPreflightIssue(
                    action_kind=(
                        "check_result_proposal"
                    ),
                    action_index=(
                        action_index
                    ),
                    type="invalid_evidence",
                    check_id=check_id,
                    requirement_id=(
                        requirement_id
                    ),
                    detail=(
                        f"{evidence_id}: "
                        f"{exc}"
                    ),
                )
            )
            continue

        if (
            evidence.requirement_id
            != requirement_id
        ):
            issues.append(
                PhaseBPreflightIssue(
                    action_kind=(
                        "check_result_proposal"
                    ),
                    action_index=(
                        action_index
                    ),
                    type=(
                        "evidence_requirement_mismatch"
                    ),
                    check_id=check_id,
                    requirement_id=(
                        requirement_id
                    ),
                    detail=(
                        f"{evidence_id} belongs "
                        "to requirement "
                        f"{evidence.requirement_id}"
                    ),
                )
            )

        if (
            evidence.requirement_revision_id
            != requirement_revision_id
        ):
            issues.append(
                PhaseBPreflightIssue(
                    action_kind=(
                        "check_result_proposal"
                    ),
                    action_index=(
                        action_index
                    ),
                    type=(
                        "evidence_revision_mismatch"
                    ),
                    check_id=check_id,
                    requirement_id=(
                        requirement_id
                    ),
                    detail=evidence_id,
                )
            )

        if (
            evidence.project_snapshot_id
            != project_snapshot_id
        ):
            issues.append(
                PhaseBPreflightIssue(
                    action_kind=(
                        "check_result_proposal"
                    ),
                    action_index=(
                        action_index
                    ),
                    type=(
                        "evidence_snapshot_mismatch"
                    ),
                    check_id=check_id,
                    requirement_id=(
                        requirement_id
                    ),
                    detail=evidence_id,
                )
            )

        if (
            require_static_only
            and (
                evidence.type
                != "static_inspection"
                or evidence.source_execution_id
                is not None
            )
        ):
            issues.append(
                PhaseBPreflightIssue(
                    action_kind=(
                        "check_result_proposal"
                    ),
                    action_index=(
                        action_index
                    ),
                    type=(
                        "evidence_execution_mismatch"
                    ),
                    check_id=check_id,
                    requirement_id=(
                        requirement_id
                    ),
                    detail=(
                        f"{evidence_id}: static "
                        "Result requires "
                        "static_inspection Evidence "
                        "without source_execution_id; "
                        f"got type={evidence.type}, "
                        "source_execution_id="
                        f"{evidence.source_execution_id}"
                    ),
                )
            )

        if (
            expected_execution_id
            is not None
            and evidence.source_execution_id
            != expected_execution_id
        ):
            issues.append(
                PhaseBPreflightIssue(
                    action_kind=(
                        "check_result_proposal"
                    ),
                    action_index=(
                        action_index
                    ),
                    type=(
                        "evidence_execution_mismatch"
                    ),
                    check_id=check_id,
                    requirement_id=(
                        requirement_id
                    ),
                    detail=(
                        f"{evidence_id}: expected "
                        f"{expected_execution_id}, "
                        "got "
                        f"{evidence.source_execution_id}"
                    ),
                )
            )

    return issues


def preflight_phase_b_turn(
    *,
    repository_path: Path,
    task_directory: Path,
    audit_cycle: int,
    expected_task_id: str,
    turn: CandidatePhaseBTurn,
) -> PhaseBPreflightResult:
    """Preflight one whole Phase B candidate turn without persistence.

    Snapshot validity is asserted both before and after validation.

    Any issue rejects the entire batch. This function never calls:

        register_phase_b_added_check()
        persist_evidence()
        persist_check_result()
    """
    snapshot_before = (
        assert_audit_cycle_snapshot_current(
            repository_path=(
                repository_path
            ),
            task_directory=(
                task_directory
            ),
            audit_cycle=audit_cycle,
        )
    )

    context = load_audit_context(
        task_directory=(
            task_directory
        ),
        audit_cycle=audit_cycle,
    )

    plan = load_audit_plan(
        task_directory=(
            task_directory
        ),
        audit_cycle=audit_cycle,
        expected_task_id=(
            expected_task_id
        ),
    )

    added_checks = (
        list_phase_b_added_checks(
            task_directory=(
                task_directory
            ),
            audit_cycle=audit_cycle,
            expected_task_id=(
                expected_task_id
            ),
        )
    )

    requirements = (
        parse_frozen_requirement_revision(
            task_directory=(
                task_directory
            ),
            requirement_revision_id=(
                context
                .requirement_revision_id
            ),
        )
    )

    checks = (
        _current_check_universe(
            plan=plan,
            added_checks=(
                added_checks
            ),
        )
    )

    issues: list[
        PhaseBPreflightIssue
    ] = []

    def reject_oversized_batch(
        *,
        action_kind: PhaseBPreflightActionKind,
        size: int,
        limit: int,
    ) -> None:
        if size <= limit:
            return

        issues.append(
            PhaseBPreflightIssue(
                action_kind=action_kind,
                action_index=limit + 1,
                type="batch_limit_exceeded",
                detail=(
                    f"{action_kind} batch contains "
                    f"{size} items; maximum is {limit}"
                ),
            )
        )

    reject_oversized_batch(
        action_kind="add_check_proposal",
        size=len(turn.add_check_proposals),
        limit=PHASE_B_MAX_ADD_CHECK_PROPOSALS,
    )
    reject_oversized_batch(
        action_kind="observation",
        size=len(turn.observations),
        limit=PHASE_B_MAX_OBSERVATIONS,
    )
    reject_oversized_batch(
        action_kind="execution_request",
        size=len(turn.execution_requests),
        limit=PHASE_B_MAX_EXECUTION_REQUESTS,
    )
    reject_oversized_batch(
        action_kind="check_result_proposal",
        size=len(turn.check_result_proposals),
        limit=PHASE_B_MAX_CHECK_RESULT_PROPOSALS,
    )

    if issues:
        raise PhaseBPreflightValidationError(
            tuple(issues)
        )

    validated_added_checks: list[
        CandidatePhaseBAddedCheck
    ] = []

    resolved_observations: list[
        ResolvedPhaseBObservation
    ] = []

    resolved_results: list[
        ResolvedPhaseBCheckResultProposal
    ] = []

    resolved_execution_requests: list[
        ResolvedPhaseBExecutionRequest
    ] = []

    result_target_counts: dict[
        str,
        int,
    ] = {}

    for result_proposal in (
        turn.check_result_proposals
    ):
        result_target_counts[
            result_proposal.check_id
        ] = (
            result_target_counts.get(
                result_proposal.check_id,
                0,
            )
            + 1
        )

    result_target_ids = set(
        result_target_counts
    )

    has_actions = any(
        (
            turn.add_check_proposals,
            turn.observations,
            turn.execution_requests,
            turn.check_result_proposals,
        )
    )

    if turn.phase_complete and has_actions:
        issues.append(
            PhaseBPreflightIssue(
                action_kind="phase_complete",
                action_index=1,
                type="terminal_turn_has_actions",
                detail=(
                    "phase_complete=true requires "
                    "an action-free terminal turn"
                ),
            )
        )

    if not turn.phase_complete and not has_actions:
        issues.append(
            PhaseBPreflightIssue(
                action_kind="phase_complete",
                action_index=1,
                type="empty_nonterminal_turn",
                detail=(
                    "a non-terminal Phase B turn "
                    "must contain at least one action"
                ),
            )
        )

    if turn.phase_complete:
        for check_id, authoritative in sorted(
            checks.items()
        ):
            if _check_is_finalized(
                task_directory=task_directory,
                audit_cycle=audit_cycle,
                check_id=check_id,
            ):
                continue

            issues.append(
                PhaseBPreflightIssue(
                    action_kind="phase_complete",
                    action_index=1,
                    type="premature_phase_complete",
                    check_id=check_id,
                    requirement_id=(
                        authoritative.requirement_id
                    ),
                    detail=(
                        "phase_complete=true requires "
                        "every current-cycle Check to "
                        "already have an authoritative "
                        "final Check Result"
                    ),
                )
            )

    for index, added_proposal in enumerate(
        turn.add_check_proposals,
        start=1,
    ):
        requirement = requirements.get(
            added_proposal.requirement_id
        )

        if requirement is None:
            issues.append(
                PhaseBPreflightIssue(
                    action_kind=(
                        "add_check_proposal"
                    ),
                    action_index=index,
                    type=(
                        "unknown_requirement"
                    ),
                    requirement_id=(
                        added_proposal
                        .requirement_id
                    ),
                )
            )
            continue

        check_issues = (
            validate_check_spec_against_requirement(
                requirement_id=(
                    added_proposal
                    .requirement_id
                ),
                check_number=index,
                check=(
                    added_proposal
                    .check_spec
                ),
                requirement=requirement,
            )
        )

        if check_issues:
            for check_issue in (
                check_issues
            ):
                issues.append(
                    PhaseBPreflightIssue(
                        action_kind=(
                            "add_check_proposal"
                        ),
                        action_index=index,
                        type=(
                            "invalid_added_check_spec"
                        ),
                        requirement_id=(
                            added_proposal
                            .requirement_id
                        ),
                        detail=(
                            _format_check_spec_issue(
                                check_issue
                            )
                        ),
                    )
                )

            continue

        validated_added_checks.append(
            added_proposal
        )

    for index, observation in enumerate(
        turn.observations,
        start=1,
    ):
        observation_check = checks.get(
            observation.check_id
        )

        if observation_check is None:
            issues.append(
                PhaseBPreflightIssue(
                    action_kind="observation",
                    action_index=index,
                    type="unknown_check",
                    check_id=(
                        observation.check_id
                    ),
                )
            )
            continue

        if _check_is_finalized(
            task_directory=(
                task_directory
            ),
            audit_cycle=audit_cycle,
            check_id=(
                observation.check_id
            ),
        ):
            issues.append(
                PhaseBPreflightIssue(
                    action_kind="observation",
                    action_index=index,
                    type=(
                        "check_already_finalized"
                    ),
                    check_id=(
                        observation.check_id
                    ),
                    requirement_id=(
                        observation_check
                        .requirement_id
                    ),
                )
            )

        controlled_observation_types = {
            "test_execution",
            "runtime_interaction",
            "measurement",
        }

        source_execution_id = (
            observation.source_execution_id
        )

        if (
            observation.evidence_type
            in controlled_observation_types
        ):
            if source_execution_id is None:
                issues.append(
                    PhaseBPreflightIssue(
                        action_kind="observation",
                        action_index=index,
                        type=(
                            "controlled_observation_missing_execution"
                        ),
                        check_id=(
                            observation.check_id
                        ),
                        requirement_id=(
                            observation_check.requirement_id
                        ),
                        detail=(
                            "controlled-execution "
                            "Observation requires an "
                            "existing Controller-assigned "
                            "source_execution_id"
                        ),
                    )
                )
            else:
                issues.extend(
                    _preflight_observation_execution(
                        task_directory=(
                            task_directory
                        ),
                        audit_cycle=audit_cycle,
                        expected_task_id=(
                            expected_task_id
                        ),
                        check_id=(
                            observation.check_id
                        ),
                        requirement_id=(
                            observation_check
                            .requirement_id
                        ),
                        requirement_revision_id=(
                            context
                            .requirement_revision_id
                        ),
                        project_snapshot_id=(
                            context
                            .project_snapshot_id
                        ),
                        evidence_type=(
                            observation.evidence_type
                        ),
                        execution_id=(
                            source_execution_id
                        ),
                        action_index=index,
                    )
                )

        elif (
            observation.evidence_type
            == "static_inspection"
        ):
            if source_execution_id is not None:
                issues.append(
                    PhaseBPreflightIssue(
                        action_kind="observation",
                        action_index=index,
                        type=(
                            "static_observation_has_execution"
                        ),
                        check_id=(
                            observation.check_id
                        ),
                        requirement_id=(
                            observation_check.requirement_id
                        ),
                        detail=(
                            "static_inspection Observation "
                            "must use "
                            "source_execution_id=null"
                        ),
                    )
                )

        else:
            issues.append(
                PhaseBPreflightIssue(
                    action_kind="observation",
                    action_index=index,
                    type=(
                        "unsupported_observation_evidence_type"
                    ),
                    check_id=(
                        observation.check_id
                    ),
                    requirement_id=(
                        observation_check
                        .requirement_id
                    ),
                    detail=(
                        observation
                        .evidence_type
                    ),
                )
            )

        if (
            observation.evidence_type
            == "static_inspection"
            and observation.result
            == "execution_error"
        ):
            issues.append(
                PhaseBPreflightIssue(
                    action_kind="observation",
                    action_index=index,
                    type=(
                        "invalid_static_inspection_result"
                    ),
                    check_id=(
                        observation.check_id
                    ),
                    requirement_id=(
                        observation_check
                        .requirement_id
                    ),
                    detail=(
                        "static_inspection cannot "
                        "produce execution_error"
                    ),
                )
            )

        if (
            observation.check_id
            in result_target_ids
        ):
            issues.append(
                PhaseBPreflightIssue(
                    action_kind="observation",
                    action_index=index,
                    type=(
                        "observation_result_same_turn"
                    ),
                    check_id=(
                        observation.check_id
                    ),
                    requirement_id=(
                        observation_check
                        .requirement_id
                    ),
                    detail=(
                        "new Task-Auditor Evidence "
                        "cannot be referenced by a "
                        "same-turn immutable Check Result"
                    ),
                )
            )

        resolved_observations.append(
            ResolvedPhaseBObservation(
                requirement_id=(
                    observation_check
                    .requirement_id
                ),
                candidate=observation,
            )
        )

    for index, request in enumerate(
        turn.execution_requests,
        start=1,
    ):
        execution_check = checks.get(
            request.check_id
        )

        if execution_check is None:
            issues.append(
                PhaseBPreflightIssue(
                    action_kind=(
                        "execution_request"
                    ),
                    action_index=index,
                    type="unknown_check",
                    check_id=(
                        request.check_id
                    ),
                )
            )
            continue

        if _check_is_finalized(
            task_directory=(
                task_directory
            ),
            audit_cycle=audit_cycle,
            check_id=(
                request.check_id
            ),
        ):
            issues.append(
                PhaseBPreflightIssue(
                    action_kind=(
                        "execution_request"
                    ),
                    action_index=index,
                    type=(
                        "check_already_finalized"
                    ),
                    check_id=(
                        request.check_id
                    ),
                    requirement_id=(
                        execution_check
                        .requirement_id
                    ),
                )
            )
            continue

        if request.check_id in result_target_ids:
            issues.append(
                PhaseBPreflightIssue(
                    action_kind="execution_request",
                    action_index=index,
                    type="execution_result_same_turn",
                    check_id=request.check_id,
                    requirement_id=(
                        execution_check.requirement_id
                    ),
                    detail=(
                        "a newly requested controlled "
                        "execution is not authoritative "
                        "EXEC provenance until after the "
                        "current turn commits; finalize "
                        "the Check only in a later fresh "
                        "Phase B turn"
                    ),
                )
            )

        resolved_execution_requests.append(
            ResolvedPhaseBExecutionRequest(
                requirement_id=(
                    execution_check
                    .requirement_id
                ),
                candidate=request,
            )
        )

    for index, result_proposal in enumerate(
        turn.check_result_proposals,
        start=1,
    ):
        result_check = checks.get(
            result_proposal.check_id
        )

        if result_check is None:
            issues.append(
                PhaseBPreflightIssue(
                    action_kind=(
                        "check_result_proposal"
                    ),
                    action_index=index,
                    type="unknown_check",
                    check_id=(
                        result_proposal.check_id
                    ),
                )
            )
            continue

        requirement_id = (
            result_check
            .requirement_id
        )

        if (
            result_proposal.check_id
            in result_proposal.related_check_ids
        ):
            issues.append(
                PhaseBPreflightIssue(
                    action_kind=(
                        "check_result_proposal"
                    ),
                    action_index=index,
                    type="result_self_reference",
                    check_id=(
                        result_proposal.check_id
                    ),
                    requirement_id=requirement_id,
                    detail=(
                        "related_check_ids must not "
                        "reference the Check itself"
                    ),
                )
            )

        if (
            result_proposal.disposition
            == "executed"
        ):
            if result_proposal.outcome is None:
                issues.append(
                    PhaseBPreflightIssue(
                        action_kind=(
                            "check_result_proposal"
                        ),
                        action_index=index,
                        type=(
                            "executed_result_missing_outcome"
                        ),
                        check_id=(
                            result_proposal.check_id
                        ),
                        requirement_id=requirement_id,
                    )
                )

            # A static-only executed Result still carries the Auditor's
            # semantic Evidence selection. An execution-bound Result does
            # not: the Controller resolves its Evidence below, so the
            # model is never required to echo concrete EVID identities.
            if (
                result_proposal.execution_id
                is None
                and not (
                    result_proposal
                    .evidence_ids
                )
            ):
                issues.append(
                    PhaseBPreflightIssue(
                        action_kind=(
                            "check_result_proposal"
                        ),
                        action_index=index,
                        type=(
                            "executed_result_missing_evidence"
                        ),
                        check_id=(
                            result_proposal.check_id
                        ),
                        requirement_id=requirement_id,
                        detail=(
                            "a static-only executed "
                            "Check Result requires "
                            "at least one already-authoritative "
                            "Controller Evidence ID"
                        ),
                    )
                )

        else:
            if (
                result_proposal
                .disposition_reason
                is None
            ):
                issues.append(
                    PhaseBPreflightIssue(
                        action_kind=(
                            "check_result_proposal"
                        ),
                        action_index=index,
                        type=(
                            "non_executed_result_missing_reason"
                        ),
                        check_id=(
                            result_proposal.check_id
                        ),
                        requirement_id=requirement_id,
                    )
                )

            if (
                result_proposal.execution_id
                is not None
            ):
                issues.append(
                    PhaseBPreflightIssue(
                        action_kind=(
                            "check_result_proposal"
                        ),
                        action_index=index,
                        type=(
                            "non_executed_result_has_execution"
                        ),
                        check_id=(
                            result_proposal.check_id
                        ),
                        requirement_id=requirement_id,
                    )
                )

            if result_proposal.outcome is not None:
                issues.append(
                    PhaseBPreflightIssue(
                        action_kind=(
                            "check_result_proposal"
                        ),
                        action_index=index,
                        type=(
                            "non_executed_result_has_outcome"
                        ),
                        check_id=(
                            result_proposal.check_id
                        ),
                        requirement_id=requirement_id,
                    )
                )

        if (
            result_target_counts[
                result_proposal.check_id
            ]
            > 1
        ):
            issues.append(
                PhaseBPreflightIssue(
                    action_kind=(
                        "check_result_proposal"
                    ),
                    action_index=index,
                    type=(
                        "duplicate_check_result_proposal"
                    ),
                    check_id=(
                        result_proposal.check_id
                    ),
                    requirement_id=(
                        requirement_id
                    ),
                    detail=(
                        "one candidate turn may "
                        "finalize each Check at most once"
                    ),
                )
            )

        if _check_is_finalized(
            task_directory=(
                task_directory
            ),
            audit_cycle=audit_cycle,
            check_id=(
                result_proposal.check_id
            ),
        ):
            issues.append(
                PhaseBPreflightIssue(
                    action_kind=(
                        "check_result_proposal"
                    ),
                    action_index=index,
                    type=(
                        "check_already_finalized"
                    ),
                    check_id=(
                        result_proposal.check_id
                    ),
                    requirement_id=(
                        requirement_id
                    ),
                )
            )

        for related_check_id in (
            result_proposal.related_check_ids
        ):
            if (
                related_check_id
                not in checks
            ):
                issues.append(
                    PhaseBPreflightIssue(
                        action_kind=(
                            "check_result_proposal"
                        ),
                        action_index=index,
                        type=(
                            "unknown_related_check"
                        ),
                        check_id=(
                            result_proposal.check_id
                        ),
                        requirement_id=(
                            requirement_id
                        ),
                        detail=(
                            related_check_id
                        ),
                    )
                )

        if (
            result_proposal.disposition
            == "executed"
        ):
            if (
                result_proposal.execution_id
                is not None
            ):
                issues.extend(
                    _preflight_result_execution(
                    task_directory=(
                        task_directory
                    ),
                    audit_cycle=audit_cycle,
                    expected_task_id=(
                        expected_task_id
                    ),
                    check_id=(
                        result_proposal.check_id
                    ),
                    requirement_id=(
                        requirement_id
                    ),
                    requirement_revision_id=(
                        context
                        .requirement_revision_id
                    ),
                    project_snapshot_id=(
                        context
                        .project_snapshot_id
                    ),
                    execution_id=(
                        result_proposal
                        .execution_id
                    ),
                        action_index=index,
                    )
                )

                # Controller-owned Evidence accounting: the authoritative
                # identities for an execution-bound Result are resolved
                # from the current Audit Cycle store by the authority
                # tuple. Model-echoed evidence_ids are deliberately
                # neither trusted nor validated here, so a stale or
                # fabricated echo cannot become authoritative and cannot
                # mask a genuinely missing binding.
                if not (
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
                            context
                            .requirement_revision_id
                        ),
                        project_snapshot_id=(
                            context
                            .project_snapshot_id
                        ),
                        execution_id=(
                            result_proposal
                            .execution_id
                        ),
                    )
                ):
                    issues.append(
                        PhaseBPreflightIssue(
                            action_kind=(
                                "check_result_proposal"
                            ),
                            action_index=(
                                index
                            ),
                            type=(
                                "executed_result_no_bound_evidence"
                            ),
                            check_id=(
                                result_proposal
                                .check_id
                            ),
                            requirement_id=(
                                requirement_id
                            ),
                            detail=(
                                authority_tuple_detail(
                                    check_id=(
                                        result_proposal
                                        .check_id
                                    ),
                                    execution_id=(
                                        result_proposal
                                        .execution_id
                                    ),
                                    audit_cycle=(
                                        audit_cycle
                                    ),
                                    requirement_id=(
                                        requirement_id
                                    ),
                                    requirement_revision_id=(
                                        context
                                        .requirement_revision_id
                                    ),
                                    project_snapshot_id=(
                                        context
                                        .project_snapshot_id
                                    ),
                                )
                            ),
                        )
                    )

            else:
                issues.extend(
                    _preflight_existing_evidence(
                        task_directory=(
                            task_directory
                        ),
                        audit_cycle=(
                            audit_cycle
                        ),
                        check_id=(
                            result_proposal.check_id
                        ),
                        requirement_id=(
                            requirement_id
                        ),
                        requirement_revision_id=(
                            context
                            .requirement_revision_id
                        ),
                        project_snapshot_id=(
                            context
                            .project_snapshot_id
                        ),
                        expected_execution_id=(
                            None
                        ),
                        require_static_only=(
                            True
                        ),
                        evidence_ids=(
                            result_proposal
                            .evidence_ids
                        ),
                        action_index=index,
                    )
                )
        else:
            issues.extend(
                _preflight_existing_evidence(
                    task_directory=(
                        task_directory
                    ),
                    audit_cycle=(
                        audit_cycle
                    ),
                    check_id=(
                        result_proposal.check_id
                    ),
                    requirement_id=(
                        requirement_id
                    ),
                    requirement_revision_id=(
                        context
                        .requirement_revision_id
                    ),
                    project_snapshot_id=(
                        context
                        .project_snapshot_id
                    ),
                    evidence_ids=(
                        result_proposal
                        .evidence_ids
                    ),
                    action_index=index,
                )
            )

        resolved_results.append(
            ResolvedPhaseBCheckResultProposal(
                requirement_id=(
                    requirement_id
                ),
                candidate=result_proposal,
            )
        )

    snapshot_after = (
        assert_audit_cycle_snapshot_current(
            repository_path=(
                repository_path
            ),
            task_directory=(
                task_directory
            ),
            audit_cycle=audit_cycle,
        )
    )

    if (
        snapshot_after.project_snapshot_id
        != snapshot_before.project_snapshot_id
    ):
        raise PhaseBPreflightError(
            "Project Snapshot identity changed "
            "during Phase B preflight"
        )

    if issues:
        raise (
            PhaseBPreflightValidationError(
                tuple(issues)
            )
        )

    return PhaseBPreflightResult(
        project_snapshot_id=(
            snapshot_after
            .project_snapshot_id
        ),
        add_check_proposals=tuple(
            validated_added_checks
        ),
        observations=tuple(
            resolved_observations
        ),
        check_result_proposals=tuple(
            resolved_results
        ),
        phase_complete_requested=(
            turn.phase_complete
        ),
        execution_requests=tuple(
            resolved_execution_requests
        ),
    )
