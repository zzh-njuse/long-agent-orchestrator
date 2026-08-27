"""Claude Code environment capability probe (``claude mcp list``).

Absorbed in Stage A2 (coupling C12): the MCP list parsing, status
normalization, and ``mcp__<server>`` permission-rule grammar moved here
from ``autonomous_environment_capabilities`` / ``autonomous_runtime``.
The sanitized ``EnvironmentCapabilitySnapshot`` model stays in core
because it is persisted state; the prompt renderer also stays in core
(prompt composition with capability injection is Controller-owned).
Probe failures are represented in the returned snapshot and never
interrupt the autonomous task (fail-open, ADR-0001 §4).
"""

import json
import re
import subprocess
from collections.abc import Sequence
from pathlib import Path

from long_agent_orchestrator.autonomous_environment_capabilities import (
    EnvironmentCapabilitySnapshot,
    McpServerCapability,
    McpStatus,
)

_MCP_LINE_RE = re.compile(
    r"^\s*(?P<name>[A-Za-z0-9_.-]+):\s+.+?\s+-\s+(?P<status>.+?)\s*$"
)


def _normalize_mcp_status(raw_status: str) -> McpStatus:
    """Normalize human-readable Claude CLI MCP status text."""

    normalized = raw_status.casefold()

    if "needs authentication" in normalized or "needs auth" in normalized:
        return "needs_auth"

    if "disabled" in normalized:
        return "disabled"

    if (
        "failed" in normalized
        or "error" in normalized
        or "not connected" in normalized
        or "unavailable" in normalized
    ):
        return "failed"

    if "pending" in normalized or "connecting" in normalized:
        return "pending"

    if "connected" in normalized:
        return "connected"

    return "unknown"


def parse_mcp_list_output(
    output: str,
) -> EnvironmentCapabilitySnapshot:
    """Parse ``claude mcp list`` without retaining URLs or secrets."""

    servers: dict[str, McpServerCapability] = {}

    for line in output.splitlines():
        match = _MCP_LINE_RE.match(line)

        if match is None:
            continue

        server_name = match.group("name")
        raw_status = match.group("status")

        servers[server_name] = McpServerCapability(
            status=_normalize_mcp_status(raw_status),
        )

    return EnvironmentCapabilitySnapshot(
        probe_status="success",
        mcp_servers=servers,
    )


def permission_status_for_server(
    server_name: str,
    allow_rules: Sequence[str] | None,
) -> str:
    """Return whether settings grant non-interactive access to a server."""

    if allow_rules is None:
        return "unknown"

    server_rule = f"mcp__{server_name}"
    tool_prefix = f"{server_rule}__"

    for raw_rule in allow_rules:
        rule = raw_rule.strip()

        # Claude Code accepts both server-level forms:
        # mcp__<server> and mcp__<server>__*
        if rule in {
            server_rule,
            f"{tool_prefix}*",
        }:
            return "allowed"

        if rule.startswith(tool_prefix) and len(rule) > len(tool_prefix):
            return "allowed"

    return "not_allowed"


def apply_permission_rules(
    snapshot: EnvironmentCapabilitySnapshot,
    allow_rules: Sequence[str] | None,
) -> EnvironmentCapabilitySnapshot:
    """Attach sanitized permission status to an MCP snapshot."""

    servers = {
        name: capability.model_copy(
            update={
                "noninteractive_permission": (
                    permission_status_for_server(
                        name,
                        allow_rules,
                    )
                )
            }
        )
        for name, capability in snapshot.mcp_servers.items()
    }

    return snapshot.model_copy(
        update={
            "mcp_servers": servers,
        }
    )


def build_environment_capability_snapshot(
    mcp_list_output: str,
    allow_rules: Sequence[str] | None,
) -> EnvironmentCapabilitySnapshot:
    """Build a sanitized snapshot from CLI output and permission rules."""

    parsed = parse_mcp_list_output(mcp_list_output)
    return apply_permission_rules(parsed, allow_rules)


def load_permission_allow_rules(
    settings_path: Path,
) -> list[str] | None:
    """Read only sanitized Claude permission allow rules."""

    if not settings_path.is_file():
        return None

    try:
        data = json.loads(
            settings_path.read_text(encoding="utf-8")
        )
    except (OSError, json.JSONDecodeError):
        return None

    permissions = data.get("permissions")

    if not isinstance(permissions, dict):
        return None

    allow = permissions.get("allow")

    if not isinstance(allow, list):
        return None

    return [
        rule
        for rule in allow
        if isinstance(rule, str)
    ]


def probe_environment_capabilities(
    *,
    executable: str,
    working_directory: Path,
    settings_path: Path | None = None,
    timeout_seconds: float = 12.0,
) -> EnvironmentCapabilitySnapshot:
    """Run ``<executable> mcp list`` and build the sanitized snapshot.

    Failures (timeout, OS error, non-zero exit) are represented in the
    returned snapshot; they never raise.
    """

    resolved_settings_path = (
        settings_path
        if settings_path is not None
        else Path.home() / ".claude" / "settings.json"
    )
    allow_rules = load_permission_allow_rules(
        resolved_settings_path
    )

    try:
        completed = subprocess.run(
            [
                executable,
                "mcp",
                "list",
            ],
            cwd=working_directory,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return EnvironmentCapabilitySnapshot(
            probe_status="timeout",
        )
    except OSError:
        return EnvironmentCapabilitySnapshot(
            probe_status="failed",
        )

    if completed.returncode != 0:
        return EnvironmentCapabilitySnapshot(
            probe_status="failed",
        )

    return build_environment_capability_snapshot(
        completed.stdout,
        allow_rules,
    )
