### HBA0-001 — Produce a complete Claude coupling inventory

Required: yes
Verification: auto

Requirement:
Create `docs/architecture/harness-backend-coupling-inventory.md` as an evidence-backed,
file-and-symbol-level inventory of the current production and test coupling to Claude Code,
Claude-specific session/event/result semantics, and ModelArts/provider-specific behavior.

Acceptance:
- Enumerate every production module with a real Claude or ModelArts dependency, naming the relevant symbols and the direction of dependency.
- Classify each coupling as process launch/configuration, session start/resume, streaming event, tool call/result, final result, cancellation/process lifecycle, error/failure, usage/context monitoring, artifact/logging, persistence/schema, CLI/user-facing naming, test fixture, or documentation-only wording.
- Distinguish architectural coupling from harmless compatibility names, historical fields, tests, and prose; a raw case-insensitive string count is not sufficient.
- For every architectural coupling, record current semantics, proposed target owner, migration phase A1/A2/A3/A4, compatibility risk, and the tests that presently protect it.
- Include a dependency-flow diagram and a completeness appendix containing reproducible repository-native search commands and summarized counts.
- Identify any roadmap assumptions contradicted by the code and resolve them explicitly in the ADR rather than silently following the roadmap.

Failure Behavior:
- Do not claim completeness if a production file containing Claude or ModelArts semantics has not been inspected and classified.
- Do not edit runtime source code or tests during A0.

Verification Constraints:
- `git diff --check` must pass.
- The inventory must contain no unresolved placeholders such as TODO, TBD, or “inspect later”.
- All referenced repository paths and symbols must exist at the inspected revision.

### HBA0-002 — Freeze the HarnessBackend v0 boundary in an ADR

Required: yes
Verification: auto

Requirement:
Create `docs/architecture/ADR-0001-harness-backend-boundary.md` with a concrete,
implementation-ready decision for the v0 Backend port, grounded in HBA0-001 and compatible
with existing Controller authority and recovery invariants.

Acceptance:
- State context, decision, considered alternatives, consequences, compatibility strategy, and explicit non-goals.
- Freeze the v0 operation model for start, execute/continue, resume, cancel, and session identity; explain how it maps to the current Claude runner without forcing other Harnesses to emulate Claude internals.
- Freeze normalized contracts for capabilities, incremental events needed by runtime monitoring, terminal outcomes, failures, usage, artifacts, raw-provider diagnostic evidence, and unsupported capabilities.
- Define cancellation and idempotency/replay semantics, including stable invocation or turn identity and duplicate terminal result handling.
- Define failure normalization while preserving provider code, retry hints, context-limit/stream interruption distinctions, and provenance.
- Define the import boundary: Controller/runtime modules may depend on neutral port types but may not import Claude adapter types.
- Define legacy-state compatibility for existing Claude session fields and fail-closed behavior for incompatible Backend contract versions.
- Record every deliberate semantic loss or unsupported behavior; do not present a lowest-common-denominator interface as lossless.
- Preserve all frozen decisions in `docs/tasks/recovery_architecture_master_implementation.md` and `docs/tasks/architecture_followup_plan.md`, especially Controller lifecycle authority, verification preflight, fail-closed recovery, and human authority.

Failure Behavior:
- If current code evidence is insufficient to freeze a point safely, select a conservative v0 rule and record the deferred alternative plus its reopening trigger.
- Do not introduce Task Pack runtime design beyond what is necessary to keep the Backend contract compatible with the archived roadmap.

Verification Constraints:
- Every interface element must cite at least one current call site, state field, test, or documented invariant that motivates it.
- The ADR must be internally consistent with the inventory and `docs/architecture/harness-neutral-task-pack-roadmap.md`.

### HBA0-003 — Produce the executable A1–A4 migration plan

Required: yes
Verification: auto

Requirement:
Create `docs/tasks/harness_backend_a1_a4_implementation_plan.md` that decomposes the
approved direction into separately reviewable A1, A2, A3, and A4 implementation stages.

Acceptance:
- A1 covers neutral types and the Backend port without changing the active Claude execution path.
- A2 introduces ClaudeBackend and moves provider-specific behavior behind it while preserving observable behavior.
- A3 covers persistent-state compatibility, resume semantics, version checks, and idempotent replay.
- A4 introduces ScriptedBackend, shared Backend contract tests, failure fixtures, and a static import guard.
- For each stage list exact intended files/modules, allowed behavior changes, forbidden changes, compatibility invariants, focused tests, full quality gates, rollback point, and completion evidence.
- Order changes so each stage leaves the repository runnable and reviewable; avoid a flag-day rewrite.
- Include a traceability matrix from every architectural coupling in HBA0-001 to exactly one primary migration stage or an explicit retained-compatibility decision.
- Include a risk register for session resume, streaming callbacks, context guard usage, cancellation, provider errors, persisted state, test fakes, and CLI compatibility.

Failure Behavior:
- Do not schedule Task Pack SDK implementation in A1–A4.
- Do not mark any A1–A4 implementation item completed during A0.

Verification Constraints:
- The plan must contain objective entry and exit gates for every stage.
- The plan must name focused test targets plus `uv run pytest -q`, `uv run ruff check .`, `uv run mypy src`, and `git diff --check` as the full gate before a stage is accepted.

### HBA0-004 — Preserve truthful project status and documentation authority

Required: yes
Verification: auto

Requirement:
Update only the appropriate roadmap/tracking documentation needed to register A0's final
decision and outputs, without changing historical records or claiming runtime capabilities
that do not exist.

Acceptance:
- `docs/architecture/harness-neutral-task-pack-roadmap.md` links to the A0 inventory, ADR, and A1–A4 implementation plan.
- `docs/tasks/architecture_followup_plan.md` receives an append-only work-log entry describing A0 evidence and validation.
- Status language continues to distinguish `implemented`, `validated`, `designed`, and `planned`.
- Backend decoupling, Task Pack SDK, and cross-Harness compatibility remain unimplemented unless separately delivered and validated in later phases.

Failure Behavior:
- Do not rewrite historical snapshots, prior work-log rows, or frozen decisions.
- Do not modify `README.md`, `PROTOCOL.md`, runtime source, tests, packaging, or public behavior in A0.

Verification Constraints:
- The final Git diff outside `docs/` must be empty.
- All new documentation links must resolve to repository files.
