import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol
from uuid import uuid4


class RunResultPayload(Protocol):
    """Structural payload contract for one logged attempt (C11).

    Neutral retype of the historical ``ClaudeRunResult`` parameter: the
    logger serializes whatever per-attempt result model the caller
    holds — the adapter's runner result and the invoker's synthesized
    refusal record both satisfy it, keeping the run-log artifact bytes
    unchanged.
    """

    def model_dump(
        self,
        *,
        mode: str = "python",
    ) -> dict[str, Any]: ...


class RunLogger:
    """将每次后端执行尝试写入独立 JSON 文件。"""

    def __init__(self, run_directory: Path) -> None:
        self.run_directory = run_directory.resolve()
        self.run_directory.mkdir(parents=True, exist_ok=True)

    def allocate_run(self) -> tuple[str, datetime, Path, Path]:
        """Pre-allocate a run identifier and its log paths.

        Streaming writes the event NDJSON while the Claude process is still
        running, so both paths must be known before the call starts.  The
        normalized final JSON log and the raw event log share one run id:

            logs/<timestamp>_<run_id>.json
            logs/<timestamp>_<run_id>.events.ndjson
        """

        created_at = datetime.now(UTC)
        run_id = uuid4().hex
        base = f"{created_at:%Y%m%dT%H%M%S.%fZ}_{run_id}"
        json_path = self.run_directory / f"{base}.json"
        events_path = self.run_directory / f"{base}.events.ndjson"
        return run_id, created_at, json_path, events_path

    def log(
        self,
        *,
        prompt: str,
        result: RunResultPayload,
        task_id: str | None = None,
        node_name: str | None = None,
        metadata: dict[str, object] | None = None,
        run_id: str | None = None,
        created_at: datetime | None = None,
    ) -> Path:
        if created_at is None:
            created_at = datetime.now(UTC)
        if run_id is None:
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
