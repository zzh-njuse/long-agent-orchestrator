"""Human rejection must route through Repair authority, not Auditor protocol.

Regression coverage for the post-audit authority transition:

    automatic audit complete
        ->
    Human Verification
        ->
    human rejected Requirement
        ->
    negative Human Evidence (post-audit, producer=human)
        ->
    Requirement State no longer passes
        ->
    current snapshot cannot complete
        ->
    Repair authority

A Human Verification rejection necessarily creates contradictory Human
Evidence AFTER the automatic Audit Result for the same Audit Cycle was
finalized. The historical automatic Audit Result cannot be required to have
resolved that later Evidence, so it must never surface as
``unresolved_contradictory_evidence`` / ``audit_protocol_failed``.

Contradictory automatic-audit Evidence (any non-human producer) remains
inside the fail-closed Auditor protocol invariant and is covered here as
well, proving the validator was not globally weakened.

Every scenario is built from real durable artifacts (git repository, frozen
Requirement Revision, Project Snapshot, audit plan, Check Results, Evidence,
audit-result.json, HVRQ, response ledger) and exercises the real Verified
Gate / runtime-decision / repair-request machinery.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from long_agent_orchestrator.audit_plan import (
    create_audit_plan,
    load_audit_plan,
    parse_candidate_audit_plan,
)
from long_agent_orchestrator.audit_result import (
    AuditResultValidationError,
    CandidateAuditResult,
    CandidateRequirementAuditResult,
    validate_candidate_audit_result,
)
from long_agent_orchestrator.audit_result_persistence import (
    persist_audit_result_and_apply_requirement_state,
)
from long_agent_orchestrator.audit_runtime import (
    activate_requirement_revision,
    bootstrap_audit_runtime,
)
from long_agent_orchestrator.autonomous_runtime import (
    AutonomousInvocationContext,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
)
from long_agent_orchestrator.check_result import (
    CheckExecution,
    persist_phase_a_check_result,
)
from long_agent_orchestrator.evidence_store import (
    list_evidence,
    persist_evidence,
)
from long_agent_orchestrator.human_verification_request import (
    create_human_verification_request,
    load_human_verification_request,
)
from long_agent_orchestrator.human_verification_response import (
    HumanVerificationResponseDocument,
    HumanVerificationResponseEntry,
    persist_human_verification_response,
)
from long_agent_orchestrator.human_verification_runtime import (
    handle_human_verification_waiting_input,
)
from long_agent_orchestrator.phase_a_planning_service import (
    PhaseAPlanningService,
)
from long_agent_orchestrator.phase_b_audit_context import (
    build_phase_b_audit_context,
)
from long_agent_orchestrator.phase_b_final_verdict_service import (
    PhaseBFinalVerdictService,
)
from long_agent_orchestrator.phase_b_orchestration_service import (
    PhaseBOrchestrationService,
)
from long_agent_orchestrator.repair_request import (
    list_repair_requests,
)
from long_agent_orchestrator.repair_runtime_service import (
    RepairRuntimeRunResult,
    RepairRuntimeService,
)
from long_agent_orchestrator.requirement_revision import (
    create_requirement_revision,
    parse_frozen_requirement_revision,
)
from long_agent_orchestrator.task_audit_completion_runtime import (
    TaskAuditCompletionRuntimeService,
)
from long_agent_orchestrator.task_audit_coordinator import (
    TaskAuditCoordinator,
)
from long_agent_orchestrator.task_audit_runtime_decision import (
    decide_task_audit_runtime,
)
from long_agent_orchestrator.verified_gate import (
    evaluate_verified_gate,
)

_TASK_ID = "task-1"


# ══════════════════════════════════════════════════════════════════
# Durable scenario builders
# ══════════════════════════════════════════════════════════════════


def _git(
    repo: Path,
    *args: str,
) -> None:
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            *args,
        ],
        check=True,
        capture_output=True,
    )


def _requirements_text(
    specs: tuple[
        tuple[
            str,
            str,
        ],
        ...
    ],
) -> str:
    """Render frozen Requirement Contract markdown for (id, mode) pairs."""

    blocks: list[str] = [
        "# Authoritative Requirements"
    ]

    for (
        requirement_id,
        verification,
    ) in specs:
        blocks.append(
            f"### {requirement_id} — Behavior"
            f" {requirement_id[-1]}\n"
            "\n"
            "Required: yes\n"
            f"Verification: {verification}\n"
            "\n"
            "Requirement:\n"
            f"Perform the {requirement_id} behavior.\n"
            "\n"
            "Acceptance:\n"
            "- The observable result is correct.\n"
            "\n"
            "Failure Behavior:\n"
            "- Invalid input fails safely.\n"
            "\n"
            "Verification Constraints:\n"
            "- Inspect the externally observable result.\n"
        )

    return (
        "\n".join(
            blocks
        )
    )


def _make_repository(
    tmp_path: Path,
    specs: tuple[
        tuple[
            str,
            str,
        ],
        ...
    ],
) -> tuple[
    Path,
    Path,
]:
    repo = (
        tmp_path
        / "repo"
    )

    repo.mkdir()

    _git(
        repo,
        "init",
        "-q",
    )

    _git(
        repo,
        "config",
        "user.email",
        "tests@example.com",
    )

    _git(
        repo,
        "config",
        "user.name",
        "Tests",
    )

    source = (
        repo
        / "requirements.md"
    )

    source.write_text(
        _requirements_text(
            specs
        ),
        encoding="utf-8",
    )

    _git(
        repo,
        "add",
        "requirements.md",
    )

    _git(
        repo,
        "commit",
        "-q",
        "-m",
        "requirements",
    )

    task = (
        tmp_path
        / "task"
    )

    task.mkdir()

    return (
        repo,
        task,
    )


def _execution() -> CheckExecution:
    return CheckExecution(
        actual_method=(
            "runtime_interaction"
        ),
        tools=(
            "playwright",
        ),
        started_at=(
            "2026-08-19T09:00:00+00:00"
        ),
        completed_at=(
            "2026-08-19T09:05:00+00:00"
        ),
    )


def _run_automatic_audit(
    *,
    repo: Path,
    task: Path,
    specs: tuple[
        tuple[
            str,
            str,
        ],
        ...
    ],
) -> None:
    """Complete cycle 1's automatic audit over real durable artifacts.

    Every automated (auto/hybrid) Requirement ends ``verified``; every
    manual Requirement ends ``not_required``. The finalized Audit Result is
    persisted and applied to Requirement State exactly like production.
    """

    revision = (
        create_requirement_revision(
            repository_path=(
                repo
            ),
            task_directory=(
                task
            ),
            requirement_paths=[
                repo
                / "requirements.md"
            ],
        )
    )

    activate_requirement_revision(
        task_directory=(
            task
        ),
        requirement_revision_id=(
            revision
            .requirement_revision_id
        ),
    )

    bootstrap = (
        bootstrap_audit_runtime(
            repository_path=(
                repo
            ),
            task_directory=(
                task
            ),
        )
    )

    assert bootstrap is not None

    assert (
        bootstrap
        .audit_context
        .audit_cycle
        == 1
    )

    automated = tuple(
        requirement_id
        for (
            requirement_id,
            verification,
        ) in specs
        if (
            verification
            in {
                "auto",
                "hybrid",
            }
        )
    )

    plan_candidate = (
        parse_candidate_audit_plan(
            {
                "schema_version": 1,
                "requirements": {
                    requirement_id: {
                        "checks": [
                            {
                                "covers": [
                                    "REQ",
                                    "ACC-1",
                                ],
                                "applies_preconditions": [],
                                "verification_constraints": [
                                    "VC-1",
                                ],
                                "role": "normal",
                                "preferred_method": (
                                    "runtime_interaction"
                                ),
                                "intent": (
                                    "Verify the behavior."
                                ),
                            },
                            {
                                "covers": [
                                    "FAIL-1",
                                ],
                                "applies_preconditions": [],
                                "verification_constraints": [
                                    "VC-1",
                                ],
                                "role": "challenge",
                                "preferred_method": (
                                    "runtime_interaction"
                                ),
                                "intent": (
                                    "Challenge invalid input."
                                ),
                            },
                        ]
                    }
                    for requirement_id in automated
                },
            }
        )
    )

    create_audit_plan(
        task_id=(
            _TASK_ID
        ),
        task_directory=(
            task
        ),
        audit_cycle=1,
        candidate=(
            plan_candidate
        ),
    )

    plan = (
        load_audit_plan(
            task_directory=(
                task
            ),
            audit_cycle=1,
            expected_task_id=(
                _TASK_ID
            ),
        )
    )

    evidence_by_requirement: dict[
        str,
        list[str],
    ] = {}

    challenge_by_requirement: dict[
        str,
        list[str],
    ] = {}

    for (
        requirement_id,
        requirement_plan,
    ) in plan.requirements.items():
        evidence_ids: list[str] = []

        challenge_ids: list[str] = []

        for check in (
            requirement_plan
            .checks
        ):
            evidence = (
                persist_evidence(
                    task_directory=(
                        task
                    ),
                    audit_cycle=1,
                    requirement_id=(
                        requirement_id
                    ),
                    requirement_revision_id=(
                        revision
                        .requirement_revision_id
                    ),
                    project_snapshot_id=(
                        bootstrap
                        .project_snapshot
                        .project_snapshot_id
                    ),
                    producer=(
                        "task_auditor"
                    ),
                    evidence_type=(
                        "runtime_interaction"
                    ),
                    result="supports",
                    created_at=(
                        "2026-08-19T09:00:00+00:00"
                    ),
                    summary=(
                        "Observed the audited "
                        "behavior."
                    ),
                )
            )

            evidence_ids.append(
                evidence.evidence_id
            )

            persist_phase_a_check_result(
                task_directory=(
                    task
                ),
                audit_cycle=1,
                expected_task_id=(
                    _TASK_ID
                ),
                check_id=(
                    check.check_id
                ),
                disposition=(
                    "executed"
                ),
                execution=(
                    _execution()
                ),
                outcome="supports",
                evidence_ids=(
                    evidence
                    .evidence_id,
                ),
            )

            if (
                check.role
                == "challenge"
            ):
                challenge_ids.append(
                    check.check_id
                )

        evidence_by_requirement[
            requirement_id
        ] = evidence_ids

        challenge_by_requirement[
            requirement_id
        ] = challenge_ids

    requirements = (
        parse_frozen_requirement_revision(
            task_directory=(
                task
            ),
            requirement_revision_id=(
                revision
                .requirement_revision_id
            ),
        )
    )

    result_requirements: dict[
        str,
        CandidateRequirementAuditResult,
    ] = {}

    for (
        requirement_id,
        requirement,
    ) in requirements.items():
        if (
            requirement
            .verification
            == "manual"
        ):
            result_requirements[
                requirement_id
            ] = (
                CandidateRequirementAuditResult(
                    automated_verdict=(
                        "not_required"
                    ),
                    rationale=(
                        "Manual Requirement; "
                        "no automated verdict."
                    ),
                )
            )

            continue

        evidence_ids = (
            evidence_by_requirement[
                requirement_id
            ]
        )

        check_ids = tuple(
            check.check_id
            for check in (
                plan
                .requirements[
                    requirement_id
                ]
                .checks
            )
        )

        result_requirements[
            requirement_id
        ] = (
            CandidateRequirementAuditResult(
                automated_verdict=(
                    "verified"
                ),
                check_ids=(
                    check_ids
                ),
                evidence_ids=tuple(
                    evidence_ids
                ),
                clause_coverage={
                    "REQ": (
                        evidence_ids[
                            0
                        ],
                    ),
                    "ACC-1": (
                        evidence_ids[
                            0
                        ],
                    ),
                    "FAIL-1": (
                        evidence_ids[
                            -1
                        ],
                    ),
                },
                verification_constraints={
                    "VC-1": {
                        "satisfied": True,
                        "evidence_ids": (
                            evidence_ids[
                                0
                            ],
                        ),
                    }
                },
                challenge_check_ids=tuple(
                    challenge_by_requirement[
                        requirement_id
                    ]
                ),
                rationale=(
                    "Automated evidence "
                    "covers the Requirement."
                ),
            )
        )

    context = (
        build_phase_b_audit_context(
            repository_path=(
                repo
            ),
            task_directory=(
                task
            ),
            audit_cycle=1,
            expected_task_id=(
                _TASK_ID
            ),
        )
    )

    result = (
        validate_candidate_audit_result(
            context=context,
            requirements=(
                requirements
            ),
            candidate=(
                CandidateAuditResult(
                    schema_version=1,
                    requirements=(
                        result_requirements
                    ),
                )
            ),
        )
    )

    persist_audit_result_and_apply_requirement_state(
        task_directory=(
            task
        ),
        audit_cycle=1,
        expected_task_id=(
            _TASK_ID
        ),
        result=result,
    )


def _request_human_verification(
    *,
    repo: Path,
    task: Path,
) -> None:
    """Create the real HVRQ from the real pending Verified Gate."""

    gate = (
        evaluate_verified_gate(
            repository_path=(
                repo
            ),
            task_directory=(
                task
            ),
            audit_cycle=1,
            expected_task_id=(
                _TASK_ID
            ),
        )
    )

    assert (
        gate.status
        == "pending"
    )

    decision = (
        decide_task_audit_runtime(
            gate
        )
    )

    assert (
        decision.action
        == "human_required"
    )

    create_human_verification_request(
        task_directory=(
            task
        ),
        decision=(
            decision
        ),
        now_fn=lambda: (
            "2026-08-19T10:00:00+00:00"
        ),
    )


def _submit(
    *,
    task: Path,
    decisions: dict[
        str,
        tuple[
            str,
            str,
        ],
    ],
) -> None:
    """Persist one incremental Human Verification submission."""

    request = (
        load_human_verification_request(
            task_directory=(
                task
            ),
            audit_cycle=1,
            expected_task_id=(
                _TASK_ID
            ),
        )
    )

    persist_human_verification_response(
        task_directory=(
            task
        ),
        document=(
            HumanVerificationResponseDocument(
                schema_version=1,
                request_id=(
                    request
                    .request_id
                ),
                task_id=(
                    _TASK_ID
                ),
                audit_cycle=1,
                requirement_revision_id=(
                    request
                    .requirement_revision_id
                ),
                project_snapshot_id=(
                    request
                    .project_snapshot_id
                ),
                responses=tuple(
                    HumanVerificationResponseEntry(
                        requirement_id=(
                            requirement_id
                        ),
                        status=(
                            decisions[
                                requirement_id
                            ][
                                0
                            ]
                        ),
                        summary=(
                            decisions[
                                requirement_id
                            ][
                                1
                            ]
                        ),
                    )
                    for requirement_id in sorted(
                        decisions
                    )
                ),
                created_at=(
                    "2026-08-19T10:05:00+00:00"
                ),
            )
        ),
    )


def _apply_waiting(
    task: Path,
) -> None:
    """Apply the submitted response through the real waiting handler."""

    result = (
        handle_human_verification_waiting_input(
            task_directory=(
                task
            ),
            task_id=(
                _TASK_ID
            ),
            audit_cycle=1,
        )
    )

    assert (
        result.action
        == "resolved"
    )


def _rejected_scenario(
    tmp_path: Path,
    *,
    specs: tuple[
        tuple[
            str,
            str,
        ],
        ...
    ],
    decisions: dict[
        str,
        tuple[
            str,
            str,
        ],
    ],
) -> tuple[
    Path,
    Path,
]:
    """Automatic audit -> HVRQ -> human submission -> application."""

    repo, task = (
        _make_repository(
            tmp_path,
            specs,
        )
    )

    _run_automatic_audit(
        repo=repo,
        task=task,
        specs=specs,
    )

    _request_human_verification(
        repo=repo,
        task=task,
    )

    _submit(
        task=task,
        decisions=(
            decisions
        ),
    )

    _apply_waiting(
        task
    )

    return (
        repo,
        task,
    )


def _state(
    repo: Path,
    *,
    max_audit_repair_rounds: int,
) -> AutonomousState:
    return AutonomousState(
        task_id=(
            _TASK_ID
        ),
        repository_path=str(
            repo
        ),
        task_description=(
            "human rejection repair "
            "authority test"
        ),
        base_commit=(
            "deadbeef"
        ),
        status="paused",
        plan_required=True,
        handoff_ready=False,
        last_stage_result=(
            "plan_exhausted"
        ),
        max_audit_repair_rounds=(
            max_audit_repair_rounds
        ),
    )


def _unused_phase_services() -> tuple[
    PhaseAPlanningService,
    PhaseBOrchestrationService,
    PhaseBFinalVerdictService,
]:
    """Phase services that must never be invoked on the resume path.

    The coordinator short-circuits through the Verified Gate once
    audit-result.json exists, so a call on any of these would itself be a
    routing regression.
    """

    def _forbidden(
        *_args: object,
        **_kwargs: object,
    ) -> object:
        raise AssertionError(
            "automatic audit phases must not "
            "re-run after the Audit Result is "
            "finalized"
        )

    return (
        cast(
            PhaseAPlanningService,
            SimpleNamespace(
                run=_forbidden,
            ),
        ),
        cast(
            PhaseBOrchestrationService,
            SimpleNamespace(
                run=_forbidden,
            ),
        ),
        cast(
            PhaseBFinalVerdictService,
            SimpleNamespace(
                run=_forbidden,
            ),
        ),
    )


class _RepairRuntimeSpy:
    """Repair runtime consuming the durable Repair Request like production."""

    def __init__(
        self,
        *,
        task_directory: Path,
    ) -> None:
        self.task_directory = (
            task_directory
        )

        self.calls = 0

    def run(
        self,
        *,
        state: AutonomousState,
        model_max_turns: int,
    ) -> RepairRuntimeRunResult:
        self.calls += 1

        requests = (
            list_repair_requests(
                task_directory=(
                    self
                    .task_directory
                ),
                expected_task_id=(
                    state
                    .task_id
                ),
            )
        )

        assert (
            requests
        ), (
            "repair runtime called "
            "without a durable "
            "repair request"
        )

        return cast(
            RepairRuntimeRunResult,
            SimpleNamespace(
                state=state,
                orchestration=(
                    SimpleNamespace(
                        repair_request=(
                            requests[
                                -1
                            ]
                        ),
                    )
                ),
            ),
        )


def _completion_service(
    *,
    repo: Path,
    task: Path,
) -> TaskAuditCompletionRuntimeService:
    runtime_context = (
        AutonomousInvocationContext(
            task_directory=(
                task
            ),
            repository_path=(
                repo
            ),
            claude_executable=(
                "fake-claude"
            ),
        )
    )

    (
        phase_a,
        phase_b,
        final_verdict,
    ) = _unused_phase_services()

    coordinator = (
        TaskAuditCoordinator(
            runtime=(
                runtime_context
            ),
            phase_a=(
                phase_a
            ),
            phase_b=(
                phase_b
            ),
            final_verdict=(
                final_verdict
            ),
        )
    )

    return (
        TaskAuditCompletionRuntimeService(
            coordinator=(
                coordinator
            ),
            repair_runtime=cast(
                RepairRuntimeService,
                _RepairRuntimeSpy(
                    task_directory=(
                        task
                    ),
                ),
            ),
        )
    )


# ══════════════════════════════════════════════════════════════════
# TEST 1 — post-audit Human Evidence is not an Audit Result defect
# ══════════════════════════════════════════════════════════════════


def test_post_audit_human_evidence_does_not_invalidate_audit_result(
    tmp_path: Path,
) -> None:
    repo, task = (
        _rejected_scenario(
            tmp_path,
            specs=(
                (
                    "REQ-001",
                    "hybrid",
                ),
            ),
            decisions={
                "REQ-001": (
                    "rejected",
                    "Behavior is visibly "
                    "incorrect.",
                ),
            },
        )
    )

    evidence = (
        list_evidence(
            task_directory=(
                task
            ),
            audit_cycle=1,
        )
    )

    human_evidence = tuple(
        item
        for item in evidence
        if (
            item.producer
            == "human"
        )
    )

    # The rejection produced real negative Human Evidence bound to the
    # same audit identity, preserved (never deleted) by the fix.
    assert (
        len(
            human_evidence
        )
        == 1
    )

    assert (
        human_evidence[
            0
        ].result
        == "contradicts"
    )

    # The already-finalized automatic Audit Result revalidates cleanly
    # against the current authoritative context that now contains that
    # post-audit Human Evidence: no unresolved_contradictory_evidence,
    # no AuditResultValidationError.
    gate = (
        evaluate_verified_gate(
            repository_path=(
                repo
            ),
            task_directory=(
                task
            ),
            audit_cycle=1,
            expected_task_id=(
                _TASK_ID
            ),
        )
    )

    assert (
        gate.status
        == "blocked"
    )

    assert (
        gate
        .blocking_requirement_ids
        == (
            "REQ-001",
        )
    )


# ══════════════════════════════════════════════════════════════════
# TEST 2 — rejection mechanically prevents TASK_COMPLETE and routes
# to repair_required
# ══════════════════════════════════════════════════════════════════


def test_human_rejection_prevents_completion_and_routes_repair_required(
    tmp_path: Path,
) -> None:
    repo, task = (
        _rejected_scenario(
            tmp_path,
            specs=(
                (
                    "REQ-001",
                    "hybrid",
                ),
            ),
            decisions={
                "REQ-001": (
                    "rejected",
                    "Behavior is visibly "
                    "incorrect.",
                ),
            },
        )
    )

    gate = (
        evaluate_verified_gate(
            repository_path=(
                repo
            ),
            task_directory=(
                task
            ),
            audit_cycle=1,
            expected_task_id=(
                _TASK_ID
            ),
        )
    )

    assert (
        gate
        .completion_allowed
        is False
    )

    decision = (
        decide_task_audit_runtime(
            gate
        )
    )

    # TASK_COMPLETE is reachable only through action == "complete";
    # the rejection must yield the Repair authority instead.
    assert (
        decision.action
        == "repair_required"
    )

    assert (
        decision
        .completion_allowed
        is False
    )

    assert (
        decision
        .blocking_requirement_ids
        == (
            "REQ-001",
        )
    )


# ══════════════════════════════════════════════════════════════════
# TEST 3 — unresolved sibling HVRQ Requirements do not block Repair
# ══════════════════════════════════════════════════════════════════


def test_rejection_routes_repair_with_unresolved_siblings(
    tmp_path: Path,
) -> None:
    repo, task = (
        _rejected_scenario(
            tmp_path,
            specs=(
                (
                    "REQ-001",
                    "hybrid",
                ),
                (
                    "REQ-002",
                    "hybrid",
                ),
            ),
            decisions={
                # REQ-002 receives no decision at all: it stays
                # pending and must not gate the rejection's routing.
                "REQ-001": (
                    "rejected",
                    "Behavior is visibly "
                    "incorrect.",
                ),
            },
        )
    )

    gate = (
        evaluate_verified_gate(
            repository_path=(
                repo
            ),
            task_directory=(
                task
            ),
            audit_cycle=1,
            expected_task_id=(
                _TASK_ID
            ),
        )
    )

    assert (
        gate.status
        == "blocked"
    )

    assert (
        gate
        .blocking_requirement_ids
        == (
            "REQ-001",
        )
    )

    assert (
        gate
        .pending_requirement_ids
        == (
            "REQ-002",
        )
    )

    decision = (
        decide_task_audit_runtime(
            gate
        )
    )

    assert (
        decision.action
        == "repair_required"
    )

    assert (
        decision
        .blocking_requirement_ids
        == (
            "REQ-001",
        )
    )


# ══════════════════════════════════════════════════════════════════
# TEST 4 — a deferred sibling creates no contradictory Human
# Evidence and does not affect Repair routing
# ══════════════════════════════════════════════════════════════════


def test_deferred_sibling_creates_no_contradiction_and_keeps_repair_routing(
    tmp_path: Path,
) -> None:
    repo, task = (
        _rejected_scenario(
            tmp_path,
            specs=(
                (
                    "REQ-001",
                    "hybrid",
                ),
                (
                    "REQ-002",
                    "manual",
                ),
            ),
            decisions={
                "REQ-001": (
                    "rejected",
                    "Behavior is visibly "
                    "incorrect.",
                ),
                "REQ-002": (
                    "deferred",
                    "Cannot check reliably "
                    "yet.",
                ),
            },
        )
    )

    evidence = (
        list_evidence(
            task_directory=(
                task
            ),
            audit_cycle=1,
        )
    )

    human_evidence = tuple(
        item
        for item in evidence
        if (
            item.producer
            == "human"
        )
    )

    # Only the rejection produced Human Evidence; the deferral
    # produced none (in particular no contradictory Evidence).
    assert (
        len(
            human_evidence
        )
        == 1
    )

    assert (
        human_evidence[
            0
        ].requirement_id
        == "REQ-001"
    )

    gate = (
        evaluate_verified_gate(
            repository_path=(
                repo
            ),
            task_directory=(
                task
            ),
            audit_cycle=1,
            expected_task_id=(
                _TASK_ID
            ),
        )
    )

    assert (
        gate.status
        == "blocked"
    )

    assert (
        gate
        .blocking_requirement_ids
        == (
            "REQ-001",
        )
    )

    assert (
        gate
        .pending_requirement_ids
        == (
            "REQ-002",
        )
    )

    decision = (
        decide_task_audit_runtime(
            gate
        )
    )

    assert (
        decision.action
        == "repair_required"
    )


# ══════════════════════════════════════════════════════════════════
# TEST 5 — with repair budget remaining, the normal Repair
# machinery receives the human-rejected Requirement
# ══════════════════════════════════════════════════════════════════


def test_repair_budget_remaining_receives_human_rejected_requirement(
    tmp_path: Path,
) -> None:
    repo, task = (
        _rejected_scenario(
            tmp_path,
            specs=(
                (
                    "REQ-001",
                    "hybrid",
                ),
            ),
            decisions={
                "REQ-001": (
                    "rejected",
                    "Behavior is visibly "
                    "incorrect.",
                ),
            },
        )
    )

    service = (
        _completion_service(
            repo=repo,
            task=task,
        )
    )

    state = (
        _state(
            repo,
            max_audit_repair_rounds=3,
        )
    )

    result = (
        service.run(
            state=state,
            model_max_turns=5,
            phase_b_max_interactions=2,
        )
    )

    # Routed through Repair authority, not an Auditor protocol
    # failure and not TASK_COMPLETE.
    assert (
        result.mode
        == "repair"
    )

    assert (
        result
        .is_human_required
        is False
    )

    assert (
        result
        .decision
        is not None
    )

    assert (
        result
        .decision
        .action
        == "repair_required"
    )

    assert (
        result
        .repair_request
        is not None
    )

    request = (
        result
        .repair_request
    )

    assert (
        request
        .repair_round
        == 1
    )

    # The durable Repair Request carries the human_rejected blocker
    # bound to the negative Human Evidence through the real
    # create_repair_request validation path.
    requests = (
        list_repair_requests(
            task_directory=(
                task
            ),
            expected_task_id=(
                _TASK_ID
            ),
        )
    )

    assert (
        len(
            requests
        )
        == 1
    )

    blockers = (
        requests[
            0
        ]
        .blocking_requirements
    )

    assert (
        len(
            blockers
        )
        == 1
    )

    assert (
        blockers[
            0
        ].requirement_id
        == "REQ-001"
    )

    assert (
        blockers[
            0
        ].blocker_type
        == "human_rejected"
    )

    assert (
        blockers[
            0
        ].source
        == "human"
    )

    human_evidence = tuple(
        item
        for item in list_evidence(
            task_directory=(
                task
            ),
            audit_cycle=1,
        )
        if (
            item.producer
            == "human"
        )
    )

    assert (
        blockers[
            0
        ].evidence_ids
        == (
            human_evidence[
                0
            ].evidence_id,
        )
    )


# ══════════════════════════════════════════════════════════════════
# TEST 6 — exhausted repair budget yields repair_limit_reached,
# never audit_protocol_failed
# ══════════════════════════════════════════════════════════════════


def test_exhausted_repair_budget_yields_repair_limit_reached_not_audit_protocol_failed(
    tmp_path: Path,
) -> None:
    repo, task = (
        _rejected_scenario(
            tmp_path,
            specs=(
                (
                    "REQ-001",
                    "hybrid",
                ),
            ),
            decisions={
                "REQ-001": (
                    "rejected",
                    "Behavior is visibly "
                    "incorrect.",
                ),
            },
        )
    )

    service = (
        _completion_service(
            repo=repo,
            task=task,
        )
    )

    state = (
        _state(
            repo,
            max_audit_repair_rounds=1,
        )
    )

    # Repair 1 consumes the whole durable budget.
    result_1 = (
        service.run(
            state=state,
            model_max_turns=5,
            phase_b_max_interactions=2,
        )
    )

    assert (
        result_1.mode
        == "repair"
    )

    # The repository did not change (no real repair happened), so the
    # same Audit Cycle resumes and the durable rejection still blocks.
    result_2 = (
        service.run(
            state=state,
            model_max_turns=5,
            phase_b_max_interactions=2,
        )
    )

    assert (
        result_2.mode
        == "human_required"
    )

    assert (
        result_2
        .is_human_required
        is True
    )

    assert (
        result_2
        .decision
        is not None
    )

    assert (
        result_2
        .decision
        .action
        == "repair_required"
    )

    escalated = (
        result_2
        .state
    )

    assert (
        escalated.status
        == "human_required"
    )

    assert (
        escalated
        .human_required_reason
        == "repair_limit_reached"
    )

    assert (
        escalated
        .human_required_reason
        != "audit_protocol_failed"
    )

    reloaded = (
        load_autonomous_state(
            task
        )
    )

    assert (
        reloaded
        is not None
    )

    assert (
        reloaded.status
        == "human_required"
    )

    assert (
        reloaded
        .human_required_reason
        == "repair_limit_reached"
    )

    # No new repair budget was allocated: still exactly one durable
    # Repair Request.
    assert (
        len(
            list_repair_requests(
                task_directory=(
                    task
                ),
                expected_task_id=(
                    _TASK_ID
                ),
            )
        )
        == 1
    )


# ══════════════════════════════════════════════════════════════════
# TEST 7 — a genuine automatic-audit contradiction still fails
# closed
# ══════════════════════════════════════════════════════════════════


def test_automatic_contradictory_evidence_still_fails_closed(
    tmp_path: Path,
) -> None:
    repo, task = (
        _rejected_scenario(
            tmp_path,
            specs=(
                (
                    "REQ-001",
                    "hybrid",
                ),
            ),
            decisions={
                "REQ-001": (
                    "rejected",
                    "Behavior is visibly "
                    "incorrect.",
                ),
            },
        )
    )

    request = (
        load_human_verification_request(
            task_directory=(
                task
            ),
            audit_cycle=1,
            expected_task_id=(
                _TASK_ID
            ),
        )
    )

    # Contradictory Evidence from an AUTOMATIC producer, inside the
    # automatic audit authority window: the finalized Audit Result
    # was responsible for resolving it and did not.
    persist_evidence(
        task_directory=(
            task
        ),
        audit_cycle=1,
        requirement_id=(
            "REQ-001"
        ),
        requirement_revision_id=(
            request
            .requirement_revision_id
        ),
        project_snapshot_id=(
            request
            .project_snapshot_id
        ),
        producer=(
            "task_auditor"
        ),
        evidence_type=(
            "runtime_interaction"
        ),
        result="contradicts",
        created_at=(
            "2026-08-19T12:00:00+00:00"
        ),
        summary=(
            "Automated observation "
            "contradicts the Requirement."
        ),
    )

    # The post-audit Human Evidence is still present in the same
    # cycle; only the automatic contradiction must fail the gate.
    with pytest.raises(
        AuditResultValidationError,
        match=(
            "unresolved_contradictory"
            "_evidence"
        ),
    ):
        evaluate_verified_gate(
            repository_path=(
                repo
            ),
            task_directory=(
                task
            ),
            audit_cycle=1,
            expected_task_id=(
                _TASK_ID
            ),
        )


# ══════════════════════════════════════════════════════════════════
# TEST 8 — Human Evidence remains bound to the exact audit
# identity
# ══════════════════════════════════════════════════════════════════


def test_human_evidence_remains_bound_to_audit_identity(
    tmp_path: Path,
) -> None:
    repo, task = (
        _rejected_scenario(
            tmp_path,
            specs=(
                (
                    "REQ-001",
                    "hybrid",
                ),
            ),
            decisions={
                "REQ-001": (
                    "rejected",
                    "Behavior is visibly "
                    "incorrect.",
                ),
            },
        )
    )

    request = (
        load_human_verification_request(
            task_directory=(
                task
            ),
            audit_cycle=1,
            expected_task_id=(
                _TASK_ID
            ),
        )
    )

    human_evidence = tuple(
        item
        for item in list_evidence(
            task_directory=(
                task
            ),
            audit_cycle=1,
        )
        if (
            item.producer
            == "human"
        )
    )

    assert (
        len(
            human_evidence
        )
        == 1
    )

    item = (
        human_evidence[
            0
        ]
    )

    assert (
        item.requirement_id
        == "REQ-001"
    )

    assert (
        item.requirement_revision_id
        == (
            request
            .requirement_revision_id
        )
    )

    assert (
        item.project_snapshot_id
        == (
            request
            .project_snapshot_id
        )
    )

    assert (
        item.audit_cycle
        == 1
    )

    assert (
        item.type
        == "human_observation"
    )

    assert (
        item
        .details[
            "human_verification_request_id"
        ]
        == (
            request
            .request_id
        )
    )

    assert (
        item
        .details[
            "human_verification_status"
        ]
        == "rejected"
    )
