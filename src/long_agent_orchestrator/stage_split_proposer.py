"""Fresh-session structural split proposer (Part D trigger step 4).

Authority boundary:

    repeated Development max-turn exhaustion of ONE persistent-PLAN stage
        -> ONE automatic context-enriched Development retry (already spent)
        -> ONE dedicated fresh-session, read-only split proposer call
        -> structured StageSplitCandidate
        -> Controller stamps identity/lineage into a StageSplitProposal
        -> deterministic validation + application (plan_stage_split)

The proposer invocation is NOT a Development session: it never edits
implementation files, never runs verification, and its structured
output is the only artifact the Controller accepts. Its authority is
exactly the authority of ``plan_stage_split``: propose two or more
ordered semantic slices that preserve every source acceptance criterion
and verification command verbatim. Criteria and source commands may be
repeated where multiple slices need the same proof. Focused verification
commands may be added, but they must pass canonical command admission.
Rewording, inventing criteria, or dropping source coverage is rejected
later by the deterministic validator and fails closed to the existing
HUMAN_REQUIRED(development_blocked) boundary.

The proposer runs with a Controller-owned planning fuse
(``STAGE_SPLIT_PROPOSER_MAX_TURNS``): it never consumes the
model-proposed, human-approved Development max-turn policy stored in
PLAN.execution_policy, and a split never changes that fuse.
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
    AutonomousPlanDocument,
    AutonomousPlanStage,
    plan_content_fingerprint,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.plan_stage_split import (
    MAX_SPLIT_SLICES,
    MIN_SPLIT_SLICES,
    StageSplitProposal,
    StageSplitSlice,
)
from long_agent_orchestrator.worktree_snapshot import (
    WorktreeSnapshot,
    WorktreeSnapshotError,
    capture_worktree_snapshot,
)

# Controller-owned fuse for the fresh-session split proposer. This is a
# PLANNING budget: separate from the approved Development max-turn fuse
# (PLAN.execution_policy), from Finalizer budgets and from the bootstrap
# planning budget. The proposer inspects a bounded failure context and
# emits one structured candidate; it never develops.
STAGE_SPLIT_PROPOSER_MAX_TURNS = 20

_READ_ONLY_SPLIT_TOOLS = (
    "Read",
    "Glob",
    "Grep",
)

STAGE_SPLIT_PROPOSER_CALL_KIND = "stage_split_proposer"


class StageSplitProposerError(RuntimeError):
    """Base error for the fresh-session split proposer."""


class StageSplitProposerContextError(StageSplitProposerError):
    """Persisted context cannot safely enter split proposal."""


class StageSplitProposerInvocationError(StageSplitProposerError):
    """The read-only split proposer invocation failed."""


class StageSplitProposerProtocolError(StageSplitProposerError):
    """The proposer returned no valid structured split candidate."""


class StageSplitSliceCandidate(BaseModel):
    """One model-authored semantic slice of the failed stage.

    Semantic fields only. Every mechanical identity (stage ID,
    dependencies, repair coverage, runtime counters) is Controller-owned
    and assigned at application time.
    """

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1)
    objective: str = Field(min_length=1)
    acceptance_criteria: list[str] = Field(min_length=1)
    verification_commands: list[str] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_candidate_slice(
        self,
    ) -> StageSplitSliceCandidate:
        for item in self.acceptance_criteria:
            if not item.strip():
                raise ValueError(
                    "acceptance_criteria entries must not be blank"
                )
        for command in self.verification_commands:
            if not command.strip():
                raise ValueError(
                    "verification_commands entries must not be blank"
                )
        if not self.title.strip() or not self.objective.strip():
            raise ValueError(
                "title and objective must not be blank"
            )
        return self


class StageSplitCandidate(BaseModel):
    """Structured split candidate returned by the proposer invocation."""

    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=1)
    replacement_slices: list[StageSplitSliceCandidate] = Field(
        min_length=MIN_SPLIT_SLICES,
        max_length=MAX_SPLIT_SLICES,
    )

    @model_validator(mode="after")
    def _validate_candidate(self) -> StageSplitCandidate:
        if not self.reason.strip():
            raise ValueError("reason must not be blank")
        return self


def stage_split_candidate_json_schema() -> dict[str, object]:
    """Return the provider-facing schema for the split candidate."""

    return StageSplitCandidate.model_json_schema()


def _git_snapshot(repository_path: Path) -> WorktreeSnapshot:
    """Capture a content-sensitive repository snapshot mechanically."""

    try:
        return capture_worktree_snapshot(repository_path)
    except WorktreeSnapshotError as exc:
        raise StageSplitProposerContextError(str(exc)) from exc


def _assert_no_proposer_side_effects(
    *,
    repository_path: Path,
    before: WorktreeSnapshot,
) -> None:
    """Fail closed when the proposer invocation mutated the repository.

    The proposer runs with a read-only tool allowlist; any HEAD or
    working-tree difference afterwards is a protocol violation and must
    never be followed by an applied split.
    """

    after = _git_snapshot(repository_path)
    if after != before:
        raise StageSplitProposerProtocolError(
            "split proposer invocation modified repository state; "
            "refusing to continue (read-only proposer policy violated)"
        )


def _render_items(items: list[str]) -> str:
    return "\n".join(f"- {item}" for item in items)


def build_stage_split_proposer_prompt(
    *,
    state: AutonomousState,
    plan: AutonomousPlanDocument,
    source_stage: AutonomousPlanStage,
) -> str:
    """Build the fresh-session read-only split proposer prompt.

    The prompt never instructs the model to edit files, run commands,
    write PLAN.json, or start Development: the structured candidate is
    the only produced artifact, and the Controller validates and applies
    it deterministically.
    """

    backend_identity = (
        f"Execution backend: {state.backend_id}\n"
    )
    if state.latest_request_model:
        backend_identity += (
            f"Last observed model identifier: "
            f"{state.latest_request_model}\n"
        )

    attempt_count = source_stage.attempts
    termination = state.last_stage_result or "unknown"

    return (
        "You are a read-only PLAN analysis agent. One stage of an "
        "autonomous persistent execution PLAN has repeatedly exhausted "
        "its Development max-turn budget without producing a valid "
        "structured completion. Your only job is to propose splitting "
        "EXACTLY this failed stage into smaller ordered stages.\n"
        "\n"
        "You are NOT a Development agent. Do not modify files, do not "
        "run commands, do not execute tests, and do not implement "
        "anything. Your only output is the structured split candidate "
        "requested by the supplied JSON schema. Use only the available "
        "read-only inspection tools to understand why the stage is too "
        "large.\n"
        "\n"
        "## Task\n"
        f"Task ID: {state.task_id}\n"
        f"PLAN objective: {plan.objective}\n"
        "\n"
        f"{backend_identity}"
        "\n"
        "## Failed stage (the ONLY stage you may replace)\n"
        f"Stage ID: {source_stage.stage_id}\n"
        f"Title: {source_stage.title}\n"
        f"Objective: {source_stage.objective}\n"
        f"Development attempts used: {attempt_count} of "
        f"{source_stage.max_attempts}\n"
        f"Final termination reason: {termination}\n"
        "\n"
        "### Acceptance criteria of the failed stage\n"
        f"{_render_items(source_stage.acceptance_criteria)}\n"
        "\n"
        "### Verification commands of the failed stage\n"
        f"{_render_items(source_stage.verification_commands)}\n"
        "\n"
        "## Hard authority boundary\n"
        "1. You may ONLY replace the failed stage with "
        f"{MIN_SPLIT_SLICES} to {MAX_SPLIT_SLICES} ordered smaller "
        "stages (replacement_slices, in execution order).\n"
        "2. Every failed-stage acceptance criterion and verification "
        "command must remain present VERBATIM in at least one slice. "
        "You may repeat an original criterion or command when multiple "
        "slices need it. Do not reword, drop, merge, split, or weaken "
        "any original criterion or command, and do not invent new "
        "acceptance criteria. You may add focused verification commands "
        "needed to make a slice independently verifiable; every added "
        "command is checked by the Controller's canonical command "
        "admission before the PLAN can change.\n"
        "3. Every slice needs at least one acceptance criterion and at "
        "least one verification command.\n"
        "4. You have NO authority over anything else: not the PLAN "
        "objective, not other stages, not the Development max-turn "
        "policy, not stage IDs, dependencies, or verification "
        "semantics. The Controller assigns all mechanical identities.\n"
        "\n"
        "## Slicing guidance\n"
        "- Group each slice around one coherent, independently "
        "implementable and verifiable part of the failed stage.\n"
        "- Keep each slice small enough to plausibly complete within "
        "the same Development max-turn budget that the failed stage "
        "exhausted.\n"
        "- Order slices so later slices may build on earlier ones.\n"
        "- Explain the repeated exhaustion and the chosen decomposition "
        "in the reason field.\n"
        "\n"
        "Return only the structured candidate requested by the supplied "
        "JSON schema.\n"
    )


def stamp_stage_split_proposal(
    *,
    candidate: StageSplitCandidate,
    state: AutonomousState,
    plan: AutonomousPlanDocument,
    source_stage: AutonomousPlanStage,
) -> StageSplitProposal:
    """Stamp Controller-owned identity/lineage onto a split candidate.

    The proposer authors only the semantic slices and its reason; every
    durable identity and trigger fact is taken mechanically from the
    authoritative PLAN and state. Raises ``ValidationError`` when the
    stamped facts do not satisfy the proposal schema (for example a
    non-terminated trigger) — callers fail closed.
    """

    return StageSplitProposal(
        task_id=plan.task_id,
        source_plan_revision=plan.revision,
        source_stage_id=source_stage.stage_id,
        source_plan_fingerprint=plan_content_fingerprint(plan),
        reason=candidate.reason,
        prior_attempt_count=source_stage.attempts,
        trigger_last_stage_result=state.last_stage_result or "",
        replacement_slices=[
            StageSplitSlice(
                title=slice_candidate.title,
                objective=slice_candidate.objective,
                acceptance_criteria=list(
                    slice_candidate.acceptance_criteria
                ),
                verification_commands=list(
                    slice_candidate.verification_commands
                ),
            )
            for slice_candidate in candidate.replacement_slices
        ],
    )


@dataclass(frozen=True)
class StageSplitProposerRunResult:
    """Successful fresh-session split proposal (unapplied)."""

    state: AutonomousState
    candidate: StageSplitCandidate
    proposal: StageSplitProposal
    invocation: AutonomousInvocationRunResult


@dataclass(frozen=True)
class StageSplitProposerService:
    """Produce one fresh read-only structural split proposal.

    The service validates and RETURNS the stamped proposal; the
    deterministic validation, audit persistence, PLAN mutation and state
    sync remain owned by ``plan_stage_split.apply_structural_stage_split``
    at the lifecycle seam.
    """

    invocation: AutonomousInvocationService

    def run(
        self,
        *,
        state: AutonomousState,
        plan: AutonomousPlanDocument,
        source_stage: AutonomousPlanStage,
    ) -> StageSplitProposerRunResult:
        """Run the read-only proposer invocation and stamp the proposal."""

        if not state.plan_required:
            raise StageSplitProposerContextError(
                "structural splitting requires persistent PLAN mode"
            )

        if plan.task_id != state.task_id:
            raise StageSplitProposerContextError(
                "PLAN task_id does not match the autonomous state"
            )

        runtime = self.invocation.runtime
        repository_path = runtime.repository_path

        before = _git_snapshot(repository_path)

        prompt = build_stage_split_proposer_prompt(
            state=state,
            plan=plan,
            source_stage=source_stage,
        )

        invocation_result = self.invocation.run(
            state=state,
            max_turns=STAGE_SPLIT_PROPOSER_MAX_TURNS,
            prompt=prompt,
            call_kind=STAGE_SPLIT_PROPOSER_CALL_KIND,
            resume_session_id=None,
            json_schema=stage_split_candidate_json_schema(),
            permission_mode="default",
            allowed_tools=_READ_ONLY_SPLIT_TOOLS,
            available_tools=_READ_ONLY_SPLIT_TOOLS,
            safe_mode=False,
            additional_directories=None,
            include_environment_capabilities=False,
            working_directory=None,
            node_name="stage_split_proposer",
            metadata={
                "source_stage_id": source_stage.stage_id,
                "source_plan_revision": plan.revision,
                "prior_attempt_count": source_stage.attempts,
                "trigger_last_stage_result": (
                    state.last_stage_result or ""
                ),
            },
        )

        _assert_no_proposer_side_effects(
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
            raise StageSplitProposerInvocationError(
                "split proposer invocation did not complete "
                f"successfully: {reason}"
            )

        structured_output = model_result.structured_output

        if structured_output is None:
            raise StageSplitProposerProtocolError(
                "split proposer completed without structured_output"
            )

        try:
            candidate = StageSplitCandidate.model_validate(
                structured_output
            )
        except ValidationError as exc:
            raise StageSplitProposerProtocolError(
                f"proposer returned an invalid split candidate: {exc}"
            ) from exc

        # Stamp the identity/lineage facts from the SPLIT-TRIGGER state
        # (the incoming ``state``), not the post-invocation state: the
        # proposer call must not perturb the recorded trigger
        # (``last_stage_result`` / attempt lineage) that the
        # deterministic validator re-proves.
        try:
            proposal = stamp_stage_split_proposal(
                candidate=candidate,
                state=state,
                plan=plan,
                source_stage=source_stage,
            )
        except ValidationError as exc:
            raise StageSplitProposerProtocolError(
                "proposer candidate failed Controller proposal "
                f"stamp validation: {exc}"
            ) from exc

        return StageSplitProposerRunResult(
            state=invocation_result.state,
            candidate=candidate,
            proposal=proposal,
            invocation=invocation_result,
        )
