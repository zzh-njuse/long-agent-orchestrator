"""Static import boundary guard (Stage A4, ADR-0001 §2.5).

AST walk over every production module asserting the frozen boundary:

- the legacy top-level runner modules are gone and imported nowhere;
- concrete Claude adapter imports (``backends.claude.*``) appear only
  inside ``backends/claude/`` internals and exactly one composition
  root, ``backends/registry.py`` — there is no broad exemption for
  ``cli.py`` or ``autonomous_runtime.py``.

The allowlist below is the frozen ADR allowlist; widening it requires
an explicit plan amendment.
"""

from __future__ import annotations

import ast
from pathlib import Path

PACKAGE_ROOT = (
    Path(__file__).parent.parent
    / "src"
    / "long_agent_orchestrator"
)

_PACKAGE_PREFIX = "long_agent_orchestrator"

# Legacy top-level modules: banned everywhere, no exemptions. They
# were moved into ``backends/claude/`` in Stage A2 and must not
# reappear.
_LEGACY_MODULES = (
    "claude_runner",
    "budgeted_claude_runner",
    "logged_claude_runner",
    "effort",
)

# The frozen composition-root allowlist for concrete adapter imports.
_ADAPTER_IMPORT_ALLOWLIST = (
    "backends/registry.py",
)


def _iter_import_targets(
    tree: ast.Module,
) -> list[str]:
    targets: list[str] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                targets.append(alias.name)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            for alias in node.names:
                targets.append(f"{module}.{alias.name}")
            if node.module:
                targets.append(node.module)

    return targets


def _relative(path: Path) -> str:
    return path.relative_to(PACKAGE_ROOT).as_posix()


def test_legacy_runner_modules_no_longer_exist() -> None:
    for name in _LEGACY_MODULES:
        assert not (
            PACKAGE_ROOT / f"{name}.py"
        ).exists(), f"legacy module must stay removed: {name}"


def test_no_module_imports_legacy_runner_modules() -> None:
    banned = {
        f"{_PACKAGE_PREFIX}.{name}"
        for name in _LEGACY_MODULES
    }

    for path in sorted(PACKAGE_ROOT.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))

        for target in _iter_import_targets(tree):
            assert target not in banned, (
                f"{_relative(path)} imports banned legacy module: "
                f"{target}"
            )


def test_adapter_imports_are_confined_to_the_frozen_allowlist() -> None:
    adapter_prefix = f"{_PACKAGE_PREFIX}.backends.claude"

    violations: list[str] = []
    allowed_files: set[str] = set()

    for path in sorted(PACKAGE_ROOT.rglob("*.py")):
        relative = _relative(path)

        if relative.startswith("backends/claude/"):
            # Adapter internals may import their own package.
            allowed_files.add(relative)
            continue

        if relative in _ADAPTER_IMPORT_ALLOWLIST:
            allowed_files.add(relative)
            continue

        tree = ast.parse(path.read_text(encoding="utf-8"))

        for target in _iter_import_targets(tree):
            if target == adapter_prefix or target.startswith(
                adapter_prefix + "."
            ):
                violations.append(
                    f"{relative} imports {target}"
                )

    assert not violations, (
        "concrete adapter imports outside the frozen allowlist: "
        + "; ".join(violations)
    )


def test_adapter_import_allowlist_is_exactly_the_composition_root() -> None:
    assert _ADAPTER_IMPORT_ALLOWLIST == ("backends/registry.py",)

    # No broad exemption for Controller/runtime modules.
    for forbidden in (
        "cli.py",
        "autonomous_runtime.py",
        "autonomous_invocation.py",
        "backend_invoker.py",
    ):
        assert (
            forbidden not in _ADAPTER_IMPORT_ALLOWLIST
        )


def test_composition_root_is_the_sole_adapter_importer() -> None:
    registry = PACKAGE_ROOT / "backends" / "registry.py"

    tree = ast.parse(registry.read_text(encoding="utf-8"))

    adapter_targets = [
        target
        for target in _iter_import_targets(tree)
        if "backends.claude" in target
    ]

    assert adapter_targets, (
        "backends/registry.py must compose the concrete adapter"
    )

    for target in adapter_targets:
        assert target.startswith(
            "long_agent_orchestrator.backends.claude."
        )
