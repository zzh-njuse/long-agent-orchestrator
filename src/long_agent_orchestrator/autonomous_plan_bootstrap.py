"""Planning-only bootstrap for persistent autonomous PLAN tasks.

Authority boundary (Part A lifecycle):

    autonomous-start --persistent-plan
        -> ONE dedicated planning-only model invocation (read-only tools)
        -> structured BootstrapPlanCandidate
        -> Controller validates, normalizes and persists PLAN.json
        -> durable waiting-for-human ``initial_plan_approval`` state

The planning invocation is NOT a Development session: it never edits
implementation files, never executes stage-001, and its structured
output is the only artifact the Controller accepts. Approval binds the
exact PLAN revision plus its content fingerprint and never invokes
Development; a later explicit resume starts stage-001.

Revision feedback (human "revise") re-enters the SAME planning-only
gate with the previous PLAN and the feedback, producing revision N+1.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from long_agent_orchestrator.autonomous_invocation import (
    AutonomousInvocationRunResult,
    AutonomousInvocationService,
)
from long_agent_orchestrator.autonomous_plan import (
    MAX_PLAN_STAGES,
    AutonomousPlanDocument,
    AutonomousPlanStage,
    PlanExecutionPolicy,
    normalize_bootstrap_plan,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.worktree_snapshot import (
    WorktreeSnapshot,
    WorktreeSnapshotError,
    capture_worktree_snapshot,
)

# Controller-owned fuse for the planning-only bootstrap invocation.
# This is the PLANNING budget: it is separate from (and never replaced
# by) the model-proposed, human-approved Development max-turn policy
# stored in PLAN.execution_policy, and separate from Finalizer /
# Completion Audit budgets.
PLAN_BOOTSTRAP_MAX_TURNS = 40

_READ_ONLY_PLANNING_TOOLS = (
    "Read",
    "Glob",
    "Grep",
)

PLAN_BOOTSTRAP_CALL_KIND = "plan_bootstrap"


class BootstrapPlanningError(RuntimeError):
    """Base error for planning-only bootstrap."""


class BootstrapPlanningContextError(BootstrapPlanningError):
    """Persisted context cannot safely enter bootstrap planning."""


class BootstrapPlanningInvocationError(BootstrapPlanningError):
    """The read-only planning model invocation failed."""


class BootstrapPlanningProtocolError(BootstrapPlanningError):
    """The planner returned no valid structured PLAN candidate."""


class BootstrapPlanStageCandidate(BaseModel):
    """One model-authored stage of the initial decomposition.

    Semantic decomposition fields only. Runtime fields (status,
    attempts, max_attempts, completed_stage_number, last_summary) and
    repair coverage are Controller-owned and cannot be authored here.
    """

    model_config = ConfigDict(extra="forbid")

    stage_id: str = Field(pattern=r"^stage-[0-9]{3}$")
    title: str = Field(min_length=1)
    objective: str = Field(min_length=1)
    dependencies: list[str] = Field(default_factory=list)
    acceptance_criteria: list[str] = Field(min_length=1)
    verification_commands: list[str] = Field(min_length=1)


class BootstrapExecutionPolicyCandidate(BaseModel):
    """Model-proposed Development max-turn fuse for the whole PLAN.

    Exactly one positive integer plus a non-blank rationale. The value
    is frozen by human approval together with the PLAN revision and
    then governs every normal Development invocation and same-stage
    retry of this PLAN.
    """

    model_config = ConfigDict(extra="forbid")

    development_max_turns: int = Field(ge=1)
    rationale: str = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_candidate(
        self,
    ) -> BootstrapExecutionPolicyCandidate:
        if not self.rationale.strip():
            raise ValueError(
                "execution_policy rationale must not be blank"
            )
        return self


class BootstrapPlanCandidate(BaseModel):
    """Structured PLAN candidate returned by the planning invocation."""

    model_config = ConfigDict(extra="forbid")

    objective: str = Field(min_length=1)
    execution_policy: BootstrapExecutionPolicyCandidate
    stages: list[BootstrapPlanStageCandidate] = Field(
        min_length=1,
        max_length=MAX_PLAN_STAGES,
    )


def bootstrap_plan_candidate_json_schema() -> dict[str, object]:
    """Return the provider-facing schema for the bootstrap candidate."""

    return BootstrapPlanCandidate.model_json_schema()


def build_bootstrap_plan_document(
    *,
    candidate: BootstrapPlanCandidate,
    task_id: str,
    revision: int = 1,
) -> AutonomousPlanDocument:
    """Materialize a validated candidate into a normalized PLAN document.

    The Controller owns every runtime field: ``normalize_bootstrap_plan``
    discards any model-authored runtime state and re-validates the
    contiguous-ID / dependency invariants.
    """

    stages = [
        AutonomousPlanStage(
            stage_id=stage.stage_id,
            title=stage.title,
            objective=stage.objective,
            dependencies=list(stage.dependencies),
            acceptance_criteria=list(
                stage.acceptance_criteria
            ),
            verification_commands=list(
                stage.verification_commands
            ),
        )
        for stage in candidate.stages
    ]

    document = AutonomousPlanDocument(
        task_id=task_id,
        objective=candidate.objective,
        revision=revision,
        execution_policy=PlanExecutionPolicy(
            development_max_turns=(
                candidate.execution_policy.development_max_turns
            ),
            rationale=(
                candidate.execution_policy.rationale
            ),
        ),
        stages=stages,
    )

    return normalize_bootstrap_plan(document)


def _git_snapshot(repository_path: Path) -> WorktreeSnapshot:
    """Capture a content-sensitive repository snapshot mechanically."""

    try:
        return capture_worktree_snapshot(repository_path)
    except WorktreeSnapshotError as exc:
        raise BootstrapPlanningContextError(str(exc)) from exc


def _assert_no_planning_side_effects(
    *,
    repository_path: Path,
    before: WorktreeSnapshot,
) -> None:
    """Fail closed when the planning invocation mutated the repository.

    The planning call runs with a read-only tool allowlist; any HEAD or
    working-tree difference afterwards is a protocol violation and must
    never be followed by Development.
    """

    after = _git_snapshot(repository_path)
    if after != before:
        raise BootstrapPlanningProtocolError(
            "planning-only bootstrap invocation modified repository "
            "state; refusing to continue (read-only planning policy "
            "violated)"
        )


def build_bootstrap_planning_prompt(
    *,
    state: AutonomousState,
    revision_feedback: str | None = None,
    current_plan: AutonomousPlanDocument | None = None,
) -> str:
    """Build the planning-only bootstrap prompt.

    The prompt never instructs the model to write PLAN.json or to
    execute any stage: the structured output is the only produced
    artifact, and the Controller persists it after validation.
    """

    backend_identity = (
        f"Execution backend: {state.backend_id}\n"
    )
    if state.latest_request_model:
        backend_identity += (
            f"Last observed model identifier: "
            f"{state.latest_request_model}\n"
        )

    revision_context = ""
    if revision_feedback is not None and current_plan is not None:
        revision_context = (
            "\n## Revision request\n"
            "The previous PLAN proposal was NOT approved. The human "
            "reviewer requires revision. Produce a new complete PLAN "
            "candidate (revision "
            f"{current_plan.revision + 1}) that addresses this feedback "
            "while keeping the task objective unchanged:\n"
            f"{revision_feedback.strip()}\n"
            "\n"
            "## Previous PLAN proposal\n"
            f"{current_plan.model_dump_json(indent=2)}\n"
        )

    return (
        "You are a read-only planning agent producing the initial "
        "persistent execution PLAN for an autonomous long-running task.\n"
        "\n"
        "You are NOT a Development agent. Do not modify files, do not run "
        "commands, do not execute tests, and do not start implementing "
        "any stage. Your only output is the structured PLAN candidate "
        "requested by the supplied JSON schema. The Controller validates "
        "and persists it; a human reviewer must approve it before any "
        "Development begins.\n"
        "\n"
        "Read docs/agent/TASK.md and relevant repository files to ground "
        "the decomposition. Use only the available read-only inspection "
        "tools.\n"
        "\n"
        "## Task\n"
        f"Task ID: {state.task_id}\n"
        f"Description: {state.task_description}\n"
        "\n"
        f"{backend_identity}"
        "\n"
        "## Required structured candidate\n"
        "- objective: the non-empty overall objective.\n"
        "- execution_policy: exactly one development_max_turns value "
        "(positive integer) plus a non-blank rationale. A turn means one "
        "backend-accounted agentic iteration. It is not one tool call, "
        "shell command, minute, message, or fixed token quantity; its "
        "cost varies by model and Harness. The value is a runaway fuse, "
        "not a target or expected-use quota. It becomes the frozen "
        "Development fuse for every normal Development invocation and "
        "same-stage retry of this PLAN. Each stage has at most three "
        "Development attempts, so do not rely on unlimited retries. First "
        "decompose the task into bounded stages, then recommend one "
        "unified fuse wide enough for the largest normally sized stage. "
        "Do not inflate the fuse to conceal a stage that should be split. "
        "You do not know the executing backend's exact context-window "
        "size or empirical turn distribution: do not fabricate those "
        "facts or justify the value with invented limits.\n"
        "- stages: the ordered technical decomposition. Choose as many "
        "stages as the task structure requires; there is no sizing quota. "
        "The only capacity bound is the technical three-digit stage ID "
        "namespace (stage-001 .. stage-999).\n"
        "\n"
        "## Stage rules\n"
        "1. Use contiguous ordered IDs stage-001, stage-002, ...\n"
        "2. Dependencies may reference only earlier stages.\n"
        "3. Each stage must be bounded, independently implementable, and "
        "verifiable.\n"
        "4. Include integration and final verification work in the plan.\n"
        "5. Do not add runtime fields such as status or attempts; the "
        "Controller owns them.\n"
        "6. Every verification command must be an actual command the "
        "Controller can run later; do not claim results.\n"
        "\n"
        "## Stage sizing guidance\n"
        "- Assume execution may use a mid-capability coding model. Prefer "
        "more small, focused stages over fewer broad stages.\n"
        "- A stage should normally cover one coherent subsystem or one "
        "tightly coupled behavior that can be implemented, verified, and "
        "documented in one development session.\n"
        "- Split work when separate parts can be implemented and tested "
        "independently.\n"
        "- Avoid mixing research, architecture changes, domain logic, "
        "data work, and UI implementation in one stage unless they are "
        "inseparable.\n"
        "- Several acceptance criteria may remain together when they "
        "describe one coherent behavior; do not split mechanically by "
        "criterion count.\n"
        "\n"
        "Before returning the candidate, review every stage and split any "
        "stage that contains multiple independently testable subsystems "
        "or unnecessarily mixes different kinds of work.\n"
        f"{revision_context}"
        "\n"
        "Return only the structured candidate requested by the supplied "
        "JSON schema.\n"
    )


@dataclass(frozen=True)
class BootstrapPlanningRunResult:
    """Successful planning-only bootstrap proposal."""

    state: AutonomousState
    candidate: BootstrapPlanCandidate
    plan: AutonomousPlanDocument
    invocation: AutonomousInvocationRunResult


@dataclass(frozen=True)
class BootstrapPlanningService:
    """Produce one fresh read-only bootstrap PLAN proposal.

    The service validates, normalizes and RETURNS the plan document;
    persistence, provenance stamping, verification-definition admission
    and the human approval gate remain owned by the CLI / approval
    layers.
    """

    invocation: AutonomousInvocationService

    def run(
        self,
        *,
        state: AutonomousState,
        revision_feedback: str | None = None,
        current_plan: AutonomousPlanDocument | None = None,
    ) -> BootstrapPlanningRunResult:
        """Run the planning-only invocation and build the PLAN candidate."""

        if (revision_feedback is None) != (current_plan is None):
            raise BootstrapPlanningContextError(
                "revision feedback and the previous PLAN must be "
                "supplied together"
            )

        if revision_feedback is not None and not revision_feedback.strip():
            raise BootstrapPlanningContextError(
                "revision feedback must not be blank"
            )

        runtime = self.invocation.runtime
        repository_path = runtime.repository_path

        if not state.plan_required:
            raise BootstrapPlanningContextError(
                "planning-only bootstrap requires persistent PLAN mode"
            )

        before = _git_snapshot(repository_path)

        prompt = build_bootstrap_planning_prompt(
            state=state,
            revision_feedback=revision_feedback,
            current_plan=current_plan,
        )

        invocation_result = self.invocation.run(
            state=state,
            max_turns=PLAN_BOOTSTRAP_MAX_TURNS,
            prompt=prompt,
            call_kind=PLAN_BOOTSTRAP_CALL_KIND,
            resume_session_id=None,
            json_schema=bootstrap_plan_candidate_json_schema(),
            permission_mode="default",
            allowed_tools=_READ_ONLY_PLANNING_TOOLS,
            available_tools=_READ_ONLY_PLANNING_TOOLS,
            safe_mode=False,
            additional_directories=None,
            include_environment_capabilities=False,
            working_directory=None,
            node_name="plan_bootstrap_planning",
            metadata={
                "bootstrap_revision": (
                    current_plan.revision + 1
                    if current_plan is not None
                    else 1
                ),
                "revision_requested": (
                    revision_feedback is not None
                ),
            },
        )

        _assert_no_planning_side_effects(
            repository_path=repository_path,
            before=before,
        )

        model_result = invocation_result.outcome.result

        if not model_result.success:
            reason = (
                model_result.terminal_reason
                or model_result.failure_kind
                or "unknown_failure"
            )
            raise BootstrapPlanningInvocationError(
                "planning-only bootstrap invocation did not complete "
                f"successfully: {reason}"
            )

        structured_output = model_result.structured_output

        if structured_output is None:
            raise BootstrapPlanningProtocolError(
                "planning-only bootstrap completed without "
                "structured_output"
            )

        try:
            candidate = BootstrapPlanCandidate.model_validate(
                structured_output
            )
        except ValidationError as exc:
            raise BootstrapPlanningProtocolError(
                f"planner returned an invalid PLAN candidate: {exc}"
            ) from exc

        try:
            plan = build_bootstrap_plan_document(
                candidate=candidate,
                task_id=state.task_id,
                revision=(
                    current_plan.revision + 1
                    if current_plan is not None
                    else 1
                ),
            )
        except (ValidationError, ValueError) as exc:
            raise BootstrapPlanningProtocolError(
                "planner candidate failed Controller PLAN validation: "
                f"{exc}"
            ) from exc

        return BootstrapPlanningRunResult(
            state=invocation_result.state,
            candidate=candidate,
            plan=plan,
            invocation=invocation_result,
        )
