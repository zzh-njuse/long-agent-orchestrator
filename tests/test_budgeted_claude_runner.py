import json
from pathlib import Path

from long_agent_orchestrator.budget import BudgetLimits, BudgetUsage
from long_agent_orchestrator.budgeted_claude_runner import (
    BudgetedClaudeRunner,
)
from long_agent_orchestrator.transient_api_retry import (
    TransientApiRetryPolicy,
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
        retry_policy=TransientApiRetryPolicy(delays_seconds=()),
    )

    outcome = runner.run("测试失败调用。")

    assert outcome.success is False
    assert outcome.result.failure_kind == "api_error"
    assert outcome.budget_usage.calls == 1
    assert outcome.budget_usage.total_tokens == 320
    assert outcome.budget_usage.cost_usd == 0.1
    assert outcome.attempt_count == 1
    assert outcome.retry_count == 0
    assert len(outcome.log_paths) == 1


def _write_sequence_fake_claude(
    tmp_path: Path,
    outcomes: list[dict[str, object]],
    *,
    name: str,
) -> tuple[Path, Path, Path]:
    """创建按调用次数依次返回结果的假 Claude 可执行文件。"""

    fake_claude = tmp_path / f"{name}.py"
    counter_path = tmp_path / f"{name}.counter"
    args_path = tmp_path / f"{name}.args.jsonl"

    fake_claude.write_text(
        f"""#!/usr/bin/env python3
import json
import sys
from pathlib import Path

counter_path = Path({str(counter_path)!r})
args_path = Path({str(args_path)!r})
outcomes = {outcomes!r}

if counter_path.exists():
    count = int(counter_path.read_text(encoding="utf-8")) + 1
else:
    count = 1

counter_path.write_text(str(count), encoding="utf-8")

with args_path.open("a", encoding="utf-8") as handle:
    handle.write(json.dumps(sys.argv[1:]) + "\\n")

outcome_index = min(count - 1, len(outcomes) - 1)
payload = outcomes[outcome_index]

print(json.dumps(payload))
raise SystemExit(1 if payload.get("is_error", True) else 0)
""",
        encoding="utf-8",
    )
    fake_claude.chmod(0o755)

    return fake_claude, counter_path, args_path


def _temporary_api_error(
    *,
    session_id: str | None = None,
    num_turns: int = 0,
    error: str = "Temporary upstream API error",
) -> dict[str, object]:
    payload: dict[str, object] = {
        "is_error": True,
        "terminal_reason": "api_error",
        "subtype": "error_api",
        "num_turns": num_turns,
        "total_cost_usd": 0.1,
        "usage": {
            "input_tokens": 100,
            "output_tokens": 10,
        },
        "errors": [error],
    }

    if session_id is not None:
        payload["session_id"] = session_id

    return payload


def _successful_result(
    *,
    session_id: str = "successful-session",
) -> dict[str, object]:
    return {
        "is_error": False,
        "terminal_reason": "completed",
        "subtype": "success",
        "session_id": session_id,
        "num_turns": 1,
        "total_cost_usd": 0.2,
        "usage": {
            "input_tokens": 200,
            "output_tokens": 20,
        },
        "result": "completed",
    }


def test_transient_api_error_succeeds_on_third_attempt(
    tmp_path: Path,
) -> None:
    fake_claude, counter_path, _ = _write_sequence_fake_claude(
        tmp_path,
        [
            _temporary_api_error(),
            _temporary_api_error(),
            _successful_result(),
        ],
        name="third-attempt-success",
    )
    delays: list[float] = []

    runner = BudgetedClaudeRunner(
        working_directory=tmp_path,
        run_directory=tmp_path / "runs",
        executable=str(fake_claude),
        limits=BudgetLimits(max_total_tokens=10_000),
        retry_policy=TransientApiRetryPolicy(
            delays_seconds=(5.0, 15.0, 45.0),
        ),
        sleep_fn=delays.append,
    )

    outcome = runner.run("Retry transient API failure.")

    assert outcome.success is True
    assert outcome.attempt_count == 3
    assert outcome.retry_count == 2
    assert outcome.retry_exhausted is False
    assert outcome.retry_delays_seconds == [5.0, 15.0]
    assert delays == [5.0, 15.0]
    assert outcome.budget_usage.calls == 3
    assert outcome.budget_usage.total_tokens == 440
    assert outcome.budget_usage.cost_usd == 0.4
    assert len(outcome.log_paths) == 3
    assert len(set(outcome.log_paths)) == 3
    assert outcome.log_path == outcome.log_paths[-1]
    assert counter_path.read_text(encoding="utf-8") == "3"

    records = [json.loads(path.read_text(encoding="utf-8")) for path in outcome.log_paths]

    assert [record["metadata"]["api_attempt"] for record in records] == [1, 2, 3]
    assert [record["metadata"]["api_retry_count"] for record in records] == [0, 1, 2]
    assert [record["metadata"]["api_retry_delay_before_seconds"] for record in records] == [
        0.0,
        5.0,
        15.0,
    ]


def test_rate_limit_exhausts_all_retries(
    tmp_path: Path,
) -> None:
    rate_limit_error = _temporary_api_error(
        error="modelarts.81101 request rate limited",
    )
    fake_claude, counter_path, _ = _write_sequence_fake_claude(
        tmp_path,
        [rate_limit_error],
        name="rate-limit-exhausted",
    )
    delays: list[float] = []

    runner = BudgetedClaudeRunner(
        working_directory=tmp_path,
        run_directory=tmp_path / "runs",
        executable=str(fake_claude),
        limits=BudgetLimits(max_total_tokens=10_000),
        retry_policy=TransientApiRetryPolicy(
            delays_seconds=(5.0, 15.0, 45.0),
        ),
        sleep_fn=delays.append,
    )

    outcome = runner.run("Retry rate-limited request.")

    assert outcome.success is False
    assert outcome.result.failure_kind == "rate_limited"
    assert outcome.attempt_count == 4
    assert outcome.retry_count == 3
    assert outcome.retry_exhausted is True
    assert outcome.retry_delays_seconds == [5.0, 15.0, 45.0]
    assert delays == [5.0, 15.0, 45.0]
    assert outcome.budget_usage.calls == 4
    assert len(outcome.log_paths) == 4
    assert counter_path.read_text(encoding="utf-8") == "4"


def test_run2_rate_limit_with_incidental_denials_enters_transient_retry(
    tmp_path: Path,
) -> None:
    # TEST 3 / TEST 9：真实 Delta Run 2 形状（terminal api_error +
    # "[Too many requests.]" + 附带 permission_denials）必须进入现有
    # BudgetedClaudeRunner bounded transient retry，retry_count > 0。
    fixture_path = (
        Path(__file__).parent
        / "fixtures"
        / "run2_api_error_too_many_requests_with_permission_denials.json"
    )
    run2_payload = json.loads(fixture_path.read_text(encoding="utf-8"))

    fake_claude, counter_path, _ = _write_sequence_fake_claude(
        tmp_path,
        [
            run2_payload,
            _successful_result(),
        ],
        name="run2-rate-limit-retry",
    )
    delays: list[float] = []

    runner = BudgetedClaudeRunner(
        working_directory=tmp_path,
        run_directory=tmp_path / "runs",
        executable=str(fake_claude),
        limits=BudgetLimits(max_total_tokens=1_000_000),
        retry_policy=TransientApiRetryPolicy(
            delays_seconds=(5.0, 15.0, 45.0),
        ),
        sleep_fn=delays.append,
    )

    outcome = runner.run("Retry terminal rate limit with denial history.")

    assert outcome.success is True
    assert outcome.attempt_count == 2
    assert outcome.retry_count > 0
    assert outcome.retry_count == 1
    assert outcome.retry_exhausted is False
    assert outcome.retry_delays_seconds == [5.0]
    assert delays == [5.0]
    assert counter_path.read_text(encoding="utf-8") == "2"


def test_authentication_error_is_not_retried(
    tmp_path: Path,
) -> None:
    fake_claude, counter_path, _ = _write_sequence_fake_claude(
        tmp_path,
        [
            _temporary_api_error(
                error="HTTP 401 Unauthorized: invalid API key",
            )
        ],
        name="authentication-error",
    )
    delays: list[float] = []

    runner = BudgetedClaudeRunner(
        working_directory=tmp_path,
        run_directory=tmp_path / "runs",
        executable=str(fake_claude),
        limits=BudgetLimits(max_total_tokens=10_000),
        sleep_fn=delays.append,
    )

    outcome = runner.run("Do not retry authentication error.")

    assert outcome.success is False
    assert outcome.result.failure_kind == "api_error"
    assert outcome.attempt_count == 1
    assert outcome.retry_count == 0
    assert outcome.retry_exhausted is False
    assert delays == []
    assert counter_path.read_text(encoding="utf-8") == "1"


def test_subscription_error_is_not_retried(
    tmp_path: Path,
) -> None:
    fake_claude, counter_path, _ = _write_sequence_fake_claude(
        tmp_path,
        [
            _temporary_api_error(
                error="modelarts.81019 no valid subscription",
            )
        ],
        name="subscription-error",
    )
    delays: list[float] = []

    runner = BudgetedClaudeRunner(
        working_directory=tmp_path,
        run_directory=tmp_path / "runs",
        executable=str(fake_claude),
        limits=BudgetLimits(max_total_tokens=10_000),
        sleep_fn=delays.append,
    )

    outcome = runner.run("Do not retry subscription error.")

    assert outcome.success is False
    assert outcome.result.failure_kind == "api_subscription_invalid"
    assert outcome.attempt_count == 1
    assert outcome.retry_count == 0
    assert outcome.retry_exhausted is False
    assert delays == []
    assert counter_path.read_text(encoding="utf-8") == "1"


def test_retry_resumes_latest_failed_session(
    tmp_path: Path,
) -> None:
    fake_claude, counter_path, args_path = _write_sequence_fake_claude(
        tmp_path,
        [
            _temporary_api_error(session_id="retry-session"),
            _successful_result(session_id="resumed-success"),
        ],
        name="resume-failed-session",
    )

    runner = BudgetedClaudeRunner(
        working_directory=tmp_path,
        run_directory=tmp_path / "runs",
        executable=str(fake_claude),
        limits=BudgetLimits(max_total_tokens=10_000),
        retry_policy=TransientApiRetryPolicy(
            delays_seconds=(0.0,),
        ),
        sleep_fn=lambda _: None,
    )

    outcome = runner.run("Resume failed session.")

    assert outcome.success is True
    assert outcome.attempt_count == 2
    assert counter_path.read_text(encoding="utf-8") == "2"

    argument_lines = [
        json.loads(line) for line in args_path.read_text(encoding="utf-8").splitlines()
    ]

    assert len(argument_lines) == 2
    assert "retry-session" not in argument_lines[0]
    assert "retry-session" in argument_lines[1]
    assert any("resume" in argument.lower() for argument in argument_lines[1])


def test_budget_exhaustion_stops_before_second_attempt(
    tmp_path: Path,
) -> None:
    fake_claude, counter_path, _ = _write_sequence_fake_claude(
        tmp_path,
        [
            _temporary_api_error(),
            _successful_result(),
        ],
        name="budget-stops-retry",
    )
    delays: list[float] = []

    runner = BudgetedClaudeRunner(
        working_directory=tmp_path,
        run_directory=tmp_path / "runs",
        executable=str(fake_claude),
        limits=BudgetLimits(max_calls=1),
        sleep_fn=delays.append,
    )

    outcome = runner.run("Budget prevents retry.")

    assert outcome.success is False
    assert outcome.result.failure_kind == "budget_exhausted"
    assert outcome.attempt_count == 1
    assert outcome.retry_count == 0
    assert outcome.retry_exhausted is False
    assert outcome.budget_usage.calls == 1
    assert outcome.retry_delays_seconds == []
    assert delays == []
    assert len(outcome.log_paths) == 1
    assert outcome.log_path.exists()
    assert counter_path.read_text(encoding="utf-8") == "1"

    budget_record = json.loads(outcome.log_path.read_text(encoding="utf-8"))
    assert budget_record["metadata"]["api_call_skipped"] is True
    assert budget_record["metadata"]["budget_blocked_before_call"] is True
