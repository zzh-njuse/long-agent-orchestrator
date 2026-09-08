"""Tests: Requirement Contract vs Authoritative Reference source authority.

Covers the hotfix separating Requirement Contract Sources from Authoritative
Reference Sources:

- TEST 1   one Requirement Contract alone still works
- TEST 2   Requirement Contract + ordinary Markdown reference succeeds
- TEST 3   reference-only start fails before Development
- TEST 4   duplicate path across requirement/reference roles fails
- TEST 5   new Revision manifest explicitly records source roles
- TEST 6   revision identity changes when source role changes
- TEST 7   tampering manifest role after creation fails closed
- TEST 8   schema-v1 historical revision remains readable (contract role)
- TEST 9   parse_frozen_requirement_revision parses only contract sources
- TEST 10  reference prose resembling a Requirement creates no Requirement
- TEST 11  frozen source loader exposes role to Phase A/B/Auditor context
- TEST 12  Auditor prompt distinguishes contracts from references
- TEST 13  reference drift triggers requirement_revision_required path
- TEST 14  contract source drift remains unchanged
- TEST 15  reference files freeze exact bytes; corruption fails closed
- TEST 16  multi-contract semantics incl. duplicate IDs across contracts
- TEST 17  legacy start with neither argument remains legacy
- TEST 18  --requirement-file implies persistent PLAN + approval gate
- TEST 19  invalid Requirement Contract fails before model invocation
- TEST 20  ordinary headings in references obey no Requirement format
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from long_agent_orchestrator.audit_runtime import (
    active_requirement_revision_path,
)
from long_agent_orchestrator.autonomous_plan import (
    load_autonomous_plan,
)
from long_agent_orchestrator.autonomous_state import (
    AutonomousState,
    load_autonomous_state,
    save_autonomous_state,
)
from long_agent_orchestrator.cli import (
    _task_directory,
    main,
)
from long_agent_orchestrator.phase_a_audit_planning import (
    build_phase_a_audit_prompt,
)
from long_agent_orchestrator.phase_b_audit_context import (
    PhaseBAuditContext,
)
from long_agent_orchestrator.phase_b_audit_prompt import (
    build_phase_b_audit_prompt,
)
from long_agent_orchestrator.phase_b_final_verdict_prompt import (
    build_phase_b_final_verdict_prompt,
)
from long_agent_orchestrator.requirement_bootstrap import (
    RequirementBootstrapError,
    bootstrap_authoritative_requirement_revision,
)
from long_agent_orchestrator.requirement_revision import (
    ROLE_AUTHORITATIVE_REFERENCE,
    ROLE_REQUIREMENT_CONTRACT,
    RequirementRevisionIntegrityError,
    RequirementRevisionSourceError,
    compare_requirement_sources,
    create_requirement_revision,
    load_frozen_requirement_sources,
    load_requirement_revision,
    parse_frozen_requirement_revision,
    requirement_revision_path,
)
from long_agent_orchestrator.requirement_source_authority import (
    enforce_requirement_source_authority,
)

_CONTRACT_MARKER = (
    "----- BEGIN FROZEN REQUIREMENT CONTRACT SOURCE -----"
)
_REFERENCE_MARKER = (
    "----- BEGIN FROZEN AUTHORITATIVE REFERENCE SOURCE -----"
)


def _requirement_markdown(
    requirement_id: str,
    *,
    behavior: str = "Perform the behavior.",
) -> str:
    return f"""\
### {requirement_id} — Example

Required: yes
Verification: auto

Requirement:
{behavior}

Acceptance:
- The behavior is observable.

Verification Constraints:
- Exercise the real runtime path.
"""


def _reference_markdown() -> str:
    """Authoritative reference prose with ordinary headings only."""

    return (
        "# 参考界面规范\n"
        "\n"
        "### 双击已安装配件\n"
        "\n"
        "双击已安装的配件可以将其拆卸。\n"
        "\n"
        "### 安装新配件\n"
        "\n"
        "拖拽配件到插槽即可安装。\n"
        "\n"
        "### 替换配件\n"
        "\n"
        "直接拖动新配件到已占用插槽。\n"
    )


def _make_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    return repo


def _write(
    repo: Path,
    relative: str,
    content: str,
) -> Path:
    path = repo / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _write_contract(
    repo: Path,
    relative: str,
    requirement_id: str,
    *,
    behavior: str = "Perform the behavior.",
) -> Path:
    return _write(
        repo,
        relative,
        _requirement_markdown(
            requirement_id,
            behavior=behavior,
        ),
    )


# ══════════════════════════════════════════════════════════════════
# TEST 1 — one Requirement Contract alone still works
# ══════════════════════════════════════════════════════════════════


def test_single_requirement_contract_alone_works(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    _write_contract(repo, "docs/product.md", "REQ-001")

    manifest = create_requirement_revision(
        repository_path=repo,
        task_directory=task,
        requirement_paths=[Path("docs/product.md")],
    )

    assert manifest.schema_version == 2
    assert len(manifest.files) == 1
    assert (
        manifest.files[0].source_role
        == ROLE_REQUIREMENT_CONTRACT
    )

    index = parse_frozen_requirement_revision(
        task_directory=task,
        requirement_revision_id=(
            manifest.requirement_revision_id
        ),
    )

    assert set(index) == {"REQ-001"}

    comparison = compare_requirement_sources(
        repository_path=repo,
        task_directory=task,
        requirement_revision_id=(
            manifest.requirement_revision_id
        ),
    )

    assert comparison.matches is True


# ══════════════════════════════════════════════════════════════════
# TEST 2 — contract + ordinary Markdown reference succeeds
# ══════════════════════════════════════════════════════════════════


def test_contract_plus_ordinary_markdown_reference_succeeds(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    _write_contract(repo, "docs/product.md", "REQ-001")
    _write(repo, "docs/reference-ui-spec.md", _reference_markdown())

    manifest = create_requirement_revision(
        repository_path=repo,
        task_directory=task,
        requirement_paths=[Path("docs/product.md")],
        reference_paths=[
            Path("docs/reference-ui-spec.md"),
        ],
    )

    assert len(manifest.files) == 2

    roles = {
        entry.source_path: entry.source_role
        for entry in manifest.files
    }
    assert roles == {
        "docs/product.md": (
            ROLE_REQUIREMENT_CONTRACT
        ),
        "docs/reference-ui-spec.md": (
            ROLE_AUTHORITATIVE_REFERENCE
        ),
    }

    index = parse_frozen_requirement_revision(
        task_directory=task,
        requirement_revision_id=(
            manifest.requirement_revision_id
        ),
    )

    assert set(index) == {"REQ-001"}

    comparison = compare_requirement_sources(
        repository_path=repo,
        task_directory=task,
        requirement_revision_id=(
            manifest.requirement_revision_id
        ),
    )

    assert comparison.matches is True


# ══════════════════════════════════════════════════════════════════
# TEST 3 — reference-only start fails before Development
# ══════════════════════════════════════════════════════════════════


def _run_git(repository_path: Path, *arguments: str) -> str:
    completed = subprocess.run(
        ["git", *arguments],
        cwd=repository_path,
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout.strip()


def _initialize_repository(repository_path: Path) -> None:
    repository_path.mkdir()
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
        "Test",
    )
    readme = repository_path / "README.md"
    readme.write_text("# test\n", encoding="utf-8")
    _run_git(repository_path, "add", "README.md")
    _run_git(
        repository_path,
        "commit",
        "-m",
        "Initial commit",
    )


def _commit_all(
    repository_path: Path,
    message: str,
) -> None:
    _run_git(repository_path, "add", "-A")
    _run_git(repository_path, "commit", "-m", message)


def _fake_claude_recording_invocations(
    tmp_path: Path,
    marker: Path,
) -> Path:
    """Fake Claude executable that leaves a marker if invoked.

    A read-only planning invocation (its prompt carries the
    ``read-only planning agent`` marker) is answered with ONLY the
    JSON envelope containing the structured PLAN candidate and must
    touch no files; the planning branch therefore precedes every file
    write. Any other invocation leaves the marker.
    """

    script = tmp_path / "fake_claude.sh"
    script.write_text(
        f"""#!/usr/bin/env bash
set -euo pipefail
if printf '%s' " $* " | grep -q "read-only planning agent"; then
cat <<'JSON'
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "plan-bootstrap-session",
  "num_turns": 1,
  "total_cost_usd": 0,
  "usage": {{}},
  "result": "planned",
  "errors": [],
  "structured_output": {{
    "objective": "Implement the implied persistent PLAN",
    "execution_policy": {{
      "development_max_turns": 40,
      "rationale": "test fixture fuse"
    }},
    "stages": [
      {{
        "stage_id": "stage-001",
        "title": "Foundation",
        "objective": "Implement the foundation",
        "dependencies": [],
        "acceptance_criteria": ["Foundation complete"],
        "verification_commands": ["git status --short"]
      }}
    ]
  }}
}}
JSON
exit 0
fi
touch "{marker}"
cat <<'JSON'
{{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "fake-session",
  "num_turns": 1,
  "total_cost_usd": 0.1,
  "usage": {{
    "input_tokens": 500,
    "output_tokens": 100
  }},
  "result": "ok",
  "errors": []
}}
JSON
""",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


def test_reference_only_start_fails_before_development(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    _initialize_repository(repo)
    _write(repo, "docs/reference-ui-spec.md", _reference_markdown())
    _commit_all(repo, "add reference")

    state_root = tmp_path / "state"
    marker = tmp_path / "model-invoked"
    fake_claude = _fake_claude_recording_invocations(
        tmp_path,
        marker,
    )

    exit_code = main(
        [
            "autonomous-start",
            "--task-id",
            "ref-only",
            "--repository",
            str(repo),
            "--description",
            "Reference-only start must fail",
            "--state-root",
            str(state_root),
            "--requirement-reference",
            "docs/reference-ui-spec.md",
            "--claude-executable",
            str(fake_claude),
        ]
    )

    assert exit_code == 2
    assert not marker.exists()

    task_dir = _task_directory(state_root, "ref-only")
    assert not task_dir.exists()


# ══════════════════════════════════════════════════════════════════
# TEST 4 — duplicate path across roles fails
# ══════════════════════════════════════════════════════════════════


def test_duplicate_path_across_roles_fails(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    _write_contract(repo, "docs/product.md", "REQ-001")

    with pytest.raises(
        RequirementRevisionSourceError,
        match="both a requirement contract and an "
        "authoritative reference",
    ):
        create_requirement_revision(
            repository_path=repo,
            task_directory=task,
            requirement_paths=[Path("docs/product.md")],
            reference_paths=[Path("docs/product.md")],
        )


# ══════════════════════════════════════════════════════════════════
# TEST 5 — manifest explicitly records source roles
# ══════════════════════════════════════════════════════════════════


def test_manifest_records_source_roles_explicitly(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    _write_contract(repo, "docs/product.md", "REQ-001")
    _write(repo, "docs/ui-acceptance.md", "### 普通标题\n\n说明。\n")

    create_requirement_revision(
        repository_path=repo,
        task_directory=task,
        requirement_paths=[Path("docs/product.md")],
        reference_paths=[Path("docs/ui-acceptance.md")],
    )

    raw_manifest = json.loads(
        (
            requirement_revision_path(
                task,
                "REQREV-000001",
            )
            / "manifest.json"
        ).read_text(encoding="utf-8")
    )

    assert raw_manifest["schema_version"] == 2

    roles = {
        entry["source_path"]: entry["source_role"]
        for entry in raw_manifest["files"]
    }
    assert roles == {
        "docs/product.md": "requirement_contract",
        "docs/ui-acceptance.md": (
            "authoritative_reference"
        ),
    }


# ══════════════════════════════════════════════════════════════════
# TEST 6 — revision identity changes when source role changes
# ══════════════════════════════════════════════════════════════════


def test_revision_identity_changes_when_role_changes(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    # Both files are valid contracts so each can serve in either role.
    _write_contract(repo, "docs/x.md", "REQ-X")
    _write_contract(repo, "docs/y.md", "REQ-Y")

    revision_a = create_requirement_revision(
        repository_path=repo,
        task_directory=task,
        requirement_paths=[Path("docs/x.md")],
        reference_paths=[Path("docs/y.md")],
    )

    revision_b = create_requirement_revision(
        repository_path=repo,
        task_directory=task,
        requirement_paths=[Path("docs/y.md")],
        reference_paths=[Path("docs/x.md")],
    )

    # Same canonical paths and exact bytes; only the source roles differ.
    assert (
        revision_a.fingerprint
        != revision_b.fingerprint
    )


# ══════════════════════════════════════════════════════════════════
# TEST 7 — tampering manifest role fails closed
# ══════════════════════════════════════════════════════════════════


def test_manifest_role_tampering_fails_closed(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    _write_contract(repo, "docs/product.md", "REQ-001")
    _write_contract(repo, "docs/spec.md", "REQ-SPEC")

    create_requirement_revision(
        repository_path=repo,
        task_directory=task,
        requirement_paths=[Path("docs/product.md")],
        reference_paths=[Path("docs/spec.md")],
    )

    manifest_path = (
        requirement_revision_path(
            task,
            "REQREV-000001",
        )
        / "manifest.json"
    )

    payload = json.loads(
        manifest_path.read_text(encoding="utf-8")
    )

    # Swap the roles; the multiset of paths/bytes is unchanged.
    for entry in payload["files"]:
        entry["source_role"] = (
            "authoritative_reference"
            if entry["source_role"]
            == "requirement_contract"
            else "requirement_contract"
        )

    manifest_path.write_text(
        json.dumps(payload, indent=2) + "\n",
        encoding="utf-8",
    )

    with pytest.raises(
        RequirementRevisionIntegrityError,
    ):
        load_requirement_revision(
            task_directory=task,
            requirement_revision_id="REQREV-000001",
        )


# ══════════════════════════════════════════════════════════════════
# TEST 8 — legacy schema-v1 revision remains readable
# ══════════════════════════════════════════════════════════════════


def _legacy_v1_set_fingerprint(
    sources: list[tuple[str, bytes]],
) -> str:
    """Independent reimplementation of the pre-hotfix v1 fingerprint."""

    digest = hashlib.sha256()
    digest.update(
        b"long-agent-orchestrator.requirement-set.v1\x00"
    )

    ordered = sorted(sources, key=lambda item: item[0])

    digest.update(
        len(ordered).to_bytes(
            8,
            byteorder="big",
            signed=False,
        )
    )

    for source_path, content in ordered:
        path_bytes = source_path.encode("utf-8")

        digest.update(
            len(path_bytes).to_bytes(
                8,
                byteorder="big",
                signed=False,
            )
        )
        digest.update(path_bytes)

        digest.update(
            len(content).to_bytes(
                8,
                byteorder="big",
                signed=False,
            )
        )
        digest.update(content)

    return "sha256:" + digest.hexdigest()


def _write_legacy_v1_revision(
    task: Path,
    files: dict[str, bytes],
    *,
    inject_role: str | None = None,
) -> None:
    """Write a schema-1 revision with genuine pre-hotfix byte semantics."""

    revision = (
        task
        / "requirements"
        / "REQREV-000001"
    )

    entries = []

    for source_path, content in sorted(files.items()):
        frozen_relative = f"files/{source_path}"
        frozen_absolute = revision / frozen_relative
        frozen_absolute.parent.mkdir(
            parents=True,
            exist_ok=True,
        )
        frozen_absolute.write_bytes(content)

        entry = {
            "source_path": source_path,
            "frozen_path": frozen_relative,
            "fingerprint": (
                "sha256:"
                + hashlib.sha256(content).hexdigest()
            ),
        }

        if inject_role is not None:
            entry["source_role"] = inject_role

        entries.append(entry)

    manifest = {
        "schema_version": 1,
        "requirement_revision_id": "REQREV-000001",
        "created_at": "2026-08-01T00:00:00+00:00",
        "fingerprint": _legacy_v1_set_fingerprint(
            list(files.items())
        ),
        "files": entries,
    }

    revision.mkdir(parents=True, exist_ok=True)
    (revision / "manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n",
        encoding="utf-8",
    )


def test_legacy_v1_revision_remains_readable(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    contract_bytes = _requirement_markdown(
        "REQ-LEGACY"
    ).encode("utf-8")

    _write(
        repo,
        "requirements.md",
        contract_bytes.decode("utf-8"),
    )

    _write_legacy_v1_revision(
        task,
        {"requirements.md": contract_bytes},
    )

    manifest = load_requirement_revision(
        task_directory=task,
        requirement_revision_id="REQREV-000001",
    )

    assert manifest.schema_version == 1
    assert [
        entry.source_role for entry in manifest.files
    ] == [ROLE_REQUIREMENT_CONTRACT]

    index = parse_frozen_requirement_revision(
        task_directory=task,
        requirement_revision_id="REQREV-000001",
    )
    assert set(index) == {"REQ-LEGACY"}

    sources = load_frozen_requirement_sources(
        task_directory=task,
        requirement_revision_id="REQREV-000001",
    )
    assert [
        source.source_role for source in sources
    ] == [ROLE_REQUIREMENT_CONTRACT]

    comparison = compare_requirement_sources(
        repository_path=repo,
        task_directory=task,
        requirement_revision_id="REQREV-000001",
    )
    assert comparison.matches is True


def test_legacy_v1_role_injection_is_forced_to_contract(
    tmp_path: Path,
) -> None:
    task = tmp_path / "task"

    contract_bytes = _requirement_markdown(
        "REQ-LEGACY"
    ).encode("utf-8")

    # A tampered v1 payload attempting to assign the reference role must
    # still be interpreted as requirement_contract.
    _write_legacy_v1_revision(
        task,
        {"requirements.md": contract_bytes},
        inject_role="authoritative_reference",
    )

    manifest = load_requirement_revision(
        task_directory=task,
        requirement_revision_id="REQREV-000001",
    )

    assert [
        entry.source_role for entry in manifest.files
    ] == [ROLE_REQUIREMENT_CONTRACT]

    index = parse_frozen_requirement_revision(
        task_directory=task,
        requirement_revision_id="REQREV-000001",
    )
    assert set(index) == {"REQ-LEGACY"}


def test_unknown_future_schema_fails_closed(
    tmp_path: Path,
) -> None:
    task = tmp_path / "task"

    contract_bytes = _requirement_markdown(
        "REQ-LEGACY"
    ).encode("utf-8")

    _write_legacy_v1_revision(
        task,
        {"requirements.md": contract_bytes},
    )

    manifest_path = (
        task
        / "requirements"
        / "REQREV-000001"
        / "manifest.json"
    )
    payload = json.loads(
        manifest_path.read_text(encoding="utf-8")
    )
    payload["schema_version"] = 3
    manifest_path.write_text(
        json.dumps(payload, indent=2) + "\n",
        encoding="utf-8",
    )

    from long_agent_orchestrator.requirement_revision import (
        RequirementRevisionManifestError,
    )

    with pytest.raises(
        RequirementRevisionManifestError,
        match="schema_version",
    ):
        load_requirement_revision(
            task_directory=task,
            requirement_revision_id="REQREV-000001",
        )


# ══════════════════════════════════════════════════════════════════
# TEST 9 — frozen parse parses only contract sources
# ══════════════════════════════════════════════════════════════════


def test_frozen_parse_parses_only_contract_sources(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    _write_contract(repo, "docs/product.md", "REQ-001")
    _write(repo, "docs/reference.md", _reference_markdown())

    create_requirement_revision(
        repository_path=repo,
        task_directory=task,
        requirement_paths=[Path("docs/product.md")],
        reference_paths=[Path("docs/reference.md")],
    )

    index = parse_frozen_requirement_revision(
        task_directory=task,
        requirement_revision_id="REQREV-000001",
    )

    assert set(index) == {"REQ-001"}
    assert all(
        requirement.source_file == "docs/product.md"
        for requirement in index.values()
    )


# ══════════════════════════════════════════════════════════════════
# TEST 10 — reference prose resembling a Requirement is not tracked
# ══════════════════════════════════════════════════════════════════


def test_reference_with_requirement_looking_prose_creates_no_requirement(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    _write_contract(repo, "docs/product.md", "REQ-001")

    fake_requirement = (
        "### REQ-FAKE-001 — Example\n"
        "\n"
        "Required: yes\n"
        "Verification: auto\n"
        "\n"
        "Requirement:\n"
        "This prose resembles a Requirement block.\n"
    )
    _write(repo, "docs/reference.md", fake_requirement)

    create_requirement_revision(
        repository_path=repo,
        task_directory=task,
        requirement_paths=[Path("docs/product.md")],
        reference_paths=[Path("docs/reference.md")],
    )

    index = parse_frozen_requirement_revision(
        task_directory=task,
        requirement_revision_id="REQREV-000001",
    )

    assert "REQ-FAKE-001" not in index
    assert set(index) == {"REQ-001"}

    # The reference is still frozen and delivered with its role.
    sources = load_frozen_requirement_sources(
        task_directory=task,
        requirement_revision_id="REQREV-000001",
    )
    reference_sources = [
        source
        for source in sources
        if source.source_role
        == ROLE_AUTHORITATIVE_REFERENCE
    ]
    assert len(reference_sources) == 1
    assert "REQ-FAKE-001" in reference_sources[0].markdown


# ══════════════════════════════════════════════════════════════════
# TEST 11 — frozen loader exposes role to audit contexts
# ══════════════════════════════════════════════════════════════════


class _Dumpable:
    """Minimal stand-in exposing model_dump plus arbitrary attributes."""

    def __init__(
        self,
        payload: dict[str, object],
        **extra: object,
    ) -> None:
        self._payload = payload

        for name, value in extra.items():
            setattr(self, name, value)

    def model_dump(
        self,
        mode: str = "json",
    ) -> dict[str, object]:
        return self._payload


def _phase_b_context(
    sources: tuple[object, ...],
) -> PhaseBAuditContext:
    snapshot = _Dumpable(
        {
            "schema_version": 1,
            "project_snapshot_id": "SNAP-000001",
            "fingerprint": "sha256:" + "b" * 64,
            "files": [],
        },
        project_snapshot_id="SNAP-000001",
        head_commit="a" * 40,
        fingerprint="sha256:" + "b" * 64,
        files=(),
    )

    plan = _Dumpable(
        {
            "schema_version": 1,
            "requirements": {},
        },
        requirements={},
    )

    return PhaseBAuditContext(
        task_id="task-1",
        audit_context=(
            SimpleNamespace(
                audit_cycle=1,
                requirement_revision_id=(
                    "REQREV-000001"
                ),
                project_snapshot_id=(
                    "SNAP-000001"
                ),
            )
        ),
        frozen_requirements=sources,  # type: ignore[arg-type]
        project_snapshot=snapshot,  # type: ignore[arg-type]
        audit_plan=plan,  # type: ignore[arg-type]
        added_checks=(),
        evidence=(),
        check_results=(),
        executions=(),
    )


def test_frozen_loader_exposes_role_to_contexts(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    _write_contract(repo, "docs/product.md", "REQ-001")
    _write(repo, "docs/reference.md", _reference_markdown())

    create_requirement_revision(
        repository_path=repo,
        task_directory=task,
        requirement_paths=[Path("docs/product.md")],
        reference_paths=[Path("docs/reference.md")],
    )

    sources = load_frozen_requirement_sources(
        task_directory=task,
        requirement_revision_id="REQREV-000001",
    )

    roles = {
        source.source_path: source.source_role
        for source in sources
    }
    assert roles == {
        "docs/product.md": (
            ROLE_REQUIREMENT_CONTRACT
        ),
        "docs/reference.md": (
            ROLE_AUTHORITATIVE_REFERENCE
        ),
    }

    # Phase A consumes the same role-bearing sources plus mechanical
    # metadata parsed only from Requirement Contract sources.
    parsed_requirements = (
        parse_frozen_requirement_revision(
            task_directory=task,
            requirement_revision_id=(
                "REQREV-000001"
            ),
        )
    )

    assert set(
        parsed_requirements
    ) == {
        "REQ-001",
    }

    prompt = (
        build_phase_a_audit_prompt(
            sources=sources,
            parsed_requirements=(
                parsed_requirements
            ),
        )
    )
    assert '"docs/product.md"' in prompt
    assert '"docs/reference.md"' in prompt
    assert _CONTRACT_MARKER in prompt
    assert _REFERENCE_MARKER in prompt

    # Phase B context reconstruction carries the role-bearing sources.
    context = _phase_b_context(sources)
    assert [
        source.source_role
        for source in context.frozen_requirements
    ] == [
        ROLE_REQUIREMENT_CONTRACT,
        ROLE_AUTHORITATIVE_REFERENCE,
    ]


# ══════════════════════════════════════════════════════════════════
# TEST 12 — Auditor prompts distinguish contracts from references
# ══════════════════════════════════════════════════════════════════


def test_phase_b_prompts_distinguish_contract_and_reference(
    tmp_path: Path,
) -> None:
    from long_agent_orchestrator.requirement_revision import (
        FrozenRequirementSource,
    )

    sources = (
        FrozenRequirementSource(
            source_path="docs/product.md",
            markdown=_requirement_markdown("REQ-001"),
            source_role=ROLE_REQUIREMENT_CONTRACT,
        ),
        FrozenRequirementSource(
            source_path="docs/reference.md",
            markdown=_reference_markdown(),
            source_role=(
                ROLE_AUTHORITATIVE_REFERENCE
            ),
        ),
    )

    context = _phase_b_context(sources)

    product_view = tmp_path / "view"
    product_view.mkdir()

    phase_b_prompt = build_phase_b_audit_prompt(
        context=context,
        product_view=product_view,
    )

    assert _CONTRACT_MARKER in phase_b_prompt
    assert _REFERENCE_MARKER in phase_b_prompt
    assert (
        "source_role: requirement_contract"
        in phase_b_prompt
    )
    assert (
        "source_role: authoritative_reference"
        in phase_b_prompt
    )
    assert (
        "can never create a Requirement ID"
        in phase_b_prompt
    )

    verdict_prompt = build_phase_b_final_verdict_prompt(
        context=context,
        requirements={
            parsed.requirement_id: parsed
            for parsed in (
                context
                .parsed_requirements
            )
        },
    )

    assert (
        '"source_role": "requirement_contract"'
        in verdict_prompt
    )
    assert (
        '"source_role": "authoritative_reference"'
        in verdict_prompt
    )
    assert (
        "can never create a Requirement ID"
        in verdict_prompt
    )


def test_phase_a_prompt_rejects_reference_only_sources(
) -> None:
    from long_agent_orchestrator.requirement_revision import (
        FrozenRequirementSource,
    )

    reference_only = (
        FrozenRequirementSource(
            source_path="docs/reference.md",
            markdown=_reference_markdown(),
            source_role=(
                ROLE_AUTHORITATIVE_REFERENCE
            ),
        ),
    )

    with pytest.raises(
        ValueError,
        match="Requirement Contract source",
    ):
        build_phase_a_audit_prompt(
            sources=reference_only,
            parsed_requirements={},
        )


# ══════════════════════════════════════════════════════════════════
# TEST 13 / 14 — source drift authority covers both roles
# ══════════════════════════════════════════════════════════════════


def _bootstrap_role_task(
    tmp_path: Path,
) -> tuple[Path, Path, AutonomousState]:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"
    task.mkdir()

    _write_contract(
        repo,
        "docs/product.md",
        "REQ-001",
    )
    _write(
        repo,
        "docs/reference.md",
        _reference_markdown(),
    )

    bootstrap_authoritative_requirement_revision(
        repository_path=repo,
        task_directory=task,
        requirement_paths=[Path("docs/product.md")],
        reference_paths=[Path("docs/reference.md")],
    )

    state = AutonomousState(
        task_id="task-1",
        repository_path=str(repo),
        task_description="role drift",
        base_commit="abc123",
        status=cast(Any, "paused"),
        plan_required=True,
        handoff_ready=True,
        last_stage_result="stage_complete",
    )
    save_autonomous_state(state, task)

    return repo, task, state


def test_reference_drift_triggers_requirement_revision_required(
    tmp_path: Path,
) -> None:
    repo, task, state = _bootstrap_role_task(tmp_path)

    reference = repo / "docs" / "reference.md"
    original = reference.read_bytes()
    reference.write_bytes(original + b"\n")

    active_before = (
        active_requirement_revision_path(task)
        .read_bytes()
    )

    fail_closed = enforce_requirement_source_authority(
        state,
        task,
        repository_path=repo,
    )

    assert fail_closed is not None
    assert fail_closed.status == "human_required"
    assert (
        fail_closed.human_required_reason
        == "requirement_revision_required"
    )
    assert (
        "docs/reference.md"
        in (fail_closed.human_required_detail or "")
    )

    # The authority pointer is untouched and no revision was created.
    assert (
        active_requirement_revision_path(task).read_bytes()
        == active_before
    )
    assert [
        path.name
        for path in (task / "requirements").iterdir()
        if path.is_dir()
    ] == ["REQREV-000001"]


def test_contract_drift_remains_unchanged(
    tmp_path: Path,
) -> None:
    repo, task, state = _bootstrap_role_task(tmp_path)

    contract = repo / "docs" / "product.md"
    contract.write_text(
        _requirement_markdown(
            "REQ-001",
            behavior="Changed behavior.",
        ),
        encoding="utf-8",
    )

    fail_closed = enforce_requirement_source_authority(
        state,
        task,
        repository_path=repo,
    )

    assert fail_closed is not None
    assert fail_closed.status == "human_required"
    assert (
        fail_closed.human_required_reason
        == "requirement_revision_required"
    )
    assert (
        "docs/product.md"
        in (fail_closed.human_required_detail or "")
    )


def test_unchanged_role_sources_pass_authority(
    tmp_path: Path,
) -> None:
    repo, task, state = _bootstrap_role_task(tmp_path)

    assert (
        enforce_requirement_source_authority(
            state,
            task,
            repository_path=repo,
        )
        is None
    )


# ══════════════════════════════════════════════════════════════════
# TEST 15 — reference bytes freeze exactly; corruption fails closed
# ══════════════════════════════════════════════════════════════════


def test_reference_freezes_exact_bytes_and_corruption_fails(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    _write_contract(repo, "docs/product.md", "REQ-001")
    reference_content = (
        "### 双击已安装配件\n\n拆卸配件。\n\n—— 精确字节 ——\n"
    )
    _write(repo, "docs/reference.md", reference_content)

    create_requirement_revision(
        repository_path=repo,
        task_directory=task,
        requirement_paths=[Path("docs/product.md")],
        reference_paths=[Path("docs/reference.md")],
    )

    frozen_reference = (
        requirement_revision_path(
            task,
            "REQREV-000001",
        )
        / "files"
        / "docs"
        / "reference.md"
    )

    assert frozen_reference.read_bytes() == (
        reference_content.encode("utf-8")
    )

    frozen_reference.write_bytes(
        b"corrupted reference bytes"
    )

    with pytest.raises(
        RequirementRevisionIntegrityError,
    ):
        load_requirement_revision(
            task_directory=task,
            requirement_revision_id="REQREV-000001",
        )


# ══════════════════════════════════════════════════════════════════
# TEST 16 — multi-contract semantics continue to work
# ══════════════════════════════════════════════════════════════════


def test_multi_contract_semantics_with_roles(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    _write_contract(repo, "docs/a.md", "REQ-A")
    _write_contract(repo, "docs/b.md", "REQ-B")
    _write(repo, "docs/reference.md", _reference_markdown())

    manifest = create_requirement_revision(
        repository_path=repo,
        task_directory=task,
        requirement_paths=[
            Path("docs/a.md"),
            Path("docs/b.md"),
        ],
        reference_paths=[Path("docs/reference.md")],
    )

    assert len(manifest.files) == 3

    index = parse_frozen_requirement_revision(
        task_directory=task,
        requirement_revision_id=(
            manifest.requirement_revision_id
        ),
    )
    assert set(index) == {"REQ-A", "REQ-B"}


def test_duplicate_requirement_ids_across_contracts_fail(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    _write_contract(repo, "docs/a.md", "REQ-DUP")
    _write_contract(repo, "docs/b.md", "REQ-DUP")

    with pytest.raises(
        RequirementRevisionSourceError,
        match="duplicate Requirement ID",
    ):
        create_requirement_revision(
            repository_path=repo,
            task_directory=task,
            requirement_paths=[
                Path("docs/a.md"),
                Path("docs/b.md"),
            ],
        )


def test_legacy_source_paths_alias_means_contract_only(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    _write_contract(repo, "docs/product.md", "REQ-001")

    manifest = create_requirement_revision(
        repository_path=repo,
        task_directory=task,
        source_paths=[Path("docs/product.md")],
    )

    assert [
        entry.source_role for entry in manifest.files
    ] == [ROLE_REQUIREMENT_CONTRACT]

    with pytest.raises(
        RequirementRevisionSourceError,
        match="ambiguous",
    ):
        create_requirement_revision(
            repository_path=repo,
            task_directory=task,
            source_paths=[Path("docs/product.md")],
            requirement_paths=[Path("docs/product.md")],
        )


# ══════════════════════════════════════════════════════════════════
# TEST 17 — legacy start with neither argument remains legacy
# ══════════════════════════════════════════════════════════════════


def test_legacy_start_without_arguments_remains_legacy(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    _initialize_repository(repo)

    state_root = tmp_path / "state"
    marker = tmp_path / "model-invoked"
    fake_claude = _fake_claude_recording_invocations(
        tmp_path,
        marker,
    )

    exit_code = main(
        [
            "autonomous-start",
            "--task-id",
            "legacy-1",
            "--repository",
            str(repo),
            "--description",
            "Legacy start",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
        ]
    )

    # The fake stage completes without markers -> paused.
    assert exit_code == 1
    assert marker.exists()

    task_dir = _task_directory(state_root, "legacy-1")
    assert not (task_dir / "requirements").exists()
    assert not (
        active_requirement_revision_path(task_dir)
    ).exists()

    saved = load_autonomous_state(task_dir)
    assert saved is not None
    assert saved.plan_required is False


# ══════════════════════════════════════════════════════════════════
# TEST 18 — --requirement-file implies persistent PLAN
# ══════════════════════════════════════════════════════════════════


def _answer_initial_plan_gate(
    state_root: Path,
    task_id: str,
    message: str = "approve",
) -> None:
    """Write the human answer for the pending initial PLAN approval."""

    task_dir = _task_directory(state_root, task_id)
    pending = json.loads(
        (
            task_dir / "pending-human-input.json"
        ).read_text(encoding="utf-8")
    )
    response = {
        "schema_version": 1,
        "request_id": pending["request_id"],
        "task_id": pending["task_id"],
        "message": message,
        "created_at": "2026-08-30T00:00:00+00:00",
    }
    (task_dir / "human-response.json").write_text(
        json.dumps(response),
        encoding="utf-8",
    )


def test_requirement_file_implies_persistent_plan(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    _initialize_repository(repo)
    _write_contract(repo, "docs/product.md", "REQ-001")
    _commit_all(repo, "add contract")

    state_root = tmp_path / "state"
    marker = tmp_path / "model-invoked"
    fake_claude = _fake_claude_recording_invocations(
        tmp_path,
        marker,
    )

    exit_code = main(
        [
            "autonomous-start",
            "--task-id",
            "vnext-plan",
            "--repository",
            str(repo),
            "--description",
            "vNext start implies PLAN",
            "--state-root",
            str(state_root),
            "--requirement-file",
            "docs/product.md",
            "--claude-executable",
            str(fake_claude),
        ]
    )

    # Planning-only bootstrap lifecycle: start runs exactly ONE
    # read-only planning invocation, the Controller persists PLAN.json
    # itself, and the task stops at the durable initial_plan_approval
    # gate — Development never starts here.
    assert exit_code == 1
    # The planning invocation touches no files, so the marker proves
    # that no Development session ran during start.
    assert not marker.exists()

    task_dir = _task_directory(state_root, "vnext-plan")
    saved = load_autonomous_state(task_dir)

    assert saved is not None
    assert saved.plan_required is True
    assert saved.plan_path is not None
    assert saved.plan_path.endswith("PLAN.json")
    assert saved.status == "waiting_input"
    assert (
        saved.pending_input_type == "initial_plan_approval"
    )
    # The single planning invocation increments segment_count but
    # never stage_count.
    assert saved.segment_count == 1
    assert saved.stage_count == 0

    # The Controller-persisted PLAN binds the Requirement provenance.
    plan = load_autonomous_plan(
        repo,
        expected_task_id="vnext-plan",
    )
    assert plan.revision == 1
    assert plan.requirement_revision_id == "REQREV-000001"

    # The revision exists and its single source is a contract.
    manifest = load_requirement_revision(
        task_directory=task_dir,
        requirement_revision_id="REQREV-000001",
    )
    assert [
        entry.source_role for entry in manifest.files
    ] == [ROLE_REQUIREMENT_CONTRACT]

    # Approval handshake: recording the approval never runs
    # Development.
    _answer_initial_plan_gate(state_root, "vnext-plan")
    approval_exit = main(
        [
            "autonomous-resume",
            "--task-id",
            "vnext-plan",
            "--state-root",
            str(state_root),
            "--claude-executable",
            str(fake_claude),
        ]
    )
    assert approval_exit == 1

    approved = load_autonomous_state(task_dir)
    assert approved is not None
    assert approved.status == "paused"
    assert (
        approved.last_stage_result == "initial_plan_approved"
    )
    assert approved.approved_plan_revision == 1
    assert approved.approved_plan_fingerprint is not None
    # Still no Development invocation after approval.
    assert not marker.exists()


# ══════════════════════════════════════════════════════════════════
# TEST 19 — invalid contract fails before model invocation
# ══════════════════════════════════════════════════════════════════


def test_invalid_contract_fails_before_model_invocation(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    _initialize_repository(repo)
    _write(
        repo,
        "docs/product.md",
        "### REQ-001 - Wrong dash\n",
    )
    _commit_all(repo, "add invalid contract")

    state_root = tmp_path / "state"
    marker = tmp_path / "model-invoked"
    fake_claude = _fake_claude_recording_invocations(
        tmp_path,
        marker,
    )

    exit_code = main(
        [
            "autonomous-start",
            "--task-id",
            "bad-contract",
            "--repository",
            str(repo),
            "--description",
            "Invalid contract must fail",
            "--state-root",
            str(state_root),
            "--requirement-file",
            "docs/product.md",
            "--claude-executable",
            str(fake_claude),
        ]
    )

    assert exit_code == 2
    assert not marker.exists()

    task_dir = _task_directory(state_root, "bad-contract")
    assert not (task_dir / "requirements").exists()


def test_bootstrap_reference_only_fails_closed(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    _write(repo, "docs/reference.md", _reference_markdown())

    with pytest.raises(
        RequirementBootstrapError,
        match="requirement_contract",
    ):
        bootstrap_authoritative_requirement_revision(
            repository_path=repo,
            task_directory=task,
            reference_paths=[Path("docs/reference.md")],
        )

    # Fail closed leaves no partial requirement runtime state.
    assert not (task / "requirements").exists()


# ══════════════════════════════════════════════════════════════════
# TEST 20 — ordinary reference headings obey no Requirement format
# ══════════════════════════════════════════════════════════════════


def test_ordinary_reference_headings_are_legal(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    _write_contract(repo, "docs/product.md", "REQ-001")

    # Every heading here would violate the Requirement Contract heading
    # format if it were parsed as a contract.
    hostile_reference = (
        "# UI Spec\n"
        "\n"
        "### 双击已安装配件\n"
        "### 安装新配件\n"
        "### 替换配件\n"
        "### plain heading with spaces\n"
        "###not-even-spaced\n"
        "\n"
        "Some prose.\n"
    )
    _write(repo, "docs/reference.md", hostile_reference)

    manifest = create_requirement_revision(
        repository_path=repo,
        task_directory=task,
        requirement_paths=[Path("docs/product.md")],
        reference_paths=[Path("docs/reference.md")],
    )

    index = parse_frozen_requirement_revision(
        task_directory=task,
        requirement_revision_id=(
            manifest.requirement_revision_id
        ),
    )
    assert set(index) == {"REQ-001"}

    sources = load_frozen_requirement_sources(
        task_directory=task,
        requirement_revision_id=(
            manifest.requirement_revision_id
        ),
    )
    reference_markdown = [
        source.markdown
        for source in sources
        if source.source_path == "docs/reference.md"
    ]
    assert reference_markdown == [hostile_reference]
