"""共享 Fake Claude 脚本辅助逻辑。

所有代表成功阶段的 Fake Claude 必须创建或更新
docs/agent/STAGE_RESULT.json。

Fake 脚本从收到的 Prompt 中解析：
  Expected stage_number: N

写入合法 JSON 作为阶段完成的事实来源。
"""

import json
from pathlib import Path

from long_agent_orchestrator.autonomous_state import (
    STAGE_COMPLETE_MARKER,
    TASK_COMPLETE_MARKER,
)


# ══════════════════════════════════════════════════════════════════
# STAGE_RESULT.json 写入逻辑（嵌入 bash 脚本）
# ══════════════════════════════════════════════════════════════════


def stage_result_write_bash(
    *,
    outcome: str = "stage_complete",
    stage_number: str = "PARSED",
    human_request: dict | None = None,
) -> str:
    """生成写入 docs/agent/STAGE_RESULT.json 的 bash 代码。

    Args:
        outcome: "stage_complete" 或 "task_complete"
        stage_number: "PARSED" 表示从 argv 动态解析，否则用固定值
        human_request: 人工决策三字段 dict，None 表示 null
    """
    if stage_number == "PARSED":
        # 从 argv 中解析 Expected stage_number: N
        stage_number_bash = (
            '$(echo " $* " | grep -oP "Expected stage_number:\\s*\\K[0-9]+" || echo 1)'
        )
    else:
        stage_number_bash = str(stage_number)

    if human_request is None:
        json_template = json.dumps(
            {
                "schema_version": 1,
                "stage_number": 0,  # placeholder
                "outcome": outcome,
                "summary": "Fake stage result",
                "verification": {"passed": True, "commands": []},
                "human_request": None,
            },
            ensure_ascii=False,
            indent=2,
        )
    else:
        json_template = json.dumps(
            {
                "schema_version": 1,
                "stage_number": 0,  # placeholder
                "outcome": outcome,
                "summary": "Fake stage result",
                "verification": {"passed": True, "commands": []},
                "human_request": human_request,
            },
            ensure_ascii=False,
            indent=2,
        )

    # 替换 placeholder 为 bash 变量标记
    json_template = json_template.replace(
        '"stage_number": 0',
        '"stage_number": __STAGE_NUM__',
    )

    return f"""mkdir -p docs/agent
STAGE_NUM={stage_number_bash}
cat > docs/agent/STAGE_RESULT.json <<STAGEJSON
{json_template}
STAGEJSON
# Replace __STAGE_NUM__ placeholder with actual value
sed -i "s/__STAGE_NUM__/$STAGE_NUM/g" docs/agent/STAGE_RESULT.json"""


# ══════════════════════════════════════════════════════════════════
# HANDOFF.md 更新逻辑（嵌入 bash 脚本）
# ══════════════════════════════════════════════════════════════════


def handoff_write_bash(
    *,
    human_decision: str = "Question: None\nRecommendation: None\nFallback: None",
    counter_file: Path | None = None,
) -> str:
    """生成更新 HANDOFF.md 的 bash 代码。

    Args:
        human_decision: Human decision 三字段文本
        counter_file: 如果提供，使用调用计数器使每次写入不同
    """
    if counter_file is not None:
        counter_init = f"""if [ ! -f "{counter_file}" ]; then
    echo "0" > "{counter_file}"
fi
COUNT=$(($(cat "{counter_file}") + 1))
echo "$COUNT" > "{counter_file}" """
        timestamp = "2026-07-25T00:0$COUNT:00+00:00"
    else:
        counter_init = "COUNT=1"
        timestamp = "2026-07-25T00:00:00+00:00"

    return f"""{counter_init}
mkdir -p docs/agent
cat > docs/agent/HANDOFF.md <<HANDOFF
# Handoff

## Overall progress
Task completed successfully (call $COUNT).

## Completed this stage
All work done (call $COUNT).

## Current architecture
Implementation complete (call $COUNT).

## Verification
All tests pass (call $COUNT).

## Known issues
None.

## Next actions
None.

## Human decision
{human_decision}

---
_Updated: {timestamp}_
HANDOFF"""


# ══════════════════════════════════════════════════════════════════
# 标准 Claude JSON 响应
# ══════════════════════════════════════════════════════════════════


def claude_json_response(
    *,
    session_id: str = "fake-session",
    is_error: bool = False,
    terminal_reason: str = "completed",
    subtype: str = "success",
    num_turns: int = 1,
    total_cost_usd: float = 0.1,
    input_tokens: int = 500,
    output_tokens: int = 100,
    result_text: str = "Done",
    errors: list[str] | None = None,
) -> str:
    """生成 Claude CLI JSON 响应的 heredoc。"""
    errors_json = json.dumps(errors or [])
    return f"""cat <<'JSON'
{{
  "is_error": {json.dumps(is_error)},
  "terminal_reason": {json.dumps(terminal_reason)},
  "subtype": {json.dumps(subtype)},
  "session_id": {json.dumps(session_id)},
  "num_turns": {num_turns},
  "total_cost_usd": {total_cost_usd},
  "usage": {{
    "input_tokens": {input_tokens},
    "output_tokens": {output_tokens}
  }},
  "result": {json.dumps(result_text)},
  "errors": {errors_json}
}}
JSON"""


def write_fake_script(
    script_path: Path,
    content: str,
) -> Path:
    """写入 fake Claude 脚本并设置可执行权限。"""
    script_path.write_text(f"#!/usr/bin/env bash\n{content}", encoding="utf-8")
    script_path.chmod(0o755)
    return script_path
