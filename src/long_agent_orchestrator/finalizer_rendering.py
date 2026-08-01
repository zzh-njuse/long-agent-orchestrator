"""Deterministic rendering of flexible recovery-finalizer output."""

from collections.abc import Iterable

from long_agent_orchestrator.autonomous_plan import (
    AutonomousPlanStage,
)
from long_agent_orchestrator.autonomous_state import AutonomousState
from long_agent_orchestrator.finalizer_result import (
    FinalizerResultDocument,
    FinalizerSection,
    FinalizerSectionTarget,
)
from long_agent_orchestrator.stage_result import (
    StageResultDocument,
    VerificationResult,
)
from long_agent_orchestrator.verification import (
    VerificationRunResult,
)


class FinalizerRenderingError(ValueError):
    """Authoritative recovery inputs cannot be rendered safely."""


def _validate_stage_binding(
    plan_stage: AutonomousPlanStage,
    verification: VerificationRunResult,
) -> None:
    if verification.stage_id != plan_stage.stage_id:
        raise FinalizerRenderingError(
            "verification stage binding mismatch: "
            f"expected {plan_stage.stage_id}, "
            f"got {verification.stage_id}"
        )


def _normalize_embedded_markdown(
    value: str,
) -> str:
    """Keep free Markdown while preventing protocol-level H1/H2 injection."""

    normalized: list[str] = []

    for line in value.rstrip().splitlines():
        stripped = line.lstrip()
        indentation = line[: len(line) - len(stripped)]

        if stripped.startswith("# "):
            normalized.append(
                indentation + "### " + stripped[2:]
            )
        elif stripped.startswith("## "):
            normalized.append(
                indentation + "### " + stripped[3:]
            )
        else:
            normalized.append(line)

    return "\n".join(normalized).rstrip()


def _indented_code_block(value: str) -> str:
    lines = value.rstrip().splitlines()

    if not lines:
        return "    (empty)"

    return "\n".join(
        f"    {line}"
        for line in lines
    )


def _sections_for(
    document: FinalizerResultDocument,
    target: FinalizerSectionTarget,
) -> tuple[FinalizerSection, ...]:
    return tuple(
        section
        for section in document.sections
        if section.target == target
    )


def _render_narrative_sections(
    sections: Iterable[FinalizerSection],
    *,
    fallback: str,
) -> str:
    parts: list[str] = []

    for section in sections:
        content = _normalize_embedded_markdown(
            section.markdown
        )

        if section.title is None:
            parts.append(content)
        else:
            parts.append(
                f"### {section.title}\n\n{content}"
            )

    if not parts:
        return fallback

    return "\n\n".join(parts)


def render_external_verification(
    verification: VerificationRunResult,
) -> str:
    """Render only authoritative external verification evidence."""

    lines = [
        f"- Stage: `{verification.stage_id}`",
        f"- Status: `{verification.status}`",
        f"- Passed: `{'true' if verification.passed else 'false'}`",
        f"- Started: `{verification.started_at}`",
        f"- Completed: `{verification.completed_at}`",
    ]

    if verification.error is not None:
        lines.append(
            f"- Controller error: {verification.error}"
        )

    for index, command in enumerate(
        verification.commands,
        start=1,
    ):
        lines.extend(
            [
                "",
                f"### External command {index}",
                "",
                f"- Planned: `{command.command}`",
                f"- Executed: `{command.executed_command}`",
                f"- Status: `{command.status}`",
                f"- Exit code: `{command.exit_code}`",
                f"- Duration: `{command.duration_seconds:.3f}s`",
            ]
        )

        if command.stdout:
            lines.extend(
                [
                    "",
                    "stdout tail:",
                    "",
                    _indented_code_block(command.stdout),
                ]
            )

        if command.stderr:
            lines.extend(
                [
                    "",
                    "stderr tail:",
                    "",
                    _indented_code_block(command.stderr),
                ]
            )

    return "\n".join(lines).rstrip()


def render_overall_progress(
    state: AutonomousState,
    plan_stage: AutonomousPlanStage,
    verification: VerificationRunResult,
    finalizer_result: FinalizerResultDocument,
) -> str:
    """Render controller-owned post-decision progress."""

    stage_accepted = (
        verification.passed
        and not finalizer_result.current_stage_acceptance_incomplete
    )

    if state.plan_required:
        completed = state.completed_plan_stages

        if stage_accepted:
            completed = min(
                state.plan_stage_count,
                completed + 1,
            )

        progress = (
            "Persistent plan progress: "
            f"{completed}/"
            f"{state.plan_stage_count} stages completed."
        )
    else:
        accepted_stages = state.stage_count + (
            1 if stage_accepted else 0
        )
        progress = (
            f"Autonomous stages accepted: {accepted_stages}."
        )

    if stage_accepted:
        stage_line = (
            f"Recovered stage accepted: `{plan_stage.stage_id}` — "
            f"{plan_stage.title}."
        )
    else:
        stage_line = (
            f"Current recovery target: `{plan_stage.stage_id}` — "
            f"{plan_stage.title}."
        )

    return "\n".join(
        [
            progress,
            stage_line,
            (
                f"Recorded plan attempt: {plan_stage.attempts}/"
                f"{plan_stage.max_attempts}."
            ),
        ]
    )


def render_human_decision(
    finalizer_result: FinalizerResultDocument,
) -> str:
    request = finalizer_result.human_request

    if request is None:
        return (
            "Question: None\n"
            "Recommendation: None\n"
            "Fallback: None"
        )

    return (
        f"Question: {request.question}\n"
        f"Recommendation: {request.recommendation}\n"
        f"Fallback: {request.fallback}"
    )


def _render_known_issues(
    *,
    finalizer_result: FinalizerResultDocument,
    verification: VerificationRunResult,
) -> str:
    parts: list[str] = []

    narrative = _sections_for(
        finalizer_result,
        "known_issues",
    )

    if narrative:
        parts.append(
            _render_narrative_sections(
                narrative,
                fallback="",
            )
        )

    if not verification.passed:
        parts.extend(
            [
                "### Authoritative verification state",
                (
                    "External verification did not pass "
                    f"(`{verification.status}`)."
                ),
            ]
        )

    if finalizer_result.current_stage_acceptance_incomplete:
        parts.extend(
            [
                "### Current-stage acceptance gap",
                (
                    finalizer_result.acceptance_gap_reason
                    or "Current-stage acceptance criteria remain incomplete."
                ),
            ]
        )

    if not parts:
        return (
            "No unresolved technical issue was identified "
            "by the finalizer."
        )

    return "\n\n".join(parts)


def _render_next_actions(
    *,
    finalizer_result: FinalizerResultDocument,
    verification: VerificationRunResult,
) -> str:
    sections = _sections_for(
        finalizer_result,
        "next_actions",
    )

    if sections:
        return _render_narrative_sections(
            sections,
            fallback="",
        )

    if finalizer_result.current_stage_acceptance_incomplete:
        reason = (
            finalizer_result.acceptance_gap_reason
            or "further development is required"
        )
        return f"Continue current-stage development: {reason}"

    if finalizer_result.human_request is not None:
        return "Await the human decision recorded below."

    if not verification.passed:
        return (
            "Return to development because external "
            "verification did not pass."
        )

    return (
        "No additional action was proposed by the finalizer."
    )


def render_recovery_handoff(
    *,
    state: AutonomousState,
    plan_stage: AutonomousPlanStage,
    verification: VerificationRunResult,
    finalizer_result: FinalizerResultDocument,
    updated_at: str,
) -> str:
    """Render one complete HANDOFF.md document deterministically."""

    _validate_stage_binding(
        plan_stage,
        verification,
    )

    if not updated_at.strip():
        raise FinalizerRenderingError(
            "updated_at must not be blank"
        )

    completed_work = _render_narrative_sections(
        _sections_for(
            finalizer_result,
            "completed_work",
        ),
        fallback=(
            "Finalizer summary:\n\n"
            + _normalize_embedded_markdown(
                finalizer_result.summary
            )
        ),
    )

    architecture = _render_narrative_sections(
        _sections_for(
            finalizer_result,
            "architecture",
        ),
        fallback=(
            "No architecture change was identified "
            "by the finalizer."
        ),
    )

    known_issues = _render_known_issues(
        finalizer_result=finalizer_result,
        verification=verification,
    )

    next_actions = _render_next_actions(
        finalizer_result=finalizer_result,
        verification=verification,
    )

    lines = [
        "# Handoff",
        "",
        "## Overall progress",
        render_overall_progress(
            state,
            plan_stage,
            verification,
            finalizer_result,
        ),
        "",
        "## Completed this stage",
        completed_work,
        "",
        "## Current architecture",
        architecture,
        "",
        "## Verification",
        render_external_verification(
            verification
        ),
        "",
        "## Known issues",
        known_issues,
    ]

    for section in _sections_for(
        finalizer_result,
        "additional",
    ):
        if section.title is None:
            raise FinalizerRenderingError(
                "additional section title is missing"
            )

        lines.extend(
            [
                "",
                f"## {section.title}",
                _normalize_embedded_markdown(
                    section.markdown
                ),
            ]
        )

    lines.extend(
        [
            "",
            "## Next actions",
            next_actions,
            "",
            "## Human decision",
            render_human_decision(
                finalizer_result
            ),
            "",
            "---",
            f"_Updated: {updated_at}_",
            "",
        ]
    )

    return "\n".join(lines)


def build_recovery_stage_result(
    *,
    stage_number: int,
    plan_stage: AutonomousPlanStage,
    verification: VerificationRunResult,
    finalizer_result: FinalizerResultDocument,
    all_plan_stages_completed: bool,
) -> StageResultDocument:
    """Build a stage result from authoritative controller facts."""

    if stage_number < 1:
        raise FinalizerRenderingError(
            "stage_number must be positive"
        )

    _validate_stage_binding(
        plan_stage,
        verification,
    )

    task_complete = (
        verification.passed
        and all_plan_stages_completed
        and not finalizer_result.current_stage_acceptance_incomplete
        and finalizer_result.human_request is None
    )

    outcome = (
        "task_complete"
        if task_complete
        else "stage_complete"
    )

    return StageResultDocument(
        schema_version=1,
        stage_number=stage_number,
        outcome=outcome,
        summary=finalizer_result.summary,
        verification=VerificationResult(
            passed=verification.passed,
            commands=[
                command.executed_command
                for command in verification.commands
            ],
        ),
        human_request=(
            None
            if outcome == "task_complete"
            else finalizer_result.human_request
        ),
    )
