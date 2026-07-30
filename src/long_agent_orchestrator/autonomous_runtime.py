from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class AutonomousInvocationContext:
    """不可持久化的单次自主 Claude 调用依赖。

    该对象只保存一个自主任务运行期间稳定的外部依赖，不包含
    AutonomousState，也不承担状态转换或业务决策。
    """

    task_directory: Path
    repository_path: Path
    claude_executable: str

    @property
    def logs_directory(self) -> Path:
        """返回当前自主任务的 Claude 调用日志目录。"""
        return self.task_directory / "logs"
