"""Centralized safe serialization for durable LangGraph checkpoints.

Checkpoints only persist LangGraph workflow continuation; the authoritative
durable task state remains ``autonomous-state.json`` (Controller authority).

LangGraph's ``JsonPlusSerializer`` defaults to a permissive mode that
deserializes *any* constructor envelope found in a checkpoint payload and only
emits a "Deserializing unregistered type" warning — a path the library has
announced will become a hard error. This module instead builds every
production checkpoint saver with an explicit, exact-symbol allowlist so that:

- registered orchestrator types revive through their validating constructors;
- unknown/custom types are blocked fail-closed (no dynamic class lookup that
  would reconstruct arbitrary Python objects);
- restart keeps working even after LangGraph upgrades the warning to an error.

The allowlist is intentionally minimal: only types that genuinely appear as
standalone serializer envelopes belong here. Pydantic models nested inside an
allowed model (for example ``BudgetUsage`` inside ``AutonomousState``) are
persisted as plain ``model_dump()`` dictionaries and are rebuilt by the outer
model's validation — they must NOT be registered.
"""

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite import SqliteSaver

# Exact ``(module, qualified_name)`` symbols allowed to revive from
# checkpoint payloads. Deliberately centralized, explicit, and deterministic:
#
# - no wildcards or module-prefix entries (the library refuses prefixes);
# - no automatic ``long_agent_orchestrator.*`` import;
# - any type absent here fails closed at deserialization.
#
# ``AutonomousState`` is currently the only orchestrator type serialized as a
# standalone envelope (EXT_PYDANTIC_V2) into checkpoint channel values. Nested
# models (``BudgetUsage``, ``EnvironmentCapabilitySnapshot``,
# ``McpServerCapability``) round-trip as plain dictionaries inside it and are
# revalidated by its Pydantic constructor — registering them would widen the
# deserialization surface without any payload needing them.
CHECKPOINT_SERIALIZER_ALLOWLIST: tuple[tuple[str, str], ...] = (
    ("long_agent_orchestrator.autonomous_state", "AutonomousState"),
)


def make_checkpoint_serializer() -> JsonPlusSerializer:
    """Create the one safe serializer configuration for all checkpoint savers.

    Both the msgpack and legacy JSON constructor paths are pinned to the same
    explicit allowlist. ``pickle_fallback`` stays disabled (the default), so
    checkpoint payloads can never trigger pickle deserialization.
    """

    return JsonPlusSerializer(
        allowed_msgpack_modules=CHECKPOINT_SERIALIZER_ALLOWLIST,
        allowed_json_modules=CHECKPOINT_SERIALIZER_ALLOWLIST,
    )


@contextmanager
def open_checkpoint_saver(
    database_path: Path | str,
) -> Iterator[SqliteSaver]:
    """Open a checkpoint saver with the centralized safe serializer.

    Every production and test construction site must go through this factory
    so no call path silently falls back to the permissive default serializer.
    """

    with closing(
        sqlite3.connect(
            str(database_path),
            # https://ricardoanderegg.com/posts/python-sqlite-thread-safety/
            check_same_thread=False,
        )
    ) as connection:
        yield SqliteSaver(
            connection,
            serde=make_checkpoint_serializer(),
        )
