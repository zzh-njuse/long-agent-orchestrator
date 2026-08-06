"""Centralized Audit Product View exclusion policy.

The Auditor evaluates:

    AUTHORITATIVE REQUIREMENTS
        +
    PRODUCT STATE
        +
    CONTROLLER-SUPPLIED AUDIT CONTEXT

and must never evaluate the Developer's own claims about product state.

The Audit Product View therefore mechanically excludes Development and
Controller control-plane artifacts before any Auditor-visible surface is
built. This module is the single policy definition. Project Snapshot
capture, disposable execution-workspace materialization, and the Phase B
product view all consume this one policy; they do not carry their own deny
lists.

Excluded control-plane locations
--------------------------------

``.agent``
    Controller-owned runtime state (task state root, checkpoints, run logs)
    when it lives inside the audited repository.

``docs/agent``
    The Development control plane defined by the structured stage protocol
    (``docs/agent/PROTOCOL.md``): TASK.md, PLAN.json, HANDOFF.md,
    DECISIONS.md, STAGE_RESULT.json, and any other Development completion
    claim or orchestration control document.

Matching semantics
------------------

Exclusion is deterministic and path-component aware:

- repository paths are POSIX, repository-relative, and canonical (the
  Project Snapshot layer validates this before any policy call);
- a path is excluded when its leading full path components equal one of the
  excluded sequences, so every nested child is excluded as well;
- components match exactly, therefore ``docs/agent-guide.md``,
  ``docs/product/agent.md``, and ``src/user_agent/`` are product surface
  and remain visible;
- no substring matching is used anywhere.

The sequences are anchored at the repository root because the structured
stage protocol fixes those control artifacts at exactly those locations.

Symlink semantics
-----------------

A symlink whose literal target, normalized relative to the link's parent
directory with pure path algebra (no filesystem access), lands inside an
excluded sequence is excluded from the Audit Product View as well. This
prevents excluded control artifacts from leaking through a link even though
the direct path is hidden.

Absolute targets, targets that escape the repository, and targets that are
not plain relative POSIX paths are not excluded here: the Project Snapshot
keeps its existing structural representation of such links, and the
disposable workspace materializer fails closed when it cannot represent
them safely.
"""

from __future__ import annotations

from pathlib import PurePosixPath

# Repository-root-anchored sequences of full path components identifying
# Development / Controller control-plane artifacts.
AUDIT_PRODUCT_VIEW_EXCLUDED_SEQUENCES: tuple[
    tuple[str, ...],
    ...,
] = (
    (".agent",),
    ("docs", "agent"),
)


class AuditProductViewExclusionError(
    ValueError
):
    """A path cannot be classified against the exclusion policy."""


def _split_components(
    path: str,
) -> tuple[str, ...]:
    pure = PurePosixPath(path)

    if (
        not path
        or pure.is_absolute()
        or ".." in pure.parts
        or "." in pure.parts
        or "\\" in path
        or pure.as_posix() != path
    ):
        raise AuditProductViewExclusionError(
            f"path is not a canonical repository-relative POSIX path: {path!r}"
        )

    return pure.parts


def is_excluded_audit_product_view_path(
    path: str,
) -> bool:
    """Return True when one repository path is control-plane content.

    Matching compares full leading path components against each excluded
    sequence. Substring guesses are impossible: ``docs/agent-guide.md`` is
    not excluded while ``docs/agent/HANDOFF.md`` and every deeper nested
    child are.
    """
    parts = _split_components(path)

    return any(
        parts[: len(sequence)] == sequence
        for sequence in (
            AUDIT_PRODUCT_VIEW_EXCLUDED_SEQUENCES
        )
    )


def _normalize_relative_target(
    *,
    link_path: str,
    target: str,
) -> tuple[str, ...] | None:
    """Normalize one symlink target against its link location.

    Returns the repository-relative component tuple of the target, or
    ``None`` when the target cannot be represented as a repository-internal
    relative path (absolute target, repository escape, empty target, or
    non-POSIX separators). The classification never touches the filesystem.
    """
    target_pure = PurePosixPath(target)

    # Symlink target text is raw link content, not a canonical snapshot
    # path, so only the shapes that cannot be classified algebraically are
    # rejected here. Component folding below handles "." and "..".
    if (
        not target
        or target_pure.is_absolute()
        or "\\" in target
    ):
        return None

    link_parts = _split_components(link_path)

    combined = list(link_parts[:-1])

    for component in target_pure.parts:
        if component == ".":
            continue

        if component == "..":
            if not combined:
                return None

            combined.pop()
            continue

        combined.append(component)

    if not combined:
        return None

    return tuple(combined)


def is_excluded_audit_product_view_symlink(
    *,
    path: str,
    target: str,
) -> bool:
    """Return True when one symlink would expose excluded control content.

    ``path`` is the repository-relative symlink path and ``target`` is its
    literal link-target text. The target is normalized with pure path
    algebra relative to the link's parent directory; no filesystem access
    happens. Only plain repository-internal relative targets can be
    classified; every other target shape returns ``False`` here and remains
    subject to the existing fail-safe materialization layer.
    """
    normalized = _normalize_relative_target(
        link_path=path,
        target=target,
    )

    if normalized is None:
        return False

    return any(
        normalized[: len(sequence)] == sequence
        for sequence in (
            AUDIT_PRODUCT_VIEW_EXCLUDED_SEQUENCES
        )
    )


__all__ = [
    "AUDIT_PRODUCT_VIEW_EXCLUDED_SEQUENCES",
    "AuditProductViewExclusionError",
    "is_excluded_audit_product_view_path",
    "is_excluded_audit_product_view_symlink",
]
