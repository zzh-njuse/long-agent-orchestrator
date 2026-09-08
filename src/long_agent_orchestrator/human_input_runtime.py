"""人工决策运行时逻辑。

提供：
- HumanResolution 数据结构与持久化
- create_pending_for_stage：阶段完成后创建 pending
- resolve_pending_input：检查回答/deadline 并决定采用哪个
- apply_human_resolution：落盘决策到 DECISIONS.md + 重置 HANDOFF.md
- recover_incomplete_resolution：崩溃恢复
- handle_waiting_input：resume 时处理 waiting_input 状态
- reset_handoff_human_decision：重置 HANDOFF.md 的 Human decision 段
"""

import json
import os
import tempfile
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

from long_agent_orchestrator.decision_capability import (
    AUTHORITY_CONTROLLER_SEPARATED,
    DECISION_KIND_REGISTRY,
    REQUEST_SCHEMA_CAPABILITY_V1,
)
from long_agent_orchestrator.handoff_docs import (
    append_decision,
    decisions_md_path,
    handoff_md_path,
)
from long_agent_orchestrator.human_input import (
    HumanInputType,
    PendingHumanInput,
    TypedDecisionOption,
    TypedDecisionPayload,
    acquire_human_input_lock,
    clear_human_response,
    clear_pending_human_input,
    consume_human_response,
    load_pending_human_input,
    release_human_input_lock,
    save_pending_human_input,
    wait_for_human_response,
)
from long_agent_orchestrator.stage_result import HumanRequest, TypedHumanRequest

# ══════════════════════════════════════════════════════════════════
# 时间验证辅助
# ══════════════════════════════════════════════════════════════════


def _require_aware_iso(timestamp_str: str, label: str = "timestamp") -> datetime:
    """解析 ISO-8601 字符串并拒绝 naive（无时区）时间。

    Returns:
        带时区的 datetime 对象。

    Raises:
        ValueError: 时间不带时区信息。
    """
    dt = datetime.fromisoformat(timestamp_str)
    if dt.tzinfo is None:
        raise ValueError(
            f"{label} must be timezone-aware ISO-8601, "
            f"got naive datetime: {timestamp_str}"
        )
    return dt


# ══════════════════════════════════════════════════════════════════
# HANDOFF.md 解析辅助（公开能力，避免导入私有函数）
# ══════════════════════════════════════════════════════════════════


def _extract_h2_sections(markdown: str) -> dict[str, str]:
    """从 Markdown 文本中提取所有二级标题及其内容。

    与 handoff_docs._extract_h2_sections 逻辑一致，
    但在此模块内自持，不导入其他模块的私有函数。
    """
    sections: dict[str, str] = {}
    current_title: str | None = None
    current_lines: list[str] = []

    for line in markdown.splitlines():
        if line.startswith("## "):
            if current_title is not None:
                sections[current_title] = "\n".join(current_lines)
            current_title = line[3:].strip()
            current_lines = []
        elif current_title is not None:
            current_lines.append(line)

    if current_title is not None:
        sections[current_title] = "\n".join(current_lines)

    return sections


# ══════════════════════════════════════════════════════════════════
# HumanResolution 数据结构
# ══════════════════════════════════════════════════════════════════

_RESOLUTION_SCHEMA_VERSION = 1
_RESOLUTION_FILENAME = "human-resolution.json"
_VALID_SOURCES = frozenset({"human", "fallback"})
_VALID_INPUT_TYPES = frozenset(
    {
        "stage_decision",
        "plan_revision",
        "initial_plan_approval",
    }
)

# Human-only input types: resolvable ONLY by an explicit human answer.
# No deadline fallback, no deadline polling, immediate return even in
# --continuous mode, and the persisted human-resolution.json is retained
# until the dedicated transaction handler converges the whole
# transaction. PLAN revision and initial PLAN approval share these
# semantics exactly.
_HUMAN_ONLY_INPUT_TYPES = frozenset(
    {
        "plan_revision",
        "initial_plan_approval",
    }
)


@dataclass(frozen=True)
class HumanResolution:
    """人工决策的最终决定，持久化到 human-resolution.json。

    用于崩溃恢复：进程在中途崩溃时，resume 可检测此文件
    并完成剩余步骤。
    """

    schema_version: int
    task_id: str
    request_id: str
    question: str
    recommendation: str
    fallback: str
    resolution: str
    source: str  # "human" 或 "fallback"
    resolved_at: str
    input_type: HumanInputType = "stage_decision"


def _validate_resolution_invariants(resolution: HumanResolution) -> None:
    """验证 HumanResolution 的不变量。

    Raises:
        ValueError: source 非法、关键字符串为空。
    """
    if resolution.source not in _VALID_SOURCES:
        raise ValueError(
            f"resolution.source must be 'human' or 'fallback', "
            f"got: {resolution.source!r}"
        )
    if not resolution.resolution:
        raise ValueError("resolution.resolution must not be empty")
    if not resolution.question:
        raise ValueError("resolution.question must not be empty")
    if resolution.input_type not in _VALID_INPUT_TYPES:
        raise ValueError(
            "resolution.input_type must be one of 'stage_decision', "
            "'plan_revision' or 'initial_plan_approval', "
            f"got: {resolution.input_type!r}"
        )


# ══════════════════════════════════════════════════════════════════
# human-resolution.json 原子读写
# ══════════════════════════════════════════════════════════════════


def _resolution_file_path(task_directory: Path) -> Path:
    return task_directory / _RESOLUTION_FILENAME


def _atomic_write_json(
    target: Path,
    payload: dict[str, object],
    *,
    dir: Path,
    prefix: str,
    suffix: str = ".tmp",
) -> Path:
    """原子写入 JSON 文件：临时文件 → flush → fsync → os.replace。"""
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


def save_human_resolution(
    resolution: HumanResolution,
    task_directory: Path,
) -> Path:
    """原子写入 human-resolution.json。

    先验证不变量再写入。
    """
    _validate_resolution_invariants(resolution)
    payload = {
        "schema_version": resolution.schema_version,
        "task_id": resolution.task_id,
        "request_id": resolution.request_id,
        "question": resolution.question,
        "recommendation": resolution.recommendation,
        "fallback": resolution.fallback,
        "resolution": resolution.resolution,
        "source": resolution.source,
        "resolved_at": resolution.resolved_at,
        "input_type": resolution.input_type,
    }
    return _atomic_write_json(
        _resolution_file_path(task_directory),
        payload,
        dir=task_directory,
        prefix=".human-resolution-",
    )


def load_human_resolution(
    task_directory: Path,
) -> HumanResolution | None:
    """读取 human-resolution.json。文件不存在时返回 None。

    验证 schema_version、必需字段、source 合法性、非空字符串。
    """
    path = _resolution_file_path(task_directory)
    if not path.is_file():
        return None

    text = path.read_text(encoding="utf-8")
    data = json.loads(text)

    sv = data.get("schema_version")
    if sv != _RESOLUTION_SCHEMA_VERSION:
        raise ValueError(
            f"human-resolution.json schema_version mismatch: "
            f"expected {_RESOLUTION_SCHEMA_VERSION}, got {sv}"
        )

    required = [
        "task_id",
        "request_id",
        "question",
        "recommendation",
        "fallback",
        "resolution",
        "source",
        "resolved_at",
    ]
    missing = [f for f in required if f not in data or data.get(f) is None]
    if missing:
        raise ValueError(
            f"human-resolution.json missing required fields: "
            f"{', '.join(missing)}"
        )

    source = str(data["source"])
    if source not in _VALID_SOURCES:
        raise ValueError(
            f"human-resolution.json source must be 'human' or 'fallback', "
            f"got: {source!r}"
        )

    resolution_str = str(data["resolution"])
    if not resolution_str:
        raise ValueError("human-resolution.json resolution must not be empty")

    question_str = str(data["question"])
    if not question_str:
        raise ValueError("human-resolution.json question must not be empty")

    input_type_value = str(data.get("input_type", "stage_decision"))
    if input_type_value not in _VALID_INPUT_TYPES:
        raise ValueError(
            "human-resolution.json input_type must be one of "
            "'stage_decision', 'plan_revision' or "
            f"'initial_plan_approval', got: {input_type_value!r}"
        )
    input_type = cast(HumanInputType, input_type_value)

    return HumanResolution(
        schema_version=int(data["schema_version"]),
        task_id=str(data["task_id"]),
        request_id=str(data["request_id"]),
        question=question_str,
        recommendation=str(data["recommendation"]),
        fallback=str(data["fallback"]),
        resolution=resolution_str,
        source=source,
        resolved_at=str(data["resolved_at"]),
        input_type=input_type,
    )


def clear_human_resolution(task_directory: Path) -> None:
    """删除 human-resolution.json。文件不存在时也成功。"""
    path = _resolution_file_path(task_directory)
    try:
        path.unlink()
    except FileNotFoundError:
        pass


# ══════════════════════════════════════════════════════════════════
# create_pending_for_stage
# ══════════════════════════════════════════════════════════════════

# Phase G 归一化等待（2.4 Step D，D2 裁决；边界文档 §4.2 约 30 分钟目标）。
# 仅作用于通过权威门的 typed 请求：作为合格请求的协议下限——操作者显式
# 给更长的等待仍然生效，更短的被抬到下限（错误方向偏向给人更多时间）。
# 数字不扩大资格范围：资格只由封闭注册表成员资格 + 权威门决定。
# 旧自由文本请求不受影响（15 分钟祖父豁免，显式值照旧生效）。
PHASE_G_NORMALIZED_WAIT_MINUTES = 30


def create_pending_for_stage(
    *,
    task_id: str,
    task_directory: Path,
    stage_number: int,
    human_wait_minutes: int,
    human_request: HumanRequest | TypedHumanRequest,
    now_fn: Callable[[], str] | None = None,
) -> PendingHumanInput:
    """根据已验证的结构化人工请求创建 PendingHumanInput。

    ``STAGE_RESULT.json.human_request`` 是人工请求的唯一事实来源。
    本函数不读取或解析 HANDOFF.md。

    两种请求形态（2.4 Step B，D2 裁决）：
    - 旧三字段形态（HumanRequest）：行为逐字节不变，不带任何权威标记。
    - typed 形态（TypedHumanRequest）：Controller 验证缝重新校验注册表
      成员资格（不信任上游），创建携带 typed 载荷与
      ``CONTROLLER_SEPARATED`` 权威标记的 pending；``question`` 携带展示
      文案，``fallback`` 携带兜底选项 id（闭合集内的规范值），
      ``recommendation`` 为空（typed 形态无推荐字段）。

    幂等性：
    - 当前 task_id + stage_number 已有 pending 时返回现有 pending。
    - 不同 task_id 或 stage_number 的 pending 存在时报冲突错误。
    - 不得覆盖尚未解决的 pending。

    时间语义：
    - 只调用一次 now_fn 获取当前时间。
    - created_at 和 deadline 由同一个时间基准计算。
    - deadline = created_at + human_wait_minutes；typed 请求额外受
      Phase G 归一化下限约束（见 PHASE_G_NORMALIZED_WAIT_MINUTES）。
    - human_wait_minutes 必须为正整数。
    - 所有时间必须是带时区的 ISO-8601。
    - naive datetime 必须拒绝。

    Args:
        human_request: 已通过 StageResult Schema 校验的结构化人工请求。
        now_fn: 可注入的时钟函数（测试用），返回带时区的 ISO 格式时间戳。

    Returns:
        创建的 PendingHumanInput。

    Raises:
        ValueError: human_wait_minutes 非法、naive 时间或 pending 冲突。
    """
    if not isinstance(human_wait_minutes, int) or human_wait_minutes <= 0:
        raise ValueError(
            f"human_wait_minutes must be a positive integer, "
            f"got: {human_wait_minutes!r}"
        )

    # Controller 验证缝：typed 请求重新校验注册表成员资格。
    # Schema 校验已保证成员资格，但本缝不信任上游——注册表外的
    # 决策类型永远不得进入 waiting_input（fail closed）。
    if isinstance(human_request, TypedHumanRequest):
        if human_request.kind not in DECISION_KIND_REGISTRY:
            raise ValueError(
                "Unregistered decision kind "
                f"{human_request.kind!r}: typed decision requests may "
                "only name kinds from the closed capability registry."
            )

    # 幂等性：检查现有 pending
    lock_fd = acquire_human_input_lock(task_directory)
    try:
        existing = load_pending_human_input(task_directory)
    finally:
        release_human_input_lock(lock_fd)

    if existing is not None:
        if existing.task_id == task_id and existing.stage_number == stage_number:
            return existing
        if existing.task_id != task_id:
            raise ValueError(
                f"Pending conflict: existing pending has task_id="
                f"{existing.task_id!r}, requested task_id={task_id!r}. "
                f"Cannot create a new pending for a different task while "
                f"an unresolved pending exists."
            )
        raise ValueError(
            f"Pending conflict: existing pending has stage_number="
            f"{existing.stage_number}, requested stage_number={stage_number}. "
            f"Cannot create a new pending for a different stage while "
            f"an unresolved pending exists."
        )

    _now_fn = now_fn if now_fn is not None else lambda: datetime.now(UTC).isoformat()
    created_at = _now_fn()

    # Phase G 超时归一化（2.4 Step D）：归一化等待只作用于 typed
    # （权威门合格）请求，且作为协议下限；旧形态逐字节保持
    # created_at + human_wait_minutes。
    wait_minutes = human_wait_minutes
    if isinstance(human_request, TypedHumanRequest):
        wait_minutes = max(wait_minutes, PHASE_G_NORMALIZED_WAIT_MINUTES)

    created_dt = _require_aware_iso(created_at, label="created_at")
    deadline_dt = created_dt + timedelta(minutes=wait_minutes)
    deadline = deadline_dt.isoformat()

    typed_payload: TypedDecisionPayload | None = None
    if isinstance(human_request, TypedHumanRequest):
        typed_payload = TypedDecisionPayload(
            request_schema=REQUEST_SCHEMA_CAPABILITY_V1,
            kind=human_request.kind,
            options=tuple(
                TypedDecisionOption(id=option.id, summary=option.summary)
                for option in human_request.options
            ),
            fallback_option_id=human_request.fallback_option_id,
            authority_validation=AUTHORITY_CONTROLLER_SEPARATED,
        )
        recommendation = ""
        fallback = human_request.fallback_option_id
    else:
        recommendation = human_request.recommendation
        fallback = human_request.fallback

    pending = PendingHumanInput(
        schema_version=1,
        request_id=str(uuid.uuid4()),
        task_id=task_id,
        question=human_request.question,
        recommendation=recommendation,
        fallback=fallback,
        created_at=created_at,
        deadline=deadline,
        stage_number=stage_number,
        input_type="stage_decision",
        typed_decision=typed_payload,
    )

    lock_fd = acquire_human_input_lock(task_directory)
    try:
        save_pending_human_input(pending, task_directory)
    finally:
        release_human_input_lock(lock_fd)

    return pending



# ══════════════════════════════════════════════════════════════════
# resolve_pending_input
# ══════════════════════════════════════════════════════════════════


def resolve_pending_input(
    *,
    task_directory: Path,
    pending: PendingHumanInput,
    now_fn: Callable[[], str] | None = None,
) -> HumanResolution | None:
    """检查是否有匹配回答或 deadline 到期，决定采用哪个。

    优先级：
    1. 先检查匹配 response（response.created_at 不晚于 pending.deadline）
    2. deadline 已到期且无及时回答 → fallback
    3. deadline 未到期且无回答 → None（继续等待）

    时间语义：
    - now_fn 在一次函数调用内只求值一次，避免跨 deadline 抖动。
    - resolved_at 使用本次确定的统一时间。

    Args:
        now_fn: 可注入的时钟函数（测试用），返回带时区的 ISO 格式时间戳。

    Returns:
        HumanResolution — 决定已做出时
        None — 需要继续等待时
    """
    _now_fn = now_fn if now_fn is not None else lambda: datetime.now(UTC).isoformat()

    # 统一时间基准：只调用一次 now_fn
    now_str = _now_fn()
    now_dt = _require_aware_iso(now_str, label="now")

    # 短暂获取 human-input.lock 读取 response
    lock_fd = acquire_human_input_lock(task_directory)
    try:
        response = consume_human_response(task_directory, pending)
    finally:
        release_human_input_lock(lock_fd)

    # Human-only types (PLAN revision, initial PLAN approval) can only be
    # resolved by an explicit human answer and are never deadline-bound.
    if (
        response is not None
        and pending.input_type in _HUMAN_ONLY_INPUT_TYPES
    ):
        return HumanResolution(
            schema_version=_RESOLUTION_SCHEMA_VERSION,
            task_id=pending.task_id,
            request_id=pending.request_id,
            question=pending.question,
            recommendation=pending.recommendation,
            fallback=pending.fallback,
            resolution=response.message,
            source="human",
            resolved_at=now_str,
            input_type=pending.input_type,
        )

    # 普通阶段决策要求回答不晚于 deadline。
    if response is not None and pending.deadline is not None:
        response_dt = _require_aware_iso(response.created_at, label="response.created_at")
        deadline_dt = _require_aware_iso(pending.deadline, label="pending.deadline")
        if response_dt > deadline_dt:
            # 晚于 deadline 的回答不得采用
            # 清理过期 response
            lock_fd2 = acquire_human_input_lock(task_directory)
            try:
                clear_human_response(task_directory)
            finally:
                release_human_input_lock(lock_fd2)
            response = None

    # 封闭集答案约束（2.4 Step C，D2 裁决）：typed 决策只采纳恰好命名
    # 一个选项 id 的回答。闭合选项集是权威证明，集外文本不可采纳；
    # 与过期回答同等处理——清理并继续等待（deadline 到期则兜底）。
    # 正常提交路径（autonomous-answer）已在提交点拒绝集外回答，此处是
    # 决议缝的纵深防御（response 文件可能经其他途径写入）。
    if response is not None and pending.typed_decision is not None:
        valid_ids = frozenset(
            option.id for option in pending.typed_decision.options
        )
        if response.message not in valid_ids:
            lock_fd2 = acquire_human_input_lock(task_directory)
            try:
                clear_human_response(task_directory)
            finally:
                release_human_input_lock(lock_fd2)
            response = None

    if response is not None:
        # 采用人工回答
        return HumanResolution(
            schema_version=_RESOLUTION_SCHEMA_VERSION,
            task_id=pending.task_id,
            request_id=pending.request_id,
            question=pending.question,
            recommendation=pending.recommendation,
            fallback=pending.fallback,
            resolution=response.message,
            source="human",
            resolved_at=now_str,
            input_type=pending.input_type,
        )

    # Human-only types have no deadline fallback: keep waiting for an
    # explicit human answer.
    if pending.input_type in _HUMAN_ONLY_INPUT_TYPES:
        return None

    # 普通阶段决策无回答时检查 deadline。
    if pending.deadline is not None:
        deadline_dt = _require_aware_iso(pending.deadline, label="pending.deadline")
        if now_dt >= deadline_dt:
            # deadline 已到期 → fallback。typed 决策显式应用创建时
            # 登记的兜底选项 id（2.4 Step C，D2 裁决：兜底是闭合集的
            # 成员，与任一回答同等可证）；旧形态应用模型写的自由文本。
            if pending.typed_decision is not None:
                fallback_resolution = (
                    pending.typed_decision.fallback_option_id
                )
            else:
                fallback_resolution = pending.fallback
            return HumanResolution(
                schema_version=_RESOLUTION_SCHEMA_VERSION,
                task_id=pending.task_id,
                request_id=pending.request_id,
                question=pending.question,
                recommendation=pending.recommendation,
                fallback=pending.fallback,
                resolution=fallback_resolution,
                source="fallback",
                resolved_at=now_str,
                input_type=pending.input_type,
            )

    # deadline 未到期且无回答
    return None


# ══════════════════════════════════════════════════════════════════
# reset_handoff_human_decision
# ══════════════════════════════════════════════════════════════════


def reset_handoff_human_decision(repository_path: Path) -> None:
    """将 HANDOFF.md 的 Human decision 章节重置为三个 None。

    不破坏 HANDOFF.md 其他章节。
    """
    handoff_path = handoff_md_path(repository_path)
    if not handoff_path.is_file():
        return

    text = handoff_path.read_text(encoding="utf-8")
    sections = _extract_h2_sections(text)

    if "Human decision" not in sections:
        return

    # 替换 Human decision 段的内容
    # 找到 ## Human decision 行，替换其下内容直到下一个 ## 或文件结束
    lines = text.splitlines(keepends=True)
    result_lines: list[str] = []
    in_human_decision = False
    replaced_content = False

    for line in lines:
        if line.strip().startswith("## Human decision"):
            in_human_decision = True
            result_lines.append(line)
            # 写入重置后的内容
            result_lines.append("Question: None\n")
            result_lines.append("Recommendation: None\n")
            result_lines.append("Fallback: None\n")
            replaced_content = True
            continue

        if in_human_decision:
            if line.strip().startswith("## "):
                # 遇到下一个 h2，退出 Human decision 段
                in_human_decision = False
                result_lines.append(line)
            # 跳过原有 Human decision 内容
            continue
        else:
            result_lines.append(line)

    if replaced_content:
        handoff_path.write_text("".join(result_lines), encoding="utf-8")


# ══════════════════════════════════════════════════════════════════
# apply_human_resolution
# ══════════════════════════════════════════════════════════════════


def apply_human_resolution(
    *,
    resolution: HumanResolution,
    repository_path: Path,
    task_directory: Path,
) -> None:
    """将最终决定持久化到目标仓库。

    步骤（幂等）：
    1. 原子保存 human-resolution.json
    2. 幂等地追加 DECISIONS.md（同一 request_id 不重复追加）
    3. 重置 HANDOFF.md 的 Human decision
    4. 清理 pending-human-input.json
    5. 清理 human-response.json
    6. 普通阶段决策清理 human-resolution.json；
       PLAN 修订保留该文件，直到专用事务完成。

    幂等要求：同一 request_id 重复应用不得追加两次。
    """
    # 验证不变量
    _validate_resolution_invariants(resolution)

    # 1. 原子保存 human-resolution.json
    save_human_resolution(resolution, task_directory)

    # 2. 幂等地追加 DECISIONS.md
    _append_decision_if_new(
        repository_path=repository_path,
        resolution=resolution,
    )

    # 3. 重置 HANDOFF.md 的 Human decision
    reset_handoff_human_decision(repository_path)

    # 4-6. 清理文件
    lock_fd = acquire_human_input_lock(task_directory)
    try:
        clear_pending_human_input(task_directory)
        clear_human_response(task_directory)
    finally:
        release_human_input_lock(lock_fd)

    if resolution.input_type == "stage_decision":
        clear_human_resolution(task_directory)


def _append_decision_if_new(
    *,
    repository_path: Path,
    resolution: HumanResolution,
) -> None:
    """幂等地向 DECISIONS.md 追加决策记录。

    同一 request_id 不得重复追加。
    """
    decisions_path = decisions_md_path(repository_path)

    # 检查是否已有相同 request_id 的记录
    if decisions_path.is_file():
        existing = decisions_path.read_text(encoding="utf-8")
        if resolution.request_id in existing:
            # 同一 request_id 已存在，不重复追加
            return

    # 追加决策记录
    source_label = "Human answer" if resolution.source == "human" else "Fallback"
    append_decision(
        repository_path,
        title=f"Human Decision ({resolution.request_id})",
        context=(
            f"Question: {resolution.question}\n"
            f"Recommendation: {resolution.recommendation}\n"
            f"Fallback: {resolution.fallback}"
        ),
        decision=f"{source_label}: {resolution.resolution}",
        rationale=(
            f"Source: {resolution.source}. "
            f"Request ID: {resolution.request_id}."
        ),
    )


# ══════════════════════════════════════════════════════════════════
# recover_incomplete_resolution
# ══════════════════════════════════════════════════════════════════


def recover_incomplete_resolution(
    *,
    task_directory: Path,
    repository_path: Path,
) -> HumanResolution | None:
    """检测 human-resolution.json 并完成剩余步骤。

    用于崩溃恢复：进程在中途崩溃时，resume 应检测
    human-resolution.json 并完成剩余步骤。

    Returns:
        HumanResolution — 找到并完成恢复时
        None — 无需恢复时
    """
    resolution = load_human_resolution(task_directory)
    if resolution is None:
        return None

    # 完成剩余步骤：追加 DECISIONS.md + 重置 HANDOFF.md + 清理
    _append_decision_if_new(
        repository_path=repository_path,
        resolution=resolution,
    )
    reset_handoff_human_decision(repository_path)

    # 清理残留文件
    lock_fd = acquire_human_input_lock(task_directory)
    try:
        clear_pending_human_input(task_directory)
        clear_human_response(task_directory)
    finally:
        release_human_input_lock(lock_fd)

    # PLAN 修订的 resolution 是事务恢复凭据，必须由专用
    # PLAN 修订处理器在整个事务收敛后最后清理。
    if resolution.input_type == "stage_decision":
        clear_human_resolution(task_directory)

    return resolution


# ══════════════════════════════════════════════════════════════════
# handle_waiting_input
# ══════════════════════════════════════════════════════════════════


class WaitingInputResult:
    """handle_waiting_input 的返回结果。"""

    __slots__ = ("action", "resolution", "pending")

    def __init__(
        self,
        action: str,
        resolution: HumanResolution | None = None,
        pending: PendingHumanInput | None = None,
    ) -> None:
        self.action = action
        self.resolution = resolution
        self.pending = pending

    @property
    def should_continue(self) -> bool:
        """决策已解决，可以启动下一阶段。"""
        return self.action == "resolved"

    @property
    def should_wait(self) -> bool:
        """需要继续等待（continuous 模式）。"""
        return self.action == "wait"

    @property
    def should_return(self) -> bool:
        """非 continuous 模式，应立即返回。"""
        return self.action == "return"

    @property
    def is_corrupted(self) -> bool:
        """状态损坏。"""
        return self.action == "corrupted"


def handle_waiting_input(
    *,
    task_directory: Path,
    repository_path: Path,
    continuous: bool,
    now_fn: Callable[[], str] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
    monotonic_fn: Callable[[], float] | None = None,
) -> WaitingInputResult:
    """resume 时处理 waiting_input 状态。

    流程：
    1. 先检查 human-resolution.json（崩溃恢复）
    2. 加载 pending-human-input.json
    3. 无 pending 且无 resolution → 状态损坏
    4. 检查是否有匹配回答或 deadline 到期
    5. continuous 模式：等待到 deadline
    6. 非continuous 模式：立即返回

    Args:
        now_fn: 可注入的时钟函数（测试用）。
        sleep_fn: 可注入的 sleep 函数（测试用）。
        monotonic_fn: 可注入的单调时钟函数（测试用）。
    """
    # 1. 先检查崩溃恢复
    resolution = recover_incomplete_resolution(
        task_directory=task_directory,
        repository_path=repository_path,
    )
    if resolution is not None:
        return WaitingInputResult(action="resolved", resolution=resolution)

    # 2. 加载 pending
    pending = load_pending_human_input(task_directory)

    if pending is None:
        # 无 pending 且无 resolution → 状态损坏
        return WaitingInputResult(action="corrupted")

    # 3. 尝试立即解决
    resolution = resolve_pending_input(
        task_directory=task_directory,
        pending=pending,
        now_fn=now_fn,
    )

    if resolution is not None:
        # 决策已解决
        apply_human_resolution(
            resolution=resolution,
            repository_path=repository_path,
            task_directory=task_directory,
        )
        return WaitingInputResult(action="resolved", resolution=resolution)

    # 4. Human-only types (PLAN revision, initial PLAN approval) must wait
    # for explicit human handling. Even with continuous=True, return
    # immediately: no deadline polling, no fallback.
    if pending.input_type in _HUMAN_ONLY_INPUT_TYPES:
        return WaitingInputResult(action="return", pending=pending)

    # 5. 普通阶段决策未解决
    if not continuous:
        # 非 continuous 模式：立即返回，展示等待信息
        return WaitingInputResult(action="return", pending=pending)

    # 6. continuous 模式：等待到 deadline
    if pending.deadline is not None:
        _now_fn = now_fn if now_fn is not None else lambda: datetime.now(UTC).isoformat()
        now_str = _now_fn()
        now_dt = _require_aware_iso(now_str, label="now")
        deadline_dt = _require_aware_iso(pending.deadline, label="pending.deadline")
        remaining_seconds = (deadline_dt - now_dt).total_seconds()

        if remaining_seconds > 0:
            # 等待回答（不持有 human-input.lock 睡眠）
            response = wait_for_human_response(
                task_directory,
                pending,
                timeout_seconds=remaining_seconds,
                poll_interval_seconds=1.5,
                sleep_fn=sleep_fn,
                monotonic_fn=monotonic_fn,
            )

            # 统一时间基准
            resolved_now = _now_fn()

            if response is not None:
                # 收到匹配回答
                resolution = HumanResolution(
                    schema_version=_RESOLUTION_SCHEMA_VERSION,
                    task_id=pending.task_id,
                    request_id=pending.request_id,
                    question=pending.question,
                    recommendation=pending.recommendation,
                    fallback=pending.fallback,
                    resolution=response.message,
                    source="human",
                    resolved_at=resolved_now,
                    input_type=pending.input_type,
                )
            else:
                # 超时 → fallback
                resolution = HumanResolution(
                    schema_version=_RESOLUTION_SCHEMA_VERSION,
                    task_id=pending.task_id,
                    request_id=pending.request_id,
                    question=pending.question,
                    recommendation=pending.recommendation,
                    fallback=pending.fallback,
                    resolution=pending.fallback,
                    source="fallback",
                    resolved_at=resolved_now,
                    input_type=pending.input_type,
                )

            # 落盘
            apply_human_resolution(
                resolution=resolution,
                repository_path=repository_path,
                task_directory=task_directory,
            )
            return WaitingInputResult(action="resolved", resolution=resolution)

    # deadline 已到期（在等待前就已到期）
    _now_fn = now_fn if now_fn is not None else lambda: datetime.now(UTC).isoformat()
    now_str = _now_fn()
    resolution = HumanResolution(
        schema_version=_RESOLUTION_SCHEMA_VERSION,
        task_id=pending.task_id,
        request_id=pending.request_id,
        question=pending.question,
        recommendation=pending.recommendation,
        fallback=pending.fallback,
        resolution=pending.fallback,
        source="fallback",
        resolved_at=now_str,
        input_type=pending.input_type,
    )
    apply_human_resolution(
        resolution=resolution,
        repository_path=repository_path,
        task_directory=task_directory,
    )
    return WaitingInputResult(action="resolved", resolution=resolution)
