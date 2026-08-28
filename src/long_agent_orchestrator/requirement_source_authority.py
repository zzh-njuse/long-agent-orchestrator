"""Controller-owned Requirement source drift enforcement.

An explicitly activated Requirement Revision is the sole semantic authority
for a vNext task. The repository source files frozen into that revision
remain the human-declared Requirement source, so the Controller must
mechanically detect when they stop matching the frozen authority:

    ACTIVE REVISION SOURCE SNAPSHOT
        !=
    CURRENT AUTHORITATIVE SOURCE BYTES
        ->
    REQUIREMENT SOURCE DRIFT
        ->
    fail closed: durable HUMAN_REQUIRED
    reason = requirement_revision_required

On drift the Controller deliberately does NOT:

- modify ``active.json``;
- create or activate a new Requirement Revision;
- reinterpret the changed source bytes;
- run Development, Auditor, Repair, or Completion Authority;
- fall back to legacy semantics;
- let any Agent judge whether the change matters.

New Requirement Revisions stay explicit human intent. This module never
creates or activates a revision.

Authority corruption is distinct from source drift and keeps the existing
Phase 1 fail-closed semantics:

A. the active pointer is malformed or the frozen revision is broken
   -> authority integrity failure (blocked /
   ``requirement_revision_invalid``), never reported as source drift;

B. the active revision is valid but current repository source bytes no
   longer match it
   -> HUMAN_REQUIRED(requirement_revision_required).

Legacy tasks (no active Requirement Revision) are unaffected: the guard is
a mechanical no-op there.
"""

from __future__ import annotations

from pathlib import Path

from long_agent_orchestrator.audit_runtime import (
    AuditRuntimeError,
    load_active_requirement_revision,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    save_autonomous_state,
)
from long_agent_orchestrator.human_authorization import (
    HumanAuthorizationError,
    build_requirement_revision_authorization_request,
    save_human_authorization_request,
)
from long_agent_orchestrator.human_required_escalation import (
    escalate_to_human_required,
)
from long_agent_orchestrator.requirement_revision import (
    RequirementRevisionError,
    RequirementRevisionSourceError,
    RequirementSourceDriftEntry,
    compare_requirement_sources,
)
from long_agent_orchestrator.terminal_producer import (
    declare_terminal_producer,
)

# Keep structured details bounded; drift detail lists paths only and never
# Requirement content.
_MAX_DETAIL_ENTRIES = 20


class RequirementSourceDriftError(
    RuntimeError
):
    """Current authoritative source bytes drifted from the active revision.

    This is never raised for authority corruption (malformed active pointer
    or broken frozen revision); those keep their existing fail-closed
    integrity errors.
    """

    def __init__(
        self,
        *,
        requirement_revision_id: str,
        entries: tuple[
            RequirementSourceDriftEntry,
            ...,
        ],
        context: str | None = None,
    ) -> None:
        self.requirement_revision_id = (
            requirement_revision_id
        )
        self.entries = entries
        self.context = context

        super().__init__(
            _drift_detail(
                requirement_revision_id,
                entries,
                context=context,
            )
        )

    @property
    def detail(
        self,
    ) -> str:
        """Structured drift detail: drift type + source path per entry."""

        return str(self)


def _drift_detail(
    requirement_revision_id: str,
    entries: tuple[
        RequirementSourceDriftEntry,
        ...,
    ],
    *,
    context: str | None,
) -> str:
    rendered = ", ".join(
        f"{entry.drift_type}: {entry.source_path}"
        for entry in (
            entries[:_MAX_DETAIL_ENTRIES]
        )
    )

    if len(entries) > _MAX_DETAIL_ENTRIES:
        rendered += (
            f", … (+{len(entries) - _MAX_DETAIL_ENTRIES} more)"
        )

    suffix = (
        f" ({context})"
        if context is not None
        else ""
    )

    return (
        "requirement source drift vs active "
        f"{requirement_revision_id}{suffix}: "
        f"{rendered}; autonomous continuation "
        "is prohibited until an explicit human "
        "Requirement revision or restart"
    )


def _missing_repository_entries(
    manifest_files: tuple[str, ...],
) -> tuple[
    RequirementSourceDriftEntry,
    ...,
]:
    return tuple(
        RequirementSourceDriftEntry(
            source_path=source_path,
            drift_type="missing",
        )
        for source_path in manifest_files
    )


def assert_active_requirement_sources_unchanged(
    *,
    repository_path: Path,
    task_directory: Path,
) -> None:
    """Fail closed when active Requirement sources drifted.

    Semantics:

    - no active Requirement Revision -> return (legacy task; the guard does
      not apply and legacy semantics stay unchanged);
    - active pointer malformed / frozen revision broken -> the existing
      authority integrity errors propagate unchanged (case A);
    - current repository source bytes differ from the frozen authority ->
      raise :class:`RequirementSourceDriftError` (case B).

    This function performs no writes and never creates or activates a
    revision. Drift is judged only on exact source content and
    repository-relative path identity: filesystem metadata such as mtime,
    inode, git status, or commit hash never contributes to the decision.
    """

    active = load_active_requirement_revision(
        task_directory=task_directory
    )

    if active is None:
        return

    pointer, manifest = active

    try:
        comparison = compare_requirement_sources(
            repository_path=repository_path,
            task_directory=task_directory,
            requirement_revision_id=(
                pointer.requirement_revision_id
            ),
        )
    except RequirementRevisionSourceError as exc:
        # The repository itself is unavailable/unresolvable. Every
        # authoritative source is therefore missing from the current
        # repository: report drift, never reinterpret or continue.
        raise RequirementSourceDriftError(
            requirement_revision_id=(
                pointer.requirement_revision_id
            ),
            entries=(
                _missing_repository_entries(
                    tuple(
                        entry.source_path
                        for entry in manifest.files
                    )
                )
            ),
            context=(
                "authoritative repository "
                f"unavailable: {repository_path}"
            ),
        ) from exc

    if comparison.matches:
        return

    raise RequirementSourceDriftError(
        requirement_revision_id=(
            pointer.requirement_revision_id
        ),
        entries=comparison.drift_entries,
    )


def _blocked_authority_state(
    state: AutonomousState,
    task_directory: Path,
    *,
    exc: Exception,
) -> AutonomousState:
    """Phase 1 authority-corruption semantics (case A), unchanged.

    A malformed active pointer or broken frozen revision is never wrapped
    as ordinary source drift: the task is blocked with the existing
    ``requirement_revision_invalid`` shape.
    """

    blocked = state.model_copy(deep=True)

    declare_terminal_producer(
        "requirement_source_authority"
        "._blocked_authority_state"
    )
    blocked.status = "blocked"
    blocked.handoff_ready = False
    blocked.failure_kind = (
        "requirement_revision_invalid"
    )
    blocked.last_stage_result = (
        "requirement_revision_invalid"
    )
    blocked.last_error = (
        f"vNext completion barrier failure: {exc}"
    )[:500]

    save_autonomous_state(
        blocked,
        task_directory,
    )

    return blocked


def enforce_requirement_source_authority(
    state: AutonomousState,
    task_directory: Path,
    *,
    repository_path: Path,
) -> AutonomousState | None:
    """Unified Controller guard for one continuation boundary.

    Returns ``None`` when continuation is permitted:

    - legacy task (no active Requirement Revision); or
    - active revision valid and current source bytes unchanged.

    Otherwise it persists and returns the fail-closed state:

    - source drift -> durable HUMAN_REQUIRED with
      ``reason=requirement_revision_required`` and a structured detail
      naming the drift type and repository-relative source path(s);
    - authority corruption -> blocked ``requirement_revision_invalid``
      (existing Phase 1 semantics).

    The guard itself never creates or activates a revision, never modifies
    ``active.json``, and never invokes a model. Callers must stop the
    current continuation path when a state is returned.
    """

    try:
        assert_active_requirement_sources_unchanged(
            repository_path=repository_path,
            task_directory=task_directory,
        )
    except RequirementSourceDriftError as exc:
        try:
            active = load_active_requirement_revision(
                task_directory=task_directory
            )
            if active is None:
                raise HumanAuthorizationError(
                    "active Requirement revision disappeared during drift guard"
                )
            _, manifest = active
            request = build_requirement_revision_authorization_request(
                task_id=state.task_id,
                task_directory=task_directory,
                repository_path=repository_path,
                manifest=manifest,
                drift_entries=exc.entries,
                reason=exc.detail,
            )
            save_human_authorization_request(request, task_directory)
        except (
            AuditRuntimeError,
            RequirementRevisionError,
            HumanAuthorizationError,
        ) as proposal_exc:
            return _blocked_authority_state(
                state,
                task_directory,
                exc=proposal_exc,
            )
        return escalate_to_human_required(
            state,
            task_directory,
            reason="requirement_revision_required",
            detail=exc.detail,
        )
    except (
        AuditRuntimeError,
        RequirementRevisionError,
    ) as exc:
        return _blocked_authority_state(
            state,
            task_directory,
            exc=exc,
        )

    return None


__all__ = [
    "RequirementSourceDriftError",
    "assert_active_requirement_sources_unchanged",
    "enforce_requirement_source_authority",
]
