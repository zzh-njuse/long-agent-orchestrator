from dataclasses import dataclass

from long_agent_orchestrator.budgeted_claude_runner import (
    BudgetedClaudeRunner,
)


@dataclass(frozen=True)
class TaskRuntimeContext:
    """单次 LangGraph 运行需要的不可持久化依赖。"""

    runner: BudgetedClaudeRunner
