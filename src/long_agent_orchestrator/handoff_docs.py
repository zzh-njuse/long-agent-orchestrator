"""目标仓库中的开发文档交接管理。

管理三份文档：
- docs/agent/TASK.md      — 原始任务描述和约束
- docs/agent/HANDOFF.md   — 最新工作快照
- docs/agent/DECISIONS.md — 架构和技术取舍记录
"""

import json
import os
import tempfile
from datetime import UTC, datetime
from difflib import SequenceMatcher
from pathlib import Path
from typing import NamedTuple

_AGENT_DIR_NAME = "agent"
_DOCS_DIR_NAME = "docs"
_AGENT_DIR = Path(_DOCS_DIR_NAME) / _AGENT_DIR_NAME

# HANDOFF.md 必需的二级标题
REQUIRED_HANDOFF_SECTIONS = (
    "Overall progress",
    "Completed this stage",
    "Current architecture",
    "Verification",
    "Known issues",
    "Next actions",
    "Human decision",
)

# Human decision 三字段
_HUMAN_DECISION_FIELDS = ("Question", "Recommendation", "Fallback")


def _agent_dir(repository_path: Path) -> Path:
    """返回目标仓库中 docs/agent/ 的路径。"""
    return repository_path / _AGENT_DIR


# ── TASK.md ──


def task_md_path(repository_path: Path) -> Path:
    """返回 TASK.md 的完整路径。"""
    return _agent_dir(repository_path) / "TASK.md"


def create_task_md(
    repository_path: Path,
    *,
    task_description: str,
    repository_path_str: str,
    base_commit: str,
    constraints: str = "None specified",
) -> Path:
    """创建 TASK.md。已存在时不得覆盖。

    Returns:
        写入文件的路径。

    Raises:
        FileExistsError: TASK.md 已存在。
    """
    path = task_md_path(repository_path)
    if path.exists():
        raise FileExistsError(f"TASK.md already exists: {path}")

    path.parent.mkdir(parents=True, exist_ok=True)

    content = (
        f"# Task\n"
        f"\n"
        f"- **Description**: {task_description}\n"
        f"- **Repository**: {repository_path_str}\n"
        f"- **Base Commit**: {base_commit}\n"
        f"- **Constraints**: {constraints}\n"
        f"- **Created**: {datetime.now(UTC).isoformat()}\n"
    )

    path.write_text(content, encoding="utf-8")
    return path


# ── HANDOFF.md ──


def handoff_md_path(repository_path: Path) -> Path:
    """返回 HANDOFF.md 的完整路径。"""
    return _agent_dir(repository_path) / "HANDOFF.md"


def create_initial_handoff_md(
    repository_path: Path,
    *,
    task_description: str,
    base_commit: str,
) -> Path:
    """创建初始 HANDOFF.md。已存在时不得覆盖。

    Returns:
        写入文件的路径。

    Raises:
        FileExistsError: HANDOFF.md 已存在。
    """
    path = handoff_md_path(repository_path)
    if path.exists():
        raise FileExistsError(f"HANDOFF.md already exists: {path}")

    path.parent.mkdir(parents=True, exist_ok=True)

    content = (
        f"# Handoff\n"
        f"\n"
        f"## Overall progress\n"
        f"Task initialized. No work done yet.\n"
        f"\n"
        f"## Completed this stage\n"
        f"Nothing yet.\n"
        f"\n"
        f"## Current architecture\n"
        f"Not yet modified.\n"
        f"\n"
        f"## Verification\n"
        f"Not yet run.\n"
        f"\n"
        f"## Known issues\n"
        f"None.\n"
        f"\n"
        f"## Next actions\n"
        f"Begin implementing the task.\n"
        f"\n"
        f"## Human decision\n"
        f"Question: None\n"
        f"Recommendation: None\n"
        f"Fallback: None\n"
        f"\n"
        f"---\n"
        f"_Updated: {datetime.now(UTC).isoformat()}_\n"
    )

    path.write_text(content, encoding="utf-8")
    return path


def update_handoff_md(
    repository_path: Path,
    *,
    overall_progress: str,
    completed_this_stage: str,
    current_architecture: str,
    verification: str,
    known_issues: str,
    next_actions: str,
    human_decision: str = "None",
) -> Path:
    """覆盖更新 HANDOFF.md。每个开发阶段结束时调用。"""
    path = handoff_md_path(repository_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    content = (
        f"# Handoff\n"
        f"\n"
        f"## Overall progress\n"
        f"{overall_progress}\n"
        f"\n"
        f"## Completed this stage\n"
        f"{completed_this_stage}\n"
        f"\n"
        f"## Current architecture\n"
        f"{current_architecture}\n"
        f"\n"
        f"## Verification\n"
        f"{verification}\n"
        f"\n"
        f"## Known issues\n"
        f"{known_issues}\n"
        f"\n"
        f"## Next actions\n"
        f"{next_actions}\n"
        f"\n"
        f"## Human decision\n"
        f"{human_decision}\n"
        f"\n"
        f"---\n"
        f"_Updated: {datetime.now(UTC).isoformat()}_\n"
    )

    path.write_text(content, encoding="utf-8")
    return path


# ── DECISIONS.md ──


def decisions_md_path(repository_path: Path) -> Path:
    """返回 DECISIONS.md 的完整路径。"""
    return _agent_dir(repository_path) / "DECISIONS.md"


def create_initial_decisions_md(
    repository_path: Path,
) -> Path:
    """创建初始 DECISIONS.md。已存在时不得覆盖。

    Returns:
        写入文件的路径。

    Raises:
        FileExistsError: DECISIONS.md 已存在。
    """
    path = decisions_md_path(repository_path)
    if path.exists():
        raise FileExistsError(f"DECISIONS.md already exists: {path}")

    path.parent.mkdir(parents=True, exist_ok=True)

    content = (
        f"# Decisions\n"
        f"\n"
        f"Record of important architectural and technical trade-offs.\n"
        f"\n"
        f"_Created: {datetime.now(UTC).isoformat()}_\n"
        f"\n"
        f"## Append-only decision log\n"
        f"\n"
        f"New entries must be appended below. "
        f"Never edit, delete, reorder, or insert content before existing text.\n"
    )

    path.write_text(content, encoding="utf-8")
    return path


def append_decision(
    repository_path: Path,
    *,
    title: str,
    context: str,
    decision: str,
    rationale: str,
) -> Path:
    """向 DECISIONS.md 追加一条决策记录。已存在时不得清空。"""
    path = decisions_md_path(repository_path)

    if path.exists():
        existing = path.read_text(encoding="utf-8")
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        existing = (
            f"# Decisions\n"
            f"\n"
            f"Record of important architectural and technical trade-offs.\n"
            f"\n"
            f"_Created: {datetime.now(UTC).isoformat()}_\n"
            f"\n"
            f"## Append-only decision log\n"
            f"\n"
            f"New entries must be appended below. "
            f"Never edit, delete, reorder, or insert content before existing text.\n"
        )

    entry = (
        f"\n"
        f"## {title}\n"
        f"\n"
        f"- **Context**: {context}\n"
        f"- **Decision**: {decision}\n"
        f"- **Rationale**: {rationale}\n"
        f"- **Date**: {datetime.now(UTC).isoformat()}\n"
        f"\n"
    )

    path.write_text(existing + entry, encoding="utf-8")
    return path


# ── 批量创建 ──


def create_all_dev_docs(
    repository_path: Path,
    *,
    task_description: str,
    repository_path_str: str,
    base_commit: str,
    constraints: str = "None specified",
) -> dict[str, Path]:
    """autonomous-start 时一次性创建三份开发文档。

    在写入任何文件前预检查三份文档是否已存在。
    任一文件已存在时立即抛出 FileExistsError，不覆盖任何文件，
    不创建剩余文件，不允许出现只创建一半的状态。

    Returns:
        {"TASK.md": ..., "HANDOFF.md": ..., "DECISIONS.md": ...}

    Raises:
        FileExistsError: 任一文档已存在。
    """
    task_path = task_md_path(repository_path)
    handoff_path = handoff_md_path(repository_path)
    decisions_path = decisions_md_path(repository_path)

    # 预检查：任一已存在则立即报错，不写入任何文件
    if task_path.exists():
        raise FileExistsError(f"TASK.md already exists: {task_path}")
    if handoff_path.exists():
        raise FileExistsError(f"HANDOFF.md already exists: {handoff_path}")
    if decisions_path.exists():
        raise FileExistsError(f"DECISIONS.md already exists: {decisions_path}")

    # 全部不存在，安全创建
    task_result = create_task_md(
        repository_path,
        task_description=task_description,
        repository_path_str=repository_path_str,
        base_commit=base_commit,
        constraints=constraints,
    )
    handoff_result = create_initial_handoff_md(
        repository_path,
        task_description=task_description,
        base_commit=base_commit,
    )
    decisions_result = create_initial_decisions_md(repository_path)

    return {
        "TASK.md": task_result,
        "HANDOFF.md": handoff_result,
        "DECISIONS.md": decisions_result,
    }


def dev_docs_exist(repository_path: Path) -> bool:
    """检查三份开发文档是否全部存在。"""
    return (
        task_md_path(repository_path).exists()
        and handoff_md_path(repository_path).exists()
        and decisions_md_path(repository_path).exists()
    )


# ══════════════════════════════════════════════════════════════════
# 阶段文档快照与验证
# ══════════════════════════════════════════════════════════════════


class DevDocsSnapshot(NamedTuple):
    """阶段开始前三份文档的内容快照。"""

    task_md: str | None
    handoff_md: str | None
    decisions_md: str | None


class HandoffValidationError(NamedTuple):
    """单条验证错误。"""

    rule: str
    message: str


class HandoffValidationResult(NamedTuple):
    """交接验证结果。"""

    passed: bool
    errors: list[HandoffValidationError]


def take_dev_docs_snapshot(repository_path: Path) -> DevDocsSnapshot:
    """阶段开始前读取三份文档快照。

    文件不存在时对应字段为 None。
    """
    task_path = task_md_path(repository_path)
    handoff_path = handoff_md_path(repository_path)
    decisions_path = decisions_md_path(repository_path)

    return DevDocsSnapshot(
        task_md=task_path.read_text(encoding="utf-8") if task_path.exists() else None,
        handoff_md=(
            handoff_path.read_text(encoding="utf-8") if handoff_path.exists() else None
        ),
        decisions_md=(
            decisions_path.read_text(encoding="utf-8")
            if decisions_path.exists()
            else None
        ),
    )


def _closest_non_exact_h2_heading(
    required: str,
    sections: dict[str, str],
) -> str | None:
    """Return a likely decorated or misspelled protocol heading."""
    candidates = [
        heading
        for heading in sections
        if heading != required
    ]
    if not candidates:
        return None

    required_key = required.casefold()

    best_heading = max(
        candidates,
        key=lambda heading: SequenceMatcher(
            None,
            required_key,
            heading.casefold(),
        ).ratio(),
    )

    best_ratio = SequenceMatcher(
        None,
        required_key,
        best_heading.casefold(),
    ).ratio()

    if best_ratio < 0.75:
        return None

    return best_heading


def _extract_h2_sections(markdown: str) -> dict[str, str]:
    """从 Markdown 文本中提取所有二级标题及其内容。

    Returns:
        {标题文本: 标题下内容} 的字典。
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


def _normalized_human_decision_lines(
    content: str,
) -> list[str]:
    """规范化 Human decision 行，兼容列表符号和 Markdown 粗体。"""
    normalized: list[str] = []

    for raw_line in content.splitlines():
        line = raw_line.strip().replace("**", "")
        line = line.lstrip("-* ").strip()

        if line:
            normalized.append(line)

    return normalized


def _find_agent_resolution_marker(
    content: str,
    *,
    allow_pending_values: bool = False,
) -> str | None:
    """查找 Agent 擅自解决人工决策的字段。

    HANDOFF.md 使用严格模式：出现 Resolution、Resolved、Source
    等字段即拒绝。

    DECISIONS.md 可使用 allow_pending_values=True，允许明确表示
    尚未解决的记录，例如：

    - Status: Pending
    - Resolution: Awaiting human input
    - Resolved: No
    - Source: None
    """
    pending_resolution_values = {
        "awaiting human input",
        "awaiting human decision",
        "awaiting decision",
        "pending",
        "not resolved",
        "unresolved",
        "none",
    }
    unresolved_values = {
        "no",
        "false",
        "pending",
        "not yet",
        "not resolved",
        "unresolved",
        "none",
    }
    empty_source_values = {
        "none",
        "pending",
        "awaiting human input",
        "awaiting human decision",
    }

    for line in _normalized_human_decision_lines(content):
        folded = line.casefold()

        if folded.startswith("final decision:"):
            return line

        if folded.startswith("resolution:"):
            value = folded.partition(":")[2].strip()

            if (
                allow_pending_values
                and value in pending_resolution_values
            ):
                continue

            return line

        if folded.startswith("resolved:"):
            value = folded.partition(":")[2].strip()

            if allow_pending_values and value in unresolved_values:
                continue

            return line

        if folded.startswith("source:"):
            value = folded.partition(":")[2].strip()

            if allow_pending_values and value in empty_source_values:
                continue

            return line

        if folded.startswith("status:"):
            status_value = folded.partition(":")[2].strip()

            if (
                "decided" in status_value
                or "resolved" in status_value
            ):
                return line

    return None


def _human_question_is_pending(
    content: str,
) -> bool:
    """判断 Human decision 中是否存在尚待人工回答的问题。"""
    for line in _normalized_human_decision_lines(content):
        if not line.casefold().startswith("question:"):
            continue

        value = line.partition(":")[2].strip()
        return bool(value) and value.casefold() != "none"

    return False


def _validate_human_decision(content: str) -> HandoffValidationError | None:
    """验证 Human decision 格式以及 Agent 是否越权自决。"""
    stripped = content.strip()

    # 保留旧格式兼容。
    if stripped == "None":
        return None

    values: dict[str, str] = {}

    for line in _normalized_human_decision_lines(content):
        for field in _HUMAN_DECISION_FIELDS:
            prefix = f"{field}:"

            if line.casefold().startswith(prefix.casefold()):
                values[field] = line.partition(":")[2].strip()

    missing = [
        field
        for field in _HUMAN_DECISION_FIELDS
        if field not in values
    ]

    if missing:
        return HandoffValidationError(
            rule="human_decision_format",
            message=(
                "Human decision must contain Question, Recommendation, "
                f"and Fallback. Missing: {', '.join(missing)}"
            ),
        )

    empty = [
        field
        for field, value in values.items()
        if not value
    ]

    if empty:
        return HandoffValidationError(
            rule="human_decision_format",
            message=(
                "Human decision fields must not be empty: "
                f"{', '.join(empty)}"
            ),
        )

    none_fields = {
        field
        for field, value in values.items()
        if value.casefold() == "none"
    }

    if none_fields and len(none_fields) != len(_HUMAN_DECISION_FIELDS):
        return HandoffValidationError(
            rule="human_decision_format",
            message=(
                "Question, Recommendation, and Fallback must either all "
                "be None or all contain values."
            ),
        )

    if _human_question_is_pending(content):
        marker = _find_agent_resolution_marker(content)

        if marker is not None:
            return HandoffValidationError(
                rule="pending_human_decision_agent_resolution",
                message=(
                    "Pending human decision was resolved by the agent: "
                    f"{marker}"
                ),
            )

    return None


def validate_handoff(
    repository_path: Path,
    snapshot: DevDocsSnapshot,
    *,
    stage_completed: bool,
) -> HandoffValidationResult:
    """阶段结束后验证交接。

    验证规则：
    - TASK.md 必须存在，且内容与阶段开始前完全一致；
    - HANDOFF.md 必须存在；
    - 输出 STAGE_COMPLETE 或 TASK_COMPLETE 时，HANDOFF.md 必须相较阶段开始前有实际更新；
    - HANDOFF.md 必须包含必需的二级标题；
    - Human decision 内容必须满足二选一格式；
    - DECISIONS.md 必须存在；
    - 阶段结束后的 DECISIONS.md 必须保持原内容作为前缀，只能不变或追加。

    不会自动修复文档，只返回结构化验证结果。

    Args:
        repository_path: 目标仓库路径。
        snapshot: 阶段开始前的文档快照。
        stage_completed: 是否输出了 STAGE_COMPLETE 或 TASK_COMPLETE。

    Returns:
        HandoffValidationResult(passed=True, errors=[]) 表示全部通过。
    """
    errors: list[HandoffValidationError] = []

    task_path = task_md_path(repository_path)
    handoff_path = handoff_md_path(repository_path)
    decisions_path = decisions_md_path(repository_path)

    # ── TASK.md 必须存在且不变 ──
    if not task_path.exists():
        errors.append(
            HandoffValidationError(
                rule="task_md_exists",
                message="TASK.md does not exist after stage.",
            )
        )
    else:
        current_task = task_path.read_text(encoding="utf-8")
        if snapshot.task_md is not None and current_task != snapshot.task_md:
            errors.append(
                HandoffValidationError(
                    rule="task_md_unchanged",
                    message="TASK.md was modified during the stage.",
                )
            )

    # ── HANDOFF.md 必须存在 ──
    if not handoff_path.exists():
        errors.append(
            HandoffValidationError(
                rule="handoff_md_exists",
                message="HANDOFF.md does not exist after stage.",
            )
        )
    else:
        current_handoff = handoff_path.read_text(encoding="utf-8")

        # ── 阶段完成时 HANDOFF.md 必须有更新 ──
        if stage_completed and snapshot.handoff_md is not None:
            if current_handoff == snapshot.handoff_md:
                errors.append(
                    HandoffValidationError(
                        rule="handoff_md_updated",
                        message=(
                            "HANDOFF.md was not updated after a completed stage."
                        ),
                    )
                )

        # ── 必需二级标题 ──
        sections = _extract_h2_sections(current_handoff)
        for required in REQUIRED_HANDOFF_SECTIONS:
            if required not in sections:
                message = (
                    "HANDOFF.md missing required section: "
                    f"{required}"
                )

                non_exact_heading = (
                    _closest_non_exact_h2_heading(
                        required,
                        sections,
                    )
                )

                if non_exact_heading is not None:
                    message += (
                        "\nExpected exact heading:\n"
                        f"## {required}\n"
                        "Found non-exact heading:\n"
                        f"## {non_exact_heading}"
                    )

                errors.append(
                    HandoffValidationError(
                        rule="handoff_md_section",
                        message=message,
                    )
                )

        # ── Human decision 格式 ──
        if "Human decision" in sections:
            hd_error = _validate_human_decision(sections["Human decision"])
            if hd_error is not None:
                errors.append(hd_error)

    # ── DECISIONS.md 必须存在 ──
    if not decisions_path.exists():
        errors.append(
            HandoffValidationError(
                rule="decisions_md_exists",
                message="DECISIONS.md does not exist after stage.",
            )
        )
    else:
        current_decisions = decisions_path.read_text(encoding="utf-8")

        # ── DECISIONS.md 追加只读 ──
        if snapshot.decisions_md is not None:
            if not current_decisions.startswith(snapshot.decisions_md):
                errors.append(
                    HandoffValidationError(
                        rule="decisions_md_append_only",
                        message=(
                            "DECISIONS.md was modified: existing content was "
                            "deleted or altered (not append-only)."
                        ),
                    )
                )

    # ── 待人工决策不得由 Agent 在 DECISIONS.md 中自行解决 ──
    if handoff_path.exists() and decisions_path.exists():
        checked_handoff = handoff_path.read_text(encoding="utf-8")
        checked_sections = _extract_h2_sections(checked_handoff)
        human_section = checked_sections.get("Human decision", "")

        if _human_question_is_pending(human_section):
            checked_decisions = decisions_path.read_text(encoding="utf-8")

            if (
                snapshot.decisions_md is not None
                and checked_decisions.startswith(snapshot.decisions_md)
            ):
                appended_decisions = checked_decisions[
                    len(snapshot.decisions_md):
                ]
                marker = _find_agent_resolution_marker(
                    appended_decisions,
                    allow_pending_values=True,
                )

                if marker is not None:
                    errors.append(
                        HandoffValidationError(
                            rule=(
                                "pending_human_decision_agent_resolution"
                            ),
                            message=(
                                "Pending human decision was resolved by "
                                f"the agent in DECISIONS.md: {marker}"
                            ),
                        )
                    )

    return HandoffValidationResult(passed=len(errors) == 0, errors=errors)


# ══════════════════════════════════════════════════════════════════
# 阶段快照持久化
# ══════════════════════════════════════════════════════════════════

_SNAPSHOT_FILENAME = "stage-docs-snapshot.json"


def _snapshot_file_path(task_directory: Path) -> Path:
    """返回阶段快照文件路径。"""
    return task_directory / _SNAPSHOT_FILENAME


class HandoffProtocolRepairResult(NamedTuple):
    """Result of a conservative local HANDOFF repair attempt."""

    status: str
    validation: HandoffValidationResult
    repaired_headings: tuple[tuple[str, str], ...]


def _is_protocol_heading_decoration(
    fragment: str,
) -> bool:
    """Return whether text is only a safe heading decoration.

    Numeric prefixes/suffixes and punctuation are accepted. A prefix
    may additionally use the literal word ``stage``. Other words are
    rejected so semantic changes such as ``Not Completed`` cannot be
    normalized automatically.
    """
    remaining = fragment.strip()

    if not remaining:
        return True

    if remaining.casefold().startswith("stage"):
        remaining = remaining[len("stage"):].strip()

    return all(
        not character.isalpha()
        for character in remaining
    )


def _is_safe_decorated_protocol_heading(
    required: str,
    actual: str,
) -> bool:
    """Check whether actual is required plus decoration only."""
    if actual == required:
        return False

    required_key = required.casefold()
    actual_key = actual.casefold()

    start = actual_key.find(required_key)
    if start < 0:
        return False

    if actual_key.find(
        required_key,
        start + len(required_key),
    ) >= 0:
        return False

    prefix = actual[:start]
    suffix = actual[start + len(required):]

    return (
        _is_protocol_heading_decoration(prefix)
        and _is_protocol_heading_decoration(suffix)
    )


def _write_text_atomically(
    path: Path,
    content: str,
) -> None:
    """Atomically replace one UTF-8 text file."""
    fd, temporary_path = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
    )

    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())

        os.replace(temporary_path, path)
    except BaseException:
        try:
            os.unlink(temporary_path)
        except OSError:
            pass
        raise


def try_repair_handoff_protocol(
    repository_path: Path,
    snapshot: DevDocsSnapshot,
    validation: HandoffValidationResult,
    *,
    stage_completed: bool,
) -> HandoffProtocolRepairResult:
    """Repair uniquely identifiable decorated HANDOFF headings.

    Repair is attempted only when every validation failure is a missing
    protocol heading. The function never creates content or changes a
    section body. Every missing heading must have exactly one safe,
    non-conflicting decorated counterpart.

    The repaired document is validated again. If any validation error
    remains, the original bytes are restored atomically.
    """
    not_applicable = HandoffProtocolRepairResult(
        status="not_applicable",
        validation=validation,
        repaired_headings=(),
    )

    if validation.passed or not validation.errors:
        return not_applicable

    if any(
        error.rule != "handoff_md_section"
        for error in validation.errors
    ):
        return not_applicable

    path = handoff_md_path(repository_path)
    if not path.is_file():
        return not_applicable

    original = path.read_text(encoding="utf-8")
    lines = original.splitlines(keepends=True)

    heading_entries: list[tuple[int, str]] = []

    for index, line in enumerate(lines):
        if not line.startswith("## "):
            continue

        title = line[3:].rstrip("\r\n").strip()
        heading_entries.append((index, title))

    exact_titles = {
        title
        for _, title in heading_entries
    }
    missing = [
        required
        for required in REQUIRED_HANDOFF_SECTIONS
        if required not in exact_titles
    ]

    if not missing:
        return not_applicable

    if len(validation.errors) != len(missing):
        return not_applicable

    replacements: dict[int, tuple[str, str]] = {}
    used_indexes: set[int] = set()

    for required in missing:
        candidates = [
            (index, actual)
            for index, actual in heading_entries
            if index not in used_indexes
            and actual not in REQUIRED_HANDOFF_SECTIONS
            and _is_safe_decorated_protocol_heading(
                required,
                actual,
            )
        ]

        if len(candidates) != 1:
            return not_applicable

        index, actual = candidates[0]
        replacements[index] = (actual, required)
        used_indexes.add(index)

    repaired_lines = list(lines)

    for index, (_actual, required) in replacements.items():
        original_line = repaired_lines[index]
        line_ending = original_line[
            len(original_line.rstrip("\r\n")):
        ]
        repaired_lines[index] = (
            f"## {required}{line_ending}"
        )

    repaired = "".join(repaired_lines)

    if repaired == original:
        return not_applicable

    _write_text_atomically(path, repaired)

    repaired_validation = validate_handoff(
        repository_path,
        snapshot,
        stage_completed=stage_completed,
    )

    if repaired_validation.passed:
        return HandoffProtocolRepairResult(
            status="repaired",
            validation=repaired_validation,
            repaired_headings=tuple(
                replacements[index]
                for index in sorted(replacements)
            ),
        )

    _write_text_atomically(path, original)

    if path.read_text(encoding="utf-8") != original:
        raise RuntimeError(
            "HANDOFF protocol repair rollback did not "
            "restore the original file"
        )

    return HandoffProtocolRepairResult(
        status="failed_and_rolled_back",
        validation=validation,
        repaired_headings=(),
    )


def save_stage_snapshot(
    snapshot: DevDocsSnapshot,
    task_directory: Path,
) -> Path:
    """将阶段快照原子写入 task_directory/stage-docs-snapshot.json。

    使用临时文件 + os.replace 实现原子写入。
    不写入 autonomous-state.json。
    """
    payload = {
        "task_md": snapshot.task_md,
        "handoff_md": snapshot.handoff_md,
        "decisions_md": snapshot.decisions_md,
    }
    encoded = json.dumps(payload, ensure_ascii=False, indent=2)

    target = _snapshot_file_path(task_directory)
    fd, tmp_path = tempfile.mkstemp(
        dir=task_directory,
        prefix=".stage-snapshot-",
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


def load_stage_snapshot(
    task_directory: Path,
) -> DevDocsSnapshot | None:
    """从 task_directory 读取阶段快照。文件不存在时返回 None。"""
    path = _snapshot_file_path(task_directory)

    if not path.is_file():
        return None

    text = path.read_text(encoding="utf-8")
    data = json.loads(text)
    return DevDocsSnapshot(
        task_md=data.get("task_md"),
        handoff_md=data.get("handoff_md"),
        decisions_md=data.get("decisions_md"),
    )


def clear_stage_snapshot(
    task_directory: Path,
) -> None:
    """删除阶段快照文件（有效阶段完成后调用）。"""
    path = _snapshot_file_path(task_directory)
    try:
        path.unlink()
    except FileNotFoundError:
        pass
