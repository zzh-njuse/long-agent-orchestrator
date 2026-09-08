# Task Audit Runtime Foundation

## Purpose

This document records the implemented foundation for independent whole-task
auditing in long-agent-orchestrator.

It is the handoff point between:

- Phase 1: authoritative Requirement foundations;
- Phase 2: audit runtime identity and state foundations;
- Phase 3: Independent Task Auditor execution.

The repository, not conversation history, is the source of truth for this
architecture.

The central problem this work addresses is false task completion.

The previous autonomous workflow could reach:

    Development Agent
        ↓
    implementation
        ↓
    tests written from the same interpretation
        ↓
    External Verification
        ↓
    Stage Finalizer
        ↓
    PLAN complete
        ↓
    Completion Audit
        ↓
    task_complete

This is insufficient because the Developer, tests, and finalization path can
share the same misunderstanding of the original requirement.

Therefore:

    PLAN_COMPLETE != TASK_COMPLETE

The vNext architecture introduces an independent Requirement-based Task Audit
before final task completion authority is eventually granted.

Phase 1 and Phase 2 implement the runtime foundation for that future audit.

Legacy tasks (no explicitly activated Requirement Revision) keep the existing
`task_complete` completion path unchanged. For vNext tasks started with
explicitly declared authoritative Requirement files, the legacy
`task_complete` authority is mechanically closed: Development and
structured-finalizer completion claims are PLAN-completion candidates only,
and final completion is granted exclusively by the Controller completion
chain below.

---

## Architectural Principles

### Requirements are authoritative

Human-confirmed authoritative Requirement Markdown is the semantic source of
truth.

The Controller may:

- validate its structure;
- freeze exact bytes;
- generate stable clause references;
- hash the frozen Requirement set;
- bind runtime artifacts to a frozen Requirement Revision.

The Controller must not reinterpret or rewrite Requirement meaning.

### Requirement activation is explicit

Creating a Requirement Revision does not make it active.

The Controller must never infer the active revision from:

- the highest REQREV number;
- the newest timestamp;
- filesystem modification time;
- the most recently created revision.

Activation requires an explicit operation.

This prevents an unconfirmed Requirement revision from silently changing the
meaning of an autonomous task.

The production surface for this explicit operation is the vNext
authoritative-requirement start: the human supplies one or more
repository-relative Requirement files to `autonomous-start
(--requirement-file)`. The Controller interprets that as explicit human
start intent, validates the Requirement Contract, creates the immutable
revision, and immediately activates it before Development begins.

"Freezing at task start" and "activation must be explicit" therefore
describe the same mechanical sequence: the human declares the files once at
start, and the Controller performs create → explicit activate. The
Controller never selects an active revision by inference afterwards.

### Audit identity is mechanical

A whole-task audit is mechanically identified by:

    Requirement Revision
        +
    Project Snapshot
        +
    Audit Cycle

These three values form the audit context.

### Evidence is immutable

Evidence records describe observations against a specific Requirement,
Requirement Revision, Project Snapshot, and audit cycle.

Evidence is never rewritten merely because the current task state changes.

Whether old Evidence is current or stale is derived from context rather than
stored as a mutable field inside the Evidence record.

### Final verification state is derived

Requirement final status cannot be independently authored.

It is mechanically derived from the Requirement verification mode and the
current automated and human statuses.

### Legacy tasks remain compatible

Tasks without an explicitly activated Requirement Revision continue through
the existing completion-audit path.

The vNext audit runtime does not force old tasks to contain Requirement
artifacts.

### Migration is incremental

Phase 1 and Phase 2 deliberately do not replace existing completion semantics.

The new architecture first establishes:

- authoritative Requirement identity;
- Project Snapshot identity;
- Evidence storage;
- Requirement verification state;
- audit-cycle identity;
- a safe integration seam.

The future Task Auditor can then be introduced without rewriting the whole
autonomous runtime at once.

---

## Authoritative Requirement Contract

Implemented by:

    src/long_agent_orchestrator/requirement_contract_runtime.py

Design documentation:

    docs/requirement-contract.md

The recommended Requirement document structure is:

    # Authoritative Requirements

    ## Goal
    ## Scope
    ## Out of Scope
    ## Definitions
    ## Global Requirements
    ## Functional Requirements
    ## Non-functional Requirements
    ## References

Each Requirement block uses:

    ### <ID> — <Title>

    Required: yes | no
    Verification: auto | manual | hybrid

    Requirement:
    <independently judgeable behavior>

    Preconditions:
    - optional

    Acceptance:
    - optional

    Failure Behavior:
    - optional

    Verification Constraints:
    - optional

    References:
    - optional

    Notes:
    - optional non-normative text

Mandatory fields are:

- ID;
- Required;
- Verification;
- Requirement.

Mechanical clause references are generated as:

- REQ;
- PRE-1, PRE-2, ...;
- ACC-1, ACC-2, ...;
- FAIL-1, FAIL-2, ...;
- VC-1, VC-2, ....

References and Notes are not normative clause references.

The parser performs structural validation only. It does not generate a
normalized semantic rewrite of the Requirement.

---

## Requirement Revision

Implemented by:

    src/long_agent_orchestrator/requirement_revision.py

A Requirement Revision freezes the exact bytes of an explicitly supplied set
of authoritative Requirement Markdown files.

Runtime layout:

    <task_directory>/
    └── requirements/
        ├── REQREV-000001/
        │   ├── manifest.json
        │   └── files/
        │       └── <repository-relative Requirement files>
        ├── REQREV-000002/
        │   └── ...
        └── active.json

A frozen revision is immutable.

The revision manifest records:

- schema version;
- requirement_revision_id;
- creation time;
- Requirement-set fingerprint;
- source file identities;
- frozen file identities;
- per-file fingerprints.

The Requirement-set fingerprint is deterministic and independent of supplied
source ordering.

Frozen Requirement files are integrity-checked when loaded.

A revision is not created automatically when the original source Markdown
changes.

Creating a new revision must be an explicit operation.

---

## Active Requirement Revision

Implemented by:

    src/long_agent_orchestrator/audit_runtime.py

The active Requirement pointer is:

    <task_directory>/requirements/active.json

It contains only Controller-owned activation metadata, including:

- schema version;
- requirement_revision_id;
- activated_at.

Activation performs an integrity check of the referenced frozen Requirement
Revision before updating the pointer.

Important invariant:

    REQREV-000001 exists
    REQREV-000002 exists
    active.json absent

does not imply that REQREV-000002 is active.

No revision is active until explicitly activated.

Another important invariant:

    active.json exists but is malformed

is an error.

It must not silently fall back to legacy behavior.

This is fail-closed behavior.

---

## Runtime JSON Foundation

Implemented by:

    src/long_agent_orchestrator/runtime_json.py

This provides shared strict JSON runtime persistence.

Important behaviors include:

- UTF-8 JSON;
- top-level JSON object validation;
- deterministic indentation;
- final newline;
- temporary file write;
- flush;
- fsync;
- atomic replace.

This module is intentionally small and generic.

Existing older persistence code was not globally refactored to use it during
Phase 1.

---

## Project Snapshot

Implemented by:

    src/long_agent_orchestrator/project_snapshot.py

Design documentation:

    docs/requirement-state-and-evidence.md

A Project Snapshot represents the actual auditable Git worktree presented to a
future Task Auditor.

The snapshot includes:

- current Git HEAD identity;
- all tracked worktree files;
- staged and unstaged tracked paths as represented by current worktree bytes;
- untracked non-ignored files reported by Git;
- symlink target text.

File discovery is based on the equivalent of:

    git ls-files -z
    git ls-files --others --exclude-standard -z

Development and Controller control-plane paths are excluded by the
centralized Audit Product View exclusion policy
(`src/long_agent_orchestrator/audit_product_view_exclusion.py`):

- `.agent` — Controller-owned runtime state;
- `docs/agent` — the Development control plane defined by the structured
  stage protocol (TASK.md, PLAN.json, HANDOFF.md, DECISIONS.md,
  STAGE_RESULT.json, and similar control documents).

Matching is deterministic and full-path-component based, so similarly named
product paths such as `docs/agent-guide.md` remain visible, while every
nested child of an excluded directory is excluded. A symlink whose literal
target normalizes into an excluded path is excluded as well.

Git metadata under .git is not included.

Ignored untracked caches are naturally excluded through Git ignore behavior.

### Regular files

Regular files are fingerprinted with streaming SHA-256.

The implementation does not load an arbitrarily large regular file completely
into memory merely to hash it.

It also verifies relevant file metadata before and after reading to detect
mutation during capture.

### Symlinks

Symlinks are not followed.

The fingerprint is based on the symlink target text.

Changing the external target contents without changing the link target does
not change the Project Snapshot.

Changing the symlink target text does.

### HEAD consistency

Git HEAD is checked before and after worktree capture.

If HEAD changes while the snapshot is being captured, snapshot creation fails.

### Snapshot identity

Project Snapshot identifiers are monotonic:

    SNAP-000001
    SNAP-000002
    ...

The snapshot identifier is separate from the project fingerprint.

Two snapshots may have different SNAP identifiers but the same fingerprint if
the auditable repository state is unchanged.

Runtime layout:

    <task_directory>/
    └── audit/
        └── snapshots/
            ├── SNAP-000001.json
            └── SNAP-000002.json

Snapshot manifests are immutable records.

---

## Evidence Store

Implemented by:

    src/long_agent_orchestrator/evidence_store.py

Evidence represents an observation produced during development, external
verification, task auditing, or human verification.

Evidence identity is task-global:

    EVID-000001
    EVID-000002
    EVID-000003
    ...

EVID numbering does not restart for each audit cycle.

Runtime layout:

    <task_directory>/
    └── audit/
        ├── cycle-001/
        │   └── evidence/
        │       ├── EVID-000001.json
        │       └── EVID-000002.json
        └── cycle-002/
            └── evidence/
                └── EVID-000003.json

Each Evidence record contains:

- schema_version;
- evidence_id;
- audit_cycle;
- requirement_id;
- requirement_revision_id;
- project_snapshot_id;
- producer;
- type;
- result;
- created_at;
- summary;
- details;
- artifacts.

Supported producers are:

- development_agent;
- external_verifier;
- task_auditor;
- human.

Supported Evidence types are:

- static_inspection;
- test_execution;
- runtime_interaction;
- measurement;
- human_observation.

Supported Evidence results are:

- supports;
- contradicts;
- inconclusive;
- execution_error.

Evidence deliberately does not use:

- passed;
- failed;
- verified;
- stale;
- final_status.

Evidence describes what was observed.

It does not decide the final state of the Requirement.

The Evidence Store also deliberately does not verify whether the referenced
Requirement Revision or Project Snapshot is currently active. Cross-artifact
validity belongs to higher Controller integration and gate logic.

---

## Requirement State

Implemented by:

    src/long_agent_orchestrator/requirement_state.py

The current mutable Requirement verification state lives at:

    <task_directory>/
    └── audit/
        └── requirement-state.json

The document is bound to:

- requirement_revision_id;
- project_snapshot_id;
- audit_cycle.

These three values must match the current audit context before the state is
treated as current.

### Automated status

Allowed values:

- pending;
- verified;
- confirmed_gap;
- insufficient_evidence;
- not_required.

### Human status

Allowed values:

- pending;
- verified;
- rejected;
- not_required.

### Final status

Allowed values:

- pending;
- verified;
- blocked.

final_status is mechanically derived.

It cannot be independently authored.

### Auto Requirement

An auto Requirement requires:

    human_status = not_required

Typical transitions are:

    automated pending
        → final pending

    automated verified
        → final verified

    automated confirmed_gap
        → final blocked

    automated insufficient_evidence
        → final blocked

### Manual Requirement

A manual Requirement requires:

    automated_status = not_required

Typical transitions are:

    human pending
        → final pending

    human verified
        → final verified

    human rejected
        → final blocked

### Hybrid Requirement

A hybrid Requirement requires both automated and human verification.

For example:

    automated verified
    human pending
        → final pending

    automated verified
    human verified
        → final verified

    automated confirmed_gap
        → final blocked

    human rejected
        → final blocked

### Required versus optional

Task-level mechanical completion considers only Requirements where:

    Required: yes

An optional Requirement may remain blocked without mechanically blocking all
required Requirements from being complete.

This does not mean optional gaps should be hidden. It means they are
nonblocking by default.

---

## Audit Context

Implemented by:

    src/long_agent_orchestrator/audit_runtime.py

Each independent whole-task audit gets a monotonically increasing audit cycle:

    cycle-001
    cycle-002
    cycle-003
    ...

Each cycle contains an immutable identity record:

    <task_directory>/
    └── audit/
        └── cycle-001/
            └── audit-context.json

The audit context contains only:

- schema_version;
- audit_cycle;
- requirement_revision_id;
- project_snapshot_id;
- created_at.

It deliberately does not contain:

- Requirement prose;
- Developer claims;
- PLAN summaries;
- Auditor verdicts;
- Evidence payloads;
- final_status;
- repair decisions.

Its job is only to answer:

    What frozen Requirements and what project state
    did this audit cycle evaluate?

---

## Audit Runtime Bootstrap

Implemented by:

    src/long_agent_orchestrator/audit_runtime.py

The bootstrap entry point is:

    bootstrap_audit_runtime(...)

If no active Requirement Revision exists:

    bootstrap_audit_runtime(...)
        → None

and no vNext audit runtime artifacts are created.

This is the legacy compatibility path.

If an active Requirement Revision exists, bootstrap performs:

    1. Load active.json.
    2. Integrity-check the active frozen Requirement Revision.
    3. Parse the exact frozen Requirements.
    4. Capture a fresh Project Snapshot.
    5. Allocate a fresh audit cycle.
    6. Build fresh Requirement State.
    7. Persist immutable audit-context.json.
    8. Persist current requirement-state.json.

Each fresh bootstrap creates:

- a new SNAP identifier;
- a new audit cycle;
- fresh Requirement verification state.

Even if repository contents have not changed, a second independent audit still
receives a new SNAP identity and audit-cycle identity.

Earlier snapshots and audit contexts remain immutable history.

---

## Integration into the Existing Autonomous Runtime

> **Round 2 (2026-08-15):** one `autonomous-resume` invocation now
> continues across ALL mechanically-known phase boundaries — Stage ->
> Stage, `plan_exhausted` -> Completion Audit, Audit -> committed Repair
> stages, Repair -> Audit, bounded recovery — until a TRUE operator
> boundary (human decision, hard budget, nonrecoverable state,
> completion). The deterministic continuation policy and its no-progress
> guard are specified in `docs/autonomous-lifecycle.md`.

The initial runtime integration is implemented in:

    src/long_agent_orchestrator/cli.py

The existing PLAN exhaustion behavior remains:

    all PLAN stages complete
        ↓
    last_stage_result = plan_exhausted
        ↓
    autonomous routing
        ↓
    run_completion_audit

The integration seam is inside:

    _run_completion_audit_once(...)

Current flow:

    PLAN_EXHAUSTED
        ↓
    construct CompletionAuditService
        ↓
    bootstrap_audit_runtime(...)
        ↓
    legacy CompletionAuditService.run_once(...)

This ordering means the vNext audit identity exists before the existing
Completion Audit starts.

At the same time, CompletionAuditService itself has not been rewritten.

### Legacy task

For a task without active.json:

    PLAN_EXHAUSTED
        ↓
    bootstrap_audit_runtime(...)
        ↓
    None
        ↓
    existing Completion Audit runs unchanged

### vNext task

For a task with a valid active Requirement Revision:

    PLAN_EXHAUSTED
        ↓
    validate active REQREV
        ↓
    create fresh SNAP
        ↓
    create fresh audit cycle
        ↓
    write audit-context.json
        ↓
    initialize requirement-state.json
        ↓
    existing Completion Audit runs

### Invalid active pointer

For a task where active.json exists but is malformed or references an invalid
frozen revision:

    PLAN_EXHAUSTED
        ↓
    bootstrap fails closed
        ↓
    legacy Completion Audit does not run

This prevents malformed vNext state from silently bypassing Requirement-based
audit foundations.

---

## Current Runtime Artifact Layout

A representative vNext task runtime now looks like:

    <task_directory>/
    ├── autonomous-state.json
    ├── checkpoints.sqlite3
    ├── requirements/
    │   ├── active.json
    │   ├── REQREV-000001/
    │   │   ├── manifest.json
    │   │   └── files/
    │   │       └── ...
    │   └── REQREV-000002/
    │       └── ...
    └── audit/
        ├── snapshots/
        │   ├── SNAP-000001.json
        │   └── SNAP-000002.json
        ├── requirement-state.json
        ├── cycle-001/
        │   ├── audit-context.json
        │   └── evidence/
        │       ├── EVID-000001.json
        │       └── EVID-000002.json
        └── cycle-002/
            ├── audit-context.json
            └── evidence/
                └── EVID-000003.json

The existing LangGraph SQLite checkpoint remains unrelated to the new Task
Audit JSON artifacts.

It must not be removed merely because Task Audit runtime state uses JSON.

---

## Identity Relationships

The core identity chain is:

    Authoritative Requirement Markdown
        ↓ freeze
    REQREV-xxxxxx
        ↓ explicit activate
    active.json
        ↓ enter audit
    audit cycle
        +
    SNAP-xxxxxx
        ↓
    audit-context.json

Evidence then binds to:

    EVID-xxxxxx
        ├─ requirement_id
        ├─ requirement_revision_id
        ├─ project_snapshot_id
        └─ audit_cycle

Requirement State binds to the same:

    requirement-state.json
        ├─ requirement_revision_id
        ├─ project_snapshot_id
        └─ audit_cycle

This allows the future Controller to mechanically reject Evidence or state from
the wrong Requirement revision, project state, or audit cycle.

---

## Immutable and Mutable Runtime Artifacts

### Immutable

The following are historical immutable artifacts:

- Requirement Revision directories;
- frozen Requirement Markdown;
- Requirement Revision manifest;
- Project Snapshot manifests;
- audit-context.json;
- Evidence JSON records.

These records represent facts or identity at a point in time.

### Mutable

The following are current Controller state:

- requirements/active.json;
- audit/requirement-state.json;
- existing autonomous-state.json.

Changing current state must not rewrite historical Evidence, snapshots, or
frozen Requirement revisions.

---

## What Phase 1 and Phase 2 Do Not Yet Implement

The architecture is intentionally incomplete at this stage.

The following are not yet implemented.

### Independent Task Auditor

There is not yet a true independent Task Auditor consuming frozen Requirements
and auditing the project.

### Phase A audit planning

There is no audit-plan.json yet.

The system does not yet perform requirement-first audit planning while hiding
implementation details.

### Audit checks

There is no Controller-owned Check Result schema yet.

There are no CHK identifiers or check dispositions such as:

- executed;
- not_applicable;
- redundant;
- superseded.

### Challenge requirement

The Controller does not yet enforce at least one executed
challenge/falsification path for each required automated or hybrid Requirement.

### Auditor verdict

There is no audit-result.json yet.

The Task Auditor does not yet produce:

- verified;
- confirmed_gap;
- insufficient_evidence;
- not_required

as a whole-Requirement automated verdict.

### Verified Gate

The Controller does not yet mechanically enforce the complete v0.1 Verified
Gate.

### Repair loop

There is no repair-request.json runtime yet.

There is no automatic:

    audit
        ↓
    repair
        ↓
    fresh snapshot
        ↓
    full re-audit

loop yet.

### New TASK_COMPLETE authority

For legacy tasks (no active Requirement Revision), the existing Completion
Audit can still produce the old task_complete result.

For vNext tasks (explicitly activated Requirement Revision), Requirement
State controls autonomous task completion: the legacy task_complete
authority is mechanically closed at the stage-execution seam, and the
Controller Completion Authority is the only writer of the completed task
status.

---

## Current Completion Semantics

The current system is in a migration state.

For legacy tasks, behavior is intentionally unchanged: a valid
`task_complete` STAGE_RESULT may close the whole task, and the legacy
Completion Audit may grant completion after an exhausted PLAN.

For vNext tasks, Development and structured-finalizer `task_complete` claims
are PLAN-completion candidates only. The enforced flow is:

    PLAN_COMPLETE
        ↓
    plan_exhausted → completion audit seam
        ↓
    vNext Task Audit (Phase A / Phase B / Final Verdict)
        ↓
    Verified Gate
        ↓
    Controller Completion Authority (revalidates Requirement State)
        ↓
    TASK_COMPLETE

The legacy Completion Audit is not reachable once a Requirement Revision is
active; a malformed active pointer fails closed instead of falling back to
legacy semantics.

The target architecture remains:

    PLAN_COMPLETE
        ↓
    Independent Task Auditor
        ↓
    Controller Verified Gate
        ↓
    all required Requirements verified?
        ├─ no  → repair / human / blocked path
        └─ yes → TASK_COMPLETE

Only after the Verified Gate is implemented should final task completion
authority move away from the legacy Completion Audit.

---

## Target Independent Task Auditor Model

The Task Auditor is one conceptual independent auditing role.

It is not a nested hierarchy of subagents.

### Phase A — Requirement-first planning

The Auditor initially receives:

- frozen authoritative Requirements;
- task identity;
- normative references.

Implementation details should initially be hidden.

The Auditor creates an immutable audit plan.

Every planned check later receives a disposition.

Phase B may add checks when implementation inspection reveals additional
necessary verification.

### Phase B — Independent execution

A fresh session is preferred.

The Auditor receives:

- frozen Requirements;
- frozen audit plan;
- fixed Project Snapshot;
- source code;
- tests;
- runtime/browser/CLI tools as applicable;
- an audit-owned writable workspace.

The Auditor must not modify product implementation.

Existing tests are objects of audit rather than authoritative proof.

### Phase C — Optional historical context

After an independent view is established, the Auditor may optionally receive:

- PLAN;
- HANDOFF;
- STAGE_RESULT;
- developer matrices;
- historical decisions.

These cannot override direct evidence.

Phase C may be skipped to save tokens.

---

## Target Verified Gate v0.1

The current Requirement State provides only the final state vocabulary.

The future Controller Verified Gate must mechanically require, for applicable
auto/hybrid Requirements:

- current Requirement Revision;
- current Project Snapshot;
- current audit cycle;
- REQ evidence;
- ACC evidence;
- FAIL evidence;
- relevant PRE evidence;
- every Verification Constraint satisfied;
- at least one Task Auditor-produced Evidence record;
- at least one executed challenge/falsification path;
- every audit check dispositioned;
- no unresolved valid contradiction;
- no material uncertainty.

After these mechanical conditions pass, the Task Auditor still makes the
semantic judgment of whether the Evidence actually proves the authoritative
Requirement.

The Controller does not replace semantic auditing.

The Auditor does not bypass the mechanical gate.

---

## Target Repair Loop

The planned macro flow is:

    DEVELOPING
        ↓
    PLAN_COMPLETE
        ↓
    AUDITING
        ↓
    ┌──────────────────────────────┐
    │ required confirmed_gap       │
    │ required insufficient_evidence
    └──────────────┬───────────────┘
                   ↓
             REPAIR_REQUIRED
                   ↓
         repair-request.json
                   ↓
       supplemental PLAN revision
                   ↓
              development
                   ↓
          new Project Snapshot
                   ↓
          fresh full Task Audit

Manual pending verification does not automatically create a repair cycle.

Human rejection does.

Optional Requirement gaps remain visible but are nonblocking by default.

A future finite max_audit_repair_rounds limit will prevent infinite repair
loops.

---

## Intended Macro States

The target vNext task-level macro states are:

- DEVELOPING;
- PLAN_COMPLETE;
- AUDITING;
- REPAIR_REQUIRED;
- AWAITING_HUMAN_VERIFICATION;
- HUMAN_REQUIRED;
- TASK_COMPLETE.

Reason codes planned for HUMAN_REQUIRED include:

- repair_limit_reached;
- audit_protocol_failed;
- verification_environment_unavailable;
- requirement_revision_required;
- human_decision_required;
- development_blocked.

HUMAN_REQUIRED is integrated into AutonomousState since the bounded
autonomy phase (see Phase 3D-6 below): `status = "human_required"` carries
the structured `human_required_reason`. The remaining conceptual macro
states stay represented through existing status/last_stage_result
combinations; `HUMAN_REQUIRED` is the one that required a dedicated
durable status because routing must never automatically continue from it.

---

## Implementation Commits

The foundation was introduced incrementally.

Phase 1:

    3c429a3  feat: add atomic runtime json persistence
    7ad162c  feat: add authoritative requirement parser
    a84df2d  feat: add requirement revision freezing

Phase 2:

    ed604f8  docs: define project snapshot fingerprint
    81ab55e  feat: add project snapshot runtime
    545c89d  feat: add immutable evidence store
    8ac6e8e  feat: add requirement verification state
    6fa161b  docs: define audit runtime bootstrap
    72600e7  feat: add audit runtime bootstrap
    c77f229  feat: bootstrap audit runtime before completion audit

At the end of Phase 2 the full test suite passes:

    880 passed

---

## Module Responsibility Map

### runtime_json.py

Owns:

- strict JSON object loading;
- atomic JSON persistence.

Does not own domain semantics.

### requirement_contract_runtime.py

Owns:

- mechanical Requirement Markdown parsing;
- field validation;
- clause source ranges;
- Requirement ID indexing.

Does not reinterpret Requirement prose.

### requirement_revision.py

Owns:

- immutable Requirement Revision creation;
- exact-byte freezing;
- Requirement-set fingerprinting;
- revision integrity checking;
- frozen Requirement parsing.

Does not decide which revision is active.

### project_snapshot.py

Owns:

- auditable worktree discovery;
- file/symlink fingerprinting;
- HEAD identity;
- immutable Project Snapshot manifests.

Does not decide whether a snapshot passes an audit.

### evidence_store.py

Owns:

- Evidence schema;
- EVID allocation;
- immutable Evidence persistence;
- Evidence loading/listing.

Does not decide final Requirement status.

### requirement_state.py

Owns:

- automated status;
- human status;
- mechanically derived final status;
- task-level required-completion query;
- current audit-context identity matching.

Does not semantically interpret Evidence.

### audit_runtime.py

Owns:

- explicit active Requirement Revision pointer;
- audit-cycle allocation;
- immutable audit-context;
- orchestration of fresh audit bootstrap.

Does not run the Task Auditor.

### cli.py

Currently provides the minimal integration seam:

    completion audit wrapper
        ↓
    audit runtime bootstrap
        ↓
    existing CompletionAuditService

No Task Auditor semantics are implemented there.

---

## Next Development Phase

The next major phase is:

    Phase 3 — Independent Task Auditor

Recommended implementation order:

### Phase 3A — Audit Plan schema and Controller validation

Implement:

- audit-plan.json;
- Controller-assigned CHK identifiers;
- Requirement clause coverage;
- check role normal/challenge;
- preferred verification method;
- immutable Phase A plan;
- strict validation;
- check disposition vocabulary.

This should remain runtime/protocol infrastructure.

Do not run the Auditor yet.

### Phase 3B — Phase A requirement-first planning

Introduce the fresh independent planning call with implementation hidden.

The Controller validates and freezes the resulting audit plan.

### Phase 3C — Check Result and Evidence binding

Define the mechanical relationship between:

- CHK;
- Requirement clause;
- execution disposition;
- Evidence IDs.

### Phase 3C-1 — Phase A Check Result runtime

The first Check Result implementation is intentionally limited to Checks already
frozen in `audit-plan.json`.

For a `phase_a_planned` Check Result, the Controller:

- loads the authoritative Check identity from `audit-plan.json`;
- mechanically copies the frozen `check_spec`;
- binds task, Audit Cycle, Requirement Revision, and Project Snapshot identity;
- validates disposition/execution/outcome structural rules;
- validates every referenced Evidence record against the same Audit Cycle,
  Requirement, Requirement Revision, and Project Snapshot;
- validates any supplied `related_check_ids` against currently known Phase A
  Check IDs;
- persists one immutable `checks/CHK-xxxxxx.json` artifact.

An executed Check requires:

- non-null `execution`;
- non-null `outcome`;
- at least one valid Evidence ID.

A non-executed Check requires a non-empty `disposition_reason` and uses null
`execution` and null `outcome`.

The protocol describes `related_check_ids` as the traceability mechanism for
redundant and superseded Checks, but does not universally require that field to
be non-empty. Phase 3C-1 therefore validates references when supplied without
inventing a stricter mandatory-cardinality rule.

The schema reserves `origin = phase_b_added`, but Phase 3C-1 fails closed for
that origin. Controller allocation and registration of implementation-discovered
Checks is a separate Phase 3C-2 responsibility.

A Check Result records verification facts and Evidence bindings only. It does not
grant a Requirement verdict.

### Phase 3C-2a — Phase B-added Check registration

Phase B may discover stronger verification opportunities, integration paths,
edge cases, or implementation-specific risks that could not exist in the
requirement-first Phase A plan.

Those Checks do not modify immutable `audit-plan.json`.

The Controller instead persists each accepted registration independently:

    audit/cycle-NNN/phase-b-added-checks/CHK-xxxxxx.json

Each registration is immutable. The directory is append-only under the
surrounding task-level Controller lock.

The Controller:

- loads and revalidates `audit-plan.json`;
- loads the frozen Requirement Revision;
- validates the proposed Requirement ID;
- validates `covers`, `applies_preconditions`, and
  `verification_constraints` using the same single-Check validation helper as
  Phase A;
- assigns the next Check ID immediately after all Phase A Checks and previously
  registered Phase B Checks;
- requires the added-Check ID sequence to remain contiguous;
- binds task, Audit Cycle, Requirement Revision, and Project Snapshot identity;
- never accepts an Auditor-supplied authoritative Check ID.

The current Audit Cycle's complete Check universe will therefore be the union of:

    frozen Phase A Checks
        +
    Controller-registered Phase B-added Checks

Phase 3C-2a only establishes registration and identity. It does not yet allow
`check_result.py` to persist final Results for `phase_b_added` Checks; that
binding is the next bounded step.

### Phase 3C-2b — Complete Check Result universe

Check Result persistence now resolves every Check identity from Controller-owned
runtime state rather than accepting origin or Check specification from the
caller.

The authoritative current-cycle Check universe is:

    immutable Phase A audit-plan Checks
        +
    immutable Controller-registered Phase B-added Checks

For any `CHK-xxxxxx`, the Controller mechanically resolves:

- Requirement ID;
- origin (`phase_a_planned` or `phase_b_added`);
- exact `check_spec`.

The caller supplies only the Check ID and result facts such as disposition,
execution metadata, outcome, related Check IDs, and Evidence IDs.

This prevents an Auditor from:

- changing a frozen Phase A Check while reporting its Result;
- changing a registered Phase B-added Check;
- disguising a Phase B-added Check as Phase A;
- inventing an authoritative Check ID;
- referencing a Check outside the current Audit Cycle.

`related_check_ids` are validated against the union of Phase A and registered
Phase B Checks. This allows a planned Phase A Check to be explicitly superseded
by a stronger implementation-discovered Phase B Check without mutating the
original audit plan.

Phase 3C is complete after this binding. No Requirement verdict is granted at
this layer.

### Phase 3D-0a — Project Snapshot drift guard

A Project Snapshot is currently an immutable fingerprint manifest, not a
materialized filesystem copy.

Therefore Phase B must never assume that binding an Audit Cycle to `SNAP-*`
physically freezes the live product repository.

The Controller provides a point-in-time snapshot assertion:

    audit-context.json
        ↓
    bound Project Snapshot manifest
        ↓
    recompute current auditable repository fingerprint
        ↓
    exact fingerprint equality required

A mismatch is `snapshot_drift`.

Snapshot drift is an audit-environment/protocol invalidation. It is not:

- Requirement `confirmed_gap`;
- failing product Evidence;
- permission to persist stale Evidence;
- permission to persist stale Check Results.

The task-level autonomous lock prevents another orchestrator action for the same
task from concurrently modifying the repository while Phase B runs. It does not
make the filesystem immutable against external processes or humans.

For that reason Phase B must repeat the snapshot assertion at acceptance
boundaries, including at minimum:

    immediately before Auditor invocation
        ↓
    immediately after Auditor invocation
        ↓
    before accepting snapshot-bound authoritative audit artifacts

Ignored runtime artifacts do not alter the Project Snapshot because they are
outside the auditable Git file set. Tracked edits and non-ignored untracked
files do alter it.

Phase 3D-0a establishes only this stability guard. It does not yet define how an
isolated Phase B Claude cwd receives access to the product repository.

### Phase 3D-0b-1 — Isolated access plumbing

Claude Code 2.1.220 provides two invocation-level controls required for the
Phase B isolation boundary:

    --safe-mode
    --add-dir <directories...>

The stage-neutral invocation stack exposes these as optional parameters:

    safe_mode: bool = False
    additional_directories: Sequence[Path] | None = None

They are forwarded through:

    AutonomousInvocationService
        ↓
    BudgetedClaudeRunner
        ↓
    LoggedClaudeRunner
        ↓
    ClaudeRunner

Existing callers retain their previous behavior because both options default to
disabled.

For Phase B, the intended later invocation profile is:

    cwd = Controller-owned phase-b-workspace
    safe_mode = true
    additional_directories = product repository
    tools = explicit audit tool surface

`safe_mode` is required because product-repository access must not implicitly
turn the independent Auditor into a Development session by loading project
customization such as `CLAUDE.md`, skills, plugins, hooks, MCP configuration, or
custom agents.

This step provides invocation plumbing only. It does not yet create the Phase B
workspace or invoke the Auditor.

### Phase 3D-0b-2 — Phase B workspace and fixed inspection profile

Phase B receives a Controller-owned working directory outside the product
repository:

    audit/cycle-NNN/phase-b-workspace/

The workspace:

- must be an ordinary directory rather than a symlink;
- must remain inside the current Audit Cycle directory;
- must not overlap the product repository in either containment direction;
- must be empty before a fresh Phase B invocation.

The initial Phase B invocation profile is mechanically fixed to:

    safe_mode = true
    cwd = phase-b-workspace
    additional_directories = product repository
    permission_mode = default
    available tools = Read, Glob, Grep
    allowed tools = Read, Glob, Grep
    environment capability injection = disabled

This is intentionally an inspection-only bootstrap profile.

Bash, Write, and Edit are excluded. Granting unrestricted Bash here would make
the product repository writable in practice and would weaken the independent
Auditor boundary before a controlled execution protocol exists.

The Controller also asserts that the product repository still matches the
Audit Cycle's Project Snapshot while constructing this profile.

Phase 3D-0b-2 does not invoke Claude.

### Phase 3D-1a — Candidate Phase B action protocol

The independent Phase B Auditor does not emit a second authoritative Evidence or
Check Result format.

Instead, each structured turn contains non-authoritative candidate actions:

    add_check_proposals
    observations
    execution_requests
    check_result_proposals
    phase_complete

`add_check_proposals` contain only:

    requirement_id
    check_spec

They deliberately contain no Controller-assigned `check_id`.

`observations` are candidate Task-Auditor Evidence facts. They reference an
already authoritative Check ID and may carry JSON-compatible details plus
non-authoritative artifact references, but deliberately omit:

    evidence_id
    producer
    created_at
    requirement_id
    audit_cycle
    requirement_revision_id
    project_snapshot_id

Observation `details` use the same JSON-value domain as authoritative Evidence,
so non-serializable runtime objects cannot cross the protocol boundary.

The Controller later resolves the Requirement from the Check identity, validates
the current audit context, stamps producer/time, validates artifact references as
appropriate, and allocates EVID identity.

`execution_requests` are semantic requests rather than shell commands. The
initial protocol accepts only:

    test_execution
    runtime_interaction
    measurement

Static inspection is already available directly to the read-only Auditor.

The candidate protocol intentionally has no unrestricted shell-command field.

`check_result_proposals` may reference only already Controller-assigned Check and
Evidence identities. They do not supply authoritative Requirement ID, origin,
check_spec, or factual execution metadata.

A terminal:

    phase_complete = true

must be action-free. It is only an Auditor claim that no further Phase B action
is needed. The Controller independently validates completeness before accepting
that claim.

Phase 3D-1a defines strict structured candidate JSON only. It performs no
current-cycle semantic validation and persists no authoritative runtime state.

### Phase 3D-1b-1 — Whole-turn Controller preflight

Before authoritative Phase B persistence, the Controller validates the complete
candidate turn as one batch.

The preflight boundary performs:

    Project Snapshot assertion
        ↓
    current Audit Context load
        ↓
    frozen Audit Plan load
        +
    registered Phase B-added Checks
        ↓
    complete current Check universe
        ↓
    frozen Requirement Revision parsing
        ↓
    validate every candidate action
        ↓
    Project Snapshot assertion again

No authoritative artifact is written during preflight.

This prevents a candidate batch from creating some CHK/EVID/Check Result files
and only later discovering that another action in the same model turn is
protocol-invalid.

Current supported preflight behavior:

    add_check_proposal
        validate Requirement and clause references
        do not allocate CHK yet

    observation
        resolve CHK -> Requirement mechanically
        require current non-finalized Check
        accept static_inspection only
        do not allocate EVID yet

    non-executed check_result_proposal
        resolve current Check
        validate related Check IDs
        validate referenced Evidence against:
            Requirement
            Requirement Revision
            Project Snapshot
        do not persist Check Result yet

Additional whole-turn invariants:

    one Check may receive at most one
    check_result_proposal per candidate turn

    an observation and immutable Check Result
    for the same Check may not share one turn

    static_inspection may not claim
    result=execution_error

These rules prevent batch-internal persistence conflicts and prevent newly
created Task-Auditor Evidence from becoming immediately orphaned behind an
immutable same-turn Check Result.

Current explicit non-support:

    execution_request
        -> controlled_execution_not_available

    executed check_result_proposal
        -> executed_result_not_available

A terminal `phase_complete=true` may pass preflight only as an Auditor claim.
It does not grant Phase B completion or Task completion.

The successful preflight result remains non-authoritative.

### Phase 3D — Phase B independent execution

Run a fresh auditing session against the frozen Project Snapshot.

The Auditor may inspect code, tests, runtime behavior, browser/CLI behavior,
and other applicable verification surfaces.

The Auditor must not modify product code.

### Phase 3E — audit-result.json

Introduce strict whole-Requirement automated verdict output.

### Phase 3F — Verified Gate

Implement deterministic Controller validation of audit completeness and
Evidence validity.

### Phase 3G — TASK_COMPLETE authority

Only after the preceding layers are stable should the new Verified Gate replace
legacy Completion Audit as the authority for final task completion.

---

### Phase 3D-1b-2a — Durable Phase B transaction journal

Authoritative Phase B persistence is multi-file. Individual JSON writes are
atomic, but a candidate turn may reserve several immutable artifacts.

The Controller therefore records an immutable transaction intent before any
CHK, EVID, or Check Result write.

Layout:

    audit/cycle-NNN/
        phase-b-transactions/
            PBTXN-000001/
                intent.json
                commit.json

`intent.json` freezes:

    task_id
    audit_cycle
    Requirement Revision
    Project Snapshot
    exact CandidatePhaseBTurn payload
    exact candidate-turn digest
    creation timestamp
    ordered planned authoritative writes

The persisted candidate payload is recovery input, not Controller authority.

Its digest is revalidated whenever the transaction intent is loaded.

This is required because a process crash destroys the in-memory candidate
turn. A digest alone can prove that later data is wrong, but cannot reconstruct
the authoritative writes that still need to be reconciled.

Every planned write records:

    operation index
    artifact kind
    reserved CHK or EVID identity
    authoritative Requirement
    target Check
    source candidate-action kind/index
    semantic candidate-payload digest

CHK and EVID identities are reserved in the intent before authoritative
persistence begins.

The task-level Controller lock is required across:

    successful preflight
        ->
    transaction intent creation
        ->
    authoritative reconciliation
        ->
    commit marker

An existing intent without `commit.json` blocks creation of another Phase B
transaction.

The Controller must recover/reconcile that transaction first.

`commit.json` may be created only after every planned authoritative artifact
exists, reloads successfully, matches the transaction context, and reproduces
the semantic digest of the candidate action that reserved it.

This makes interrupted writes fail closed:

    intent exists
    commit missing
        ->
    incomplete transaction
        ->
    ordinary Phase B progression forbidden

Already persisted immutable audit records are not deleted merely to simulate a
cross-file rollback.

Recovery instead converges the filesystem toward the immutable transaction
intent, following the same general recovery principle used by PLAN revision
handling.

### Phase 3D-1b-2b — Idempotent Phase B transaction reconciliation

A durable Phase B transaction can now be reconciled from disk without the
original Auditor process.

The reconciler consumes only the immutable PBTXN intent and Controller-owned
runtime state.

For every planned authoritative write:

    artifact absent
        -> assert current Project Snapshot
        -> create the exact reserved CHK/EVID/Check Result
        -> reload and validate semantic digest

    artifact already exists
        -> reload it
        -> require exact transaction/context/semantic match
        -> reuse without rewriting

    artifact exists but conflicts
        -> fail closed

Before any missing artifact is created, the complete planned write set is
revalidated against the CandidatePhaseBTurn stored in `intent.json`.

This prevents a malformed or tampered later operation from causing an earlier
operation to be persisted first.

Snapshot validity is checked:

    before reconciliation
    immediately before each authoritative write
    immediately before transaction commit

Once every planned artifact reloads and matches the durable intent:

    commit.json

is written as the final transaction marker.

Re-running an already committed transaction performs validation and reuses the
existing immutable artifacts rather than rewriting them.

A process crash after any prefix of the write set therefore leaves a
recoverable incomplete PBTXN. Reconciliation resumes from the first absent
artifact.

### Phase 3D-1c-1 — Controlled execution request boundary

Inspection of the existing External Verifier establishes an important
distinction.

The existing verification runner already provides useful execution mechanics:

    shell = false
    argv parsing
    timeout
    cwd control
    stdout/stderr capture
    exit code capture
    bounded output
    shell-interpreter rejection
    restricted Git subcommands

Those mechanics may be reused.

They are not, by themselves, a sufficient security boundary for a Task-Auditor
generated command.

For example, an allowed Python, Node, test-runner, or project-native process can
still write files even when shell operators and destructive executables are
blocked.

Therefore Phase B controlled execution MUST NOT run Auditor-proposed commands
directly in the authoritative product repository.

The execution architecture is:

    Task Auditor
        ->
    semantic execution purpose
        +
    structured candidate argv
        ->
    Controller mechanical validation
        ->
    disposable Audit Execution Workspace
        ->
    controlled command runner
        ->
    factual External Verifier execution record
        ->
    Task Auditor semantic interpretation

The Controller does not translate natural language into executable commands.

`CandidateControlledExecutionRequest` therefore contains:

    check_id
    requested_method
    executor = command
    request
    argv

`request` remains a non-authoritative natural-language description of the
behavior the Auditor wants exercised.

`argv` is the Auditor's non-authoritative structured execution proposal.

The candidate protocol deliberately exposes no:

    shell command string
    cwd
    environment-variable override
    stdin payload
    timeout override
    repository-write authorization

The Controller will own all of those execution-policy decisions.

An argv proposal is not considered safe merely because it passed Pydantic
schema validation.

The later executor must independently validate executable policy and execute
only inside a disposable workspace representing the audited Project Snapshot.

The authoritative product repository remains inspection-only to the Task
Auditor.

Execution facts belong to External Verifier provenance.

The Task Auditor later interprets those facts relative to the authoritative
Requirement and may produce Task-Auditor Evidence.

This preserves the authority split:

    Auditor chooses what to challenge and proposes how
    Controller enforces mechanical policy
    External Verifier proves what actually executed
    Auditor judges semantic meaning
    Controller enforces final state transitions

### Phase 3D-1c-2 — Disposable Audit Execution Workspace

Controlled execution must not use the authoritative product repository as its
working tree.

The Project Snapshot is a structural fingerprint manifest rather than a stored
copy of product bytes. Therefore an execution workspace is materialized from
the live repository only while the Controller can prove that repository still
matches the Audit Cycle's frozen Snapshot.

The v0.1 materialization flow is:

    assert authoritative repository == bound Snapshot
        ->
    create empty Controller-owned execution workspace
        ->
    copy exactly Snapshot-manifest entries
        ->
    verify every copied entry against Snapshot size/fingerprint
        ->
    verify exact copied leaf-path set
        ->
    assert authoritative repository == bound Snapshot again

Regular files are byte-copied into new filesystem objects.

Hard links to authoritative product files are not used. The Controller verifies
that the copied regular file does not share the source file's device/inode
identity.

Mutation inside the execution copy therefore does not mutate the corresponding
ordinary product file.

Git metadata is not copied.

Ignored untracked files are not copied.

Controller-owned `.agent` content is not copied.

This follows the existing Project Snapshot scope rather than silently expanding
the audited product state.

### Symlink execution safety

Project Snapshot identity records symlink target text without following the
target.

That is sufficient for snapshot change detection but is not automatically safe
for execution materialization.

For example:

    external-link -> ../outside.txt

or an absolute symlink could cause code executing in the disposable workspace
to access a file outside that workspace.

Phase 3D-1c-2 therefore fails closed for any Snapshot symlink whose unchanged
target text cannot resolve within the disposable execution workspace.

Safe repository-internal relative symlinks are preserved with the exact target
text.

Unsafe escaping or absolute symlinks make controlled execution unavailable for
that materialization. They are not rewritten, because rewriting target text
would no longer faithfully represent the frozen Snapshot.

### Dependency and Git environment boundary

The materialized workspace is the audited product-file substrate.

It is not yet a complete execution environment.

In particular, Snapshot-excluded material such as:

    .venv
    node_modules
    build caches
    other ignored dependency caches

is not silently copied into the workspace.

Likewise, `.git` metadata is not synthesized in this phase.

A later controlled-execution layer may provision required runtime dependencies
or Git behavior through a separately defined execution-environment policy.

Failure to provide such an environment is an execution-environment problem, not
permission to execute against the authoritative product worktree.

### Important isolation limit

A byte-independent disposable workspace prevents ordinary cwd-relative writes
from aliasing the authoritative product files.

It is not by itself an operating-system sandbox.

A child process with ordinary user permissions may still be capable of
intentionally addressing arbitrary filesystem paths outside its cwd.

Therefore Phase 3D-1c-2 does not yet authorize Auditor-proposed commands to run.

The later executor must define the process-level execution policy and must not
treat workspace materialization alone as proof of filesystem confinement.

### POSIX mode note

Project Snapshot v0.1 fingerprints file bytes, paths, kinds, sizes, symlink
targets, and HEAD, but does not fingerprint POSIX executable mode bits.

The execution copy currently preserves the source file mode for practical
execution fidelity while both pre- and post-materialization Snapshot guards are
held.

Executable-mode identity remains a known Project Snapshot v0.1 limitation and
must not be silently treated as stronger evidence than the Snapshot contract
actually provides.

### Phase 3D-1c-3a — Controlled executor provider contract

The disposable Project Snapshot copy is not itself an operating-system
sandbox.

Phase B controlled execution therefore uses an explicit sandbox-provider
boundary.

The first provider is:

    linux_namespace_v1

It is selected because the target Linux/WSL environment exposes working
unprivileged user and mount namespaces without requiring Docker or Bubblewrap.

The initial provider requires:

    Linux
    unshare
    mount
    chroot
    user namespace
    mount namespace
    PID namespace
    IPC namespace
    UTS namespace
    network namespace
    private mount propagation

Provider availability is established mechanically by the Controller.

A failed capability probe is not permission to weaken isolation.

The forbidden fallback is:

    sandbox unavailable
        ->
    subprocess.run(candidate_argv, cwd=workspace)

Instead:

    sandbox unavailable
        ->
    controlled execution unavailable

A later task-level transition may classify an irrecoverable version of that
condition as:

    verification_environment_unavailable

### Target namespace structure

The intended linux_namespace_v1 process boundary is:

    new user namespace
    new mount namespace
    new PID namespace
    new IPC namespace
    new UTS namespace
    new network namespace

Inside the mount namespace, mount propagation must first become private.

The authoritative product repository must never be mounted into the sandbox.

The disposable Snapshot execution workspace becomes the only writable product
tree visible to the audited process.

System runtime locations required to launch approved executables may later be
provided read-only.

Writable temporary storage must be separate from the authoritative repository.

Network is isolated by default.

### Existing External Verifier

The existing `verification.py` remains a legacy Stage-level External Verifier.

Its useful implementation experience includes:

    shell=False
    timeout handling
    stdout/stderr capture
    exit-code capture
    output truncation
    structured infrastructure failure

However its direct:

    subprocess.run(..., cwd=repository)

execution model is not the Task-Auditor sandbox boundary.

Phase B controlled execution must not silently route an Auditor argv through
that host execution path.

### Execution provenance boundary

`CheckExecution` currently records only:

    actual_method
    tools
    started_at
    completed_at

That is useful as Check Result summary metadata but is not sufficient as the
complete factual execution record.

Controlled execution needs a separate immutable execution provenance artifact
before executed Check Results are enabled.

That future record must be capable of mechanically binding at least:

    execution identity
    Audit Cycle
    Requirement Revision
    Project Snapshot
    Check ID
    requested method
    requested argv
    actually executed argv
    sandbox provider
    disposable workspace identity
    start/completion timestamps
    timeout
    process result
    exit code
    stdout tail
    stderr tail
    network policy
    filesystem-isolation policy

The External Verifier owns factual execution provenance.

The Task Auditor later interprets those facts relative to the Requirement.

The Controller must not infer Requirement compliance from exit code alone.

### Phase 3D-1c-3b — Linux namespace sandbox launcher

The `linux_namespace_v1` provider now has a concrete low-level launcher.

The execution path is:

    Controller-approved structured argv
        ->
    unshare
        user
        mount
        PID
        IPC
        UTS
        network
        ->
    private mount propagation
        ->
    sandbox tmpfs root
        ->
    read-only host runtime tree
        ->
    writable disposable /workspace
        ->
    isolated /tmp
        ->
    namespace-local /proc
        ->
    minimal device bindings
        ->
    chroot
        ->
    cwd = /workspace
        ->
    sanitized environment
        ->
    permanent candidate privilege drop
        ->
    direct execvpe(argv)

No shell command string is constructed for the candidate process.

The sandbox worker uses a trusted Controller-side setup process before entering
the chroot.

The trusted worker may temporarily hold namespace-root privileges required to
construct the sandbox. Those privileges do not cross the candidate execution
boundary.

Immediately before candidate `exec`, the worker permanently removes the
candidate's inherited, permitted, effective, bounding, and ambient Linux
capabilities and enables `NoNewPrivs`.

The security boundary is therefore:

    trusted namespace setup
        ->
    permanent capability removal
        ->
    NoNewPrivs
        ->
    untrusted candidate exec

The candidate process receives no authoritative product-repository mount.

The disposable Project Snapshot workspace is the only intentionally writable
product tree.

Host runtime paths needed to launch system executables are exposed read-only.

Network receives a fresh namespace and is not inherited from the host.

The process environment is fixed by the Controller.

The Auditor cannot supply:

    cwd
    HOME
    PATH
    environment overrides
    mount requests
    network policy
    timeout policy

### Working directory

A raw `chroot` enters with `/` as its working directory.

The formal worker therefore explicitly performs:

    chroot
        ->
    chdir("/workspace")
        ->
    exec

This preserves the intended repository-style command behavior without using a
shell wrapper.

### Timeout

The host launcher starts the namespace process in its own process group.

On timeout the Controller kills the entire process group with SIGKILL.

This avoids treating termination of only the outer `unshare` process as
sufficient when namespace children remain alive.

### Current boundary

The launcher is intentionally low level.

It does not yet accept a Phase B `execution_request` directly.

It does not determine whether the Auditor-proposed argv is appropriate for the
Requirement.

It does not persist execution provenance.

It does not create Evidence.

It does not persist an executed Check Result.

The controlled runtime remains deliberately explicit about dependency
surfaces.

Python interpreter and `.venv` dependency trees remain read-only bindings.

Verified `node_modules` dependency surfaces may be exposed through an
ephemeral writable dependency layer when runtime tooling requires transient
writes such as Vite cache creation. The authoritative host dependency tree
remains immutable.

The preferred implementation is a sandbox-local overlay with the verified
host dependency tree as the immutable lower layer. If overlay construction is
unavailable, the worker may fall back to a disposable sandbox-local copy.
Both mechanisms have the same security contract:

- writes are confined to the sandbox lifetime;
- the authoritative host dependency surface is never mounted writable;
- dependency identity and digest remain Controller-verified;
- Product Snapshot contents remain separate from dependency state.

Execution provenance records this contract as
`snapshot_workspace_chroot_ephemeral_dependencies_v2`.

If neither the overlay nor disposable-copy environment can be constructed,
the worker emits the dedicated
`SANDBOX_ENVIRONMENT_UNAVAILABLE` condition. The launcher converts only that
condition into `ControlledExecutionSandboxUnavailable`, allowing the
Controller to route the Required verification attempt to
`verification_environment_unavailable`.

Ordinary sandbox construction failures continue to use
`SANDBOX_SETUP_ERROR` and remain factual `setup_error` execution results;
they are not reclassified as missing verification capability.

### Phase 3D-1c-3c-1 — Controller mechanical command policy

Phase 3D-1c-3c begins with a Controller-owned argv approval boundary.

The Task Auditor still supplies only a non-authoritative structured argv.
Before any candidate execution, the Controller mechanically converts that
proposal into an approved command identity.

Policy v1 is deliberately narrow:

    structured Auditor argv
        ->
    fixed sandbox PATH resolution
        ->
    read-only system-runtime executable
        ->
    explicit executable deny policy
        ->
    absolute Controller-approved argv

The resolved executable must belong to the system runtime already exposed
read-only by `linux_namespace_v1`.

Shell executables, environment wrappers, mount/namespace tools, and privilege
control executables are rejected mechanically.

The policy does not infer command safety from Requirement semantics.

It also deliberately does not expose workspace-local executables directly in
v1.

Snapshot-excluded dependency environments are never taken directly from
Product State or implicitly trusted.

The Controller supports two explicit dependency-policy outcomes:

    system_runtime_only
    verified_dependency_binding_v1

`system_runtime_only` exposes no project dependency environment.

`verified_dependency_binding_v1` may expose Controller-verified dependency
surfaces whose identity and digest are mechanically established before
execution. Python interpreter and `.venv` surfaces remain read-only.
Verified `node_modules` surfaces use the sandbox-local ephemeral writable
dependency contract described above when transient runtime writes are
required.

Neither policy permits the authoritative product repository or authoritative
host dependency source to become writable.

The approved command records both:

    requested argv
    Controller-approved argv

The approved argv replaces argv[0] with the resolved absolute runtime
executable path. This gives the later immutable execution-provenance record a
mechanical distinction between what the Auditor proposed and what the
Controller actually authorized.

This phase does not yet execute the command and does not yet persist execution
provenance.

### Phase 3D-1c-3c-2 — Immutable execution provenance

Controlled execution receives a separate Controller-owned immutable factual
record.

Each attempted sandbox command is assigned a task-global identity:

    EXEC-000001
    EXEC-000002
    ...

EXEC identities are monotonic across Audit Cycles, matching the task-global
identity discipline already used for Evidence.

One provenance document binds:

    task identity
    audit cycle
    Requirement Revision
    Project Snapshot
    Requirement
    authoritative Check
    exact Candidate Phase B turn digest
    execution-request index

to:

    non-authoritative candidate request text
    requested method
    Auditor-requested argv
    Controller-approved argv
    resolved executable
    command-policy version
    dependency policy

and finally to the factual sandbox result:

    actual argv
    sandbox provider
    Snapshot workspace fingerprint (`sha256:<64hex>`)
    workspace file count
    filesystem isolation policy
    network isolation policy
    privilege-drop policy
    timeout
    output limit
    started/completed timestamps
    execution status
    exit code
    stdout/stderr
    duration

The record requires:

    actual argv == Controller-approved argv

and:

    approved argv[0] == resolved executable path

so later Evidence cannot silently attribute output to a different command.

The source request is also traceable to the exact Candidate Phase B turn by:

    candidate_digest
    execution_request_index

The natural-language candidate request is retained only as non-authoritative
provenance. The Controller does not translate it into a command.

The v1 isolation identities are explicit:

    filesystem = snapshot_workspace_chroot_v1
    network = isolated_network_namespace_v1
    privilege = drop_all_caps_no_new_privs_v1

EXEC documents are immutable JSON artifacts stored under:

    audit/cycle-NNN/executions/EXEC-NNNNNN.json

This slice defines only schema, allocation, immutable persistence, and strict
loading.

It does not yet:

    approve and execute CandidateControlledExecutionRequest
    resolve an authoritative Check
    create the disposable workspace
    call linux_namespace_v1
    create Evidence
    create an executed Check Result
    remove controlled_execution_not_available from Phase B preflight

Those bindings belong to the next bounded integration slice.

### Phase 3D-1c-3c-3a — Standalone controlled-execution vertical slice

The previously independent controlled-execution components are now connected by
one Controller-owned service for exactly one Candidate execution request.

The bounded path is:

    exact CandidatePhaseBTurn
        ->
    1-based execution-request index
        ->
    current-cycle authoritative Check resolution
        ->
    finalized-Check rejection
        ->
    mechanical argv approval
        ->
    task-global EXEC reservation
        ->
    fresh disposable Snapshot workspace
        ->
    linux_namespace_v1 execution
        ->
    execution/result identity binding
        ->
    immutable EXEC provenance
        ->
    disposable workspace cleanup

Both frozen Phase A Checks and already-registered Phase B-added Checks are valid
execution targets.

`preferred_method` remains planning guidance rather than an authorization
boundary. A later controlled execution may use any protocol-supported
execution method:

    test_execution
    runtime_interaction
    measurement

The Controller does not infer a command from the Check intent or from the
candidate natural-language request.

A failed command or timeout is still a factual execution and therefore receives
immutable EXEC provenance.

If the launcher fails before returning an execution result, no EXEC record is
created and the unexecuted disposable workspace is cleaned up.

If execution occurs but the returned argv/workspace cannot be mechanically
bound to the Controller-approved identities, no provenance is written and the
workspace is intentionally retained so a later materialization fails closed.

After successful provenance persistence the disposable workspace is removed so
another execution request can receive a fresh Snapshot materialization.

This slice still does not modify Phase B preflight.

In particular:

    controlled_execution_not_available

remains a blanket rejection in `preflight_phase_b_turn()`.

That gate cannot be removed merely because the standalone service exists:
`PhaseBPreflightResult` currently does not carry resolved execution requests.
The next integration slice must first make execution requests an explicit
Controller-resolved preflight output and define their transaction/recovery
boundary.

No Evidence or executed Check Result is created yet.

## Immediate Next Step

Phase 3D-1c-3b establishes the real linux_namespace_v1 process-isolation
launcher.

The next bounded goal is Phase 3D-1c-3c:

    CandidateControlledExecutionRequest
        ->
    Controller mechanical argv policy
        ->
    resolve authoritative Check
        ->
    fresh disposable Snapshot workspace
        ->
    linux_namespace_v1 launcher
        ->
    immutable execution provenance record

That layer must define exactly which executable surfaces are allowed and how
Snapshot-excluded project runtime dependencies are provisioned.

It must also persist factual execution identity before Phase B can reference the
result.

Only after execution provenance exists should preflight stop blanket-rejecting:

    controlled_execution_not_available

Executed Check Result persistence must remain disabled until its execution
metadata and Evidence references can be bound mechanically to that provenance.

Do not invoke the full Phase B model loop yet.
Do not begin audit-result verdict aggregation yet.
Do not begin the repair loop yet.
Do not modify task completion authority yet.

---

## Phase 3B Invocation Boundary

Phase A Task Auditor planning requires a fresh model invocation, but it must
not inherit Development Stage state-transition semantics.

The existing `StageExecutionService` already provides useful common invocation
capabilities:

- BudgetedClaudeRunner integration;
- API retry accounting;
- structured-output JSON schema support;
- Claude process PID tracking;
- active-call observability;
- context-guard monitoring;
- environment capability probing;
- invocation logging;
- configurable permission mode and allowed tools;
- fresh-session invocation.

However, `StageExecutionService` also owns Development Stage semantics through
`update_state_after_stage()` and session attribution.

Those semantics include mutations such as:

    status
    handoff_ready
    last_stage_result
    stage_count
    claude_session_id
    current_stage_session_id
    session_generation

They must not be applied to a Task Auditor Phase A planning invocation.

An unknown `call_kind` must also not silently become a Development session.

Therefore Phase 3B must not call the current StageExecutionService directly for
Task Auditor planning.

### Generic invocation layer

Before implementing Phase A planning, the shared model-call control plane
should be extracted into a stage-neutral service.

Conceptually:

    AutonomousInvocationService
        ↓
    BudgetedClaudeRunner
        ↓
    Claude Code

This generic layer owns only invocation-level concerns:

- environment capability probing;
- BudgetedClaudeRunner creation;
- budget restoration and accounting;
- API retry behavior;
- active_call lifecycle;
- Claude child-process PID;
- context guard monitoring;
- invocation log paths;
- segment_count;
- last_call_* metadata;
- returned BudgetedRunResult.

It does not interpret the model result as a Development Stage result.

It must not mutate:

- stage_count;
- handoff_ready;
- last_stage_result;
- current_plan_stage_id;
- current_plan_stage_title;
- recovery state;
- claude_session_id;
- current_stage_session_id;
- Development/finalizer/completion-audit session attribution.

StageExecutionService should consume this generic invocation layer and retain
its existing Stage-specific behavior after the generic invocation returns.

PhaseAPlanningService should consume the same generic invocation layer and
apply Task-Audit-specific structured-output validation instead.

### Session ownership

`call_kind` is observability metadata, not implicit session ownership.

The generic layer may record:

    active_call_kind
    last_call_kind

but it must not infer:

    unknown call_kind -> Development session

Development, finalizer, and legacy completion-audit session attribution remain
explicit responsibilities of their respective higher-level services.

Phase A uses a fresh session and does not require a resumable
`claude_session_id` in AutonomousState.

Its authoritative output is the Controller-validated immutable
`audit-plan.json`, not a reusable model session.

### Phase A input isolation

Phase A is a requirement-first planning call, not a repository inspection call.

Its initial model-visible input must be limited to:

- the exact Markdown bytes from the active frozen Requirement Revision, decoded
  as validated UTF-8;
- the Phase A candidate-plan protocol;
- the structured-output schema.

The initial Phase A call must not expose Development interpretation or
implementation evidence such as:

- product source code;
- existing tests;
- PLAN.json;
- HANDOFF.md;
- STAGE_RESULT.json;
- DECISIONS.md;
- Development completion claims;
- previous audit findings;
- repair history.

The Phase A invocation uses a fresh session. Built-in and MCP tools are disabled
mechanically through Claude Code's explicit zero-tool surface (`--tools ""`),
rather than relying on a prompt instruction not to inspect the repository.

Environment-capability probing is skipped entirely for Phase A, and the
invocation does not refresh persisted environment-capability state. The
environment-capability prompt is also omitted because the tool-less planning
call cannot use those capabilities.

The Phase A model does not own or return task identity, Audit Cycle identity,
Requirement Revision identity, Project Snapshot identity, or CHK identifiers.
Those remain Controller-owned and are attached only after candidate validation.

Phase A makes no Requirement verdict and no claim about current implementation
status. Its output is only a proposed set of checks for later independent Phase B
execution.

### Phase A workspace and planning service

The Phase A Claude process runs from a Controller-owned empty workspace under
the active audit cycle:

    <task-directory>/audit/cycle-NNN/phase-a-workspace/

The task runtime and product repository are separate roots by default. The
Controller nevertheless resolves both paths before every Phase A invocation and
fails closed if the workspace and product repository overlap in either
containment direction. This protects isolation when a custom state root is
misconfigured inside the product repository.

The workspace itself contains no copied Requirement files and no product files.
The authoritative frozen Requirement Markdown is supplied directly in the
Phase A prompt.

`PhaseAPlanningService` is intentionally thin. It:

1. loads the immutable `audit-context.json`;
2. loads the exact frozen Requirement Revision;
3. builds the requirement-first Phase A prompt;
4. validates the empty isolated workspace;
5. invokes the shared `AutonomousInvocationService` using a fresh session,
   `--tools ""`, no environment-capability prompt, structured output, and the
   isolated cwd;
6. strictly parses the candidate audit plan;
7. delegates Requirement-aware validation, Controller CHK assignment, identity
   binding, and immutable `audit-plan.json` persistence to `create_audit_plan()`.

A failed model invocation is an audit invocation failure. Missing, malformed, or
Controller-invalid structured output is an audit protocol failure. Neither is
converted into `insufficient_evidence`, because no valid Phase A plan exists yet.

### Intended Phase 3B flow

After the generic invocation boundary exists:

    frozen Requirement Revision
            +
    audit-context.json
            ↓
    PhaseAPlanningService
            ↓
    build requirement-first isolated prompt
            ↓
    AutonomousInvocationService
        resume_session_id = None
        call_kind = task_audit_phase_a
        structured JSON schema enabled
        Stage result protocol disabled
            ↓
    candidate structured output
            ↓
    parse_candidate_audit_plan()
            ↓
    create_audit_plan()
            ↓
    immutable audit-plan.json

Phase 3B still does not implement:

- Phase B check execution;
- Check Result JSON;
- Evidence persistence;
- audit-result.json;
- Verified Gate;
- repair loop;
- TASK_COMPLETE authority.

### Phase 3D-1c-3c-3b-1 — Durable Phase B execution reservation

Controlled execution is now admitted through the Phase B protocol boundary
without yet being executed by transaction reconciliation.

The Controller now:

1. resolves every execution request to an authoritative current-cycle Check
   and Requirement during Phase B preflight;
2. preserves those resolved requests in `PhaseBPreflightResult`;
3. reserves task-global `EXEC-NNNNNN` identities inside the immutable PBTXN
   intent before any execution occurs;
4. binds every reservation to the exact candidate execution-request index and
   candidate payload digest;
5. revalidates every persisted reservation against the authoritative
   current-cycle Check → Requirement binding;
6. allocates task-global EXEC identities after both already-persisted EXEC
   records and durable reservations in PBTXN intents across all Audit Cycles.

Execution reservations are deliberately separate from `planned_writes`.
An EXEC record contains factual runtime output and therefore cannot be modeled
as a deterministic precomputed CHK/EVID/Check Result write.

At the end of the reservation-only slice, reconciliation and direct commit
failed closed whenever `planned_executions` was non-empty. That temporary gate
prevented a Phase B transaction from committing before its requested controlled
executions actually occurred.

### Phase 3D-1c-3c-3b-2 — Controlled execution reconciliation

PBTXN reconciliation now owns the recovery boundary for reserved controlled
executions.

For each `planned_execution`:

1. if the reserved EXEC document already exists, reconciliation strictly
   revalidates its task, cycle, Requirement Revision, Project Snapshot,
   Requirement, Check, candidate-turn digest, request index, request text,
   method, and requested argv before reusing it;
2. if the reserved EXEC document is absent, reconciliation invokes the
   controlled-execution service with the exact reserved `EXEC-NNNNNN`
   identity;
3. the service refuses to execute unless that identity is the next persistable
   task-global EXEC identity;
4. reconciliation reloads the immutable EXEC document after service return and
   revalidates it before any ordinary Phase B authoritative write;
5. when a reserved EXEC is absent, a non-empty residual execution workspace
   fails closed rather than silently rerunning an execution whose factual
   persistence boundary is ambiguous;
6. when matching immutable EXEC provenance already exists, reconciliation
   reuses that fact even if disposable workspace cleanup did not finish.

Execution reconciliation happens before ordinary `planned_writes`. A crash
after durable EXEC persistence but before PBTXN commit therefore resumes by
reusing the same EXEC record and does not rerun the command.

This slice still does not create executed Check Results or interpret execution
output as Requirement evidence.

### Phase 3D-1c-3c-3c-1 — Execution-backed Evidence provenance

Task-Auditor Evidence may now carry a durable provenance edge back to one
immutable controlled execution.

`CandidateTaskAuditorObservation` uses `source_execution_id=EXEC-NNNNNN` for
`test_execution`, `runtime_interaction`, and `measurement` observations.
Static-inspection observations keep their previous serialized payload shape and
do not require an EXEC source.

Before an execution-backed Observation may enter a PBTXN, Controller preflight
reloads the referenced EXEC and mechanically verifies:

- execution identity;
- task identity;
- Audit Cycle;
- Requirement Revision;
- Project Snapshot;
- Requirement identity;
- Check identity;
- requested execution method.

No semantic conclusion is inferred from exit code, stdout, stderr, or execution
status. Those remain raw factual execution data for the Auditor to interpret.

Transaction reconciliation persists the validated EXEC identity into
`Evidence.source_execution_id`, and transaction recovery includes that field in
the semantic Evidence payload when present.

This slice still does not enable executed Check Result proposals.
`executed_result_not_available` remains the deliberate gate until Check Results
are explicitly bound to execution-backed Evidence and immutable EXEC provenance.

### Phase 3D-1c-3c-3c-2 — Executed Check Result provenance

Executed Phase B Check Result proposals now name one immutable
`execution_id=EXEC-NNNNNN`.

The candidate does not provide factual execution metadata. Controller preflight
reloads the referenced EXEC and mechanically verifies its task, Audit Cycle,
Requirement Revision, Project Snapshot, Requirement, and Check identities.

Every Evidence record referenced by that executed Result must also carry the
same `source_execution_id`.

Controlled-execution Check granularity follows the same provenance boundary. A Check intended for `test_execution`, `runtime_interaction`, or `measurement` should represent one independently executable verification action. Independent test suites, type checks, builds, browser scenarios, or measurement runs should be separate Checks rather than one Check Result spanning several EXEC identities.

If implementation inspection reveals that an immutable Phase A Check is too coarse to satisfy that rule, Phase B must not weaken execution provenance. It may instead register finer Phase B-added Checks, execute and finalize them independently, then disposition the coarse planned Check as `superseded` or `redundant` with `related_check_ids` preserving traceability.

During transaction reconciliation, the Controller reloads immutable EXEC
provenance and derives `CheckExecution` metadata from it:

- `execution_id`;
- requested method as the actual Check method;
- resolved executable path as the factual tool;
- execution start timestamp;
- execution completion timestamp.

The authoritative Check Result revalidates this provenance on persistence and
load.

Execution status, exit code, stdout, and stderr do not determine the semantic
Check outcome. The Task Auditor remains responsible for proposing the semantic
outcome from execution-backed Evidence; the Controller verifies provenance and
identity only.

The temporary `executed_result_not_available` gate is removed by this slice.

### Phase 3D-1d-1 — Phase B authoritative Auditor context

Phase B now has an explicit Controller-owned authoritative input-context
contract.

`build_phase_b_audit_context()` mechanically reconstructs the Auditor-visible
runtime state from:

- the immutable Audit Context;
- the exact frozen Requirement Revision;
- the current validated Project Snapshot;
- the immutable Phase A audit plan;
- Controller-registered Phase B-added Checks;
- immutable Evidence;
- immutable Check Results;
- immutable controlled-execution provenance.

The context builder asserts that the live auditable repository still matches
the Project Snapshot bound to the Audit Cycle before returning context.

It also fails closed when controlled execution or Evidence provenance does not
match the active task, Requirement Revision, Project Snapshot, Requirement, or
authoritative Check universe.

Development-control history is deliberately not loaded into the authoritative
Phase B context. In particular, the context does not obtain verification
authority from:

- PLAN.json;
- HANDOFF.md;
- STAGE_RESULT.json;
- DECISIONS.md;
- Development completion claims;
- prior Development conversation state;
- repair reasoning.

`build_phase_b_audit_prompt()` renders the frozen Requirements as the sole
semantic product authority, while rendering the Phase A audit plan as a
verification strategy rather than proof.

Existing EXEC records are exposed as raw factual data, including command,
status, exit code, stdout, stderr, and timestamps. The prompt explicitly states
that these facts do not mechanically determine Evidence or Check Result
semantics.

`phase_complete=true` remains only a candidate claim that Phase B requires no
further interaction. It is not `audit-result.json`, Verified Gate approval, or
`TASK_COMPLETE`.

This slice defines context and prompt construction only. It does not yet invoke
the Phase B Auditor or implement the multi-turn orchestration loop.

### Phase 3D-1d-2a — Snapshot-only Phase B product view

Phase B inspection no longer needs to depend on exposing the live product
repository directly to the independent Auditor.

The existing verified Project Snapshot materializer is reused to construct the
inspection bytes. After materialization and integrity verification, the
Controller atomically moves that verified copy from the temporary controlled
execution workspace name to a distinct:

    phase-b-product-view/

directory inside the Audit Cycle.

This deliberately separates two filesystem lifecycles:

    phase-b-product-view/
        independent Auditor inspection

    phase-b-execution-workspace/
        controlled execution and crash recovery

The product view contains only paths represented by the Project Snapshot.
Consequently Controller-owned `.agent` state and Git metadata are absent.

The copied regular files remain byte-independent from the authoritative live
repository. Safe repository-internal relative symlinks retain the same rules as
controlled-execution materialization.

Publishing the inspection view releases the controlled-execution workspace
path before returning, so later EXEC reconciliation can independently
materialize the same frozen Project Snapshot without colliding with Auditor
inspection state.

This slice creates and cleans the snapshot-only product view only. The Phase B
invocation profile is switched to that view in the following integration slice.

### Phase 3D-1d-2b — Snapshot-only Phase B access boundary

The Phase B invocation profile now exposes the verified
`phase-b-product-view/` rather than the live product repository.

The live repository remains Controller input for Project Snapshot validation
and materialization only. It is no longer placed in Phase B
`additional_directories`.

The mechanically available Phase B product-inspection surface is therefore:

    isolated Phase B cwd
            +
    snapshot-only phase-b-product-view/
            +
    Read / Glob / Grep

The product view contains only Project Snapshot paths. Controller-owned `.agent`
state and Git metadata are not present in that filesystem view.

`PhaseBInvocationProfile` carries the `PhaseBProductView` object so the future
Phase B invocation service can clean up exactly the view it created.

The product view is intentionally one-invocation state rather than durable
audit state. The future single-turn Phase B service must clean it in a
`finally` boundary after the model call, whether the call succeeds or fails.

The Phase B prompt likewise names the verified snapshot-only product view
instead of describing the live repository as Auditor-visible.

This slice still does not invoke the Task Auditor.

### Phase 3D-2c — Single-turn Phase B Auditor invocation

The Controller now has a dedicated service for exactly one independent Phase B
Task Auditor invocation.

Each call mechanically performs:

    authoritative Phase B context reconstruction
            ↓
    fresh snapshot-only Phase B product view
            ↓
    authoritative Phase B prompt rendering
            ↓
    fresh structured Claude invocation
    (or same-session bounded correction after atomic preflight rejection)
            ↓
    strict CandidatePhaseBTurn parsing

A normal invocation uses:

- `resume_session_id=None`;
- Claude safe mode;
- `Read`, `Glob`, and `Grep` only;
- the isolated Phase B cwd;
- the snapshot-only product view as the only additional product directory;
- no environment-capability prompt;
- the strict `CandidatePhaseBTurn` JSON Schema.

The live product repository is never passed to the Auditor as an additional
directory.

The snapshot-only product view has one-invocation lifetime. The service removes
it in a `finally` boundary after success, model failure, protocol failure, or a
raised invocation exception.

The service returns only the parsed non-authoritative candidate turn and
invocation-level state.

It does not preflight or persist candidate actions, execute product commands,
create Evidence or Check Results, interpret `phase_complete=true` as audit
completion, produce Requirement verdicts, or decide `TASK_COMPLETE`.

The Phase B orchestration loop consumes the candidate turn, reconciles
Controller-owned state, rebuilds authoritative context, and invokes another
independent fresh turn after every successful commit. The service also accepts
a resume identity only for the bounded correction of a candidate that
Controller preflight rejected atomically before any authoritative write.

### Phase 3D-3a — Phase B multi-turn orchestration loop

The Controller now has a bounded Phase B interaction-loop service connecting
the previously independent Phase B layers.

The surrounding caller owns the existing task-level autonomous Controller lock
for the complete orchestration call. The orchestration service deliberately
does not acquire a nested autonomous lock.

This keeps one serialization boundary across:

    incomplete PBTXN recovery
            ↓
    independent Auditor invocation
            ↓
    Phase B preflight
            ↓
    durable PBTXN intent creation
            ↓
    controlled execution / authoritative reconciliation
            ↓
    PBTXN commit
            ↓
    next fresh Auditor invocation

A preflight-rejected candidate creates no transaction and is the sole
exception: its bounded protocol correction resumes the same Auditor session
with structured validator feedback. After a successful commit the resume
identity is cleared and the next normal turn is fresh.

On entry, the service first searches for the sole incomplete current-cycle
PBTXN. If present, it reconciles that durable intent before any new model call.

A recovered non-terminal turn continues into a new fresh Auditor interaction.
A recovered terminal turn returns the already-durable
`phase_complete=true` interaction claim without repeating the model call.

Every newly accepted Auditor turn, including an action-free terminal turn, is
preflighted, durably recorded as a PBTXN, and fully reconciled before the loop
acts on `phase_complete`.

Two separate limits are explicit:

    model_max_turns
        maximum Claude turns inside one Auditor invocation

    max_interactions
        maximum committed non-terminal Phase B interactions in one
        orchestration run; rejected protocol corrections do not consume it

Exhausting the interaction limit fails closed after preserving all already
committed transactions.

`phase_complete=true` remains only the end of the Phase B interaction. This
service does not create `audit-result.json`, aggregate Requirement verdicts,
implement the Verified Gate, repair the product, or decide `TASK_COMPLETE`.

#### Phase B Controller-owned identity lifecycle

Phase B is a multi-turn Controller-mediated protocol.

A Controller-owned `CHK`, `EXEC`, or `EVID` identity may be consumed by the
Auditor only after the candidate turn that creates it has been accepted and
durably persisted by the Controller, and that identity is exposed again in a
later fresh Phase B turn.

The authoritative lifecycle is:

```text
add_check proposal
    -> Controller assigns CHK
    -> later fresh Phase B turn may reference CHK

static Observation
    -> Controller assigns EVID
    -> later fresh Phase B turn
    -> final Check Result references EVID

execution_request
    -> Controller assigns EXEC
    -> later fresh Phase B turn
    -> Observation references EXEC
    -> Controller assigns EVID
    -> later fresh Phase B turn
    -> final Check Result references EXEC + EVID
```

Therefore one candidate turn must never predict, invent, pre-allocate, or
consume a Controller-owned identity that is being created by that same turn.

`phase_complete=true` is accepted only for an action-free candidate turn when
the authoritative current-cycle Check state contains no outstanding Checks.

### Phase 3D-4a — Audit Result schema and mechanical verdict validation

The runtime now defines the candidate and authoritative in-memory schema for a
whole Audit Cycle result.

The semantic automated Requirement verdict remains Task-Auditor-owned.

The Controller validates the proposal mechanically against the current
authoritative audit context rather than deriving Requirement meaning from
individual Check outcomes.

The candidate protocol contains no Controller-owned task, Audit Cycle,
Requirement Revision, Project Snapshot, or fingerprint identities. Those are
injected only after successful validation.

For each tracked Requirement the candidate records:

- `automated_verdict`;
- materially considered `check_ids`;
- materially considered `evidence_ids`;
- normative `clause_coverage`;
- `precondition_usage`;
- explicit Verification Constraint results;
- executed `challenge_check_ids`;
- explicit contradictory-Evidence exclusions;
- `material_uncertainties`;
- rationale.

The automated verdict values are:

    verified
    confirmed_gap
    insufficient_evidence
    not_required

Pure manual Requirements must use `not_required`.

Auto and hybrid Requirements must not use `not_required`.

For a proposed `verified` automated verdict the Controller mechanically
requires:

1. every current-cycle Check has an authoritative final Check Result;
2. every referenced Check and Evidence belongs to the same Requirement and
   current audit identity;
3. every authoritative `REQ`, `ACC-*`, and `FAIL-*` clause has explicit
   Evidence coverage;
4. Evidence used as verified clause coverage is supporting Evidence;
5. Preconditions used by materially considered Checks are explicitly traced;
6. every authoritative `VC-*` has a satisfied result backed by Evidence;
7. at least one declared challenge Check is actually `role=challenge` and
   `disposition=executed`;
8. verification Evidence includes independent `producer=task_auditor`
   Evidence;
9. current contradictory Evidence is absent or explicitly excluded through the
   narrow supported exclusion protocol;
10. no material uncertainty remains.

A `confirmed_gap` proposal must identify current non-excluded contradictory
Evidence.

`insufficient_evidence` remains a semantic Auditor verdict for cases where a
confirmed implementation violation was not established but the Verified Gate
cannot be satisfied.

The Controller still does not infer semantic Requirement satisfaction from
`EXEC` exit codes, individual Evidence outcomes, or vote-counting across Check
Results.

Two deterministic fingerprints are attached to the authoritative in-memory
Audit Result:

    audit_input_fingerprint
        canonical SHA-256 over Controller audit identity, exact frozen
        Requirement sources, and the complete Project Snapshot manifest

    audit_plan_fingerprint
        canonical SHA-256 over the authoritative Audit Plan document

This phase does not yet persist `audit-result.json` or update
`requirement-state.json`. Those state transitions remain a separate integration
step so immutable audit verdict persistence and mutable Requirement State
updates can be tested independently.

### Phase 3D-4b1 — Immutable Audit Result persistence and Requirement State application

An already Controller-validated `AuditResultDocument` can now be durably
applied to one current Audit Cycle.

The operation requires the surrounding task-level Controller lock and uses this
write order:

    validate Audit Result / Requirement State context
            ↓
    create or reuse exact immutable audit-result.json
            ↓
    mechanically apply automated Requirement verdicts
            ↓
    atomically save mutable requirement-state.json

The immutable path is:

    audit/cycle-NNN/audit-result.json

If an Audit Result already exists, it may only be reused when its fully parsed
document is exactly equal to the validated result being applied. Different
content fails closed.

This ordering deliberately supports crash recovery.

If the process crashes after `audit-result.json` is durable but before
`requirement-state.json` is updated, retrying the operation:

1. reloads and revalidates the existing immutable Audit Result;
2. requires exact equality with the intended result;
3. reapplies the automated statuses to current Requirement State;
4. preserves the current human-verification side;
5. atomically saves Requirement State only when its derived value changes.

Automated verdicts map directly onto the existing mechanical Requirement State
status vocabulary:

    verified              -> verified
    confirmed_gap         -> confirmed_gap
    insufficient_evidence -> insufficient_evidence
    not_required          -> not_required

`set_automated_status()` remains responsible for deriving `final_status`.

For hybrid Requirements, applying the automated verdict preserves any existing
human status.

For manual Requirements, `not_required` preserves the pending/verified/rejected
human side.

This phase still does not invoke the final Task Auditor verdict call, perform
human verification, call `task_requirements_complete()`, or grant
`TASK_COMPLETE`.

### Phase 3D-4b2 — Fresh final Task Auditor verdict invocation

A completed Phase B interaction loop can now transition into one independent
final whole-cycle Requirement-verdict invocation.

The transition requires a durably accepted terminal Phase B turn:

    phase_complete_requested = true
    final_turn.phase_complete = true

Before creating the final model invocation, the Controller rebuilds the complete
authoritative Phase B context and requires:

    outstanding_check_ids = []

Therefore every current Phase A or Phase B Check already has an authoritative
final Check Result before the Auditor is asked for whole-Requirement verdicts.

The final verdict call is deliberately a fresh session:

    resume_session_id = None

It does not rely on conversation memory from any Phase B interaction.

The final invocation receives:

- exact frozen authoritative Requirement sources;
- current audit identity;
- complete Project Snapshot;
- immutable Audit Plan;
- Phase B-added Checks;
- authoritative Evidence;
- authoritative Check Results;
- controlled-execution raw facts;
- snapshot-only read access through the existing Phase B access boundary.

The product remains read-only and the live repository is not directly exposed
to the Auditor.

The final model output is restricted to:

    CandidateAuditResult

It cannot request more executions, add Checks, create Evidence, repair the
product, or claim task completion.

The Controller then performs:

    parse_candidate_audit_result()
        ↓
    validate_candidate_audit_result()
        ↓
    persist_audit_result_and_apply_requirement_state()

A candidate that fails the mechanical Requirement-verdict validation is not
persisted.

The snapshot-only product view is cleaned in all success and failure paths.

The surrounding autonomous Controller lock remains responsible for protecting
the full invocation and subsequent state mutation, matching the existing
invocation-state ownership model.

This completes the main Task Auditor data path from Phase A planning through
final Requirement State updates.

It still does not call `task_requirements_complete()`, grant the task-level
Verified Gate, emit `<LONG_AGENT_TASK_COMPLETE>`, or replace legacy completion
authority.

### Phase 3D-5a — Controller Verified Gate evaluator

The runtime now has a read-only task-level Controller Verified Gate evaluator.

The evaluator does not trust `requirement-state.json` by itself.

Before using Requirement final statuses it mechanically proves that:

1. an explicitly active vNext Requirement Revision exists;
2. the active Requirement Revision is the same revision bound to the Audit
   Cycle;
3. the live repository still matches the Audit Cycle Project Snapshot through
   the authoritative Phase B context reconstruction;
4. the immutable `audit-result.json` can be reconstructed as a
   `CandidateAuditResult` and still passes the complete current
   Requirement-level mechanical validation;
5. the revalidated `AuditResultDocument` is exactly equal to the persisted
   immutable Audit Result, including deterministic fingerprints;
6. `requirement-state.json` belongs to the same Requirement Revision, Project
   Snapshot, and Audit Cycle;
7. frozen Requirements, Audit Result, and Requirement State contain exactly the
   same Requirement IDs;
8. each mutable Requirement State `required` flag and `verification` mode still
   matches the frozen authoritative Requirement;
9. each mutable `automated_status` exactly matches the immutable Audit Result
   `automated_verdict`.

Only after those consistency checks does the task-level Gate inspect
`final_status`.

The Controller returns one structured `VerifiedGateDecision`:

    blocked
        at least one Required Requirement has final_status=blocked

    pending
        no Required blocker exists, but at least one Required Requirement has
        final_status=pending

    allowed
        every Required Requirement has final_status=verified

Decision precedence is:

    blocked > pending > allowed

Non-required Requirements do not prevent `allowed`, but their own use of the
`verified` label remains governed by the same Requirement-level Verified Gate.

The decision records:

- task ID;
- Audit Cycle;
- Requirement Revision;
- Project Snapshot;
- Required blocking Requirement IDs;
- Required pending Requirement IDs.

`completion_allowed` is derived only from `status == "allowed"`.

This phase is intentionally read-only. It does not save autonomous state,
rewrite Requirement State, emit `<LONG_AGENT_TASK_COMPLETE>`, or change legacy
completion routing.

The next integration step may consume this Controller-owned decision to migrate
vNext task-completion authority without reimplementing Gate semantics.

### Phase 3D-5b0 — vNext Audit Cycle resume/bootstrap resolution

The autonomous completion seam can be entered repeatedly after interruption or
resume.

It must not call `bootstrap_audit_runtime()` unconditionally because bootstrap
always allocates:

    fresh Project Snapshot
        +
    fresh Audit Cycle

Blind bootstrap would bypass already-durable Phase B transaction and execution
recovery state.

The Controller now resolves Task Audit entry before future CLI integration.

Resolution modes are:

    legacy
        no explicitly active Requirement Revision exists

    resumed
        the latest Audit Cycle belongs to the active Requirement Revision,
        the live repository still exactly matches its Project Snapshot, and
        current Requirement State matches the same audit identity

    bootstrapped
        a vNext Requirement Revision is active but no resumable current Audit
        Cycle exists

A fresh cycle is intentionally bootstrapped when:

- no prior Audit Cycle exists;
- the latest cycle belongs to a different Requirement Revision;
- the live repository has drifted from the latest active-revision Project
  Snapshot.

Project drift represents a different product state and therefore requires a
fresh complete audit rather than reuse of stale Evidence.

The resolver considers only the highest existing Audit Cycle as the current
resume candidate. It does not silently fall back to an older cycle.

If the latest active-revision cycle still matches the live Project Snapshot but
its current Requirement State is missing, malformed, or identity-inconsistent,
resolution fails closed instead of hiding corruption by allocating another
cycle.

The resolver invokes no model and grants no completion authority.

Its purpose is to preserve the meaning of existing durable recovery:

    interruption
        ↓
    re-enter completion seam
        ↓
    same active REQREV + same live SNAP
        ↓
    resume same Audit Cycle
        ↓
    Phase B/PBTXN recovery remains reachable

This layer is the prerequisite for routing vNext tasks through the complete Task
Auditor runtime without creating a new Audit Cycle on every autonomous resume.

### Phase 3D-5b1 — Resume-aware Task Auditor runtime coordinator

The complete Task Auditor service stack now has one resume-aware runtime
coordinator.

This coordinator does not create another orchestration checkpoint format.
Instead it treats the existing durable audit artifacts as the state machine:

    audit-plan.json
    Phase B PBTXN journal
    audit-result.json

Entry first uses the vNext Audit Cycle resolver.

A legacy resolution returns immediately without invoking any Task Auditor
service.

For a vNext Audit Cycle the coordinator evaluates checkpoints in this order.

If `audit-result.json` already exists:

    skip Phase A
    skip Phase B
    skip Final Verdict
    run Verified Gate only

This makes a crash after Audit Result persistence but before Gate evaluation
idempotently resumable.

If no Audit Result exists and no `audit-plan.json` exists:

    require no Phase B transaction journal
    run Phase A

A Phase B journal before an Audit Plan is treated as corruption and fails
closed.

If an Audit Plan already exists:

    mechanically reload and validate it
    do not rerun Phase A

The coordinator then loads the complete strict Phase B PBTXN sequence.

A committed transaction whose persisted `candidate_turn.phase_complete` is
true is treated as a durable terminal Phase B checkpoint only when:

- exactly one committed terminal transaction exists;
- it is the final PBTXN journal entry.

When such a checkpoint exists, the coordinator reconstructs a
`PhaseBOrchestrationRunResult` without another Phase B model invocation and
continues directly to Final Verdict.

This closes the previous narrow crash window:

    terminal PBTXN committed
        ↓
    process crashes before Final Verdict
        ↓
    autonomous resume
        ↓
    same terminal PBTXN reconstructed
        ↓
    no duplicate Auditor turn
        ↓
    Final Verdict

An incomplete terminal PBTXN is deliberately not reconstructed by the
coordinator. It is passed back to `PhaseBOrchestrationService`, whose existing
reconciliation logic owns incomplete transaction recovery.

After a terminal Phase B result, the coordinator runs the fresh Final Verdict
service and then the Controller Verified Gate.

AutonomousState is threaded through every model invocation and returned to the
caller.

The result explicitly reports whether Phase A, Phase B, and Final Verdict ran
during the current coordinator call and whether a committed terminal PBTXN was
reused.

This layer still does not:

- modify `AutonomousState.status` to `completed`;
- emit `<LONG_AGENT_TASK_COMPLETE>`;
- replace the legacy Completion Audit path;
- decide repair or human-verification routing.

The next integration phase can bind this coordinator to the autonomous
completion seam while keeping final completion authority migration as a
separate change.

### Phase 3D-5b2a — Task Audit runtime decision

Verified Gate output is now translated into a pure Controller runtime decision
before any AutonomousState mutation occurs.

The decision actions are:

    complete
    repair_required
    human_required

Mapping is mechanical:

    Verified Gate allowed
        -> complete

    Verified Gate blocked
        -> repair_required

    Verified Gate pending
        -> human_required

The ordering remains:

    repair
        >
    final human verification
        >
    task completion

A blocked Gate may simultaneously identify pending manual or hybrid
Requirements. Those pending Requirements are preserved in the runtime decision,
but repair remains the next action. Human verification is deferred until
automated blockers have been cleared by a later full re-audit.

The decision layer validates Gate invariants and fails closed if:

- an allowed Gate contains blocking or pending Requirements;
- a blocked Gate contains no blocking Requirement;
- a pending Gate contains a blocking Requirement;
- a pending Gate contains no pending Requirement;
- an unsupported Gate status appears.

The runtime decision preserves the complete audit identity:

    task_id
    audit_cycle
    requirement_revision_id
    project_snapshot_id

and the exact blocking and pending Requirement IDs.

This module is deliberately side-effect free. It does not:

- mutate AutonomousState;
- save autonomous-state.json;
- create pending human input;
- create repair-request.json;
- revise PLAN.json;
- emit TASK_COMPLETE.

Subsequent adapters consume this decision:

    repair_required
        -> repair-request / PLAN revision path

    human_required
        -> Requirement human-verification path

    complete
        -> final completion-authority adapter

### Phase 3D-5b2b — Immutable repair-request foundation

A Controller-owned immutable repair-request layer now bridges a completed
blocking Task Audit to later Development repair planning.

The persisted sequence uses Controller-owned identifiers:

    RRQ-000001
    RRQ-000002
    ...

Each request is stored under:

    audit/repair-requests/RRQ-NNNNNN/repair-request.json

A repair request binds:

    task_id
    repair_round
    requirement_revision_id
    source_project_snapshot_id
    source_audit_cycle
    source_audit_result
    blocking_requirements
    full_reaudit_after_repair

Each automated blocker preserves the authoritative Task Auditor references:

    requirement_id
    blocker_type
    source
    check_ids
    evidence_ids

Protocol v0.1 currently materializes these automated blocker types:

    confirmed_gap
    insufficient_evidence

Creation is mechanically cross-checked against all three authoritative
surfaces:

    TaskAuditRuntimeDecision
    Requirement State
    immutable Audit Result

The blocking Requirement set must match exactly. The Audit Result automated
verdict must match Requirement State, and the Requirement Revision, Project
Snapshot, Audit Cycle, and task identity must all agree.

Repair-request persistence is immutable and resume-safe:

- the same Audit Cycle with the same authoritative blocker payload reuses the
  existing repair request;
- a conflicting payload for an already represented Audit Cycle fails closed;
- a later Audit Cycle receives the next contiguous RRQ identifier and repair
  round;
- malformed or non-contiguous persisted repair-request history fails closed.

The repair request deliberately does not determine how to repair the product.
It does not:

- mutate AutonomousState;
- modify PLAN.json;
- create PLAN_REVISION_REQUEST.json;
- choose files or implementation changes;
- invoke Development;
- grant TASK_COMPLETE.

Its role is only to state which required Requirements currently prevent task
completion and which authoritative audit facts support that conclusion.

The architecture also defines `human_rejected` as a repair blocker. That path
is intentionally not synthesized yet. A human rejection must first be captured
through the dedicated Human Requirement verification and Human Evidence
runtime. Until that foundation exists, a pure human-rejection repair blocker
fails closed rather than manufacturing unsupported Evidence.

The resulting control flow is:

    Verified Gate
        ↓
    repair_required
        ↓
    immutable repair-request.json
        ↓
    future PLAN repair bridge
        ↓
    Development
        ↓
    fresh Project Snapshot
        ↓
    fresh full Task Audit

### Phase 3D-5b2c0 — PLAN repair coverage metadata

`AutonomousPlanStage` now has explicit structural repair metadata:

    repair_for: list[str]

Ordinary Development stages use:

    repair_for = []

Supplemental repair stages may reference one or more authoritative Requirement
IDs:

    stage-009
        repair_for:
            REQ-017
            REQ-020

`repair_for` is coverage metadata only. It expresses which Task Audit blockers
a Development stage intends to address. It does not claim that any Requirement
has been repaired or verified.

Requirement IDs in `repair_for` are strictly validated and duplicates are
rejected.

The metadata participates in PLAN semantics:

- changing `repair_for` is a `stage_structure` change;
- a stage whose `repair_for` changes is not treated as semantically unchanged
  during PLAN revision runtime-state merging;
- existing ordinary PLAN revision behavior remains unchanged and continues to
  require its normal human-review path.

Development stage prompts now expose repair coverage when present so a repair
stage can see the blocking Requirement IDs assigned to it. The prompt explicitly
states that coverage does not constitute Requirement satisfaction.

This phase adds only the structural metadata foundation. It does not:

- create repair PLAN proposals;
- validate repair-request coverage;
- automatically apply PLAN revisions;
- route Development into repair;
- modify autonomous completion authority.

A later repair PLAN bridge will use this metadata to mechanically require that
every blocking Requirement in an immutable repair request is covered by at
least one newly appended repair stage.

### Phase 3D-5b2c1 — Repair PLAN proposal validation

A pure Controller validation layer now defines the contract for
Development-authored repair PLAN proposals.

`RepairPlanProposal` binds:

    repair_request_id
    task_id
    base_plan_revision
    proposed_plan

The proposal represents Development planning output. Development remains
responsible for deciding:

- root cause;
- repair strategy;
- number of supplemental stages;
- stage objectives;
- dependencies;
- acceptance criteria;
- verification commands;
- grouping of blocking Requirements across repair stages.

The Controller does not repair or rewrite an invalid proposal.

Before a repair PLAN can later be applied, the validator mechanically requires:

1. the proposal task identity matches both the current PLAN and repair request;
2. the proposal references the current latest repair request;
3. `base_plan_revision` matches the authoritative current PLAN revision;
4. the proposed PLAN revision is exactly `base_plan_revision + 1`;
5. the current PLAN is fully completed before repair stages are appended;
6. the authoritative PLAN objective is unchanged;
7. every historical Stage is preserved exactly, including runtime state;
8. at least one new supplemental repair Stage is appended;
9. every new Stage starts with clean Controller-owned runtime state;
10. every new Stage declares non-empty `repair_for` coverage;
11. `repair_for` may reference only blockers from the selected repair request;
12. every blocking Requirement in the repair request is covered by at least one
    appended repair Stage.

One repair Stage may cover multiple blocking Requirements and one Requirement
may be covered by multiple repair Stages. Coverage metadata describes intended
repair scope only and does not establish Requirement satisfaction.

The runtime validation entry point loads:

    authoritative current PLAN
    latest durable repair request

and rejects proposals that reference an older repair request.

This phase is deliberately read-only. It does not:

- save PLAN.json;
- merge or normalize a candidate PLAN;
- save AutonomousState;
- create PLAN_REVISION_REQUEST.json;
- invoke Development;
- route the autonomous graph;
- grant TASK_COMPLETE.

Unlike ordinary human-approved PLAN revision handling, the repair validator does
not use `merge_approved_plan()` to repair Development-authored runtime fields.
A repair proposal must already satisfy the stricter append-only repair contract
before the Controller can accept it.

The next layer will provide an immutable application transaction around an
already validated repair proposal before authoritative PLAN.json is changed.

### Phase 3D-5b2c2a — Crash-recoverable repair PLAN application

A validated repair PLAN can now be applied through a dedicated
Controller-owned transaction.

The durable ordering is:

    immutable application intent
        ↓
    authoritative PLAN.json
        ↓
    AutonomousState PLAN progress mirror
        ↓
    immutable commit marker

The application intent binds:

    repair_request_id
    task_id
    repair_round
    repair request digest
    repair PLAN proposal digest
    base PLAN revision
    resulting PLAN revision
    exact Development-authored proposal
    exact current PLAN
    exact resulting PLAN
    created_at

The intent is persisted before either authoritative mutable file is changed.

The application transaction reuses the strict repair PLAN proposal validator.
It does not normalize, merge, or rewrite a Development-authored repair PLAN.

Recovery is mechanical.

If authoritative PLAN.json still equals the intent's current PLAN:

    write the exact resulting PLAN

If PLAN.json already equals the resulting PLAN:

    reuse it

If PLAN.json matches neither:

    fail closed

AutonomousState uses the same before/after model for its PLAN progress mirror.

If state still reflects the previous PLAN:

    synchronize and persist the resulting PLAN progress

If state already reflects the resulting PLAN:

    reuse it

If state reflects neither:

    fail closed

The transaction verifies both authoritative files before writing the final
commit marker.

A state persistence failure after PLAN.json has already advanced is recoverable.
The caller-owned AutonomousState object is not mutated until the durable state
write succeeds. This prevents an interrupted transaction from leaving in-memory
state ahead of autonomous-state.json.

The transaction also requires an incomplete application to continue referencing
the latest repair request. A newer repair request makes an uncommitted older
application stale and it fails closed.

After commit, the application transaction is considered complete. Later normal
Development execution may legitimately mutate PLAN runtime fields, so replay of
a committed application does not compare the live PLAN against the original
resulting PLAN or attempt to roll Development progress backward.

The immutable commit is bound to the intent through:

    repair_request_id
    task_id
    repair_round
    repair request digest
    proposal digest
    base PLAN revision
    resulting PLAN revision

A mismatched or tampered commit fails closed.

This phase owns only the narrow mutation authority required to converge PLAN.json
and its AutonomousState progress mirror. It does not:

- invoke Development;
- alter autonomous graph routing;
- consume or enforce the autonomous repair-round limit;
- create human input;
- use the ordinary human PLAN revision workflow;
- call merge_approved_plan();
- modify Requirement State;
- perform Task Audit;
- grant TASK_COMPLETE.

The surrounding task-level Controller lock must remain held across intent
creation and reconciliation.

The next runtime bridge will use a committed repair PLAN application as the
durable prerequisite for routing execution into the newly appended Development
repair stages.

### Phase 3D-5b2c3 — Development repair-planning invocation

Task Audit repair planning now has a dedicated fresh Development invocation.

The control boundary is:

    immutable Repair Request
            +
    current authoritative PLAN
            ↓
    Development repair-planning prompt
            ↓
    AutonomousInvocationService
        fresh session
        structured JSON schema
        Read / Glob / Grep only
            ↓
    RepairPlanProposal
            ↓
    Controller mechanical validation
            ↓
    ValidatedRepairPlanProposal

This invocation is deliberately distinct from ordinary Development Stage
execution.

It does not execute a PLAN stage, edit the repository, run implementation
commands, update HANDOFF.md, process Stage Results, perform verification, or
apply PLAN progress.

Development owns the semantic planning work:

- inspect current implementation and repository context;
- reason about likely root causes;
- choose repair strategy;
- decompose the repair into supplemental stages;
- define dependencies;
- define acceptance criteria;
- define verification commands;
- map each new stage to intended blocking Requirement coverage through
  `repair_for`.

The Controller continues to own the mechanical contract:

- exact Repair Request identity;
- task identity;
- base and resulting PLAN revisions;
- exact historical PLAN prefix preservation;
- append-only repair stages;
- fresh runtime state on appended stages;
- valid dependency structure;
- `repair_for` membership;
- complete blocking Requirement coverage.

`repair_for` remains intended repair coverage only. It is never interpreted as
evidence that a Requirement has been satisfied.

The planning invocation uses a fresh model session and grants only:

    Read
    Glob
    Grep

The model therefore may inspect the current product repository but cannot modify
it through the invocation tool surface.

The invocation uses `RepairPlanProposal.model_json_schema()` as structured
output and then validates the returned object again with Pydantic before
delegating to `validate_repair_plan_proposal_runtime()`.

Missing structured output, schema-invalid output, a proposal for the wrong
Repair Request, or any Controller-invalid proposal fails closed.

The shared `AutonomousInvocationService` retains ownership of invocation-level
runtime accounting and persistence, including model budget usage, call metadata,
and segment accounting. Repair planning does not reinterpret those fields as
Development Stage state.

Repair planning does not:

- persist or apply the proposed PLAN;
- create a repair PLAN application transaction;
- mutate PLAN.json;
- alter autonomous graph routing;
- consume the repair-round limit;
- create human input;
- perform Task Audit;
- grant TASK_COMPLETE.

The next layer will orchestrate:

    repair planning
        -> validated proposal
        -> repair PLAN application transaction

while recovering an already-created application transaction without invoking
Development planning again.

### Phase 3D-5b2c4 — Repair orchestration bridge

The autonomous repair path now has a Controller-owned orchestration layer that
connects Development repair planning to the crash-recoverable repair PLAN
application transaction.

The control flow is:

    latest immutable Repair Request
                ↓
        application intent exists?
          ├─ yes
          │    ↓
          │  reconcile existing application
          │  without invoking Development again
          │
          └─ no
               ↓
          Development repair planning
               ↓
          validated RepairPlanProposal
               ↓
          create immutable application intent
               ↓
          reconcile PLAN + AutonomousState
               ↓
          immutable application commit

The latest Repair Request is always selected from the contiguous authoritative
Repair Request history.

The application intent is the durable recovery boundary.

Once `intent.json` exists for the latest Repair Request, the orchestration layer
must not invoke Development repair planning again. Recovery resumes only through
`reconcile_repair_plan_application()`.

This prevents a crash after planning or partial PLAN application from producing
a second semantic repair proposal for the same repair round.

A committed application is also replayed through the same reconciliation API.
The underlying application transaction treats the commit as proof that PLAN and
AutonomousState application completed and does not overwrite legitimate later
Development PLAN runtime progress.

The orchestration layer explicitly fails closed if an application `commit.json`
exists without its required `intent.json`. Such a state represents a corrupted
transaction journal and must not trigger a new Development planning call.

For a new repair application, the `AutonomousState` returned by the Development
repair-planning invocation is passed forward into application reconciliation.
This preserves invocation-level model budget and call accounting already owned
and persisted by `AutonomousInvocationService`.

The orchestration layer owns only sequencing and recovery selection. It does
not directly:

- write PLAN.json;
- write autonomous-state.json;
- merge or sanitize a proposed PLAN;
- create ordinary PLAN revision requests;
- execute Development repair stages;
- mutate autonomous graph routing;
- enforce the maximum repair-round policy;
- create human verification requests;
- run Task Audit;
- grant TASK_COMPLETE.

Direct PLAN and AutonomousState application authority remains isolated inside
the repair PLAN application transaction.

The completed repair control plane is now:

    Task Audit blocker
        ↓
    immutable Repair Request
        ↓
    Development repair planning
        ↓
    Controller RepairPlanProposal validation
        ↓
    Repair orchestration bridge
        ↓
    immutable application intent
        ↓
    crash-recoverable PLAN/state application
        ↓
    immutable application commit

The next layer is runtime routing: after a committed repair PLAN exists, the
Controller must place autonomous execution back into a Development-ready state
so the newly appended repair stages can execute before the next full Task Audit.

### Phase 3D-5b2c5 — Repair runtime routing

A committed repair PLAN can now be handed back to the ordinary autonomous
Development runtime without granting the repair transaction graph authority.

The routing boundary is:

    committed repair PLAN application
                ↓
    authoritative PLAN/runtime validation
                ↓
    Development-ready AutonomousState
                ↓
    existing ordinary Development routing

For a newly committed repair PLAN, the state is converted from the exhausted
PLAN position into the runtime shape already used for advancing to another
persistent PLAN stage:

    status = paused
    handoff_ready = true
    last_stage_result = stage_complete
    current_plan_stage_id = null
    current_plan_stage_title = null
    pending_input_type = stage_decision
    failure_kind = null
    last_error = null
    last_plan_error = null

No new autonomous status or repair-specific graph state is introduced.

This allows the existing routing and DevelopmentStageService path to select the
next dependency-ready pending stage from the authoritative repaired PLAN.

The routing operation is idempotent.

If the exact committed repair PLAN remains authoritative and the state is
already Development-ready, routing returns `already_routed` without rewriting
the state.

A committed repair application may also be observed after Development has
already begun executing the appended repair stages. This is a normal replay
condition, not a reason to reset execution.

The routing layer therefore distinguishes PLAN semantic identity from PLAN
runtime progress.

If the authoritative PLAN has the same task, revision, objective, stage
semantics, dependencies, repair coverage, acceptance criteria, verification
commands, and maximum-attempt policy as the committed repair PLAN, but runtime
fields have progressed, routing returns:

    development_progressed

and leaves AutonomousState unchanged.

This prevents a durable repair commit from becoming a permanent reset point
that could move an in-progress or later repair stage back to the pre-execution
`stage_complete` routing position.

Runtime changes to historically completed stages are rejected. Semantic PLAN
drift is rejected. PLAN/state progress regression is rejected.

Fresh routing also requires:

- persistent PLAN mode;
- no active model invocation;
- no active PLAN stage;
- paused AutonomousState;
- stage-decision input mode;
- a pre-route `plan_exhausted` state or an already-routed `stage_complete`
  state;
- at least one dependency-ready pending stage.

AutonomousState persistence preserves in-memory atomicity:

    copy caller state
        ↓
    modify copy
        ↓
    durably save autonomous-state.json
        ↓
    only then copy routing fields back to caller

A failed durable state write therefore does not leave the caller object ahead of
the persisted autonomous state.

The routing layer may write autonomous-state.json only. It does not:

- modify PLAN.json;
- create or reconcile repair application transactions;
- invoke Development;
- execute repair stages;
- create human input;
- enforce repair-round limits;
- invoke Task Audit;
- grant TASK_COMPLETE.

The repair control path is now:

    Task Audit blockers
        ↓
    immutable Repair Request
        ↓
    Development repair planning
        ↓
    validated RepairPlanProposal
        ↓
    crash-recoverable PLAN application
        ↓
    immutable application commit
        ↓
    repair runtime routing
        ↓
    ordinary Development-ready state

The remaining integration work is to invoke this routing after repair
orchestration and allow the autonomous graph to continue immediately into the
ordinary Development stage path instead of ending the current continuous loop.

### Phase 3D-5b2c6 — Repair runtime composition and graph continuation

The repair control-plane primitives are now composed into one runtime service:

    RepairRuntimeService
        ↓
    RepairOrchestrationService
        ↓
    committed RepairPlanApplication
        ↓
    route_committed_repair_plan()
        ↓
    Development-ready AutonomousState

`RepairRuntimeService` introduces no new semantic authority. It only composes
the already-separated repair orchestration and runtime-routing layers.

The AutonomousState returned by repair orchestration is passed directly into
runtime routing so model invocation accounting and durable repair application
state remain preserved.

Routing must return the same caller-owned AutonomousState object. Returning a
different object is treated as an integration error.

The autonomous completion graph can now continue after a completion handler
returns the exact ordinary Development-ready repair handoff:

    status = paused
    handoff_ready = true
    last_stage_result = stage_complete

This produces:

    loop_directive = continue

The following graph control step then uses the existing ordinary autonomous
routing path to choose `run_development_stage`.

The completion-node continuation rule is intentionally narrower than the
general autonomous routing rule.

Only the exact `stage_complete` handoff emitted by repair runtime routing is
recognized as autonomous repair continuation.

The completion node therefore does not continue for:

    handoff_ready = true
    last_stage_result = null

or:

    handoff_ready = true
    last_stage_result = task_complete_pending_input

unless another existing runtime rule independently owns that transition.

Human-input behavior remains unchanged:

    status = waiting_input
        -> continue

All other completion-handler results break the current graph loop.

In particular, the legacy inconclusive completion path remains:

    status = paused
    handoff_ready = false
    last_stage_result = plan_exhausted
        -> break

This prevents completion-audit spin loops while exposing a precise continuation
seam for the vNext repair branch.

The runtime composition layer does not:

- decide whether repair is required;
- create Repair Requests;
- modify PLAN.json directly;
- execute Development stages;
- enforce repair-round limits;
- create human verification requests;
- run Task Audit;
- grant TASK_COMPLETE.

The repair runtime chain is now:

    Repair Request
        ↓
    Development repair planning
        ↓
    RepairPlanProposal validation
        ↓
    crash-recoverable PLAN application
        ↓
    repair orchestration
        ↓
    repair runtime routing
        ↓
    RepairRuntimeService
        ↓
    exact Development-ready handoff
        ↓
    graph continue
        ↓
    ordinary Development routing

The remaining integration step is to replace the vNext completion adapter's
legacy fallback with TaskAuditRuntimeDecision handling so that
`repair_required` actually invokes this repair runtime chain.

`human_required` and final Controller completion authority remain separate
later phases.

### Phase 3D-5b2c7 — Task Audit completion runtime adapter

The vNext completion seam now has a Controller-owned runtime adapter between
TaskAuditCoordinator and autonomous repair execution.

The authority chain is:

    TaskAuditCoordinator
        ↓
    Verified Gate
        ↓
    TaskAuditRuntimeDecision
        ↓
    repair_required
        ↓
    immutable Repair Request
        ↓
    RepairRuntimeService

`TaskAuditCompletionRuntimeService` does not invoke the legacy
CompletionAuditService. Legacy compatibility remains an explicit result mode
that the outer runtime adapter can delegate to later.

For a legacy Task Audit resolution:

    mode = legacy
    gate_decision = null
        ↓
    no runtime decision translation
    no Repair Request
    no repair runtime execution

For a vNext repair decision:

    gate_decision
        ↓
    decide_task_audit_runtime()
        ↓
    repair_required
        ↓
    create_repair_request()
        ↓
    RepairRuntimeService.run()

Repair Request creation occurs before repair planning and is idempotent for the
same Audit Cycle.

The repair runtime must consume the exact Repair Request created or reused for
the current Task Audit decision. A mismatch fails closed.

Crash/replay behavior remains compatible with repair runtime routing. If the
repair PLAN has already progressed into Development, the adapter accepts the
repair runtime result without resetting Development state.

Two authorities intentionally remain unmigrated:

    human_required
        -> fail closed

    complete
        -> fail closed

A Verified Gate allowing completion therefore still does not grant
TASK_COMPLETE.

The adapter itself does not:

- bootstrap Audit Cycles;
- run legacy Completion Audit;
- persist PLAN.json directly;
- mutate autonomous state directly;
- create human-input requests;
- grant TASK_COMPLETE.

Audit Cycle bootstrap/resume remains owned by TaskAuditCoordinator through
`resolve_vnext_audit_cycle()`.

The next integration phase is the outer autonomous completion adapter:

    cli._run_completion_audit_once()
        ↓
    TaskAuditCompletionRuntimeService
        ├─ legacy -> existing CompletionAuditService
        └─ repair -> return repair-routed AutonomousState

At that point the current unconditional `bootstrap_audit_runtime()` call in
the CLI completion seam must be removed because resumable vNext cycle
resolution is already owned by TaskAuditCoordinator.

### Phase 3D-5b2c8 — CLI vNext completion runtime integration

The autonomous completion entry now delegates first to the vNext Task Audit
completion runtime instead of unconditionally bootstrapping a fresh Audit
Cycle and falling through to legacy Completion Audit.

The live completion seam is now:

    PLAN exhausted
        ↓
    cli._run_completion_audit_once()
        ↓
    TaskAuditCompletionRuntimeService
        ↓
    TaskAuditCoordinator
        ├─ legacy
        │    ↓
        │ existing CompletionAuditService
        │
        └─ vNext
             ↓
          Verified Gate
             ↓
          TaskAuditRuntimeDecision
             ↓
          repair_required
             ↓
          Repair Request
             ↓
          RepairRuntimeService
             ↓
          Development-ready AutonomousState
             ↓
          autonomous graph continue
             ↓
          ordinary Development routing

The CLI constructs one shared AutonomousInvocationService for:

- Phase A Task Audit planning;
- Phase B Auditor turns;
- Phase B final verdict;
- Development repair planning.

This preserves one invocation-accounting runtime while each semantic service
retains its own authority boundary.

Phase B also has an independent bounded interaction limit:

    _TASK_AUDIT_PHASE_B_MAX_INTERACTIONS

This is deliberately separate from `max_turns`.

`max_turns` limits one model invocation.

The Phase B interaction limit bounds committed non-terminal turns in one
orchestration run. Rejected protocol-correction attempts do not consume that
counter; their separate durable correction budget provides the bound.

The old direct call:

    bootstrap_audit_runtime()

has been removed from the CLI completion seam.

Audit Cycle lifecycle is now owned by:

    resolve_vnext_audit_cycle()

through TaskAuditCoordinator.

That resolver owns the distinction between:

- no active Requirement Revision -> legacy;
- no compatible Audit Cycle -> fresh bootstrap;
- compatible durable Audit Cycle -> resume;
- repository snapshot drift -> fresh bootstrap;
- malformed or inconsistent state -> fail closed.

This prevents repeated completion-seam entry from blindly allocating a new
Audit Cycle and bypassing durable Task Audit recovery state.

Legacy behavior remains explicitly compatible:

    TaskAuditCompletionRuntimeResult.is_legacy
        ↓
    CompletionAuditService.run_once()

The legacy service is not invoked for vNext repair results.

For vNext repair, the state returned by RepairRuntimeService is returned
directly from `_run_completion_audit_once()`.

The autonomous completion graph recognizes the exact repair handoff:

    status = paused
    handoff_ready = true
    last_stage_result = stage_complete

and continues into ordinary Development routing.

The following authorities still intentionally remain unmigrated:

    human_required
        -> fail closed in TaskAuditCompletionRuntimeService

    complete
        -> fail closed in TaskAuditCompletionRuntimeService

Therefore this phase wires the autonomous repair loop without yet granting
Task Auditor or the CLI final TASK_COMPLETE authority.

The resulting supported vNext loop is:

    Development
        ↓
    PLAN exhausted
        ↓
    full Task Audit
        ↓
    repair_required
        ↓
    immutable Repair Request
        ↓
    repair PLAN proposal
        ↓
    Controller validation
        ↓
    crash-recoverable PLAN application
        ↓
    runtime routing
        ↓
    graph continuation
        ↓
    Development repair stages
        ↓
    PLAN exhausted
        ↓
    fresh Task Audit Cycle

### Phase 3D-5b2c9 — Human Verification Request foundation

The final Human Requirement verification path now has a dedicated immutable,
Controller-owned request artifact.

It is intentionally separate from the existing Development human-input
protocol.

The authority chain begins as:

    Verified Gate
        ↓
    TaskAuditRuntimeDecision
        ↓
    human_required
        ↓
    Human Verification Request

A Human Verification Request is bound to exactly one:

- task;
- Requirement Revision;
- Project Snapshot;
- Audit Cycle.

The request contains only Required manual/hybrid Requirements whose human
verification side is still pending.

For manual Requirements:

    automated_status = not_required
    human_status = pending

For hybrid Requirements:

    automated_status = verified
    human_status = pending

A hybrid Requirement therefore cannot reach final human verification while an
automated blocker remains.

The immutable request is stored under the Audit Cycle:

    audit/cycle-NNN/human-verification/request.json

Its deterministic identifier is:

    HVRQ-NNNNNN

where the numeric suffix is the Audit Cycle number.

Creation is idempotent for the same Audit Cycle and exact request identity.
An existing incompatible request fails closed instead of being overwritten.

The request layer validates that TaskAuditRuntimeDecision.pending_requirement_ids
exactly matches current Required pending Requirement State.

Optional Requirements are not included in the final human gate.

This protocol deliberately does not reuse:

    pending-human-input.json
    human-response.json
    human-resolution.json
    DECISIONS.md
    HANDOFF.md Human decision

Those artifacts belong to Development stage decisions and PLAN revision
handling and have different authority semantics.

The Human Verification Request layer does not:

- wait for human input;
- consume a human response;
- create Human Evidence;
- mutate Requirement State;
- invoke Development;
- create Repair Requests;
- grant TASK_COMPLETE.

The remaining Human Verification chain is:

    Human Verification Request
        ↓
    structured Human Verification Response
        ↓
    Controller identity/schema validation
        ↓
    Human Evidence
        ↓
    mechanical human_status update
        ↓
    Verified Gate re-evaluation

A human rejection must eventually produce:

    human_status = rejected
        ↓
    final_status = blocked
        ↓
    Verified Gate = blocked
        ↓
    repair_required

Human acceptance must produce:

    human_status = verified
        ↓
    final_status mechanically recalculated
        ↓
    Verified Gate re-evaluation

Human input therefore supplies verification facts but does not directly own
TASK_COMPLETE authority.

### Phase 3D-5b2c10 — Human Verification Response and Evidence application

Final Human Requirement verification now has a durable response/application
transaction.

The runtime chain is:

    immutable Human Verification Request
        ↓
    immutable Human Verification Response
        ↓
    Human Evidence
        ↓
    Requirement State
        ↓
    immutable Human Verification application commit

The Human Verification Response is the durable human-authored intent.

It is bound to the exact:

- task;
- HVRQ;
- Audit Cycle;
- Requirement Revision;
- Project Snapshot;
- requested Requirement set.

Human Verification is incremental. One submission may decide any non-empty
subset of the requested Requirements; omitted Requirements remain unresolved
(pending). Later submissions may decide further Requirements for the same
HVRQ until it is concluded by:

- one real rejection (the human is never forced to answer sibling
  Requirements before the Repair path may proceed); or
- every requested Requirement being verified across one or more
  submissions.

Every decided Requirement receives exactly one explicit human status:

    verified
    rejected
    deferred

`deferred` records an intentional postponement. It creates no Human
Evidence, never mutates `human_status` (the Requirement stays pending), does
not satisfy the Verified Gate, and never triggers Repair by itself.

History is append-only under the Audit Cycle:

    audit/cycle-NNN/human-verification/submissions/submission-000001.json
    ...

Each ledger file records exactly one human submission.
`response.json` is the cumulative materialized view of the decided subset;
it only ever grows by adding new Requirement decisions.

An already-decided Requirement can never be silently rewritten: identical
re-submissions are idempotent, conflicting re-submissions
(verified -> rejected, rejected -> verified, deferred -> verified,
verified -> deferred, ...) fail closed.

Human Evidence reuses the existing Evidence Store instead of introducing a
parallel evidence system.

Human acceptance maps to:

    producer = human
    type = human_observation
    result = supports

Human rejection maps to:

    producer = human
    type = human_observation
    result = contradicts

Human Evidence is bound to the same Requirement Revision, Project Snapshot,
Audit Cycle and Requirement ID as the response.

The Evidence details also retain the originating HVRQ identity and human
verification status.

Application ordering is:

    response.json (cumulative decided subset)
        ↓
    Human Evidence (verified/rejected only)
        ↓
    Requirement State (verified/rejected only)
        ↓
    commit.json (cumulative evidenced applications)

This ordering is crash-recoverable.

The ledger is written before response.json, so a crash between the two
writes is repaired by re-materializing response.json from the ledger.

Because application is incremental and idempotent, a partial
verified/deferred submission applies its Human Evidence and Requirement
State updates durably while the task legally remains

    status = waiting_input
    pending_input_type = requirement_verification
    pending_human_verification_cycle = same exact cycle

If the process crashes after one or more Human Evidence records are written,
replay discovers and strictly reuses the existing Evidence associated with the
same HVRQ Requirement.

Requirement State is updated only after all Human Evidence records exist.

Human status is applied mechanically through:

    set_human_status()

Therefore:

    verified
        → final_status mechanically recalculated

    rejected
        → final_status = blocked

The application commit records the exact Requirement-to-Evidence mapping
for every verified/rejected decision applied so far; deferred decisions
never appear in it because they create no Evidence. Like response.json,
the cumulative commit only ever grows: existing entries are strictly
revalidated and never rewritten.

The Human Verification response layer does not:

- create Evidence;
- mutate Requirement State;
- create Repair Requests;
- invoke Development;
- grant TASK_COMPLETE.

The Human Verification application layer owns only:

- Human Evidence persistence/recovery;
- mechanical human_status application;
- Requirement State persistence;
- immutable application commit.

It does not own:

- Repair Request creation;
- repair planning/runtime;
- AutonomousState mutation;
- TASK_COMPLETE.

The remaining blocker bridge is now:

    human_status = rejected
        ↓
    final_status = blocked
        ↓
    Verified Gate = blocked
        ↓
    repair_required
        ↓
    Repair Request(source=human, evidence_ids=Human Evidence)

### Phase 3D-5b2c11 — Human rejection repair bridge

A Human Requirement rejection can now become an authoritative autonomous
repair blocker.

The runtime chain is:

    Human Verification Response
        ↓
    Human Evidence
        ↓
    human_status = rejected
        ↓
    final_status = blocked
        ↓
    Verified Gate = blocked
        ↓
    TaskAuditRuntimeDecision(action=repair_required)
        ↓
    Repair Request

The Repair Request layer no longer treats human_rejected as an unsupported
blocker.

A rejected Requirement is accepted as a repair blocker only when the
Controller can re-establish the complete Human Evidence chain.

The Repair Request layer loads the immutable Human Verification application
commit for the same:

- task;
- Requirement Revision;
- Project Snapshot;
- Audit Cycle.

It then requires exactly one application entry for the rejected Requirement.

That entry must contain:

    status = rejected
    evidence_id = EVID-*

The referenced Evidence is loaded from the Evidence Store and is accepted only
when all identity and semantic checks match:

    requirement_id
    requirement_revision_id
    project_snapshot_id
    audit_cycle

and:

    producer = human
    type = human_observation
    result = contradicts

The Evidence details must also bind back to the same HVRQ and record:

    human_verification_status = rejected

Only after those checks does the Controller construct:

    RepairRequestBlocker(
        blocker_type="human_rejected",
        source="human",
        check_ids=(),
        evidence_ids=(human_evidence_id,),
    )

This means a mutable Requirement State value of:

    human_status = rejected

is not sufficient by itself to justify autonomous repair.

The rejection must be backed by durable Human Verification application state
and immutable Human Evidence.

The Repair Request layer still does not:

- author Human Evidence;
- mutate Requirement State;
- invoke repair planning;
- mutate AutonomousState;
- grant TASK_COMPLETE.

It only converts already-authoritative blocking facts into one immutable Repair
Request.

The resulting human rejection repair chain is now:

    Human
        ↓
    HVRQ response
        ↓
    Human Evidence
        ↓
    Requirement State blocked
        ↓
    Verified Gate
        ↓
    repair_required
        ↓
    Repair Request(source=human)
        ↓
    existing Repair Runtime
        ↓
    Development repair stages
        ↓
    full re-audit

### Phase 3D-5b2c12 — Human Verification waiting runtime

Final Human Requirement verification is now connected to the autonomous
runtime waiting state without reusing Development human-decision semantics.

When Task Audit produces:

    human_required

the completion runtime now:

    create/reuse immutable HVRQ
        ↓
    AutonomousState.status = waiting_input
        ↓
    pending_input_type = requirement_verification
        ↓
    pending_human_verification_cycle = exact Audit Cycle

The exact Audit Cycle is persisted in AutonomousState.

The runtime therefore never guesses the active Human Verification request by
scanning for the newest audit directory.

Requirement verification is deliberately separate from the existing
Development human-input protocol.

The existing HumanInputType remains:

    stage_decision
    plan_revision

and continues to own:

- pending-human-input.json;
- human-response.json;
- HumanResolution;
- DECISIONS.md;
- HANDOFF.md Human decision semantics.

The new AutonomousState PendingInputType adds:

    requirement_verification

only as an outer runtime routing state.

Production waiting-input dispatch now behaves as:

    waiting_input
        ├── stage_decision
        │       → existing Development HumanInput runtime
        │
        ├── plan_revision
        │       → existing Development HumanInput runtime
        │
        └── requirement_verification
                → dedicated Human Verification runtime

The dedicated Human Verification runtime checks the exact audit-bound
response path.

If no immutable response exists:

    keep waiting_input
        ↓
    stop the current autonomous loop

If the response exists:

    Human Verification Response
        ↓
    Human Verification application
        ↓
    Human Evidence
        ↓
    Requirement State

The runtime then returns the autonomous task to:

    status = paused
    handoff_ready = false
    last_stage_result = plan_exhausted

and clears the Human Verification waiting metadata.

The graph continues, causing the task to enter Task Audit / Verified Gate
again.

This preserves the authority chain:

    human response
        ↓
    Human Evidence
        ↓
    Requirement State
        ↓
    Verified Gate
        ├── blocked → repair_required
        ├── pending → human_required
        └── allowed → complete

The Human Verification waiting runtime does not decide repair or completion.

It does not:

- create Repair Requests;
- invoke Repair Runtime;
- grant TASK_COMPLETE;
- mutate Development HumanResolution;
- write DECISIONS.md;
- write HANDOFF.md.

The only remaining user-facing integration is a dedicated command or transport
for creating the immutable Human Verification Response.

Final Controller TASK_COMPLETE authority remains intentionally unmigrated.

### Phase 3D-5b2c13 — Human Verification CLI transport

Final Human Requirement verification now has a dedicated user-facing CLI
transport.

The command is:

    autonomous-verify

It is deliberately separate from:

    autonomous-answer

because the two commands belong to different protocols.

Development human input continues to use:

    autonomous-answer
        ↓
    pending-human-input.json
        ↓
    human-response.json
        ↓
    HumanResolution
        ↓
    Development / plan-revision semantics

Final Requirement verification instead uses:

    autonomous-verify
        ↓
    immutable HVRQ
        ↓
    immutable Human Verification Response

The command accepts repeated explicit Requirement assignments:

    --decision REQUIREMENT_ID=verified
    --decision REQUIREMENT_ID=rejected

and one required summary per Requirement:

    --summary REQUIREMENT_ID=TEXT

A submission must cover exactly the Requirement IDs present in the active HVRQ.

Partial responses are rejected.

Unknown extra Requirement IDs are rejected.

Duplicate Requirement assignments are rejected.

Human verdicts are restricted to:

    verified
    rejected

The command first requires AutonomousState to be exactly:

    status = waiting_input
    pending_input_type = requirement_verification
    pending_human_verification_cycle = N

It then loads the immutable HVRQ for that exact Audit Cycle.

The response inherits the HVRQ identity:

    task_id
    request_id
    audit_cycle
    requirement_revision_id
    project_snapshot_id

The resulting Human Verification Response is immutable.

An exact already-submitted response is treated idempotently.

A conflicting submission fails closed.

The command uses the task-level autonomous lock so that response creation cannot
race with autonomous-resume while both operate on the same audit-bound Human
Verification state.

The CLI command only records human-authored verification facts.

It does not:

- apply Human Evidence;
- mutate Requirement State;
- create Repair Requests;
- invoke Repair Runtime;
- mutate PLAN;
- grant TASK_COMPLETE.

After successful submission, the user resumes the task normally:

    autonomous-resume

The production graph then performs:

    response.json
        ↓
    Human Verification application
        ↓
    Human Evidence
        ↓
    Requirement State
        ↓
    Verified Gate
        ├── blocked → repair_required
        ├── pending → human_required
        └── allowed → complete

This preserves the final authority boundary:

    Human supplies verification facts.
    Controller interprets those facts mechanically.
    Human never grants TASK_COMPLETE directly.

The remaining migration is final Controller TASK_COMPLETE authority.

### Phase 3D-5b2c14 — Controller TASK_COMPLETE authority

Final TASK_COMPLETE authority has migrated from model-authored completion claims
to Controller-owned mechanical Requirement verification.

The fundamental invariant is now:

    PLAN_COMPLETE != TASK_COMPLETE

Development exhausting PLAN means only:

    PLAN exhausted
        ↓
    whole-task audit required

It does not authorize task completion.

For vNext tasks, the completion chain is:

    Development
        ↓
    PLAN exhausted
        ↓
    Task Audit Coordinator
        ↓
    immutable Audit Result
        ↓
    Requirement State
        ↓
    Verified Gate
        ↓
    TaskAuditRuntimeDecision
        ├── repair_required
        ├── human_required
        └── complete

Only:

    action = complete

may enter the final Controller TASK_COMPLETE authority.

Even then, the runtime decision is not accepted blindly.

The Controller independently reloads authoritative Requirement State and
revalidates the exact:

    task audit cycle
    Requirement Revision
    Project Snapshot

It then mechanically checks:

    required_blocking_requirement_ids == ()
    required_pending_requirement_ids == ()
    task_requirements_complete == true

Therefore every Required Requirement must have:

    final_status = verified

before TASK_COMPLETE can be granted.

Optional Requirements do not independently block whole-task completion.

The final authority does not depend on:

- PLAN exhaustion;
- Development task_complete claims;
- STAGE_RESULT completion claims;
- completion-audit prose;
- test counts;
- Task Auditor natural-language justification;
- the model-authored <LONG_AGENT_TASK_COMPLETE> marker.

Those mechanisms may still exist for legacy compatibility, but they are not
vNext completion authority.

When the final mechanical gate succeeds, the Controller returns:

    status = completed
    last_stage_result = task_complete
    handoff_ready = true

and clears obsolete pending-input, failure and recovery state.

The completion-authority layer does not persist AutonomousState directly.

The outer autonomous graph composition boundary remains responsible for the
durable state write.

This preserves the authority separation:

    Task Auditor
        → evaluates Requirement evidence

    Requirement State
        → records current mechanical status

    Verified Gate
        → decides whether completion is permitted

    Controller TASK_COMPLETE authority
        → independently revalidates the gate inputs
        → grants final runtime completion

No model, human, PLAN stage, or textual marker can directly grant
TASK_COMPLETE for a vNext task.

The complete vNext authority chain is now:

    EXEC raw facts
        ↓
    Evidence
        ↓
    Check Result
        ↓
    Task Auditor requirement verdicts
        ↓
    immutable Audit Result
        ↓
    mutable Requirement State
        ↓
    Verified Gate
        ↓
    Runtime Decision
        ├── repair_required
        │       ↓
        │   Repair Request
        │       ↓
        │   Repair Runtime
        │       ↓
        │   Development
        │       ↓
        │   re-audit
        │
        ├── human_required
        │       ↓
        │   HVRQ
        │       ↓
        │   Human Verification Response
        │       ↓
        │   Human Evidence
        │       ↓
        │   Requirement State
        │       ↓
        │   re-audit
        │
        └── complete
                ↓
            Controller mechanical revalidation
                ↓
            TASK_COMPLETE

This completes the core Task Auditor / Controller authority migration.

---

## Bounded Autonomy and Structured Human Escalation (Phase 2)

The Audit -> Repair -> Re-Audit loop is bounded. Autonomous repair is not
unbounded repair.

Core invariant:

    AUTONOMOUS_REPAIR != UNBOUNDED_REPAIR

Every autonomous repair capability is:

- Controller-owned;
- deterministic;
- durable;
- finite.

Models cannot raise a repair budget. Resume cannot reset a repair budget. A
new Audit Cycle cannot bypass a repair budget. Re-planning cannot bypass a
repair budget.

### Durable HUMAN_REQUIRED macro state

`AutonomousState` carries a dedicated terminal escalation status:

    status = "human_required"

with a structured authority field:

    human_required_reason
    human_required_detail   (free-form context only, never authority)
    human_required_at

`human_required_reason` is a validated literal:

    repair_limit_reached
    audit_protocol_failed
    verification_environment_unavailable
    requirement_revision_required
    human_decision_required
    development_blocked

The state is persisted atomically in `autonomous-state.json` and survives
save/reload/resume. Routing treats `human_required` exactly like
`completed`/`blocked`: `decide_autonomous_next_action` returns `stop`, so
no Development, Audit, or Repair continues automatically.

HUMAN_REQUIRED is mechanically distinct from:

- TASK_COMPLETE (it is not completion);
- blocked task failure (it is not a product-failure terminal state);
- Requirement Verification waiting (it is not `waiting_input`).

`autonomous-resume` fails closed on `human_required`: it raises a
structured error and does not continue. This version deliberately provides
no automatic HUMAN_REQUIRED recovery protocol; resolution requires explicit
human action on the reason code. The exit code for `human_required` is 3,
distinct from `blocked` (2) and `waiting_input` (1).

### AWAITING_HUMAN_VERIFICATION vs HUMAN_REQUIRED

The existing Human Verification flow is preserved unchanged and remains a
separate concept:

    pending manual/hybrid Requirement
        -> Human Verification Request (HVRQ)
        -> waiting_input(requirement_verification)
        -> autonomous-verify
        -> Human Evidence
        -> Requirement State
        -> re-audit

AWAITING_HUMAN_VERIFICATION means the system knows exactly which
Requirement a human must verify. It is represented by
`status = waiting_input` + `pending_input_type = requirement_verification`
+ `pending_human_verification_cycle`, and routing continues through
`handle_waiting_input` after a human response.

HUMAN_REQUIRED means the autonomous loop cannot reliably continue and a
human must take over a system-level block. It never uses `waiting_input`.

### max_audit_repair_rounds

A Controller-owned hard limit bounds real Development repair rounds:

    max_audit_repair_rounds

- default `DEFAULT_MAX_AUDIT_REPAIR_ROUNDS = 3`;
- configured at task creation via `autonomous-start
  --max-audit-repair-rounds`;
- persisted in `autonomous-state.json` for the task lifecycle;
- `autonomous-resume` exposes no flag that could raise it;
- models have no writable surface for it.

`max_audit_repair_rounds = N` allows at most N real repair rounds:

    Audit 1 -> Repair 1 -> Audit 2 -> ... -> Repair N -> Audit N+1

If Audit N+1 still has a Required blocking Requirement, the Controller does
not create Repair Request N+1. It escalates:

    HUMAN_REQUIRED
    human_required_reason = repair_limit_reached

The consumed round count is derived from the durable immutable Repair
Request artifacts, so it is never reset by resume, recovery, or new Audit
Cycles. Stage-local retry, API retry, Auditor protocol correction, and
environment recovery never consume a repair round.

The Audit Cycle number remains an independent identity/sequence value and is
never used as a repair budget; creating a new Audit Cycle cannot bypass the
limit because enforcement happens at the post-audit repair decision.

### Auditor protocol correction budgets

Auditor protocol correction is bounded per Audit Cycle and is independent
from Development repair rounds, Development retry, API retry, and execution
recovery.

    DEFAULT_MAX_PHASE_A_PROTOCOL_REPAIRS = 2
    DEFAULT_MAX_PHASE_B_PROTOCOL_REPAIRS = 2
    DEFAULT_MAX_AUDIT_RESULT_PROTOCOL_REPAIRS = 2

(initial candidate plus at most 2 corrections per protocol surface per Audit Cycle).

Phase B uses the same durable correction-budget family. A model-produced
candidate that fails structured-output parsing, or that reaches Controller
preflight but fails `PhaseBPreflightValidationError`, consumes one Phase B
protocol correction. Other Controller/preflight integrity failures are not
reclassified as model protocol corrections.

A rejected Phase B candidate creates no PBTXN, Check, EXEC, Evidence, or Check
Result. When a parsed candidate reaches preflight and is atomically rejected,
correction feedback is supplied by resuming that rejected Auditor session so
its inspection work is retained against unchanged authoritative state.
Invocation failures and structured-output/schema failures have no parsed
candidate context and keep using fresh correction sessions. A successful
commit clears the correction resume identity. Rejected correction attempts do
not consume the committed-nonterminal Phase B interaction limit; they are
independently bounded by the durable protocol-correction budget, so neither
limit can replenish or bypass the other.

Accounting is durable in:

    audit/cycle-NNN/protocol-corrections.json

so resume within the same Audit Cycle cannot reset it. On exhaustion the
Coordinator raises `AuditProtocolBudgetExhaustedError`, and the completion
runtime escalates:

    HUMAN_REQUIRED
    human_required_reason = audit_protocol_failed

`PhaseBInteractionLimitError` and the structured Auditor protocol failure
family are also fail-closed to the same escalation; none escape the runtime
as uncaught exceptions, and none are misreported as product Requirement
failures or routed to the legacy path.

A Development-side repair-planning protocol failure escalates as:

    HUMAN_REQUIRED
    human_required_reason = development_blocked

because it is a Development blocker, not an Auditor/protocol failure.

### verification_environment_unavailable seam

When Audit determines that a Required Requirement cannot be reliably
verified because the necessary verification environment or capability
remains unavailable after normal recovery, the Controller escalates through
an explicit seam:

    HUMAN_REQUIRED
    human_required_reason = verification_environment_unavailable

Controlled execution now supplies a concrete capability signal for this seam.
In particular, failure to construct a required ephemeral writable dependency
environment is reported as `ControlledExecutionSandboxUnavailable` and is
routed through the existing structured environment-unavailable path.

This signal is intentionally narrow. Generic sandbox setup failures remain
`setup_error`; they do not become `verification_environment_unavailable`
merely because controlled execution failed.


### Operator recovery from Auditor protocol HUMAN_REQUIRED

Ordinary autonomous resume remains fail-closed for the HUMAN_REQUIRED macro state. In particular, audit_protocol_failed never silently resumes the failed Audit Cycle.

An operator may explicitly request a fresh audit through autonomous-fresh-audit. The command is accepted only for HUMAN_REQUIRED(audit_protocol_failed), runs under the task-level Controller lock, revalidates Requirement source authority, invokes no model, preserves the failed Audit Cycle as history, captures a fresh Project Snapshot, allocates a fresh Audit Cycle and Requirement State, clears only that HUMAN_REQUIRED transition, and leaves the task paused at plan_exhausted. A subsequent ordinary autonomous-resume starts the fresh audit.

The transition uses a Controller-owned recovery journal keyed by the original human_required_at identity. If interruption occurs after fresh-cycle bootstrap but before AutonomousState is cleared, repeating the explicit operator command reuses the already-created target Cycle rather than allocating another Cycle.
