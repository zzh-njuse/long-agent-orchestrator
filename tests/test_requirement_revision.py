"""Tests for Controller-owned authoritative Requirement revisions."""

import json
from pathlib import Path

import pytest

from long_agent_orchestrator.requirement_revision import (
    RequirementRevisionIntegrityError,
    RequirementRevisionManifestError,
    RequirementRevisionSourceError,
    compare_requirement_sources,
    create_requirement_revision,
    load_requirement_revision,
    parse_frozen_requirement_revision,
    requirement_revision_path,
)


def _requirement(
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


def _make_repo(
    tmp_path: Path,
) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    return repo


def _write_requirement(
    repo: Path,
    relative: str,
    requirement_id: str,
    *,
    behavior: str = "Perform the behavior.",
) -> Path:
    path = repo / relative
    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )
    path.write_text(
        _requirement(
            requirement_id,
            behavior=behavior,
        ),
        encoding="utf-8",
    )
    return path


def test_create_revision_freezes_exact_bytes_and_thin_manifest(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"
    source = _write_requirement(
        repo,
        "docs/product.md",
        "REQ-001",
    )
    original = source.read_bytes()

    manifest = create_requirement_revision(
        repository_path=repo,
        task_directory=task,
        source_paths=[
            Path("docs/product.md"),
        ],
    )

    assert (
        manifest.requirement_revision_id
        == "REQREV-000001"
    )

    revision = requirement_revision_path(
        task,
        "REQREV-000001",
    )
    frozen = (
        revision
        / "files"
        / "docs"
        / "product.md"
    )

    assert frozen.read_bytes() == original

    raw_manifest = json.loads(
        (
            revision
            / "manifest.json"
        ).read_text(
            encoding="utf-8",
        )
    )

    assert set(raw_manifest) == {
        "schema_version",
        "requirement_revision_id",
        "created_at",
        "fingerprint",
        "files",
    }

    serialized = json.dumps(
        raw_manifest,
        ensure_ascii=False,
    )

    assert (
        "Perform the behavior."
        not in serialized
    )
    assert "acceptance" not in serialized.casefold()
    assert "requirement_summary" not in serialized


def test_manifest_round_trip_and_frozen_parse(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    _write_requirement(
        repo,
        "docs/product.md",
        "REQ-001",
    )
    _write_requirement(
        repo,
        "docs/ui.md",
        "UI-001",
    )

    created = create_requirement_revision(
        repository_path=repo,
        task_directory=task,
        source_paths=[
            Path("docs/ui.md"),
            Path("docs/product.md"),
        ],
    )

    loaded = load_requirement_revision(
        task_directory=task,
        requirement_revision_id=(
            "REQREV-000001"
        ),
    )

    assert loaded == created
    assert [
        item.source_path
        for item in loaded.files
    ] == [
        "docs/product.md",
        "docs/ui.md",
    ]

    index = parse_frozen_requirement_revision(
        task_directory=task,
        requirement_revision_id=(
            "REQREV-000001"
        ),
    )

    assert set(index) == {
        "REQ-001",
        "UI-001",
    }
    assert index["REQ-001"].clause_refs == (
        "REQ",
        "ACC-1",
        "VC-1",
    )


def test_source_argument_order_does_not_change_fingerprint(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    first = _write_requirement(
        repo,
        "docs/a.md",
        "REQ-A",
    )
    second = _write_requirement(
        repo,
        "docs/b.md",
        "REQ-B",
    )

    revision_1 = create_requirement_revision(
        repository_path=repo,
        task_directory=task,
        source_paths=[
            first,
            second,
        ],
    )

    revision_2 = create_requirement_revision(
        repository_path=repo,
        task_directory=task,
        source_paths=[
            second,
            first,
        ],
    )

    assert (
        revision_1.fingerprint
        == revision_2.fingerprint
    )
    assert (
        revision_2.requirement_revision_id
        == "REQREV-000002"
    )


def test_current_sources_match_frozen_revision(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    _write_requirement(
        repo,
        "requirements.md",
        "REQ-001",
    )

    created = create_requirement_revision(
        repository_path=repo,
        task_directory=task,
        source_paths=[
            Path("requirements.md"),
        ],
    )

    comparison = compare_requirement_sources(
        repository_path=repo,
        task_directory=task,
        requirement_revision_id=(
            created.requirement_revision_id
        ),
    )

    assert comparison.matches is True
    assert comparison.changed_paths == ()
    assert comparison.unavailable_paths == ()
    assert (
        comparison.current_fingerprint
        == comparison.frozen_fingerprint
    )


def test_source_mutation_reports_drift_without_creating_revision(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    source = _write_requirement(
        repo,
        "requirements.md",
        "REQ-001",
    )

    created = create_requirement_revision(
        repository_path=repo,
        task_directory=task,
        source_paths=[
            Path("requirements.md"),
        ],
    )

    frozen_path = (
        requirement_revision_path(
            task,
            created.requirement_revision_id,
        )
        / "files"
        / "requirements.md"
    )
    original_frozen = (
        frozen_path.read_bytes()
    )

    source.write_text(
        _requirement(
            "REQ-001",
            behavior="Changed behavior.",
        ),
        encoding="utf-8",
    )

    comparison = compare_requirement_sources(
        repository_path=repo,
        task_directory=task,
        requirement_revision_id=(
            created.requirement_revision_id
        ),
    )

    assert comparison.matches is False
    assert comparison.changed_paths == (
        "requirements.md",
    )
    assert comparison.unavailable_paths == ()
    assert (
        comparison.current_fingerprint
        != comparison.frozen_fingerprint
    )

    assert frozen_path.read_bytes() == original_frozen

    revisions = sorted(
        path.name
        for path in (
            task / "requirements"
        ).iterdir()
        if path.is_dir()
        and path.name.startswith(
            "REQREV-"
        )
    )

    assert revisions == [
        "REQREV-000001",
    ]


def test_missing_current_source_reports_unavailable(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    source = _write_requirement(
        repo,
        "requirements.md",
        "REQ-001",
    )

    create_requirement_revision(
        repository_path=repo,
        task_directory=task,
        source_paths=[
            Path("requirements.md"),
        ],
    )

    source.unlink()

    comparison = compare_requirement_sources(
        repository_path=repo,
        task_directory=task,
        requirement_revision_id=(
            "REQREV-000001"
        ),
    )

    assert comparison.matches is False
    assert comparison.changed_paths == ()
    assert comparison.unavailable_paths == (
        "requirements.md",
    )
    assert comparison.current_fingerprint is None


def test_content_change_changes_revision_fingerprint(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    source = _write_requirement(
        repo,
        "requirements.md",
        "REQ-001",
        behavior="Version one.",
    )

    first = create_requirement_revision(
        repository_path=repo,
        task_directory=task,
        source_paths=[
            source,
        ],
    )

    source.write_text(
        _requirement(
            "REQ-001",
            behavior="Version two.",
        ),
        encoding="utf-8",
    )

    second = create_requirement_revision(
        repository_path=repo,
        task_directory=task,
        source_paths=[
            source,
        ],
    )

    assert (
        first.fingerprint
        != second.fingerprint
    )


def test_absolute_source_inside_repository_is_accepted_and_canonicalized(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    source = _write_requirement(
        repo,
        "docs/requirements.md",
        "REQ-001",
    )

    manifest = create_requirement_revision(
        repository_path=repo,
        task_directory=task,
        source_paths=[
            source.resolve(),
        ],
    )

    assert (
        manifest.files[0].source_path
        == "docs/requirements.md"
    )


def test_source_outside_repository_is_rejected(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    outside = tmp_path / "outside.md"
    outside.write_text(
        _requirement("REQ-001"),
        encoding="utf-8",
    )

    with pytest.raises(
        RequirementRevisionSourceError,
        match="inside the repository",
    ):
        create_requirement_revision(
            repository_path=repo,
            task_directory=task,
            source_paths=[
                outside,
            ],
        )


def test_symlink_to_source_outside_repository_is_rejected(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    outside = tmp_path / "outside.md"
    outside.write_text(
        _requirement("REQ-001"),
        encoding="utf-8",
    )

    link = repo / "requirements.md"
    link.symlink_to(outside)

    with pytest.raises(
        RequirementRevisionSourceError,
        match="inside the repository",
    ):
        create_requirement_revision(
            repository_path=repo,
            task_directory=task,
            source_paths=[
                Path("requirements.md"),
            ],
        )


def test_missing_source_is_rejected(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)

    with pytest.raises(
        RequirementRevisionSourceError,
        match="does not exist",
    ):
        create_requirement_revision(
            repository_path=repo,
            task_directory=(
                tmp_path / "task"
            ),
            source_paths=[
                Path("missing.md"),
            ],
        )


def test_directory_source_is_rejected(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    directory = repo / "docs"
    directory.mkdir()

    with pytest.raises(
        RequirementRevisionSourceError,
        match="regular file",
    ):
        create_requirement_revision(
            repository_path=repo,
            task_directory=(
                tmp_path / "task"
            ),
            source_paths=[
                Path("docs"),
            ],
        )


def test_empty_source_set_is_rejected(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)

    with pytest.raises(
        RequirementRevisionSourceError,
        match="at least one",
    ):
        create_requirement_revision(
            repository_path=repo,
            task_directory=(
                tmp_path / "task"
            ),
            source_paths=[],
        )


def test_duplicate_canonical_source_is_rejected(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    source = _write_requirement(
        repo,
        "requirements.md",
        "REQ-001",
    )

    with pytest.raises(
        RequirementRevisionSourceError,
        match="duplicate canonical",
    ):
        create_requirement_revision(
            repository_path=repo,
            task_directory=(
                tmp_path / "task"
            ),
            source_paths=[
                Path("requirements.md"),
                source.resolve(),
            ],
        )


def test_non_utf8_source_is_rejected(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    source = repo / "requirements.md"
    source.write_bytes(
        b"\xff\xfe\x00"
    )

    with pytest.raises(
        RequirementRevisionSourceError,
        match="valid UTF-8",
    ):
        create_requirement_revision(
            repository_path=repo,
            task_directory=(
                tmp_path / "task"
            ),
            source_paths=[
                Path("requirements.md"),
            ],
        )


def test_invalid_requirement_contract_prevents_revision_creation(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    source = repo / "requirements.md"
    source.write_text(
        "### REQ-001 - Wrong dash\n",
        encoding="utf-8",
    )

    with pytest.raises(
        RequirementRevisionSourceError,
        match="authoritative contract",
    ):
        create_requirement_revision(
            repository_path=repo,
            task_directory=task,
            source_paths=[
                Path("requirements.md"),
            ],
        )

    root = task / "requirements"

    if root.exists():
        assert not any(
            child.name.startswith(
                "REQREV-"
            )
            for child in root.iterdir()
        )


def test_duplicate_requirement_ids_across_sources_prevent_revision(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    _write_requirement(
        repo,
        "product.md",
        "REQ-001",
    )
    _write_requirement(
        repo,
        "ui.md",
        "REQ-001",
    )

    with pytest.raises(
        RequirementRevisionSourceError,
        match="duplicate Requirement ID",
    ):
        create_requirement_revision(
            repository_path=repo,
            task_directory=task,
            source_paths=[
                Path("product.md"),
                Path("ui.md"),
            ],
        )


def test_unknown_manifest_field_is_rejected(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    _write_requirement(
        repo,
        "requirements.md",
        "REQ-001",
    )

    create_requirement_revision(
        repository_path=repo,
        task_directory=task,
        source_paths=[
            Path("requirements.md"),
        ],
    )

    manifest_path = (
        requirement_revision_path(
            task,
            "REQREV-000001",
        )
        / "manifest.json"
    )

    payload = json.loads(
        manifest_path.read_text(
            encoding="utf-8",
        )
    )
    payload["unexpected"] = True
    manifest_path.write_text(
        json.dumps(
            payload,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    with pytest.raises(
        RequirementRevisionManifestError,
        match="unexpected",
    ):
        load_requirement_revision(
            task_directory=task,
            requirement_revision_id=(
                "REQREV-000001"
            ),
        )


def test_unknown_manifest_file_field_is_rejected(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    _write_requirement(
        repo,
        "requirements.md",
        "REQ-001",
    )

    create_requirement_revision(
        repository_path=repo,
        task_directory=task,
        source_paths=[
            Path("requirements.md"),
        ],
    )

    manifest_path = (
        requirement_revision_path(
            task,
            "REQREV-000001",
        )
        / "manifest.json"
    )

    payload = json.loads(
        manifest_path.read_text(
            encoding="utf-8",
        )
    )
    payload["files"][0][
        "unexpected"
    ] = True
    manifest_path.write_text(
        json.dumps(
            payload,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    with pytest.raises(
        RequirementRevisionManifestError,
        match="unexpected",
    ):
        load_requirement_revision(
            task_directory=task,
            requirement_revision_id=(
                "REQREV-000001"
            ),
        )


def test_frozen_file_tampering_is_detected(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    _write_requirement(
        repo,
        "requirements.md",
        "REQ-001",
    )

    create_requirement_revision(
        repository_path=repo,
        task_directory=task,
        source_paths=[
            Path("requirements.md"),
        ],
    )

    frozen = (
        requirement_revision_path(
            task,
            "REQREV-000001",
        )
        / "files"
        / "requirements.md"
    )

    frozen.write_text(
        _requirement(
            "REQ-001",
            behavior="Tampered.",
        ),
        encoding="utf-8",
    )

    with pytest.raises(
        RequirementRevisionIntegrityError,
        match="fingerprint mismatch",
    ):
        load_requirement_revision(
            task_directory=task,
            requirement_revision_id=(
                "REQREV-000001"
            ),
        )


def test_manifest_set_fingerprint_tampering_is_detected(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    _write_requirement(
        repo,
        "requirements.md",
        "REQ-001",
    )

    create_requirement_revision(
        repository_path=repo,
        task_directory=task,
        source_paths=[
            Path("requirements.md"),
        ],
    )

    manifest_path = (
        requirement_revision_path(
            task,
            "REQREV-000001",
        )
        / "manifest.json"
    )

    payload = json.loads(
        manifest_path.read_text(
            encoding="utf-8",
        )
    )
    payload["fingerprint"] = (
        "sha256:"
        + "0" * 64
    )

    manifest_path.write_text(
        json.dumps(
            payload,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    with pytest.raises(
        RequirementRevisionIntegrityError,
        match="Requirement-set fingerprint",
    ):
        load_requirement_revision(
            task_directory=task,
            requirement_revision_id=(
                "REQREV-000001"
            ),
        )


def test_manifest_path_traversal_is_rejected(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    _write_requirement(
        repo,
        "requirements.md",
        "REQ-001",
    )

    create_requirement_revision(
        repository_path=repo,
        task_directory=task,
        source_paths=[
            Path("requirements.md"),
        ],
    )

    manifest_path = (
        requirement_revision_path(
            task,
            "REQREV-000001",
        )
        / "manifest.json"
    )

    payload = json.loads(
        manifest_path.read_text(
            encoding="utf-8",
        )
    )
    payload["files"][0][
        "source_path"
    ] = "../outside.md"
    payload["files"][0][
        "frozen_path"
    ] = "files/../outside.md"

    manifest_path.write_text(
        json.dumps(
            payload,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    with pytest.raises(
        RequirementRevisionManifestError,
        match="source_path",
    ):
        load_requirement_revision(
            task_directory=task,
            requirement_revision_id=(
                "REQREV-000001"
            ),
        )


def test_frozen_symlink_escape_is_rejected(
    tmp_path: Path,
) -> None:
    repo = _make_repo(tmp_path)
    task = tmp_path / "task"

    _write_requirement(
        repo,
        "requirements.md",
        "REQ-001",
    )

    create_requirement_revision(
        repository_path=repo,
        task_directory=task,
        source_paths=[
            Path("requirements.md"),
        ],
    )

    frozen = (
        requirement_revision_path(
            task,
            "REQREV-000001",
        )
        / "files"
        / "requirements.md"
    )

    original = frozen.read_bytes()
    outside = tmp_path / "outside-frozen.md"
    outside.write_bytes(original)

    frozen.unlink()
    frozen.symlink_to(outside)

    with pytest.raises(
        RequirementRevisionIntegrityError,
        match="escapes the revision directory",
    ):
        load_requirement_revision(
            task_directory=task,
            requirement_revision_id=(
                "REQREV-000001"
            ),
        )
