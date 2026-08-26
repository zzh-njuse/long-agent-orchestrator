# Requirement State and Evidence

Version: 0.1
Status: Design baseline

## 1. Purpose

This document defines how Long-Agent-Orchestrator stores runtime requirement
state and verification evidence.

It builds on:

    docs/requirement-contract.md
    docs/task-audit-architecture.md

The authoritative requirement text remains in the human-approved Markdown
requirement documents.

Runtime state does not copy or replace requirement semantics.

All new Orchestrator runtime state defined by this design uses JSON files.

No SQLite database, JSONL event store, or other database layer is introduced by
this design.

---

## 2. Core separation

The architecture separates three things:

1. Authoritative requirement text.
2. Current requirement verification state.
3. Evidence supporting verification decisions.

Authoritative requirement text answers:

    What does the user require?

Requirement runtime state answers:

    What is the current verification state of this Requirement ID?

Evidence answers:

    What observation or execution result supports that state?

These must not be merged into one document.

---

## 3. Authoritative requirements remain Markdown

Authoritative requirement documents remain human-readable Markdown.

Example:

    docs/requirements/product.md
    docs/requirements/ui.md

They are frozen by the Controller when the task starts.

The Controller may mechanically extract:

- Requirement ID;
- Required;
- Verification.

The Controller does not create a second semantic copy of Requirement,
Acceptance, Preconditions, Failure Behavior, or other requirement prose.

The frozen Markdown remains the semantic authority.

---

## 4. Runtime persistence format

All runtime metadata introduced by Requirement State and Task Audit uses JSON.

Conceptually:

    task-runtime/
    ├── requirements/
    │   └── revision-001/
    │       ├── manifest.json
    │       ├── product.md
    │       └── ui.md
    │
    └── audit/
        ├── requirement-state.json
        ├── snapshots/
        │   ├── SNAP-000001.json
        │   └── SNAP-000002.json
        │
        ├── cycle-001/
        │   ├── manifest.json
        │   └── evidence/
        │       ├── EVID-000001.json
        │       ├── EVID-000002.json
        │       └── EVID-000003.json
        │
        └── cycle-002/
            ├── manifest.json
            └── evidence/
                ├── EVID-000004.json
                └── EVID-000005.json

The exact root directory may follow the existing Long-Agent-Orchestrator state
layout.

The logical structure is part of this design; the final physical path can be
adapted to the existing implementation.

---

## 5. Requirement revision manifest

Each frozen authoritative requirement revision has a JSON manifest.

Example:

    {
      "schema_version": 1,
      "requirement_revision_id": "REQREV-000001",
      "created_at": "2026-08-03T10:00:00Z",
      "source_files": [
        "docs/requirements/product.md",
        "docs/requirements/ui.md"
      ],
      "frozen_files": [
        "product.md",
        "ui.md"
      ],
      "fingerprint": "sha256:..."
    }

The manifest records which authoritative files belong to the revision.

It does not duplicate their semantic contents.

---

## 6. Requirement state file

The current state of all tracked Requirement IDs is stored in:

    audit/requirement-state.json

Example:

    {
      "schema_version": 1,
      "task_id": "example-task",
      "requirement_revision_id": "REQREV-000001",
      "current_audit_cycle": 2,
      "project_snapshot_id": "SNAP-000008",
      "requirements": {
        "INV-020.1": {
          "required": true,
          "verification": "auto",
          "automated_status": "verified",
          "human_status": "not_required",
          "final_status": "verified",
          "evidence_ids": [
            "EVID-000031",
            "EVID-000032"
          ]
        },
        "INV-020.2": {
          "required": true,
          "verification": "auto",
          "automated_status": "confirmed_gap",
          "human_status": "not_required",
          "final_status": "blocked",
          "evidence_ids": [
            "EVID-000033"
          ]
        },
        "UI-014": {
          "required": true,
          "verification": "hybrid",
          "automated_status": "verified",
          "human_status": "pending",
          "final_status": "pending",
          "evidence_ids": [
            "EVID-000034"
          ]
        }
      }
    }

The fields `required` and `verification` are mechanically copied from the frozen
Requirement block metadata.

Requirement prose is not copied into this file.

---

## 7. Automated status

Allowed automated statuses are:

    pending
    verified
    confirmed_gap
    insufficient_evidence
    not_required

### pending

Automated verification has not reached a verdict for the current audit snapshot.

### verified

The Task Auditor obtained sufficient evidence to verify the requirement against
the current frozen requirement revision and project snapshot.

### confirmed_gap

The Task Auditor obtained positive evidence that the current implementation does
not satisfy the requirement.

### insufficient_evidence

The Auditor did not establish a confirmed implementation failure, but the
available evidence is insufficient to verify the requirement.

This is not equivalent to verified.

Absence of a discovered bug is not proof of correctness.

### not_required

Automated verification is not required for this requirement.

This normally corresponds to:

    Verification: manual

---

## 8. Human status

Allowed human statuses are:

    pending
    verified
    rejected
    not_required

### pending

Human verification is required but has not yet been completed for the current
requirement revision and project snapshot.

### verified

The human explicitly accepted the requirement.

### rejected

The human explicitly rejected the current behavior.

### not_required

No human verification is required.

This normally corresponds to:

    Verification: auto

---

## 9. Final status

Allowed final statuses are:

    pending
    verified
    blocked

Final status is calculated by deterministic Controller logic.

The Development Agent does not set it.

The Task Auditor does not directly set it.

The human does not directly set it.

They produce verdicts or observations from which the Controller derives final
state.

`blocked` means the individual requirement has not satisfied its required
verification policy.

Whether that prevents TASK_COMPLETE is determined by the `required` field.

A non-required requirement may therefore have:

    final_status = blocked

without blocking completion of the entire task.

---

## 10. Deterministic final-state rules

For:

    Verification: auto

the normal mapping is:

    automated_status = verified
    human_status = not_required
    final_status = verified

Any of:

    automated_status = confirmed_gap
    automated_status = insufficient_evidence

produces:

    final_status = blocked

An unfinished automated audit produces:

    final_status = pending

For:

    Verification: manual

the normal mapping is:

    automated_status = not_required
    human_status = verified
    final_status = verified

Human rejection produces:

    final_status = blocked

An unfinished human review produces:

    final_status = pending

For:

    Verification: hybrid

both automated and human verification are required.

Only:

    automated_status = verified
    human_status = verified

produces:

    final_status = verified

A confirmed automated gap or human rejection produces:

    final_status = blocked

If one required side is still incomplete, final status remains pending.

---

## 11. TASK_COMPLETE gate

TASK_COMPLETE is calculated by Controller code.

For every requirement where:

    required = true

the Controller requires:

    final_status = verified

If any required requirement has:

    final_status = pending

or:

    final_status = blocked

TASK_COMPLETE is prohibited.

No Agent may override this gate with natural-language justification.

---

## 12. Evidence storage

Evidence is stored separately from requirement-state.json.

Each evidence item is an individual JSON file.

Example:

    audit/cycle-001/evidence/EVID-000031.json

This avoids turning requirement-state.json into a large history file and makes
individual evidence records stable and inspectable.

Evidence IDs are assigned by the Controller.

Agents should not invent authoritative Evidence IDs.

---

## 13. Evidence schema

A baseline Evidence record is:

    {
      "schema_version": 1,
      "evidence_id": "EVID-000031",
      "audit_cycle": 1,
      "requirement_id": "INV-020.1",
      "requirement_revision_id": "REQREV-000001",
      "project_snapshot_id": "SNAP-000008",
      "producer": "task_auditor",
      "type": "runtime_interaction",
      "result": "supports",
      "created_at": "2026-08-03T10:30:00Z",
      "summary": "Whole-container swap completed through the real user interaction path.",
      "details": {
        "command": "npm run test:e2e -- ...",
        "exit_code": 0
      },
      "artifacts": []
    }

The schema may gain optional fields later, but these concepts form the design
baseline.

---

## 14. Evidence producer

Allowed producer categories are:

    development_agent
    external_verifier
    task_auditor
    human

### development_agent

Evidence or observations produced during implementation.

Useful as supporting evidence.

Cannot independently grant final automated verification.

### external_verifier

Evidence produced by actual execution of verification commands controlled by the
Orchestrator.

It is authoritative for facts such as:

    command X exited with code 0
    test suite Y reported 1200 passing tests

It is not independently authoritative for:

    those tests correctly encode the original user requirement

### task_auditor

Evidence produced during independent requirement-based Task Audit.

Only the Task Auditor may produce the automated requirement verdict used by the
Controller for final automated verification.

### human

Evidence produced by explicit human verification or rejection.

This is required for manual and hybrid requirements according to their
verification policy.

---

## 15. Evidence type

The initial design uses a small generic set of evidence types:

    static_inspection
    test_execution
    runtime_interaction
    measurement
    human_observation

### static_inspection

Evidence obtained by inspecting source code, configuration, schemas, or static
project structure.

### test_execution

Evidence obtained by executing automated tests.

This may include unit, integration, E2E, or other test suites.

The detailed test kind belongs in Evidence details rather than requiring a large
top-level enum.

### runtime_interaction

Evidence obtained by exercising the actual running system.

Examples include:

- browser interaction;
- keyboard/mouse interaction;
- CLI usage;
- API interaction;
- game interaction;
- running application workflows.

### measurement

Evidence based on measured properties such as:

- latency;
- FPS;
- memory;
- throughput;
- file size;
- accuracy;
- other quantitative acceptance criteria.

### human_observation

Evidence explicitly supplied by the human during manual verification.

---

## 16. Evidence result

Evidence `result` describes the relationship between the observation and the
authoritative Requirement.

Allowed values are:

    supports
    contradicts
    inconclusive
    execution_error

### supports

The observation provides evidence consistent with the expected Requirement
behavior.

This does not automatically make the Requirement `verified`.

The full Verified Gate still applies.

### contradicts

The observation provides evidence that the current implementation does not
satisfy the Requirement under the exercised valid conditions.

A current unresolved contradiction prevents `verified`.

### inconclusive

The observation does not provide enough information to support or contradict the
Requirement.

### execution_error

The verification procedure itself failed in a way that prevents a meaningful
product-behavior conclusion.

Examples include:

- browser failed to launch;
- test infrastructure crashed;
- required service could not start for an unrelated infrastructure reason;
- verification tooling failed before the required behavior was exercised.

`execution_error` must not automatically be converted into
`confirmed_gap`.

The Auditor must distinguish failure of the product behavior from failure of the
verification process.

Raw execution facts such as command exit code, stderr, browser errors, or tool
status belong in Evidence `details`.


## 17. Supporting and contradictory evidence

Evidence may support or contradict requirement satisfaction.

Example supporting evidence:

    result = supports

    A real browser drag successfully completed the required container swap and
    preserved the required state.

Example contradictory evidence:

    result = contradicts

    Static inspection and runtime behavior show that the gameplay controller
    unconditionally rejects the required container-swap path.

Example inconclusive evidence:

    result = inconclusive

    Source inspection suggests the path may be implemented, but the required
    runtime interaction was not exercised.

Example verification-process failure:

    result = execution_error

    The browser could not launch, so the required user interaction was never
    exercised.

A confirmed implementation gap does not require an existing automated test when
the Auditor has direct sufficient evidence of the violation.

Conversely, a failed verification tool does not by itself prove an implementation
gap.


## 18. Evidence details

The `details` object is intentionally extensible.

Examples may include:

    {
      "command": "npm test",
      "exit_code": 0,
      "test_count": 1302
    }

or:

    {
      "source_file": "src/game/game-controller.ts",
      "line_start": 420,
      "line_end": 425
    }

or:

    {
      "interaction": "drag enemy backpack onto player backpack equipment slot",
      "observed_behavior": "swap rejected"
    }

The core schema should avoid introducing many narrowly specialized top-level
fields.

---

## 19. Evidence artifacts

Evidence JSON may reference external artifacts when needed.

Examples include:

- stdout logs;
- stderr logs;
- screenshots;
- videos;
- generated reports;
- benchmark outputs;
- browser traces.

The Evidence record stores references to those artifacts.

Large binary or textual artifacts do not need to be embedded directly into JSON.

Example:

    "artifacts": [
      {
        "type": "screenshot",
        "path": "artifacts/EVID-000031/failure.png"
      },
      {
        "type": "log",
        "path": "artifacts/EVID-000031/test.log"
      }
    ]

The evidence metadata and state remain JSON even when referenced artifacts use
their natural file formats.

---

## 20. Automated verdict authority

Development Agent evidence is supporting evidence.

External Verifier evidence is supporting execution evidence.

Neither may directly produce the final automated `verified` requirement state.

The Task Auditor produces an automated verdict for the current requirement
revision and project snapshot.

The Controller validates and persists that verdict into requirement-state.json.

The Controller then calculates final_status.

This preserves the authority separation:

    Developer makes implementation claims.
    Verifier proves commands actually ran.
    Auditor judges requirement compliance.
    Controller enforces state transitions.

---

## 21. Human verification authority

For manual and hybrid requirements, the human supplies explicit acceptance or
rejection.

The Controller records a human Evidence item and updates human_status.

Example human Evidence:

    {
      "schema_version": 1,
      "evidence_id": "EVID-000102",
      "audit_cycle": 2,
      "requirement_id": "UI-014",
      "requirement_revision_id": "REQREV-000001",
      "project_snapshot_id": "SNAP-000010",
      "producer": "human",
      "type": "human_observation",
      "result": "supports",
      "created_at": "2026-08-03T12:00:00Z",
      "summary": "Human playtest accepted the interaction.",
      "details": {},
      "artifacts": []
    }

Human verification does not modify the authoritative requirement Markdown.

---

## 22. Requirement clause references

The Controller may mechanically expose structural clause references from the
frozen Requirement source.

Examples include:

    REQ
    PRE-1
    ACC-1
    ACC-2
    FAIL-1
    VC-1

These references are addresses into the original frozen Markdown.

They are not model-generated requirement summaries.

Evidence and audit checks may refer to these structural IDs so the Controller can
mechanically evaluate coverage.

For automated verification, the current audit is expected to establish evidence
coverage for:

- REQ;
- every ACC item;
- every FAIL item.

PRE items describe scenario conditions.

VC items describe hard verification constraints.

The exact natural-language meaning always remains in the frozen authoritative
Requirement source.

---

## 23. Audit checks

Audit checks are persisted as JSON metadata.

A conceptual check record is:

    {
      "schema_version": 1,
      "check_id": "CHK-000001",
      "audit_cycle": 1,
      "requirement_id": "INV-020.1",
      "covers": [
        "REQ",
        "ACC-1"
      ],
      "role": "challenge",
      "intent": "Exercise a plausible counterexample to the required behavior.",
      "disposition": "executed",
      "disposition_reason": null,
      "evidence_ids": [
        "EVID-000031"
      ]
    }

Allowed check roles are:

    normal
    challenge

Allowed final dispositions are:

    executed
    not_applicable
    redundant
    superseded

A non-executed check requires a reason.

A superseded check must identify or otherwise make traceable the stronger
replacement check.

Additional checks may be created during implementation audit.

Checks do not directly grant `verified`.

They provide inspectable coverage and link verification intent to Evidence.

---

## 24. Verified Gate interaction with runtime state

The Task Auditor proposes an automated requirement verdict.

Before persisting:

    automated_status = verified

the Controller validates the mechanical prerequisites defined by the Task Audit
Verified Gate.

At minimum this includes:

- current requirement revision;
- current project snapshot;
- required clause coverage;
- Verification Constraints satisfied;
- relevant Preconditions represented;
- independent Task Auditor Evidence;
- an executed challenge path;
- every audit check accounted for;
- no unresolved current contradictory Evidence;
- no material evidence uncertainty reported by the Auditor.

If a mechanical prerequisite is missing, the Controller rejects the `verified`
transition.

Depending on the missing condition, the Requirement remains or becomes:

    pending
    insufficient_evidence
    confirmed_gap

according to the final Task Auditor verdict contract.

The exact output schema will be defined separately.

---

## 25. Project snapshot

Every Task Audit cycle is bound to one project/worktree snapshot.

The snapshot is represented by JSON metadata.

Example conceptual record:

    {
      "schema_version": 1,
      "project_snapshot_id": "SNAP-000008",
      "created_at": "2026-08-03T10:20:00Z",
      "git_head": "380821a...",
      "tracked_changes_fingerprint": "sha256:...",
      "untracked_files_fingerprint": "sha256:...",
      "combined_fingerprint": "sha256:..."
    }

The exact hashing algorithm is intentionally not finalized in this document.

The required property is:

    If the relevant audited worktree changes, the Controller must be able to
    detect that the current project snapshot differs from the previous audited
    snapshot.

Git HEAD alone is insufficient because autonomous development may leave
uncommitted changes.

---

## 26. Evidence validity and stale evidence

Evidence is valid for the combination of:

    Requirement ID
    + Requirement revision
    + Project snapshot

Evidence is not permanently valid.

If the current project snapshot changes, evidence from the previous snapshot
remains historical evidence but cannot automatically prove the new snapshot.

If the requirement revision changes, evidence from the previous requirement
revision remains historical evidence but cannot automatically prove the new
requirement revision.

Evidence files are never rewritten merely to add:

    "stale": true

Staleness is determined dynamically by comparing the Evidence record's
requirement_revision_id and project_snapshot_id with the current state.

This preserves historical truth.

---

## 27. Why evidence is not deleted

Old Evidence remains useful for diagnosis.

Example:

    SNAP-000008
    INV-020.1 verified

    repair occurs

    SNAP-000009
    INV-020.1 fails

The history immediately shows that the regression appeared between the two
snapshots.

Therefore stale Evidence is retained as immutable historical evidence rather
than deleted.

---

## 28. Audit cycle

Task Audit is organized into explicit cycles.

Each cycle has its own JSON manifest.

Example:

    {
      "schema_version": 1,
      "audit_cycle": 1,
      "status": "completed",
      "requirement_revision_id": "REQREV-000001",
      "project_snapshot_id": "SNAP-000008",
      "started_at": "2026-08-03T10:20:00Z",
      "completed_at": "2026-08-03T10:45:00Z",
      "full_reaudit": true,
      "summary": {
        "verified": 82,
        "confirmed_gap": 12,
        "insufficient_evidence": 6,
        "awaiting_human": 0
      }
    }

The exact final summary fields may evolve with the final Auditor output
contract.

The cycle concept itself is part of the design baseline.

---

## 29. Audit cycles and development

Requirement audit state is not continuously reset every time the Development
Agent edits a file.

Normal development may change the worktree many times while a PLAN is executing.

A project snapshot becomes authoritative for Task Audit when the PLAN reaches
PLAN_COMPLETE and an audit cycle begins.

Conceptually:

    Development
        ↓
    PLAN_COMPLETE
        ↓
    SNAP-000008
        ↓
    Audit cycle 1
        ↓
    gaps discovered
        ↓
    repair development
        ↓
    PLAN_COMPLETE
        ↓
    SNAP-000009
        ↓
    Audit cycle 2

This prevents unnecessary state churn during active implementation.

---

## 30. Full re-audit after repair

The first implementation uses full Task Audit after a repair cycle.

It does not attempt to infer which previously verified requirements are safe to
reuse.

After repair changes the relevant worktree:

1. a new project snapshot is created;
2. old audit verdicts remain historical;
3. current automated requirement states return to pending for the new audit;
4. the full required Task Audit is executed again.

This prioritizes correctness over token and execution cost.

Selective re-audit may be designed later.

---

## 31. Requirement revision behavior

If the human changes authoritative requirements:

1. the previous frozen revision remains preserved;
2. a new requirement revision is frozen;
3. a new requirement_revision_id is created;
4. Evidence from the previous revision remains historical;
5. old Evidence cannot automatically verify the new revision;
6. current requirement state is rebuilt from the new frozen requirement set.

How an in-progress PLAN is reconciled with a changed requirement revision will
be defined in the repair/revision workflow design.

---

## 32. Runtime-state writers

The intended write authority is:

### Development Agent

May generate implementation and supporting evidence content through controlled
Orchestrator interfaces.

May not directly edit final requirement status.

### External Verifier

Produces command-execution Evidence through the Controller.

May not directly edit requirement status.

### Task Auditor

Produces requirement verdicts and audit Evidence.

May not directly bypass Controller state-transition validation.

### Human

Produces explicit manual acceptance or rejection.

May revise authoritative requirements outside autonomous Agent authority.

### Controller

Is the only component that writes authoritative runtime state transitions into
requirement-state.json.

---

## 33. JSON write safety

Because runtime state uses JSON files, Controller writes must be atomic.

A state update should conceptually use:

    write temporary JSON
        ↓
    validate JSON/schema
        ↓
    fsync where appropriate
        ↓
    atomic replace

A crash must not leave a partially written requirement-state.json or audit
manifest.

This should follow the same reliability philosophy as the existing persistent
Orchestrator state.

The exact implementation mechanism will be decided during coding.

---

## 34. Schema versioning

Every runtime JSON artifact introduced by this design includes:

    "schema_version": 1

Future incompatible schema changes must increment or migrate the schema version.

This allows old autonomous-task state to be detected and migrated explicitly
rather than silently misread.

---

## 35. No database dependency

The baseline design intentionally uses inspectable JSON files.

Reasons:

- easy manual inspection;
- easy debugging;
- familiar tooling;
- straightforward Git-independent task-state backup;
- simple recovery;
- no database migration dependency for the first implementation.

If scale later demonstrates a real need for a database, that can be evaluated
separately.

It is not part of the current Task Audit design.

---

## 36. Confirmed design principles

The Requirement State and Evidence design is governed by these principles:

1. Requirement semantics and runtime state are strictly separated.
2. Authoritative Requirement prose remains in the frozen Markdown source.
3. Runtime state and Evidence metadata use JSON files.
4. Requirement state stores stable IDs and mechanically extracted metadata, not
   a model-generated semantic rewrite.
5. Automated verification, human verification, and final state are tracked
   separately.
6. Final state is calculated deterministically by the Controller.
7. Evidence is stored separately from current requirement state.
8. Evidence records its producer.
9. Developer and External Verifier results are supporting evidence.
10. Task Auditor owns the automated requirement verdict.
11. Human owns manual verification.
12. Controller owns authoritative runtime state transitions.
13. Evidence is bound to both requirement revision and project snapshot.
14. Old Evidence is preserved rather than deleted.
15. Evidence staleness is calculated from revision/snapshot mismatch, not stored
    as a mutable boolean.
16. A repair produces a new audited project snapshot.
17. The first implementation performs full Task Audit after repair.
18. No `partial` requirement state is used.
19. No SQLite or other database is required.
20. Runtime JSON writes must be atomic and schema-versioned.

---

## 37. Design still to complete

The Task Auditor protocol baseline is defined in:

    docs/task-auditor-protocol.md

The Audit -> Repair -> Re-Audit continuation baseline is defined in:

    docs/audit-repair-loop.md

The remaining topics are primarily implementation-level:

1. Exact project/worktree fingerprint algorithm.
   Implementation ruling: the Project Snapshot v0.1 fingerprint (HEAD
   identity, tracked files, untracked non-ignored files, symlink targets,
   streaming SHA-256 file fingerprints), specified in the "Project Snapshot
   fingerprint v0.1" section below and in
   `docs/task-audit-runtime-foundation.md`, implemented by
   `src/long_agent_orchestrator/project_snapshot.py`.
2. Exact JSON Schema implementation files.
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
7. Migration from the current autonomous-state format.
   Implementation ruling: schema-versioned artifacts (§34 above) — every
   runtime JSON artifact carries `schema_version: 1`, and incompatible
   changes must increment or migrate the schema version explicitly.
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
   Requirement Revision; URL-derived claims are never verified Evidence
   (`docs/task-auditor-protocol.md` §10).

## Project Snapshot fingerprint v0.1

The Project Snapshot represents the exact auditable product worktree state,
not merely the current Git commit.

### Snapshot scope

A v0.1 Project Snapshot is defined for a Git repository and includes:

1. the current `HEAD` commit identity;
2. all Git-tracked files in the current worktree, including staged and
   unstaged modifications;
3. untracked files returned by Git after normal ignore rules are applied.

The snapshot therefore represents the actual files the Task Auditor evaluates,
including uncommitted Development Agent work.

### File discovery

The Controller derives candidate paths from Git rather than recursively
inventing language-specific ignore rules.

Tracked files are obtained from the equivalent of:

    git ls-files -z

Untracked, non-ignored files are obtained from the equivalent of:

    git ls-files --others --exclude-standard -z

Paths are canonical repository-relative POSIX paths.

Duplicate canonical paths are rejected.

### Controller-runtime exclusion

Controller-owned runtime and audit artifacts must not affect the product
snapshot.

At minimum, paths under Controller-owned task-runtime storage are outside the
product repository and therefore excluded naturally.

Repository-local Orchestrator operational artifacts such as `.agent/` are not
part of the auditable product snapshot and must be explicitly excluded if Git
would otherwise report them.

Git metadata under `.git/` is never part of the file manifest.

Ignored build caches remain excluded through normal Git ignore rules.

The exact reusable exclusion list belongs to implementation code and tests,
but exclusions must be deterministic and Controller-owned rather than
model-selected.

### File fingerprint

For every included regular file:

    file_fingerprint = SHA256(exact file bytes)

The snapshot manifest records structural metadata only:

- canonical repository-relative path;
- file kind;
- exact byte size;
- SHA-256 fingerprint.

Product file contents are not copied into the snapshot manifest.

Symlinks are represented by their link target text rather than by reading the
target file bytes. A symlink that escapes the repository does not cause the
external target contents to become part of the project snapshot.

Unsupported filesystem object types are rejected.

### Snapshot-set fingerprint

The overall project fingerprint is a domain-separated SHA-256 over:

1. snapshot schema/version domain;
2. current HEAD identity;
3. included entries sorted by canonical repository-relative path;
4. for every entry, unambiguously length-framed:
   - path;
   - file kind;
   - byte size;
   - content fingerprint.

Argument or filesystem enumeration order must not affect the resulting
fingerprint.

Any included product-file byte change, path addition/removal/rename, sy product-file byte change, path addition/removal/rename, symlink
target change, or HEAD change must change the project fingerprint.

### Snapshot identity

`project_snapshot_id` is a Controller-owned monotonic identifier such as:

    SNAP-000001

The snapshot ID is not itself the content fingerprint.

Two separately created Snapshot records may therefore have different
`project_snapshot_id` values while having the same project fingerprint if the
auditable worktree is unchanged.

### Immutability and evidence

A persisted Project Snapshot record is immutable.

Evidence references both:

- `project_snapshot_id`;
- Requirement Revision ID.

Evidence validity for the current task state is determined mechanically by the
Controller against the active Requirement Revision and Project Snapshot.

Creating or observing a later Project Snapshot does not mutate historical
Evidence.

## Active Requirement Revision and Audit Runtime Bootstrap

### Explicit active Requirement Revision

Creating a Requirement Revision does not make that revision authoritative for
the current autonomous task.

The Controller must never infer the active revision by choosing the highest
REQREV identifier, newest timestamp, or most recently modified revision.

Activation is an explicit Controller operation.

The task runtime stores the mutable pointer:

    requirements/active.json

The pointer identifies exactly one immutable Requirement Revision.

Creating a newer Requirement Revision does not modify active.json.

Activating a revision must first load and integrity-check that frozen revision.
The active pointer is then written atomically.

If active.json is absent, the task has no vNext authoritative Requirement
Revision activated. Existing legacy autonomous behavior remains available and
the audit runtime bootstrap is skipped.

This preserves backward compatibility for tasks created before the
Requirement architecture exists.

### Audit cycle identity

Each independent whole-task audit attempt receives a Controller-owned,
monotonically increasing audit_cycle.

Each cycle has an immutable context record:

    audit/cycle-001/audit-context.json
    audit/cycle-002/audit-context.json

The audit context contains only mechanical identity:

- schema_version
- audit_cycle
- requirement_revision_id
- project_snapshot_id
- created_at

It contains no Requirement prose, Evidence payloads, Auditor verdicts,
Developer claims, final status, or semantic interpretation.

The audit context permanently binds one audit cycle to exactly one frozen
Requirement Revision and one Project Snapshot.

### Audit Runtime Bootstrap

The v0.1 bootstrap runs only when all of the following are true:

- the development PLAN is exhausted;
- the autonomous workflow is entering the completion-audit path;
- an explicit active Requirement Revision exists.

The Controller performs the bootstrap in this order:

1. Load and integrity-check the active Requirement Revision.
2. Parse the frozen authoritative Requirements.
3. Capture a fresh Project Snapshot of the auditable worktree.
4. Allocate a fresh audit_cycle.
5. Persist the immutable audit-context.json for that cycle.
6. Build a fresh requirement-state.json bound to the same revision,
   snapshot, and audit cycle.

The bootstrap does not decide whether the task is complete.

A new bootstrap produces a new audit cycle. Earlier audit-context records,
Project Snapshots, Evidence records, and frozen Requirement Revisions remain
immutable history.

### Legacy compatibility

If no active Requirement Revision exists, the bootstrap performs no action and
the existing completion-audit path continues unchanged.

Phase 2D therefore does not require legacy tasks to contain Requirement
Revision artifacts.

### Initial integration seam

The initial integration seam is the existing completion-audit wrapper entered
after last_stage_result becomes plan_exhausted.

The bootstrap occurs immediately before the existing
CompletionAuditService.run_once invocation.

The PLAN runtime and routing layers do not create audit state because
plan_exhausted is the semantic boundary between development and independent
whole-task audit.

### Phase 2D non-goals

Phase 2D does not:

- invoke the future Task Auditor;
- consume Task Auditor verdicts;
- generate repair-request.json;
- implement the Verified Gate;
- change existing task_complete semantics;
- remove or replace CompletionAuditService;
- add Requirement semantics to AutonomousState;
- change autonomous routing decisions.

Its only purpose is to establish the Controller-owned runtime identity and
integration seam required by later Task Auditor work.
