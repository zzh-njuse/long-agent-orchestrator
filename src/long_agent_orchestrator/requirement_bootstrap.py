"""Controller-owned vNext Requirement bootstrap for autonomous-start.

This is the production surface connecting explicit human start intent to the
Requirement Revision foundation:

    autonomous-start --requirement-file <repo-relative> [--requirement-file ...]
        -> validate the authoritative Requirement Contract
        -> create an immutable Requirement Revision
        -> explicit activate

The active revision pointer is bound to the current task runtime directory.
No Development/Claude invocation happens before this bootstrap succeeds, and
no agent can create or activate a revision through this module.

Failure fails closed: a failed bootstrap removes any partial requirement
runtime state and raises before Development can start.
"""

from __future__ import annotations

import shutil
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from long_agent_orchestrator.audit_runtime import (
    ActiveRequirementRevisionPointer,
    activate_requirement_revision,
    active_requirement_revision_path,
)
from long_agent_orchestrator.requirement_revision import (
    RequirementRevisionManifest,
    create_requirement_revision,
    requirement_revisions_root,
)


class RequirementBootstrapError(ValueError):
    """The vNext Requirement bootstrap cannot proceed."""


@dataclass(frozen=True, slots=True)
class RequirementBootstrapResult:
    """One successful explicit vNext Requirement bootstrap."""

    manifest: RequirementRevisionManifest
    pointer: ActiveRequirementRevisionPointer


def bootstrap_authoritative_requirement_revision(
    *,
    repository_path: Path,
    task_directory: Path,
    source_paths: Sequence[Path],
) -> RequirementBootstrapResult:
    """Create and explicitly activate the authoritative revision.

    This function must run under the autonomous Controller lock and before
    any Development/Claude invocation.
    """

    if not source_paths:
        raise RequirementBootstrapError(
            "at least one authoritative Requirement "
            "source file is required"
        )

    root = requirement_revisions_root(
        task_directory
    )

    if root.exists() or active_requirement_revision_path(
        task_directory
    ).exists():
        raise RequirementBootstrapError(
            "task already contains Requirement "
            "Revision runtime state; authoritative "
            "Requirements are frozen once at task "
            "start and cannot be re-bootstrapped"
        )

    try:
        manifest = create_requirement_revision(
            repository_path=repository_path,
            task_directory=task_directory,
            source_paths=list(source_paths),
        )

        pointer = activate_requirement_revision(
            task_directory=task_directory,
            requirement_revision_id=(
                manifest.requirement_revision_id
            ),
        )
    except (ValueError, OSError) as exc:
        # Fail closed: never leave a partial or orphaned revision that a
        # later start/resume could treat as authoritative.
        shutil.rmtree(
            root,
            ignore_errors=True,
        )
        raise RequirementBootstrapError(
            str(exc)
        ) from exc
    except BaseException:
        shutil.rmtree(
            root,
            ignore_errors=True,
        )
        raise

    return RequirementBootstrapResult(
        manifest=manifest,
        pointer=pointer,
    )
