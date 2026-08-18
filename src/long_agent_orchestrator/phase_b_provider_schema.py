"""Provider-facing JSON Schema construction for the Phase B candidate turn.

Phase B keeps its established ownership split:

    MODEL OWNS SEMANTICS
        observations / check results / execution requests, plus
        selection of existing Controller-provided CHK/EVID/EXEC
        identities — except that the concrete Evidence identities of
        an execution-bound Check Result are Controller-accounted
        (``phase_b_execution_evidence``); the model's semantic
        ``evidence_ids`` selection applies only to static-only
        Results.

    CONTROLLER OWNS PROTOCOL REPRESENTATION AND RUNTIME AUTHORITY
        CHK/EVID/EXEC/PBTXN identity minting, preflight, transaction
        compilation, commit, and the authoritative batch limits.

    VALIDATOR CHECKS THE CANONICAL RESULT
        strict local parsing plus ``phase_b_ingestion`` preflight.

This module owns only the provider representation layer: it derives the
schema sent to StructuredOutput providers from the strict Pydantic
protocol and hardens it for cross-provider portability.

PROVIDER-ENFORCED VS RUNTIME-ENFORCED
-------------------------------------

Two explicit rule families exist, and they are deliberately kept apart:

Provider-enforced (this module, best-effort portability):
    ``pattern`` / ``maxItems`` / ``uniqueItems`` constraints that stop
    structurally invalid output before a provider round-trip is wasted.
    They mirror — never replace — runtime rules.  Every batch limit
    injected here is the same constant ``phase_b_ingestion`` enforces
    authoritatively after parsing.

Runtime/Controller-enforced (unchanged elsewhere):
    strict Pydantic field validators in ``phase_b_protocol`` and the
    full ``phase_b_ingestion`` preflight (identity existence, batch
    limits, evidence provenance, same-turn rules).  A provider that
    ignores a keyword cannot weaken these.

MECHANICAL ECHO REMOVAL
-----------------------

``schema_version`` is a Controller-known constant, so the provider-facing
schema omits it entirely: the model never echoes it, and the strict
Pydantic default refills the value locally.  The internal persisted
protocol and every digest are unchanged.

PINNED SHAPE ASSUMPTIONS
------------------------

The hardener relies on the exact JSON Schema layout today's Pydantic
emits for the Phase B models.  If a future Pydantic release changes that
layout, the traversal below raises ``RuntimeError`` instead of silently
skipping a constraint, and the post-hardening verification pass re-checks
that every rule actually landed in the returned schema.  Deterministic
schema-pinning tests fail loudly on any drift.
"""

from __future__ import annotations

from typing import cast

from long_agent_orchestrator.phase_b_protocol import (
    PHASE_B_MAX_ADD_CHECK_PROPOSALS,
    PHASE_B_MAX_CHECK_RESULT_PROPOSALS,
    PHASE_B_MAX_EXECUTION_REQUESTS,
    PHASE_B_MAX_OBSERVATIONS,
    CandidatePhaseBTurn,
)

# Nonblank means "contains at least one non-whitespace character".  The
# trimmed variant additionally rejects leading/trailing whitespace
# because the runtime validator normalizes artifacts through strip().
_PROVIDER_NONBLANK_PATTERN = r"\S"
_PROVIDER_TRIMMED_NONBLANK_PATTERN = (
    r"^\S(?:[\s\S]*\S)?$"
)
_PROVIDER_CHECK_ID_PATTERN = (
    r"^CHK-[0-9]{6}$"
)
_PROVIDER_EXECUTION_ID_PATTERN = (
    r"^EXEC-[0-9]{6}$"
)
_PROVIDER_EVIDENCE_ID_PATTERN = (
    r"^EVID-[0-9]{6}$"
)

# Root-level fields whose value is a Controller-owned constant.  They are
# stripped from the provider-facing schema so the model never echoes
# them; the strict Pydantic defaults refill them after parsing.
_CONTROLLER_OWNED_ROOT_ECHOES = (
    "schema_version",
)

# Provider-enforced per-turn batch limits.  Mirrors of the authoritative
# runtime limits enforced again by phase_b_ingestion preflight.
_PROVIDER_BATCH_LIMITS: tuple[
    tuple[str, int],
    ...
] = (
    (
        "add_check_proposals",
        PHASE_B_MAX_ADD_CHECK_PROPOSALS,
    ),
    (
        "observations",
        PHASE_B_MAX_OBSERVATIONS,
    ),
    (
        "execution_requests",
        PHASE_B_MAX_EXECUTION_REQUESTS,
    ),
    (
        "check_result_proposals",
        PHASE_B_MAX_CHECK_RESULT_PROPOSALS,
    ),
)

# Provider-enforced string patterns on plain or optional string fields.
_PROVIDER_STRING_PATTERNS: tuple[
    tuple[str, str, str],
    ...
] = (
    (
        "CandidateTaskAuditorObservation",
        "check_id",
        _PROVIDER_CHECK_ID_PATTERN,
    ),
    (
        "CandidateTaskAuditorObservation",
        "source_execution_id",
        _PROVIDER_EXECUTION_ID_PATTERN,
    ),
    (
        "CandidateTaskAuditorObservation",
        "summary",
        _PROVIDER_NONBLANK_PATTERN,
    ),
    (
        "CandidateControlledExecutionRequest",
        "check_id",
        _PROVIDER_CHECK_ID_PATTERN,
    ),
    (
        "CandidateControlledExecutionRequest",
        "request",
        _PROVIDER_NONBLANK_PATTERN,
    ),
    (
        "CandidateCheckResultProposal",
        "check_id",
        _PROVIDER_CHECK_ID_PATTERN,
    ),
    (
        "CandidateCheckResultProposal",
        "disposition_reason",
        _PROVIDER_NONBLANK_PATTERN,
    ),
    (
        "CandidateCheckResultProposal",
        "execution_id",
        _PROVIDER_EXECUTION_ID_PATTERN,
    ),
    (
        "CandidateCheckSpec",
        "intent",
        _PROVIDER_NONBLANK_PATTERN,
    ),
)

# Provider-enforced array rules: optional item pattern plus uniqueness.
_PROVIDER_ARRAY_RULES: tuple[
    tuple[
        str,
        str,
        str | None,
        bool,
    ],
    ...
] = (
    (
        "CandidateTaskAuditorObservation",
        "artifacts",
        _PROVIDER_TRIMMED_NONBLANK_PATTERN,
        True,
    ),
    (
        "CandidateControlledExecutionRequest",
        "argv",
        _PROVIDER_NONBLANK_PATTERN,
        False,
    ),
    (
        "CandidateCheckResultProposal",
        "related_check_ids",
        _PROVIDER_CHECK_ID_PATTERN,
        True,
    ),
    (
        "CandidateCheckResultProposal",
        "evidence_ids",
        _PROVIDER_EVIDENCE_ID_PATTERN,
        True,
    ),
    (
        "CandidateCheckSpec",
        "covers",
        None,
        True,
    ),
    (
        "CandidateCheckSpec",
        "applies_preconditions",
        None,
        True,
    ),
    (
        "CandidateCheckSpec",
        "verification_constraints",
        None,
        True,
    ),
)


def _provider_schema_mapping(
    value: object,
    *,
    context: str,
) -> dict[str, object]:
    if not isinstance(value, dict):
        raise RuntimeError(
            "unexpected Phase B provider schema "
            f"shape at {context}"
        )

    return cast(
        dict[str, object],
        value,
    )


def _provider_definition(
    schema: dict[str, object],
    model_name: str,
) -> dict[str, object]:
    definitions = _provider_schema_mapping(
        schema.get("$defs"),
        context="$defs",
    )

    return _provider_schema_mapping(
        definitions.get(model_name),
        context=f"$defs.{model_name}",
    )


def _provider_property(
    model_schema: dict[str, object],
    field_name: str,
    *,
    context: str,
) -> dict[str, object]:
    properties = _provider_schema_mapping(
        model_schema.get("properties"),
        context=f"{context}.properties",
    )

    return _provider_schema_mapping(
        properties.get(field_name),
        context=(
            f"{context}.properties."
            f"{field_name}"
        ),
    )


def _provider_string_branch(
    field_schema: dict[str, object],
    *,
    context: str,
) -> dict[str, object]:
    if field_schema.get("type") == "string":
        return field_schema

    for keyword in (
        "anyOf",
        "oneOf",
    ):
        branches = field_schema.get(
            keyword
        )

        if not isinstance(
            branches,
            list,
        ):
            continue

        for _index, branch in enumerate(
            branches
        ):
            if (
                isinstance(branch, dict)
                and branch.get("type")
                == "string"
            ):
                return cast(
                    dict[str, object],
                    branch,
                )

    raise RuntimeError(
        "unexpected Phase B provider "
        f"string schema at {context}"
    )


def _strip_controller_owned_root_echoes(
    schema: dict[str, object],
) -> None:
    """Remove Controller-known constant fields from the provider schema.

    Fails loudly if the emitted layout ever changes: a missing property
    or a field that became required must abort construction rather than
    produce a provider schema that references or demands a value the
    model is not supposed to author.
    """

    root_context = "CandidatePhaseBTurn"

    properties = _provider_schema_mapping(
        schema.get("properties"),
        context=(
            f"{root_context}.properties"
        ),
    )

    required = schema.get(
        "required",
    )

    if not isinstance(
        required,
        list,
    ):
        required = []

    for field_name in (
        _CONTROLLER_OWNED_ROOT_ECHOES
    ):
        if (
            field_name
            in required
        ):
            raise RuntimeError(
                "unexpected Phase B provider "
                f"schema shape at {root_context}."
                f"required: {field_name} must "
                "stay optional so the "
                "provider schema can omit it"
            )

        if (
            field_name
            not in properties
        ):
            raise RuntimeError(
                "unexpected Phase B provider "
                f"schema shape at {root_context}."
                f"properties: {field_name} "
                "is expected to exist before "
                "being stripped"
            )

        del properties[
            field_name
        ]


def _harden_provider_string(
    schema: dict[str, object],
    *,
    model_name: str,
    field_name: str,
    pattern: str,
) -> None:
    model_schema = _provider_definition(
        schema,
        model_name,
    )
    field_schema = _provider_property(
        model_schema,
        field_name,
        context=(
            f"$defs.{model_name}"
        ),
    )
    string_schema = (
        _provider_string_branch(
            field_schema,
            context=(
                f"$defs.{model_name}."
                f"{field_name}"
            ),
        )
    )
    string_schema["pattern"] = pattern


def _harden_provider_array(
    schema: dict[str, object],
    *,
    model_name: str,
    field_name: str,
    item_pattern: str | None = None,
    unique: bool = False,
) -> None:
    model_schema = _provider_definition(
        schema,
        model_name,
    )
    field_schema = _provider_property(
        model_schema,
        field_name,
        context=(
            f"$defs.{model_name}"
        ),
    )

    if field_schema.get("type") != "array":
        raise RuntimeError(
            "unexpected Phase B provider "
            "array schema at "
            f"$defs.{model_name}.{field_name}"
        )

    if unique:
        field_schema[
            "uniqueItems"
        ] = True

    if item_pattern is None:
        return

    item_schema = _provider_schema_mapping(
        field_schema.get("items"),
        context=(
            f"$defs.{model_name}."
            f"{field_name}.items"
        ),
    )

    if item_schema.get("type") != "string":
        raise RuntimeError(
            "unexpected Phase B provider "
            "array item schema at "
            f"$defs.{model_name}."
            f"{field_name}.items"
        )

    item_schema[
        "pattern"
    ] = item_pattern


def _verify_provider_hardening(
    schema: dict[str, object],
) -> None:
    """Fail loudly unless every intended rule landed in the schema.

    The hardening pass mutates nodes it locates through raising
    traversal helpers, but a silent no-op is still possible if a future
    Pydantic layout emits a different but also-valid-looking node (for
    example an inline $ref).  Re-reading the finished schema through the
    same traversal and asserting each keyword closes that gap: either
    the constraint is present at the expected place, or schema
    construction aborts deterministically.
    """

    root_properties = _provider_schema_mapping(
        schema.get("properties"),
        context=(
            "CandidatePhaseBTurn.properties"
        ),
    )

    for field_name in (
        _CONTROLLER_OWNED_ROOT_ECHOES
    ):
        if (
            field_name
            in root_properties
        ):
            raise RuntimeError(
                "Phase B provider schema "
                f"still exposes {field_name}"
            )

    for (
        field_name,
        max_items,
    ) in _PROVIDER_BATCH_LIMITS:
        field_schema = _provider_property(
            schema,
            field_name,
            context=(
                "CandidatePhaseBTurn"
            ),
        )

        if (
            field_schema.get(
                "maxItems"
            )
            != max_items
        ):
            raise RuntimeError(
                "Phase B provider schema is "
                f"missing maxItems={max_items} "
                f"at CandidatePhaseBTurn."
                f"{field_name}"
            )

    for (
        model_name,
        field_name,
        pattern,
    ) in _PROVIDER_STRING_PATTERNS:
        model_schema = (
            _provider_definition(
                schema,
                model_name,
            )
        )
        field_schema = (
            _provider_property(
                model_schema,
                field_name,
                context=(
                    f"$defs.{model_name}"
                ),
            )
        )
        string_schema = (
            _provider_string_branch(
                field_schema,
                context=(
                    f"$defs.{model_name}."
                    f"{field_name}"
                ),
            )
        )

        if (
            string_schema.get(
                "pattern"
            )
            != pattern
        ):
            raise RuntimeError(
                "Phase B provider schema is "
                f"missing pattern at "
                f"$defs.{model_name}."
                f"{field_name}"
            )

    for (
        model_name,
        field_name,
        item_pattern,
        unique,
    ) in _PROVIDER_ARRAY_RULES:
        model_schema = (
            _provider_definition(
                schema,
                model_name,
            )
        )
        field_schema = (
            _provider_property(
                model_schema,
                field_name,
                context=(
                    f"$defs.{model_name}"
                ),
            )
        )

        if (
            field_schema.get(
                "type"
            )
            != "array"
        ):
            raise RuntimeError(
                "unexpected Phase B provider "
                "array schema at "
                f"$defs.{model_name}."
                f"{field_name}"
            )

        if unique and (
            field_schema.get(
                "uniqueItems"
            )
            is not True
        ):
            raise RuntimeError(
                "Phase B provider schema is "
                f"missing uniqueItems at "
                f"$defs.{model_name}."
                f"{field_name}"
            )

        if item_pattern is None:
            continue

        item_schema = _provider_schema_mapping(
            field_schema.get(
                "items"
            ),
            context=(
                f"$defs.{model_name}."
                f"{field_name}.items"
            ),
        )

        if (
            item_schema.get(
                "pattern"
            )
            != item_pattern
        ):
            raise RuntimeError(
                "Phase B provider schema is "
                f"missing item pattern at "
                f"$defs.{model_name}."
                f"{field_name}.items"
            )


def candidate_phase_b_turn_provider_json_schema(
) -> dict[
    str,
    object,
]:
    """Return the provider-facing schema for one candidate Phase B turn.

    Aligned with local structural parsing: the strict Pydantic protocol
    minus Controller-owned constant echoes, plus provider-enforced
    structural hardening.  Runtime validation always re-checks every
    constraint authoritatively.
    """

    schema = (
        CandidatePhaseBTurn
        .model_json_schema()
    )

    _strip_controller_owned_root_echoes(
        schema
    )

    for field_name, max_items in (
        _PROVIDER_BATCH_LIMITS
    ):
        field_schema = _provider_property(
            schema,
            field_name,
            context="CandidatePhaseBTurn",
        )

        if field_schema.get("type") != "array":
            raise RuntimeError(
                "unexpected Phase B provider "
                "array schema at "
                f"CandidatePhaseBTurn.{field_name}"
            )

        field_schema["maxItems"] = max_items

    for (
        model_name,
        field_name,
        pattern,
    ) in _PROVIDER_STRING_PATTERNS:
        _harden_provider_string(
            schema,
            model_name=model_name,
            field_name=field_name,
            pattern=pattern,
        )

    for (
        model_name,
        field_name,
        item_pattern,
        unique,
    ) in _PROVIDER_ARRAY_RULES:
        _harden_provider_array(
            schema,
            model_name=model_name,
            field_name=field_name,
            item_pattern=item_pattern,
            unique=unique,
        )

    _verify_provider_hardening(
        schema
    )

    return schema
