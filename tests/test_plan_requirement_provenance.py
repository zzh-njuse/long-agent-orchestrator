"""2.5 步骤 D：PLAN requirement_revision_id 溯源盖章（D3 子裁决 ④）。

钉死：

1. 盖章是纯溯源——active.json 缺失（legacy 任务）或不可读时
   一律原样返回，绝不阻断 PLAN revision；
2. 三个 PLAN revision 物化缝都携带当时的 active revision：
   首次引导（apply_plan_progress）、PLAN 修订批准
   （apply_plan_revision_resolution）、Repair PLAN 意图
   （create_repair_plan_application_intent）；
3. PLAN schema 对旧文档向后兼容（字段缺省为 None）。
"""

import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from long_agent_orchestrator.audit_runtime import (
    active_requirement_revision_path,
    stamp_plan_requirement_provenance,
)
from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanDocument,
    AutonomousPlanStage,
    load_autonomous_plan,
    save_autonomous_plan,
)
from long_agent_orchestrator.autonomous_plan_runtime import (
    apply_plan_progress,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.human_input_runtime import (
    HumanResolution,
)
from long_agent_orchestrator.plan_revision import (
    PlanRevisionRequest,
    save_plan_revision_request,
)
from long_agent_orchestrator.plan_revision_audit import (
    load_plan_revision_audit,
)
from long_agent_orchestrator.plan_revision_resolution import (
    apply_plan_revision_resolution,
)
from long_agent_orchestrator.repair_plan_application import (
    create_repair_plan_application_intent,
    repair_plan_proposal_digest,
)
from long_agent_orchestrator.repair_plan_proposal import (
    RepairPlanProposal,
)
from long_agent_orchestrator.repair_request import (
    RepairRequestBlocker,
    RepairRequestDocument,
    repair_request_path,
)
from long_agent_orchestrator.requirement_bootstrap import (
    bootstrap_authoritative_requirement_revision,
)
from long_agent_orchestrator.stage_result import (
    StageResultDocument,
    VerificationResult,
)
from long_agent_orchestrator.stage_runner import (
    STAGE_COMPLETE_RESULT,
)
from long_agent_orchestrator.verification import (
    VerificationCommandResult,
    VerificationRunResult,
    save_verification_result,
)


def _requirement_markdown() -> str:
    return """\
### REQ-EX-001 — Example

Required: yes
Verification: auto

Requirement:
Perform the behavior.

Acceptance:
- The behavior is observable.

Verification Constraints:
- Exercise the real runtime path.
"""


def _git_repository(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "docs").mkdir(parents=True)
    (repo / "docs" / "requirements.md").write_text(
        _requirement_markdown(),
        encoding="utf-8",
    )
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
    return repo


def _vnext_task_directory(
    tmp_path: Path,
    repo: Path,
) -> Path:
    """合法创建并激活 REQREV-000001（active.json 存在）。"""

    task_directory = tmp_path / "task"
    task_directory.mkdir()
    bootstrap_authoritative_requirement_revision(
        repository_path=repo,
        task_directory=task_directory,
        requirement_paths=[Path("docs/requirements.md")],
    )
    return task_directory


def _plain_plan() -> AutonomousPlanDocument:
    return AutonomousPlanDocument(
        task_id="task-1",
        objective="Complete the task.",
        revision=1,
        stages=[
            AutonomousPlanStage(
                stage_id="stage-001",
                title="Implementation",
                objective="Implement the behavior.",
                acceptance_criteria=["The behavior works."],
                verification_commands=["pytest -q"],
            )
        ],
    )


# ── 盖章助手：纯溯源，绝不阻断 ────────────────────────────


def test_stamp_uses_active_pointer(tmp_path: Path) -> None:
    repo = _git_repository(tmp_path)
    task_directory = _vnext_task_directory(tmp_path, repo)

    stamped = stamp_plan_requirement_provenance(
        _plain_plan(),
        task_directory=task_directory,
    )

    assert stamped.requirement_revision_id == "REQREV-000001"


def test_stamp_legacy_task_is_unchanged(tmp_path: Path) -> None:
    plan = _plain_plan()
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    stamped = stamp_plan_requirement_provenance(
        plan,
        task_directory=task_directory,
    )

    assert stamped.requirement_revision_id is None
    assert stamped == plan


def test_stamp_corrupt_pointer_never_gates(tmp_path: Path) -> None:
    plan = _plain_plan()
    task_directory = tmp_path / "task"
    pointer_path = active_requirement_revision_path(task_directory)
    pointer_path.parent.mkdir(parents=True)
    pointer_path.write_text(
        "{not valid json",
        encoding="utf-8",
    )

    stamped = stamp_plan_requirement_provenance(
        plan,
        task_directory=task_directory,
    )

    assert stamped == plan


def test_stamp_invalid_pointer_schema_never_gates(
    tmp_path: Path,
) -> None:
    plan = _plain_plan()
    task_directory = tmp_path / "task"
    pointer_path = active_requirement_revision_path(task_directory)
    pointer_path.parent.mkdir(parents=True)
    pointer_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "requirement_revision_id": "NOT-A-REVISION",
                "activated_at": "2026-08-25T00:00:00+00:00",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    stamped = stamp_plan_requirement_provenance(
        plan,
        task_directory=task_directory,
    )

    assert stamped == plan


def test_stamp_refreshes_stale_provenance(tmp_path: Path) -> None:
    repo = _git_repository(tmp_path)
    task_directory = _vnext_task_directory(tmp_path, repo)
    stale = _plain_plan().model_copy(
        update={"requirement_revision_id": "REQREV-000009"}
    )

    stamped = stamp_plan_requirement_provenance(
        stale,
        task_directory=task_directory,
    )

    assert stamped.requirement_revision_id == "REQREV-000001"


# ── PLAN schema 向后兼容 ─────────────────────────────────


def test_plan_schema_is_backward_compatible() -> None:
    legacy_payload = {
        "schema_version": 1,
        "task_id": "task-1",
        "objective": "Legacy PLAN.",
        "revision": 1,
        "stages": [
            {
                "stage_id": "stage-001",
                "title": "Implementation",
                "objective": "Implement.",
                "acceptance_criteria": ["Works."],
                "verification_commands": ["pytest -q"],
            }
        ],
    }

    plan = AutonomousPlanDocument.model_validate(legacy_payload)
    assert plan.requirement_revision_id is None

    stamped = plan.model_copy(
        update={"requirement_revision_id": "REQREV-000001"}
    )
    dumped = stamped.model_dump(mode="json")
    assert dumped["requirement_revision_id"] == "REQREV-000001"


# ── 物化缝一：首次引导 PLAN ──────────────────────────────


def _write_verification(
    task_directory: Path,
    *,
    passed: bool = True,
) -> None:
    save_verification_result(
        task_directory,
        VerificationRunResult(
            schema_version=1,
            stage_id="stage-001",
            repository_path="/tmp/repository",
            started_at="2026-08-25T00:00:00+00:00",
            completed_at="2026-08-25T00:01:00+00:00",
            status="passed" if passed else "failed",
            passed=passed,
            commands=(
                VerificationCommandResult(
                    command="pytest -q",
                    executed_command="pytest -q",
                    status="passed" if passed else "failed",
                    exit_code=0 if passed else 1,
                    stdout="",
                    stderr="",
                    duration_seconds=1.0,
                ),
            ),
            error=None,
        ),
    )


def _bootstrap_progress(
    repo: Path,
    task_directory: Path,
) -> None:
    save_autonomous_plan(repo, _plain_plan())
    _write_verification(task_directory)

    state = AutonomousState(
        task_id="task-1",
        repository_path=str(repo),
        task_description="Provenance fixture.",
        base_commit="abc123",
        plan_required=True,
        current_plan_stage_id="stage-001",
    )
    document = StageResultDocument(
        schema_version=1,
        stage_number=1,
        outcome="stage_complete",
        summary="Stage completed.",
        verification=VerificationResult(
            passed=True,
            commands=["pytest -q"],
        ),
        human_request=None,
    )

    apply_plan_progress(
        state=state,
        repository_path=repo,
        task_directory=task_directory,
        stage_result=STAGE_COMPLETE_RESULT,
        stage_document=document,
    )


def test_bootstrap_plan_carries_stamp(tmp_path: Path) -> None:
    repo = _git_repository(tmp_path)
    task_directory = _vnext_task_directory(tmp_path, repo)

    _bootstrap_progress(repo, task_directory)

    plan = load_autonomous_plan(repo)
    assert plan.requirement_revision_id == "REQREV-000001"


def test_bootstrap_plan_legacy_carries_no_stamp(
    tmp_path: Path,
) -> None:
    repo = _git_repository(tmp_path)
    task_directory = tmp_path / "task"
    task_directory.mkdir()

    _bootstrap_progress(repo, task_directory)

    plan = load_autonomous_plan(repo)
    assert plan.requirement_revision_id is None


# ── 物化缝二：PLAN 修订批准 ──────────────────────────────


def _revision_request(
    current: AutonomousPlanDocument,
) -> PlanRevisionRequest:
    proposed = current.model_copy(deep=True)
    proposed.revision = 2
    proposed.objective = "Complete the revised task."

    return PlanRevisionRequest(
        request_id="revision-001",
        task_id="task-1",
        base_revision=1,
        requested_by_stage_id="stage-001",
        created_at=datetime(2026, 8, 25, tzinfo=UTC),
        summary="Revise the PLAN objective.",
        rationale="The objective no longer matches the work.",
        change_types=["objective"],
        proposed_plan=proposed,
    )


def _approval_resolution() -> HumanResolution:
    return HumanResolution(
        schema_version=1,
        task_id="task-1",
        request_id="revision-001",
        question="Approve PLAN revision?",
        recommendation="Review the proposed PLAN.",
        fallback="No automatic fallback.",
        resolution="approve",
        source="human",
        resolved_at="2026-08-25T09:00:00+00:00",
        input_type="plan_revision",
    )


def test_approved_plan_revision_carries_stamp(
    tmp_path: Path,
) -> None:
    repo = _git_repository(tmp_path)
    task_directory = _vnext_task_directory(tmp_path, repo)
    current = _plain_plan()
    save_autonomous_plan(repo, current)
    save_plan_revision_request(repo, _revision_request(current))

    state = AutonomousState(
        task_id="task-1",
        repository_path=str(repo),
        task_description="Provenance fixture.",
        base_commit="abc123",
        status="paused",
        handoff_ready=True,
        stage_count=1,
        plan_required=True,
        plan_revision=1,
    )

    result = apply_plan_revision_resolution(
        state=state,
        task_directory=task_directory,
        repository_path=repo,
        resolution=_approval_resolution(),
    )

    assert result.action == "applied"

    applied = load_autonomous_plan(repo)
    assert applied.revision == 2
    assert applied.requirement_revision_id == "REQREV-000001"

    audit = load_plan_revision_audit(task_directory, "revision-001")
    assert audit is not None
    assert audit.resulting_plan == applied


def test_approved_plan_revision_legacy_no_stamp(
    tmp_path: Path,
) -> None:
    repo = _git_repository(tmp_path)
    task_directory = tmp_path / "task"
    task_directory.mkdir()
    current = _plain_plan()
    save_autonomous_plan(repo, current)
    save_plan_revision_request(repo, _revision_request(current))

    state = AutonomousState(
        task_id="task-1",
        repository_path=str(repo),
        task_description="Provenance fixture.",
        base_commit="abc123",
        status="paused",
        handoff_ready=True,
        stage_count=1,
        plan_required=True,
        plan_revision=1,
    )

    result = apply_plan_revision_resolution(
        state=state,
        task_directory=task_directory,
        repository_path=repo,
        resolution=_approval_resolution(),
    )

    assert result.action == "applied"
    assert load_autonomous_plan(repo).requirement_revision_id is None


# ── 物化缝三：Repair PLAN 应用意图 ──────────────────────


def _completed_plan() -> AutonomousPlanDocument:
    """Repair 意图只允许延伸已全部完成的 PLAN。"""

    return _plain_plan().model_copy(
        update={
            "stages": [
                _plain_plan().stages[0].model_copy(
                    update={
                        "status": "completed",
                        "attempts": 1,
                        "completed_stage_number": 1,
                        "last_summary": "Stage completed.",
                    }
                )
            ]
        }
    )


def _repair_request() -> RepairRequestDocument:
    return RepairRequestDocument(
        repair_request_id="RRQ-000001",
        task_id="task-1",
        repair_round=1,
        requirement_revision_id="REQREV-000001",
        source_project_snapshot_id="SNAP-000001",
        source_audit_cycle=1,
        source_audit_result="audit/cycle-001/audit-result.json",
        blocking_requirements=(
            RepairRequestBlocker(
                requirement_id="REQ-EX-001",
                blocker_type="confirmed_gap",
                source="task_auditor",
                check_ids=("CHK-000001",),
                evidence_ids=("EVID-000001",),
            ),
        ),
    )


def _repair_proposal(
    current: AutonomousPlanDocument,
) -> RepairPlanProposal:
    return RepairPlanProposal(
        repair_request_id="RRQ-000001",
        task_id="task-1",
        base_plan_revision=current.revision,
        proposed_plan=AutonomousPlanDocument(
            task_id="task-1",
            objective=current.objective,
            revision=current.revision + 1,
            stages=[
                *[
                    stage.model_copy(deep=True)
                    for stage in current.stages
                ],
                AutonomousPlanStage(
                    stage_id="stage-002",
                    title="Repair requirement",
                    objective="Repair the blocking requirement.",
                    dependencies=["stage-001"],
                    acceptance_criteria=[
                        "The blocking behavior is repaired.",
                    ],
                    verification_commands=["pytest -q"],
                    repair_for=["REQ-EX-001"],
                ),
            ],
        ),
    )


def test_repair_intent_carries_stamp(tmp_path: Path) -> None:
    repo = _git_repository(tmp_path)
    task_directory = _vnext_task_directory(tmp_path, repo)
    current = _completed_plan()
    save_autonomous_plan(repo, current)

    request = _repair_request()
    request_path = repair_request_path(
        task_directory,
        repair_request_id=request.repair_request_id,
    )
    request_path.parent.mkdir(parents=True, exist_ok=True)
    request_path.write_text(
        json.dumps(request.model_dump(mode="json")) + "\n",
        encoding="utf-8",
    )

    intent = create_repair_plan_application_intent(
        repository_path=repo,
        task_directory=task_directory,
        proposal=_repair_proposal(current),
        created_at="2026-08-25T12:00:00+00:00",
    )

    assert (
        intent.proposal.proposed_plan.requirement_revision_id
        == "REQREV-000001"
    )
    assert (
        intent.resulting_plan.requirement_revision_id
        == "REQREV-000001"
    )
    # 盖章后的 proposal 与 digest 保持一致，无二次漂移。
    assert intent.proposal_digest == repair_plan_proposal_digest(
        intent.proposal
    )


def test_repair_intent_legacy_no_stamp(tmp_path: Path) -> None:
    repo = _git_repository(tmp_path)
    task_directory = tmp_path / "task"
    task_directory.mkdir()
    current = _completed_plan()
    save_autonomous_plan(repo, current)

    request = _repair_request()
    request_path = repair_request_path(
        task_directory,
        repair_request_id=request.repair_request_id,
    )
    request_path.parent.mkdir(parents=True, exist_ok=True)
    request_path.write_text(
        json.dumps(request.model_dump(mode="json")) + "\n",
        encoding="utf-8",
    )

    intent = create_repair_plan_application_intent(
        repository_path=repo,
        task_directory=task_directory,
        proposal=_repair_proposal(current),
        created_at="2026-08-25T12:00:00+00:00",
    )

    assert intent.resulting_plan.requirement_revision_id is None
