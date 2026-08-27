# Harness Backend A1–A4 Implementation Plan

Status: **A1–A4 implemented and validated (Track A complete)**
Date: 2026-08-27
Authority: ADR-0001 (`docs/architecture/ADR-0001-harness-backend-boundary.md`);
evidence: `docs/architecture/harness-backend-coupling-inventory.md`
Governing frozen decisions: `docs/tasks/recovery_architecture_master_implementation.md`,
`docs/tasks/architecture_followup_plan.md` (unchanged by this plan)

Status language: A1 is implemented and validated as a neutral contract with no
active-path behavior change. A2 is implemented and validated: the active Claude
path executes through `backends/claude/` behind the neutral port with the
Controller-side invoker owning budget and transient retry, behavior-equivalent
under the existing fake-claude suites (same argv, artifacts, failure kinds,
kill reasons, and state writes). A3 is implemented and validated: additive
backend identity fields with legacy defaults, the deterministic pre-invocation
`BackendCompatibilityError` resume guard (byte-identical state on refusal),
and first-wins idempotent terminal replay keyed on
`(invocation_id, attempt_ordinal)`; pre-A3 archives load unchanged. A4 is
implemented and validated: the deterministic offline `ScriptedBackend`, the
shared Claude/Scripted contract suite on frozen fixtures, and the static AST
import guard with exactly the ADR allowlist; the README carries the truthful
capability row (one real backend plus one scripted offline backend, no
cross-Harness claim). Track B (Task Pack SDK), Track C (Fault Lab), and a
second real Harness remain planned future tracks.

Post-review correction (2026-08-27, `docs/tasks/harness_backend_a2_a4_review_correction.md`,
fix-forward commits after `f611886`): the Controller-side invoker now
consumes the normalized `ExecutionOutcome` fields (status/failure/usage)
and the normalized session ref as the sole authority for success, retry
classification, usage accounting, and resume chaining — `raw_payload`
supplies only data the neutral contract does not model, and
ScriptedBackend no longer synthesizes Claude-shaped control fields; the
replay ledger is a task-lifetime persisted key set rejecting
non-adjacent and post-reload duplicates, with budget refusals carrying
stable logical identity; `(backend_id, opaque_session_ref,
backend_contract_version)` is the canonical resume identity with legacy
`claude_session_id` fallback and synchronized set/clear helpers at every
rotation/reset path; explicit port cancellation returns status
`cancelled` (drain evidence preserved) while monitor/timeout stops stay
`failed`; negative contract versions are rejected at the model boundary,
in-flight cancellation tests use deterministic start synchronization,
and finished-invocation bookkeeping is bounded with observable
late-cancel reporting.

## 0. Cross-stage rules

- **Full quality gate (every stage, before acceptance):**
  `uv run pytest -q` → `uv run ruff check .` → `uv run mypy src` →
  `git diff --check`, run from the repository root inside the WSL login shell
  (follow-up plan §1.1), plus the stage's focused tests first and the
  architecture-sensitive set (recovery, verification, audit, human-boundary,
  budget, legacy-state) named per stage.
- Each stage lands as a sequence of small commits; after each commit the repository
  is runnable and the full suite is green. No flag-day rewrite: the active Claude
  path is only switched to the port behind a single factory seam in A2, step by
  step, with behavioral-equivalence tests at every step.
- Forbidden everywhere: weakening fail-closed recovery, Controller authority,
  verification preflight, human authority, budget rules; renaming user-facing CLI
  flags or artifact/state filenames; modifying `README.md`/`PROTOCOL.md` contract
  language outside a stage's explicit documentation step; touching
  `/home/agent/.local/state/long-agent-orchestrator` or the R2 repository.
- Authoring note: the four commands above are the authoritative gates for every
  stage. Keep new modules parsing cleanly (`ast.parse`) and match the surrounding
  narrow hand-format style — never split identifiers across lines.
- Rollback policy: every stage has a designated rollback commit; work happens on a
  dedicated branch off `refactor/vnext-architecture-compliance-qwen38`.

## 1. Stage A1 — neutral types and the Backend port (no active-path change)

Entry gate: ADR-0001 accepted (this document set); inventory §4 register frozen;
baseline suite green at the branch point.

Intended files/modules:
- New: `src/long_agent_orchestrator/harness_backend.py` — neutral types only:
  `BackendId`, `BackendCapabilities` (request-gated capability checks; the sole
  optional observation is `environment_probe`), `HarnessSessionRef` (opaque:
  backend_id + opaque id only; no kind), `InvocationRequest`, `InvocationOutcome`,
  `ExecutionOutcome` (status `completed | failed | cancelled` only),
  `ExecutionStatus`, `BackendFailure` (neutral `provider` string),
  `BackendCompatibilityError`, `FailureKind` (the 17-value vocabulary **moved
  here** from `claude_runner.py:26-44`; `claude_runner.py` then imports and
  re-exports it), `Usage` (immutable per-attempt measurement — the
  cumulative `BudgetUsage` ledger remains the distinct Controller-owned type in
  `budget.py`), `ArtifactRef`, `CancellationResult`, incremental event types
  (`UsageSnapshot`, `ModelActivity`, `ToolPhase`, `ApiRetry`), `EventObserver`
  callback protocol, `UnsupportedCapability` (pre-invocation exception: no
  launch, no state mutation, no usage, no outcome), and the synchronous
  `HarnessBackend` Protocol (`invoke`/`cancel` only — single-operation model,
  ADR §2.1; `cancel` is mandatory for all backends).
- 2026-08-27 correction (ADR §2.7, attempt-level invoke review):
  `InvocationRequest` additionally carries `attempt_ordinal` (≥ 1 — replay
  partner of the stable `invocation_id`; one invoke = one backend execution
  attempt), `process_monitor_interval_seconds` (default 1.0, must be positive —
  preserves watchdog cadence), an extensible non-empty Controller-owned
  `call_kind` role string (autonomous `development`/`finalizer`/
  `completion_audit` and legacy roles such as `plan_task`/`review_step`; the
  backend transports but never interprets it), and neutral artifact/log context
  (`task_id`, `operation_name` replacing `node_name`, `metadata`).
  `BackendCapabilities` additionally declares supported provider-option names
  (`provider_options`; undeclared names fail pre-invocation, effort additionally
  requires value membership in `effort_levels`) and `tool_controls` (required by
  non-empty `allowed_tools` or any non-None `available_tools`;
  `permission_modes`/`safe_mode` checks remain separate). Construction-time
  validation fails closed on blank `invocation_id`/`prompt`/`call_kind`,
  `attempt_ordinal < 1`, `max_turns < 1`, non-positive `timeout_seconds`, and
  non-positive monitor interval.
- New tests: `tests/test_harness_backend_types.py` (frozen shapes, closed
  vocabularies, extra=forbid where pydantic is used, event-kind enumeration) plus
  a relocation equivalence check asserting `claude_runner.FailureKind` is the
  same object as `harness_backend.FailureKind`.

Allowed behavior changes: none observable. The one permitted production edit is
the mechanical `FailureKind` relocation: the Literal definition moves from
`claude_runner.py` into `harness_backend.py`, and `claude_runner.py` imports and
re-exports it; equivalence is pinned by the existing classification suite
running unmodified.

Forbidden changes: any other edit to `claude_runner.py`; any edit to the
invocation chain, state, or CLI; any consumer migration; async signatures.

Compatibility invariants: `claude_runner.FailureKind` remains importable and
is the same object (`is`-identity, `Literal` membership) — consumers keep
working untouched.

Focused tests: `tests/test_harness_backend_types.py`;
`tests/test_failure_classification.py` as the relocation equivalence oracle
(vocabulary and classification behavior unchanged).

Full gate: as §0. Rollback point: the commit before `harness_backend.py` lands
(types-only revert is trivial).

Completion evidence: commit hash; gate outputs logged in the follow-up plan work
log; production importers of `harness_backend` limited to `claude_runner.py`
(re-export only) plus optional `__init__` exports; no other consumer touched.

## 2. Stage A2 — ClaudeBackend behind the port (behavior preserved)

Entry gate: A1 complete; per-coupling owners from inventory §4 confirmed.

Intended files/modules:
- New package `src/long_agent_orchestrator/backends/__init__.py`,
  `backends/claude/__init__.py`, `backends/claude/backend.py` (`ClaudeBackend`),
  `backends/claude/process.py` (absorbs `claude_runner.py` contents — moved, not
  rewritten), `backends/claude/errors.py` (ModelArts + rate-limit mapping),
  `backends/claude/events.py` (stream taxonomy extraction absorbed from
  `progress_monitor.classify_stream_event` and
  `context_guard.extract_context_usage` producer-side shapes),
  `backends/claude/probe.py` (absorbs `autonomous_environment_capabilities`
  invocation of `claude mcp list` parsing), `backends/claude/effort.py` (moved
  `effort.py`).
- New: `src/long_agent_orchestrator/backends/registry.py` — the **sole backend
  composition root**: the only module permitted to import concrete adapters
  (ADR §2.5). It exposes a neutral factory (resolve by `BackendId`, construct
  `ClaudeBackend` wrapping the existing single-attempt runner stack —
  `ClaudeRunner`/`LoggedClaudeRunner`; never a retry loop, ADR §2.7).
- Adapted (factory seams only): `autonomous_runtime.py` (`create_runner`
  composes the Controller-side invoker over a registry-resolved backend — it
  does not import `backends.claude`); `autonomous_invocation.py`,
  `autonomous_stage_execution.py`, `structured_finalizer.py`,
  `task_runtime.py`/`execution.py` (legacy chain) — switch their typed
  dependencies from runner types to port types, in separate commits per consumer.
- Kept as neutral core modules (policy stays): `progress_monitor.py` (consumes
  normalized events), `context_guard.py` (thresholds/decisions),
  `transient_api_retry.py` (policy over `BackendFailure` — stays core),
  `budget.py`, `run_logger.py` (retyped to `ExecutionOutcome`/artifacts).
- **Controller-side invoker (ADR §2.7, corrected 2026-08-27)**:
  `budgeted_claude_runner.py`'s budget checks and transient-retry loop are
  adapted/refactored into a neutral Controller-side invoker around
  `HarnessBackend` — one `invoke` per backend execution attempt; the
  `invocation_id` stays stable across retries while `attempt_ordinal`
  increments from 1; a budget refusal before launch performs no invoke and
  produces no `Usage`; adapters must not hide retries inside `invoke`.
  `logged_claude_runner.py` (logged single-attempt provider execution) stays
  inside `backends/claude/`.

Allowed behavior changes: observable behavior must be identical — same argv, same
artifacts (`logs/*.json`, `*.events.ndjson`), same failure kinds, same kill
reasons, same state writes. Internal import graph and module locations change.

Forbidden changes: state schema; CLI flags/help semantics; recovery routing;
retry delays; thresholds; prompt text (including capability prompt injection,
which must remain byte-identical).

Compatibility invariants (per inventory coupling): C1–C5, C7–C12, C14 each gains a
behavioral-equivalence test asserting identical outputs on fake-claude scripts.

Focused tests: existing suites are the equivalence oracle —
`test_claude_resume.py`, `test_claude_result.py`,
`test_failure_classification.py`, `test_transient_api_retry.py`,
`test_budgeted_claude_runner.py`, `test_logged_claude_runner.py`,
`test_claude_process_monitor.py`, `test_claude_timeout.py`,
`test_claude_usage.py`, `test_claude_permissions.py`,
`test_context_guard.py`, `test_autonomous_environment_capabilities.py`,
`test_autonomous_invocation.py`, `test_autonomous_stage_execution_capabilities.py`,
`test_autonomous.py`, `test_autonomous_stage_cli.py`, `test_recovery.py`,
`test_task_resume.py`, `test_idle_timeout_session_recovery.py`, plus new
`tests/test_claude_backend_port.py` (port-level contract smoke on the fake
script).

Full gate: §0. Rollback point: the last pre-A2 commit; each consumer switch is
individually revertible (factory returns the legacy object if the port shim is
reverted).

Completion evidence: commit chain; `grep -rE "from long_agent_orchestrator\.(claude_runner|budgeted_claude_runner|logged_claude_runner|effort) import" src` restricted
to `backends/claude/` (+ temporary re-export shims scheduled for A4 removal);
adapter imports (`backends.claude`) present only in `backends/registry.py`;
gate logs in the work log.

## 3. Stage A3 — persistent-state compatibility, resume, versions, idempotent replay

Entry gate: A2 merged with equivalence green.

Intended files/modules:
- `autonomous_state.py` / `autonomous_state_v2.py`: additive fields
  `backend_id: str = "claude"`, `opaque_session_ref`, `backend_contract_version:
  int` inside `InvocationAccountingBlock` (v2) with mirrored v1 in-memory fields;
  round-trip converters extended; frozen-shape tests updated to the new exact
  field sets.
- New `backends/resume_guard.py` (neutral): validates `backend_id` membership and
  contract-version ≤ supported **before** any invocation or state write; wired
  into `autonomous_invocation.run` and the CLI resume paths (`cli.py`
  resume/intervene seams) ahead of `--resume` use. Exact incompatible-backend
  behavior (ADR §2.6): raise the deterministic `BackendCompatibilityError`
  (defined in `harness_backend.py`); the persisted state and the state-file bytes
  remain exactly as they were (byte-identical, zero partial writes; no claim that
  the task transitions or remains paused — the on-disk macro state simply stays
  what it was); no HUMAN_REQUIRED reason is reused and no lifecycle state is
  invented; the CLI prints the error and exits non-zero. Legacy archives missing
  the new fields default to `backend_id="claude"`/contract v0 and proceed
  normally.
- Idempotent replay: invocation identity `(invocation_id, attempt_ordinal)`
  persisted before the call (extending `active_call_sequence`/
  `active_call_kind` semantics; corrected 2026-08-27 from turn ordinal per ADR
  §2.7 — one entry per backend execution attempt).
  Accounting is unchanged — **every Controller-visible backend retry attempt remains
  billable and counted** in `budget.py`/Controller-side-invoker bookkeeping,
  each returned `Usage` recorded exactly once, and a budget refusal before
  launch performs no invoke and produces no `Usage`.
  Only duplicate delivery or replay of the exact same invocation attempt's
  terminal outcome is applied once: the first terminal outcome wins, later
  deliveries are logged as replay evidence, and no second state transition or
  budget entry occurs.

Allowed behavior changes: only additive state fields and the new deterministic
`BackendCompatibilityError` refusal for incompatible backends/contract versions
(unreachable today: only `"claude"` v0 exists). Replay deduplication must be a
no-op for all current flows (single writer, as today).

Forbidden changes: dropping/renaming legacy Claude session fields; v1 archive
loading; v2 block structure changes beyond additive fields; recovery routing;
the human-required reason vocabulary (no reuse of unrelated reasons such as the
`verification_recovery_state_invalid` family — an incompatible backend is a
pre-invocation `BackendCompatibilityError`, not a lifecycle escalation); new
lifecycle states.

Compatibility invariants: pre-A3 v1 and v2 archives load unchanged (defaults
fill the new fields); old checkpoints revive; the schema-pinning tests are
updated only by adding the new keys.

Focused tests: extend the existing v2 shape/round-trip and loader surfaces —
`tests/test_checkpoint_serialization.py` (model_dump round-trip),
`tests/test_autonomous_stage_cli.py` (raw `schema_version` dict pins, incl.
`test_F41_old_state_without_new_fields`), `tests/test_progress_state_recovery.py`,
`tests/test_failure_classification.py`, `tests/test_human_recovery_status.py`,
`tests/test_repair_runtime_routing.py`; new `tests/test_backend_resume_guard.py`
(unknown backend / future contract version → `BackendCompatibilityError`, state
file byte-identical, no invocation started; missing fields → defaults, proceed);
new `tests/test_invocation_idempotent_replay.py` (duplicate terminal delivery
applied once; distinct real attempts each counted in budget).

Full gate: §0. Rollback point: state-field commit; a revert restores the previous
schema without archive damage (fields were additive).

Completion evidence: commit chain; proof that a pre-A3 archive (fixture from the
real corpus) loads and resumes in tests; gate logs.

## 4. Stage A4 — ScriptedBackend, shared contract tests, import guard

Entry gate: A3 complete.

Intended files/modules:
- New `src/long_agent_orchestrator/backends/scripted.py` (`ScriptedBackend`):
  deterministic offline backend replaying scripted event/outcome sequences —
  success, rate-limited, context-limit, stream interruption, cancellation,
  duplicate terminal result, unsupported capability.
- New `tests/backends/contract_common.py` + `tests/test_backend_contract_claude.py`
  + `tests/test_backend_contract_scripted.py`: one assertion set run against both
  backends (`invoke` fresh and `invoke` with a prior ref ordering, event emission
  order and completeness, failure normalization fields incl. provider_code
  provenance, usage accounting, artifact handles, `cancel(invocation_id)`
  idempotency and SIGTERM-drain evidence, replay deduplication with every real
  attempt still counted, `UnsupportedCapability` raised pre-invocation with no
  process launch, state mutation, usage, or outcome).
- New failure fixtures under `tests/fixtures/backends/` (NDJSON scripts derived
  from the existing fake-claude corpus, incl. the
  `run2_api_error_too_many_requests_with_permission_denials.json` precedence
  case).
- Static import guard: new `tests/test_import_boundary.py` (AST walk asserting no
  module imports `claude_runner`, `budgeted_claude_runner`,
  `logged_claude_runner`, `effort`, or `backends.claude.*` except
  `backends/claude/` internals and exactly one composition root,
  `backends/registry.py` — no broad exemption for `cli.py` or
  `autonomous_runtime.py`, per ADR §2.5); optionally ruff `banned-api`
  configuration mirroring the same rule.
- Remove temporary re-export shims from A2 once the guard proves the boundary.
- Documentation step: update this plan's stage statuses and the follow-up plan;
  README gains the "real Backends currently: 1 (+1 scripted offline)" capability
  row (explicitly **not** claiming cross-Harness validation) — this is the only
  A1–A4 touch of user-facing docs and must state `implemented` for the port and
  `validated` only for offline contract conformance.

Allowed behavior changes: none in the Claude path (tests only + guard + docs).

Forbidden changes: any runtime behavior to make ScriptedBackend pass — if the
contract tests fail, the port contract is wrong, not the production code;
weakening the guard allowlist to make it pass.

Compatibility invariants: full suite unchanged; fake-claude-driven tests remain
the equivalence oracle.

Focused tests: the contract suites and guard test above.

Full gate: §0. Rollback point: A4 is additive; revert is trivial.

Completion evidence: both contract suites green in one run; guard green; gate
logs; roadmap §5.5 checklist items 1–7 individually evidenced (item 7 = README
capability row; "cross-Harness validated" remains unclaimed).

## 5. Traceability matrix (inventory §4 couplings → primary stage)

| Coupling | Primary stage | Notes |
|---|---|---|
| C1 CLI launch/process (ClaudeRunner argv) | A2 | moved verbatim into `backends/claude/process.py` |
| C2 ClaudeRunResult + FailureKind taxonomy | A1 (types) + A2 (mapping) | definition moves to `harness_backend.py`; `claude_runner` re-exports in A1 |
| C3 stream-json consumption | A2 | normalized incremental events per ADR §2.2 |
| C4 progress event taxonomy | A1 (event types) + A2 (extraction) | policy stays in `progress_monitor` |
| C5 context usage extraction | A2 | thresholds stay in `context_guard` |
| C6 session identity/`--resume` chain | A2 (ref semantics) + A3 (durable guard) | |
| C7 effort vocabulary | A1 + A2 | capability-declared option |
| C8 structured-output contract | A2 | `BackendCapabilities.structured_output` |
| C9 transient retry policy | A1 + A2 | policy over `BackendFailure`; retry loop moves to the Controller-side invoker (ADR §2.7) |
| C10 budget typed on ClaudeRunResult | A1 | retyped to per-attempt `Usage`, recorded once by the Controller-side invoker (ADR §2.7) |
| C11 run artifacts | A2 | `ArtifactRef` handles |
| C12 environment capability probe | A2 | declared capability; fail-open preserved |
| C13 persisted Claude-named fields | A3 | additive trio; names retained |
| C14 legacy pipeline runner typing | A2 | `TaskRuntimeContext.runner` → Controller-side invoker over the port (ADR §2.7) |
| C15 cancellation/lifecycle | A1 (contract) + A2 (semantics) | SIGTERM-drain preserved |
| C16 CLI flag naming (`--claude-executable` etc.) | **retained-compatibility** | no migration; may gain `--backend` in a future track |
| C17 verification.py `failure_kind` collision | **retained-compatibility** | orchestrator-local vocabulary (follow-up plan N6); documented, untouched |

## 6. Risk register

| Risk | Stage | Mitigation |
|---|---|---|
| Session resume breakage for old archives | A2/A3 | v1+v2 load tests on real-corpus fixtures before/after; additive-only fields; fail-closed guard with no new states |
| Streaming callback semantics drift (kill timing, event order) | A2 | equivalence tests on fake-claude scripts; contract tests pin event order; timeouts suite (`test_claude_timeout.py`, `test_idle_timeout_session_recovery.py`) |
| Context guard misreads usage (wrong fields/accumulation) | A2 | `test_context_guard.py` + `test_claude_usage.py`; normalized `UsageSnapshot` rejects cumulative result usage by construction |
| Cancellation loses terminal evidence | A2/A4 | SIGTERM-drain case in contract tests; monitor-reason precedence pinned |
| Provider error misclassification (ModelArts/rate limit) | A2 | `test_failure_classification.py` fixtures re-run unmodified; provider_code provenance asserted |
| Persisted-state regression across 56 files | A3 | schema-pin tests updated mechanically; no renames; per-commit full gate |
| Test fakes coupling to module paths | A2/A4 | fake-claude scripts target the executable, not modules; keep legacy re-export shims until guard lands |
| CLI compatibility (`--claude-executable`, effort choices) | all | flags untouched; help text changes only where ADR-mandated (none in A1–A3) |
| Import boundary erosion post-A4 | A4 | static guard in the default suite; allowlist changes require explicit plan amendment |
| Scope creep into Task Pack design | all | non-goals in ADR §5; no pack code in A1–A4 |

## 7. Stage exit gates (objective)

- A1: types module + shape/relocation tests green; zero observable behavior
  change (`git diff` shows only new files plus the single mechanical
  `FailureKind` relocation edit in `claude_runner.py`); full gate green.
- A2: all consumers typed on port; runner stack under `backends/claude/`;
  adapter imports confined to `backends/registry.py`; equivalence suites green
  unmodified (allowing import-path updates only); full gate green.
- A3: additive state fields + resume guard + replay dedup tests green; pre-A3
  archive fixtures load and resume; full gate green.
- A4: ScriptedBackend + shared contract tests (both backends, one assertion set)
  + static import guard green; README capability row added with truthful status;
  full gate green.

Each stage's completion is recorded as a follow-up plan work-log row with commit
hashes and gate outputs. No stage may be marked complete during A0; nothing in
this plan is complete at authoring time.
