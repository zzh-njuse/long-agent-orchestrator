"""Shared backend contract suite (Stage A4).

One assertion set, executed against every backend: the real
``ClaudeBackend`` on fake-claude scripts and the offline
``ScriptedBackend`` on deterministic scripts. Passing this suite
validates the port **contract** (ADR-0001); it is not a cross-Harness
compatibility claim.
"""
