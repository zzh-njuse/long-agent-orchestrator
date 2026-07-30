"""开发文档交接管理的单元测试。

覆盖：
1. 三份文件均不存在时成功创建
2. TASK.md 已存在时不覆盖，也不创建其他两个文件
3. HANDOFF.md 已存在时不覆盖，也不创建其他文件
4. DECISIONS.md 已存在时不覆盖，也不创建其他文件
5. TASK.md 被修改时验证失败
6. HANDOFF.md 未更新时验证失败
7. HANDOFF.md 缺任一必需章节时验证失败
8. Human decision 为完整三字段时通过
9. Human decision 明确为 None 时通过
10. DECISIONS.md 不变时通过
11. DECISIONS.md 追加时通过
12. DECISIONS.md 删除或改写旧内容时失败
"""

from pathlib import Path

import pytest

from long_agent_orchestrator.handoff_docs import (
    REQUIRED_HANDOFF_SECTIONS,
    create_all_dev_docs,
    create_initial_decisions_md,
    create_initial_handoff_md,
    create_task_md,
    decisions_md_path,
    handoff_md_path,
    take_dev_docs_snapshot,
    task_md_path,
    validate_handoff,
)

# ── 辅助 ──


def _repo_path(tmp_path: Path) -> Path:
    """返回一个模拟仓库路径。"""
    return tmp_path / "repo"


def _create_all_docs(
    repo: Path,
    *,
    task_description: str = "Test task",
    base_commit: str = "abc123",
) -> dict[str, Path]:
    return create_all_dev_docs(
        repo,
        task_description=task_description,
        repository_path_str=str(repo),
        base_commit=base_commit,
    )


# ══════════════════════════════════════════════════════════════════
# 测试 1: 三份文件均不存在时成功创建
# ══════════════════════════════════════════════════════════════════


def test_create_all_dev_docs_success(tmp_path: Path) -> None:
    repo = _repo_path(tmp_path)
    result = _create_all_docs(repo)

    assert "TASK.md" in result
    assert "HANDOFF.md" in result
    assert "DECISIONS.md" in result

    assert task_md_path(repo).exists()
    assert handoff_md_path(repo).exists()
    assert decisions_md_path(repo).exists()


# ══════════════════════════════════════════════════════════════════
# 测试 2: TASK.md 已存在时不覆盖，也不创建其他两个文件
# ══════════════════════════════════════════════════════════════════


def test_create_all_dev_docs_task_exists(tmp_path: Path) -> None:
    repo = _repo_path(tmp_path)
    # 预先创建 TASK.md
    task_path = task_md_path(repo)
    task_path.parent.mkdir(parents=True, exist_ok=True)
    task_path.write_text("original", encoding="utf-8")

    with pytest.raises(FileExistsError, match="TASK.md"):
        _create_all_docs(repo)

    # HANDOFF.md 和 DECISIONS.md 不应被创建
    assert not handoff_md_path(repo).exists()
    assert not decisions_md_path(repo).exists()
    # TASK.md 内容不变
    assert task_path.read_text(encoding="utf-8") == "original"


# ══════════════════════════════════════════════════════════════════
# 测试 3: HANDOFF.md 已存在时不覆盖，也不创建其他文件
# ══════════════════════════════════════════════════════════════════


def test_create_all_dev_docs_handoff_exists(tmp_path: Path) -> None:
    repo = _repo_path(tmp_path)
    handoff_path = handoff_md_path(repo)
    handoff_path.parent.mkdir(parents=True, exist_ok=True)
    handoff_path.write_text("original", encoding="utf-8")

    with pytest.raises(FileExistsError, match="HANDOFF.md"):
        _create_all_docs(repo)

    # TASK.md 和 DECISIONS.md 不应被创建
    assert not task_md_path(repo).exists()
    assert not decisions_md_path(repo).exists()


# ══════════════════════════════════════════════════════════════════
# 测试 4: DECISIONS.md 已存在时不覆盖，也不创建其他文件
# ══════════════════════════════════════════════════════════════════


def test_create_all_dev_docs_decisions_exists(tmp_path: Path) -> None:
    repo = _repo_path(tmp_path)
    decisions_path = decisions_md_path(repo)
    decisions_path.parent.mkdir(parents=True, exist_ok=True)
    decisions_path.write_text("original", encoding="utf-8")

    with pytest.raises(FileExistsError, match="DECISIONS.md"):
        _create_all_docs(repo)

    # TASK.md 和 HANDOFF.md 不应被创建
    assert not task_md_path(repo).exists()
    assert not handoff_md_path(repo).exists()


# ══════════════════════════════════════════════════════════════════
# 单文件创建函数也不得覆盖
# ══════════════════════════════════════════════════════════════════


def test_create_task_md_refuses_overwrite(tmp_path: Path) -> None:
    repo = _repo_path(tmp_path)
    create_task_md(
        repo,
        task_description="first",
        repository_path_str=str(repo),
        base_commit="a",
    )
    with pytest.raises(FileExistsError, match="TASK.md"):
        create_task_md(
            repo,
            task_description="second",
            repository_path_str=str(repo),
            base_commit="b",
        )


def test_create_initial_handoff_md_refuses_overwrite(tmp_path: Path) -> None:
    repo = _repo_path(tmp_path)
    create_initial_handoff_md(repo, task_description="first", base_commit="a")
    with pytest.raises(FileExistsError, match="HANDOFF.md"):
        create_initial_handoff_md(repo, task_description="second", base_commit="b")


def test_create_initial_decisions_md_refuses_overwrite(tmp_path: Path) -> None:
    repo = _repo_path(tmp_path)
    create_initial_decisions_md(repo)
    with pytest.raises(FileExistsError, match="DECISIONS.md"):
        create_initial_decisions_md(repo)


# ══════════════════════════════════════════════════════════════════
# 测试 5: TASK.md 被修改时验证失败
# ══════════════════════════════════════════════════════════════════


def test_validate_task_md_modified_fails(tmp_path: Path) -> None:
    repo = _repo_path(tmp_path)
    _create_all_docs(repo)

    snapshot = take_dev_docs_snapshot(repo)

    # 修改 TASK.md
    task_md_path(repo).write_text("MODIFIED TASK", encoding="utf-8")

    result = validate_handoff(repo, snapshot, stage_completed=True)
    assert not result.passed
    assert any(e.rule == "task_md_unchanged" for e in result.errors)


# ══════════════════════════════════════════════════════════════════
# 测试 6: HANDOFF.md 未更新时验证失败
# ══════════════════════════════════════════════════════════════════


def test_validate_handoff_md_not_updated_fails(tmp_path: Path) -> None:
    repo = _repo_path(tmp_path)
    _create_all_docs(repo)

    snapshot = take_dev_docs_snapshot(repo)

    # HANDOFF.md 未修改，但 stage_completed=True
    result = validate_handoff(repo, snapshot, stage_completed=True)
    assert not result.passed
    assert any(e.rule == "handoff_md_updated" for e in result.errors)


# ══════════════════════════════════════════════════════════════════
# 测试 7: HANDOFF.md 缺任一必需章节时验证失败
# ══════════════════════════════════════════════════════════════════


@pytest.mark.parametrize("missing_section", REQUIRED_HANDOFF_SECTIONS)
def test_validate_handoff_md_missing_section_fails(
    tmp_path: Path,
    missing_section: str,
) -> None:
    repo = _repo_path(tmp_path)
    _create_all_docs(repo)

    snapshot = take_dev_docs_snapshot(repo)

    # 构造缺少某个章节的 HANDOFF.md
    sections = list(REQUIRED_HANDOFF_SECTIONS)
    sections.remove(missing_section)

    content = "# Handoff\n\n"
    for section in sections:
        if section == "Human decision":
            content += (
                "## Human decision\n"
                "Question: None\n"
                "Recommendation: None\n"
                "Fallback: None\n\n"
            )
        else:
            content += f"## {section}\nSome content.\n\n"
    content += "---\n_Updated: 2026-01-01T00:00:00+00:00_\n"

    handoff_md_path(repo).write_text(content, encoding="utf-8")

    result = validate_handoff(repo, snapshot, stage_completed=False)
    assert not result.passed
    assert any(
        e.rule == "handoff_md_section" and missing_section in e.message
        for e in result.errors
    )


# ══════════════════════════════════════════════════════════════════
# 测试 8: Human decision 为完整三字段时通过
# ══════════════════════════════════════════════════════════════════


def test_validate_human_decision_three_fields_passes(tmp_path: Path) -> None:
    repo = _repo_path(tmp_path)
    _create_all_docs(repo)

    snapshot = take_dev_docs_snapshot(repo)

    # 更新 HANDOFF.md，Human decision 包含三字段
    content = (
        "# Handoff\n\n"
        "## Overall progress\nDone.\n\n"
        "## Completed this stage\nAll.\n\n"
        "## Current architecture\nOK.\n\n"
        "## Verification\nPassed.\n\n"
        "## Known issues\nNone.\n\n"
        "## Next actions\nFinish.\n\n"
        "## Human decision\n"
        "Question: Should we deploy?\n"
        "Recommendation: Yes, deploy to staging.\n"
        "Fallback: Rollback.\n\n"
        "---\n_Updated: 2026-01-01T00:00:00+00:00_\n"
    )
    handoff_md_path(repo).write_text(content, encoding="utf-8")

    result = validate_handoff(repo, snapshot, stage_completed=True)
    # 不应有 human_decision_format 错误
    assert not any(e.rule == "human_decision_format" for e in result.errors)


# ══════════════════════════════════════════════════════════════════
# 测试 9: Human decision 明确为 None 时通过
# ══════════════════════════════════════════════════════════════════


def test_validate_human_decision_explicit_none_passes(tmp_path: Path) -> None:
    repo = _repo_path(tmp_path)
    _create_all_docs(repo)

    snapshot = take_dev_docs_snapshot(repo)

    # 更新 HANDOFF.md，Human decision 明确为 None 三字段
    content = (
        "# Handoff\n\n"
        "## Overall progress\nDone.\n\n"
        "## Completed this stage\nAll.\n\n"
        "## Current architecture\nOK.\n\n"
        "## Verification\nPassed.\n\n"
        "## Known issues\nNone.\n\n"
        "## Next actions\nFinish.\n\n"
        "## Human decision\n"
        "Question: None\n"
        "Recommendation: None\n"
        "Fallback: None\n\n"
        "---\n_Updated: 2026-01-01T00:00:00+00:00_\n"
    )
    handoff_md_path(repo).write_text(content, encoding="utf-8")

    result = validate_handoff(repo, snapshot, stage_completed=True)
    assert not any(e.rule == "human_decision_format" for e in result.errors)


# ══════════════════════════════════════════════════════════════════
# 测试 10: DECISIONS.md 不变时通过
# ══════════════════════════════════════════════════════════════════


def test_validate_decisions_md_unchanged_passes(tmp_path: Path) -> None:
    repo = _repo_path(tmp_path)
    _create_all_docs(repo)

    snapshot = take_dev_docs_snapshot(repo)

    # 更新 HANDOFF.md 以通过其他检查
    content = (
        "# Handoff\n\n"
        "## Overall progress\nDone.\n\n"
        "## Completed this stage\nAll.\n\n"
        "## Current architecture\nOK.\n\n"
        "## Verification\nPassed.\n\n"
        "## Known issues\nNone.\n\n"
        "## Next actions\nFinish.\n\n"
        "## Human decision\n"
        "Question: None\n"
        "Recommendation: None\n"
        "Fallback: None\n\n"
        "---\n_Updated: 2026-01-01T00:00:00+00:00_\n"
    )
    handoff_md_path(repo).write_text(content, encoding="utf-8")

    # DECISIONS.md 不变
    result = validate_handoff(repo, snapshot, stage_completed=True)
    assert not any(e.rule == "decisions_md_append_only" for e in result.errors)


# ══════════════════════════════════════════════════════════════════
# 测试 11: DECISIONS.md 追加时通过
# ══════════════════════════════════════════════════════════════════


def test_validate_decisions_md_appended_passes(tmp_path: Path) -> None:
    repo = _repo_path(tmp_path)
    _create_all_docs(repo)

    snapshot = take_dev_docs_snapshot(repo)

    # 更新 HANDOFF.md
    content = (
        "# Handoff\n\n"
        "## Overall progress\nDone.\n\n"
        "## Completed this stage\nAll.\n\n"
        "## Current architecture\nOK.\n\n"
        "## Verification\nPassed.\n\n"
        "## Known issues\nNone.\n\n"
        "## Next actions\nFinish.\n\n"
        "## Human decision\n"
        "Question: None\n"
        "Recommendation: None\n"
        "Fallback: None\n\n"
        "---\n_Updated: 2026-01-01T00:00:00+00:00_\n"
    )
    handoff_md_path(repo).write_text(content, encoding="utf-8")

    # 追加 DECISIONS.md
    original = decisions_md_path(repo).read_text(encoding="utf-8")
    decisions_md_path(repo).write_text(
        original + "\n## New Decision\n\n- **Context**: test\n",
        encoding="utf-8",
    )

    result = validate_handoff(repo, snapshot, stage_completed=True)
    assert not any(e.rule == "decisions_md_append_only" for e in result.errors)


# ══════════════════════════════════════════════════════════════════
# 测试 12: DECISIONS.md 删除或改写旧内容时失败
# ══════════════════════════════════════════════════════════════════


def test_validate_decisions_md_modified_fails(tmp_path: Path) -> None:
    repo = _repo_path(tmp_path)
    _create_all_docs(repo)

    snapshot = take_dev_docs_snapshot(repo)

    # 更新 HANDOFF.md
    content = (
        "# Handoff\n\n"
        "## Overall progress\nDone.\n\n"
        "## Completed this stage\nAll.\n\n"
        "## Current architecture\nOK.\n\n"
        "## Verification\nPassed.\n\n"
        "## Known issues\nNone.\n\n"
        "## Next actions\nFinish.\n\n"
        "## Human decision\n"
        "Question: None\n"
        "Recommendation: None\n"
        "Fallback: None\n\n"
        "---\n_Updated: 2026-01-01T00:00:00+00:00_\n"
    )
    handoff_md_path(repo).write_text(content, encoding="utf-8")

    # 改写 DECISIONS.md（不是追加，而是替换开头）
    decisions_md_path(repo).write_text(
        "# Decisions\n\nMODIFIED CONTENT\n",
        encoding="utf-8",
    )

    result = validate_handoff(repo, snapshot, stage_completed=True)
    assert not result.passed
    assert any(e.rule == "decisions_md_append_only" for e in result.errors)


# ══════════════════════════════════════════════════════════════════
# 额外: 初始 HANDOFF.md 包含正确的 Human decision 三字段模板
# ══════════════════════════════════════════════════════════════════


def test_initial_handoff_has_explicit_none_human_decision(tmp_path: Path) -> None:
    repo = _repo_path(tmp_path)
    _create_all_docs(repo)

    content = handoff_md_path(repo).read_text(encoding="utf-8")
    assert "Question: None" in content
    assert "Recommendation: None" in content
    assert "Fallback: None" in content


# ══════════════════════════════════════════════════════════════════
# 额外: Human decision 格式不合法时验证失败
# ══════════════════════════════════════════════════════════════════


def test_validate_human_decision_invalid_fails(tmp_path: Path) -> None:
    repo = _repo_path(tmp_path)
    _create_all_docs(repo)

    snapshot = take_dev_docs_snapshot(repo)

    # Human decision 只写了模糊的 None（不是三字段格式）
    content = (
        "# Handoff\n\n"
        "## Overall progress\nDone.\n\n"
        "## Completed this stage\nAll.\n\n"
        "## Current architecture\nOK.\n\n"
        "## Verification\nPassed.\n\n"
        "## Known issues\nNone.\n\n"
        "## Next actions\nFinish.\n\n"
        "## Human decision\n"
        "Needs review\n\n"
        "---\n_Updated: 2026-01-01T00:00:00+00:00_\n"
    )
    handoff_md_path(repo).write_text(content, encoding="utf-8")

    result = validate_handoff(repo, snapshot, stage_completed=True)
    assert not result.passed
    assert any(e.rule == "human_decision_format" for e in result.errors)


# ══════════════════════════════════════════════════════════════════
# 额外: TASK.md 不存在时验证失败
# ══════════════════════════════════════════════════════════════════


def test_validate_task_md_missing_fails(tmp_path: Path) -> None:
    repo = _repo_path(tmp_path)
    _create_all_docs(repo)

    snapshot = take_dev_docs_snapshot(repo)

    # 删除 TASK.md
    task_md_path(repo).unlink()

    result = validate_handoff(repo, snapshot, stage_completed=False)
    assert not result.passed
    assert any(e.rule == "task_md_exists" for e in result.errors)


# ══════════════════════════════════════════════════════════════════
# 额外: HANDOFF.md 不存在时验证失败
# ══════════════════════════════════════════════════════════════════


def test_validate_handoff_md_missing_fails(tmp_path: Path) -> None:
    repo = _repo_path(tmp_path)
    _create_all_docs(repo)

    snapshot = take_dev_docs_snapshot(repo)

    # 删除 HANDOFF.md
    handoff_md_path(repo).unlink()

    result = validate_handoff(repo, snapshot, stage_completed=False)
    assert not result.passed
    assert any(e.rule == "handoff_md_exists" for e in result.errors)


# ══════════════════════════════════════════════════════════════════
# 额外: DECISIONS.md 不存在时验证失败
# ══════════════════════════════════════════════════════════════════


def test_validate_decisions_md_missing_fails(tmp_path: Path) -> None:
    repo = _repo_path(tmp_path)
    _create_all_docs(repo)

    snapshot = take_dev_docs_snapshot(repo)

    # 删除 DECISIONS.md
    decisions_md_path(repo).unlink()

    result = validate_handoff(repo, snapshot, stage_completed=False)
    assert not result.passed
    assert any(e.rule == "decisions_md_exists" for e in result.errors)


# ══════════════════════════════════════════════════════════════════
# 额外: 完整正确交接验证通过
# ══════════════════════════════════════════════════════════════════


def test_validate_full_correct_handoff_passes(tmp_path: Path) -> None:
    repo = _repo_path(tmp_path)
    _create_all_docs(repo)

    snapshot = take_dev_docs_snapshot(repo)

    # 更新 HANDOFF.md
    content = (
        "# Handoff\n\n"
        "## Overall progress\nStage 1 done.\n\n"
        "## Completed this stage\nImplemented feature X.\n\n"
        "## Current architecture\nAdded module foo.\n\n"
        "## Verification\nAll tests pass.\n\n"
        "## Known issues\nNone.\n\n"
        "## Next actions\nImplement feature Y.\n\n"
        "## Human decision\n"
        "Question: None\n"
        "Recommendation: None\n"
        "Fallback: None\n\n"
        "---\n_Updated: 2026-01-01T00:00:00+00:00_\n"
    )
    handoff_md_path(repo).write_text(content, encoding="utf-8")

    # 追加 DECISIONS.md
    original = decisions_md_path(repo).read_text(encoding="utf-8")
    decisions_md_path(repo).write_text(
        original + "\n## Decision 1\n\n- **Context**: test\n",
        encoding="utf-8",
    )

    result = validate_handoff(repo, snapshot, stage_completed=True)
    assert result.passed
    assert result.errors == []


# ══════════════════════════════════════════════════════════════════
# 额外: 快照正确读取文件内容
# ══════════════════════════════════════════════════════════════════


def test_snapshot_reads_all_three_docs(tmp_path: Path) -> None:
    repo = _repo_path(tmp_path)
    _create_all_docs(repo)

    snapshot = take_dev_docs_snapshot(repo)
    assert snapshot.task_md is not None
    assert snapshot.handoff_md is not None
    assert snapshot.decisions_md is not None
    assert "Test task" in snapshot.task_md
    assert "# Handoff" in snapshot.handoff_md
    assert "# Decisions" in snapshot.decisions_md


def test_snapshot_returns_none_for_missing_files(tmp_path: Path) -> None:
    repo = _repo_path(tmp_path)
    # 不创建任何文件
    snapshot = take_dev_docs_snapshot(repo)
    assert snapshot.task_md is None
    assert snapshot.handoff_md is None
    assert snapshot.decisions_md is None


def test_validate_handoff_reports_non_exact_heading(
    tmp_path: Path,
) -> None:
    """A decorated protocol heading is reported explicitly."""
    repository_path = tmp_path / "repo"
    agent_dir = repository_path / "docs" / "agent"
    agent_dir.mkdir(parents=True)

    task_path = agent_dir / "TASK.md"
    handoff_path = agent_dir / "HANDOFF.md"
    decisions_path = agent_dir / "DECISIONS.md"

    task_path.write_text(
        "# Task\n\nTest exact headings.\n",
        encoding="utf-8",
    )
    decisions_path.write_text(
        "# Decisions\n",
        encoding="utf-8",
    )

    initial_handoff = (
        "# Handoff\n\n"
        "## Overall progress\nInitialized.\n\n"
        "## Completed this stage\nNothing yet.\n\n"
        "## Current architecture\nNone.\n\n"
        "## Verification\nNot run.\n\n"
        "## Known issues\nNone.\n\n"
        "## Next actions\nBegin work.\n\n"
        "## Human decision\n"
        "Question: None\n"
        "Recommendation: None\n"
        "Fallback: None\n"
    )

    handoff_path.write_text(
        initial_handoff,
        encoding="utf-8",
    )

    snapshot = take_dev_docs_snapshot(repository_path)

    invalid_handoff = initial_handoff.replace(
        "## Completed this stage\n",
        "## Completed this stage (015)\n",
        1,
    ).replace(
        "Nothing yet.",
        "Stage work completed.",
        1,
    )

    handoff_path.write_text(
        invalid_handoff,
        encoding="utf-8",
    )

    result = validate_handoff(
        repository_path,
        snapshot,
        stage_completed=True,
    )

    assert result.passed is False

    error = next(
        error
        for error in result.errors
        if error.rule == "handoff_md_section"
        and "Completed this stage" in error.message
    )

    assert (
        "Expected exact heading:\n"
        "## Completed this stage"
        in error.message
    )
    assert (
        "Found non-exact heading:\n"
        "## Completed this stage (015)"
        in error.message
    )
