"""Claude Code adapter for the neutral ``HarnessBackend`` port.

Stage A2 of ``docs/tasks/harness_backend_a1_a4_implementation_plan.md``:
the historical single-attempt runner stack moved here unchanged
(``process`` / ``logged_claude_runner`` / ``effort``), together with the
Claude-specific failure normalization (``errors``), stream-event
extraction (``events``), and the ``claude mcp list`` environment probe
(``probe``). ``backend.ClaudeBackend`` implements the port; only
``backends.registry`` may import this package.
"""
