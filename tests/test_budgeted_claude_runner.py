import json
from pathlib import Path

from long_agent_orchestrator.budget import BudgetLimits, BudgetUsage
from long_agent_orchestrator.budgeted_claude_runner import (
    BudgetedClaudeRunner,
)


def test_budgeted_runner_executes_and_records_usage(
    tmp_path: Path,
) -> None:
    fake_claude = tmp_path / "fake_claude.sh"

    fake_claude.write_text(
        """#!/usr/bin/env bash
cat <<'JSON'
{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "budget-session",
  "num_turns": 2,
  "total_cost_usd": 0.25,
  "usage": {
    "input_tokens": 800,
    "output_tokens": 200
  },
  "structured_output": {
    "status": "ok"
  }
}
JSON
""",
        encoding="utf-8",
    )
    fake_claude.chmod(0o755)

    runner = BudgetedClaudeRunner(
        working_directory=tmp_path,
        run_directory=tmp_path / "runs",
        executable=str(fake_claude),
        limits=BudgetLimits(max_total_tokens=2_000),
    )

    outcome = runner.run(
        "执行测试任务。",
        task_id="task-001",
        node_name="implement",
    )

    assert outcome.success is True
    assert outcome.result.session_id == "budget-session"
    assert outcome.budget_usage.calls == 1
    assert outcome.budget_usage.input_tokens == 800
    assert outcome.budget_usage.output_tokens == 200
    assert outcome.budget_usage.total_tokens == 1_000
    assert outcome.budget_usage.cost_usd == 0.25
    assert outcome.budget_decision.allowed is True
    assert outcome.log_path.exists()


def test_budgeted_runner_blocks_before_starting_claude(
    tmp_path: Path,
) -> None:
    marker_path = tmp_path / "claude-was-started"
    fake_claude = tmp_path / "fake_claude.sh"

    fake_claude.write_text(
        f"""#!/usr/bin/env bash
touch "{marker_path}"
echo '{{"is_error":false,"terminal_reason":"completed"}}'
""",
        encoding="utf-8",
    )
    fake_claude.chmod(0o755)

    runner = BudgetedClaudeRunner(
        working_directory=tmp_path,
        run_directory=tmp_path / "runs",
        executable=str(fake_claude),
        limits=BudgetLimits(max_total_tokens=1_000),
        usage=BudgetUsage(
            input_tokens=800,
            output_tokens=200,
        ),
    )

    outcome = runner.run(
        "这次调用不应启动。",
        task_id="task-002",
        node_name="implement",
    )

    assert outcome.success is False
    assert outcome.result.failure_kind == "budget_exhausted"
    assert outcome.result.terminal_reason == "budget_exhausted"
    assert outcome.budget_decision.allowed is False
    assert marker_path.exists() is False
    assert outcome.log_path.exists()

    record = json.loads(outcome.log_path.read_text(encoding="utf-8"))

    assert record["metadata"]["budget_blocked_before_call"] is True
    assert record["metadata"]["budget_usage"]["total_tokens"] == 1_000


def test_failed_call_also_consumes_budget(tmp_path: Path) -> None:
    fake_claude = tmp_path / "fake_claude.sh"

    fake_claude.write_text(
        """#!/usr/bin/env bash
cat <<'JSON'
{
  "is_error": true,
  "terminal_reason": "api_error",
  "subtype": "error_api",
  "total_cost_usd": 0.1,
  "usage": {
    "input_tokens": 300,
    "output_tokens": 20
  },
  "errors": [
    "Temporary API error"
  ]
}
JSON
exit 1
""",
        encoding="utf-8",
    )
    fake_claude.chmod(0o755)

    runner = BudgetedClaudeRunner(
        working_directory=tmp_path,
        run_directory=tmp_path / "runs",
        executable=str(fake_claude),
        limits=BudgetLimits(max_total_tokens=1_000),
    )

    outcome = runner.run("测试失败调用。")

    assert outcome.success is False
    assert outcome.result.failure_kind == "api_error"
    assert outcome.budget_usage.calls == 1
    assert outcome.budget_usage.total_tokens == 320
    assert outcome.budget_usage.cost_usd == 0.1
