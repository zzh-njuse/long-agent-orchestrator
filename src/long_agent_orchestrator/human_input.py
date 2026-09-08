"""可选人工决策基础设施。

提供：
- HumanDecision / PendingHumanInput / HumanResponse 数据结构
- 从 HANDOFF.md 读取人工决策（复用 handoff_docs 的解析逻辑）
- pending-human-input.json / human-response.json 的原子读写
- human-input.lock 独立小锁
- wait_for_human_response() 轮询等待函数
"""

import fcntl
import json
import os
import tempfile
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, cast

from long_agent_orchestrator.decision_capability import (
    AUTHORITY_CONTROLLER_SEPARATED,
    DECISION_KIND_REGISTRY,
    REQUEST_SCHEMA_CAPABILITY_V1,
)
from long_agent_orchestrator.handoff_docs import (
    _extract_h2_sections,
    handoff_md_path,
)

# ══════════════════════════════════════════════════════════════════
# 数据结构
# ══════════════════════════════════════════════════════════════════


HumanInputType = Literal[
    "stage_decision",
    "plan_revision",
    "initial_plan_approval",
]


@dataclass(frozen=True)
class HumanDecision:
    """HANDOFF.md 中 Human decision 段的三字段。"""

    question: str
    recommendation: str
    fallback: str


@dataclass(frozen=True)
class TypedDecisionOption:
    """闭合选项集中的一個选项（typed 决策请求，D2 裁决）。"""

    id: str
    summary: str


@dataclass(frozen=True)
class TypedDecisionPayload:
    """随 pending 持久化的 capability-driven 决策载荷（D2 裁决）。

    只由 Controller 验证缝（``human_input_runtime.create_pending_for_stage``
    的 typed 分支）写入：注册类型 + 展示性文案 + 闭合选项集 + 兜底选项 id +
    权威标记。载荷的存在本身即权威标记——封闭注册表的成员资格就是
    "问题/所有选项/兜底保持用户自有语义"的结构性证明；``authority_validation``
    字段只是把该裁决记录在案，读取时重新校验。
    """

    request_schema: str
    kind: str
    options: tuple[TypedDecisionOption, ...]
    fallback_option_id: str
    authority_validation: str


@dataclass(frozen=True)
class PendingHumanInput:
    """待人工回答的请求，持久化到 pending-human-input.json。

    ``typed_decision`` 是 2.4 Step B 的附加式扩展：旧记录没有该字段，
    读取时缺省为 None；legacy 请求永远不携带它，序列化逐字节不变。
    """

    schema_version: int
    request_id: str
    task_id: str
    question: str
    recommendation: str
    fallback: str
    created_at: str
    deadline: str | None
    stage_number: int
    input_type: HumanInputType = "stage_decision"
    typed_decision: TypedDecisionPayload | None = None


@dataclass(frozen=True)
class HumanResponse:
    """人工回答，持久化到 human-response.json。"""

    schema_version: int
    request_id: str
    task_id: str
    message: str
    created_at: str


# ══════════════════════════════════════════════════════════════════
# 从 HANDOFF.md 读取人工决策
# ══════════════════════════════════════════════════════════════════

_HUMAN_DECISION_FIELDS = ("Question", "Recommendation", "Fallback")
_PENDING_SCHEMA_VERSION = 1
_RESPONSE_SCHEMA_VERSION = 1
_VALID_INPUT_TYPES = frozenset(
    {
        "stage_decision",
        "plan_revision",
        "initial_plan_approval",
    }
)


def _require_int_field(
    data: dict[str, object],
    field_name: str,
    source_name: str,
) -> int:
    """读取并验证 JSON 中的整数类型字段。"""
    value = data.get(field_name)
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(
            f"{source_name} field {field_name!r} must be an integer, "
            f"got {value!r}"
        )
    return value


def _is_none_value(value: str) -> bool:
    """判断字段值是否表示 None（忽略大小写和前后空白）。"""
    return value.strip().lower() == "none"


def _parse_field_line(content: str, field_name: str) -> str | None:
    """从 Human decision 内容中解析单行字段值。

    格式为 "Field: value"，value 为冒号后同一行的内容。
    找不到字段时返回 None。
    """
    for line in content.splitlines():
        stripped = line.strip()
        if stripped.startswith(f"{field_name}:"):
            # 冒号后的内容（去除前后空白）
            return stripped[len(field_name) + 1 :].strip()
    return None


def read_human_decision(repository_path: Path) -> HumanDecision | None:
    """从 HANDOFF.md 的 Human decision 段读取人工决策。

    复用 handoff_docs 已有的 HANDOFF 结构和验证规则。

    Returns:
        HumanDecision — 需要人工决策时
        None — 三字段均为 None 时（无需人工决策）

    Raises:
        ValueError: 缺字段、空字段或部分字段为 None
        FileNotFoundError: HANDOFF.md 不存在
    """
    handoff_path = handoff_md_path(repository_path)
    if not handoff_path.is_file():
        raise FileNotFoundError(f"HANDOFF.md not found: {handoff_path}")

    text = handoff_path.read_text(encoding="utf-8")
    sections = _extract_h2_sections(text)

    if "Human decision" not in sections:
        raise ValueError(
            "HANDOFF.md missing required section: Human decision"
        )

    content = sections["Human decision"]

    # 解析三个字段
    values: dict[str, str | None] = {}
    for field_name in _HUMAN_DECISION_FIELDS:
        raw = _parse_field_line(content, field_name)
        values[field_name] = raw

    # 检查是否全部为 None
    all_none = all(
        value is not None and _is_none_value(value)
        for value in values.values()
    )
    if all_none:
        return None

    # 验证：必须同时具有非空非 None 的三个字段
    missing: list[str] = []
    empty: list[str] = []
    is_none: list[str] = []

    for f in _HUMAN_DECISION_FIELDS:
        v = values.get(f)
        if v is None:
            missing.append(f)
        elif v == "":
            empty.append(f)
        elif _is_none_value(v):
            is_none.append(f)

    if missing or empty or is_none:
        parts: list[str] = []
        if missing:
            parts.append(f"missing: {', '.join(missing)}")
        if empty:
            parts.append(f"empty: {', '.join(empty)}")
        if is_none:
            parts.append(f"None: {', '.join(is_none)}")
        raise ValueError(
            f"Human decision requires all three fields (Question, Recommendation, "
            f"Fallback) to be non-empty and non-None. Problems: {'; '.join(parts)}"
        )

    question = values["Question"]
    recommendation = values["Recommendation"]
    fallback = values["Fallback"]

    if question is None or recommendation is None or fallback is None:
        raise RuntimeError(
            "Human decision validation invariant was violated."
        )

    return HumanDecision(
        question=question,
        recommendation=recommendation,
        fallback=fallback,
    )


# ══════════════════════════════════════════════════════════════════
# pending-human-input.json 操作
# ══════════════════════════════════════════════════════════════════

_PENDING_FILENAME = "pending-human-input.json"
_RESPONSE_FILENAME = "human-response.json"


def _pending_file_path(task_directory: Path) -> Path:
    return task_directory / _PENDING_FILENAME


def _response_file_path(task_directory: Path) -> Path:
    return task_directory / _RESPONSE_FILENAME


def _atomic_write_json(
    target: Path,
    payload: dict[str, object],
    *,
    dir: Path,
    prefix: str,
    suffix: str = ".tmp",
) -> Path:
    """原子写入 JSON 文件：临时文件 → flush → fsync → os.replace。

    失败时清理临时文件。
    """
    encoded = json.dumps(payload, ensure_ascii=False, indent=2)

    fd, tmp_path = tempfile.mkstemp(dir=dir, prefix=prefix, suffix=suffix)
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


def save_pending_human_input(
    pending: PendingHumanInput,
    task_directory: Path,
) -> Path:
    """原子写入 pending-human-input.json。

    ``typed_decision`` 只在非 None 时写入，且追加在全部既有字段之后：
    legacy 请求（永远不携带该载荷）的序列化输出逐字节不变。
    """
    payload: dict[str, object] = {
        "schema_version": pending.schema_version,
        "request_id": pending.request_id,
        "task_id": pending.task_id,
        "question": pending.question,
        "recommendation": pending.recommendation,
        "fallback": pending.fallback,
        "created_at": pending.created_at,
        "deadline": pending.deadline,
        "stage_number": pending.stage_number,
        "input_type": pending.input_type,
    }
    if pending.typed_decision is not None:
        typed = pending.typed_decision
        payload["typed_decision"] = {
            "request_schema": typed.request_schema,
            "kind": typed.kind,
            "options": [
                {"id": option.id, "summary": option.summary}
                for option in typed.options
            ],
            "fallback_option_id": typed.fallback_option_id,
            "authority_validation": typed.authority_validation,
        }
    return _atomic_write_json(
        _pending_file_path(task_directory),
        payload,
        dir=task_directory,
        prefix=".pending-human-",
    )


def _pending_input_type(data: dict[str, object]) -> HumanInputType:
    """读取请求类型；旧 JSON 缺失时兼容为 stage_decision。"""

    value = data.get("input_type", "stage_decision")
    if value not in _VALID_INPUT_TYPES:
        raise ValueError(
            "pending-human-input.json input_type must be one of "
            "'stage_decision', 'plan_revision' or "
            f"'initial_plan_approval', got {value!r}"
        )
    return cast(HumanInputType, value)


_TYPED_DECISION_KEYS = frozenset(
    {
        "request_schema",
        "kind",
        "options",
        "fallback_option_id",
        "authority_validation",
    }
)
_TYPED_OPTION_KEYS = frozenset({"id", "summary"})


def _validate_typed_decision_payload(data: object) -> TypedDecisionPayload:
    """严格校验 pending JSON 中的 typed_decision 载荷。

    与 STAGE_RESULT.json 的 typed 形态同规则：封闭键集、注册类型、
    非空闭合选项集、兜底选项 ∈ 选项集、权威标记必须为
    ``CONTROLLER_SEPARATED``。任何违背都使整份 pending 记录拒读
    （fail closed），与既有损坏文件处理一致。
    """
    if not isinstance(data, dict):
        raise ValueError(
            "pending-human-input.json typed_decision must be an object, "
            f"got {type(data).__name__}"
        )

    unknown = sorted(set(data) - _TYPED_DECISION_KEYS)
    if unknown:
        raise ValueError(
            "pending-human-input.json typed_decision has unknown fields: "
            f"{', '.join(unknown)}"
        )
    missing = sorted(_TYPED_DECISION_KEYS - set(data))
    if missing:
        raise ValueError(
            "pending-human-input.json typed_decision missing fields: "
            f"{', '.join(missing)}"
        )

    request_schema = data["request_schema"]
    if request_schema != REQUEST_SCHEMA_CAPABILITY_V1:
        raise ValueError(
            "pending-human-input.json typed_decision request_schema must be "
            f"{REQUEST_SCHEMA_CAPABILITY_V1!r}, got {request_schema!r}"
        )

    kind = data["kind"]
    if not isinstance(kind, str) or kind not in DECISION_KIND_REGISTRY:
        raise ValueError(
            "pending-human-input.json typed_decision kind must be a "
            f"registered decision kind, got {kind!r}"
        )

    raw_options = data["options"]
    if not isinstance(raw_options, list) or not raw_options:
        raise ValueError(
            "pending-human-input.json typed_decision options must be a "
            "non-empty list"
        )

    options: list[TypedDecisionOption] = []
    seen_ids: set[str] = set()
    for index, raw_option in enumerate(raw_options):
        if not isinstance(raw_option, dict):
            raise ValueError(
                "pending-human-input.json typed_decision options"
                f"[{index}] must be an object"
            )
        option_unknown = sorted(set(raw_option) - _TYPED_OPTION_KEYS)
        if option_unknown:
            raise ValueError(
                "pending-human-input.json typed_decision options"
                f"[{index}] has unknown fields: {', '.join(option_unknown)}"
            )
        option_missing = sorted(_TYPED_OPTION_KEYS - set(raw_option))
        if option_missing:
            raise ValueError(
                "pending-human-input.json typed_decision options"
                f"[{index}] missing fields: {', '.join(option_missing)}"
            )
        option_id = raw_option["id"]
        summary = raw_option["summary"]
        if not isinstance(option_id, str) or not option_id.strip():
            raise ValueError(
                "pending-human-input.json typed_decision options"
                f"[{index}].id must be a non-empty string"
            )
        if not isinstance(summary, str) or not summary.strip():
            raise ValueError(
                "pending-human-input.json typed_decision options"
                f"[{index}].summary must be a non-empty string"
            )
        if option_id in seen_ids:
            raise ValueError(
                "pending-human-input.json typed_decision option ids must "
                f"be unique, got duplicate {option_id!r}"
            )
        seen_ids.add(option_id)
        options.append(TypedDecisionOption(id=option_id, summary=summary))

    fallback_option_id = data["fallback_option_id"]
    if (
        not isinstance(fallback_option_id, str)
        or fallback_option_id not in seen_ids
    ):
        raise ValueError(
            "pending-human-input.json typed_decision fallback_option_id "
            f"must be one of the option ids, got {fallback_option_id!r}"
        )

    authority_validation = data["authority_validation"]
    if authority_validation != AUTHORITY_CONTROLLER_SEPARATED:
        raise ValueError(
            "pending-human-input.json typed_decision authority_validation "
            f"must be {AUTHORITY_CONTROLLER_SEPARATED!r}, "
            f"got {authority_validation!r}"
        )

    return TypedDecisionPayload(
        request_schema=REQUEST_SCHEMA_CAPABILITY_V1,
        kind=kind,
        options=tuple(options),
        fallback_option_id=fallback_option_id,
        authority_validation=AUTHORITY_CONTROLLER_SEPARATED,
    )


def _validate_pending_payload(data: dict[str, object]) -> PendingHumanInput:
    """验证 pending JSON 的 schema 和必需字段。"""
    sv = data.get("schema_version")
    if sv != _PENDING_SCHEMA_VERSION:
        raise ValueError(
            f"pending-human-input.json schema_version mismatch: "
            f"expected {_PENDING_SCHEMA_VERSION}, got {sv}"
        )

    required = [
        "request_id",
        "task_id",
        "question",
        "recommendation",
        "fallback",
        "created_at",
        "stage_number",
    ]
    missing = [f for f in required if f not in data or data.get(f) is None]
    if missing:
        raise ValueError(
            f"pending-human-input.json missing required fields: "
            f"{', '.join(missing)}"
        )

    input_type = _pending_input_type(data)
    typed_decision: TypedDecisionPayload | None = None
    if "typed_decision" in data:
        # 附加式扩展：旧记录没有该字段，缺省为 None。
        typed_decision = _validate_typed_decision_payload(
            data["typed_decision"]
        )
        if input_type != "stage_decision":
            raise ValueError(
                "pending-human-input.json typed_decision is only valid "
                f"for input_type 'stage_decision', got {input_type!r}"
            )

    return PendingHumanInput(
        schema_version=_require_int_field(
            data,
            "schema_version",
            "pending-human-input.json",
        ),
        request_id=str(data["request_id"]),
        task_id=str(data["task_id"]),
        question=str(data["question"]),
        recommendation=str(data["recommendation"]),
        fallback=str(data["fallback"]),
        created_at=str(data["created_at"]),
        deadline=str(data["deadline"]) if data.get("deadline") is not None else None,
        stage_number=_require_int_field(
            data,
            "stage_number",
            "pending-human-input.json",
        ),
        input_type=input_type,
        typed_decision=typed_decision,
    )


def load_pending_human_input(
    task_directory: Path,
) -> PendingHumanInput | None:
    """读取 pending-human-input.json。文件不存在时返回 None。"""
    path = _pending_file_path(task_directory)
    if not path.is_file():
        return None

    text = path.read_text(encoding="utf-8")
    data = json.loads(text)
    return _validate_pending_payload(data)


def clear_pending_human_input(task_directory: Path) -> None:
    """删除 pending-human-input.json。文件不存在时也成功。"""
    path = _pending_file_path(task_directory)
    try:
        path.unlink()
    except FileNotFoundError:
        pass


# ══════════════════════════════════════════════════════════════════
# human-response.json 操作
# ══════════════════════════════════════════════════════════════════


def save_human_response(
    response: HumanResponse,
    task_directory: Path,
) -> Path:
    """原子写入 human-response.json。"""
    payload = {
        "schema_version": response.schema_version,
        "request_id": response.request_id,
        "task_id": response.task_id,
        "message": response.message,
        "created_at": response.created_at,
    }
    return _atomic_write_json(
        _response_file_path(task_directory),
        payload,
        dir=task_directory,
        prefix=".human-response-",
    )


def _validate_response_payload(data: dict[str, object]) -> HumanResponse:
    """验证 response JSON 的 schema 和必需字段。"""
    sv = data.get("schema_version")
    if sv != _RESPONSE_SCHEMA_VERSION:
        raise ValueError(
            f"human-response.json schema_version mismatch: "
            f"expected {_RESPONSE_SCHEMA_VERSION}, got {sv}"
        )

    required = ["request_id", "task_id", "message", "created_at"]
    missing = [f for f in required if f not in data or data.get(f) is None]
    if missing:
        raise ValueError(
            f"human-response.json missing required fields: "
            f"{', '.join(missing)}"
        )

    return HumanResponse(
        schema_version=_require_int_field(
            data,
            "schema_version",
            "human-response.json",
        ),
        request_id=str(data["request_id"]),
        task_id=str(data["task_id"]),
        message=str(data["message"]),
        created_at=str(data["created_at"]),
    )


def load_human_response(
    task_directory: Path,
) -> HumanResponse | None:
    """读取 human-response.json。文件不存在时返回 None。"""
    path = _response_file_path(task_directory)
    if not path.is_file():
        return None

    text = path.read_text(encoding="utf-8")
    data = json.loads(text)
    return _validate_response_payload(data)


def consume_human_response(
    task_directory: Path,
    pending: PendingHumanInput,
) -> HumanResponse | None:
    """消费匹配当前 pending 的 response。

    response 必须匹配 pending 的 task_id 和 request_id。
    匹配时删除 response 文件并返回 HumanResponse。
    不匹配时返回 None，不删除文件。
    """
    response = load_human_response(task_directory)
    if response is None:
        return None

    if response.request_id != pending.request_id:
        return None
    if response.task_id != pending.task_id:
        return None

    # 匹配：删除 response 文件
    clear_human_response(task_directory)
    return response


def clear_human_response(task_directory: Path) -> None:
    """删除 human-response.json。文件不存在时也成功。"""
    path = _response_file_path(task_directory)
    try:
        path.unlink()
    except FileNotFoundError:
        pass


# ══════════════════════════════════════════════════════════════════
# 辅助：创建 PendingHumanInput
# ══════════════════════════════════════════════════════════════════


def make_pending_human_input(
    *,
    task_id: str,
    decision: HumanDecision,
    stage_number: int,
    deadline: str | None = None,
) -> PendingHumanInput:
    """从 HumanDecision 创建 PendingHumanInput，自动生成 request_id 和时间戳。"""
    return PendingHumanInput(
        schema_version=_PENDING_SCHEMA_VERSION,
        request_id=str(uuid.uuid4()),
        task_id=task_id,
        question=decision.question,
        recommendation=decision.recommendation,
        fallback=decision.fallback,
        created_at=datetime.now(UTC).isoformat(),
        deadline=deadline,
        stage_number=stage_number,
        input_type="stage_decision",
    )


def make_human_response(
    *,
    request_id: str,
    task_id: str,
    message: str,
) -> HumanResponse:
    """创建 HumanResponse，自动生成时间戳。"""
    return HumanResponse(
        schema_version=_RESPONSE_SCHEMA_VERSION,
        request_id=request_id,
        task_id=task_id,
        message=message,
        created_at=datetime.now(UTC).isoformat(),
    )


# ══════════════════════════════════════════════════════════════════
# human-input.lock — 独立小锁
# ══════════════════════════════════════════════════════════════════

_HUMAN_INPUT_LOCK_FILENAME = "human-input.lock"


class HumanInputLockAcquireError(RuntimeError):
    """无法获取 human-input.lock。"""


def _human_input_lock_path(task_directory: Path) -> Path:
    return task_directory / _HUMAN_INPUT_LOCK_FILENAME


def acquire_human_input_lock(task_directory: Path) -> int:
    """获取 human-input.lock（非阻塞）。

    Returns:
        锁文件 fd，调用方必须保持存活并最终调用 release_human_input_lock。
    """
    lock_path = _human_input_lock_path(task_directory)
    task_directory.mkdir(parents=True, exist_ok=True)

    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        raise HumanInputLockAcquireError(
            "Another process is currently writing human input for this task "
            "(human-input.lock held)."
        ) from None

    return fd


def release_human_input_lock(fd: int) -> None:
    """释放 human-input.lock。"""
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


# ══════════════════════════════════════════════════════════════════
# wait_for_human_response — 轮询等待函数
# ══════════════════════════════════════════════════════════════════


def wait_for_human_response(
    task_directory: Path,
    pending: PendingHumanInput,
    *,
    timeout_seconds: float,
    poll_interval_seconds: float = 1.5,
    sleep_fn: Callable[[float], None] | None = None,
    monotonic_fn: Callable[[], float] | None = None,
) -> HumanResponse | None:
    """轮询 human-response.json，等待匹配的回答。

    Args:
        task_directory: 任务目录。
        pending: 当前 pending 请求。
        timeout_seconds: 超时秒数。
        poll_interval_seconds: 轮询间隔秒数（默认 1.5）。
        sleep_fn: 可注入的 sleep 函数（测试用）。
        monotonic_fn: 可注入的单调时钟函数（测试用）。

    Returns:
        HumanResponse — 匹配时消费并返回
        None — 超时

    不调用 Claude。
    """
    import time

    _sleep = sleep_fn if sleep_fn is not None else time.sleep
    _monotonic = monotonic_fn if monotonic_fn is not None else time.monotonic

    deadline = _monotonic() + timeout_seconds

    while True:
        now = _monotonic()
        if now >= deadline:
            return None

        response = consume_human_response(task_directory, pending)
        if response is not None:
            return response

        # 计算剩余等待时间，不超过到 deadline 的时间
        remaining = deadline - _monotonic()
        if remaining <= 0:
            return None

        wait = min(poll_interval_seconds, remaining)
        _sleep(wait)
