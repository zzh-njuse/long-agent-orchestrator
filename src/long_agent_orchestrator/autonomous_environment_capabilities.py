"""Current external-tool capabilities exposed to autonomous Claude sessions."""

import re
from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, Field

McpStatus = Literal[
    "connected",
    "pending",
    "needs_auth",
    "failed",
    "disabled",
    "unknown",
]
McpPermissionStatus = Literal[
    "allowed",
    "not_allowed",
    "unknown",
]
CapabilityProbeStatus = Literal[
    "success",
    "failed",
    "timeout",
    "unknown",
]


class McpServerCapability(BaseModel):
    """Sanitized capability information for one MCP server."""

    status: McpStatus
    noninteractive_permission: McpPermissionStatus = "unknown"


class EnvironmentCapabilitySnapshot(BaseModel):
    """Sanitized capability snapshot taken before a Claude invocation."""

    probe_status: CapabilityProbeStatus
    mcp_servers: dict[str, McpServerCapability] = Field(
        default_factory=dict,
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
) -> McpPermissionStatus:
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


def _capability_description(
    capability: McpServerCapability | None,
) -> str:
    if capability is None:
        return "not_observed"

    return (
        f"{capability.status}, permission="
        f"{capability.noninteractive_permission}"
    )


def render_environment_capabilities_prompt(
    current: EnvironmentCapabilitySnapshot,
    previous: EnvironmentCapabilitySnapshot | None = None,
) -> str:
    """Render concise authoritative capability context for Claude."""

    lines = [
        "## Current environment capabilities",
        "",
        "This information was probed immediately before this invocation.",
        "",
        f"- MCP probe status: {current.probe_status}",
    ]

    if current.mcp_servers:
        for server_name in sorted(current.mcp_servers):
            capability = current.mcp_servers[server_name]
            lines.extend(
                [
                    f"- MCP {server_name}: {capability.status}",
                    (
                        "  Non-interactive permission: "
                        f"{capability.noninteractive_permission}"
                    ),
                ]
            )
    else:
        lines.append("- No MCP servers were reported by the probe.")

    changes: list[str] = []

    if previous is not None:
        server_names = sorted(
            set(previous.mcp_servers) | set(current.mcp_servers)
        )

        for server_name in server_names:
            old_capability = previous.mcp_servers.get(server_name)
            new_capability = current.mcp_servers.get(server_name)

            if old_capability == new_capability:
                continue

            changes.append(
                f"- {server_name}: "
                f"{_capability_description(old_capability)} -> "
                f"{_capability_description(new_capability)}"
            )

        if previous.probe_status != current.probe_status:
            changes.insert(
                0,
                (
                    "- MCP probe: "
                    f"{previous.probe_status} -> "
                    f"{current.probe_status}"
                ),
            )

    if changes:
        lines.extend(
            [
                "",
                "Capability change since previous invocation:",
                *changes,
            ]
        )

    lines.extend(
        [
            "",
            "Treat this block as current environment truth.",
            (
                "If earlier plans, handoffs, decisions, research notes, or "
                "session output say external research was blocked, "
                "re-evaluate that conclusion when the relevant MCP "
                "capability is now connected and permitted."
            ),
            (
                "A failure in an earlier session is not proof of current "
                "unavailability."
            ),
            (
                "An unknown, failed, or timed-out MCP probe is not proof "
                "that an external website or source is unavailable."
            ),
        ]
    )

    return "\n".join(lines)
