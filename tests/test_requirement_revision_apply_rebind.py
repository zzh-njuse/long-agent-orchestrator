"""2.5 步骤 C：惰性 rebind 端到端证明（D3 子裁决 ③）。

证明 apply 之后的下一次 completion 接缝自动点火休眠分支：

1. apply 翻转 active.json（REQREV-000001 → REQREV-000002）；
2. ``resolve_vnext_audit_cycle`` 发现最新 cycle 的不可变
   audit-context 与新指针不同 → 引导新 audit cycle；
3. Requirement State 由新冻结集整体重建（全部回到 pending、
   绑定新三元身份）；
4. 旧证据留在旧 cycle 目录（§30.1/§30.2 历史降级）；
5. apply 不机械改动 PLAN（保留 + 审计复核，不回退、不强制修订）。
"""

import subprocess
from pathlib import Path

from long_agent_orchestrator.audit_cycle_resolution import (
    resolve_vnext_audit_cycle,
)
from long_agent_orchestrator.audit_runtime import (
    bootstrap_audit_runtime,
    load_audit_context,
)
from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanStage,
    autonomous_plan_path,
    save_autonomous_plan,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.evidence_store import (
    persist_evidence,
)
from long_agent_orchestrator.human_required_escalation import (
    enter_human_required,
)
from long_agent_orchestrator.requirement_bootstrap import (
    bootstrap_authoritative_requirement_revision,
)
from long_agent_orchestrator.requirement_revision_apply import (
    apply_requirement_revision,
)
from long_agent_orchestrator.requirement_state import (
    load_requirement_state,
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


def _make_vnext_task(tmp_path: Path) -> tuple[Path, Path]:
    repo = tmp_path / "repo"
    (repo / "docs").mkdir(parents=True)
    (repo / "docs" / "requirements.md").write_text(
        _requirement_markdown("REQ-EX-001"),
        encoding="utf-8",
    )
    # Project Snapshot 经 git 捕获仓库指纹，fixture 必须是 work tree。
    subprocess.run(
        ["git", "init", "-q"],
        cwd=repo,
        check=True,
    )
    subprocess.run(
        ["git", "add", "-A"],
        cwd=repo,
        check=True,
    )
    subprocess.run(
        [
            "git",
            "-c",
            "user.email=fixture@example.invalid",
            "-c",
            "user.name=fixture",
            "commit",
            "-q",
            "-m",
            "fixture",
        ],
        cwd=repo,
        check=True,
    )
    task_directory = tmp_path / "task"
    task_directory.mkdir()
    bootstrap_authoritative_requirement_revision(
        repository_path=repo,
        task_directory=task_directory,
        requirement_paths=[Path("docs/requirements.md")],
    )
    return repo, task_directory


def test_apply_triggers_lazy_audit_cycle_rebind(
    tmp_path: Path,
) -> None:
    repo, task_directory = _make_vnext_task(tmp_path)

    # 初次审计引导：cycle-001 绑定 REQREV-000001。
    first_bootstrap = bootstrap_audit_runtime(
        repository_path=repo,
        task_directory=task_directory,
    )
    assert first_bootstrap is not None
    assert first_bootstrap.audit_context.audit_cycle == 1
    assert (
        first_bootstrap.audit_context.requirement_revision_id
        == "REQREV-000001"
    )
    first_snapshot_id = (
        first_bootstrap.project_snapshot.project_snapshot_id
    )

    # cycle-001 留下一条证据（稍后必须原封不动留在旧 cycle）。
    evidence = persist_evidence(
        task_directory=task_directory,
        audit_cycle=1,
        requirement_id="REQ-EX-001",
        requirement_revision_id="REQREV-000001",
        project_snapshot_id=first_snapshot_id,
        producer="task_auditor",
        evidence_type="test_execution",
        result="supports",
        created_at="2026-08-25T01:00:00+00:00",
        summary="cycle-001 audit evidence",
    )

    # PLAN 在仓库内存在；apply 必须逐字节不动它。
    plan = AutonomousPlanDocument(
        task_id="task-rebind",
        objective="Rebind fixture",
        stages=[
            AutonomousPlanStage(
                stage_id="stage-001",
                title="Implement",
                objective="Implement the behavior.",
                acceptance_criteria=["Observable."],
                verification_commands=["true"],
            )
        ],
    )
    save_autonomous_plan(repo, plan)
    plan_bytes = autonomous_plan_path(repo).read_bytes()

    # 人编辑源文件 → 漂移升级 → 显式 apply 新完整源集。
    (repo / "docs" / "requirements.md").write_text(
        _requirement_markdown(
            "REQ-EX-001",
            behavior="Human-edited behavior.",
        ),
        encoding="utf-8",
    )
    state = AutonomousState(
        task_id="task-rebind",
        repository_path=str(repo),
        task_description="rebind fixture",
        base_commit="base-commit-1",
        created_at="2026-08-25T00:00:00+00:00",
        status="paused",
        last_stage_result="plan_exhausted",
        handoff_ready=True,
    )
    escalated = enter_human_required(
        state,
        reason="requirement_revision_required",
        detail="requirement source drift",
    )
    apply_requirement_revision(
        state=escalated,
        repository_path=repo,
        task_directory=task_directory,
        requirement_paths=("docs/requirements.md",),
        applied_at="2026-08-25T02:00:00+00:00",
    )

    # ③：apply 不机械改动 PLAN，也不碰旧 cycle 的不可变工件。
    assert autonomous_plan_path(repo).read_bytes() == plan_bytes
    first_context = load_audit_context(
        task_directory=task_directory,
        audit_cycle=1,
    )
    assert (
        first_context.requirement_revision_id == "REQREV-000001"
    )

    # 下一次 completion 接缝：休眠分支自动点火。
    resolution = resolve_vnext_audit_cycle(
        repository_path=repo,
        task_directory=task_directory,
    )

    assert resolution.mode == "bootstrapped"
    assert resolution.audit_cycle == 2
    assert resolution.requirement_revision_id == "REQREV-000002"
    assert resolution.bootstrap is not None

    # Requirement State 由新冻结集整体重建：新三元身份 + 全 pending。
    new_state = resolution.bootstrap.requirement_state
    assert new_state.requirement_revision_id == "REQREV-000002"
    assert new_state.audit_cycle == 2
    assert new_state.project_snapshot_id == (
        resolution.project_snapshot_id
    )
    assert new_state.project_snapshot_id != first_snapshot_id
    assert set(new_state.requirements) == {"REQ-EX-001"}
    entry = new_state.requirements["REQ-EX-001"]
    assert entry.automated_status == "pending"

    # 磁盘上的唯一可变 Requirement State 已被重建结果覆盖。
    assert (
        load_requirement_state(task_directory=task_directory)
        == new_state
    )

    # §30.1/§30.2：旧证据留在旧 cycle 目录，新 cycle 不继承。
    old_evidence_path = (
        task_directory
        / "audit"
        / "cycle-001"
        / "evidence"
        / f"{evidence.evidence_id}.json"
    )
    assert old_evidence_path.is_file()
    new_evidence_dir = (
        task_directory / "audit" / "cycle-002" / "evidence"
    )
    assert not new_evidence_dir.exists() or not any(
        new_evidence_dir.iterdir()
    )
