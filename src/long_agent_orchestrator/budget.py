from typing import Protocol

from pydantic import BaseModel, Field

from long_agent_orchestrator.harness_backend import Usage


class AttemptUsageSource(Protocol):
    """Structural per-attempt usage facts the ledger records (C10).

    Neutral retype of the historical ``ClaudeRunResult`` parameter: any
    backend attempt result carrying these fields is recordable — the
    adapter's own result objects satisfy it structurally.
    """

    total_cost_usd: float
    input_tokens: int
    output_tokens: int
    duration_seconds: float


class BudgetLimits(BaseModel):
    """单个长期任务允许消耗的最大资源。"""

    max_calls: int | None = Field(default=None, ge=1)
    max_cost_usd: float | None = Field(default=None, gt=0)
    max_input_tokens: int | None = Field(default=None, ge=1)
    max_output_tokens: int | None = Field(default=None, ge=1)
    max_total_tokens: int | None = Field(default=None, ge=1)
    max_runtime_seconds: float | None = Field(default=None, gt=0)


class BudgetUsage(BaseModel):
    """当前任务已累计使用的资源。"""

    calls: int = Field(default=0, ge=0)
    cost_usd: float = Field(default=0.0, ge=0)
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    runtime_seconds: float = Field(default=0.0, ge=0)

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


class BudgetDecision(BaseModel):
    allowed: bool
    reasons: list[str] = Field(default_factory=list)


class BudgetTracker:
    """累计 Claude Code 调用消耗并判断是否还能继续。"""

    def __init__(
        self,
        limits: BudgetLimits,
        usage: BudgetUsage | None = None,
    ) -> None:
        self.limits = limits
        self.usage = usage or BudgetUsage()

    def record(self, result: AttemptUsageSource) -> BudgetUsage:
        self.usage.calls += 1
        self.usage.cost_usd += result.total_cost_usd
        self.usage.input_tokens += result.input_tokens
        self.usage.output_tokens += result.output_tokens
        self.usage.runtime_seconds += result.duration_seconds
        return self.usage

    def record_usage(self, usage: Usage) -> BudgetUsage:
        """Record the normalized per-attempt ``Usage`` exactly once.

        Post-review correction (ADR-0001 §2.2/§2.7): Controller
        accounting consumes the neutral per-attempt measurement, not a
        provider-shaped result object. ``cost_usd`` is None-tolerant.
        """

        self.usage.calls += 1
        self.usage.cost_usd += usage.cost_usd or 0.0
        self.usage.input_tokens += usage.input_tokens
        self.usage.output_tokens += usage.output_tokens
        self.usage.runtime_seconds += usage.runtime_seconds
        return self.usage

    def check(self) -> BudgetDecision:
        reasons: list[str] = []

        self._check_limit(
            reasons,
            "calls",
            self.usage.calls,
            self.limits.max_calls,
        )
        self._check_limit(
            reasons,
            "cost_usd",
            self.usage.cost_usd,
            self.limits.max_cost_usd,
        )
        self._check_limit(
            reasons,
            "input_tokens",
            self.usage.input_tokens,
            self.limits.max_input_tokens,
        )
        self._check_limit(
            reasons,
            "output_tokens",
            self.usage.output_tokens,
            self.limits.max_output_tokens,
        )
        self._check_limit(
            reasons,
            "total_tokens",
            self.usage.total_tokens,
            self.limits.max_total_tokens,
        )
        self._check_limit(
            reasons,
            "runtime_seconds",
            self.usage.runtime_seconds,
            self.limits.max_runtime_seconds,
        )

        return BudgetDecision(
            allowed=not reasons,
            reasons=reasons,
        )

    @staticmethod
    def _check_limit(
        reasons: list[str],
        name: str,
        current: int | float,
        limit: int | float | None,
    ) -> None:
        if limit is not None and current >= limit:
            reasons.append(f"{name} limit reached: {current} >= {limit}")


EFFECT_FIRST_LIMITS = BudgetLimits(
    max_total_tokens=1_000_000_000,
)
