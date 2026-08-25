"""结构化阶段结果数据模型与持久化。

提供：
- HumanRequest / TypedHumanRequest / VerificationResult /
  StageResultDocument 数据结构
- 严格 Schema 验证（无未知字段、无自由文本推断）
- STAGE_RESULT.json 的原子读写
- 快照辅助：判断阶段结果文件是否由本阶段更新

human_request 是两种形状的严格并集（二选一，不得混用）：
- 遗留三字符串字段（question / recommendation / fallback），保持祖父豁免；
- 能力驱动类型化请求（D2 裁决，2026-08-25）：``request_schema`` +
  注册表内 ``kind`` + 仅展示 ``question`` + 封闭 ``options`` +
  ``fallback_option_id``（见 decision_capability.py）。
"""

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from long_agent_orchestrator.decision_capability import (
    DECISION_KIND_REGISTRY,
    REQUEST_SCHEMA_CAPABILITY_V1,
)

# ══════════════════════════════════════════════════════════════════
# 常量
# ══════════════════════════════════════════════════════════════════

SCHEMA_VERSION = 1

_ALLOWED_OUTCOMES = frozenset({"stage_complete", "task_complete"})

_AGENT_DIR = Path("docs") / "agent"

_STAGE_RESULT_FILENAME = "STAGE_RESULT.json"

# 已知的顶层字段
_TOP_LEVEL_KEYS = frozenset({
    "schema_version",
    "stage_number",
    "outcome",
    "summary",
    "verification",
    "human_request",
})

# verification 的已知字段
_VERIFICATION_KEYS = frozenset({"passed", "commands"})

# human_request（遗留形状）的已知字段
_HUMAN_REQUEST_KEYS = frozenset({"question", "recommendation", "fallback"})

# human_request（能力驱动类型化形状，D2 裁决 2026-08-25）的已知字段
_TYPED_HUMAN_REQUEST_KEYS = frozenset(
    {"request_schema", "kind", "question", "options", "fallback_option_id"}
)

# 类型化请求中每个候选选项的已知字段
_TYPED_OPTION_KEYS = frozenset({"id", "summary"})


# ══════════════════════════════════════════════════════════════════
# 自定义异常
# ══════════════════════════════════════════════════════════════════


class StageResultSchemaError(ValueError):
    """STAGE_RESULT.json 的 Schema 验证失败。"""


class StageResultJsonError(ValueError):
    """STAGE_RESULT.json 的 JSON 解析失败。"""


# ══════════════════════════════════════════════════════════════════
# 数据结构
# ══════════════════════════════════════════════════════════════════


@dataclass(frozen=True)
class HumanRequest:
    """人工决策请求的三字段（遗留形状，祖父豁免）。"""

    question: str
    recommendation: str
    fallback: str


@dataclass(frozen=True)
class TypedDecisionOption:
    """类型化决策请求的一个封闭候选选项。"""

    id: str
    summary: str


@dataclass(frozen=True)
class TypedHumanRequest:
    """能力驱动类型化决策请求（D2 裁决，2026-08-25）。

    结构性证明：本形状只能携带类型 id、仅展示文本、封闭选项与兜底选项
    id——没有任何字段能表达对用户自有语义的修改；选项集封闭即"所有候选
    答案保持目标"自动成立。``kind`` 必须在 ``DECISION_KIND_REGISTRY`` 内。
    """

    request_schema: str
    kind: str
    question: str
    options: tuple[TypedDecisionOption, ...]
    fallback_option_id: str


@dataclass(frozen=True)
class VerificationResult:
    """验证结果。"""

    passed: bool
    commands: list[str]


@dataclass(frozen=True)
class StageResultDocument:
    """结构化阶段结果文档。"""

    schema_version: int
    stage_number: int
    outcome: str
    summary: str
    verification: VerificationResult
    human_request: HumanRequest | TypedHumanRequest | None


# ══════════════════════════════════════════════════════════════════
# 严格验证
# ══════════════════════════════════════════════════════════════════


def _validate_human_request(data: object) -> HumanRequest | TypedHumanRequest:
    """验证 human_request 子对象（遗留与类型化两种形状的严格并集）。"""
    if not isinstance(data, dict):
        raise StageResultSchemaError(
            f"human_request must be a JSON object, got {type(data).__name__}"
        )

    if "request_schema" in data:
        return _validate_typed_human_request(data)

    unknown = set(data.keys()) - _HUMAN_REQUEST_KEYS
    if unknown:
        raise StageResultSchemaError(
            f"human_request contains unknown fields: {', '.join(sorted(unknown))}"
        )

    for field in ("question", "recommendation", "fallback"):
        value = data.get(field)
        if not isinstance(value, str):
            raise StageResultSchemaError(
                f"human_request.{field} must be a string, "
                f"got {type(value).__name__}"
            )
        if not value.strip():
            raise StageResultSchemaError(
                f"human_request.{field} must be a non-empty string "
                f"after stripping whitespace"
            )

    return HumanRequest(
        question=data["question"],
        recommendation=data["recommendation"],
        fallback=data["fallback"],
    )


def _require_nonempty_str(data: dict[str, object], field: str) -> str:
    """读取去空白后非空的字符串字段，否则抛 Schema 错误。"""
    value = data.get(field)
    if not isinstance(value, str):
        raise StageResultSchemaError(
            f"{field} must be a string, got {type(value).__name__}"
        )
    if not value.strip():
        raise StageResultSchemaError(
            f"{field} must be a non-empty string after stripping whitespace"
        )
    return value


def _validate_typed_human_request(data: dict[str, object]) -> TypedHumanRequest:
    """验证能力驱动类型化 human_request（D2 裁决，2026-08-25）。

    规则：
    1. 不得包含未知字段（与遗留字段混用即未知字段）。
    2. request_schema 必须严格等于 ``capability_v1``。
    3. kind 必须在 ``DECISION_KIND_REGISTRY`` 内（注册表外不可表达）。
    4. question 是仅展示文本，去空白后非空。
    5. options 非空；每项只含 id/summary；id 去空白后非空且互不重复；
       summary 去空白后非空。
    6. fallback_option_id 必须是某个选项 id（兜底必为候选之一）。
    """
    unknown = set(data.keys()) - _TYPED_HUMAN_REQUEST_KEYS
    if unknown:
        raise StageResultSchemaError(
            "human_request contains unknown fields: "
            f"{', '.join(sorted(unknown))}"
        )

    request_schema = data.get("request_schema")
    if request_schema != REQUEST_SCHEMA_CAPABILITY_V1:
        raise StageResultSchemaError(
            "human_request.request_schema must be "
            f"'{REQUEST_SCHEMA_CAPABILITY_V1}', got {request_schema!r}"
        )

    kind = data.get("kind")
    if not isinstance(kind, str) or kind not in DECISION_KIND_REGISTRY:
        raise StageResultSchemaError(
            "human_request.kind must be a registered decision kind "
            f"({', '.join(sorted(DECISION_KIND_REGISTRY))}), got {kind!r}"
        )

    question = _require_nonempty_str(data, "question")

    raw_options = data.get("options")
    if not isinstance(raw_options, list) or not raw_options:
        raise StageResultSchemaError(
            "human_request.options must be a non-empty list, "
            f"got {type(raw_options).__name__}"
        )

    options: list[TypedDecisionOption] = []
    seen_ids: set[str] = set()
    for index, raw_option in enumerate(raw_options):
        if not isinstance(raw_option, dict):
            raise StageResultSchemaError(
                f"human_request.options[{index}] must be a JSON object, "
                f"got {type(raw_option).__name__}"
            )
        option_unknown = set(raw_option.keys()) - _TYPED_OPTION_KEYS
        if option_unknown:
            raise StageResultSchemaError(
                f"human_request.options[{index}] contains unknown fields: "
                f"{', '.join(sorted(option_unknown))}"
            )
        option_id = raw_option.get("id")
        if not isinstance(option_id, str) or not option_id.strip():
            raise StageResultSchemaError(
                f"human_request.options[{index}].id must be a non-empty "
                "string after stripping whitespace"
            )
        if option_id in seen_ids:
            raise StageResultSchemaError(
                f"human_request.options[{index}].id duplicates "
                f"{option_id!r}; option ids must be unique"
            )
        seen_ids.add(option_id)
        summary = raw_option.get("summary")
        if not isinstance(summary, str) or not summary.strip():
            raise StageResultSchemaError(
                f"human_request.options[{index}].summary must be a "
                "non-empty string after stripping whitespace"
            )
        options.append(TypedDecisionOption(id=option_id, summary=summary))

    fallback_option_id = data.get("fallback_option_id")
    if (
        not isinstance(fallback_option_id, str)
        or fallback_option_id not in seen_ids
    ):
        raise StageResultSchemaError(
            "human_request.fallback_option_id must name one of the option "
            f"ids, got {fallback_option_id!r}"
        )

    return TypedHumanRequest(
        request_schema=REQUEST_SCHEMA_CAPABILITY_V1,
        kind=kind,
        question=question,
        options=tuple(options),
        fallback_option_id=fallback_option_id,
    )


def _validate_verification(data: object) -> VerificationResult:
    """验证 verification 子对象。"""
    if not isinstance(data, dict):
        raise StageResultSchemaError(
            f"verification must be a JSON object, got {type(data).__name__}"
        )

    unknown = set(data.keys()) - _VERIFICATION_KEYS
    if unknown:
        raise StageResultSchemaError(
            f"verification contains unknown fields: {', '.join(sorted(unknown))}"
        )

    passed = data.get("passed")
    if not isinstance(passed, bool):
        raise StageResultSchemaError(
            f"verification.passed must be bool, got {type(passed).__name__}"
        )

    commands = data.get("commands")
    if not isinstance(commands, list):
        raise StageResultSchemaError(
            f"verification.commands must be a list, "
            f"got {type(commands).__name__}"
        )

    for i, cmd in enumerate(commands):
        if not isinstance(cmd, str):
            raise StageResultSchemaError(
                f"verification.commands[{i}] must be a string, "
                f"got {type(cmd).__name__}"
            )
        if not cmd:
            raise StageResultSchemaError(
                f"verification.commands[{i}] must be a non-empty string"
            )

    return VerificationResult(passed=passed, commands=commands)


def validate_stage_result_document(data: dict[str, object]) -> StageResultDocument:
    """严格验证 StageResultDocument 的 JSON 字典表示。

    规则：
    1. schema_version 必须严格等于 1。
    2. stage_number 必须是正整数，bool 不算整数。
    3. outcome 只能是 stage_complete 或 task_complete。
    4. summary 必须是去除首尾空白后仍非空的字符串。
    5. verification.passed 必须是 bool。
    6. verification.commands 必须是 list[str]。
    7. commands 中每项必须是非空字符串。
    8. human_request 为 null 或合法对象（遗留三字段形状或能力驱动
       类型化形状，二选一，见 _validate_human_request）。
    9. 遗留形状：question、recommendation、fallback 必须是非空字符串；
       类型化形状：kind 必须在决策能力注册表内，options 封闭非空、
       id 唯一，fallback_option_id 必为候选之一（D2 裁决，2026-08-25）。
    10. task_complete 时 human_request 必须为 null。
    11. human_request 非 null 时 outcome 必须为 stage_complete。
    12. JSON 对象不得包含未知字段，包括嵌套对象。
    13. 不允许依靠自由文本、Marker 或正则推断任何字段。
    """
    # ── 未知顶层字段 ──
    unknown = set(data.keys()) - _TOP_LEVEL_KEYS
    if unknown:
        raise StageResultSchemaError(
            f"Unknown top-level fields: {', '.join(sorted(unknown))}"
        )

    # ── schema_version ──
    sv = data.get("schema_version")
    if type(sv) is not int or sv != SCHEMA_VERSION:
        raise StageResultSchemaError(
            f"schema_version must be integer {SCHEMA_VERSION}, got {sv!r}"
        )

    # ── stage_number ──
    sn = data.get("stage_number")
    # bool 是 int 的子类，必须显式排除
    if isinstance(sn, bool) or not isinstance(sn, int):
        raise StageResultSchemaError(
            f"stage_number must be a positive integer, got {sn!r}"
        )
    if sn <= 0:
        raise StageResultSchemaError(
            f"stage_number must be a positive integer, got {sn}"
        )

    # ── outcome ──
    outcome = data.get("outcome")
    if outcome not in _ALLOWED_OUTCOMES:
        raise StageResultSchemaError(
            f"outcome must be one of {sorted(_ALLOWED_OUTCOMES)}, "
            f"got {outcome!r}"
        )

    # ── summary ──
    summary = data.get("summary")
    if not isinstance(summary, str):
        raise StageResultSchemaError(
            f"summary must be a string, got {type(summary).__name__}"
        )
    if not summary.strip():
        raise StageResultSchemaError(
            "summary must be a non-empty string after stripping whitespace"
        )

    # ── verification ──
    verification_data = data.get("verification")
    verification = _validate_verification(verification_data)

    # ── human_request ──
    hr_data = data.get("human_request")
    if hr_data is None:
        human_request = None
    else:
        human_request = _validate_human_request(hr_data)

    # ── 交叉约束 ──
    if outcome == "task_complete" and human_request is not None:
        raise StageResultSchemaError(
            "human_request must be null when outcome is task_complete"
        )

    if human_request is not None and outcome != "stage_complete":
        raise StageResultSchemaError(
            f"outcome must be stage_complete when human_request is present, "
            f"got {outcome!r}"
        )

    return StageResultDocument(
        schema_version=sv,
        stage_number=sn,
        outcome=outcome,
        summary=summary,
        verification=verification,
        human_request=human_request,
    )


# ══════════════════════════════════════════════════════════════════
# 文件路径
# ══════════════════════════════════════════════════════════════════


def stage_result_path(repository_path: Path) -> Path:
    """返回 STAGE_RESULT.json 的完整路径。"""
    return repository_path / _AGENT_DIR / _STAGE_RESULT_FILENAME


# ══════════════════════════════════════════════════════════════════
# 序列化
# ══════════════════════════════════════════════════════════════════


def _document_to_dict(doc: StageResultDocument) -> dict[str, object]:
    """将 StageResultDocument 转为 JSON 可序列化字典。"""
    result: dict[str, object] = {
        "schema_version": doc.schema_version,
        "stage_number": doc.stage_number,
        "outcome": doc.outcome,
        "summary": doc.summary,
        "verification": {
            "passed": doc.verification.passed,
            "commands": doc.verification.commands,
        },
        "human_request": None,
    }

    human_request = doc.human_request
    if isinstance(human_request, TypedHumanRequest):
        result["human_request"] = {
            "request_schema": human_request.request_schema,
            "kind": human_request.kind,
            "question": human_request.question,
            "options": [
                {"id": option.id, "summary": option.summary}
                for option in human_request.options
            ],
            "fallback_option_id": human_request.fallback_option_id,
        }
    elif human_request is not None:
        result["human_request"] = {
            "question": human_request.question,
            "recommendation": human_request.recommendation,
            "fallback": human_request.fallback,
        }

    return result


# ══════════════════════════════════════════════════════════════════
# 文件操作
# ══════════════════════════════════════════════════════════════════


def save_stage_result(
    repository_path: Path,
    document: StageResultDocument,
) -> Path:
    """原子写入 STAGE_RESULT.json。

    使用临时文件 + os.replace 实现原子写入。
    UTF-8 编码，indent=2，文件末尾有换行。
    """
    target = stage_result_path(repository_path)
    target.parent.mkdir(parents=True, exist_ok=True)

    payload = _document_to_dict(document)
    encoded = json.dumps(payload, ensure_ascii=False, indent=2)
    # 确保文件末尾有换行
    if not encoded.endswith("\n"):
        encoded += "\n"

    fd, tmp_path = tempfile.mkstemp(
        dir=target.parent,
        prefix=".stage-result-",
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(encoded)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, str(target))
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise

    return target


def load_stage_result(
    repository_path: Path,
    *,
    expected_stage_number: int | None = None,
) -> StageResultDocument:
    """从磁盘读取并严格验证 STAGE_RESULT.json。

    Args:
        repository_path: 目标仓库路径。
        expected_stage_number: 期望的 stage_number，不匹配时失败。
            None 表示不检查。

    Returns:
        验证通过的 StageResultDocument。

    Raises:
        FileNotFoundError: 文件不存在。
        StageResultJsonError: JSON 解析失败。
        StageResultSchemaError: Schema 验证失败。
    """
    path = stage_result_path(repository_path)

    if not path.is_file():
        raise FileNotFoundError(
            f"STAGE_RESULT.json not found: {path}"
        )

    text = path.read_text(encoding="utf-8")

    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise StageResultJsonError(
            f"Invalid JSON in STAGE_RESULT.json: {exc}"
        ) from exc

    if not isinstance(data, dict):
        raise StageResultJsonError(
            f"STAGE_RESULT.json must be a JSON object, "
            f"got {type(data).__name__}"
        )

    doc = validate_stage_result_document(data)

    if expected_stage_number is not None:
        if doc.stage_number != expected_stage_number:
            raise StageResultSchemaError(
                f"stage_number mismatch: expected {expected_stage_number}, "
                f"got {doc.stage_number}"
            )

    return doc


# ══════════════════════════════════════════════════════════════════
# 快照辅助
# ══════════════════════════════════════════════════════════════════


@dataclass(frozen=True)
class StageResultSnapshot:
    """阶段开始前 STAGE_RESULT.json 的快照。

    用于判断阶段结果文件是否由本阶段更新。

    更新判定规则：
    - 开始前不存在、结束后存在：已更新
    - 内容字节发生变化：已更新
    - 内容完全相同：未更新
    - 开始前存在、结束后被删除：未更新（返回 False）
    """

    existed: bool
    content: bytes | None


def take_stage_result_snapshot(repository_path: Path) -> StageResultSnapshot:
    """阶段开始前读取 STAGE_RESULT.json 的快照。

    文件不存在时 existed=False, content=None。
    """
    path = stage_result_path(repository_path)

    if not path.is_file():
        return StageResultSnapshot(existed=False, content=None)

    return StageResultSnapshot(existed=True, content=path.read_bytes())


def stage_result_was_updated(
    repository_path: Path,
    snapshot: StageResultSnapshot,
) -> bool:
    """判断 STAGE_RESULT.json 是否由本阶段更新。

    规则：
    - 开始前不存在、结束后存在：已更新 → True
    - 内容字节发生变化：已更新 → True
    - 内容完全相同：未更新 → False
    - 开始前存在、结束后被删除：未更新 → False
    """
    path = stage_result_path(repository_path)
    exists_now = path.is_file()

    if not snapshot.existed:
        # 开始前不存在
        return exists_now

    # 开始前存在
    if not exists_now:
        # 结束后被删除 → 未更新
        return False

    current_content = path.read_bytes()

    if snapshot.content is None:
        # 开始前存在但无法读取内容（不应发生），保守判定为已更新
        return True

    return current_content != snapshot.content
