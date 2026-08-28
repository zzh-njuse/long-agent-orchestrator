"""Stable producer-ID declarations for terminal macro-state writes.

F5 of the recovery reachability post-review correction: every
production write of the ``blocked`` macro state declares a stable
producer ID through this centralized helper as the statement
immediately preceding the write cluster. The conformance test
discovers the declarations by AST — per write site, never per
module — and compares the discovered IDs exactly against
``TERMINAL_PRODUCER_INVENTORY``.
"""

from __future__ import annotations


def declare_terminal_producer(producer_id: str) -> None:
    """Declare the producer ID owning the following terminal write.

    A deliberate runtime no-op: the declaration exists for the AST
    conformance scan and for greppable provenance at each write
    site. It never mutates state and never appears in any persisted
    artifact by itself.
    """

    return None


__all__ = ["declare_terminal_producer"]
