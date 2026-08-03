"""结构化阶段结果运行时 Prompt 防回归测试。"""

import inspect
from pathlib import Path

from long_agent_orchestrator.autonomous_stage_execution import (
    StageExecutionService,
)
from long_agent_orchestrator.cli import (
    _structured_stage_result_contract,
)


def test_structured_contract_contains_authoritative_requirements() -> None:
    repository = Path("/tmp/example-repository")

    contract = _structured_stage_result_contract(
        repository,
        expected_stage_number=7,
    )

    assert "/tmp/example-repository/docs/agent/STAGE_RESULT.json" in contract
    assert '"schema_version": 1' in contract
    assert '"stage_number": 7' in contract
    assert '"outcome": "stage_complete"' in contract
    assert '"verification"' in contract
    assert '"human_request": null' in contract
    assert "authoritative source" in contract
    assert "task_complete MUST always use human_request: null" in contract


def test_stage_execution_service_appends_structured_contract_by_default() -> None:
    source = inspect.getsource(StageExecutionService.run)

    assert "_structured_stage_result_contract(" in source
    signature = inspect.signature(
        StageExecutionService.run
    )

    assert (
        signature.parameters[
            "append_stage_result_contract"
        ].default
        is True
    )
    assert "if append_stage_result_contract:" in source
    assert "post_capability_prompt" in source
    assert "AutonomousInvocationService(" in source
    assert "invocation_result = invocation.run(" in source
    assert "outcome = invocation_result.outcome" in source
