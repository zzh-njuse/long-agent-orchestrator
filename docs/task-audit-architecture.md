# Task Audit Architecture

Version: 0.1
Status: Design baseline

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

Detailed repair-plan contracts remain to be designed.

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

The snapshot should eventually account for:

- current Git HEAD;
- tracked modified files;
- relevant untracked files.

The exact fingerprint algorithm is not yet finalized.

The first implementation should prioritize reliable change detection over sophisticated incremental caching.

---

## 17. Requirement revision

The Controller freezes the authoritative requirement revision when the task starts.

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

The exact human-verification command and persistence format remain to be designed.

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

The exact default limit and CLI surface remain to be designed.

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

## 27. Design still to complete

The following parts remain intentionally unresolved:

1. Requirement runtime-state schema.
2. Evidence schema.
3. Evidence producer and authority rules.
4. Project/worktree snapshot algorithm.
5. Exact Task Auditor input contract.
6. Exact Task Auditor output contract.
7. Auditor verdict rules.
8. Repair-plan generation contract.
9. Audit-cycle termination policy.
10. Human-verification persistence.
11. CLI changes.
12. Persistent-state migration.
13. Backward compatibility with tasks that do not use authoritative requirement files.

These must be designed before implementation begins.
