"""Controller-authored diagnostic lineage for model-backed protocol boundaries.

The run logs already retain the raw provider stream and the accepted
structured output:

    logs/<timestamp>_<run_id>.json
    logs/<timestamp>_<run_id>.events.ndjson

What was missing is the Controller-side back-pointer: after a protocol
boundary canonicalizes, validates, rejects, or persists a semantic
proposal, nothing durable correlated that decision back to the exact
``run_id`` that produced it.  Reconstructing an incident meant scanning
every run log by hand.

This module adds one small append-only task-local record:

    logs/controller-protocol-events.ndjson

Each line is one Controller-authored lineage event tying an existing
``run_id`` to the Controller protocol decision made on top of it.

AUTHORITY BOUNDARY
------------------

Lineage is diagnostic only.  It never decides model semantics, stage
acceptance, PLAN status, attempts, recovery budgets, audit verdicts,
verification truth, task completion, or state transitions.  The strict
protocols and AutonomousState remain authoritative; this file is never
read back by any execution, replay, or recovery path.

IDENTIFIERS
-----------

No new identifier is minted.  Every event reuses the existing lineage
spine — ``task_id``, ``run_id`` (parsed back out of the existing run-log
filename), ``node_name``, ``call_kind``, ``active_call_sequence``, plus
whatever of ``stage_id`` / ``plan_revision`` / ``audit_cycle`` /
``repair_request_id`` the boundary naturally has.

FAILURE SAFETY
--------------

``append_controller_lineage_event`` is strictly fail-open: any failure
to append is swallowed and reported as ``None``.  A lineage failure must
never change a semantic outcome, consume an attempt, or corrupt
authoritative state.  The repository has no logging framework; a missing
diagnostic line is itself the visible symptom, and the authoritative run
log is unaffected.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

CONTROLLER_LINEAGE_SCHEMA_VERSION = 1

CONTROLLER_PROTOCOL_EVENTS_FILENAME = "controller-protocol-events.ndjson"

# Bound for the one-line stderr warning emitted when a lineage append
# fails.  The warning is an operator symptom, not a log record: it must
# stay small, never recurse into another lineage write, and never raise.
MAX_LINEAGE_WARNING_CHARACTERS = 200

# Event vocabulary.  Kept deliberately small: each kind answers a
# distinct operator question at a model-backed protocol boundary.
#
# provider_structured_output_exhausted
#     The provider's bounded structured-output retry loop ran out.  No
#     accepted semantic proposal crossed the process boundary, so no
#     Controller rejection ever happened.  Truth matters here: this is
#     NOT a canonicalization rejection.
# proposal_rejected
#     A proposal was received and the Controller rejected it during
#     parsing or semantic canonicalization.
# canonical_document_rejected
#     Canonicalization compiled a document that the strict internal
#     validator then rejected — a canonicalizer defect, reported
#     separately from a model-side proposal rejection.
# persistence_failed
#     The canonical document existed but durable persistence of its
#     rendered artifacts failed.
# canonicalization_succeeded
#     A semantic proposal was accepted and the Controller compiled the
#     canonical protocol object, but this boundary does not itself
#     persist it (a later runtime layer owns durable publication,
#     joinable through the boundary's existing identifier).
# protocol_persisted
#     A semantic proposal was accepted, canonicalized, and durably
#     persisted.  Carries the canonical digest and persistence targets.
EVENT_PROVIDER_STRUCTURED_OUTPUT_EXHAUSTED = "provider_structured_output_exhausted"
EVENT_PROPOSAL_REJECTED = "proposal_rejected"
EVENT_CANONICAL_DOCUMENT_REJECTED = "canonical_document_rejected"
EVENT_PERSISTENCE_FAILED = "persistence_failed"
EVENT_CANONICALIZATION_SUCCEEDED = "canonicalization_succeeded"
EVENT_PROTOCOL_PERSISTED = "protocol_persisted"

# Rejection families.  ``missing_structured_output`` stays a proposal
# rejection because a successful call returned no structured output at
# all, which is still a model-side protocol failure, not a Controller
# canonicalization defect.
ERROR_FAMILY_MISSING_STRUCTURED_OUTPUT = "missing_structured_output"
ERROR_FAMILY_PROPOSAL_SCHEMA = "proposal_schema"
ERROR_FAMILY_PROPOSAL_SEMANTIC = "proposal_semantic"
ERROR_FAMILY_CANONICAL_DOCUMENT = "canonical_document"
ERROR_FAMILY_PERSISTENCE = "persistence"

# Error detail is bounded with the same convention the protocol
# boundaries already use for their 500-character diagnostics.
MAX_LINEAGE_ERROR_DETAIL_CHARACTERS = 500


def controller_protocol_events_path(
    task_directory: Path,
) -> Path:
    """Return the task-local controller lineage event log path."""

    return task_directory / "logs" / CONTROLLER_PROTOCOL_EVENTS_FILENAME


def run_id_from_run_log_path(
    log_path: Path,
) -> str | None:
    """Extract the existing ``run_id`` from a run-log filename.

    ``RunLogger`` names every run log
    ``<timestamp>_<run_id>.json`` where ``run_id`` is a 32-character
    hex UUID.  The timestamp contains no underscore, so the split is
    unambiguous.  Returns ``None`` for anything else rather than
    guessing — lineage must never mint or guess identifiers.
    """

    stem = log_path.name

    if stem.endswith(".json"):
        stem = stem[: -len(".json")]

    timestamp_part, separator, run_id_part = stem.rpartition("_")

    if not separator or not timestamp_part:
        return None

    if len(run_id_part) != 32:
        return None

    try:
        int(run_id_part, 16)
    except ValueError:
        return None

    return run_id_part


def events_log_path_for_run_log(
    log_path: Path,
) -> Path:
    """Return the events NDJSON sibling of one run-log JSON path."""

    if log_path.name.endswith(".json"):
        return log_path.with_name(log_path.name[: -len(".json")] + ".events.ndjson")

    return log_path.with_name(log_path.name + ".events.ndjson")


def run_linkage_fields(
    log_path: Path | None,
) -> dict[str, str]:
    """Build the run back-pointer fields for one lineage event.

    Returns the ``run_id``, the run JSON path, and — only when the
    streaming events log actually exists on disk — its path.  The raw
    model stream stays in those files; lineage only points at them.
    """

    if log_path is None:
        return {}

    fields: dict[str, str] = {"run_log_path": str(log_path)}

    run_id = run_id_from_run_log_path(log_path)

    if run_id is not None:
        fields["run_id"] = run_id

    events_path = events_log_path_for_run_log(log_path)

    if events_path.is_file():
        fields["events_log_path"] = str(events_path)

    return fields


def canonical_protocol_digest(
    payload: Any,
) -> str:
    """Return a deterministic digest of one canonical protocol object.

    Same semantics as the existing repair-plan digests: SHA-256 over
    the canonical JSON representation (sorted keys, compact
    separators, ``ensure_ascii=False``) of the document.  The digest
    proves which canonical document the Controller generated without
    duplicating its narrative payload.
    """

    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")

    return hashlib.sha256(encoded).hexdigest()


def bound_error_detail(
    detail: str | None,
) -> str | None:
    """Bound lineage error detail with the existing 500-char rule."""

    if detail is None:
        return None

    text = detail.strip()

    if not text:
        return None

    return text[:MAX_LINEAGE_ERROR_DETAIL_CHARACTERS]


def persistence_target_field(
    path: Path,
    *,
    root: Path,
) -> str:
    """Render one persistence target relative to its natural root.

    Falls back to the full path when the target is not under ``root``
    (for example an absolute path from a differently-located test
    fixture); lineage records facts, it never rewrites them.
    """

    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)


def build_controller_lineage_event(
    **fields: Any,
) -> dict[str, Any]:
    """Assemble one lineage event record with Controller-owned headers.

    Fields the boundary does not have are simply omitted; internal
    nulls are avoided because omission already means "not applicable
    here".  ``schema_version`` and ``timestamp`` are always
    Controller-authored.
    """

    event: dict[str, Any] = {
        "schema_version": (CONTROLLER_LINEAGE_SCHEMA_VERSION),
        "timestamp": datetime.now(UTC).isoformat(),
    }

    for key, value in fields.items():
        if value is None:
            continue

        if isinstance(value, str) and not value.strip():
            continue

        event[key] = value

    return event


def _warn_lineage_append_failure(
    task_directory: Path,
    error: BaseException,
) -> None:
    """Emit one bounded stderr warning for a failed lineage append.

    This is the visible symptom the fail-open contract otherwise lacks:
    no logging framework exists in this repository, so a single small
    conventional stderr line is used.  It deliberately writes nothing
    to the lineage channel itself (no recursion), and its own failure
    is swallowed — the warning can never change a semantic outcome.
    """

    try:
        detail = (
            repr(error)
            if not str(error)
            else str(error)
        )

        message = (
            "controller lineage append failed "
            f"(diagnostic only; outcome unaffected): "
            f"{detail}"
        )

        sys.stderr.write(
            message[
                :MAX_LINEAGE_WARNING_CHARACTERS
            ]
            + "\n"
        )
    except Exception:
        # The warning itself is best-effort and never authoritative.
        pass


def append_controller_lineage_event(
    task_directory: Path,
    event: dict[str, Any],
) -> Path | None:
    """Append one lineage event as a single NDJSON line.

    The write is one ``os.write`` on a descriptor opened with
    ``O_APPEND``, so concurrent writers append whole lines and never
    interleave inside one record.  Returns the events path on success
    and ``None`` on any failure — diagnostics are fail-open and never
    propagate an exception into a protocol boundary.  A failure still
    emits one bounded stderr warning so it is not completely silent.
    """

    try:
        line = (
            json.dumps(
                event,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            + "\n"
        ).encode("utf-8")

        target_path = controller_protocol_events_path(task_directory)

        target_path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        descriptor = os.open(
            target_path,
            os.O_WRONLY | os.O_CREAT | os.O_APPEND,
            0o644,
        )

        try:
            os.write(descriptor, line)
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

        return target_path
    except Exception as exc:
        # Fail-open by contract: a lineage failure must never change a
        # semantic outcome.  The authoritative run log and protocol
        # artifacts are already durably written elsewhere.
        _warn_lineage_append_failure(
            task_directory,
            exc,
        )

        return None


def read_controller_lineage_events(
    task_directory: Path,
    *,
    run_id: str | None = None,
    node_name: str | None = None,
    call_kind: str | None = None,
    active_call_sequence: int | None = None,
) -> list[dict[str, Any]]:
    """Read lineage events for read-only operator inspection.

    Malformed or torn partial lines are skipped, never raised: the
    lineage file is diagnostic only and cannot affect state replay.
    Optional filters mirror the existing lineage spine.
    """

    path = controller_protocol_events_path(task_directory)

    try:
        content = path.read_text(encoding="utf-8")
    except OSError:
        return []

    events: list[dict[str, Any]] = []

    for line in content.splitlines():
        text = line.strip()

        if not text:
            continue

        try:
            event = json.loads(text)
        except json.JSONDecodeError:
            continue

        if not isinstance(event, dict):
            continue

        if run_id is not None and event.get("run_id") != run_id:
            continue

        if node_name is not None and event.get("node_name") != node_name:
            continue

        if call_kind is not None and event.get("call_kind") != call_kind:
            continue

        if (
            active_call_sequence is not None
            and event.get("active_call_sequence") != active_call_sequence
        ):
            continue

        events.append(event)

    return events
