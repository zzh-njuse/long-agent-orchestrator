"""Constrained semantic diagnostician for executed verification failures.

Phase E built the full diagnosis contract (closed attribution vocabulary,
bounded append-only history, Controller-only mapping) but deliberately left
the attribution producer absent: the runtime safely recorded UNRESOLVED until
a trusted semantic diagnostician was connected. This module is that
diagnostician: one bounded, mechanically read-only model invocation that may
attribute an executed failure to the product or to the verifier.

Diagnosis is evidence, not lifecycle authority. The diagnostician:

* holds no routing authority: its proposal carries no route field, and the
  Controller mapping in ``verification_failure_diagnosis`` alone selects a
  fixed recovery disposition;
* is mechanically read-only: the invocation exposes only Read/Glob/Grep, so
  it cannot execute commands or modify the repository it inspects;
* answers inside one closed schema: exactly one registered attribution plus
  a bounded rationale, and nothing else;
* fails closed: invocation failure, an unsuccessful result, missing or
  invalid structured output, and every exception yield no proposal, and the
  Controller then records UNRESOLVED exactly as it did before the
  diagnostician existed;
* never persists raw verifier output: bounded stdout/stderr excerpts may be
  shown to it inside the prompt, but the durable diagnosis evidence stays
  Controller-authored, as the Phase E contract requires.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from long_agent_orchestrator.autonomous_invocation import (
    AutonomousInvocationService,
)
from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanStage,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
)
from long_agent_orchestrator.verification import (
    VerificationRunResult,
)
from long_agent_orchestrator.verification_failure_diagnosis import (
    VerificationFailureAttribution,
)

DIAGNOSIS_CALL_KIND = "verification_failure_diagnosis"
DIAGNOSIS_NODE_NAME = "verification_failure_diagnosis"
DIAGNOSIS_MAX_TURNS = 16

# Bounded prompt excerpts. Raw verifier output is already truncated by the
# verification runner itself; these limits bound what the diagnostician sees
# per command so the prompt stays small.
DIAGNOSIS_PROMPT_OUTPUT_EXCERPT_LIMIT = 2000
DIAGNOSIS_PROMPT_MAX_COMMANDS = 20

# Mechanical read-only guarantee: no Bash, no write tools.
DIAGNOSER_TOOLS: tuple[str, ...] = ("Read", "Glob", "Grep")


class SemanticDiagnosisProposalError(RuntimeError):
    """The model-authored diagnosis proposal violates its closed schema."""


class SemanticDiagnosisProposal(BaseModel):
    """The only shape a semantic diagnosis may take: closed and bounded.

    No route field, no disposition, no retry request: the Controller mapping
    alone turns an attribution into a recovery disposition.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    attribution: VerificationFailureAttribution
    rationale: str = Field(min_length=1, max_length=2000)


def semantic_diagnosis_proposal_json_schema() -> dict[str, Any]:
    """Return the provider-facing closed schema sent to the diagnostician."""

    return SemanticDiagnosisProposal.model_json_schema()


def parse_semantic_diagnosis_proposal(
    payload: object,
) -> SemanticDiagnosisProposal:
    """Strictly parse one model-authored diagnosis proposal."""

    try:
        return SemanticDiagnosisProposal.model_validate(payload)
    except ValidationError as exc:
        raise SemanticDiagnosisProposalError(
            f"semantic diagnosis proposal schema violated: {exc}"
        ) from exc


@dataclass(frozen=True)
class VerificationFailureDiagnosisRequest:
    """Controller-owned facts for one executed verification failure."""

    state: AutonomousState
    plan_revision: int
    stage: AutonomousPlanStage
    development_attempt: int
    verification_result: VerificationRunResult


SemanticVerificationFailureDiagnoser = Callable[
    [VerificationFailureDiagnosisRequest],
    SemanticDiagnosisProposal | None,
]


def _bounded_tail(text: str, limit: int) -> str:
    """Keep only the bounded tail of one output stream.

    Verification failures carry their decisive facts at the end of a stream
    (assertion summaries, tracebacks), so the tail is retained.
    """

    if len(text) <= limit:
        return text
    return "...[truncated]...\n" + text[-limit:]


def build_verification_failure_diagnosis_prompt(
    *,
    request: VerificationFailureDiagnosisRequest,
    output_excerpt_limit: int = DIAGNOSIS_PROMPT_OUTPUT_EXCERPT_LIMIT,
    max_commands: int = DIAGNOSIS_PROMPT_MAX_COMMANDS,
) -> str:
    """Build the constrained diagnostician prompt from Controller facts."""

    stage = request.stage
    verification_result = request.verification_result

    acceptance_lines = "\n".join(
        f"- {criterion}" for criterion in stage.acceptance_criteria
    )
    command_lines = "\n".join(
        f"- {command}" for command in stage.verification_commands
    )

    sections: list[str] = [
        "You are a constrained semantic diagnostician for one executed "
        "verification failure. You diagnose only. You never repair, never "
        "edit the repository, and never run commands.\n"
        "\n"
        "## Authority rules\n"
        "\n"
        "1. You are mechanically read-only: only Read, Glob, and Grep are "
        "available. You may inspect the repository to understand the "
        "implementation, but you must not modify anything.\n"
        "2. You hold no routing authority. Do not request retries, repairs, "
        "escalations, or any recovery action. Your single job is one "
        "attribution.\n"
        "3. The Requirements, acceptance criteria, and verification "
        "definitions below are authoritative and read-only. You must not "
        "reinterpret, redefine, or judge them; you only judge whether the "
        "executed failure indicates a product defect or a defective check.\n"
        "\n"
        "## Attribution vocabulary (closed; choose exactly one)\n"
        "\n"
        "- PRODUCT_DEFECT: the implementation fails to meet the acceptance "
        "criteria the check operationalizes; the check is a faithful "
        "expression of the stage acceptance and the product behavior is "
        "what broke.\n"
        "- VERIFICATION_INFRASTRUCTURE: the check itself is defective — it "
        "asserts something the acceptance criteria do not require, its "
        "harness or fixtures are broken, or it failed before any product "
        "behavior was exercised — while the implementation is consistent "
        "with the acceptance criteria.\n"
        "- UNRESOLVED: the facts do not safely distinguish the two sides. "
        "Choose this whenever you are uncertain, whenever the acceptance "
        "criteria and the check disagree with each other (that is a human "
        "requirements question, not a diagnosis), or whenever the evidence "
        "is insufficient.\n"
        "\n"
        "## Output protocol\n"
        "\n"
        "Return exactly one SemanticDiagnosisProposal matching the supplied "
        "JSON Schema as structured output. The rationale must state which "
        "facts decided the attribution, or why attribution is unsafe. Do "
        "not include any other field.\n"
        "\n"
        "## Controller-owned failure facts\n",
    ]

    facts: list[str] = [
        f"- stage_id: {stage.stage_id}",
        f"- stage_title: {stage.title}",
        f"- stage_objective: {stage.objective}",
        f"- plan_revision: {request.plan_revision}",
        f"- development_attempt: {request.development_attempt}",
        f"- verification_overall_status: {verification_result.status}",
        "",
        "Acceptance criteria (authoritative, read-only):",
        acceptance_lines,
        "",
        "Verification command definitions (authoritative, read-only):",
        command_lines,
    ]

    for index, command_result in enumerate(
        verification_result.commands[:max_commands]
    ):
        facts.extend(
            [
                "",
                f"Command result {index}:",
                f"- command: {command_result.command}",
                f"- executed_command: {command_result.executed_command}",
                f"- status: {command_result.status}",
                f"- exit_code: {command_result.exit_code}",
                f"- duration_seconds: {command_result.duration_seconds}",
                f"- failure_cause: {command_result.failure_cause}",
            ]
        )
        stdout_excerpt = _bounded_tail(
            command_result.stdout, output_excerpt_limit
        )
        stderr_excerpt = _bounded_tail(
            command_result.stderr, output_excerpt_limit
        )
        if stdout_excerpt:
            facts.extend(["- stdout (bounded excerpt):", stdout_excerpt])
        if stderr_excerpt:
            facts.extend(["- stderr (bounded excerpt):", stderr_excerpt])

    if len(verification_result.commands) > max_commands:
        facts.append(
            f"... {len(verification_result.commands) - max_commands} "
            "further command results omitted from the prompt."
        )

    sections.append("\n".join(facts))
    return "\n".join(sections)


@dataclass(frozen=True)
class VerificationFailureDiagnoserService:
    """One bounded, read-only attribution attempt; fail-closed throughout.

    Every failure mode of the invocation or of the proposal schema yields
    ``None``; the Controller records UNRESOLVED for ``None`` exactly as it
    did before the diagnostician existed. Budget accounting is performed by
    the shared invocation service on the request state, like every other
    Controller-owned call.
    """

    invocation: AutonomousInvocationService
    max_turns: int = DIAGNOSIS_MAX_TURNS

    def diagnose(
        self,
        request: VerificationFailureDiagnosisRequest,
    ) -> SemanticDiagnosisProposal | None:
        """Attempt one constrained attribution; return None fail-closed."""

        prompt = build_verification_failure_diagnosis_prompt(
            request=request,
        )
        try:
            invocation_result = self.invocation.run(
                state=request.state,
                max_turns=self.max_turns,
                prompt=prompt,
                call_kind=DIAGNOSIS_CALL_KIND,
                json_schema=(
                    semantic_diagnosis_proposal_json_schema()
                ),
                permission_mode="default",
                allowed_tools=DIAGNOSER_TOOLS,
                available_tools=DIAGNOSER_TOOLS,
                safe_mode=False,
                include_environment_capabilities=False,
                node_name=DIAGNOSIS_NODE_NAME,
                metadata={
                    "stage_id": request.stage.stage_id,
                    "plan_revision": request.plan_revision,
                    "development_attempt": (
                        request.development_attempt
                    ),
                },
            )
        except Exception:
            return None

        model_result = invocation_result.outcome.result
        if not model_result.success:
            return None
        if model_result.structured_output is None:
            return None
        try:
            return parse_semantic_diagnosis_proposal(
                model_result.structured_output
            )
        except SemanticDiagnosisProposalError:
            return None


__all__ = [
    "DIAGNOSER_TOOLS",
    "DIAGNOSIS_CALL_KIND",
    "DIAGNOSIS_MAX_TURNS",
    "DIAGNOSIS_NODE_NAME",
    "DIAGNOSIS_PROMPT_MAX_COMMANDS",
    "DIAGNOSIS_PROMPT_OUTPUT_EXCERPT_LIMIT",
    "SemanticDiagnosisProposal",
    "SemanticDiagnosisProposalError",
    "SemanticVerificationFailureDiagnoser",
    "VerificationFailureDiagnoserService",
    "VerificationFailureDiagnosisRequest",
    "build_verification_failure_diagnosis_prompt",
    "parse_semantic_diagnosis_proposal",
    "semantic_diagnosis_proposal_json_schema",
]
