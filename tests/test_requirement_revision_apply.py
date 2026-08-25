"""2.5 步骤 A：显式 apply 机制钉死测试（D3 子裁决 ①②③ 的机械骨架）。

钉死三件事：

1. 门——只有 HUMAN_REQUIRED(requirement_revision_required) 可进入；
   前置校验先于任何持久变更，拒绝的 apply 不留痕迹；
2. 骨架——冻结新 revision → 完整性校验 → 原子翻 active.json →
   不可变 apply 记录（proposal 保持 PENDING 为历史证据、历史不重写）→
   恢复升级前路由态并落盘；
3. 后果——resume 侧漂移守卫放行、状态经 v2 读门往返一致、
   apply 本身不引导新 audit cycle（惰性重绑定是下一次接缝的职责）。
"""

from datetime import datetime
from pathlib import Path

import pytest

from long_agent_orchestrator.audit_runtime import (
    load_active_requirement_revision,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
    save_autonomous_state,
)
from long_agent_orchestrator.human_authorization import (
    build_requirement_revision_authorization_request,
    human_authorization_request_path,
    load_human_authorization_request,
    save_human_authorization_request,
)
from long_agent_orchestrator.human_required_escalation import (
    enter_human_required,
)
from long_agent_orchestrator.requirement_bootstrap import (
    bootstrap_authoritative_requirement_revision,
)
from long_agent_orchestrator.requirement_revision import (
    RequirementRevisionSourceError,
    RequirementSourceDriftEntry,
    load_requirement_revision,
)
from long_agent_orchestrator.requirement_revision_apply import (
    RequirementRevisionApplyConflictError,
    RequirementRevisionApplyError,
    RequirementRevisionApplyRecord,
    apply_requirement_revision,
    load_requirement_revision_apply_history,
    requirement_revision_apply_record_path,
    save_requirement_revision_apply_record,
)
from long_agent_orchestrator.requirement_source_authority import (
    enforce_requirement_source_authority,
)


def _requirement_markdown(
    requirement_id: str,
    *,
    behavior: str = "Perform the behavior.",
) -> str:
    return f"""\
### {requirement_id} — Example

Required: yes
Verification: auto

Requirement:
{behavior}

Acceptance:
- The behavior is observable.

Verification Constraints:
- Exercise the real runtime path.
"""


def _make_task(tmp_path: Path) -> tuple[Path, Path]:
    repo = tmp_path / "repo"
    (repo / "docs").mkdir(parents=True)
    (repo / "docs" / "requirements.md").write_text(
        _requirement_markdown("REQ-EX-001"),
        encoding="utf-8",
    )
    (repo / "docs" / "reference.md").write_text(
        "Supporting reference material.\n",
        encoding="utf-8",
    )
    task_directory = tmp_path / "task"
    task_directory.mkdir()
    bootstrap_authoritative_requirement_revision(
        repository_path=repo,
        task_directory=task_directory,
        requirement_paths=[Path("docs/requirements.md")],
        reference_paths=[Path("docs/reference.md")],
    )
    return repo, task_directory


def _pre_escalation_state(repo: Path) -> AutonomousState:
    return AutonomousState(
        task_id="task-apply",
        repository_path=str(repo),
        task_description="explicit apply fixture",
        base_commit="base-commit-1",
        created_at="2026-08-25T00:00:00+00:00",
        status="paused",
        last_stage_result="plan_exhausted",
        handoff_ready=True,
    )


def _drift_repo(repo: Path) -> None:
    (repo / "docs" / "requirements.md").write_text(
        _requirement_markdown(
            "REQ-EX-001",
            behavior="Human-edited behavior.",
        ),
        encoding="utf-8",
    )


def _escalated_state(state: AutonomousState) -> AutonomousState:
    return enter_human_required(
        state,
        reason="requirement_revision_required",
        detail=(
            "requirement source drift: modified "
            "docs/requirements.md"
        ),
    )


def _save_proposal(
    repo: Path,
    task_directory: Path,
    state: AutonomousState,
) -> str:
    active = load_active_requirement_revision(
        task_directory=task_directory
    )
    assert active is not None
    _pointer, manifest = active
    request = build_requirement_revision_authorization_request(
        task_id=state.task_id,
        task_directory=task_directory,
        repository_path=repo,
        manifest=manifest,
        drift_entries=(
            RequirementSourceDriftEntry(
                source_path="docs/requirements.md",
                drift_type="modified",
            ),
        ),
        reason="requirement source drift",
        created_at="2026-08-25T01:00:00+00:00",
    )
    save_human_authorization_request(request, task_directory)
    return request.request_id


def _apply_kwargs(
    repo: Path,
    task_directory: Path,
    state: AutonomousState,
    **overrides: object,
) -> dict[str, object]:
    kwargs: dict[str, object] = {
        "state": state,
        "repository_path": repo,
        "task_directory": task_directory,
        "requirement_paths": ("docs/requirements.md",),
        "reference_paths": ("docs/reference.md",),
        "applied_at": "2026-08-25T04:00:00+00:00",
    }
    kwargs.update(overrides)
    return kwargs


# ── 骨架与门 ──


def test_apply_flips_pointer_writes_record_and_restores_state(
    tmp_path: Path,
) -> None:
    repo, task_directory = _make_task(tmp_path)
    pre = _pre_escalation_state(repo)
    escalated = _escalated_state(pre)
    save_autonomous_state(escalated, task_directory)
    request_id = _save_proposal(repo, task_directory, escalated)
    proposal_bytes = human_authorization_request_path(
        task_directory
    ).read_bytes()
    _drift_repo(repo)

    result = apply_requirement_revision(
        **_apply_kwargs(repo, task_directory, escalated)  # type: ignore[arg-type]
    )

    # 指针翻转：完整性校验后的原子翻动。
    assert result.pointer.requirement_revision_id == "REQREV-000002"
    assert result.manifest.requirement_revision_id == "REQREV-000002"
    active = load_active_requirement_revision(
        task_directory=task_directory
    )
    assert active is not None
    assert (
        active[0].requirement_revision_id == "REQREV-000002"
    )

    # apply 记录：独立、不可变、溯源完整。
    record = result.record
    assert record.task_id == "task-apply"
    assert record.authorization_request_id == request_id
    assert record.base_requirement_revision_id == "REQREV-000001"
    assert record.requirement_revision_id == "REQREV-000002"
    assert (
        record.requirement_set_fingerprint
        == result.manifest.fingerprint
    )
    assert record.requirement_paths == ("docs/requirements.md",)
    assert record.reference_paths == ("docs/reference.md",)
    assert datetime.fromisoformat(record.applied_at).tzinfo
    persisted_path = requirement_revision_apply_record_path(
        task_directory,
        "REQREV-000002",
    )
    assert persisted_path.is_file()
    reloaded = RequirementRevisionApplyRecord.model_validate_json(
        persisted_path.read_text(encoding="utf-8")
    )
    assert reloaded == record

    # 升级前路由态恢复：running 归一 paused 语义之外的原样还原。
    restored = result.state
    assert restored.status == "paused"
    assert restored.last_stage_result == "plan_exhausted"
    assert restored.handoff_ready is True
    assert restored.human_required_reason is None
    assert restored.human_required_detail is None
    assert restored.human_required_at is None
    assert restored.human_required_source_status is None
    assert (
        restored.human_required_source_last_stage_result is None
    )
    assert restored.human_required_source_handoff_ready is None
    assert restored.human_required_source_pending_input_type is None
    assert (
        restored
        .human_required_source_pending_human_verification_cycle
        is None
    )

    # proposal 保持 PENDING、逐字节不动——历史证据，不重写历史。
    proposal_path = human_authorization_request_path(task_directory)
    assert proposal_path.read_bytes() == proposal_bytes
    proposal = load_human_authorization_request(task_directory)
    assert proposal is not None
    assert proposal.status == "PENDING"

    # 状态已落盘且经 v2 读门往返一致。
    assert load_autonomous_state(task_directory) == restored

    # apply 不引导新 audit cycle：重绑定是下一次接缝的惰性职责。
    assert not (task_directory / "audit").exists()


def test_apply_without_pending_proposal_records_null_request_id(
    tmp_path: Path,
) -> None:
    repo, task_directory = _make_task(tmp_path)
    escalated = _escalated_state(_pre_escalation_state(repo))
    _drift_repo(repo)

    result = apply_requirement_revision(
        **_apply_kwargs(repo, task_directory, escalated)  # type: ignore[arg-type]
    )

    assert result.record.authorization_request_id is None
    assert result.pointer.requirement_revision_id == "REQREV-000002"


def test_apply_rejects_non_human_required_state(
    tmp_path: Path,
) -> None:
    repo, task_directory = _make_task(tmp_path)
    state = _pre_escalation_state(repo)
    save_autonomous_state(state, task_directory)
    _drift_repo(repo)

    with pytest.raises(RequirementRevisionApplyError):
        apply_requirement_revision(
            **_apply_kwargs(repo, task_directory, state)  # type: ignore[arg-type]
        )

    active = load_active_requirement_revision(
        task_directory=task_directory
    )
    assert active is not None
    assert active[0].requirement_revision_id == "REQREV-000001"
    assert load_requirement_revision_apply_history(
        task_directory
    ) == ()
    assert load_autonomous_state(task_directory) == state


def test_apply_rejects_other_human_required_reasons(
    tmp_path: Path,
) -> None:
    repo, task_directory = _make_task(tmp_path)
    blocked = enter_human_required(
        _pre_escalation_state(repo),
        reason="development_blocked",
        detail="stage budget exhausted",
    )

    with pytest.raises(RequirementRevisionApplyError):
        apply_requirement_revision(
            **_apply_kwargs(repo, task_directory, blocked)  # type: ignore[arg-type]
        )

    active = load_active_requirement_revision(
        task_directory=task_directory
    )
    assert active is not None
    assert active[0].requirement_revision_id == "REQREV-000001"


def test_apply_rejects_missing_source_snapshot(
    tmp_path: Path,
) -> None:
    repo, task_directory = _make_task(tmp_path)
    bare = _pre_escalation_state(repo)
    bare.status = "human_required"
    bare.human_required_reason = "requirement_revision_required"

    with pytest.raises(RequirementRevisionApplyError):
        apply_requirement_revision(
            **_apply_kwargs(repo, task_directory, bare)  # type: ignore[arg-type]
        )

    active = load_active_requirement_revision(
        task_directory=task_directory
    )
    assert active is not None
    assert active[0].requirement_revision_id == "REQREV-000001"


def test_apply_rejects_non_resumable_source_status(
    tmp_path: Path,
) -> None:
    repo, task_directory = _make_task(tmp_path)
    escalated = _escalated_state(_pre_escalation_state(repo))
    escalated.human_required_source_status = "completed"

    with pytest.raises(RequirementRevisionApplyError):
        apply_requirement_revision(
            **_apply_kwargs(repo, task_directory, escalated)  # type: ignore[arg-type]
        )


def test_apply_requires_active_pointer(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    task_directory = tmp_path / "legacy-task"
    task_directory.mkdir()
    escalated = _escalated_state(_pre_escalation_state(repo))

    with pytest.raises(RequirementRevisionApplyError):
        apply_requirement_revision(
            **_apply_kwargs(repo, task_directory, escalated)  # type: ignore[arg-type]
        )


def test_apply_rejects_invalid_source_set_without_partial_flip(
    tmp_path: Path,
) -> None:
    repo, task_directory = _make_task(tmp_path)
    escalated = _escalated_state(_pre_escalation_state(repo))
    (repo / "docs" / "not-a-contract.md").write_text(
        "This file is not a Requirement Contract.\n",
        encoding="utf-8",
    )

    with pytest.raises(RequirementRevisionSourceError):
        apply_requirement_revision(
            **_apply_kwargs(  # type: ignore[arg-type]
                repo,
                task_directory,
                escalated,
                requirement_paths=("docs/not-a-contract.md",),
                reference_paths=(),
            )
        )

    active = load_active_requirement_revision(
        task_directory=task_directory
    )
    assert active is not None
    assert active[0].requirement_revision_id == "REQREV-000001"
    assert load_requirement_revision_apply_history(
        task_directory
    ) == ()

    # 同一规范路径不得同时充当两种角色。
    with pytest.raises(RequirementRevisionSourceError):
        apply_requirement_revision(
            **_apply_kwargs(  # type: ignore[arg-type]
                repo,
                task_directory,
                escalated,
                requirement_paths=("docs/requirements.md",),
                reference_paths=("docs/requirements.md",),
            )
        )

    # 只供 reference、无 contract 的源集同样拒绝。
    with pytest.raises(RequirementRevisionSourceError):
        apply_requirement_revision(
            **_apply_kwargs(  # type: ignore[arg-type]
                repo,
                task_directory,
                escalated,
                requirement_paths=(),
                reference_paths=("docs/reference.md",),
            )
        )

    active_after = load_active_requirement_revision(
        task_directory=task_directory
    )
    assert active_after is not None
    assert (
        active_after[0].requirement_revision_id == "REQREV-000001"
    )


# ── 记录语义 ──


def test_apply_record_idempotent_and_conflict(
    tmp_path: Path,
) -> None:
    repo, task_directory = _make_task(tmp_path)
    record = RequirementRevisionApplyRecord(
        task_id="task-apply",
        authorization_request_id=None,
        base_requirement_revision_id="REQREV-000001",
        requirement_revision_id="REQREV-000002",
        requirement_set_fingerprint="sha256:" + "a" * 64,
        requirement_paths=("docs/requirements.md",),
        reference_paths=(),
        applied_at="2026-08-25T04:00:00+00:00",
    )

    first = save_requirement_revision_apply_record(
        record,
        task_directory,
    )
    second = save_requirement_revision_apply_record(
        record,
        task_directory,
    )
    assert first == second

    conflicting = record.model_copy(
        update={"applied_at": "2026-08-25T09:00:00+00:00"}
    )
    with pytest.raises(RequirementRevisionApplyConflictError):
        save_requirement_revision_apply_record(
            conflicting,
            task_directory,
        )


def test_apply_history_lists_records_in_order(
    tmp_path: Path,
) -> None:
    repo, task_directory = _make_task(tmp_path)
    escalated = _escalated_state(_pre_escalation_state(repo))
    _drift_repo(repo)

    first = apply_requirement_revision(
        **_apply_kwargs(repo, task_directory, escalated)  # type: ignore[arg-type]
    )

    # 人在恢复后的任务上再次编辑源文件 → 再次升级 → 再次 apply。
    (repo / "docs" / "requirements.md").write_text(
        _requirement_markdown(
            "REQ-EX-001",
            behavior="Second human edit.",
        ),
        encoding="utf-8",
    )
    re_escalated = _escalated_state(first.state)
    save_autonomous_state(re_escalated, task_directory)

    second = apply_requirement_revision(
        **_apply_kwargs(  # type: ignore[arg-type]
            repo,
            task_directory,
            re_escalated,
            applied_at="2026-08-25T05:00:00+00:00",
        )
    )

    assert first.record.requirement_revision_id == "REQREV-000002"
    assert second.record.requirement_revision_id == "REQREV-000003"
    assert (
        second.record.base_requirement_revision_id
        == "REQREV-000002"
    )

    history = load_requirement_revision_apply_history(task_directory)
    assert [
        item.requirement_revision_id for item in history
    ] == ["REQREV-000002", "REQREV-000003"]


# ── 后果 ──


def test_drift_guard_passes_after_apply(tmp_path: Path) -> None:
    repo, task_directory = _make_task(tmp_path)
    escalated = _escalated_state(_pre_escalation_state(repo))
    _drift_repo(repo)

    result = apply_requirement_revision(
        **_apply_kwargs(repo, task_directory, escalated)  # type: ignore[arg-type]
    )

    # resume 侧守卫：新冻结字节 == 仓库当前字节，放行。
    assert (
        enforce_requirement_source_authority(
            result.state,
            task_directory,
            repository_path=repo,
        )
        is None
    )

    # 冻结产物本身完整可读。
    manifest = load_requirement_revision(
        task_directory=task_directory,
        requirement_revision_id="REQREV-000002",
    )
    assert manifest.fingerprint == result.record.requirement_set_fingerprint
