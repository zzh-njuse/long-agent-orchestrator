"""Regression tests for npm-script browser capability resolution."""

from __future__ import annotations

import json
from pathlib import Path

from long_agent_orchestrator.verification_environment_capabilities import (
    _argv_requires_playwright,
    _npm_script_references_playwright,
)


def _write_package(
    repository: Path,
    scripts: dict[str, str],
) -> None:
    repository.mkdir(
        parents=True,
        exist_ok=True,
    )
    (repository / "package.json").write_text(
        json.dumps(
            {
                "scripts": scripts,
            }
        ),
        encoding="utf-8",
    )


def test_direct_playwright_still_requires_browser(
    tmp_path: Path,
) -> None:
    _write_package(
        tmp_path,
        {},
    )

    assert _argv_requires_playwright(
        (
            "npx",
            "playwright",
            "test",
        ),
        repository_path=tmp_path,
    )


def test_direct_npm_script_reaches_playwright(
    tmp_path: Path,
) -> None:
    _write_package(
        tmp_path,
        {
            "test:e2e": "playwright test",
        },
    )

    assert _npm_script_references_playwright(
        (
            "npm",
            "run",
            "test:e2e",
        ),
        repository_path=tmp_path,
    )


def test_absolute_npm_cli_script_reaches_playwright(
    tmp_path: Path,
) -> None:
    _write_package(
        tmp_path,
        {
            "test:e2e": "playwright test",
        },
    )

    assert _npm_script_references_playwright(
        (
            "/usr/lib/node_modules/npm/bin/npm-cli.js",
            "run",
            "test:e2e",
        ),
        repository_path=tmp_path,
    )


def test_transitive_verify_script_reaches_playwright(
    tmp_path: Path,
) -> None:
    _write_package(
        tmp_path,
        {
            "typecheck": "tsc --noEmit",
            "build": "vite build",
            "test": "vitest",
            "test:e2e": "playwright test",
            "verify": (
                "npm run typecheck && npm run build && npm test -- --run && npm run test:e2e"
            ),
        },
    )

    assert _npm_script_references_playwright(
        (
            "npm",
            "run",
            "verify",
        ),
        repository_path=tmp_path,
    )


def test_multilevel_script_recursion_reaches_playwright(
    tmp_path: Path,
) -> None:
    _write_package(
        tmp_path,
        {
            "verify": "npm run ci",
            "ci": "npm run test:e2e",
            "test:e2e": "playwright test",
        },
    )

    assert _npm_script_references_playwright(
        (
            "npm",
            "run",
            "verify",
        ),
        repository_path=tmp_path,
    )


def test_script_cycle_terminates_without_false_browser_claim(
    tmp_path: Path,
) -> None:
    _write_package(
        tmp_path,
        {
            "a": "npm run b",
            "b": "npm run a",
        },
    )

    assert not _npm_script_references_playwright(
        (
            "npm",
            "run",
            "a",
        ),
        repository_path=tmp_path,
    )


def test_normal_build_script_does_not_gain_browser(
    tmp_path: Path,
) -> None:
    _write_package(
        tmp_path,
        {
            "build": "tsc --noEmit && vite build",
            "test:e2e": "playwright test",
        },
    )

    assert not _npm_script_references_playwright(
        (
            "npm",
            "run",
            "build",
        ),
        repository_path=tmp_path,
    )


def test_missing_script_does_not_gain_browser(
    tmp_path: Path,
) -> None:
    _write_package(
        tmp_path,
        {
            "test:e2e": "playwright test",
        },
    )

    assert not _npm_script_references_playwright(
        (
            "npm",
            "run",
            "missing",
        ),
        repository_path=tmp_path,
    )


def test_npm_test_shorthand_resolves_test_script(
    tmp_path: Path,
) -> None:
    _write_package(
        tmp_path,
        {
            "test": "playwright test",
        },
    )

    assert _npm_script_references_playwright(
        (
            "npm",
            "test",
        ),
        repository_path=tmp_path,
    )


def test_pre_and_post_hooks_are_part_of_declared_graph(
    tmp_path: Path,
) -> None:
    _write_package(
        tmp_path,
        {
            "verify": "echo verify",
            "postverify": "npm run test:e2e",
            "test:e2e": "playwright test",
        },
    )

    assert _npm_script_references_playwright(
        (
            "npm",
            "run",
            "verify",
        ),
        repository_path=tmp_path,
    )
