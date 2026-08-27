# HarnessBackend A2-A4 post-goal review correction

Correct the committed A2-A4 implementation after Codex review. Work only by
fix-forward commits after `f611886`; do not amend, reset, rebase, squash, or
rewrite the three checkpoint commits. Do not launch subagents or use repository
self-orchestration. Preserve every previously green behavior unless this review
identifies it as contradicting ADR-0001.

The current 2745-test suite, Ruff and Mypy are green, but that is insufficient:
several new tests encode the same incorrect abstraction as the implementation.
All blocking findings below must be fixed rather than documented away.

## Finding 1 — normalized outcomes are not the Controller authority

`backend_invoker.py:492-513` rebuilds `BackendAttemptResult` from
`ExecutionOutcome.raw_payload`, then uses that reconstructed Claude-shaped object
for success, retry, session chaining and budget accounting. This directly
contradicts ADR-0001: `raw_payload` is diagnostic/data provenance and must never
drive control flow. `ScriptedBackend._raw_payload` currently fabricates the same
legacy Claude result shape solely to satisfy this hidden dependency, so passing
the scripted contract does not prove Backend neutrality.

Required correction:

- Controller decisions must consume `ExecutionOutcome.status`,
  `ExecutionOutcome.failure`, `ExecutionOutcome.usage`, and
  `InvocationOutcome.session_ref` directly.
- Retry policy must consume normalized failure facts. BudgetTracker must record
  normalized per-attempt `Usage` exactly once. Retry continuation must use the
  normalized session ref, not a raw `session_id` key.
- A legacy-compatible `BackendAttemptResult` may still be returned to existing
  consumers, but it must be projected from normalized fields. Raw payload may
  supply payload data that the neutral contract does not model yet, such as
  result text or structured output; it may not override status, failure, usage,
  session identity, retry classification, or accounting.
- Remove ScriptedBackend's need to synthesize Claude control fields in
  `raw_payload`.
- Add a contract backend whose `raw_payload` is empty or deliberately contains
  conflicting fake control fields. Through `BackendInvoker`, normalized facts
  must win and the invocation must succeed/retry/account correctly.

## Finding 2 — the replay ledger only detects adjacent duplicates

`apply_invocation_terminal` compares only
`last_terminal_invocation_id/last_terminal_attempt_ordinal`. The local
reproduction `A -> B -> A` returns True three times and ends with
`segment_count=3`, `budget_usage.calls=3`, `terminal_replay_count=0`. Therefore
an older duplicate is applied again after any intervening terminal.

Required correction:

- Persist an additive ledger/set-equivalent of all applied terminal attempt keys
  needed for task-lifetime idempotency; do not use only the last pair.
- Keep legacy fields readable if compatibility requires them, but they cannot be
  the authority for deduplication.
- Preserve the ledger through v1/v2 conversion and old archives with defaults.
- Add tests for `A -> B -> A`, save/load/replay after a real state-file reload,
  a duplicate carrying a forged larger budget snapshot, and distinct attempts
  of one logical invocation each being accounted exactly once.
- Ensure budget-refusal paths after one or more real attempts retain a stable
  logical invocation identity and have explicit, tested replay semantics.

## Finding 3 — opaque session identity is written but never read

`opaque_session_ref` is assigned only in `stage_runner.py` and otherwise merely
serialized/deserialized. Resume selection and numerous clear/reset paths still
use only `claude_session_id`. The new neutral durable identity is decorative,
not an active recovery seam.

Required correction:

- Make `(backend_id, opaque_session_ref, backend_contract_version)` the
  canonical resume identity for the active Backend path.
- For legacy archives with no opaque ref, fall back to the existing
  `claude_session_id` under the documented Claude/v0 default.
- Keep `claude_session_id` as a compatibility mirror, but update and clear both
  identities consistently. Prefer narrow helper functions over scattered dual
  assignments.
- Add tests proving a populated opaque ref is actually selected for resume,
  legacy fallback still works, and every session-rotation/reset path prevents a
  stale opaque ref from being resumed.

## Finding 4 — explicit cancellation is normalized as failure

Both backends and the shared contract currently assert
`ExecutionOutcome.status == "failed"` after explicit `cancel`, even though the
frozen status vocabulary includes `cancelled` and ADR-0001 says the supplied
cancellation reason owns the terminal status.

Required correction:

- An invocation terminated through the port's explicit `cancel` operation must
  return status `cancelled`, while retaining SIGTERM-drained usage/session
  metadata and failure/provenance details as appropriate.
- Timeouts and other monitor-driven failures remain `failed`; do not conflate
  them with explicit cancellation.
- Update the shared contract so both ClaudeBackend and ScriptedBackend prove the
  same `cancelled` semantic.

## Additional integrity checks

- Reject negative backend contract versions at the state/model boundary.
- Make in-flight cancellation tests deterministic with a registration/start
  synchronization point rather than relying on thread scheduling.
- Check active-invocation bookkeeping for unbounded finished-entry retention;
  preserve observable late-cancel reporting without an unbounded memory leak.
- Do not weaken the AST import guard or restore concrete Claude imports to core.
- Do not expand scope into Task Packs, a second real Harness, async conversion,
  or new user-facing Backend selection.

## Completion gate

Run focused tests covering all four findings first. Then run, in order:

1. `uv run pytest -q`
2. `uv run ruff check .`
3. `uv run mypy src`
4. `git diff --check 6bc1055..HEAD`

Update the A1-A4 plan, roadmap and append-only follow-up log with a factual
post-review correction entry and exact gate evidence. Do not claim completion
until a Backend with non-Claude/empty raw payload passes through the Controller,
non-adjacent and persisted replays are rejected, opaque session identity drives
resume with legacy fallback, explicit cancel yields `cancelled`, the full gate
passes, and `git status --short` is clean. Commit one or more small fix-forward
commits and report their hashes plus exact changed files and test evidence.
