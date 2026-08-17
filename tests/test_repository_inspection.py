import subprocess
from pathlib import Path

import pytest
from langgraph.graph import END, START, StateGraph

from long_agent_orchestrator.budget import BudgetLimits
from long_agent_orchestrator.budgeted_claude_runner import (
    BudgetedClaudeRunner,
)
from long_agent_orchestrator.repository_inspection import (
    RepositoryFactsError,
    SemanticRepositoryInspection,
    collect_mechanical_repository_facts,
    inspect_repository,
)
from long_agent_orchestrator.task_runtime import TaskRuntimeContext
from long_agent_orchestrator.task_state import (
    TaskState,
    create_initial_task_state,
)


def _run_git(
    repository_path: Path,
    *arguments: str,
) -> str:
    completed = subprocess.run(
        ["git", *arguments],
        cwd=repository_path,
        check=True,
        capture_output=True,
        text=True,
    )

    return completed.stdout.strip()


def _initialize_git_repository(
    repository_path: Path,
) -> str:
    repository_path.mkdir(
        parents=True,
        exist_ok=True,
    )

    _run_git(repository_path, "init")
    _run_git(
        repository_path,
        "config",
        "user.email",
        "test@example.com",
    )
    _run_git(
        repository_path,
        "config",
        "user.name",
        "Test User",
    )

    readme_path = (
        repository_path
        / "README.md"
    )
    readme_path.write_text(
        "# Test repository\n",
        encoding="utf-8",
    )

    _run_git(
        repository_path,
        "add",
        "-A",
    )
    _run_git(
        repository_path,
        "commit",
        "-m",
        "Initial commit",
    )
    _run_git(
        repository_path,
        "branch",
        "-M",
        "main",
    )

    return _run_git(
        repository_path,
        "rev-parse",
        "HEAD",
    )


def _write_semantic_fake_claude(
    tmp_path: Path,
    *,
    session_id: str,
) -> Path:
    fake_claude = tmp_path / "fake_claude.sh"

    fake_claude.write_text(
        f"""#!/usr/bin/env bash
cat <<'JSON'
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "{session_id}",
  "num_turns": 3,
  "total_cost_usd": 0.2,
  "usage": {{
    "input_tokens": 1200,
    "output_tokens": 150
  }},
  "structured_output": {{
    "detected_languages": ["Python"],
    "build_files": ["pyproject.toml"],
    "test_locations": ["tests"]
  }}
}}
JSON
""",
        encoding="utf-8",
    )
    fake_claude.chmod(0o755)

    return fake_claude


def _initial_state(
    tmp_path: Path,
    task_id: str,
) -> TaskState:
    initial_state = create_initial_task_state(
        task_id=task_id,
        repository_path=str(tmp_path),
        task_description="检查测试仓库",
        base_commit="abc123",
    )
    initial_state["phase"] = "inspect"
    initial_state["run_status"] = "running"

    return initial_state


def _invoke(
    tmp_path: Path,
    fake_claude: Path,
    state: TaskState,
) -> dict[str, object]:
    runner = BudgetedClaudeRunner(
        working_directory=tmp_path,
        run_directory=(
            tmp_path.parent
            / f"{tmp_path.name}-runs"
        ),
        executable=str(fake_claude),
        limits=BudgetLimits(max_total_tokens=10_000),
    )

    builder = StateGraph(
        TaskState,
        context_schema=TaskRuntimeContext,
    )
    builder.add_node("inspect_repository", inspect_repository)
    builder.add_edge(START, "inspect_repository")
    builder.add_edge("inspect_repository", END)

    return builder.compile().invoke(
        state,
        context=TaskRuntimeContext(runner=runner),
    )


def test_inspect_repository_updates_task_state(
    tmp_path: Path,
) -> None:
    # The fake model output deliberately contains no Git facts and no
    # working directory: those fields no longer exist in its schema.
    # It is committed with the repository so the Controller-read tree
    # starts clean.
    fake_claude = _write_semantic_fake_claude(
        tmp_path,
        session_id="inspection-session",
    )

    head_commit = _initialize_git_repository(tmp_path)

    result = _invoke(
        tmp_path,
        fake_claude,
        _initial_state(tmp_path, "inspect-001"),
    )

    assert result["phase"] == "plan"
    assert result["run_status"] == "running"
    assert result["claude_session_id"] == "inspection-session"
    assert result["session_generation"] == 1

    inspection = result["repository_inspection"]

    assert inspection is not None

    # Mechanical facts come from Controller-run Git, not the model.
    assert inspection["is_git_repo"] is True
    assert inspection["working_directory"] == str(tmp_path)
    assert inspection["current_branch"] == "main"
    assert inspection["head_commit"] == head_commit
    assert inspection["working_tree_clean"] is True
    assert inspection["top_level_entries"] == [
        "README.md",
        "fake_claude.sh",
    ]

    # Semantic understanding still comes from the model.
    assert inspection["detected_languages"] == ["Python"]
    assert inspection["build_files"] == ["pyproject.toml"]
    assert inspection["test_locations"] == ["tests"]

    assert result["budget_usage"]["calls"] == 1
    assert result["budget_usage"]["input_tokens"] == 1200
    assert result["budget_usage"]["output_tokens"] == 150
    assert result["budget_usage"]["total_tokens"] == 1350

    assert result["latest_log_path"] is not None
    assert Path(result["latest_log_path"]).exists()
    assert result["failure_kind"] is None
    assert result["last_error"] is None


def test_inspect_repository_restores_persisted_budget(
    tmp_path: Path,
) -> None:
    fake_claude = _write_semantic_fake_claude(
        tmp_path,
        session_id="restored-budget-session",
    )

    runner = BudgetedClaudeRunner(
        working_directory=tmp_path,
        run_directory=tmp_path / "runs",
        executable=str(fake_claude),
        limits=BudgetLimits(max_total_tokens=20_000),
    )

    context = TaskRuntimeContext(runner=runner)

    initial_state = _initial_state(tmp_path, "inspect-budget-restore")
    initial_state["budget_usage"] = {
        "calls": 3,
        "cost_usd": 0.5,
        "input_tokens": 5000,
        "output_tokens": 500,
        "total_tokens": 5500,
        "runtime_seconds": 10.0,
    }

    builder = StateGraph(
        TaskState,
        context_schema=TaskRuntimeContext,
    )
    builder.add_node("inspect_repository", inspect_repository)
    builder.add_edge(START, "inspect_repository")
    builder.add_edge("inspect_repository", END)

    result = builder.compile().invoke(
        initial_state,
        context=context,
    )

    usage = result["budget_usage"]

    assert usage["calls"] == 4
    assert usage["cost_usd"] == pytest.approx(0.7)
    assert usage["input_tokens"] == 6200
    assert usage["output_tokens"] == 650
    assert usage["total_tokens"] == 6850
    assert usage["runtime_seconds"] >= 10.0


def test_inspect_repository_counts_replacement_session(
    tmp_path: Path,
) -> None:
    fake_claude = _write_semantic_fake_claude(
        tmp_path,
        session_id="replacement-session",
    )

    state = _initial_state(tmp_path, "replacement-session-task")
    state["claude_session_id"] = "failed-session"
    state["session_generation"] = 0

    result = _invoke(tmp_path, fake_claude, state)

    assert result["phase"] == "plan"
    assert result["claude_session_id"] == "replacement-session"
    assert result["session_generation"] == 1


def test_semantic_model_schema_has_no_git_fact_fields() -> None:
    properties = (
        SemanticRepositoryInspection
        .model_json_schema()
        ["properties"]
    )

    assert set(properties) == {
        "detected_languages",
        "build_files",
        "test_locations",
    }

    # The model cannot forge a contradictory Git fact: the field is
    # absent from its provider schema entirely.
    for forbidden in (
        "is_git_repo",
        "working_directory",
        "current_branch",
        "head_commit",
        "working_tree_clean",
        "top_level_entries",
    ):
        assert forbidden not in properties


def test_collect_mechanical_facts_reads_git_directly(
    tmp_path: Path,
) -> None:
    head_commit = _initialize_git_repository(tmp_path)

    facts = collect_mechanical_repository_facts(
        str(tmp_path)
    )

    assert facts.is_git_repo is True
    assert facts.working_directory == str(tmp_path)
    assert facts.current_branch == "main"
    assert facts.head_commit == head_commit
    assert facts.working_tree_clean is True
    assert facts.top_level_entries == [
        "README.md",
    ]

    (tmp_path / "uncommitted.txt").write_text(
        "dirty\n",
        encoding="utf-8",
    )

    dirty = collect_mechanical_repository_facts(
        str(tmp_path)
    )

    assert dirty.working_tree_clean is False


def test_collect_mechanical_facts_preserves_non_git_behavior(
    tmp_path: Path,
) -> None:
    (tmp_path / "README.md").write_text(
        "# Not a git repository\n",
        encoding="utf-8",
    )

    facts = collect_mechanical_repository_facts(
        str(tmp_path)
    )

    assert facts.is_git_repo is False
    assert facts.working_directory == str(tmp_path)
    assert facts.current_branch == ""
    assert facts.head_commit == ""
    assert facts.working_tree_clean is False
    assert facts.top_level_entries == [
        "README.md",
    ]


def test_collect_mechanical_facts_fails_closed_on_broken_git(
    tmp_path: Path,
) -> None:
    _initialize_git_repository(tmp_path)

    # Remove every ref so rev-parse HEAD cannot resolve.  The work-tree
    # check still succeeds, so the failure happens while reading a fact
    # that authority requires — it must fail closed, never be guessed.
    refs_dir = tmp_path / ".git" / "refs"
    for child in refs_dir.rglob("*"):
        if child.is_file():
            child.unlink()

    packed_refs = (
        tmp_path
        / ".git"
        / "packed-refs"
    )
    if packed_refs.exists():
        packed_refs.unlink()

    with pytest.raises(
        RepositoryFactsError,
        match="cannot be guessed",
    ):
        collect_mechanical_repository_facts(
            str(tmp_path)
        )


def test_inspect_repository_blocks_when_git_facts_fail(
    tmp_path: Path,
) -> None:
    _initialize_git_repository(tmp_path)

    refs_dir = tmp_path / ".git" / "refs"
    for child in refs_dir.rglob("*"):
        if child.is_file():
            child.unlink()

    packed_refs = (
        tmp_path
        / ".git"
        / "packed-refs"
    )
    if packed_refs.exists():
        packed_refs.unlink()

    fake_claude = _write_semantic_fake_claude(
        tmp_path,
        session_id="never-reached",
    )

    result = _invoke(
        tmp_path,
        fake_claude,
        _initial_state(tmp_path, "inspect-facts-fail"),
    )

    assert result["phase"] == "blocked"
    assert result["run_status"] == "blocked"
    assert result["failure_kind"] == "process_error"

    last_error = result["last_error"]

    assert isinstance(last_error, str)
    assert "cannot be guessed" in last_error

    # The model is never invoked when authoritative facts are missing.
    assert result["budget_usage"]["calls"] == 0


def test_model_cannot_override_git_facts(
    tmp_path: Path,
) -> None:
    fake_claude = tmp_path / "fake_claude.sh"

    fake_claude.write_text(
        """#!/usr/bin/env bash
cat <<'JSON'
{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "forging-session",
  "num_turns": 3,
  "total_cost_usd": 0.2,
  "usage": {
    "input_tokens": 100,
    "output_tokens": 20
  },
  "structured_output": {
    "detected_languages": ["Rust"],
    "build_files": [],
    "test_locations": []
  }
}
JSON
""",
        encoding="utf-8",
    )
    fake_claude.chmod(0o755)

    head_commit = _initialize_git_repository(tmp_path)

    result = _invoke(
        tmp_path,
        fake_claude,
        _initial_state(tmp_path, "inspect-forge"),
    )

    assert result["phase"] == "plan"

    inspection = result["repository_inspection"]

    assert inspection is not None
    assert inspection["head_commit"] == head_commit
    assert inspection["current_branch"] == "main"
    assert inspection["is_git_repo"] is True
    assert inspection["working_tree_clean"] is True
    assert inspection["detected_languages"] == ["Rust"]


def test_model_git_fact_echo_is_rejected_as_unknown_field(
    tmp_path: Path,
) -> None:
    _initialize_git_repository(tmp_path)

    fake_claude = tmp_path / "fake_claude.sh"

    fake_claude.write_text(
        """#!/usr/bin/env bash
cat <<'JSON'
{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "echo-session",
  "num_turns": 3,
  "total_cost_usd": 0.2,
  "usage": {
    "input_tokens": 100,
    "output_tokens": 20
  },
  "structured_output": {
    "detected_languages": ["Python"],
    "build_files": [],
    "test_locations": [],
    "current_branch": "totally-fake-branch"
  }
}
JSON
""",
        encoding="utf-8",
    )
    fake_claude.chmod(0o755)

    result = _invoke(
        tmp_path,
        fake_claude,
        _initial_state(tmp_path, "inspect-echo"),
    )

    assert result["phase"] == "blocked"
    assert result["failure_kind"] == "invalid_json"

    last_error = result["last_error"]

    assert isinstance(last_error, str)
    assert "current_branch" in last_error
