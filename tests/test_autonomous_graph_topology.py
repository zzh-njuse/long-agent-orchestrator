"""A2: authoritative autonomous-graph topology, pinned via mermaid.

The diagram is rendered from the compiled production graph itself
(``autonomous_graph_mermaid``), so the documentation and the executed
graph cannot drift apart: the pin test fails on any topology change,
and the archive-sync test fails when the embedded diagram in
``docs/langgraph-capability-assessment.md`` stops matching.
"""

from __future__ import annotations

from pathlib import Path

from long_agent_orchestrator.autonomous_graph import (
    autonomous_graph_mermaid,
)

EXPECTED_AUTONOMOUS_GRAPH_MERMAID = """\
---
config:
  flowchart:
    curve: linear
---
graph TD;
\t__start__([<p>__start__</p>]):::first
\tdecide_next_action(decide_next_action)
\tstop(stop)
\thandle_waiting_input(handle_waiting_input)
\trun_completion_audit(run_completion_audit)
\tpause_max_stages(pause_max_stages)
\trun_development_stage(run_development_stage)
\trun_recovery(run_recovery)
\tstop_unhandled(stop_unhandled)
\t__end__([<p>__end__</p>]):::last
\t__start__ --> decide_next_action;
\tdecide_next_action -.-> handle_waiting_input;
\tdecide_next_action -.-> pause_max_stages;
\tdecide_next_action -.-> run_completion_audit;
\tdecide_next_action -.-> run_development_stage;
\tdecide_next_action -.-> run_recovery;
\tdecide_next_action -.-> stop;
\tdecide_next_action -.-> stop_unhandled;
\thandle_waiting_input --> __end__;
\tpause_max_stages --> __end__;
\trun_completion_audit --> __end__;
\trun_development_stage --> __end__;
\trun_recovery --> __end__;
\tstop --> __end__;
\tstop_unhandled --> __end__;
\tclassDef default fill:#f2f0ff,line-height:1.2
\tclassDef first fill-opacity:0
\tclassDef last fill:#bfb6fc
"""

ACTION_NODES = frozenset(
    {
        "stop",
        "handle_waiting_input",
        "run_completion_audit",
        "pause_max_stages",
        "run_development_stage",
        "run_recovery",
        "stop_unhandled",
    }
)

ARCHIVE_TOPOLOGY_BEGIN = "<!-- A2-TOPOLOGY-PIN:BEGIN -->"
ARCHIVE_TOPOLOGY_END = "<!-- A2-TOPOLOGY-PIN:END -->"


def _edge_pairs(
    mermaid: str,
) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []

    for raw_line in mermaid.splitlines():
        line = raw_line.strip().rstrip(";")

        for separator in (" -.-> ", " --> "):
            if separator in line:
                source, target = line.split(separator, 1)
                pairs.append(
                    (source.strip(), target.strip())
                )
                break

    return pairs


def test_autonomous_graph_topology_is_pinned() -> None:
    """Any topology change must update the pin deliberately."""

    rendered = autonomous_graph_mermaid()

    assert rendered.rstrip("\n") == (
        EXPECTED_AUTONOMOUS_GRAPH_MERMAID.rstrip("\n")
    )


def test_topology_is_a_thin_star_without_back_edges() -> None:
    """Structural invariant behind the pin: one decision node, seven
    terminal action nodes, and no back-edges — the continuation loop
    lives outside the graph by frozen ruling."""

    pairs = _edge_pairs(autonomous_graph_mermaid())

    assert pairs, "the rendered topology has no edges"

    for source, target in pairs:
        # The only edge into the decision node comes from START.
        if target == "decide_next_action":
            assert source == "__start__"

        # Nothing ever points back at START.
        assert target != "__start__"

        # Every action node terminates: it only edges to END.
        if source in ACTION_NODES:
            assert target == "__end__"

    # The decision node routes to exactly the seven action nodes.
    routed = {
        target
        for source, target in pairs
        if source == "decide_next_action"
    }
    assert routed == ACTION_NODES


def _archive_topology_block() -> str:
    archive = (
        Path(__file__).resolve().parents[1]
        / "docs"
        / "langgraph-capability-assessment.md"
    )

    text = archive.read_text(encoding="utf-8")

    begin = (
        text.index(ARCHIVE_TOPOLOGY_BEGIN)
        + len(ARCHIVE_TOPOLOGY_BEGIN)
    )
    end = text.index(ARCHIVE_TOPOLOGY_END)
    block = text[begin:end]

    fence_open = "```mermaid\n"
    start = block.index(fence_open) + len(fence_open)
    stop = block.index("\n```", start)

    return block[start:stop]


def test_archive_topology_diagram_matches_compiled_graph() -> None:
    """The diagram embedded in the permanent archive is the rendered
    graph, not a hand-maintained copy."""

    assert _archive_topology_block() == (
        autonomous_graph_mermaid().rstrip("\n")
    )
