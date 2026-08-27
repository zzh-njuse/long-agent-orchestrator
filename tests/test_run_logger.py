import hashlib
import json
from pathlib import Path

from long_agent_orchestrator.backends.claude.process import (
    ClaudeRunResult,
)
from long_agent_orchestrator.run_logger import RunLogger


def test_run_logger_writes_json_record(tmp_path: Path) -> None:
    prompt = "检查当前 Git 仓库。"

    result = ClaudeRunResult(
        exit_code=0,
        duration_seconds=1.25,
        is_error=False,
        terminal_reason="completed",
        subtype="success",
        session_id="test-session",
        num_turns=2,
        structured_output={"status": "ok"},
    )

    logger = RunLogger(tmp_path)

    log_path = logger.log(
        prompt=prompt,
        result=result,
        task_id="task-001",
        node_name="inspect",
        metadata={"attempt": 1},
    )

    assert log_path.exists()
    assert not list(tmp_path.glob("*.tmp"))

    record = json.loads(log_path.read_text(encoding="utf-8"))

    assert record["schema_version"] == 1
    assert record["task_id"] == "task-001"
    assert record["node_name"] == "inspect"
    assert record["prompt_characters"] == len(prompt)
    assert record["prompt_sha256"] == hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    assert record["metadata"] == {"attempt": 1}
    assert record["result"]["session_id"] == "test-session"
    assert record["result"]["terminal_reason"] == "completed"
