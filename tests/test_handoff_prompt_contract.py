from pathlib import Path

from long_agent_orchestrator.cli import (
    _autonomous_resume_prompt,
    _autonomous_start_prompt,
)
from long_agent_orchestrator.handoff_docs import (
    REQUIRED_HANDOFF_SECTIONS,
)
from long_agent_orchestrator.stage_runner import (
    completion_audit_prompt,
    handoff_heading_contract,
    new_stage_prompt,
    recovery_prompt,
    stage_guardrails,
)


def test_handoff_heading_contract_uses_validator_sections() -> None:
    contract = handoff_heading_contract()

    for section in REQUIRED_HANDOFF_SECTIONS:
        assert f"   ## {section}\n" in contract

    assert (
        "protocol identifiers and MUST appear exactly as written"
        in contract
    )
    assert (
        "Do NOT rename, number, decorate, prefix, or append"
        in contract
    )
    assert "stage IDs" in contract
    assert "parentheses" in contract
    assert (
        "Invalid example: ## Completed this stage (015)"
        in contract
    )
    assert (
        "Valid example: ## Completed this stage"
        in contract
    )


def test_stage_guardrails_include_handoff_contract() -> None:
    guardrails = stage_guardrails()
    contract = handoff_heading_contract()

    assert contract in guardrails


def test_all_stage_prompts_share_handoff_contract(
    tmp_path: Path,
) -> None:
    contract = handoff_heading_contract()

    prompts = [
        _autonomous_start_prompt(
            "task text is stored in TASK.md",
            tmp_path,
        ),
        _autonomous_resume_prompt(
            "task text is stored in TASK.md",
            tmp_path,
            1,
        ),
        new_stage_prompt(
            tmp_path,
            stage_number=2,
        ),
        recovery_prompt(
            tmp_path,
            expected_stage_number=2,
        ),
        completion_audit_prompt(
            tmp_path,
            expected_stage_number=2,
        ),
    ]

    for prompt in prompts:
        assert contract in prompt
