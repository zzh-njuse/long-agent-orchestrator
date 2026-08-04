"""Deterministic digest helpers for exact Phase B candidate payloads."""

from __future__ import annotations

import hashlib
import json

from long_agent_orchestrator.phase_b_protocol import (
    CandidatePhaseBTurn,
)


def canonical_phase_b_payload_digest(
    payload: object,
) -> str:
    """Return the canonical SHA-256 digest of one JSON-compatible payload."""

    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(
            ",",
            ":",
        ),
    ).encode(
        "utf-8"
    )

    return hashlib.sha256(
        encoded
    ).hexdigest()


def candidate_phase_b_turn_digest(
    turn: CandidatePhaseBTurn,
) -> str:
    """Return the deterministic digest of one exact candidate Phase B turn."""

    return (
        canonical_phase_b_payload_digest(
            turn.model_dump(
                mode="json"
            )
        )
    )
