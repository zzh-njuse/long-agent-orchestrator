from long_agent_orchestrator.autonomous_environment_capabilities import (
    EnvironmentCapabilitySnapshot,
    McpServerCapability,
    render_environment_capabilities_prompt,
)
from long_agent_orchestrator.backends.claude.probe import (
    apply_permission_rules,
    build_environment_capability_snapshot,
    parse_mcp_list_output,
    permission_status_for_server,
)


def test_parse_connected_mcp_server() -> None:
    snapshot = parse_mcp_list_output(
        "tavily: https://mcp.tavily.com/mcp/ (HTTP) - ✔ Connected\n"
    )

    assert snapshot.probe_status == "success"
    assert snapshot.mcp_servers["tavily"].status == "connected"


def test_parse_needs_auth_pending_failed_and_disabled() -> None:
    snapshot = parse_mcp_list_output(
        "\n".join(
            [
                (
                    "tavily: https://example.test/mcp/ "
                    "(HTTP) - ! Needs authentication"
                ),
                (
                    "docs: https://example.test/mcp/ "
                    "(HTTP) - Pending"
                ),
                (
                    "search: https://example.test/mcp/ "
                    "(HTTP) - Failed to connect"
                ),
                (
                    "legacy: https://example.test/mcp/ "
                    "(HTTP) - Disabled"
                ),
            ]
        )
    )

    assert snapshot.mcp_servers["tavily"].status == "needs_auth"
    assert snapshot.mcp_servers["docs"].status == "pending"
    assert snapshot.mcp_servers["search"].status == "failed"
    assert snapshot.mcp_servers["legacy"].status == "disabled"


def test_permission_rule_detects_server_wildcard_and_specific_tool() -> None:
    assert (
        permission_status_for_server(
            "tavily",
            ["mcp__tavily"],
        )
        == "allowed"
    )
    assert (
        permission_status_for_server(
            "tavily",
            ["mcp__tavily__*"],
        )
        == "allowed"
    )
    assert (
        permission_status_for_server(
            "tavily",
            ["mcp__tavily__tavily_search"],
        )
        == "allowed"
    )
    assert (
        permission_status_for_server(
            "tavily",
            ["mcp__other__*"],
        )
        == "not_allowed"
    )
    assert permission_status_for_server("tavily", None) == "unknown"


def test_apply_permission_rules_updates_all_servers() -> None:
    parsed = parse_mcp_list_output(
        "\n".join(
            [
                (
                    "tavily: https://example.test/mcp/ "
                    "(HTTP) - Connected"
                ),
                (
                    "docs: https://example.test/mcp/ "
                    "(HTTP) - Connected"
                ),
            ]
        )
    )

    snapshot = apply_permission_rules(
        parsed,
        ["mcp__tavily__*"],
    )

    assert (
        snapshot.mcp_servers["tavily"].noninteractive_permission
        == "allowed"
    )
    assert (
        snapshot.mcp_servers["docs"].noninteractive_permission
        == "not_allowed"
    )


def test_snapshot_and_prompt_do_not_retain_secrets() -> None:
    secret = "super-secret-token"

    snapshot = build_environment_capability_snapshot(
        (
            "tavily: "
            f"https://example.test/mcp/?token={secret} "
            "(HTTP) - Connected"
        ),
        ["mcp__tavily__*"],
    )
    prompt = render_environment_capabilities_prompt(snapshot)
    serialized = snapshot.model_dump_json()

    assert secret not in serialized
    assert secret not in prompt
    assert "example.test" not in serialized
    assert "example.test" not in prompt


def test_first_snapshot_is_always_rendered() -> None:
    snapshot = EnvironmentCapabilitySnapshot(
        probe_status="success",
        mcp_servers={
            "tavily": McpServerCapability(
                status="connected",
                noninteractive_permission="allowed",
            )
        },
    )

    prompt = render_environment_capabilities_prompt(snapshot)

    assert "## Current environment capabilities" in prompt
    assert "- MCP tavily: connected" in prompt
    assert "Non-interactive permission: allowed" in prompt
    assert "Capability change since previous invocation:" not in prompt


def test_changed_snapshot_reports_change() -> None:
    previous = EnvironmentCapabilitySnapshot(
        probe_status="success",
        mcp_servers={
            "tavily": McpServerCapability(
                status="needs_auth",
                noninteractive_permission="not_allowed",
            )
        },
    )
    current = EnvironmentCapabilitySnapshot(
        probe_status="success",
        mcp_servers={
            "tavily": McpServerCapability(
                status="connected",
                noninteractive_permission="allowed",
            )
        },
    )

    prompt = render_environment_capabilities_prompt(
        current,
        previous,
    )

    assert "Capability change since previous invocation:" in prompt
    assert "needs_auth" in prompt
    assert "connected" in prompt


def test_unchanged_snapshot_does_not_report_change() -> None:
    snapshot = EnvironmentCapabilitySnapshot(
        probe_status="success",
        mcp_servers={
            "tavily": McpServerCapability(
                status="connected",
                noninteractive_permission="allowed",
            )
        },
    )

    prompt = render_environment_capabilities_prompt(
        snapshot,
        snapshot.model_copy(deep=True),
    )

    assert "Capability change since previous invocation:" not in prompt


def test_failed_probe_is_not_external_source_failure() -> None:
    snapshot = EnvironmentCapabilitySnapshot(
        probe_status="timeout",
    )

    prompt = render_environment_capabilities_prompt(snapshot)

    assert "- MCP probe status: timeout" in prompt
    assert (
        "is not proof that an external website or source is unavailable"
        in prompt
    )
