"""Tests for Controller-owned mechanical Requirement State."""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from long_agent_orchestrator.requirement_contract_runtime import (
    build_requirement_index,
    parse_requirement_markdown,
)
from long_agent_orchestrator.requirement_state import (
    RequirementStateDocument,
    RequirementStateSchemaError,
    build_requirement_state,
    calculate_final_status,
    load_requirement_state,
    required_blocking_requirement_ids,
    required_pending_requirement_ids,
    requirement_state_matches_context,
    requirement_state_path,
    save_requirement_state,
    set_automated_status,
    set_human_status,
    task_requirements_complete,
)


def _block(
    requirement_id: str,
    *,
    required: str = "yes",
    verification: str = "auto",
) -> str:
    return f"""\
### {requirement_id} — Example

Required: {required}
Verification: {verification}

Requirement:
Perform the required behavior.
"""


def _index():
    requirements = []

    requirements.extend(
        parse_requirement_markdown(
            _block(
                "REQ-AUTO",
                verification="auto",
            ),
            source_file="auto.md",
        )
    )

    requirements.extend(
        parse_requirement_markdown(
            _block(
                "REQ-MANUAL",
                verification="manual",
            ),
            source_file="manual.md",
        )
    )

    requirements.extend(
        parse_requirement_markdown(
            _block(
                "REQ-HYBRID",
                verification="hybrid",
            ),
            source_file="hybrid.md",
        )
    )

    requirements.extend(
        parse_requirement_markdown(
            _block(
                "REQ-OPTIONAL",
                required="no",
                verification="auto",
            ),
            source_file="optional.md",
        )
    )

    return build_requirement_index(
        requirements
    )


def _state():
    return build_requirement_state(
        requirement_revision_id=(
            "REQREV-000001"
        ),
        project_snapshot_id=(
            "SNAP-000001"
        ),
        audit_cycle=1,
        requirements=_index(),
    )


def test_build_initial_state_by_verification_mode() -> None:
    state = _state()

    auto = state.requirements[
        "REQ-AUTO"
    ]
    manual = state.requirements[
        "REQ-MANUAL"
    ]
    hybrid = state.requirements[
        "REQ-HYBRID"
    ]

    assert auto.automated_status == "pending"
    assert auto.human_status == "not_required"
    assert auto.final_status == "pending"

    assert (
        manual.automated_status
        == "not_required"
    )
    assert manual.human_status == "pending"
    assert manual.final_status == "pending"

    assert (
        hybrid.automated_status
        == "pending"
    )
    assert hybrid.human_status == "pending"
    assert hybrid.final_status == "pending"


def test_requirements_are_sorted() -> None:
    state = _state()

    assert list(
        state.requirements
    ) == sorted(
        state.requirements
    )


def test_auto_verified_becomes_final_verified() -> None:
    state = set_automated_status(
        state=_state(),
        requirement_id="REQ-AUTO",
        status="verified",
    )

    entry = state.requirements[
        "REQ-AUTO"
    ]

    assert (
        entry.automated_status
        == "verified"
    )
    assert (
        entry.final_status
        == "verified"
    )


@pytest.mark.parametrize(
    "status",
    [
        "confirmed_gap",
        "insufficient_evidence",
    ],
)
def test_auto_blockers_become_final_blocked(
    status: str,
) -> None:
    state = set_automated_status(
        state=_state(),
        requirement_id="REQ-AUTO",
        status=status,  # type: ignore[arg-type]
    )

    assert (
        state.requirements[
            "REQ-AUTO"
        ].final_status
        == "blocked"
    )


def test_manual_verified_becomes_final_verified() -> None:
    state = set_human_status(
        state=_state(),
        requirement_id="REQ-MANUAL",
        status="verified",
    )

    assert (
        state.requirements[
            "REQ-MANUAL"
        ].final_status
        == "verified"
    )


def test_manual_rejection_becomes_blocked() -> None:
    state = set_human_status(
        state=_state(),
        requirement_id="REQ-MANUAL",
        status="rejected",
    )

    assert (
        state.requirements[
            "REQ-MANUAL"
        ].final_status
        == "blocked"
    )


def test_hybrid_requires_both_sides_verified() -> None:
    state = _state()

    state = set_automated_status(
        state=state,
        requirement_id="REQ-HYBRID",
        status="verified",
    )

    assert (
        state.requirements[
            "REQ-HYBRID"
        ].final_status
        == "pending"
    )

    state = set_human_status(
        state=state,
        requirement_id="REQ-HYBRID",
        status="verified",
    )

    assert (
        state.requirements[
            "REQ-HYBRID"
        ].final_status
        == "verified"
    )


def test_hybrid_gap_blocks_even_with_human_verified() -> None:
    state = _state()

    state = set_human_status(
        state=state,
        requirement_id="REQ-HYBRID",
        status="verified",
    )
    state = set_automated_status(
        state=state,
        requirement_id="REQ-HYBRID",
        status="confirmed_gap",
    )

    assert (
        state.requirements[
            "REQ-HYBRID"
        ].final_status
        == "blocked"
    )


def test_hybrid_human_rejection_blocks() -> None:
    state = _state()

    state = set_automated_status(
        state=state,
        requirement_id="REQ-HYBRID",
        status="verified",
    )
    state = set_human_status(
        state=state,
        requirement_id="REQ-HYBRID",
        status="rejected",
    )

    assert (
        state.requirements[
            "REQ-HYBRID"
        ].final_status
        == "blocked"
    )


def test_auto_rejects_human_verification_state() -> None:
    with pytest.raises(
        RequirementStateSchemaError,
        match="human_status",
    ):
        set_human_status(
            state=_state(),
            requirement_id="REQ-AUTO",
            status="verified",
        )


def test_manual_rejects_automated_verification_state() -> None:
    with pytest.raises(
        RequirementStateSchemaError,
        match="automated_status",
    ):
        set_automated_status(
            state=_state(),
            requirement_id="REQ-MANUAL",
            status="verified",
        )


def test_hybrid_rejects_not_required_statuses() -> None:
    with pytest.raises(
        RequirementStateSchemaError,
        match="automated_status",
    ):
        set_automated_status(
            state=_state(),
            requirement_id="REQ-HYBRID",
            status="not_required",
        )

    with pytest.raises(
        RequirementStateSchemaError,
        match="human_status",
    ):
        set_human_status(
            state=_state(),
            requirement_id="REQ-HYBRID",
            status="not_required",
        )


def test_final_status_cannot_be_authored_independently() -> None:
    payload = _state().model_dump(
        mode="json"
    )

    payload["requirements"][
        "REQ-AUTO"
    ]["final_status"] = "verified"

    with pytest.raises(
        ValidationError,
        match="final_status",
    ):
        RequirementStateDocument.model_validate(
            payload
        )


def test_state_updates_return_new_document() -> None:
    original = _state()

    updated = set_automated_status(
        state=original,
        requirement_id="REQ-AUTO",
        status="verified",
    )

    assert (
        original.requirements[
            "REQ-AUTO"
        ].automated_status
        == "pending"
    )
    assert (
        updated.requirements[
            "REQ-AUTO"
        ].automated_status
        == "verified"
    )


def test_save_and_load_round_trip(
    tmp_path: Path,
) -> None:
    task = tmp_path / "task"
    state = _state()

    path = save_requirement_state(
        task_directory=task,
        state=state,
    )

    assert path == requirement_state_path(
        task
    )

    restored = load_requirement_state(
        task_directory=task
    )

    assert restored == state


def test_unknown_state_field_is_rejected(
    tmp_path: Path,
) -> None:
    task = tmp_path / "task"

    save_requirement_state(
        task_directory=task,
        state=_state(),
    )

    path = requirement_state_path(
        task
    )

    payload = json.loads(
        path.read_text(
            encoding="utf-8"
        )
    )
    payload["unexpected"] = True

    path.write_text(
        json.dumps(
            payload,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    with pytest.raises(
        RequirementStateSchemaError,
        match="unexpected",
    ):
        load_requirement_state(
            task_directory=task
        )


def test_state_key_must_match_requirement_id() -> None:
    payload = _state().model_dump(
        mode="json"
    )

    entry = payload[
        "requirements"
    ].pop("REQ-AUTO")

    payload[
        "requirements"
    ]["REQ-WRONG"] = entry

    payload["requirements"] = dict(
        sorted(
            payload[
                "requirements"
            ].items()
        )
    )

    with pytest.raises(
        ValidationError,
        match="does not match",
    ):
        RequirementStateDocument.model_validate(
            payload
        )


def test_context_matching_is_mechanical() -> None:
    state = _state()

    assert requirement_state_matches_context(
        state=state,
        requirement_revision_id=(
            "REQREV-000001"
        ),
        project_snapshot_id=(
            "SNAP-000001"
        ),
        audit_cycle=1,
    )

    assert not requirement_state_matches_context(
        state=state,
        requirement_revision_id=(
            "REQREV-000002"
        ),
        project_snapshot_id=(
            "SNAP-000001"
        ),
        audit_cycle=1,
    )

    assert not requirement_state_matches_context(
        state=state,
        requirement_revision_id=(
            "REQREV-000001"
        ),
        project_snapshot_id=(
            "SNAP-000002"
        ),
        audit_cycle=1,
    )

    assert not requirement_state_matches_context(
        state=state,
        requirement_revision_id=(
            "REQREV-000001"
        ),
        project_snapshot_id=(
            "SNAP-000001"
        ),
        audit_cycle=2,
    )

def test_new_snapshot_build_resets_verification_state() -> None:
    original = _state()

    original = set_automated_status(
        state=original,
        requirement_id="REQ-AUTO",
        status="verified",
    )
    original = set_human_status(
        state=original,
        requirement_id="REQ-MANUAL",
        status="verified",
    )

    replacement = build_requirement_state(
        requirement_revision_id=(
            "REQREV-000001"
        ),
        project_snapshot_id=(
            "SNAP-000002"
        ),
        audit_cycle=2,
        requirements=_index(),
    )

    assert (
        original.requirements[
            "REQ-AUTO"
        ].final_status
        == "verified"
    )
    assert (
        original.requirements[
            "REQ-MANUAL"
        ].final_status
        == "verified"
    )

    assert (
        replacement.requirements[
            "REQ-AUTO"
        ].automated_status
        == "pending"
    )
    assert (
        replacement.requirements[
            "REQ-MANUAL"
        ].human_status
        == "pending"
    )


def test_task_complete_requires_all_required_verified() -> None:
    state = _state()

    assert not task_requirements_complete(
        state
    )

    state = set_automated_status(
        state=state,
        requirement_id="REQ-AUTO",
        status="verified",
    )
    state = set_human_status(
        state=state,
        requirement_id="REQ-MANUAL",
        status="verified",
    )
    state = set_automated_status(
        state=state,
        requirement_id="REQ-HYBRID",
        status="verified",
    )
    state = set_human_status(
        state=state,
        requirement_id="REQ-HYBRID",
        status="verified",
    )

    assert task_requirements_complete(
        state
    )


def test_optional_blocker_does_not_block_task_completion() -> None:
    state = _state()

    state = set_automated_status(
        state=state,
        requirement_id="REQ-AUTO",
        status="verified",
    )
    state = set_human_status(
        state=state,
        requirement_id="REQ-MANUAL",
        status="verified",
    )
    state = set_automated_status(
        state=state,
        requirement_id="REQ-HYBRID",
        status="verified",
    )
    state = set_human_status(
        state=state,
        requirement_id="REQ-HYBRID",
        status="verified",
    )

    state = set_automated_status(
        state=state,
        requirement_id="REQ-OPTIONAL",
        status="confirmed_gap",
    )

    assert (
        state.requirements[
            "REQ-OPTIONAL"
        ].final_status
        == "blocked"
    )
    assert task_requirements_complete(
        state
    )


def test_required_blocked_and_pending_queries() -> None:
    state = _state()

    state = set_automated_status(
        state=state,
        requirement_id="REQ-AUTO",
        status="confirmed_gap",
    )

    assert required_blocking_requirement_ids(
        state
    ) == (
        "REQ-AUTO",
    )

    assert required_pending_requirement_ids(
        state
    ) == (
        "REQ-HYBRID",
        "REQ-MANUAL",
    )


@pytest.mark.parametrize(
    (
        "verification",
        "automated",
        "human",
        "expected",
    ),
    [
        (
            "auto",
            "pending",
            "not_required",
            "pending",
        ),
        (
            "auto",
            "verified",
            "not_required",
            "verified",
        ),
        (
            "auto",
            "confirmed_gap",
            "not_required",
            "blocked",
        ),
        (
            "auto",
            "insufficient_evidence",
            "not_required",
            "blocked",
        ),
        (
            "manual",
            "not_required",
            "pending",
            "pending",
        ),
        (
            "manual",
            "not_required",
            "verified",
            "verified",
        ),
        (
            "manual",
            "not_required",
            "rejected",
            "blocked",
        ),
        (
            "hybrid",
            "pending",
            "pending",
            "pending",
        ),
        (
            "hybrid",
            "verified",
            "pending",
            "pending",
        ),
        (
            "hybrid",
            "verified",
            "verified",
            "verified",
        ),
        (
            "hybrid",
            "verified",
            "rejected",
            "blocked",
        ),
    ],
)
def test_final_status_matrix(
    verification: str,
    automated: str,
    human: str,
    expected: str,
) -> None:
    assert calculate_final_status(
        verification=verification,  # type: ignore[arg-type]
        automated_status=automated,  # type: ignore[arg-type]
        human_status=human,  # type: ignore[arg-type]
    ) == expected


def test_missing_state_preserves_file_not_found(
    tmp_path: Path,
) -> None:
    with pytest.raises(
        FileNotFoundError,
    ):
        load_requirement_state(
            task_directory=(
                tmp_path / "task"
            )
        )
