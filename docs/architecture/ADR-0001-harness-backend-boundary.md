# ADR-0001: HarnessBackend v0 boundary

Status: **accepted (design decision — not implemented)**
Date: 2026-08-27
Evidence base: `docs/architecture/harness-backend-coupling-inventory.md` (Track A0,
HEAD `b64cf3a`)
Governing archives: `docs/architecture/harness-neutral-task-pack-roadmap.md` (design
archive), `docs/tasks/recovery_architecture_master_implementation.md` and
`docs/tasks/architecture_followup_plan.md` (frozen decisions — not overridden here).

## 1. Context

The runtime is Claude-Code-native end to end: one provider boundary
(`subprocess: claude -p ...` in `claude_runner.py`), one runner stack
(`ClaudeRunner` → `LoggedClaudeRunner` → `BudgetedClaudeRunner`), and Controller
modules that consume Claude session ids, the `FailureKind` taxonomy (including
Huawei ModelArts error codes parsed from CLI error text), Claude stream-json event
shapes (progress timeouts, context usage), and Claude CLI capabilities
(`--effort`, `--json-schema` structured output, `--permission-mode`, `--safe-mode`,
`claude mcp list`). Track A (roadmap §5) demotes Claude to a default adapter behind
a `HarnessBackend` port. This ADR freezes the v0 port contract so A1–A4 can proceed
without re-litigating semantics.

Frozen authority constraints that this ADR must preserve (master ledger): Controller
owns accounting, routing, budgets, recovery, and completion; verification preflight
is the single mechanical gate; fail-closed recovery; human authority without
timeout-for-authorization; a logical-stage Development-attempt budget that nothing
but a human-approved PLAN Revision replenishes; global cumulative budgets across
resumes.

## 2. Decision

Introduce a **synchronous** `HarnessBackend` port with normalized types in a new
neutral module (`src/long_agent_orchestrator/harness_backend.py`, new), implemented
for v0 by `backends/claude/` (new package) wrapping the existing single-attempt
runner stack unchanged in behavior. One `invoke` is exactly one backend execution
attempt (§2.7): budget checks, retry policy and scheduling, usage aggregation, and
replay deduplication stay Controller-owned. The port covers exactly: one invocation
operation (fresh or continuing a prior session), cancellation of an active
invocation, session identity, capabilities, incremental events, terminal outcomes,
failures, usage, artifacts, and raw diagnostic provenance. Migration stages A1–A4
are defined in `docs/tasks/harness_backend_a1_a4_implementation_plan.md`.

### 2.1 Operation model (v0, frozen)

Session creation and execution are **one operation**. There is no separate
`start`/`resume`; continuation is `invoke` with a prior ref.

| Operation | Signature shape | Maps to today |
|---|---|---|
| `invoke` | `invoke(request: InvocationRequest) -> InvocationOutcome` | `ClaudeRunner.run(...)` — one backend execution attempt (§2.7) — full argv assembly `claude_runner.py:288-441`; fresh-session conventions in `autonomous_recovery.py:763-765` (finalizer), `autonomous_completion_audit.py:156-160` (audit), `autonomous_development_stage.py:339` — all are invocations with no prior ref |
| `cancel` | `cancel(invocation_id, *, reason) -> CancellationResult`; idempotent; mandatory for every backend; targets an active invocation, never a durable session | `_terminate_process_group` `claude_runner.py:1149-1164`; monitor kill reasons `claude_runner.py:659-730` |

`InvocationRequest` carries: prompt; the stable `invocation_id`;
`attempt_ordinal` (from 1 — each retry of one logical Controller call reuses the
`invocation_id` and increments it, §2.7); `call_kind` (an extensible, non-empty,
Controller-owned role string — autonomous `development`/`finalizer`/
`completion_audit` today and legacy roles such as `plan_task`/`review_step`; a
property of the request, not of session identity; the backend transports it for
attribution/logging and never interprets it); an optional prior
`HarnessSessionRef` for continuation; structured-output schema (optional); turn
budget (max_turns); provider options map (effort etc.); tool/permission policy;
additional directories; timeouts including the process monitor interval
(watchdog cadence); artifact/log context (`task_id`, `operation_name` replacing
`node_name`, `metadata`); and callbacks (process started, monitor, event
observer). `InvocationOutcome` =
`ExecutionOutcome` (§2.2) plus the resulting optional `HarnessSessionRef`, present
when the backend created or continued a session. Rationale:
`budgeted_claude_runner.run` (:149-171) and `autonomous_invocation.run`
(:568-608) already transport exactly this set, and per-kind session attribution
(`autonomous_state.py:190-192`) is driven by the caller's kind — so `call_kind`
rides on the request and `HarnessSessionRef` stays purely opaque identity
(`backend_id` + opaque id). This resolves roadmap §15 decision 2: `resume` is not
a separate operation.

Other Harnesses satisfy this model with a single-process conversational loop; they
are not forced to emulate Claude session files — an opaque ref is sufficient, and
a backend without resumable sessions declares `capabilities.session_resume =
False` and returns no ref (every invoke is fresh).

### 2.2 Normalized contracts (v0, frozen)

- **`BackendCapabilities`** — declared, not negotiated, and **request-gated**: a
  capability check fires only when the request actually uses the corresponding
  feature. A fresh invocation (no prior ref) does **not** require
  `session_resume`; an invocation carrying a prior `HarnessSessionRef` does. A
  structured-output schema in the request requires `structured_output`;
  registered event observers require `stream_events`; a provider option whose
  name is not among the declared `provider_options` names fails pre-invocation,
  and an effort option additionally requires membership in `effort_levels`; a
  tool/permission policy requires `permission_modes`/`safe_mode`, and non-empty
  `allowed_tools` or any non-None `available_tools` requires `tool_controls`
  (permission-mode and safe-mode checks remain separate from it). Motivation:
  CLI flags `cli.py:6408-6414`
  (effort choices), probe `autonomous_runtime.py:171`, structured-output
  reliance (`structured_finalizer.py:917-933`). A request that uses a missing
  capability fails closed **before invocation** with `UnsupportedCapability` —
  never silently emulated (roadmap §5.2). The only **optional observation** is
  `environment_probe`: a backend without it yields an empty snapshot and the
  prompt block is omitted, exactly matching today's fail-open probe-failure
  behavior. Normalized idempotent `cancel` and its `CancellationResult` are
  **mandatory for every backend** — not a capability.
- **Incremental events** (roadmap §15 decision 1 — **not** outcome-only, corrected
  by code evidence): a closed four-kind set derived from what runtime policy
  actually consumes: `UsageSnapshot` (input/cache_read/cache_creation tokens —
  `context_guard.extract_context_usage` :152-187), `ModelActivity`
  (requesting/content deltas — `progress_monitor.classify_stream_event` :115-169),
  `ToolPhase` (started/completed/result + tool_use id — `_extract_tool_use_id`
  :172-202), `ApiRetry` (`system subtype api_retry` :140-141). Extraction moves to
  the adapter in A2; threshold/timeout policy stays in core.
- **`ExecutionOutcome`** — terminal status (`completed | failed | cancelled`;
  there is no `unsupported` status — see below), `BackendFailure | None`, `Usage`
  — the **immutable per-attempt** measurement (tokens, cost, runtime) describing
  exactly the one attempt identified by `invocation_id` + `attempt_ordinal`
  (§2.7), never an aggregated retry series, distinct from `BudgetUsage`, the
  cumulative Controller-owned ledger
  (`budget.py:6-33`) — `num_turns`, artifacts (log path + events path —
  `run_logger.py:18-34`), `raw_payload` (diagnostic only, never control flow).
- **`BackendFailure`** — normalized `kind` (the existing 17-value `FailureKind`
  vocabulary; in A1 the definition moves into `harness_backend.py` and
  `claude_runner.py` imports and re-exports it, pinned by behavior-equivalence
  tests — original definition `claude_runner.py:26-44`), `provider` (a neutral
  string; `ClaudeBackend` sets `"claude"`),
  `provider_code` (e.g. `modelarts.81101`), `retryable: bool | None`, provenance
  (terminal_reason/subtype/stderr excerpt). Context-limit, stream-interruption
  (`invalid_json`, stream-ended-without-result), and provider-error classes remain
  distinct kinds — the frozen rule "never reclassify context-limit as transient"
  is preserved by keeping `context_limit` non-transient in
  `transient_api_retry.py` semantics (:55-81).
- **Unsupported capability** — `UnsupportedCapability` is a **pre-invocation
  exception**, not an outcome: no process is launched, no state is mutated, no
  usage is recorded, and no `ExecutionOutcome` is produced (`ExecutionStatus` has
  no `unsupported` value). The caller fail-closes along its existing error paths
  rather than guessing (master-ledger recovery rule).

### 2.3 Cancellation, idempotency, replay (v0)

Cancellation targets an **active invocation**, never a durable session:
`cancel(invocation_id, *, reason)` resolves the live invocation handle registered
when the process started and is idempotent and observable — cancelling an unknown,
finished, or already-cancelled invocation is a reporting no-op that returns the
last known state. The owner/monitor-supplied reason is recorded as the terminal
cause. SIGTERM-drain behavior (`claude_runner.py:943-954` — final result may flush
during cancellation) is preserved: a cancelled invocation may still carry the
flushed final result's usage/session metadata, with the cancellation reason owning
the terminal status (`claude_runner.py:665-718`).

Accounting and replay protection are distinct rules. **One `invoke` is exactly
one backend execution attempt, and every attempt remains billable and counted**:
the Controller-side invoker performs the budget check before launch (a refusal
performs no invoke and produces no `Usage`), keeps the stable `invocation_id`
(controller-generated, persisted before the call — today's
`active_call_sequence`/`active_call_kind`, `autonomous_state.py:163-169`) across
the retries of one logical call, and increments `attempt_ordinal` from 1 — the
transient-retry loop that `budgeted_claude_runner` (:269-283) hides today moves
to that invoker in A2 (§2.7); adapters must not hide retries inside `invoke`.
Replay identity is `(invocation_id, attempt_ordinal)` — **not** any turn ordinal
(corrected 2026-08-27): if the same attempt's terminal outcome is delivered more
than once (restart, duplicate callback, re-read result event), the Controller
applies the first terminal outcome and records later deliveries as replay
evidence — no state transition or budget entry is applied twice, and each
attempt's returned `Usage` is recorded exactly once. Current flows have a single
writer and never trigger this path; it is new machinery delivered with new tests
in A3.

### 2.4 Failure normalization with provenance

`ClaudeBackend` performs two-level normalization: (1) CLI terminal
reason/subtype → kind; (2) provider error text → `provider_code` + kind (ModelArts
table `claude_runner.py:185-201`; generic rate-limit markers :56-73; permanent
auth markers `transient_api_retry.py:30-52`). Retry hints (`retryable`,
delay policy) remain Controller policy over normalized kinds. Raw error text and
`raw_response` survive as provenance only. The terminal-cause-over-incidental-
denial precedence (`claude_runner.py:207-224`) is frozen as adapter behavior with
its motivating R2 incident noted in code.

### 2.5 Import boundary

- Neutral types live in `harness_backend.py` (new, A1); Claude code lives under
  `backends/claude/` (new, A2).
- One dedicated backend composition root — `backends/registry.py` (new, A2) — is
  the **only** module allowed to import concrete adapters. `cli.py`,
  `autonomous_runtime.py`, and every other Controller/runtime module obtain a
  backend through the registry's neutral interface and may import
  `harness_backend` types only — never `backends.claude.*`, never
  `claude_runner`/`budgeted_claude_runner`/`logged_claude_runner`/`effort`.
- `effort.ClaudeEffort` becomes a Claude-backend option validated against declared
  `effort_levels`; core passes it opaquely.
- `BudgetedClaudeRunner`'s budget checks and transient-retry loop are
  adapted/refactored in A2 into a neutral **Controller-side invoker** around
  `HarnessBackend` (a core module; `transient_api_retry.py` stays core) — one
  `invoke` per backend execution attempt (§2.7). Logged single-attempt provider
  execution may remain inside the Claude adapter.
- A4 adds a static guard (AST-import test, optionally ruff `banned-api` config)
  enforcing this rule. The guard's allowlist contains exactly
  `backends/registry.py`; there is no broad exemption for `cli.py` or
  `autonomous_runtime.py`.

### 2.6 Legacy state and contract versions (v0)

- Existing fields (`claude_session_id`, `current_stage_session_id`,
  `active_resume_session_id`, `active_claude_executable`, `last_*_session_id`)
  remain readable indefinitely (roadmap §15 decision 4); `ClaudeBackend`
  interprets them as its opaque refs. No destructive migration of v1/v2 archives.
- A3 adds `backend_id`, `opaque_session_ref`, `backend_contract_version` to the
  v2 on-disk write path as **additive** fields within the frozen block structure
  (`autonomous_state_v2.py` InvocationAccountingBlock) — v1 archives and pre-A3 v2
  archives load unchanged; absence means `backend_id="claude"` (the only backend
  that ever wrote those fields).
- Incompatible backends fail closed with a deterministic pre-invocation error.
  An unknown `backend_id` or a `backend_contract_version` newer than supported
  raises `BackendCompatibilityError` (defined in `harness_backend.py`, new) at the
  resume guard, **before** any invocation or state write. The persisted state and
  the state-file bytes are left exactly as they were — zero partial writes, and
  no claim that the task transitions anywhere or remains paused: whatever macro
  state was on disk stays on disk untouched. No unrelated HUMAN_REQUIRED reason
  is reused and no new lifecycle state is invented; the CLI surfaces the error
  message and exits non-zero. Exact tests (new file `tests/test_backend_resume_guard.py`): unknown
  `backend_id` → error, state file byte-identical, no invocation started; newer
  `backend_contract_version` → same; legacy archives missing the fields → default
  `backend_id="claude"`/v0 and proceed normally. Never guess a recovery.

### 2.7 Attempt-level invocation (2026-08-27 review correction)

One `HarnessBackend.invoke` is **exactly one backend execution attempt**. A
logical Controller call keeps a stable `invocation_id`; each retry reuses it and
increments `attempt_ordinal` from 1; `ExecutionOutcome.usage` and `ArtifactRef`
describe only that attempt. The **Controller owns** budget checks, retry policy
and scheduling, usage aggregation, and replay deduplication — `ClaudeBackend`
must not schedule Controller-level retries inside `invoke`. A single backend
attempt may still contain harness/provider-internal retries surfaced as
`ApiRetry`; those do not increment `attempt_ordinal`, and `Usage` is the
provider-reported aggregate for that backend attempt. Consequently A2 adapts/refactors
`BudgetedClaudeRunner` into a neutral Controller-side invoker around the port
(`transient_api_retry.py` stays core), while logged provider execution may
remain inside the Claude adapter. A budget refusal before launch performs no
backend invoke and produces no `Usage`; every returned `Usage` is recorded once,
and duplicate delivery of the same `(invocation_id, attempt_ordinal)` is
recorded as replay evidence only (A3 replay identity — corrected from the
earlier turn-ordinal wording). The §2.1–§2.3 wording above is amended in place;
the archived roadmap contains no contradictory normative sentence about retry
ownership, so it is untouched.

## 3. Considered alternatives

1. **Outcome-only port** (no incremental events). Rejected: `progress_monitor` and
   `context_guard` need per-event data for timeout kills and context limits
   (inventory §5.2); outcome-only would silently remove liveness enforcement or
   force core to parse raw Claude events — both violate the boundary.
2. **Async port** (roadmap sketch). Deferred, not adopted: the runtime is
   synchronous and thread-based end to end; an async port is a flag-day rewrite.
   Reopening trigger: a second Harness whose only integration path is async, or a
   measured need for concurrent backends.
3. **Broad event union** (normalize every Claude/Anthropic event type). Rejected:
   roadmap §4 forbids lossless-union chasing; v0 exposes only the four kinds core
   policy consumes. Additional kinds require a contract-version bump.
4. **Rewrite state schema now** (drop Claude-named fields). Rejected: 56
   files/~1,150 access sites and frozen v2 shape tests; additive fields achieve
   the goal without a migration cliff (inventory C13).
5. **Keep dual dispatch** (runtime branches on backend). Rejected: Controller must
   stay provider-blind; capability gaps surface as `UnsupportedCapability`, not
   `if backend == "claude"` branches.

## 4. Consequences

- The v0 port is synchronous, threaded, and preserves observable behavior: same
  argv, same artifacts, same failure kinds, same recovery routing. A2's gate is
  behavioral equivalence, not improvement.
- Per-attempt accounting (§2.7): observable budget and retry behavior is
  preserved by moving the retry loop to the Controller-side invoker — what
  counts as an attempt, and that every real attempt is billed, never changes.
- Deliberate semantic losses / non-lossless points (recorded, not hidden):
  - `structured_output_retry_exhausted` (CLI inner retry terminal reason,
    `structured_finalizer.py:96-103`) is Claude-specific: normalized as
    `invalid_json`-family failure with the raw reason preserved as provenance; a
    non-Claude backend without inner retries simply never emits it.
  - `--safe-mode`, `--permission-mode`, `--allowedTools/--tools` semantics have no
    neutral equivalent; they are declared capabilities. A backend without them
    fails closed when a TurnRequest requires them.
  - The byte-source context shim (`ContextMetricsMonitor`, opt-in
    `--context-metrics-file`) remains a Claude-path compatibility source; neutral
    v0 monitoring is usage-event based only.
  - `EnvironmentCapabilitySnapshot`/`claude mcp list` probing is a Claude
    **optional observation**; backends without it yield an empty snapshot and
    the prompt block is omitted (fail-open, as today's probe failure does — the
    optional-observation rule of §2.2).
  - USD `cost_usd` stays provider-reported where available; `None`-tolerant
    accounting already exists (`BudgetUsage` defaults).
- Conformance meaning: passing the shared contract tests (A4) with
  `ScriptedBackend` validates the **contract**, not cross-Harness compatibility;
  the roadmap's status vocabulary (`implemented/validated/designed/planned`)
  continues to govern external claims.
- Compatibility strategy: CLI flags (`--claude-executable`, `--effort`,
  `--max-turns`) are retained user-facing names; artifacts and state filenames are
  unchanged; no public behavior change is permitted in A1–A3.

## 5. Non-goals

- No Task Pack runtime, SDK, pack loading, or `LegacyTaskPack` (Track B).
- No second real Harness, no cross-Harness conformance claims (Track E prerequisite).
- No async rewrite, no concurrency model change, no process-launch redesign.
- No modification of Controller authority, verification preflight, recovery
  fail-closed semantics, human-authority boundaries, or budget rules — the port
  transports execution, it does not govern lifecycle.
- No renaming of user-facing CLI or persisted field names in A1–A4.

## 6. Compliance with frozen decisions

Every element above cites current call sites or state fields (see inventory §3–4).
Controller lifecycle authority is untouched: the Backend returns facts; routing,
recovery, budgets, and completion remain in `decide_recovery_policy` and the graph
handlers. Verification preflight is not mediated by the Backend. Fail-closed
recovery is strengthened (§2.6). Human authority is not delegated: no timeout
gains new power through the port. Historical counters and archives are read
compatibly, never rewritten.
