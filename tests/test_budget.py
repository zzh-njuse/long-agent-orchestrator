from long_agent_orchestrator.backends.claude.process import (
    ClaudeRunResult,
)
from long_agent_orchestrator.budget import (
    EFFECT_FIRST_LIMITS,
    BudgetLimits,
    BudgetTracker,
    BudgetUsage,
)


def make_result(
    *,
    cost: float = 0.1,
    input_tokens: int = 100,
    output_tokens: int = 20,
    duration: float = 2,
) -> ClaudeRunResult:
    return ClaudeRunResult(
        exit_code=0,
        duration_seconds=duration,
        is_error=False,
        terminal_reason="completed",
        total_cost_usd=cost,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
    )


def test_budget_tracker_records_usage() -> None:
    tracker = BudgetTracker(BudgetLimits(max_calls=5))

    usage = tracker.record(make_result())

    assert usage.calls == 1
    assert usage.cost_usd == 0.1
    assert usage.input_tokens == 100
    assert usage.output_tokens == 20
    assert usage.runtime_seconds == 2


def test_budget_allows_execution_below_limits() -> None:
    tracker = BudgetTracker(
        BudgetLimits(
            max_calls=5,
            max_cost_usd=1,
            max_input_tokens=1000,
        )
    )

    tracker.record(make_result())

    decision = tracker.check()

    assert decision.allowed is True
    assert decision.reasons == []


def test_budget_blocks_execution_at_limit() -> None:
    tracker = BudgetTracker(
        BudgetLimits(
            max_calls=2,
            max_cost_usd=0.2,
        ),
        usage=BudgetUsage(
            calls=2,
            cost_usd=0.2,
        ),
    )

    decision = tracker.check()

    assert decision.allowed is False
    assert len(decision.reasons) == 2


def test_failed_call_still_consumes_budget() -> None:
    tracker = BudgetTracker(BudgetLimits(max_calls=1))

    failed_result = ClaudeRunResult(
        exit_code=1,
        duration_seconds=3,
        is_error=True,
        terminal_reason="api_error",
        total_cost_usd=0.05,
        input_tokens=50,
    )

    tracker.record(failed_result)

    decision = tracker.check()

    assert tracker.usage.calls == 1
    assert tracker.usage.cost_usd == 0.05
    assert decision.allowed is False


def test_effect_first_limits_only_cap_total_tokens() -> None:

    assert EFFECT_FIRST_LIMITS.max_total_tokens == 1_000_000_000
    assert EFFECT_FIRST_LIMITS.max_calls is None
    assert EFFECT_FIRST_LIMITS.max_cost_usd is None
    assert EFFECT_FIRST_LIMITS.max_runtime_seconds is None


def test_budget_blocks_at_total_token_limit() -> None:
    tracker = BudgetTracker(
        BudgetLimits(max_total_tokens=1_000),
        usage=BudgetUsage(
            input_tokens=800,
            output_tokens=200,
        ),
    )

    decision = tracker.check()

    assert tracker.usage.total_tokens == 1_000
    assert decision.allowed is False
    assert decision.reasons == ["total_tokens limit reached: 1000 >= 1000"]


def test_budget_allows_usage_below_total_token_limit() -> None:
    tracker = BudgetTracker(
        BudgetLimits(max_total_tokens=1_000),
        usage=BudgetUsage(
            input_tokens=700,
            output_tokens=200,
        ),
    )

    decision = tracker.check()

    assert tracker.usage.total_tokens == 900
    assert decision.allowed is True
