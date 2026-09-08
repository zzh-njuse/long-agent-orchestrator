# Task Audit Architecture

Version: 0.1
Status: Historical design baseline

Current contracts (2026-09-08): see `task-audit-runtime-foundation.md`,
`audit-repair-loop.md`, and `human-autonomy-boundary.md`. Repair-plan contracts,
human verification (`autonomous-verify`, HVRQ and incremental submissions), and
repair budgets are implemented; older open-design statements below are historical.

## 1. Purpose

Long-Agent-Orchestrator already supports long-running staged development, persistent planning, external verification, stage finalization, recovery, and human intervention.

Real project evaluation exposed an important remaining failure mode:

    User requirement
          ↓
    Development Agent misunderstands it
          ↓
    Implementation follows the same misunderstanding
          ↓
    Tests encode the same misunderstanding
          ↓
    Tests pass
          ↓
    Stage Finalizer accepts the stage
          ↓
    PLAN completes
          ↓
    Task is incorrectly declared complete

The Task Audit architecture exists to prevent this failure mode.

The central distinction is:

    PLAN_COMPLETE != TASK_COMPLETE

PLAN completion only means the Development Agent finished the work represented by its PLAN.

TASK completion means the resulting project has been independently verified against the user-confirmed authoritative requirements.

---

## 2. Authoritative requirement source

Task Audit uses the authoritative requirement format defined in:

    docs/requirement-contract.md

The human-approved authoritative requirement documents are the single semantic source of truth.

There is no autonomous Requirement Compiler.

There is no autonomous requirement critic, advisor, or Ready Gate in the core workflow.

The Orchestrator does not ask a lower-capability model to reinterpret requirements that were already deliberately prepared and confirmed before autonomous execution.

---

## 3. Core roles

### Human

The human defines and confirms the authoritative requirements.

The human has final authority to:

- revise requirements;
- resolve ambiguous product decisions;
- perform required manual verification;
- approve or reject results requiring human judgment.

### Controller

The Controller owns deterministic workflow state.

It may:

- freeze authoritative requirement files;
- calculate requirement fingerprints;
- extract stable Requirement IDs and structural metadata;
- track requirement runtime status;
- store verification evidence metadata;
- decide whether the workflow may enter TASK_COMPLETE;
- trigger repair cycles;
- limit retry and audit cycles.

The Controller does not interpret requirement semantics.

### Development Agent

The Development Agent:

- reads authoritative requirements;
- creates and revises the implementation PLAN;
- modifies product code;
- modifies tests;
- diagnoses failures;
- attempts to satisfy unresolved requirements.

The Development Agent may provide implementation claims and supporting evidence.

It does not have authority to mark a requirement finally verified.

It does not have authority to mark the task complete.

### External Verifier

The External Verifier runs real verification commands outside the Development Agent's own narrative.

Examples include:

- unit tests;
- integration tests;
- builds;
- type checks;
- lint checks;
- E2E suites;
- CLI commands;
- other declared verification commands.

It provides execution evidence.

It does not decide requirement semantics.

### Stage Finalizer

The Stage Finalizer answers:

    Did the current PLAN stage satisfy its stage-level acceptance criteria?

It protects local stage progression from premature Development Agent claims.

It remains part of the architecture.

It does not answer:

    Did the complete project satisfy every authoritative user requirement?

### Task Auditor

The Task Auditor runs after the current PLAN reaches PLAN_COMPLETE.

It independently evaluates the resulting project against the frozen authoritative requirements.

Its purpose is to detect:

- requirements that were misunderstood;
- requirements that were only partially integrated;
- requirements whose tests encode the wrong behavior;
- missing end-to-end integration;
- insufficient verification;
- gaps hidden by Developer summaries or passing tests.

The Task Auditor does not modify authoritative requirements.

---

## 4. High-level workflow

The intended workflow is:

    Human-approved authoritative requirements
                    ↓
          Controller freezes revision
                    ↓
        Development Agent creates PLAN
                    ↓
        ┌─────────────────────────┐
        │ Development Agent       │
        │          ↓              │
        │ External Verifier       │
        │          ↓              │
        │ Stage Finalizer         │
        │          ↓              │
        │ Next PLAN stage         │
        └────────────┬────────────┘
                     ↓
                PLAN_COMPLETE
                     ↓
                 Task Audit
                     ↓
          ┌──────────┴──────────┐
          ↓                     ↓
    Blocking gaps          All required
    or insufficient        requirements
    evidence               verified
          ↓                     ↓
    Repair planning         TASK_COMPLETE
          ↓
    PLAN revision
          ↓
    Development loop
          ↓
    Full Task Audit again

---

## 5. PLAN_COMPLETE

PLAN_COMPLETE means:

- all currently planned Development stages are finished;
- their stage-level verification has completed;
- their Stage Finalizer decisions allow plan progression to finish.

PLAN_COMPLETE does not imply that the original user task is correct or complete.

PLAN_COMPLETE is a development milestone, not the final task-completion state.

---

## 6. TASK_COMPLETE

TASK_COMPLETE means:

- the authoritative requirement revision is known;
- all blocking requirements satisfy their final verification policy;
- required automated verification has passed;
- required manual verification has been completed;
- no unresolved blocking gap remains;
- no blocking requirement remains supported only by insufficient evidence.

TASK_COMPLETE is determined by Controller policy.

A natural-language Agent recommendation cannot override the completion gate.

---

## 7. Task Auditor independence

A fresh model session alone is not sufficient to create meaningful independence.

If an Auditor immediately sees:

- PLAN 8/8 completed;
- all existing tests passed;
- HANDOFF says complete;
- a generated matrix says implemented;

the Auditor may become anchored on the Developer's conclusions.

The audit process must therefore control information order.

---

## 8. Audit Phase A — Requirement-first analysis

The Auditor first receives only the information needed to understand the required result:

- frozen authoritative requirement files;
- the original task goal;
- the task scope;
- the task out-of-scope boundaries;
- relevant references explicitly included by the requirements.

During this phase the Auditor should not initially receive:

- PLAN completion claims;
- HANDOFF conclusions;
- STAGE_RESULT conclusions;
- Developer summaries;
- generated requirement matrices;
- existing test success summaries.

The Auditor determines an initial set of checks that may provide useful evidence for each requirement.

This phase does not rewrite or reinterpret the authoritative requirement into a replacement requirement source.

Any audit plan produced here is only an internal verification plan.

The original frozen requirement text remains authoritative.

The Phase A audit plan is not an immutable test contract.

A check proposed before implementation is visible may later turn out to be irrelevant,
redundant, or superseded by a stronger verification method.

However, a Phase A check MUST NOT silently disappear after the Auditor sees the
implementation.

Every planned check must eventually receive an explicit disposition such as:

    executed
    not_applicable
    redundant
    superseded

If a check is not executed, the Auditor must record why.

The Auditor may also add new checks during implementation inspection when new risks,
edge cases, integration paths, or stronger verification opportunities are discovered.

This rule exists to prevent implementation knowledge from silently weakening the
original audit plan without forcing the Auditor to execute low-quality checks created
during requirement-first analysis.

---

## 9. Audit Phase B — Implementation audit

After requirement-first analysis, the Auditor may inspect and exercise the actual project.

It may use:

- source-code inspection;
- existing tests;
- new audit-specific tests;
- integration tests;
- browser interaction;
- CLI execution;
- running services;
- generated artifacts;
- data inspection;
- performance measurement;
- other tools appropriate to the requirement.

The Auditor compares actual behavior directly with the authoritative requirement.

Passing existing tests is supporting evidence.

Passing existing tests is not automatically proof that the tests correctly represent the authoritative requirement.

---

## 10. Audit Phase C — Supporting development material

After forming an independent requirement-based view, the Auditor may inspect development-produced material such as:

- PLAN.json;
- HANDOFF.md;
- STAGE_RESULT.json;
- DECISIONS.md;
- generated matrices;
- Developer test summaries.

These materials may help locate implementation evidence or understand historical decisions.

They must not replace direct comparison with the frozen authoritative requirements.

---

## 11. Requirement runtime states

The initial design uses explicit states rather than vague partial-completion language.

Candidate states are:

    pending
    verified
    confirmed_gap
    insufficient_evidence
    awaiting_human
    human_verified

A requirement is not represented as:

    partial
    mostly_done
    implemented_but_incomplete
    non_blocking_partial

If a feature contains several independently required behaviors, those behaviors should have separate stable Requirement IDs.

The exact state-transition rules will be defined separately.

---

## 12. Deterministic completion gate

Task completion must be enforced by Controller code.

For:

    Required: yes
    Verification: auto

the automated verification policy must reach its final accepted state.

For:

    Required: yes
    Verification: manual

human verification is required.

For:

    Required: yes
    Verification: hybrid

both automated and human verification are required.

The Auditor or Development Agent cannot decide that an unresolved blocking requirement is "close enough".

Only the authoritative requirement document decides whether a requirement is blocking.

---

## 13. Repair loop

When the Task Auditor finds a blocking gap, the task should not restart from zero.

The audit result becomes structured repair evidence.

The Development Agent receives:

- unresolved Requirement IDs;
- the original authoritative text for those requirements;
- the Auditor's observed failure evidence;
- relevant runtime/test evidence.

The Development Agent then creates a supplemental PLAN revision focused on repair.

Example:

    PLAN revision 1
    8/8 stages completed
            ↓
    Task Audit
            ↓
    REQ-A confirmed_gap
    REQ-B insufficient_evidence
            ↓
    PLAN revision 2
    supplemental repair stages
            ↓
    Development
            ↓
    External verification
            ↓
    Stage finalization
            ↓
    PLAN_COMPLETE
            ↓
    Full Task Audit again

Repair-plan contracts are implemented; see `audit-repair-loop.md`.

---

## 14. Full re-audit after repair

The initial implementation should favor correctness over optimization.

After a repair modifies relevant project code, the system should run a complete Task Audit again.

The initial design should not assume that previously verified requirements remain valid after repair.

This prevents:

    90 requirements verified
            ↓
    repair remaining 10
            ↓
    repair accidentally breaks 3 previously verified behaviors
            ↓
    old 90 verdicts reused
            ↓
    false TASK_COMPLETE

Selective re-audit may be designed later after the full audit loop is proven reliable.

---

## 15. Evidence is version-specific

A verification result does not mean:

    This requirement is permanently correct.

It means:

    Against this requirement revision
    and this project state,
    this evidence supported this verdict.

Evidence therefore eventually needs to be associated with at least:

- Requirement ID;
- requirement revision;
- project/worktree snapshot;
- evidence producer;
- verification result.

If the code changes, previous evidence may become stale.

If the authoritative requirement changes, previous evidence may also become stale.

---

## 16. Project/worktree snapshot

A Git commit alone is not sufficient to identify the audited project state.

Autonomous tasks commonly contain uncommitted changes while Git HEAD remains unchanged.

The evidence system therefore needs a deterministic fingerprint representing the actual audited worktree.

The snapshot accounts for:

- current Git HEAD;
- tracked modified files;
- relevant untracked files.

The fingerprint algorithm is ruled by Project Snapshot v0.1: current HEAD
identity, existing tracked worktree files, untracked non-ignored files, and
symlink targets (fingerprinted from the link-target bytes, never by
following the target), with streaming SHA-256 fingerprints over exact bytes
under the centralized Audit Product View exclusion policy
(`docs/task-audit-runtime-foundation.md`;
`src/long_agent_orchestrator/project_snapshot.py`).

The implementation prioritizes reliable change detection over sophisticated
incremental caching: snapshot manifests are immutable structural-metadata
records and never copy product file contents.

---

## 17. Requirement revision

The Controller freezes the authoritative requirement revision when the task starts.

This "freeze at task start" is the explicit human start intent expressed
through `autonomous-start --requirement-file ...`: the human declares the
authoritative Requirement source files, and the Controller then creates an
immutable Requirement Revision and explicitly activates it before Development
begins. It is never an inference by the Controller (see the runtime
foundation document: "Requirement activation is explicit").

If the human intentionally changes the authoritative requirements during execution, that is a Requirement Revision.

It is not an ordinary source-code edit.

The Controller must:

- preserve the previous frozen requirement revision;
- freeze the new revision;
- record that the acceptance standard changed;
- prevent old evidence from automatically proving compliance with the new revision.

The exact PLAN-revision and resume behavior remains to be designed.

---

## 18. Human verification

Requirements using:

    Verification: manual

or:

    Verification: hybrid

need explicit human-verification state.

The Auditor may prepare:

- test instructions;
- screenshots;
- logs;
- observed objective results;

but cannot silently convert a human-verification requirement into an automated pass.

Human verification uses `autonomous-verify` and immutable audit-bound HVRQ submissions.

---

## 19. Audit cycle limits

The Task Audit and repair loop must not run indefinitely.

The architecture will support a configured maximum number of audit/repair cycles.

Conceptually:

    Task Audit 1
          ↓
       Repair
          ↓
    Task Audit 2
          ↓
    unresolved blocking gaps
          ↓
       human attention

For implemented budgets and recovery entry points, see `autonomous-lifecycle.md` and `README.md`.

---

## 20. Existing Stage Finalizer remains

Task Auditor does not replace Stage Finalizer.

They solve different problems.

Stage Finalizer:

    Is this development stage complete enough to move to the next PLAN stage?

Task Auditor:

    Does the final project actually satisfy the authoritative task requirements?

Both remain necessary.

---

## 21. Explicitly rejected architecture

The current design rejects the following components.

### Autonomous Requirement Compiler

A model does not translate human-approved requirements into a second authoritative semantic representation.

### Autonomous requirement critic or advisor

The core self-use workflow does not require a lower-capability autonomous model to critique or improve requirements already deliberately prepared by the user.

### Autonomous Ready Gate

Starting the task is the user's readiness decision.

### Developer-controlled requirement verification

The Development Agent may submit claims and evidence but cannot grant final verified status.

### PLAN completion equals task completion

PLAN_COMPLETE is not TASK_COMPLETE.

### Test-suite-green equals task completion

Passing tests is evidence.

It does not prove that those tests accurately represent all authoritative requirements.

---

## 22. Auditor testing capabilities

Task Auditor quality should not depend only on the model inventing verification
procedures from scratch.

The Auditor may be equipped with mature testing Skills, command-line tools, MCP
servers, and other domain-specific verification capabilities.

Examples may include:

- browser automation;
- real keyboard and mouse interaction;
- browser console inspection;
- network inspection;
- browser tracing;
- screenshots;
- performance measurement;
- accessibility inspection;
- API and CLI testing;
- project-native test frameworks.

These capabilities have a strictly limited role.

They may help the Auditor determine:

    How can I test this requirement effectively?

They do not have authority to determine:

    What does the user actually require?

The frozen authoritative Requirement remains the semantic authority.

A testing Skill, MCP server, or external testing product MUST NOT replace the
authoritative requirement with its own generated or normalized requirement model.

If an external tool internally creates a second PRD or requirement interpretation,
that representation cannot become authoritative for Task Audit.

---

## 23. Skills versus tools

The architecture distinguishes testing guidance from execution capability.

Testing Skills provide procedural knowledge such as:

- how to exercise a real user interaction;
- what failure paths to inspect;
- how to collect useful debugging evidence;
- how to inspect browser console and network behavior;
- how to preserve screenshots or traces;
- how to perform adversarial or exploratory testing.

Tools and MCP servers provide execution capability such as:

- opening and controlling a browser;
- clicking, dragging, double-clicking, and typing;
- running test commands;
- inspecting network traffic;
- reading console output;
- collecting performance traces.

The Task Auditor Contract remains responsible for deciding whether the collected
evidence is sufficient for a requirement verdict.

In simplified form:

    Authoritative Requirement
            ↓
    Task Auditor Contract
    decides what must be proven
            ↓
    Testing Skills
    guide how to investigate
            ↓
    Tools / MCP
    perform the actual operations

Neither a Skill nor a Tool grants `verified` status.

---

## 24. Initial browser-testing tool strategy

For browser-based projects, the initial implementation should prefer a small,
controlled tool set rather than loading many overlapping testing systems.

The initial candidates are:

    Playwright CLI / Playwright testing guidance
    Chrome DevTools MCP / Chrome DevTools testing guidance

Their intended roles are complementary.

Playwright-oriented capabilities are primarily useful for:

- real user interaction;
- navigation;
- clicking;
- double-clicking;
- dragging;
- keyboard interaction;
- deterministic E2E behavior;
- screenshots and traces.

Chrome DevTools-oriented capabilities are primarily useful for:

- browser console inspection;
- network inspection;
- runtime diagnostics;
- page state inspection;
- performance analysis.

These are optional capabilities selected according to project type.

A non-browser project does not need browser-testing tools.

The Auditor tool configuration must remain project-appropriate rather than
hard-coded to Web applications.

---

## 25. Auditor write boundary

The Task Auditor must not modify the real product implementation while auditing it.

The audited project snapshot is read-only from the Auditor's product-correction
perspective.

The Auditor may write only to its dedicated Audit Workspace for purposes such as:

- temporary audit tests;
- verification scripts;
- generated test data;
- screenshots;
- traces;
- reports;
- other audit artifacts.

Audit-only modifications must not silently flow back into the Development
worktree.

If the Auditor discovers a product defect, it records evidence and a verdict.

Repair belongs to the later Development/Repair cycle.

---

## 26. Audit-plan check lifecycle

Each Phase A planned check receives a stable check ID for the current Audit Cycle.

A check may finish with one of the following dispositions:

    executed
    not_applicable
    redundant
    superseded

`executed` means the check was actually performed.

`not_applicable` means later evidence established that the check does not apply to
the authoritative requirement or task scope.

`redundant` means another completed check establishes the same intended evidence
without weakening verification.

`superseded` means a stronger or more direct check replaced the original check.

For every non-executed disposition, a reason is mandatory.

The Auditor may create additional checks during Phase B.

A non-executed Phase A check does not itself block requirement verification when its
disposition and reason are valid.

Whether the total evidence is sufficient for `verified` is governed by the
separate Auditor verdict rules.

---

## 27. Mechanical requirement clause references

The Controller may mechanically assign stable references to structural parts of a
Requirement block for the current frozen requirement revision.

This does not create a second semantic representation of the requirement.

For example, given a Requirement containing:

    Requirement:
    <requirement prose>

    Preconditions:
    - <first precondition>

    Acceptance:
    - <first acceptance item>
    - <second acceptance item>

    Failure Behavior:
    - <first failure behavior>

    Verification Constraints:
    - <first verification constraint>

the Controller may expose references such as:

    REQ
    PRE-1
    ACC-1
    ACC-2
    FAIL-1
    VC-1

These references are structural addresses into the original frozen Markdown.

They do not contain rewritten requirement meaning.

The Task Auditor must still read the original authoritative text associated with
each reference.

Clause references are scoped to a specific Requirement ID and requirement
revision.

Their purpose is to make audit coverage mechanically inspectable without asking
a model to rewrite the requirement.

---

## 28. Audit check coverage

Every audit check must identify which authoritative requirement clauses it is
intended to exercise.

Conceptually:

    {
      "check_id": "CHK-0001",
      "requirement_id": "INV-020.1",
      "covers": [
        "REQ",
        "ACC-1"
      ],
      "role": "normal",
      "intent": "Exercise the required behavior under the first acceptance condition."
    }

The `covers` field references original requirement clauses.

It does not grant verification by itself.

A check only contributes coverage when it produces usable evidence against the
current requirement revision and project snapshot.

For automated verification, the Controller must be able to determine whether the
following authoritative clauses have evidence coverage:

- Requirement;
- every Acceptance item;
- every Failure Behavior item.

Preconditions are handled as conditions of the relevant verification scenario
rather than as independent pass/fail requirements.

Verification Constraints are handled as hard evidence constraints rather than as
ordinary behavior checks.

---

## 29. Challenge checks

Task Audit must not rely only on examples intended to demonstrate successful
behavior.

For every Requirement using:

    Verification: auto

or the automated portion of:

    Verification: hybrid

the audit must include at least one explicit attempt to falsify the Requirement.

An audit check therefore has a simple role:

    normal
    challenge

A challenge check asks:

    What realistic case, boundary, conflicting condition, failure path, or
    counterexample could demonstrate that this Requirement is not actually
    satisfied?

Challenge checks remain bounded by:

- the authoritative Requirement;
- its Preconditions;
- its Acceptance criteria;
- its Failure Behavior;
- task Scope;
- task Out of Scope.

The Auditor is not required to perform unrestricted bug hunting unrelated to the
Requirement.

A normal check may also serve as the challenge check when its design already
attempts to distinguish correct behavior from a plausible incorrect behavior.

The purpose is not to require an arbitrary number of tests.

The purpose is to prevent verification from consisting only of happy-path
confirmation.

Testing Skills may help the Auditor design stronger challenge checks.

Testing Skills do not decide whether a Requirement is satisfied.

---

## 30. Verified Gate v0.1

`verified` is a controlled verdict.

The Task Auditor may propose an automated verdict of `verified`, but the
Controller must reject that transition unless all mechanical prerequisites are
satisfied.

For an automated Requirement, or the automated part of a hybrid Requirement,
the following conditions are required.

### 30.1 Current requirement revision

All evidence used for the current verdict must apply to the current frozen
requirement revision.

Evidence from an older requirement revision is historical evidence only.

### 30.2 Current project snapshot

All evidence used for the current verdict must apply to the current audited
project snapshot.

Evidence from an older project snapshot cannot automatically verify the current
snapshot.

### 30.3 Requirement clause coverage

The current audit must provide usable evidence coverage for:

- the Requirement body;
- every Acceptance item;
- every Failure Behavior item.

A Requirement with uncovered normative behavior cannot be `verified`.

### 30.4 Preconditions represented correctly

Checks relying on conditional behavior must establish or explicitly record the
relevant Preconditions.

Evidence produced under the wrong Preconditions cannot verify the required
conditional behavior.

### 30.5 Verification Constraints satisfied

Every Verification Constraint must be satisfied.

For example, if the authoritative Requirement states that real keyboard input is
required, an internal event-handler unit test is insufficient as final evidence.

The Task Auditor cannot waive a Verification Constraint.

### 30.6 Independent Task Auditor evidence

At least one item of evidence used for automated verification must be produced by:

    producer = task_auditor

Developer-created tests and External Verifier results may provide valuable
supporting evidence, but they cannot independently establish final automated
verification.

### 30.7 Challenge obligation satisfied

At least one challenge check must be actually exercised for the Requirement.

A Phase A challenge check may be superseded by a stronger Phase B challenge
check, but the final audit must still contain an executed challenge path.

A merely proposed challenge does not satisfy this gate.

### 30.8 All audit checks accounted for

Every Phase A and Phase B check must have an explicit final disposition.

Allowed planned-check dispositions remain:

    executed
    not_applicable
    redundant
    superseded

A check may not silently disappear.

Non-executed checks require a recorded reason.

When a check is superseded, the replacement check must be identifiable.

### 30.9 No unresolved contradictory evidence

Current valid evidence that contradicts the Requirement must not be ignored.

If contradictory evidence remains unresolved, the Requirement cannot be
`verified`.

The contradiction must instead lead to an appropriate outcome such as:

    confirmed_gap
    insufficient_evidence

or be resolved through new direct evidence showing that the earlier observation
was invalid or inapplicable.

Developer summaries, PLAN claims, or passing unrelated tests cannot override
direct contradictory evidence.

### 30.10 No material evidence uncertainty

The Task Auditor must explicitly report any material uncertainty that could
change whether the Requirement is satisfied.

If such uncertainty remains, the automated result is:

    insufficient_evidence

rather than:

    verified

This includes cases where required real-system verification could not actually
be performed.

### 30.11 Semantic verdict

After all mechanical gates are satisfied, one unavoidable semantic judgment
remains:

    Does the collected evidence actually demonstrate the behavior required by
    the original authoritative Requirement?

This judgment belongs to the Task Auditor.

The Controller does not attempt to understand the Requirement's natural-language
meaning.

The purpose of the Verified Gate is to constrain this model judgment rather than
pretend it can be eliminated entirely.

---

## 31. Audit stopping rule

Task Audit is not an unlimited search for every possible software defect.

A Requirement may stop being actively audited when:

- all required normative clauses have current evidence coverage;
- all Verification Constraints are satisfied;
- relevant Preconditions have been exercised correctly;
- the challenge obligation has been satisfied;
- every audit check has an explicit disposition;
- no unresolved contradictory evidence remains;
- no material evidence uncertainty remains;
- the Task Auditor's semantic verdict is `verified`.

The Auditor is not required to continue inventing unrelated edge cases after
these conditions are met.

The stopping boundary is the authoritative Requirement and task scope.

This keeps Task Audit adversarial without turning it into an unbounded bug-bounty
exercise.

---

## 32. Non-required requirements

`Required: no` does not weaken the meaning of `verified`.

A non-required Requirement must satisfy the same verification standard before it
is labeled `verified`.

The difference is only task-level completion behavior:

    Required: yes + blocked
    -> TASK_COMPLETE prohibited

    Required: no + blocked
    -> TASK_COMPLETE may still proceed

This keeps `verified` semantically consistent across the system.

---

## 33. Manual and hybrid requirements

For:

    Verification: manual

the Task Auditor does not grant final automated verification.

The Controller waits for explicit human verification.

For:

    Verification: hybrid

the automated portion must satisfy the same Verified Gate defined above.

After automated verification succeeds:

    automated_status = verified
    human_status = pending
    final_status = pending

Only explicit human acceptance changes the human side to verified and allows the
Controller to calculate:

    final_status = verified

---

## 34. Design still to complete

The Task Auditor protocol baseline is defined in:

    docs/task-auditor-protocol.md

The Audit -> Repair -> Re-Audit continuation baseline is defined in:

    docs/audit-repair-loop.md

The remaining topics are primarily implementation-level:

1. Exact JSON Schema implementation files.
2. Exact project/worktree fingerprint algorithm.
   Implementation ruling: the Project Snapshot v0.1 fingerprint (HEAD
   identity, tracked files, untracked non-ignored files, symlink targets,
   streaming SHA-256 file fingerprints) is specified in
   `docs/task-audit-runtime-foundation.md` and implemented by
   `src/long_agent_orchestrator/project_snapshot.py`.
3. Exact default repair and protocol-retry limits.
   Implementation ruling: `DEFAULT_MAX_AUDIT_REPAIR_ROUNDS = 3`,
   `DEFAULT_MAX_PHASE_A_PROTOCOL_REPAIRS = 2`,
   `DEFAULT_MAX_PHASE_B_PROTOCOL_REPAIRS = 2`, and
   `DEFAULT_MAX_AUDIT_RESULT_PROTOCOL_REPAIRS = 2`
   (`src/long_agent_orchestrator/audit_protocol_budget.py`;
   `docs/audit-repair-loop.md` §64).
4. Human-verification CLI/interface.
   Implementation ruling: the dedicated `autonomous-verify` CLI transport
   (`docs/task-audit-runtime-foundation.md`, Phase 3D-5b2c13).
5. Requirement-revision reconciliation with an active PLAN.
6. Backward compatibility for tasks without authoritative requirement files.
   Implementation ruling: the legacy compatibility path — without an active
   Requirement Revision, `bootstrap_audit_runtime` returns None and the
   legacy Completion Audit runs unchanged; a malformed active pointer fails
   closed (`docs/task-audit-runtime-foundation.md`).
7. Persistent-state migration.
   Implementation ruling: schema-versioned artifacts — every runtime JSON
   artifact carries `schema_version: 1`, and incompatible changes must
   increment or migrate the schema version explicitly
   (`docs/requirement-state-and-evidence.md` §34).
8. Exact Skill and MCP loading/configuration mechanism.
   Implementation ruling (architecture follow-up item 3.7, 2026-08-26):
   the Controller deliberately implements no Skill/MCP loading of its
   own — Skills are a Claude Code host concern and neither a Skill nor
   a Tool grants verified status; the Controller supplies no MCP
   configuration to any invocation, only a read-only sanitized
   availability probe before each invocation; the mechanical exclusion
   surfaces (Phase A zero-tool audit, Phase B isolated safe_mode
   workspace, structured finalizer MCP ban) stay unchanged; any future
   loading mechanism requires an explicit protocol version change (full
   ruling: `docs/audit-repair-loop.md` §64 item 11).
9. Mutable external-reference freezing policy.
   Resolved (architecture follow-up item 3.2, 2026-08-26): URL-class
   external references are display-only context. The Controller never
   fetches, freezes, fingerprints, or drift-tracks URL contents;
   Requirement authority lives only in repository files frozen by a
   Requirement Revision; the Auditor must not treat URL-derived claims
   as verified Evidence (`docs/task-auditor-protocol.md` §10).
