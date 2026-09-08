"""Controller-owned verification environment capability discovery.

Verification results are meaningful only when the execution environment
actually provides the runtimes and dependencies a Check requires.

This module mechanically distinguishes:

    PRODUCT CHECK FAILED

from:

    VERIFICATION ENVIRONMENT UNAVAILABLE

Capability discovery is:

- deterministic;
- Controller-owned (model claims are never authority);
- structural (PATH resolution, known project environment paths, explicit
  mechanical configuration);
- persistable and re-verifiable.

A capability expresses three distinct facts that must never be collapsed:

- the runtime executable is present;
- the required dependency surface is present;
- the execution policy authorizes the command.

For example, "node exists" is not "npm project verification ready".

This module does not execute Auditor-proposed commands, does not install
anything, and never falls back to unrestricted host execution.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
)

from long_agent_orchestrator.audit_runtime import (
    audit_cycle_directory,
)
from long_agent_orchestrator.controlled_execution_policy import (
    SANDBOX_EXECUTABLE_PATH,
    VerifiedProjectEnvironment,
    is_blocked_dependency_installation,
    is_under_system_runtime_root,
)
from long_agent_orchestrator.controlled_execution_sandbox import (
    probe_linux_namespace_sandbox,
)
from long_agent_orchestrator.runtime_json import (
    RuntimeJsonError,
    atomic_write_json,
    load_json_object,
)

SCHEMA_VERSION = 1

VerificationCapabilityKind = Literal[
    "system_python",
    "project_python_environment",
    "node_runtime",
    "node_package_manager",
    "node_package_runner",
    "node_dependency_surface",
    "browser_execution",
    "permitted_command_runtime",
    "execution_workspace",
]

VerificationEnvironmentUnavailableClassification = Literal[
    "executable_unavailable",
    "project_dependency_unavailable",
    "browser_unavailable",
    "execution_policy_unavailable",
    "workspace_preparation_failed",
]

VERIFICATION_ENVIRONMENT_UNAVAILABLE_CLASSIFICATIONS = frozenset(
    {
        "executable_unavailable",
        "project_dependency_unavailable",
        "browser_unavailable",
        "execution_policy_unavailable",
        "workspace_preparation_failed",
    }
)

EnvironmentBindingKind = Literal[
    "node_dependency_surface",
    "python_project_environment",
    "python_interpreter_tree",
    "playwright_browser_cache",
]

_MAX_STRUCTUREURAL_DIGEST_ENTRIES = 100_000

_BROWSER_EXECUTABLE_PATTERNS = (
    re.compile(
        r"^chromium-[0-9]+/chrome-linux(64)?/chrome$"
    ),
    re.compile(
        r"^chromium_headless_shell-[0-9]+/"
        r"chrome-headless-shell-linux(64)?/"
        r"chrome-headless-shell$"
    ),
)


class VerificationEnvironmentCapabilityError(
    RuntimeError
):
    """Base error for verification environment capability operations."""


class VerificationEnvironmentUnavailableError(
    VerificationEnvironmentCapabilityError
):
    """A required verification capability is mechanically unavailable.

    This is never a product Requirement failure. The structured fields are
    the authority; ``human_required_detail`` is rendered from them only and
    never includes environment variables or secrets.
    """

    def __init__(
        self,
        *,
        classification: (
            VerificationEnvironmentUnavailableClassification
        ),
        required_capability: str,
        missing_capability: str,
        reason: str,
        check_id: str | None = None,
        requirement_id: str | None = None,
    ) -> None:
        self.classification = classification
        self.required_capability = required_capability
        self.missing_capability = missing_capability
        self.reason = reason
        self.check_id = check_id
        self.requirement_id = requirement_id

        super().__init__(self.human_required_detail)

    @property
    def human_required_detail(self) -> str:
        parts = [
            "verification environment unavailable:",
        ]

        if self.check_id is not None:
            identity = f"check {self.check_id}"

            if self.requirement_id is not None:
                identity += (
                    f" (requirement {self.requirement_id})"
                )

            parts.append(identity + ";")

        parts.append(
            f"required capability {self.required_capability};"
        )
        parts.append(
            f"missing capability {self.missing_capability};"
        )
        parts.append(
            f"classification {self.classification};"
        )
        parts.append(self.reason)

        return " ".join(parts)


class VerificationCapability(BaseModel):
    """One mechanically discovered verification capability."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    kind: VerificationCapabilityKind
    available: bool
    executable_path: str | None = None
    identity: str | None = None
    reason: str | None = None


class VerificationEnvironmentSnapshot(BaseModel):
    """Persistable Controller-owned verification capability snapshot."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    schema_version: int = SCHEMA_VERSION
    capabilities: tuple[VerificationCapability, ...]
    digest: str = Field(
        pattern=r"^[0-9a-f]{64}$",
    )

    def capability(
        self,
        kind: VerificationCapabilityKind,
    ) -> VerificationCapability | None:
        for entry in self.capabilities:
            if entry.kind == kind:
                return entry

        return None

    def available(
        self,
        kind: VerificationCapabilityKind,
    ) -> bool:
        entry = self.capability(kind)
        return entry is not None and entry.available


class EnvironmentBinding(BaseModel):
    """One verified dependency/environment binding identity.

    The sandbox filesystem policy decides whether the verified host source is
    exposed read-only or through an ephemeral copy-on-write dependency layer.
    """

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    kind: EnvironmentBindingKind
    source_path: str
    target_path: str
    structural_digest: str | None = None


class ExecutionEnvironmentDecision(BaseModel):
    """Structured preflight outcome for one candidate execution argv."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    available: bool
    classification: (
        VerificationEnvironmentUnavailableClassification
        | None
    ) = None
    required_capability: str | None = None
    missing_capability: str | None = None
    reason: str | None = None
    bindings: tuple[EnvironmentBinding, ...] = ()


def _which_in_sandbox_path(name: str) -> str | None:
    """Resolve one executable through the fixed sandbox PATH only.

    Host PATH, shell aliases, and interactive shell profiles are never
    consulted.
    """

    return shutil.which(
        name,
        path=SANDBOX_EXECUTABLE_PATH,
    )


def _system_python_capability() -> VerificationCapability:
    resolved = _which_in_sandbox_path("python3")

    if resolved is None:
        return VerificationCapability(
            kind="system_python",
            available=False,
            reason=(
                "python3 is not resolvable from the "
                "sandbox system-runtime PATH"
            ),
        )

    return VerificationCapability(
        kind="system_python",
        available=True,
        executable_path=resolved,
        identity=str(Path(resolved).resolve()),
    )


def _read_pyvenv_home(
    venv_root: Path,
) -> str | None:
    config = venv_root / "pyvenv.cfg"

    if not config.is_file():
        return None

    try:
        text = config.read_text(
            encoding="utf-8",
            errors="replace",
        )
    except OSError:
        return None

    for line in text.splitlines():
        stripped = line.strip()

        if not stripped.startswith("home"):
            continue

        _, _, value = stripped.partition("=")

        normalized = value.strip()

        if normalized:
            return normalized

    return None


def _project_python_environment_capability(
    repository_path: Path,
) -> VerificationCapability:
    venv_root = repository_path / ".venv"

    if not venv_root.is_dir():
        return VerificationCapability(
            kind="project_python_environment",
            available=False,
            reason=(
                "project-local .venv does not exist "
                "in the product repository"
            ),
        )

    python = venv_root / "bin" / "python"

    if not python.is_file() or not os.access(
        python,
        os.X_OK,
    ):
        return VerificationCapability(
            kind="project_python_environment",
            available=False,
            reason=(
                "project-local .venv has no usable "
                "bin/python executable"
            ),
        )

    home = _read_pyvenv_home(venv_root)

    if home is None:
        return VerificationCapability(
            kind="project_python_environment",
            available=False,
            reason=(
                "project-local .venv pyvenv.cfg does "
                "not declare a base interpreter home"
            ),
        )

    home_path = Path(home)

    if not home_path.is_absolute():
        return VerificationCapability(
            kind="project_python_environment",
            available=False,
            reason=(
                "project-local .venv base interpreter "
                "home is not an absolute path"
            ),
        )

    base_python = home_path / "python3"

    if not base_python.exists():
        return VerificationCapability(
            kind="project_python_environment",
            available=False,
            reason=(
                "project-local .venv base interpreter "
                f"is unavailable: {base_python}"
            ),
        )

    trees = _interpreter_trees(base_python)

    if trees is None:
        return VerificationCapability(
            kind="project_python_environment",
            available=False,
            reason=(
                "project-local .venv base interpreter "
                "chain cannot be resolved"
            ),
        )

    try:
        resolved_python = python.resolve(strict=True)
        resolved_venv = venv_root.resolve(strict=True)
    except FileNotFoundError:
        return VerificationCapability(
            kind="project_python_environment",
            available=False,
            reason=(
                "project-local .venv paths disappeared "
                "during capability discovery"
            ),
        )

    pytest_path = venv_root / "bin" / "pytest"

    pytest_identity = (
        "pytest=available"
        if pytest_path.is_file()
        and os.access(pytest_path, os.X_OK)
        else "pytest=unavailable"
    )

    # The advertised executable is the environment invocation path, never
    # the symlink-resolved base interpreter: environment semantics depend
    # on the invocation path.
    invocation_python = resolved_venv / "bin" / "python"

    tree_identity = ",".join(str(tree) for tree in trees)

    return VerificationCapability(
        kind="project_python_environment",
        available=True,
        executable_path=str(invocation_python),
        identity=(
            f"venv={resolved_venv};"
            f"python={resolved_python};"
            f"interpreter_trees={tree_identity};"
            f"{pytest_identity}"
        ),
    )


def _executable_capability(
    kind: VerificationCapabilityKind,
    name: str,
) -> VerificationCapability:
    resolved = _which_in_sandbox_path(name)

    if resolved is None:
        return VerificationCapability(
            kind=kind,
            available=False,
            reason=(
                f"{name} is not resolvable from the "
                "sandbox system-runtime PATH"
            ),
        )

    return VerificationCapability(
        kind=kind,
        available=True,
        executable_path=resolved,
        identity=str(Path(resolved).resolve()),
    )


def structural_directory_digest(
    root: Path,
) -> tuple[str, int]:
    """Return a deterministic structural digest of one directory tree.

    The digest covers sorted relative paths, entry kinds, and sizes. It does
    not read file contents, so large dependency caches remain cheap to
    identify. The entry count is capped so pathological trees stay bounded;
    truncation is part of the digest input and therefore deterministic.
    """

    entries: list[tuple[str, str, int]] = []

    truncated = False

    for current_text, directories, files in os.walk(
        root,
        followlinks=False,
    ):
        current = Path(current_text)

        directories.sort()

        for filename in sorted(files):
            candidate = current / filename

            relative = candidate.relative_to(root)

            try:
                metadata = candidate.lstat()
            except OSError:
                continue

            if os.path.islink(candidate):
                entries.append(
                    (
                        relative.as_posix(),
                        "symlink",
                        0,
                    )
                )
            else:
                entries.append(
                    (
                        relative.as_posix(),
                        "file",
                        metadata.st_size,
                    )
                )

            if len(entries) >= (
                _MAX_STRUCTUREURAL_DIGEST_ENTRIES
            ):
                truncated = True
                break

        if truncated:
            break

    entries.sort()

    digest = hashlib.sha256()

    digest.update(
        b"long-agent-orchestrator.structural-directory.v1\x00"
    )

    digest.update(
        b"truncated" if truncated else b"complete"
    )

    for relative_path, kind, size in entries:
        digest.update(
            len(relative_path).to_bytes(8, "big")
        )
        digest.update(relative_path.encode("utf-8"))
        digest.update(len(kind).to_bytes(8, "big"))
        digest.update(kind.encode("ascii"))
        digest.update(size.to_bytes(8, "big"))

    return (
        "sha256:" + digest.hexdigest(),
        len(entries),
    )


def _node_dependency_surface_capability(
    repository_path: Path,
) -> VerificationCapability:
    node_modules = repository_path / "node_modules"

    if not node_modules.is_dir():
        return VerificationCapability(
            kind="node_dependency_surface",
            available=False,
            reason=(
                "node_modules dependency surface does "
                "not exist in the product repository"
            ),
        )

    try:
        resolved = node_modules.resolve(strict=True)
    except FileNotFoundError:
        return VerificationCapability(
            kind="node_dependency_surface",
            available=False,
            reason=(
                "node_modules dependency surface "
                "disappeared during capability discovery"
            ),
        )

    digest, entry_count = structural_directory_digest(
        resolved
    )

    lockfile_identity = ""

    for lockfile_name in (
        "package-lock.json",
        "npm-shrinkwrap.json",
        "yarn.lock",
        "pnpm-lock.yaml",
    ):
        lockfile = repository_path / lockfile_name

        if lockfile.is_file():
            lockfile_identity = (
                f";lockfile={lockfile_name}"
            )
            break

    return VerificationCapability(
        kind="node_dependency_surface",
        available=True,
        executable_path=None,
        identity=(
            f"path={resolved};entries={entry_count};"
            f"structural_digest={digest}"
            f"{lockfile_identity}"
        ),
    )


def _find_playwright_package(
    repository_path: Path,
) -> str | None:
    venv_lib = repository_path / ".venv" / "lib"

    if venv_lib.is_dir():
        for python_root in sorted(venv_lib.iterdir()):
            candidate = (
                python_root
                / "site-packages"
                / "playwright"
                / "__init__.py"
            )

            if candidate.is_file():
                return str(candidate.parent)

    for node_package in (
        repository_path
        / "node_modules"
        / "playwright",
        repository_path
        / "node_modules"
        / "@playwright"
        / "test",
    ):
        if node_package.is_dir():
            return str(node_package)

    return None


def browser_cache_directories() -> tuple[Path, ...]:
    """Return mechanical browser-cache search roots.

    Only explicit mechanical configuration is consulted: the dedicated
    PLAYWRIGHT_BROWSERS_PATH location and the default per-user cache. No
    interactive shell profile is involved. Environment variable values are
    never persisted into artifacts.
    """

    roots: list[Path] = []

    explicit = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")

    if explicit:
        roots.append(Path(explicit))

    home = os.environ.get("HOME")

    if home:
        roots.append(
            Path(home) / ".cache" / "ms-playwright"
        )

    unique: list[Path] = []

    for root in roots:
        if root not in unique:
            unique.append(root)

    return tuple(unique)


def find_browser_executable() -> str | None:
    """Return one mechanical browser executable path, if present."""

    for cache_root in browser_cache_directories():
        if not cache_root.is_dir():
            continue

        try:
            for candidate_text in _iter_relative_paths(
                cache_root,
            ):
                for pattern in (
                    _BROWSER_EXECUTABLE_PATTERNS
                ):
                    if pattern.fullmatch(
                        candidate_text
                    ):
                        executable = (
                            cache_root
                            / candidate_text
                        )

                        if (
                            executable.is_file()
                            and os.access(
                                executable,
                                os.X_OK,
                            )
                        ):
                            return str(executable)
        except OSError:
            continue

    for name in (
        "chromium",
        "chromium-browser",
        "google-chrome",
    ):
        resolved = _which_in_sandbox_path(name)

        if resolved is not None:
            return resolved

    return None


def _iter_relative_paths(
    root: Path,
) -> list[str]:
    relative: list[str] = []

    for current_text, _directories, files in os.walk(
        root,
        followlinks=False,
    ):
        current = Path(current_text)

        for filename in files:
            relative.append(
                (current / filename)
                .relative_to(root)
                .as_posix()
            )

    return relative


def _browser_execution_capability(
    repository_path: Path,
) -> VerificationCapability:
    package_path = _find_playwright_package(
        repository_path
    )

    browser_executable = find_browser_executable()

    if package_path is None and browser_executable is None:
        return VerificationCapability(
            kind="browser_execution",
            available=False,
            reason=(
                "no Playwright package and no browser "
                "executable were discovered"
            ),
        )

    if package_path is None:
        return VerificationCapability(
            kind="browser_execution",
            available=False,
            reason=(
                "browser executable exists but no "
                "Playwright package is available to "
                "drive it"
            ),
        )

    if browser_executable is None:
        return VerificationCapability(
            kind="browser_execution",
            available=False,
            identity=f"playwright={package_path}",
            reason=(
                "Playwright package is present but no "
                "browser executable was discovered"
            ),
        )

    return VerificationCapability(
        kind="browser_execution",
        available=True,
        executable_path=browser_executable,
        identity=(
            f"playwright={package_path};"
            f"browser={browser_executable}"
        ),
    )


def _permitted_command_runtime_capability() -> VerificationCapability:
    capability = probe_linux_namespace_sandbox()

    if not capability.available:
        return VerificationCapability(
            kind="permitted_command_runtime",
            available=False,
            reason=(
                capability.reason
                or (
                    "linux_namespace_v1 sandbox is "
                    "unavailable"
                )
            ),
        )

    return VerificationCapability(
        kind="permitted_command_runtime",
        available=True,
        identity=(
            "policy=system_runtime_v1+"
            "environment_binding_v1;"
            "provider=linux_namespace_v1;"
            "network=isolated_loopback_v1;"
            f"path={SANDBOX_EXECUTABLE_PATH}"
        ),
    )


def _execution_workspace_capability(
    task_directory: Path | None,
) -> VerificationCapability:
    if task_directory is None:
        return VerificationCapability(
            kind="execution_workspace",
            available=False,
            reason=(
                "no task directory was supplied for "
                "workspace availability discovery"
            ),
        )

    if not task_directory.is_dir():
        return VerificationCapability(
            kind="execution_workspace",
            available=False,
            reason=(
                "task directory does not exist for "
                "execution workspace preparation"
            ),
        )

    if not os.access(task_directory, os.W_OK):
        return VerificationCapability(
            kind="execution_workspace",
            available=False,
            reason=(
                "task directory is not writable for "
                "execution workspace preparation"
            ),
        )

    return VerificationCapability(
        kind="execution_workspace",
        available=True,
        identity=str(task_directory.resolve()),
    )


def _snapshot_digest(
    capabilities: tuple[VerificationCapability, ...],
) -> str:
    payload: list[dict[str, object]] = []

    for capability in sorted(
        capabilities,
        key=lambda item: item.kind,
    ):
        payload.append(
            capability.model_dump(mode="json")
        )

    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")

    return hashlib.sha256(encoded).hexdigest()


def discover_verification_environment(
    repository_path: Path,
    *,
    task_directory: Path | None = None,
) -> VerificationEnvironmentSnapshot:
    """Mechanically discover the current verification environment.

    The result is Controller-owned authority. A model's claim that a tool
    exists can never override this discovery.
    """

    resolved_repository = repository_path.resolve()

    capabilities = (
        _system_python_capability(),
        _project_python_environment_capability(
            resolved_repository
        ),
        _executable_capability("node_runtime", "node"),
        _executable_capability(
            "node_package_manager",
            "npm",
        ),
        _executable_capability(
            "node_package_runner",
            "npx",
        ),
        _node_dependency_surface_capability(
            resolved_repository
        ),
        _browser_execution_capability(
            resolved_repository
        ),
        _permitted_command_runtime_capability(),
        _execution_workspace_capability(
            task_directory
        ),
    )

    ordered = tuple(
        sorted(
            capabilities,
            key=lambda item: item.kind,
        )
    )

    return VerificationEnvironmentSnapshot(
        capabilities=ordered,
        digest=_snapshot_digest(ordered),
    )


def _interpreter_trees(
    base_python: Path,
) -> tuple[Path, ...] | None:
    """Follow the base-interpreter symlink chain to its trees.

    Managed interpreters frequently use shim directories (sometimes whole
    directory symlinks) whose binaries link onward into the real
    interpreter tree. Every distinct tree path literally referenced by the
    chain must be exposed to the sandbox, because the kernel re-resolves
    symlink targets inside the chroot exactly as written. Trees are
    therefore returned as literal chain paths, never symlink-resolved.
    """

    trees: list[Path] = []

    current = base_python

    for _step in range(5):
        if not current.exists():
            return None

        tree = current.parent.parent

        if tree not in trees:
            trees.append(tree)

        if not current.is_symlink():
            return tuple(trees)

        try:
            target = Path(os.readlink(current))
        except OSError:
            return None

        if not target.is_absolute():
            target = current.parent / target

        current = target

    return tuple(trees)


def _venv_binding_paths(
    snapshot: VerificationEnvironmentSnapshot,
    repository_path: Path,
) -> (
    tuple[
        Path,
        Path,
        tuple[
            Path,
            ...,
        ],
    ]
    | None
):
    """Return verified (python, venv_root, interpreter_trees) paths."""

    entry = snapshot.capability(
        "project_python_environment"
    )

    if entry is None or not entry.available:
        return None

    venv_root = repository_path / ".venv"

    python = venv_root / "bin" / "python"

    if not python.is_file() or not os.access(
        python,
        os.X_OK,
    ):
        return None

    home = _read_pyvenv_home(venv_root)

    if home is None:
        return None

    home_path = Path(home)

    if not home_path.is_absolute():
        return None

    base_python = home_path / "python3"

    if not base_python.exists():
        return None

    trees = _interpreter_trees(base_python)

    if trees is None:
        return None

    try:
        resolved_venv = venv_root.resolve(strict=True)
    except FileNotFoundError:
        return None

    return (
        python.resolve(strict=True),
        resolved_venv,
        trees,
    )


def verified_project_environment_for(
    snapshot: VerificationEnvironmentSnapshot,
    repository_path: Path,
) -> VerifiedProjectEnvironment | None:
    """Return the policy-facing identity of a verified project environment.

    Returns None when the Controller discovery has not verified one project
    Python environment for this repository right now.
    """

    paths = _venv_binding_paths(
        snapshot,
        repository_path.resolve(),
    )

    if paths is None:
        return None

    return VerifiedProjectEnvironment(
        venv_root=paths[1],
        interpreter_trees=paths[2],
    )


def _node_modules_binding(
    snapshot: VerificationEnvironmentSnapshot,
    repository_path: Path,
) -> EnvironmentBinding | None:
    entry = snapshot.capability(
        "node_dependency_surface"
    )

    if entry is None or not entry.available:
        return None

    node_modules = repository_path / "node_modules"

    if not node_modules.is_dir():
        return None

    resolved = node_modules.resolve(strict=True)

    digest, _count = structural_directory_digest(
        resolved
    )

    return EnvironmentBinding(
        kind="node_dependency_surface",
        source_path=str(resolved),
        target_path="/workspace/node_modules",
        structural_digest=digest,
    )


def _playwright_browser_cache_binding(
    snapshot: VerificationEnvironmentSnapshot,
) -> EnvironmentBinding | None:
    """Project the verified Playwright browser cache into the sandbox.

    Browser discovery runs on the Controller host, while the controlled
    execution worker intentionally uses HOME=/tmp. A discovered browser is
    therefore usable in the sandbox only when its verified Playwright cache is
    explicitly exposed at Playwright's sandbox-default cache location.

    The cache is verification-environment state and is mounted read-only.
    """
    entry = snapshot.capability(
        "browser_execution"
    )

    if (
        entry is None
        or not entry.available
        or entry.executable_path is None
    ):
        return None

    try:
        executable = Path(
            entry.executable_path
        ).resolve(strict=True)
    except (FileNotFoundError, OSError):
        return None

    for candidate_root in browser_cache_directories():
        try:
            resolved_root = candidate_root.resolve(
                strict=True
            )
        except (FileNotFoundError, OSError):
            continue

        if not resolved_root.is_dir():
            continue

        try:
            executable.relative_to(
                resolved_root
            )
        except ValueError:
            continue

        digest, _count = structural_directory_digest(
            resolved_root
        )

        return EnvironmentBinding(
            kind="playwright_browser_cache",
            source_path=str(resolved_root),
            target_path="/tmp/.cache/ms-playwright",
            structural_digest=digest,
        )

    return None


def _argv_references_playwright(
    argv: Sequence[str],
) -> bool:
    for argument in argv:
        lowered = argument.lower()

        if "playwright" in lowered:
            return True

    return False


def _is_npm_executable(argument: str) -> bool:
    """Return whether one argv token mechanically names npm."""
    return Path(argument).name.lower() in {
        "npm",
        "npm.cmd",
        "npm-cli.js",
    }


def _npm_script_name_from_argv(
    argv: Sequence[str],
) -> str | None:
    """Return the npm script selected by argv, when mechanically knowable."""
    npm_index: int | None = None

    for index, argument in enumerate(argv):
        if _is_npm_executable(argument):
            npm_index = index
            break

    if npm_index is None:
        return None

    tail = argv[npm_index + 1 :]

    subcommand_index: int | None = None
    subcommand: str | None = None

    for index, argument in enumerate(tail):
        if argument.startswith("-"):
            continue

        subcommand_index = index
        subcommand = argument
        break

    if (
        subcommand is None
        or subcommand_index is None
    ):
        return None

    if subcommand in {"test", "tst"}:
        return "test"

    if subcommand == "start":
        return "start"

    if subcommand not in {
        "run",
        "run-script",
    }:
        return None

    for argument in tail[
        subcommand_index + 1 :
    ]:
        if argument.startswith("-"):
            continue

        return argument

    return None


def _split_declared_script_commands(
    script: str,
) -> tuple[tuple[str, ...], ...]:
    """Tokenize simple declared npm-script command chains mechanically."""
    commands: list[tuple[str, ...]] = []

    for fragment in re.split(
        r"&&|\|\||;|\n|\|",
        script,
    ):
        fragment = fragment.strip()

        if not fragment:
            continue

        try:
            tokens = tuple(
                shlex.split(fragment)
            )
        except ValueError:
            continue

        if tokens:
            commands.append(tokens)

    return tuple(commands)


def _declared_script_references_playwright(
    *,
    script_name: str,
    scripts: dict[str, str],
    visited: set[str],
) -> bool:
    """Resolve one package.json script graph without executing it."""
    if script_name in visited:
        return False

    visited.add(script_name)

    script_names = (
        f"pre{script_name}",
        script_name,
        f"post{script_name}",
    )

    for current_name in script_names:
        script = scripts.get(current_name)

        if script is None:
            continue

        for command_argv in (
            _split_declared_script_commands(
                script
            )
        ):
            if _argv_references_playwright(
                command_argv
            ):
                return True

            nested_script = (
                _npm_script_name_from_argv(
                    command_argv
                )
            )

            if (
                nested_script is not None
                and (
                    _declared_script_references_playwright(
                        script_name=(
                            nested_script
                        ),
                        scripts=scripts,
                        visited=visited,
                    )
                )
            ):
                return True

    return False


def _npm_script_references_playwright(
    argv: Sequence[str],
    *,
    repository_path: Path,
) -> bool:
    """Return whether declared npm-script expansion reaches Playwright."""
    script_name = (
        _npm_script_name_from_argv(argv)
    )

    if script_name is None:
        return False

    package_json = (
        repository_path / "package.json"
    )

    if not package_json.is_file():
        return False

    try:
        payload = json.loads(
            package_json.read_text(
                encoding="utf-8"
            )
        )
    except (
        OSError,
        UnicodeDecodeError,
        json.JSONDecodeError,
    ):
        return False

    raw_scripts = payload.get("scripts")

    if not isinstance(raw_scripts, dict):
        return False

    scripts = {
        key: value
        for key, value
        in raw_scripts.items()
        if isinstance(key, str)
        and isinstance(value, str)
    }

    return (
        _declared_script_references_playwright(
            script_name=script_name,
            scripts=scripts,
            visited=set(),
        )
    )


def _argv_requires_playwright(
    argv: Sequence[str],
    *,
    repository_path: Path,
) -> bool:
    """Resolve direct or declared npm-script Playwright dependency."""
    return (
        _argv_references_playwright(argv)
        or _npm_script_references_playwright(
            argv,
            repository_path=(
                repository_path
            ),
        )
    )


def _npm_requires_dependency_surface(
    argv: Sequence[str],
) -> bool:
    surface_subcommands = {
        "test",
        "tst",
        "run",
        "run-script",
        "start",
        "exec",
    }

    # npm accepts global options (notably ``--prefix PATH``) before its
    # lifecycle subcommand. Looking only at the first non-option token treats
    # the option value as the command and incorrectly omits node_modules from
    # the sandbox. Conservatively bind the verified dependency surface when
    # any lifecycle subcommand token is present; an unnecessary immutable/COW
    # binding is safe, while a missing one makes verification impossible.
    return any(
        argument in surface_subcommands for argument in argv[1:]
    )


def classify_execution_environment(
    *,
    argv: Sequence[str],
    snapshot: VerificationEnvironmentSnapshot,
    repository_path: Path,
    snapshot_paths: frozenset[str] = frozenset(),
) -> ExecutionEnvironmentDecision:
    """Deterministically classify one candidate execution argv.

    Classification happens structurally at the launch/preflight layer. It
    never relies on parsing stderr substrings such as "command not found".
    """

    if not argv:
        return ExecutionEnvironmentDecision(
            available=False,
            classification="executable_unavailable",
            required_capability="argv",
            missing_capability="argv",
            reason="candidate argv is empty",
        )

    if is_blocked_dependency_installation(argv):
        return ExecutionEnvironmentDecision(
            available=False,
            classification=(
                "execution_policy_unavailable"
            ),
            required_capability=(
                "dependency installation"
            ),
            missing_capability=(
                "automatic dependency installation "
                "authorization"
            ),
            reason=(
                "automatic dependency installation is "
                "not permitted by controlled execution "
                "policy"
            ),
        )

    resolved_repository = repository_path.resolve()

    executable = argv[0]

    bindings: list[EnvironmentBinding] = []

    needs_node_surface = False
    needs_browser = False

    if "/" in executable:
        if not Path(executable).is_absolute():
            return ExecutionEnvironmentDecision(
                available=False,
                classification=(
                    "executable_unavailable"
                ),
                required_capability=(
                    f"executable {executable}"
                ),
                missing_capability=(
                    "absolute executable path"
                ),
                reason=(
                    "argv[0] containing '/' must be an "
                    "absolute path"
                ),
            )

        venv_paths = _venv_binding_paths(
            snapshot,
            resolved_repository,
        )

        try:
            executable_path = Path(executable).resolve(
                strict=True
            )
        except FileNotFoundError:
            return ExecutionEnvironmentDecision(
                available=False,
                classification=(
                    "executable_unavailable"
                ),
                required_capability=(
                    f"executable {executable}"
                ),
                missing_capability=(
                    f"executable {executable}"
                ),
                reason=(
                    "requested executable does not "
                    "exist"
                ),
            )

        if is_under_system_runtime_root(executable_path):
            # System-runtime executables need no environment binding, but
            # the shared browser/dependency-surface checks below still
            # apply to the complete argv.
            pass
        elif (
            venv_paths is not None
            and (
                executable_path == venv_paths[0]
                or venv_paths[1]
                in executable_path.parents
                or any(
                    tree in executable_path.parents
                    for tree in venv_paths[2]
                )
            )
        ):
            if any(
                path.startswith(".venv/")
                or path == ".venv"
                for path in snapshot_paths
            ):
                return ExecutionEnvironmentDecision(
                    available=False,
                    classification=(
                        "execution_policy_unavailable"
                    ),
                    required_capability=(
                        "project python environment "
                        "binding"
                    ),
                    missing_capability=(
                        "snapshot-excluded project "
                        "python environment"
                    ),
                    reason=(
                        ".venv is part of the Product "
                        "Snapshot and cannot be bound "
                        "as a verification environment"
                    ),
                )

            _, venv_root, interpreter_trees = venv_paths

            bindings.append(
                EnvironmentBinding(
                    kind=(
                        "python_project_environment"
                    ),
                    source_path=str(venv_root),
                    target_path=str(venv_root),
                    structural_digest=None,
                )
            )

            # Interpreter trees inside the read-only system runtime are
            # already exposed by linux_namespace_v1; binding them again is
            # unnecessary. Every other tree in the interpreter chain must
            # be exposed for the environment to execute.
            for interpreter_tree in interpreter_trees:
                try:
                    resolved_tree = (
                        interpreter_tree.resolve(
                            strict=True
                        )
                    )
                except FileNotFoundError:
                    continue

                if is_under_system_runtime_root(
                    resolved_tree
                ):
                    continue

                bindings.append(
                    EnvironmentBinding(
                        kind=(
                            "python_interpreter_tree"
                        ),
                        source_path=str(
                            interpreter_tree
                        ),
                        target_path=str(
                            interpreter_tree
                        ),
                        structural_digest=None,
                    )
                )
        else:
            return ExecutionEnvironmentDecision(
                available=False,
                classification=(
                    "execution_policy_unavailable"
                ),
                required_capability=(
                    f"executable {executable}"
                ),
                missing_capability=(
                    "authorized verification "
                    "environment executable"
                ),
                reason=(
                    "absolute executables outside the "
                    "system runtime and verified "
                    "project environment are not "
                    "authorized"
                ),
            )
    else:
        resolved_executable = _which_in_sandbox_path(
            executable
        )

        if resolved_executable is None:
            return ExecutionEnvironmentDecision(
                available=False,
                classification=(
                    "executable_unavailable"
                ),
                required_capability=(
                    f"executable {executable}"
                ),
                missing_capability=(
                    f"executable {executable} from the "
                    "sandbox system-runtime PATH"
                ),
                reason=(
                    f"{executable} is not resolvable "
                    "from the sandbox system-runtime "
                    "PATH"
                ),
            )

        executable_name = Path(
            resolved_executable
        ).name.lower()

        if executable_name == "npm":
            if not snapshot.available(
                "node_package_manager"
            ):
                return ExecutionEnvironmentDecision(
                    available=False,
                    classification=(
                        "executable_unavailable"
                    ),
                    required_capability=(
                        "node package manager"
                    ),
                    missing_capability=(
                        "node package manager"
                    ),
                    reason=(
                        "npm capability is unavailable"
                    ),
                )

            if _npm_requires_dependency_surface(argv):
                needs_node_surface = True
        elif executable_name == "npx":
            if not snapshot.available(
                "node_package_runner"
            ):
                return ExecutionEnvironmentDecision(
                    available=False,
                    classification=(
                        "executable_unavailable"
                    ),
                    required_capability=(
                        "node package runner"
                    ),
                    missing_capability=(
                        "node package runner"
                    ),
                    reason=(
                        "npx capability is unavailable"
                    ),
                )

            needs_node_surface = True
        elif executable_name == "node":
            if not snapshot.available("node_runtime"):
                return ExecutionEnvironmentDecision(
                    available=False,
                    classification=(
                        "executable_unavailable"
                    ),
                    required_capability=(
                        "node runtime"
                    ),
                    missing_capability=(
                        "node runtime"
                    ),
                    reason=(
                        "node capability is unavailable"
                    ),
                )

    if _argv_requires_playwright(
        argv,
        repository_path=resolved_repository,
    ):
        needs_browser = True

    if needs_node_surface:
        binding = _node_modules_binding(
            snapshot,
            resolved_repository,
        )

        if binding is None:
            return ExecutionEnvironmentDecision(
                available=False,
                classification=(
                    "project_dependency_unavailable"
                ),
                required_capability=(
                    "node dependency surface"
                ),
                missing_capability=(
                    "node_modules dependency surface"
                ),
                reason=(
                    "the Node runtime is available but "
                    "the project node_modules "
                    "dependency surface is missing"
                ),
            )

        if any(
            path.startswith("node_modules/")
            or path == "node_modules"
            for path in snapshot_paths
        ):
            return ExecutionEnvironmentDecision(
                available=False,
                classification=(
                    "execution_policy_unavailable"
                ),
                required_capability=(
                    "node dependency surface binding"
                ),
                missing_capability=(
                    "snapshot-excluded node_modules"
                ),
                reason=(
                    "node_modules is part of the "
                    "Product Snapshot and cannot be "
                    "bound as a verification "
                    "environment"
                ),
            )

        bindings.append(binding)

    if needs_browser and not snapshot.available(
        "browser_execution"
    ):
        browser_entry = snapshot.capability(
            "browser_execution"
        )

        return ExecutionEnvironmentDecision(
            available=False,
            classification="browser_unavailable",
            required_capability="browser execution",
            missing_capability=(
                "browser executable or Playwright "
                "package"
            ),
            reason=(
                browser_entry.reason
                if browser_entry is not None
                and browser_entry.reason is not None
                else "browser capability is unavailable"
            ),
        )

    if needs_browser:
        browser_binding = (
            _playwright_browser_cache_binding(
                snapshot
            )
        )

        if browser_binding is None:
            return ExecutionEnvironmentDecision(
                available=False,
                classification="browser_unavailable",
                required_capability=(
                    "sandbox-realizable browser execution"
                ),
                missing_capability=(
                    "verified Playwright browser cache binding"
                ),
                reason=(
                    "browser_execution was discovered on the "
                    "Controller host, but the verified browser "
                    "executable is not contained in a Playwright "
                    "browser cache that can be projected into the "
                    "controlled-execution sandbox"
                ),
            )

        bindings.append(
            browser_binding
        )

    return ExecutionEnvironmentDecision(
        available=True,
        bindings=tuple(bindings),
    )


def verification_environment_snapshot_path(
    task_directory: Path,
    audit_cycle: int,
) -> Path:
    """Return the per-cycle verification environment snapshot path."""

    return (
        audit_cycle_directory(
            task_directory,
            audit_cycle,
        )
        / "verification-environment.json"
    )


def persist_verification_environment_snapshot(
    task_directory: Path,
    *,
    audit_cycle: int,
    snapshot: VerificationEnvironmentSnapshot,
) -> Path:
    """Persist the latest Controller discovery for one Audit Cycle.

    This is re-verifiable runtime state, not an immutable fact: authority
    always belongs to a fresh discovery, never to a persisted copy.
    """

    path = verification_environment_snapshot_path(
        task_directory,
        audit_cycle,
    )

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    atomic_write_json(
        path,
        snapshot.model_dump(mode="json"),
    )

    return path


def load_verification_environment_snapshot(
    task_directory: Path,
    *,
    audit_cycle: int,
) -> VerificationEnvironmentSnapshot | None:
    """Load the persisted snapshot, if present. Informational only."""

    path = verification_environment_snapshot_path(
        task_directory,
        audit_cycle,
    )

    if not path.exists():
        return None

    try:
        payload = load_json_object(path)
    except RuntimeJsonError:
        return None

    try:
        return (
            VerificationEnvironmentSnapshot
            .model_validate(payload)
        )
    except ValueError:
        return None


def render_verification_environment_capabilities(
    snapshot: VerificationEnvironmentSnapshot,
) -> str:
    """Render authoritative capability context for the Task Auditor."""

    lines = [
        "Verification environment capabilities "
        "(Controller-discovered, authoritative):",
    ]

    for capability in snapshot.capabilities:
        status = (
            "available"
            if capability.available
            else "unavailable"
        )

        line = f"- {capability.kind}: {status}"

        if (
            capability.available
            and capability.executable_path is not None
        ):
            line += (
                f", executable={capability.executable_path}"
            )

        if (
            capability.available
            and capability.identity is not None
        ):
            line += f", identity={capability.identity}"

        if (
            not capability.available
            and capability.reason is not None
        ):
            line += f", reason={capability.reason}"

        lines.append(line)

    lines.extend(
        [
            "",
            "Do not request executables listed as unavailable.",
            "A controlled execution that cannot run because a "
            "capability is unavailable is a verification "
            "environment problem, not a product Requirement "
            "failure. Never report it as product evidence.",
        ]
    )

    return "\n".join(lines)
