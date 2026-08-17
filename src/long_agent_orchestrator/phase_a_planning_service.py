"""Controller-side execution of independent Task Audit Phase A planning.

This service connects the already-defined Phase A pieces:

- immutable audit-context identity;
- integrity-checked frozen Requirement Markdown;
- Controller-parsed mechanical Requirement metadata;
- requirement-first prompt construction;
- genuinely isolated Claude working directory;
- stage-neutral autonomous invocation;
- strict candidate parsing;
- Controller validation and immutable audit-plan persistence.

It does not execute Phase B checks, create Evidence, produce Requirement
verdicts, repair the product, or decide TASK_COMPLETE.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path

from long_agent_orchestrator.audit_plan import (
    AuditPlanDocument,
    AuditPlanSchemaError,
    AuditPlanValidationError,
    audit_plan_path,
    candidate_audit_plan_json_schema,
    create_audit_plan,
    parse_candidate_audit_plan,
)
from long_agent_orchestrator.audit_runtime import (
    audit_cycle_directory,
    load_audit_context,
)
from long_agent_orchestrator.autonomous_invocation import (
    AutonomousInvocationRunResult,
    AutonomousInvocationService,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.controller_lineage import (
    ERROR_FAMILY_CANONICAL_DOCUMENT,
    ERROR_FAMILY_MISSING_STRUCTURED_OUTPUT,
    ERROR_FAMILY_PROPOSAL_SCHEMA,
    EVENT_CANONICAL_DOCUMENT_REJECTED,
    EVENT_PROPOSAL_REJECTED,
    EVENT_PROTOCOL_PERSISTED,
    append_controller_lineage_event,
    bound_error_detail,
    build_controller_lineage_event,
    canonical_protocol_digest,
    persistence_target_field,
    run_linkage_fields,
)
from long_agent_orchestrator.phase_a_audit_planning import (
    build_phase_a_audit_prompt,
)
from long_agent_orchestrator.requirement_revision import (
    load_frozen_requirement_sources,
    parse_frozen_requirement_revision,
)

_PHASE_A_WORKSPACE_DIRECTORY = (
    "phase-a-workspace"
)


class PhaseAPlanningError(RuntimeError):
    """Base error for independent Phase A planning."""


class PhaseAPlanningWorkspaceError(
    PhaseAPlanningError
):
    """The Phase A cwd cannot satisfy isolation requirements."""


class PhaseAPlanningInvocationError(
    PhaseAPlanningError
):
    """The isolated Phase A model invocation did not complete successfully."""


class PhaseAPlanningProtocolError(
    PhaseAPlanningError
):
    """Phase A returned no valid Controller-acceptable candidate plan."""


@dataclass(
    frozen=True,
    slots=True,
)
class PhaseAPlanningRunResult:
    """Successful Phase A invocation plus persisted Controller audit plan."""

    state: AutonomousState
    audit_plan: AuditPlanDocument
    invocation: AutonomousInvocationRunResult


def phase_a_workspace_path(
    task_directory: Path,
    audit_cycle: int,
) -> Path:
    """Return the Controller-owned empty workspace for Phase A."""
    return (
        audit_cycle_directory(
            task_directory,
            audit_cycle,
        )
        / _PHASE_A_WORKSPACE_DIRECTORY
    )


def _is_within(
    path: Path,
    parent: Path,
) -> bool:
    try:
        path.relative_to(
            parent
        )
    except ValueError:
        return False

    return True


def prepare_phase_a_workspace(
    *,
    task_directory: Path,
    repository_path: Path,
    audit_cycle: int,
) -> Path:
    """Create and validate one empty cwd outside the product repository.

    Both containment directions are rejected. This prevents Phase A from
    starting inside the product repository and also prevents a pathological
    configuration where the product repository itself sits underneath the
    proposed audit workspace.

    The resolved workspace returned here is what must be passed to Claude.
    """
    cycle_directory = (
        audit_cycle_directory(
            task_directory,
            audit_cycle,
        )
    )

    try:
        cycle_resolved = (
            cycle_directory.resolve(
                strict=True
            )
        )
    except FileNotFoundError as exc:
        raise PhaseAPlanningWorkspaceError(
            "audit cycle directory does not exist: "
            f"{cycle_directory}"
        ) from exc

    try:
        repository_resolved = (
            repository_path.resolve(
                strict=True
            )
        )
    except FileNotFoundError as exc:
        raise PhaseAPlanningWorkspaceError(
            "product repository does not exist: "
            f"{repository_path}"
        ) from exc

    workspace = (
        cycle_directory
        / _PHASE_A_WORKSPACE_DIRECTORY
    )

    if workspace.is_symlink():
        raise PhaseAPlanningWorkspaceError(
            "Phase A workspace must not be a symlink: "
            f"{workspace}"
        )

    try:
        workspace.mkdir(
            exist_ok=True
        )
    except OSError as exc:
        raise PhaseAPlanningWorkspaceError(
            "unable to create Phase A workspace: "
            f"{workspace}"
        ) from exc

    try:
        workspace_resolved = (
            workspace.resolve(
                strict=True
            )
        )
    except FileNotFoundError as exc:
        raise PhaseAPlanningWorkspaceError(
            "Phase A workspace disappeared "
            "during validation: "
            f"{workspace}"
        ) from exc

    if not workspace_resolved.is_dir():
        raise PhaseAPlanningWorkspaceError(
            "Phase A workspace is not a directory: "
            f"{workspace_resolved}"
        )

    if not _is_within(
        workspace_resolved,
        cycle_resolved,
    ):
        raise PhaseAPlanningWorkspaceError(
            "Phase A workspace escapes "
            "the audit cycle directory: "
            f"{workspace_resolved}"
        )

    if (
        _is_within(
            workspace_resolved,
            repository_resolved,
        )
        or _is_within(
            repository_resolved,
            workspace_resolved,
        )
    ):
        raise PhaseAPlanningWorkspaceError(
            "Phase A workspace and product "
            "repository must not overlap"
        )

    try:
        has_contents = any(
            workspace_resolved.iterdir()
        )
    except OSError as exc:
        raise PhaseAPlanningWorkspaceError(
            "unable to inspect Phase A workspace: "
            f"{workspace_resolved}"
        ) from exc

    if has_contents:
        raise PhaseAPlanningWorkspaceError(
            "Phase A workspace must be empty "
            "before invocation: "
            f"{workspace_resolved}"
        )

    return workspace_resolved


def reset_phase_a_workspace(
    task_directory: Path,
    audit_cycle: int,
) -> None:
    """Remove all Phase A scratch content before a correction attempt.

    The workspace is Controller-owned disposable cwd space, not an
    authoritative artifact. Bounded protocol correction retries require an
    empty workspace again; ``prepare_phase_a_workspace`` recreates it.
    """
    workspace = phase_a_workspace_path(
        task_directory,
        audit_cycle,
    )

    if not workspace.exists():
        return

    shutil.rmtree(workspace)


@dataclass(
    frozen=True,
)
class PhaseAPlanningService:
    """Run one fresh, tool-less, requirement-first Phase A audit plan."""

    invocation: AutonomousInvocationService

    def run(
        self,
        *,
        state: AutonomousState,
        audit_cycle: int,
        max_turns: int,
        protocol_correction_feedback: (
            str
            | None
        ) = None,
    ) -> PhaseAPlanningRunResult:
        """Run Phase A and persist its Controller-validated immutable plan.

        ``protocol_correction_feedback`` is supplied only on a bounded
        correction attempt after a previous protocol-invalid candidate.
        """
        runtime = (
            self.invocation.runtime
        )
        task_directory = (
            runtime.task_directory
        )

        context = load_audit_context(
            task_directory=task_directory,
            audit_cycle=audit_cycle,
        )

        sources = (
            load_frozen_requirement_sources(
                task_directory=(
                    task_directory
                ),
                requirement_revision_id=(
                    context
                    .requirement_revision_id
                ),
            )
        )

        parsed_requirements = (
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

        prompt = (
            build_phase_a_audit_prompt(
                sources=sources,
                parsed_requirements=(
                    parsed_requirements
                ),
                protocol_correction_feedback=(
                    protocol_correction_feedback
                ),
            )
        )

        workspace = (
            prepare_phase_a_workspace(
                task_directory=(
                    task_directory
                ),
                repository_path=(
                    runtime.repository_path
                ),
                audit_cycle=audit_cycle,
            )
        )

        invocation_result = (
            self.invocation.run(
                state=state,
                max_turns=max_turns,
                prompt=prompt,
                call_kind=(
                    "task_audit_phase_a"
                ),
                resume_session_id=None,
                json_schema=(
                    candidate_audit_plan_json_schema()
                ),
                permission_mode="default",
                allowed_tools=None,
                available_tools=(),
                include_environment_capabilities=False,
                working_directory=workspace,
                node_name=(
                    "task_audit_phase_a"
                ),
                metadata={
                    "audit_cycle": (
                        audit_cycle
                    ),
                    "requirement_revision_id": (
                        context
                        .requirement_revision_id
                    ),
                    "project_snapshot_id": (
                        context
                        .project_snapshot_id
                    ),
                },
            )
        )

        model_result = (
            invocation_result
            .outcome
            .result
        )

        def record_lineage(
            **event_fields: object,
        ) -> None:
            """Append the Controller-side lineage event for this run.

            Diagnostic only and fail-open: it never influences the
            planning outcome.  The immutable audit-plan.json itself
            carries no model-call provenance, so the event supplies the
            missing ``run_id`` back-pointer; the candidate plan stays
            in the existing run log.
            """

            append_controller_lineage_event(
                task_directory,
                build_controller_lineage_event(
                    task_id=(state.task_id),
                    # Diagnostic-only access: tolerate result doubles
                    # without a log_path instead of affecting planning.
                    **run_linkage_fields(
                        getattr(
                            invocation_result.outcome,
                            "log_path",
                            None,
                        )
                    ),
                    node_name=(
                        "task_audit_phase_a"
                    ),
                    call_kind=(
                        "task_audit_phase_a"
                    ),
                    active_call_sequence=(
                        getattr(
                            state,
                            "active_call_sequence",
                            None,
                        )
                    ),
                    audit_cycle=(audit_cycle),
                    proposal_type=(
                        "CandidateAuditPlan"
                    ),
                    **event_fields,
                ),
            )

        if not model_result.success:
            reason = (
                model_result
                .terminal_reason
                or model_result
                .failure_kind
                or "unknown_failure"
            )

            raise PhaseAPlanningInvocationError(
                "Phase A invocation did not "
                "complete successfully: "
                f"{reason}"
            )

        structured_output = (
            model_result
            .structured_output
        )

        if structured_output is None:
            record_lineage(
                event_kind=(
                    EVENT_PROPOSAL_REJECTED
                ),
                error_family=(
                    ERROR_FAMILY_MISSING_STRUCTURED_OUTPUT
                ),
                error_detail=(
                    "Phase A completed without "
                    "structured_output"
                ),
            )

            raise PhaseAPlanningProtocolError(
                "Phase A completed without "
                "structured_output"
            )

        try:
            candidate = (
                parse_candidate_audit_plan(
                    structured_output
                )
            )
        except AuditPlanSchemaError as exc:
            record_lineage(
                event_kind=(
                    EVENT_PROPOSAL_REJECTED
                ),
                error_family=(
                    ERROR_FAMILY_PROPOSAL_SCHEMA
                ),
                error_detail=(
                    bound_error_detail(
                        "Phase A returned an "
                        "invalid candidate "
                        f"audit-plan schema: {exc}"
                    )
                ),
            )

            raise PhaseAPlanningProtocolError(
                "Phase A returned an invalid "
                "candidate audit-plan schema"
            ) from exc

        try:
            audit_plan = (
                create_audit_plan(
                    task_id=state.task_id,
                    task_directory=(
                        task_directory
                    ),
                    audit_cycle=audit_cycle,
                    candidate=candidate,
                )
            )
        except AuditPlanValidationError as exc:
            record_lineage(
                event_kind=(
                    EVENT_CANONICAL_DOCUMENT_REJECTED
                ),
                error_family=(
                    ERROR_FAMILY_CANONICAL_DOCUMENT
                ),
                error_detail=(
                    bound_error_detail(
                        "Phase A candidate failed "
                        "Requirement-aware Controller "
                        f"validation: {exc}"
                    )
                ),
            )

            raise PhaseAPlanningProtocolError(
                "Phase A candidate failed "
                "Requirement-aware Controller "
                "validation"
            ) from exc

        record_lineage(
            event_kind=(
                EVENT_PROTOCOL_PERSISTED
            ),
            canonical_protocol_type=(
                "AuditPlanDocument"
            ),
            canonical_digest=(
                canonical_protocol_digest(
                    audit_plan.model_dump(
                        mode="json"
                    )
                )
            ),
            persistence_targets=[
                persistence_target_field(
                    audit_plan_path(
                        task_directory,
                        audit_cycle=(
                            audit_cycle
                        ),
                    ),
                    root=(task_directory),
                )
            ],
        )

        return PhaseAPlanningRunResult(
            state=invocation_result.state,
            audit_plan=audit_plan,
            invocation=invocation_result,
        )
