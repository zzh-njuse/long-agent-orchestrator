import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from long_agent_orchestrator.claude_runner import ClaudeRunResult


class RunLogger:
    """将每次 Claude Code 调用写入独立 JSON 文件。"""

    def __init__(self, run_directory: Path) -> None:
        self.run_directory = run_directory.resolve()
        self.run_directory.mkdir(parents=True, exist_ok=True)

    def log(
        self,
        *,
        prompt: str,
        result: ClaudeRunResult,
        task_id: str | None = None,
        node_name: str | None = None,
        metadata: dict[str, object] | None = None,
    ) -> Path:
        created_at = datetime.now(UTC)
        run_id = uuid4().hex

        record = {
            "schema_version": 1,
            "run_id": run_id,
            "created_at_utc": created_at.isoformat(),
            "task_id": task_id,
            "node_name": node_name,
            "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
            "prompt_characters": len(prompt),
            "metadata": metadata or {},
            "result": result.model_dump(mode="json"),
        }

        filename = f"{created_at:%Y%m%dT%H%M%S.%fZ}_{run_id}.json"
        target_path = self.run_directory / filename
        temporary_path = target_path.with_suffix(".json.tmp")

        temporary_path.write_text(
            json.dumps(record, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

        os.replace(temporary_path, target_path)
        return target_path
