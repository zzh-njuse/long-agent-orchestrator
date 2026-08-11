"""Controller-owned authoritative input context for Task Audit Phase B.

This module defines what an independent Phase B Task Auditor is allowed to
learn from Controller-owned audit runtime state.

It does not:

- invoke a model;
- build candidate Phase B actions;
- execute product commands;
- persist Phase B transactions;
- decide audit completion;
- decide TASK_COMPLETE.

The context is reconstructed mechanically from immutable or strictly validated
runtime artifacts on every use.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from long_agent_orchestrator.audit_plan import (
    AuditPlanDocument,
    load_audit_plan,
)
from long_agent_orchestrator.audit_runtime import (
    AuditContextDocument,
    load_audit_context,
)
from long_agent_orchestrator.audit_snapshot_guard import (
    assert_audit_cycle_snapshot_current,
)
from long_agent_orchestrator.check_result import (
    CheckResultDocument,
    list_check_results,
)
from long_agent_orchestrator.controlled_execution_provenance import (
    ControlledExecutionProvenanceDocument,
    list_execution_provenance,
)
from long_agent_orchestrator.evidence_store import (
    EvidenceDocument,
    list_evidence,
)
from long_agent_orchestrator.phase_b_check_registry import (
    PhaseBAddedCheckDocument,
    list_phase_b_added_checks,
)
from long_agent_orchestrator.project_snapshot import (
    ProjectSnapshotManifest,
    load_project_snapshot,
)
from long_agent_orchestrator.requirement_contract_runtime import (
    ParsedRequirement,
)
from long_agent_orchestrator.requirement_revision import (
    FrozenRequirementSource,
    load_frozen_requirement_sources,
    parse_frozen_requirement_revision,
)
from long_agent_orchestrator.verification_environment_capabilities import (
    VerificationEnvironmentSnapshot,
    discover_verification_environment,
)


class PhaseBAuditContextError(
    RuntimeError
):
    """Authoritative Phase B context cannot be reconstructed safely."""


@dataclass(
    frozen=True,
    slots=True,
)
class PhaseBAuditContext:
    """Strict Controller-reconstructed view supplied to Phase B."""

    task_id: str
    audit_context: AuditContextDocument
    frozen_requirements: tuple[
        FrozenRequirementSource,
        ...
    ]
    project_snapshot: ProjectSnapshotManifest
    audit_plan: AuditPlanDocument
    added_checks: tuple[
        PhaseBAddedCheckDocument,
        ...
    ]
    evidence: tuple[
        EvidenceDocument,
        ...
    ]
    check_results: tuple[
        CheckResultDocument,
        ...
    ]
    executions: tuple[
        ControlledExecutionProvenanceDocument,
        ...
    ]

    # Fresh Controller-owned discovery rendered for every context rebuild.
    # A persisted snapshot is never substituted for this authority.
    #
    # ``None`` is only legal for contexts reconstructed outside the
    # production builder (for example isolation tests); the production
    # builder always supplies a fresh discovery.
    verification_environment: (
        VerificationEnvironmentSnapshot | None
    ) = None

    parsed_requirements: tuple[
        ParsedRequirement,
        ...
    ] = ()
    @property
    def finalized_check_ids(
        self,
    ) -> tuple[
        str,
        ...
    ]:
        """Return authoritative finalized Check identities."""
        return tuple(
            result.check_id
            for result in self.check_results
        )

    @property
    def all_check_ids(
        self,
    ) -> tuple[
        str,
        ...
    ]:
        """Return the complete current-cycle Check universe."""
        phase_a = tuple(
            check.check_id
            for requirement_id in sorted(
                self.audit_plan.requirements
            )
            for check in (
                self.audit_plan
                .requirements[
                    requirement_id
                ]
                .checks
            )
        )

        phase_b = tuple(
            check.check_id
            for check in self.added_checks
        )

        return phase_a + phase_b

    @property
    def outstanding_check_ids(
        self,
    ) -> tuple[
        str,
        ...
    ]:
        """Return Checks without an authoritative Check Result."""
        finalized = set(
            self.finalized_check_ids
        )

        return tuple(
            check_id
            for check_id in self.all_check_ids
            if check_id not in finalized
        )


def _check_requirement_index(
    *,
    plan: AuditPlanDocument,
    added_checks: tuple[
        PhaseBAddedCheckDocument,
        ...
    ],
) -> dict[
    str,
    str,
]:
    result: dict[
        str,
        str,
    ] = {}

    for (
        requirement_id,
        requirement_plan,
    ) in plan.requirements.items():
        for plan_check in (
            requirement_plan.checks
        ):
            if plan_check.check_id in result:
                raise PhaseBAuditContextError(
                    "duplicate Check identity in "
                    "Phase A audit plan: "
                    f"{plan_check.check_id}"
                )

            result[
                plan_check.check_id
            ] = requirement_id

    for added_check in added_checks:
        if added_check.check_id in result:
            raise PhaseBAuditContextError(
                "Phase B-added Check collides "
                "with existing Check identity: "
                f"{added_check.check_id}"
            )

        result[
            added_check.check_id
        ] = added_check.requirement_id

    return result


def build_phase_b_audit_context(
    *,
    repository_path: Path,
    task_directory: Path,
    audit_cycle: int,
    expected_task_id: str,
) -> PhaseBAuditContext:
    """Reconstruct one authoritative Phase B Auditor input context.

    The current repository must still exactly match the Project Snapshot bound
    to the Audit Cycle. Every loaded Evidence and EXEC record is mechanically
    checked against the same frozen Requirement Revision and Project Snapshot.

    No Development Agent plan, handoff, stage result, completion claim, repair
    history, or prior conversational state is loaded here.
    """
    normalized_task_id = (
        expected_task_id.strip()
    )

    if not normalized_task_id:
        raise ValueError(
            "expected_task_id must not be blank"
        )

    context = load_audit_context(
        task_directory=task_directory,
        audit_cycle=audit_cycle,
    )

    snapshot_guard = (
        assert_audit_cycle_snapshot_current(
            repository_path=repository_path,
            task_directory=task_directory,
            audit_cycle=audit_cycle,
        )
    )

    if (
        snapshot_guard.project_snapshot_id
        != context.project_snapshot_id
    ):
        raise PhaseBAuditContextError(
            "snapshot guard identity does not "
            "match audit context"
        )

    snapshot = load_project_snapshot(
        task_directory=task_directory,
        project_snapshot_id=(
            context.project_snapshot_id
        ),
    )

    if (
        snapshot.project_snapshot_id
        != context.project_snapshot_id
    ):
        raise PhaseBAuditContextError(
            "Project Snapshot identity does "
            "not match audit context"
        )

    frozen_requirements = (
        load_frozen_requirement_sources(
            task_directory=task_directory,
            requirement_revision_id=(
                context
                .requirement_revision_id
            ),
        )
    )

    parsed_requirements = (
        parse_frozen_requirement_revision(
            task_directory=task_directory,
            requirement_revision_id=(
                context
                .requirement_revision_id
            ),
        )
    )

    plan = load_audit_plan(
        task_directory=task_directory,
        audit_cycle=audit_cycle,
        expected_task_id=(
            normalized_task_id
        ),
    )

    added_checks = (
        list_phase_b_added_checks(
            task_directory=task_directory,
            audit_cycle=audit_cycle,
            expected_task_id=(
                normalized_task_id
            ),
        )
    )

    check_requirements = (
        _check_requirement_index(
            plan=plan,
            added_checks=added_checks,
        )
    )

    executions = (
        list_execution_provenance(
            task_directory=task_directory,
            audit_cycle=audit_cycle,
        )
    )

    execution_index = {
        execution.execution_id: execution
        for execution in executions
    }

    for execution in executions:
        comparisons = (
            (
                "task_id",
                execution.task_id,
                normalized_task_id,
            ),
            (
                "requirement_revision_id",
                execution.requirement_revision_id,
                context.requirement_revision_id,
            ),
            (
                "project_snapshot_id",
                execution.project_snapshot_id,
                context.project_snapshot_id,
            ),
        )

        for (
            field_name,
            actual,
            expected,
        ) in comparisons:
            if actual == expected:
                continue

            raise PhaseBAuditContextError(
                "controlled execution "
                f"{field_name} does not match "
                "Phase B audit context: "
                f"{execution.execution_id}"
            )

        if (
            execution.requirement_id
            not in parsed_requirements
        ):
            raise PhaseBAuditContextError(
                "controlled execution references "
                "unknown Requirement: "
                f"{execution.execution_id}"
            )

        expected_requirement = (
            check_requirements.get(
                execution.check_id
            )
        )

        if expected_requirement is None:
            raise PhaseBAuditContextError(
                "controlled execution references "
                "unknown Check: "
                f"{execution.execution_id}"
            )

        if (
            execution.requirement_id
            != expected_requirement
        ):
            raise PhaseBAuditContextError(
                "controlled execution Check → "
                "Requirement binding does not "
                "match authoritative Check: "
                f"{execution.execution_id}"
            )

    evidence = list_evidence(
        task_directory=task_directory,
        audit_cycle=audit_cycle,
    )

    for item in evidence:
        if (
            item.requirement_revision_id
            != context.requirement_revision_id
        ):
            raise PhaseBAuditContextError(
                "Evidence Requirement Revision "
                "does not match Phase B context: "
                f"{item.evidence_id}"
            )

        if (
            item.project_snapshot_id
            != context.project_snapshot_id
        ):
            raise PhaseBAuditContextError(
                "Evidence Project Snapshot does "
                "not match Phase B context: "
                f"{item.evidence_id}"
            )

        if (
            item.requirement_id
            not in parsed_requirements
        ):
            raise PhaseBAuditContextError(
                "Evidence references unknown "
                "Requirement: "
                f"{item.evidence_id}"
            )

        if (
            item.source_execution_id
            is None
        ):
            continue

        source_execution = (
            execution_index.get(
                item.source_execution_id
            )
        )

        if source_execution is None:
            raise PhaseBAuditContextError(
                "Evidence references missing "
                "controlled execution: "
                f"{item.evidence_id}"
            )

        if (
            source_execution.requirement_id
            != item.requirement_id
        ):
            raise PhaseBAuditContextError(
                "Evidence controlled execution "
                "Requirement does not match "
                "Evidence Requirement: "
                f"{item.evidence_id}"
            )

    check_results = (
        list_check_results(
            task_directory=task_directory,
            audit_cycle=audit_cycle,
            expected_task_id=(
                normalized_task_id
            ),
        )
    )

    verification_environment = (
        discover_verification_environment(
            repository_path,
            task_directory=task_directory,
        )
    )

    return PhaseBAuditContext(
        task_id=normalized_task_id,
        audit_context=context,
        frozen_requirements=(
            frozen_requirements
        ),
        project_snapshot=snapshot,
        audit_plan=plan,
        added_checks=added_checks,
        evidence=evidence,
        check_results=check_results,
        executions=executions,
        parsed_requirements=tuple(
            parsed_requirements[requirement_id]
            for requirement_id in sorted(
                parsed_requirements
            )
        ),
        verification_environment=(
            verification_environment
        ),
    )
