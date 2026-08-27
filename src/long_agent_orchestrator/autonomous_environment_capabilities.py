"""Current external-tool capabilities exposed to autonomous Claude sessions.

Stage A2 (coupling C12): the ``claude mcp list`` parsing and the
``mcp__<server>`` permission-rule grammar moved into the Claude adapter
(``backends/claude/probe.py``). This module keeps the sanitized,
persistable snapshot models and the Controller-owned prompt renderer —
prompt composition with capability injection is Controller authority,
and the snapshot shape is part of the frozen v2 state schema.
"""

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
                    f"{previous.probe_status} -> {current.probe_status}"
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
