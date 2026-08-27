import json
from pathlib import Path

from long_agent_orchestrator.backends.claude.process import ClaudeRunner

GIT_CHECK_SCHEMA = {
    "type": "object",
    "properties": {
        "status": {
            "type": "string",
            "enum": ["ok", "error"],
        },
        "is_git_repo": {
            "type": "boolean",
        },
        "working_directory": {
            "type": "string",
        },
        "check_method": {
            "type": "string",
        },
    },
    "required": [
        "status",
        "is_git_repo",
        "working_directory",
        "check_method",
    ],
    "additionalProperties": False,
}


def main() -> None:
    project_path = Path.cwd()

    runner = ClaudeRunner(
        working_directory=project_path,
        timeout_seconds=120,
    )

    result = runner.run(
        (
            "使用 Bash 命令 git rev-parse --is-inside-work-tree "
            "检查当前目录是否为 Git 仓库。"
            "不要修改任何文件。按照指定 Schema 返回检查结果。"
        ),
        json_schema=GIT_CHECK_SCHEMA,
        max_turns=5,
    )

    summary = {
        "success": result.success,
        "exit_code": result.exit_code,
        "timed_out": result.timed_out,
        "terminal_reason": result.terminal_reason,
        "subtype": result.subtype,
        "session_id": result.session_id,
        "num_turns": result.num_turns,
        "duration_seconds": round(result.duration_seconds, 2),
        "structured_output": result.structured_output,
        "errors": result.errors,
        "stderr": result.stderr,
    }

    print(json.dumps(summary, ensure_ascii=False, indent=2))

    if not result.success:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
