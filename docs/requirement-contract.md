# Authoritative Requirement Contract

Version: 0.1
Status: Design baseline

## 1. Purpose

This document defines the standard format for authoritative requirements used by Long-Agent-Orchestrator.

The format is project-independent and is intended for software-engineering tasks including Web applications, backend services, CLI tools, desktop applications, games, data-processing systems, algorithms, and AI/ML systems.

The goals are:

1. Requirements remain clear to humans.
2. Development Agents can work directly from the original requirements.
3. An independent Task Auditor can audit the implementation directly against the original requirements.
4. The Orchestrator can mechanically track requirement status.
5. Autonomous execution does not introduce a second model-generated interpretation of user intent.

---

## 2. Authority

The user-confirmed authoritative requirement document is the single semantic source of truth for what the task requires.

Authoritative requirements are prepared and confirmed before autonomous execution begins.

Long-Agent-Orchestrator MUST NOT create a second model-generated representation of the requirements and treat it as authoritative.

There is no autonomous Requirement Compiler.

There is no autonomous requirement critic, requirement advisor, or Ready Gate in the core workflow.

When the user starts an autonomous task, the supplied authoritative requirements are considered ready for execution.

---

## 3. Requirement ownership

During autonomous execution:

- Human/user: may modify authoritative requirements.
- Development Agent: read-only.
- External Verifier: read-only.
- Stage Finalizer: read-only.
- Task Auditor: read-only.
- Controller: may snapshot, hash, parse structural metadata, and track runtime state.

The Controller MUST NOT reinterpret or rewrite requirement semantics.

Autonomous Agents MUST NOT modify authoritative requirement files.

If an autonomous Agent believes a requirement must change, it must request a human decision rather than changing the requirement.

---

## 4. Requirement files

A project may use a single requirement file, for example:

    docs/requirements.md

or multiple requirement files, for example:

    docs/requirements/product.md
    docs/requirements/ui.md
    docs/requirements/data.md
    docs/requirements/performance.md

The task explicitly declares which files are authoritative.

Files such as the following are NOT authoritative requirements unless explicitly declared otherwise:

- PLAN.json
- HANDOFF.md
- STAGE_RESULT.json
- DECISIONS.md
- implementation notes
- generated requirement matrices
- tests
- Agent summaries
- README files

---

## 5. Recommended document structure

An authoritative requirement document should normally contain:

    # Authoritative Requirements

    ## Goal

    ## Scope

    ## Out of Scope

    ## Definitions

    ## Global Requirements

    ## Functional Requirements

    ## Non-functional Requirements

    ## References

These sections provide context.

Only explicit Requirement blocks are individually tracked by the Orchestrator.

---

## 6. Requirement block format

The standard Requirement block is:

    ### <ID> — <Title>

    Required: yes | no
    Verification: auto | manual | hybrid

    Requirement:
    <One clear, independently judgeable required behavior>

    Preconditions:
    - <Optional condition under which the requirement applies>

    Acceptance:
    - <Optional observable acceptance condition>
    - <Optional observable acceptance condition>

    Failure Behavior:
    - <Optional required behavior when the operation fails>

    Verification Constraints:
    - <Optional restrictions on what counts as sufficient verification>

    References:
    - <Optional reference>

    Notes:
    - <Optional non-normative explanation>

Mandatory fields:

- ID
- Required
- Verification
- Requirement

Acceptance is strongly recommended for non-trivial requirements.

All other fields are optional.

---

## 7. Requirement ID

Every independently tracked requirement MUST have a unique and stable ID.

Examples:

    AUTH-001
    API-013
    UI-004
    DATA-021
    INV-020.3
    PERF-006
    CLI-017
    MODEL-004

The prefix is project-defined.

The Orchestrator treats the complete ID as an opaque unique string. It MUST NOT infer requirement meaning from prefixes such as API, UI, or INV.

Rules:

1. IDs must be unique within the authoritative requirement set.
2. An ID should remain stable when the same requirement is clarified or refined.
3. If a requirement is permanently removed, its ID must not later be reused for an unrelated requirement.
4. Ordinary section headings are organizational only and are not individually tracked requirements.

---

## 8. Required

Allowed values:

    Required: yes
    Required: no

### Required: yes

The requirement blocks task completion.

If it is not successfully verified according to its verification policy, TASK_COMPLETE must not be reached.

No autonomous Agent may downgrade a required requirement.

### Required: no

The requirement is desirable but does not block task completion.

It may still be implemented and audited.

Whether a requirement blocks task completion is therefore decided in the authoritative requirement document, not by the Development Agent, Stage Finalizer, or Task Auditor.

---

## 9. Verification

Allowed values:

    Verification: auto
    Verification: manual
    Verification: hybrid

### auto

The Task Auditor is responsible for obtaining sufficient machine-verifiable evidence and producing an automated verdict.

Possible verification methods include:

- static inspection;
- unit tests;
- integration tests;
- browser interaction;
- CLI execution;
- running the actual application;
- data validation;
- performance measurement.

The requirement document normally defines required behavior rather than prescribing a specific testing framework.

### manual

Final acceptance requires human verification.

Automated systems may collect supporting evidence, but they cannot independently mark the requirement fully verified.

### hybrid

Automated verification is required for objective behavior and human verification is also required for final acceptance.

This is suitable for requirements that combine objective correctness with actual user experience.

---

## 10. Requirement

Requirement defines the behavior the resulting system must provide.

One Requirement should express one independently judgeable behavior whenever practical.

Avoid combining multiple unrelated behaviors into one Requirement.

Bad example:

    The system must support login, logout, password changes, password recovery, and have a smooth attractive interface.

Prefer independent requirements such as:

    AUTH-001 Login
    AUTH-002 Logout
    AUTH-003 Password change
    AUTH-004 Password recovery
    UI-001 Authentication interface

The goal is not to maximize the number of requirements.

The goal is to prevent several independently required behaviors from being bundled together and later described as "partially complete".

---

## 11. Preconditions

Preconditions define when the Requirement applies.

Example:

    Preconditions:
    - The user is authenticated.
    - The user has administrator permission.

Another example:

    Preconditions:
    - The item is ammunition.
    - The high-value safe-container rule has not been triggered.

Preconditions are normative when present.

---

## 12. Acceptance

Acceptance clarifies observable conditions that demonstrate the Requirement has been satisfied.

Example:

    Requirement:
    Repeated create requests with the same idempotency key must not create multiple orders.

    Acceptance:
    - The first request creates one order.
    - A repeated equivalent request creates no additional order.
    - Both requests refer to the same business object.

Acceptance MUST NOT silently introduce unrelated independent functionality.

If an acceptance item is itself an independently meaningful user requirement, it should normally receive its own Requirement ID.

---

## 13. Failure Behavior

Failure Behavior defines required system behavior when an operation cannot successfully complete.

Example:

    Failure Behavior:
    - An invalid move leaves the item at its original location.
    - No item may be lost or duplicated.
    - No partial state change may remain.

Another example:

    Failure Behavior:
    - A failed database write rolls back the entire transaction.
    - No partially created order may remain.

Failure Behavior is normative when present.

---

## 14. Verification Constraints

Verification Constraints define what is NOT sufficient evidence, or what level of interaction is required for final verification.

Example:

    Verification Constraints:
    - The behavior must be triggered through real keyboard input.
    - Directly calling the internal event handler is not sufficient final evidence.

Another example:

    Verification Constraints:
    - Verification must use a running service connected to the real database layer.
    - A mocked repository is insufficient as final evidence.

This field is especially useful when implementation-level tests could pass while the real user-visible or system-level behavior remains broken.

It should not unnecessarily prescribe a specific testing framework.

---

## 15. References

References may point to design files, standards, protocols, datasets, images, or other supporting material.

Example:

    References:
    - docs/design/home-final.png
    - docs/api/openapi.yaml

A reference does not automatically make every statement in the referenced artifact a requirement.

Only behavior explicitly incorporated into the Requirement is normative unless the Requirement explicitly states otherwise.

---

## 16. Notes

Notes contain non-normative explanation or context.

Example:

    Notes:
    - This interaction is based on the previous product version.
    - Animation may be improved in a later task.

Notes MUST NOT create additional acceptance obligations.

A Task Auditor MUST NOT fail a requirement solely because a non-normative Note has not been implemented.

---

## 17. Global requirements

Cross-cutting rules may be represented as normal Requirement blocks under a Global Requirements section.

Example:

    ### GLOBAL-001 — Atomic state-changing operations

    Required: yes
    Verification: auto

    Requirement:
    Unless another requirement explicitly permits partial success, a failed state-changing operation must not leave partial state modifications.

    Acceptance:
    - Existing data is not lost.
    - Data is not duplicated.
    - No half-completed state remains after failure.

Global requirements are audited in the same way as other requirements.

---

## 18. No runtime status inside authoritative requirements

Authoritative requirement documents describe desired behavior only.

They MUST NOT contain autonomous runtime state such as:

    Status: implemented
    Status: partial
    Test: passed
    Verified: yes

Implementation status, evidence, audit verdicts, retries, and historical results belong to Orchestrator runtime state.

This prevents the source of truth from becoming mixed with Agent-generated claims.

---

## 19. Requirement hierarchy

Normal Markdown headings may organize requirements.

Example:

    ## Inventory

    ### INV-001 — Move item

    ### INV-002 — Rotate item

A complex capability may use related stable IDs:

    INV-020.1
    INV-020.2
    INV-020.3
    INV-020.4

Each is still an independently tracked Requirement.

The initial implementation does not require a separate model-generated parent/child status hierarchy.

---

## 20. No partial runtime state

A single Requirement is never accepted as "partially complete".

Candidate runtime states are:

    pending
    verified
    confirmed_gap
    insufficient_evidence
    awaiting_human
    human_verified

If a feature contains multiple independently required behaviors, those behaviors should use separate Requirement IDs.

This avoids ambiguous conclusions such as:

    mostly implemented
    partial but non-blocking
    domain complete but UI pending

---

## 21. Requirement snapshot

When an autonomous task starts, the Controller mechanically:

1. identifies the declared authoritative requirement files;
2. copies them into task runtime state as a frozen snapshot;
3. computes a requirement-set fingerprint;
4. mechanically extracts Requirement IDs and structural metadata required for runtime tracking.

No model-generated semantic translation occurs during this process.

The frozen requirement snapshot is the acceptance authority for that task revision.

---

## 22. Requirement revision

If the human intentionally changes authoritative requirements during an active task, this is a Requirement Revision.

A Requirement Revision MUST NOT be treated as an ordinary source-code edit.

The Controller preserves the previous requirement revision and creates a new frozen revision.

Evidence produced against an older requirement revision cannot automatically prove compliance with the new revision.

The detailed runtime revision and re-audit procedure is defined by the Task Audit architecture.

---

## 23. Core principles

1. User-confirmed authoritative requirements are the single semantic source of truth.
2. Autonomous models cannot rewrite authoritative requirements.
3. The Controller tracks requirement state but does not reinterpret requirement meaning.
4. Every independently audited requirement has a stable ID.
5. Blocking importance is decided by Required, not by an Agent at runtime.
6. Verification ownership is decided by Verification.
7. Acceptance clarifies a Requirement rather than silently creating unrelated requirements.
8. Runtime status and evidence stay outside the authoritative requirement source.
9. The Task Auditor evaluates against the frozen original requirement text.
10. No second model-generated requirement translation may silently replace the human-approved requirement source.
