# Audit Repair Loop

Version: 0.1
Status: Design baseline

## 1. Purpose

This document defines how Long-Agent-Orchestrator continues autonomously after
independent Task Audit discovers that required Requirements are not yet
satisfied.

It covers:

- Audit completion before repair;
- blocking Requirement classification;
- repair-request.json;
- reuse of the existing PLAN revision mechanism;
- repair-stage coverage;
- full re-audit after repair;
- human-verification timing;
- repair-round accounting;
- autonomous repair limits;
- HUMAN_REQUIRED escalation;
- task-level completion rules.

It builds on:

    docs/requirement-contract.md
    docs/task-audit-architecture.md
    docs/requirement-state-and-evidence.md
    docs/task-auditor-protocol.md

---

## 2. Core principle

The Task Auditor does not become a repair agent.

The Development Agent remains responsible for:

- investigating root causes;
- deciding how the implementation should change;
- modifying the product;
- modifying tests where appropriate;
- creating supplemental PLAN stages;
- executing the existing Development loop.

The Task Auditor remains responsible for independent requirement verification.

The Controller connects the two through structured state and Evidence.

---

## 3. High-level loop

> **Round 2 (2026-08-15):** this loop now executes within ONE
> `autonomous-resume` invocation wherever every transition is safe,
> deterministic, within budget, and requires no human decision; only a
> true operator boundary stops the process. See
> `docs/autonomous-lifecycle.md` for the continuation contract, the
> shared audit-continuation predicate, and the no-progress guard.

The intended loop is:

    Development
        ↓
    PLAN_COMPLETE
        ↓
    freeze project snapshot
        ↓
    full Task Audit
        ↓
    complete all Requirement auditing
        ↓
    blocking required Requirements?
        ├── yes
        │     ↓
        │ REPAIR_REQUIRED
        │     ↓
        │ repair-request.json
        │     ↓
        │ PLAN revision
        │     ↓
        │ Development
        │     ↓
        │ PLAN_COMPLETE
        │     ↓
        │ new project snapshot
        │     ↓
        │ fresh full Task Audit
        │
        └── no
              ↓
        required human verification?
              ├── yes
              │     ↓
              │ AWAITING_HUMAN_VERIFICATION
              │     ↓
              │ accepted / rejected
              │
              └── no
                    ↓
                TASK_COMPLETE

The entire autonomous repair loop is bounded by a Controller-owned hard limit.

---

## 4. Audit completes before repair

A Task Audit MUST NOT terminate merely because the Auditor discovers the first
blocking Requirement.

The Auditor should continue the current Audit Cycle and evaluate the full
applicable Requirement set.

For example:

    REQ-A confirmed_gap
    REQ-B verified
    REQ-C confirmed_gap
    REQ-D insufficient_evidence

should produce one completed Audit Cycle before repair begins.

The Controller then generates one repair request containing all blocking
Requirements.

This avoids an inefficient sequence such as:

    find A
    repair A
    re-audit
    find B
    repair B
    re-audit
    find C

when A, B, and C could have been identified during the same independent audit.

---

## 5. Blocking automated Requirement states

For:

    Required: yes

the following automated verdicts block task completion and enter the repair
path:

    confirmed_gap
    insufficient_evidence

`confirmed_gap` means current valid Evidence demonstrates that the
implementation does not satisfy the Requirement.

`insufficient_evidence` means a confirmed implementation violation has not
necessarily been established, but the current system still cannot prove the
Requirement satisfies the Verified Gate.

Protocol version 0.1 sends both outcomes through the same repair continuation
mechanism.

---

## 6. Repair does not necessarily mean product-code modification

A repair request means:

    eliminate the blocking Requirement state

It does not mean:

    product code must always change

For an insufficient-evidence blocker, Development may discover that the correct
action is to:

- complete a missing integration path;
- improve runtime observability;
- repair the test environment;
- correct a test that contradicts the authoritative Requirement;
- add a required verification path;
- fix product implementation;
- or make no product-code change while resolving a genuine verification
  deficiency.

The next independent Task Audit determines whether the blocker was actually
resolved.

---

## 7. Manual pending is not a repair condition

For a Requirement using:

    Verification: manual

a pending human decision does not imply a product defect.

Therefore:

    human_status = pending

does not enter the repair loop.

It enters human verification only after automated blocking Requirements have
been cleared.

---

## 8. Human verification occurs after automated blockers are cleared

The Controller should not ask the human to perform final manual acceptance while
required automated Requirements still contain blockers.

The ordering is:

    Task Audit
        ↓
    required automated blockers exist?
        ├── yes → Repair
        └── no
              ↓
        required manual/hybrid verification pending?
              ├── yes → Human verification
              └── no  → TASK_COMPLETE

This keeps automated QA responsibility inside the autonomous system rather than
using the human as an early substitute for Task Audit.

---

# Part I — repair-request.json

## 9. Purpose of repair-request.json

`repair-request.json` is a Controller-owned bridge between a failed Task Audit
or rejected human verification and the Development Agent.

It tells Development:

    Which required Requirements still block completion?
    What kind of blocker was observed?
    Which Checks and Evidence should be inspected?

It does not tell Development how to repair the implementation.

It is not a replacement PLAN.

---

## 10. No separate Repair Planner Agent

Protocol version 0.1 does not introduce:

    Repair Planner Agent

The existing Development Agent remains responsible for planning repair work.

This avoids creating a second planning authority and reuses the mature
Development / Verifier / Stage Finalizer loop already present in the
Orchestrator.

---

## 11. No repair-plan.json

Protocol version 0.1 does not introduce a separate:

    repair-plan.json

Repair work is represented through a new revision of the existing:

    PLAN.json

The repair request is an input to PLAN revision.

The PLAN remains the authoritative Development execution plan.

---

## 12. repair-request.json baseline schema

Conceptual example:

    {
      "schema_version": 1,
      "repair_request_id": "RRQ-000001",
      "task_id": "example-task",
      "repair_round": 1,
      "requirement_revision_id": "REQREV-000001",
      "source_project_snapshot_id": "SNAP-000008",
      "source_audit_cycle": 1,
      "source_audit_result": "audit/cycle-001/audit-result.json",
      "blocking_requirements": [
        {
          "requirement_id": "REQ-017",
          "blocker_type": "confirmed_gap",
          "source": "task_auditor",
          "check_ids": [
            "CHK-000031"
          ],
          "evidence_ids": [
            "EVID-000090"
          ]
        },
        {
          "requirement_id": "REQ-025",
          "blocker_type": "insufficient_evidence",
          "source": "task_auditor",
          "check_ids": [
            "CHK-000055"
          ],
          "evidence_ids": [
            "EVID-000120"
          ]
        },
        {
          "requirement_id": "UI-014",
          "blocker_type": "human_rejected",
          "source": "human",
          "check_ids": [],
          "evidence_ids": [
            "EVID-000201"
          ]
        }
      ],
      "policy": {
        "full_reaudit_after_repair": true
      }
    }

---

## 13. Controller-owned repair request ID

Repair request IDs use a Controller-owned namespace such as:

    RRQ-000001
    RRQ-000002

The Controller assigns the authoritative ID.

The Development Agent does not create or rewrite the persisted repair request.

---

## 14. blocker_type

Initial allowed blocker types are:

    confirmed_gap
    insufficient_evidence
    human_rejected

The repair protocol deliberately avoids speculative root-cause classifications
such as:

    implementation_bug
    integration_bug
    test_bug
    UI_bug
    configuration_bug

Root-cause analysis belongs to Development.

The repair request records what is known from authoritative verification state.

---

## 15. source

Initial allowed source values are:

    task_auditor
    human

A Task-level repair request is not created merely because a Development Agent or
External Verifier claims that something failed.

External Verifier facts may contribute Evidence.

Task-level blocking authority comes through Task Auditor verdicts or explicit
human rejection.

---

## 16. Requirement semantics are not copied into repair-request.json

repair-request.json must not duplicate:

- Requirement prose;
- Acceptance prose;
- Failure Behavior prose;
- model-generated Requirement summaries;
- Auditor-generated replacement behavior descriptions.

The repair request references:

    requirement_id
    check_ids
    evidence_ids

The Development Agent must read the corresponding frozen authoritative
Requirement directly.

The authority relationship is:

    Authoritative Requirement
    -> defines what must be satisfied

    Audit / Human Evidence
    -> explains what was observed to be wrong or insufficient

Evidence does not replace the Requirement.

---

## 17. Development repair context

A Development repair session may receive substantially more information than an
independent Auditor session.

It may receive:

- the current Development worktree;
- authoritative frozen Requirements;
- repair-request.json;
- referenced Check Results;
- referenced Evidence;
- current PLAN.json;
- relevant HANDOFF and Development history;
- existing tests;
- normal Development tools.

Strong information isolation is required for independent auditing.

It is not required for the Development Agent that is explicitly repairing known
problems.

---

# Part II — PLAN revision

## 18. Repair reuses the existing PLAN

After receiving repair-request.json, the Development Agent creates a new PLAN
revision containing supplemental repair stages.

The existing PLAN infrastructure remains responsible for:

- stage ordering;
- stage execution;
- External Verification;
- Stage Finalization;
- persistent progress;
- recovery.

Task Audit does not replace the existing stage-level Development loop.

---

## 19. Completed historical stages are not reopened

A previously completed Stage remains historically completed.

For example:

    PLAN revision 1

    stage-001 completed
    ...
    stage-008 completed

If Task Audit later finds that a Requirement is still unsatisfied, the
Controller must not rewrite:

    stage-004 completed

into:

    stage-004 pending

Instead:

    PLAN revision 2

adds new repair work such as:

    stage-009 pending
    stage-010 pending

This preserves the distinction:

    the Stage was locally completed

versus:

    the overall Task Requirement was not yet satisfied

and reinforces:

    PLAN_COMPLETE != TASK_COMPLETE

---

## 20. repair_for Stage metadata

Supplemental repair stages should declare which blocking Requirements they are
intended to address.

Conceptually:

    {
      "stage_id": "stage-009",
      "repair_for": [
        "REQ-017",
        "REQ-020"
      ]
    }

`repair_for` is structural coverage metadata.

It does not claim that the Requirement has been successfully repaired.

Only a later independent Task Audit can establish that.

---

## 21. Repair PLAN coverage validation

Before accepting a repair PLAN revision, the Controller mechanically compares:

    repair-request.json blocking_requirements

against:

    repair_for references across newly added repair stages

Every blocking Requirement must be covered by at least one new repair stage.

Example repair request:

    REQ-A
    REQ-B
    REQ-C

Example proposed repair stages:

    stage-009 -> REQ-A, REQ-B
    stage-010 -> REQ-B

The Controller detects:

    REQ-C uncovered

and rejects the candidate PLAN revision.

A structured error may conceptually be:

    {
      "status": "invalid",
      "errors": [
        {
          "type": "uncovered_repair_requirement",
          "requirement_id": "REQ-C"
        }
      ]
    }

The Development Agent decides how to repair.

The Controller ensures nothing blocking is silently omitted.

---

## 22. One Stage may address multiple Requirements

There is no rule:

    one Requirement = one Stage

Several blocking Requirements may share one root cause.

The Development Agent may group them into one repair stage when appropriate.

For example:

    stage-009
    repair_for:
      REQ-A
      REQ-B
      REQ-C

may be appropriate when one integration defect caused all three Requirement
failures.

---

## 23. Multiple Stages may address one Requirement

A complex Requirement may also require several stages.

For example:

    stage-009 -> REQ-A
    stage-010 -> REQ-A
    stage-011 -> REQ-A, REQ-B

The repair coverage rule only requires that no blocking Requirement is omitted.

It does not force a particular decomposition strategy.

---

# Part III — Re-audit

## 24. Repair produces a new project snapshot

After all newly added repair stages reach local PLAN completion, the Controller
creates a new stable project snapshot.

The new snapshot receives a new:

    project_snapshot_id

Evidence from the previous snapshot remains historical.

It does not automatically verify the repaired snapshot.

---

## 25. Repair always triggers a new full Task Audit in version 0.1

The initial implementation does not perform selective re-audit of only the
Requirements that failed previously.

The flow is:

    repair
        ↓
    PLAN_COMPLETE
        ↓
    new project snapshot
        ↓
    new full Task Audit

All applicable Requirements are independently audited again.

Correctness is prioritized over audit-cost optimization in version 0.1.

---

## 26. Fresh Auditor context after repair

The new Audit Cycle starts with a fresh Auditor context.

Phase A and Phase B do not initially receive previous Audit Cycle findings.

The new Auditor therefore does not begin with:

    REQ-A failed last time
    REQ-B was previously verified

as anchors.

The previous Audit Cycle remains persisted as historical data for Controller and
human analysis.

---

## 27. Developer sees previous blockers; new Auditor does not

The information policy intentionally differs by role.

Repair Development receives:

    previous blockers
    previous Evidence
    previous Check Results

because its job is to repair them.

The next independent Auditor does not receive previous verdicts during its
independent phases because its job is to re-evaluate the new snapshot without
anchoring.

---

# Part IV — Human verification

## 28. Required human verification

Human verification blocks completion only for Requirements where:

    Required: yes

and:

    Verification: manual

or:

    Verification: hybrid

Optional manual Requirements do not force the user to perform final acceptance
before TASK_COMPLETE.

---

## 29. Hybrid Requirement ordering

For:

    Verification: hybrid

the automated side must first pass Task Audit.

Conceptually:

    automated_status = verified
    human_status = pending
    final_status = pending

Only then does the Controller request human acceptance.

---

## 30. Human rejection

If the human rejects a required manual or hybrid Requirement:

    human_status = rejected

the Controller persists Human Evidence and enters:

    REPAIR_REQUIRED

The resulting repair request contains:

    blocker_type = human_rejected
    source = human

Implementation ruling: `RepairBlockerType` includes `human_rejected` and
`RepairBlockerSource` includes `human`
(`src/long_agent_orchestrator/repair_request.py`). When a required manual or
hybrid Requirement has `human_status = rejected`, the Controller builds the
repair blocker with the Human rejection Evidence IDs bound to it.

The Development Agent receives the Human Evidence together with the
authoritative Requirement.

---

## 31. Human Evidence is snapshot-specific

Human Evidence is bound to:

- Requirement ID;
- requirement revision;
- project snapshot.

If repair changes the project snapshot, previous Human acceptance does not
automatically verify the new snapshot.

For version 0.1:

    new project snapshot
    -> required human verification returns to pending

when the Requirement requires human verification.

The initial design intentionally does not perform impact-based Human Evidence
reuse.

---

## 32. Human verification is deferred while automated blockers remain

Suppose one Audit Cycle produces:

    REQ-A automated verified
    REQ-B confirmed_gap
    REQ-C manual pending

The Controller must not immediately ask the human to verify REQ-C.

It first repairs REQ-B.

After a later full Task Audit clears all required automated blockers, the
Controller may enter:

    AWAITING_HUMAN_VERIFICATION

This minimizes repeated human testing against known-incomplete snapshots.

---

# Part V — Non-required Requirements

## 33. Non-required findings

For:

    Required: no

a:

    confirmed_gap
    insufficient_evidence
    human pending

does not block TASK_COMPLETE.

Such findings remain visible in Audit results and final reporting.

By default they are not included in repair-request.json.

This preserves the semantic meaning of:

    Required: no

Optional work may be addressed separately, but it does not participate in the
mandatory repair loop unless future policy explicitly requests it.

---

# Part VI — Repair-round accounting

## 34. repair_round

The Controller maintains a repair-round counter.

Initial state:

    repair_round = 0

When a completed Task Audit or Human rejection causes the system to begin an
actual Development repair:

    repair_round += 1

The counter represents real autonomous repair rounds.

---

## 35. What does not increment repair_round

The following do not consume a repair round:

- malformed Auditor JSON repair;
- Phase A protocol correction;
- audit-result protocol correction;
- temporary browser failure retry;
- test-infrastructure retry;
- Auditor process recovery;
- Stage process recovery;
- human verification itself.

These represent protocol, execution, or recovery events rather than a new
Development repair cycle.

---

## 36. Audit Cycle and repair_round are independent counters

Audit Cycle number and repair_round usually evolve in a pattern such as:

    Audit 1
    Repair 1
    Audit 2
    Repair 2
    Audit 3

However, the architecture does not define:

    audit_cycle = repair_round + 1

as a persistent invariant.

Audit retries, Requirement revisions, human verification, interrupted runs, and
future workflow extensions may cause the counters to diverge.

The Controller therefore maintains them independently.

---

# Part VII — Termination

## 37. Autonomous repair hard limit

The autonomous Audit -> Repair -> Re-Audit loop MUST have a Controller-owned
hard limit.

Conceptual configuration:

    max_audit_repair_rounds

The exact default value is intentionally not fixed by this design document.

The limit must be finite and configurable.

The Development Agent and Task Auditor cannot extend it by model judgment.

---

## 38. Example hard-limit behavior

If:

    max_audit_repair_rounds = 2

a valid sequence is:

    Audit 1
        ↓
    Repair 1
        ↓
    Audit 2
        ↓
    Repair 2
        ↓
    Audit 3

If Audit 3 still contains a required blocking Requirement, the Controller does
not begin Repair 3.

It enters:

    HUMAN_REQUIRED

---

## 39. Protocol retry budgets are separate

Protocol repair budgets are independent from autonomous Development repair
rounds.

Examples include:

    max_phase_a_protocol_repairs
    max_audit_result_protocol_repairs

The exact values are implementation policy and are not fixed here.

Repeated inability to produce protocol-valid Auditor output does not consume
product repair rounds.

---

## 40. Verification-tool and environment recovery is separate

Failures such as:

- browser launch failure;
- temporary service startup failure;
- command timeout;
- transient verification infrastructure failure;

belong to execution and recovery policy.

They do not automatically consume a Development repair round.

Existing Orchestrator recovery mechanisms should be reused where appropriate.

Persistent inability to provide required verification capability may eventually
cause:

    HUMAN_REQUIRED

with an explicit reason.

---

## 41. No-progress detection is deferred

Version 0.1 does not attempt to automatically terminate early because the same
Requirement IDs remain blocked across several Audit Cycles.

The same Requirement may have:

- a different underlying defect;
- improved from confirmed_gap to insufficient_evidence;
- new stronger Evidence;
- a partially repaired integration path.

The initial architecture therefore relies on the deterministic hard repair limit.

More sophisticated progress detection may be added later using real benchmark
data.

---

# Part VIII — HUMAN_REQUIRED

## 42. Meaning of HUMAN_REQUIRED

`HUMAN_REQUIRED` is a Controller macro state.

It means:

    the autonomous loop cannot reliably continue without human intervention

It does not automatically mean:

    the Task has failed

and it does not automatically mean:

    a Requirement is impossible to satisfy

The reason for escalation must be structured.

---

## 43. human_required_reason

Initial reason codes are:

    repair_limit_reached
    audit_protocol_failed
    verification_environment_unavailable
    requirement_revision_required
    human_decision_required
    development_blocked

Free-form details may accompany the code.

The reason code itself must remain structured.

---

## 44. repair_limit_reached

Use when:

- the configured autonomous repair-round limit has been reached;
- one or more Required Requirements still block completion.

The Controller must not silently start another autonomous repair round.

---

## 45. audit_protocol_failed

Use when the Task Auditor repeatedly fails to produce protocol-valid structured
artifacts within the configured protocol-repair budget.

Examples:

- structurally invalid audit plan after allowed corrections;
- structurally invalid final Audit Result after allowed corrections.

This is an Auditor/protocol failure.

It must not be misreported as a product Requirement failure.

---

## 46. verification_environment_unavailable

Use when a Required Requirement cannot be reliably verified because a necessary
verification environment or capability remains unavailable after normal
recovery attempts.

Examples may include:

- required browser environment unavailable;
- required hardware unavailable;
- mandatory runtime service cannot be exercised;
- required external verification system is persistently inaccessible.

---

## 47. requirement_revision_required

Use when autonomous completion would require modifying the authoritative
Requirement itself.

Autonomous Agents do not have authority to change Requirement semantics.

The task pauses for explicit human requirement revision.

---

## 48. human_decision_required

Use when implementation cannot continue reliably without a human product or
policy choice that is not already determined by the authoritative Requirement.

The Agent must not silently invent a new product requirement to escape the
decision.

---

## 49. development_blocked

Use for external Development blockers that autonomous recovery cannot resolve.

Examples may include:

- missing required credentials;
- inaccessible mandatory external resources;
- missing physical hardware;
- unavailable proprietary dependency.

The reason detail should identify the concrete blocker.

---

# Part IX — Macro state machine

## 50. Core macro states

The vNext task-level controller should conceptually distinguish at least:

    DEVELOPING
    PLAN_COMPLETE
    AUDITING
    REPAIR_REQUIRED
    AWAITING_HUMAN_VERIFICATION
    HUMAN_REQUIRED
    TASK_COMPLETE

These are task-level states.

They do not replace lower-level stage and recovery states.

---

## 51. DEVELOPING

The existing autonomous Development engine is active.

This includes:

- Development Agent;
- External Verifier;
- Stage Finalizer;
- PLAN progression;
- normal Development recovery.

---

## 52. PLAN_COMPLETE

All stages in the current PLAN revision have reached local completion.

This state means:

    development plan currently exhausted

It does not mean:

    task requirements verified

The next normal action is Task Audit.

---

## 53. AUDITING

The Controller has frozen the audited project snapshot and the independent Task
Auditor is evaluating the Requirement set.

Development that would mutate the audited snapshot is suspended.

---

## 54. REPAIR_REQUIRED

At least one Required Requirement blocks completion through:

    confirmed_gap
    insufficient_evidence
    human_rejected

and autonomous repair remains allowed.

The Controller creates repair-request.json and transitions back into
Development through a new PLAN revision.

This state may be short-lived and need not require human interaction.

---

## 55. AWAITING_HUMAN_VERIFICATION

All required automated verification obligations are satisfied for the current
snapshot, but one or more required manual/hybrid Requirements still require
human acceptance.

Development does not automatically continue unless human verification rejects a
Requirement.

---

## 56. HUMAN_REQUIRED

The autonomous loop cannot reliably proceed under current policy.

The state must carry a structured:

    human_required_reason

and relevant supporting context.

---

## 57. TASK_COMPLETE

TASK_COMPLETE is permitted only when every Requirement where:

    Required: yes

has:

    final_status = verified

No PLAN-completion claim, test-suite count, Development summary, or general
Auditor prose may substitute for this rule.

---

# Part X — Controller decision order

## 58. Post-Audit decision order

After a protocol-valid full Task Audit completes, the Controller should
conceptually evaluate:

    1. Are any Required automated/hybrid Requirements blocked?
       yes -> REPAIR_REQUIRED or HUMAN_REQUIRED if repair limit reached

    2. Are all Required automated obligations verified?
       no -> do not request final Human verification

    3. Are Required manual/hybrid human obligations pending?
       yes -> AWAITING_HUMAN_VERIFICATION

    4. Are all Required Requirements final_status = verified?
       yes -> TASK_COMPLETE

This order prevents manual acceptance from hiding unresolved automated failures.

---

## 59. Post-Human-verification decision order

After human verification:

    any Required human rejection?
        yes
        -> REPAIR_REQUIRED
           or HUMAN_REQUIRED if repair limit reached

    all Required final_status verified?
        yes
        -> TASK_COMPLETE

A human rejection becomes structured Human Evidence before repair begins.

---

# Part XI — Authority and persistence

## 60. Controller owns repair-loop state

The Controller owns:

- repair_request_id;
- repair_round;
- macro task state;
- hard repair-limit enforcement;
- repair-request persistence;
- PLAN repair-coverage validation;
- transition into HUMAN_REQUIRED;
- TASK_COMPLETE calculation.

Models may propose plans and verdicts.

Models do not own these state transitions.

---

## 61. repair-request.json is immutable

A persisted repair-request.json represents the blockers that caused one specific
Development repair round.

It is bound to:

- one Requirement revision;
- one source project snapshot;
- one source Audit Cycle;
- one repair round.

It is not rewritten after Development begins.

Later blockers produce a new repair request.

---

## 62. Atomic persistence

repair-request.json follows the same runtime JSON persistence requirements as
other authoritative Controller-owned JSON artifacts:

    write temporary file
        ↓
    validate
        ↓
    flush / fsync where appropriate
        ↓
    atomic replace

A partial write must not become authoritative runtime state.

---

# Part XII — Confirmed invariants

## 63. Audit-repair invariants

Protocol version 0.1 establishes these invariants:

1. Task Audit completes the applicable Requirement set before repair begins.
2. Required `confirmed_gap` triggers repair while repair budget remains.
3. Required `insufficient_evidence` also enters repair in version 0.1.
4. Pending manual verification is not itself a repair condition.
5. Final human verification is deferred until required automated blockers are
   cleared.
6. Human rejection of a Required Requirement triggers repair.
7. No separate Repair Planner Agent is introduced.
8. No separate repair-plan.json is introduced.
9. Repair uses a new revision of the existing PLAN.json.
10. Controller generates repair-request.json.
11. repair-request.json does not duplicate authoritative Requirement semantics.
12. Completed historical Stages are not reopened or rewritten.
13. Every blocking Requirement must be covered by at least one new repair Stage.
14. Development decides how blocking Requirements are grouped into repair
    Stages.
15. Repair produces a new project snapshot.
16. Repair is followed by a fresh full Task Audit in version 0.1.
17. The next independent Auditor does not receive previous Audit verdicts during
    its independent phases.
18. Previous Human Evidence does not automatically verify a new project
    snapshot.
19. Non-required findings do not block TASK_COMPLETE by default.
20. Audit Cycle and repair_round are independent counters.
21. Product repair rounds, Auditor protocol retries, and execution recovery have
    separate budgets.
22. The autonomous repair loop has a finite Controller-owned hard limit.
23. Reaching that hard limit with Required blockers enters HUMAN_REQUIRED.
24. HUMAN_REQUIRED is distinct from task failure.
25. TASK_COMPLETE requires every Required Requirement to have
    `final_status = verified`.

---

## 64. Design intentionally left for implementation planning

The core Audit -> Repair -> Re-Audit architecture is now defined.

The following implementation-level topics remain:

1. exact JSON Schema file for repair-request.json;
2. exact PLAN.json schema changes for `repair_for`;
3. exact default autonomous repair-round limit;
   Implementation ruling (Phase 2): `DEFAULT_MAX_AUDIT_REPAIR_ROUNDS = 3`,
   configured per task at `autonomous-start` via
   `--max-audit-repair-rounds`, persisted in `autonomous-state.json`.
   `max_audit_repair_rounds = N` allows exactly N real repair rounds; a
   still-blocking audit after round N enters
   HUMAN_REQUIRED(repair_limit_reached). Resume cannot raise a persisted
   budget.
4. exact protocol-repair retry defaults;
   Implementation ruling (Phase 2):
   `DEFAULT_MAX_PHASE_A_PROTOCOL_REPAIRS = 2` and
   `DEFAULT_MAX_AUDIT_RESULT_PROTOCOL_REPAIRS = 2` (initial candidate plus
   at most 2 corrections per Audit Cycle per surface). Accounting is
   durable per Audit Cycle in `audit/cycle-NNN/protocol-corrections.json`.
   Exhaustion enters HUMAN_REQUIRED(audit_protocol_failed).
5. exact HUMAN_REQUIRED persisted-state schema;
   Implementation ruling (Phase 2): `AutonomousState.status =
   "human_required"` plus structured `human_required_reason` (authority),
   optional `human_required_detail`, and `human_required_at`, persisted
   atomically in `autonomous-state.json`. `autonomous-resume` fails closed
   on this status; no automatic recovery protocol exists in this version.
6. exact human-verification CLI/interface;
7. exact recovery behavior while in AUDITING or REPAIR_REQUIRED;
   Implementation ruling (architecture follow-up item 3.7, 2026-08-26):
   AUDITING and REPAIR_REQUIRED stay task-level conceptual states
   represented through existing status/last_stage_result combinations;
   they gain no dedicated persistent status, counters, or recovery
   budgets. While AUDITING, the Project Snapshot is frozen and
   snapshot-mutating Development is paused, so Development-stage
   recovery accounting (local recovery chains, per-stage totals) does
   not apply in this state; the only in-state recovery line is Auditor
   protocol repair (bounded per-surface budgets), which fails closed to
   HUMAN_REQUIRED(audit_protocol_failed) on exhaustion and never
   consumes repair_round (§35). While REPAIR_REQUIRED, the state is
   short-lived and resolves through the repair transaction (Repair
   Request → new PLAN revision → back to Development); transaction
   failures fail closed through existing reconciliation without silent
   retry; a repair_round is consumed only when the transaction commits;
   round exhaustion fails closed to HUMAN_REQUIRED(repair_limit_reached).
   Recovery accounting resumes in the Development domain once
   Development restarts. This ruling adds no routing authority, no
   timeout semantics, and no model participation.
8. exact project/worktree fingerprint algorithm;
9. persistence migration from the current autonomous-state format;
10. backward compatibility for tasks without authoritative Requirement files;
11. exact Skill/MCP loading mechanism;
    Implementation ruling (architecture follow-up item 3.7, 2026-08-26):
    the Controller deliberately implements no Skill/MCP loading of its
    own. Skills are never loaded, enumerated, or injected by the
    Controller (Skill availability is a Claude Code host concern); the
    mechanical boundary holds that neither a Skill nor a Tool grants
    verified status and Skills never replace authoritative
    Requirements. The Controller supplies no MCP configuration to any
    invocation; MCP availability is observed read-only before each
    logical Claude invocation (sanitized capability snapshot, rotating
    current/previous), probe failure never interrupts the task and is
    not proof of absence. Mechanical exclusion surfaces stay unchanged:
    the Phase A audit invocation runs a zero-tool surface and skips the
    capability probe; the Phase B Auditor runs in a Controller-owned
    workspace with safe_mode so the product repository's CLAUDE.md,
    skills, plugins, hooks, MCP configuration, and custom agents are
    never loaded; the structured finalizer forbids MCP tools. Any
    future loading/configuration mechanism requires an explicit
    protocol version change and must preserve these surfaces and
    boundaries.
12. mutable external-reference freezing policy.
   Resolved (architecture follow-up item 3.2, 2026-08-26): URL-class
   external references are display-only context — never fetched,
   frozen, or drift-tracked; Requirement authority lives only in
   frozen repository files; URL-derived claims are never verified
   Evidence (`docs/task-auditor-protocol.md` §10).

These should be resolved during staged implementation design rather than by
expanding the core architecture further.

---

## 65. Requirement source drift fails closed (Phase 3B ruling)

The explicitly activated Requirement Revision is the sole semantic authority
for a vNext task. The repository source files frozen into that revision
remain the human-declared Requirement source, so any change to them during
the task lifecycle is handled mechanically:

    ACTIVE REVISION SOURCE SNAPSHOT
        !=
    CURRENT AUTHORITATIVE SOURCE BYTES
        ->
    REQUIREMENT SOURCE DRIFT
        ->
    durable HUMAN_REQUIRED
    reason = requirement_revision_required

Drift comparison uses exact source content and repository-relative path
identity only. Filesystem metadata (mtime, inode), git status, and commit
hashes never contribute to the decision.

On drift the Controller does not reinterpret the changed bytes, does not
create or activate a new Requirement Revision, does not modify
`active.json` or Requirement State, and does not run Development, Auditor,
Repair, or Completion Authority. The structured detail names the drift type
(`modified`, `missing`, `not_regular_file`, `path_escape`) and the
repository-relative source path(s); it never contains Requirement content.

The guard is enforced at the authoritative Controller continuation
boundaries:

- autonomous-start before the first Development invocation;
- every explicit autonomous-resume entry;
- the continuous graph waiting-input resolution node;
- Development stage entry and the post-Development outcome boundary;
- the completion-audit entry shared by both entry paths;
- the recovery continuation entry;
- immediately before final Completion Authority (TASK_COMPLETE).

Authority corruption stays distinct from source drift: a malformed
`active.json` pointer or a broken frozen revision keeps the existing
blocked `requirement_revision_invalid` semantics and is never reported as
ordinary source drift.

Creating the next Requirement Revision remains explicit human intent. This
version provides no automatic revision creation and no revision-update
workflow: after HUMAN_REQUIRED(requirement_revision_required) the task
requires explicit human handling (restore/freeze the authoritative sources
and restart the task, or a future explicit revision command).
