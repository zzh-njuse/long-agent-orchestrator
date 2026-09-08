# Human Autonomy Boundary

Version: 1.0
Status: normative frozen human-authority contract; implementation is phased

Implementation ledger: `docs/recovery-architecture-implementation-plan.md`.

This document defines five distinct human-facing authority systems:

1. **Failure Escalation（失败升级）**
2. **Human Decision Required（人工决策请求）**
3. **Human Authorization Required（人工授权请求）**
4. **Human Verification（人工验证）** — the human acts as verifier of the
   deliverable; historical documents may call this Product Verification.
5. **Operator Intervention（操作员干预）** — a separate recovery protocol
   that records guidance and may open only its defined bounded epochs.

PLAN Revision and initial PLAN approval are additional explicit, no-timeout
PLAN-authority protocols. Neither is collapsed into Operator Intervention or
automatically relabeled Human Authorization; a PLAN revision that changes
user-owned semantics additionally requires Human Authorization.

This document builds on `docs/failure-classification-map.md` and refines its
separation into semantics, timeout policy, current mapping, authority, and
migration rules.

At baseline `03dc08f` these categories are semantic projections above legacy
runtime signals. Candidate observation/shadow code may record projections, but
the state machine, routing table, budget authorities, Verified Gate, and Audit
remain authoritative. No projection or recommendation grants a transition.

---

## 1. Core principle

**Failure and Decision are different categories.**

- **Failure（失败）** — *the system cannot complete the current
  objective.* The system attempted automatic recovery and cannot
  safely continue. Handled by Failure Classification + Recovery Policy
  (`docs/failure-classification-map.md` Sections 2–4).
- **Decision（决策）** — *the system can continue, but a choice
  requires human input.* Execution is healthy; a legitimate choice is
  open. Handled by this boundary.

A stop that belongs to one category must never be serviced by the
mechanisms of the other. Concretely:

- A failure escalation must never be resolved by a decision timeout or
  a default answer. Silence never repairs a failure.
- A decision request must never be escalated as though the system were
  broken. The system is not failing; it is asking.
- An authorization request must never be answered by anyone other than
  the human. Neither a failure-recovery protocol, a timeout, nor a
  model choice may substitute for the human's consent.

Use two axes. First record **why the system stopped**: failure escalation,
ordinary decision, authorization request, or Human Verification. Then record
**which explicit human protocol/action may follow**, such as PLAN Revision or
Operator Intervention. A recovery action does not relabel the originating
failure as a decision or authorization. Ambiguous request semantics fail closed
without using a timeout.

---

## 2. Semantic definitions

### 2.1 Failure Escalation（失败升级）

**Meaning.** The system attempted automatic recovery within its
existing budgets and cannot safely continue. The escalation is the
*terminal record* of a failure history (see Failure Classification Map
Section 3.3): it says "automatic handling is exhausted; a human must
act."

**Examples** (current `human_required_reason` values in parentheses):

- repair-round budget exhausted (`repair_limit_reached`);
- audit protocol budget/corrections exhausted or structurally invalid
  auditor output (`audit_protocol_failed`);
- the verification environment is durably unavailable
  (`verification_environment_unavailable`);
- a stage exhausted its lifetime Development attempt budget, or
  Development-side repair planning failed structurally
  (`development_blocked` — note: this reason is currently overloaded;
  see Section 3.3 and Failure Classification Map Section 3.3).

**Timeout policy.** **No timeout continuation. Ever.** The
`human_required` macro state carries no deadline field. Ordinary
`autonomous-resume` refuses it; only explicit human entry points
(operator intervention, `autonomous-fresh-audit`,
`autonomous-revise-plan`, requirement revision at start) may leave it.
A deadline that "auto-continues" a failure escalation would convert
silence into a recovery decision — exactly what Section 5 forbids.

**Human authority.** The human may provide **diagnosis** and
**constraints**, then invoke an existing explicit recovery protocol. Operator
Intervention may open only recovery/finalizer, Audit protocol, and Audit repair
epoch windows. PLAN Revision may replace an exhausted logical-stage
incarnation; a fresh Audit Cycle uses its own existing authority. None resets
history or global accounting, and escalation never grants model authority.

### 2.2 Human Decision Required（人工决策请求）

**Meaning.** Multiple valid approaches exist while the objective is
untouched:

- requirements unchanged;
- acceptance criteria unchanged;
- user goals unchanged.

The question is *"which way forward?"*, not *"what went wrong?"*. A
decision request is **not a failure event**, is never recorded as one,
and draws on no recovery route (Failure Classification Map Section
9.1).

**Examples:**

- implementation strategy selection (library vs. hand-rolled; rewrite
  vs. extend);
- engineering trade-offs within unchanged acceptance (performance vs.
  memory; sync vs. async);
- resource allocation choices that do not change scope.

**Timeout policy.** **Timeout allowed（决策超时）.** Because every
option preserves the objective, a *predefined default* is a safe
answer. When the request goes unanswered until its deadline, the
runtime may continue using the default.

**Fallback restrictions.**

1. The fallback must be **predefined at request creation** — written
   into the pending record before the wait starts, never invented at
   deadline time.
2. The fallback must itself satisfy the Decision precondition: it may
   not change requirements, acceptance criteria, user goals, safety
   constraints, or product scope. If no safe default exists, the
   request is not a Decision — classify it Authorization (Section
   2.4).
3. The fallback must be **recorded as a fallback**. The resolution
   artifact carries `source="fallback"`, and the decision log makes
   the non-human origin inspectable.
4. Timeout continuation is the *only* thing a fallback authorizes. It
   grants no budget, opens no epoch, and resolves no failure.

### 2.3 Human Authorization Required（人工授权请求）

**Meaning.** Continuing requires **changing** any of:

- requirements;
- objectives;
- acceptance criteria;
- safety constraints;
- product scope.

The human is not being asked for advice among safe options; the system is
asking permission to alter what the human owns. PLAN Revision remains a
separate explicit no-timeout approval/recovery protocol. A revision that
changes any item above additionally requires Human Authorization; a replacement
stage within frozen semantics does not become an ordinary timeout-able Decision.

**Examples:**

- adding features or removing required behavior;
- lowering acceptance criteria;
- changing product direction or user-defined goals;
- re-activating a changed authoritative requirement set (the human
  edited the requirement source; the runtime detects drift).

**Why timeout is forbidden.** Silence must never be interpreted as
consent. An authorization request exists precisely because the runtime
proposes to modify something only the human may modify; a timeout
default that "approves" the change would let the system *grant itself
the human's authority* — self-authorization by deadline. There is no
safe predefined default for "change what the user asked for,"
because any default *is* a choice the human never made. Therefore:
**must pause until explicit human authorization; no automatic
continuation.** A request that receives no answer simply remains
pending, indefinitely.

### 2.4 Two-axis classification

First classify the fact that caused the stop:

1. If the system cannot complete the current objective, record **Failure
   Escalation**. A later recovery proposal does not erase or rename it.
2. If execution is healthy but continuation proposes changing user-owned
   semantics, record **Human Authorization Required**.
3. If execution is healthy and all alternatives plus the pre-recorded fallback
   preserve the objective, record **Human Decision Required**.
4. **Human Verification** is orthogonal and comes from requirement verification
   policy, not this failure/request choice.

Then select an independently authorized human protocol/action. PLAN Revision or
Operator Intervention may follow a Failure Escalation; that does not transform
the failure into an authorization or decision. If a recovery proposal itself
changes user-owned semantics, record a separate Authorization request and keep
the original failure history. Ambiguous semantics fail closed with no timeout.

---

## 3. Current implementation mapping

The runtime today implements the boundary through three status values
(`src/long_agent_orchestrator/autonomous_state.py:23-30`):
`blocked` (fail-closed non-human stop), `waiting_input` +
`pending_input_type` (waiting for structured human input), and
`human_required` + `human_required_reason` (escalation/authority
terminals). The mapping below records, for each mechanism, its current
behavior and its **future semantic ownership** under this boundary.

| Mechanism | Current surface | Future semantic ownership |
| --- | --- | --- |
| `human_required` | Macro stop status, eight reasons, exit code 3, no deadline | **Split**: failure escalations + one authority event (see 3.1) |
| `human_required_reason` | Eight-value Literal, uniform "stop" routing | **Split** by category (see 3.2) |
| `stage_decision` | `waiting_input` pending with deadline + fallback (legacy 15-min default; typed requests normalized to a 30-min floor, §4.2) | **Human Decision Required** for typed capability-driven requests (closed registry + closed option set is the mechanical proof, §3.3); legacy free-text remains **Candidate** under `UNPROVEN_LEGACY` |
| `plan_revision` | `waiting_input` pending, `deadline=None`, fallback refused | Independent no-timeout PLAN approval/recovery protocol; additionally Authorization when user-owned semantics change |
| `initial_plan_approval` | `waiting_input` after planning-only bootstrap, `deadline=None`, no automatic fallback | Independent no-timeout approval of the exact initial PLAN revision + fingerprint; approve / revise / reject only |
| `requirement_revision_required` | `human_required` reason from requirement-source drift | **Human Authorization Required** (authority event, not a failure) |
| `requirement_verification` | `waiting_input` + immutable HVRQ, no deadline | **Human Verification** |
| Operator Intervention | explicit INT record and Controller-derived anchor/epoch | Separate recovery protocol; never a request answer or product verdict |

The compatible Phase F projection is implemented by
`human_request_semantics.py`. It does not rewrite these durable protocols or
grant transition authority. In particular, legacy `stage_decision` is projected
as `HUMAN_DECISION_REQUIRED` with `authority_validation=UNPROVEN_LEGACY`; this
records the existing deadline/fallback behavior but explicitly withholds Phase G
eligibility until an objective-preservation validator exists. A typed
capability-driven request (§3.3) whose pending record carries the
Controller-validated typed payload is projected with
`authority_validation=CONTROLLER_SEPARATED` and passes the frozen
`phase_g_timeout_eligible` gate; the proof is structural (closed registry
membership plus a closed option enumeration), not prose-based.


### 3.1 `human_required`（宏观状态）

**Current behavior.** A dedicated status entered only through
`escalate_to_human_required` (`src/long_agent_orchestrator/
human_required_escalation.py`), which validates the reason, preserves
the pre-escalation continuation facts (first crossing only),
**terminates the active operator-intervention epoch**, and overwrites
`last_stage_result = "human_required"`. The routing table stops on it
unconditionally (`autonomous_routing.py`: no Development, Audit, or
Repair may automatically continue); `autonomous-resume` refuses it
("explicit human action is required"); the CLI exits with code 3.
Leaving the state requires an explicit human entry point: operator
intervention (which restores the preserved source workflow), a fresh
audit (`autonomous-fresh-audit`, reason-gated), or the plan-revision
workflow (`autonomous-revise-plan`, reason-gated to
`development_blocked`). Historical reason/detail/timestamp are never
erased by resume.

**Future semantic ownership.** The macro mechanics (fail-closed stop,
epoch termination, source-state preservation, immutable history) are
correct for **Failure Escalation** and must be preserved. What must
*not* persist is the conflation of categories inside one status: today
`human_required` terminates failure histories (`repair_limit_reached`,
`audit_protocol_failed`, `verification_environment_unavailable`,
`verification_infrastructure_unresolved`,
`verification_recovery_state_invalid`,
`development_blocked`) but also carries `requirement_revision_required`,
which is not a failure at all (Section 3.5), and reserves
`human_decision_required`, which this boundary re-owns as a decision
state (Section 3.2). Future evolution keeps `human_required` as the
Failure Escalation terminal and expresses authorization waits in the
`waiting_input` family, where an explicit pending human answer — never
a deadline — resolves them.

**Persistence groundwork (2026-08-25).** The 2.2 migration delivered the
persistence skeleton for this split without touching semantics: the v2
authoritative persistence format (`autonomous_state_v2.py`) freezes the
closed six-value macro-state vocabulary as a discriminated union with
reserved per-status payload slots, and carries the HUMAN_REQUIRED
escalation payload as a durable history block validated at the single
read/write gate (a structured reason is mandatory). The semantic
ownership described above remains future work.

### 3.2 `human_required_reason`

**Current behavior.** Closed eight-value Literal
(`src/long_agent_orchestrator/autonomous_state.py:45-54`):
`repair_limit_reached`, `audit_protocol_failed`,
`verification_environment_unavailable`,
`verification_infrastructure_unresolved`,
`verification_recovery_state_invalid`,
`requirement_revision_required`, `human_decision_required`,
`development_blocked`. Routing is uniform stop; the reason selects
which human entry point is *legal* (e.g. fresh-audit accepts only
`audit_protocol_failed`; revise-plan only `development_blocked`).

**Future semantic ownership.**

| Reason | Future category | Note |
| --- | --- | --- |
| `repair_limit_reached` | Failure Escalation | Terminal of PRODUCT_DEFECT repair-budget exhaustion. |
| `audit_protocol_failed` | Failure Escalation | Terminal of AUDIT_PROTOCOL_FAILURE. |
| `verification_environment_unavailable` | Failure Escalation | Terminal of durable ENVIRONMENT_FAILURE. |
| `verification_infrastructure_unresolved` | Failure Escalation | Terminal of VERIFICATION_INFRASTRUCTURE: bounded verification recovery stopped (preflight failure, no progress, exhaustion, unrepairable cause), an executed-failure diagnosis attributed the failure to verifier infrastructure without a validated repair, or the diagnosis bound itself was exhausted. |
| `verification_recovery_state_invalid` | Failure Escalation | Terminal of CONTROL_PLANE_FAILURE: durable verification-recovery state is inconsistent with the current PLAN attempt or verification facts. |
| `development_blocked` | Failure Escalation — **after split** | Currently overloaded (stage budget exhaustion; repair-planning protocol failure; reserved design-level blocker; the plan-revision workflow macro-state; exhausted or invalid verification-failure diagnosis). Must be *separated* into single-meaning reasons (Failure Classification Map Sections 3.3, 7) before it can be classified cleanly. |
| `requirement_revision_required` | **Human Authorization Required** | Not an execution failure: an authority/consistency event (Section 3.5). |
| `human_decision_required` | **Human Decision Required** | Reserved Literal with **no runtime setter**. This boundary assigns its meaning (§2.2); any future setter must implement the §2.2 fallback restrictions and must not route through the failure-escalation macro state. |

### 3.3 `stage_decision`

**Current behavior.** The single timeout-eligible human-input surface.
A Development stage may propose a structured question in
`STAGE_RESULT.json` (`human_request`); the Controller creates a
`pending-human-input.json` record (`create_pending_for_stage`) and
sets `status="waiting_input"`,
`pending_input_type="stage_decision"`. The pending record carries a
**predefined `fallback`** and a **deadline**:
`deadline = created_at + human_wait_minutes`
(`src/long_agent_orchestrator/human_input_runtime.py`), default
**15 minutes** (Section 4.2; typed capability-driven requests instead
receive the normalized 30-minute floor). The human answers via
`autonomous-answer`; `resolve_pending_input` applies a timely answer
with `source="human"`, and at deadline-without-answer applies the
fallback with `source="fallback"`; late answers are discarded. The
resolution is durably recorded (`human-resolution.json`, appended to
`DECISIONS.md`), and the graph routes back to Development
(`paused + handoff_ready + stage_complete`). In non-continuous mode an
unresolved pending is a true operator boundary: the invocation returns
immediately and no deadline is applied while the operator is away.

**Target semantic ownership.** The legacy free-text shape is only a
**candidate Human Decision Required**: no mechanical proof exists that its
model-authored question, answers, and fallback preserve Requirements,
Acceptance Criteria, goals, scope, and safety. The current predefined
fallback and recorded source are necessary but not sufficient. Neither a
weak event label nor a shadow-policy match proves that precondition.

**Authority proof (2026-08-25, rulings D2/D2a; implementation 2.4).**
Typed capability-driven requests satisfy the precondition structurally:
`request_schema=capability_v1` admits only kinds from the closed
capability registry (`decision_capability.py`), every kind declares the
user-owned semantics it preserves, the option list is closed (proving
"all answers" at once), and the persisted fallback must be one of the
options. The Controller re-validates registry membership at the creation
seam, records `CONTROLLER_SEPARATED` on the pending record, constrains
answers to the closed option ids, and applies the registered fallback
option id at deadline. Such requests are **Human Decision Required** (not
merely candidates), pass the Phase G gate, and receive the normalized
wait of Section 4.2. Legacy three-field requests keep `UNPROVEN_LEGACY`
and their 15-minute grandfathered default. Phase G still may not touch
any no-timeout protocol (Section 4.3).

### 3.4 `plan_revision`

**Current behavior.** A model (Development stage, or the read-only
planner behind `autonomous-revise-plan` after
`HUMAN_REQUIRED(development_blocked)`) *proposes* a PLAN revision in
`PLAN_REVISION_REQUEST.json`; the Controller screens it
(`screen_plan_revision_request`: `human_review` or `rejected`) and, on
`human_review`, creates a pending input with **`deadline=None`** and
the literal fallback text *"No automatic fallback; explicit human
approval is required."*
(`src/long_agent_orchestrator/plan_revision_runtime.py`). Resolution
accepts only an explicit human answer (`autonomous-answer`; decision
parsed as approve / reject / revise); `apply_plan_revision_resolution`
**refuses fallback** ("PLAN revisions cannot be resolved by fallback"),
re-screens, persists an immutable audit, and only then merges: approved
stages become fresh incarnations (`attempts = 0`, new lifetime budget)
while unchanged stages keep their runtime state. Reject/revise of a
request that originated from `HUMAN_REQUIRED(development_blocked)`
**restores the boundary** rather than continuing
(`human_required_plan_revision_reentry.py`). The waiting-input handler
never polls or applies deadlines for this input type.

**Target semantic ownership.** PLAN Revision remains its own explicit,
no-timeout PLAN-authority protocol and Recovery Route. It may replace an
exhausted stage with a fresh incarnation while preserving the old stage and
history. When a revision proposes changes to Requirements, Acceptance Criteria,
goals, product scope, or safety, the proposal also requires Human Authorization;
the PLAN protocol alone cannot authorize those semantics. The implemented
no-deadline, no-fallback, boundary-restoring behavior remains mandatory.

### 3.4a `initial_plan_approval`

**Current behavior.** A persistent-plan start runs one planning-only,
read-only invocation, validates and persists `PLAN.json`, then creates a
no-deadline pending input with
`pending_input_type="initial_plan_approval"`. Development cannot start while
the gate is unresolved, including under `--continuous`.

The human resolves it through `autonomous-answer`:

- `approve` freezes the reviewed PLAN revision and canonical content
  fingerprint, including its `execution_policy`; approval itself performs no
  Development call, and a later explicit `autonomous-resume` starts
  `stage-001`;
- `revise` plus feedback re-enters the same planning-only gate and publishes
  a new revision for another review;
- `reject` blocks the task.

There is no deadline or fallback, and every Development commencement checks
that the current PLAN still matches the approved identity. Later
Controller-mediated PLAN revisions, audit repair appends, and validated
structural splits re-stamp that binding as part of their own authorized
transaction.

**Semantic ownership.** Initial PLAN approval is a dedicated no-timeout
PLAN-authority protocol, not a timeout-eligible Human Decision. It approves an
execution decomposition under already-frozen task/Requirement semantics; it
cannot delete or weaken requirements, and silence never approves it.

### 3.5 `requirement_revision_required`

**Current behavior.** Raised when frozen bytes of the active Requirement
Revision no longer match the repository. The guard runs at every Controller
continuation seam. Before entering
`HUMAN_REQUIRED(requirement_revision_required)`, it now persists a strict
`human-authorization-request.json` containing:

- the requested change and reason;
- current authoritative and proposed values as content digests plus stable
  source references;
- affected authority surfaces;
- structurally null `deadline` and `fallback` fields.

The proposal is idempotent for the same drift and cannot overwrite a different
pending proposal. Malformed/conflicting proposal state fails closed as
`requirement_revision_invalid`. It never changes `active.json`, creates a
Requirement Revision, or mutates the repository.

**Semantic ownership.** **Human Authorization Required**, specifically the
human-initiated flavor: the human has already changed a source, while the frozen
revision remains authoritative until an explicit safe revision/restart. This is
an authority event, not an execution failure. Silence cannot approve it.

**Resolution: one explicit human apply seam (D3 ruling).** There is still no
generic in-band approval path: the model can never apply, approve, or time out
a Requirement mutation. The exit is a dedicated, human-only CLI command,
`autonomous-apply-requirements`, runnable only under the Controller main lock
while the task sits in `HUMAN_REQUIRED(requirement_revision_required)`:

- the human supplies the complete new source set explicitly
  (`--requirement-file` / `--requirement-reference`, same shape as bootstrap;
  paths may be added or removed). The pending proposal is a display projection
  of the drift only and is never consumed as an authoritative input;
- the command freezes a new Requirement Revision from those explicit sources,
  integrity-checks it, atomically flips `active.json`, writes an immutable
  apply record (`requirement-revision-apply-history/{revision}.json`), and
  restores the pre-escalation routing state. The proposal stays PENDING as
  historical evidence; history is never rewritten;
- PLAN is deliberately not mechanically altered: it is retained and re-reviewed
  by a fresh audit cycle. The rebinding is lazy — the next continuation's
  audit-cycle resolution detects the `active.json` mismatch and bootstraps a
  new audit cycle with a rebuilt all-pending Requirement State bound to the
  new Revision + Snapshot + Cycle. Old evidence remains historical in its old
  cycle directory (§30.1/§30.2);
- each PLAN revision is stamped with the active Requirement Revision id as
  pure provenance (audit/display only, never a gate).

After a successful apply the task is paused and the human must explicitly
resume; there is no timeout or automatic continuation. Model participation is
zero throughout. All prior enforcement points (drift guard, source authority,
proposal immutability) remain unchanged.

### 3.6 `requirement_verification`

**Current behavior.** When the Verified Gate finds no blocking
requirement but at least one Required manual/hybrid requirement
pending its human side, the completion runtime creates an immutable
**Human Verification Request** (`HVRQ-NNNNNN`, bound to one Requirement
Revision + Project Snapshot + Audit Cycle) and sets
`status="waiting_input"`,
`pending_input_type="requirement_verification"`,
`last_stage_result="human_verification_pending_input"`. The human
answers per requirement via
`autonomous-verify --decision REQ_ID=STATUS` with status `verified` /
`rejected` / `deferred`; submissions are an append-only ledger and
already-decided requirements can never be rewritten. `verified`
produces Human Evidence and derives `final_status="verified"` through
the deterministic Controller rules; `rejected` derives `blocked`, the
request itself is concluded (the human is never forced to answer
siblings), and the state returns to the re-audit seam where the next
Verified Gate routes the rejection **through repair authority**;
`deferred` mutates nothing and the wait continues. The wait is handled
by a dedicated resolver that must never fall into the generic
stage-decision waiting path.

**Future semantic ownership.** **Human Verification（人工验证）.**
The human is not deciding among options and not authorizing a change —
the human is *verifying the deliverable* against the frozen
requirement source. This is a fourth interaction type (Section 4.3),
distinct from all three boundary categories; conflating it with either
Decision or Authorization would be a category error. Its current
mechanics — immutable request, append-only incremental decisions,
deterministic final-status derivation, rejection-through-repair —
already match that ownership and must be preserved.

### 3.7 Operator Intervention

**Current and target ownership.** Operator Intervention is a separate recovery
protocol, not a Decision answer, Authorization approval, PLAN Revision, or
Human Verification verdict. The Controller derives the Recovery Anchor from
durable workflow state; operator/model prose is guidance and constraints only.

An operator **may**:

- provide diagnosis and constraints;
- explicitly activate the already-defined bounded recovery/finalizer, Audit
  protocol, or Audit repair epoch windows.

An operator **may not**:

- select or override the Recovery Anchor;
- replenish a logical stage's Development attempts or reset global accounting;
- change PLAN/Requirement/Acceptance/scope/safety semantics through guidance;
- modify evidence or an Audit verdict;
- answer Human Verification, declare completion, or bypass the Verified Gate.

Every intervention and epoch baseline is durable. Historical counters remain
cumulative. See `docs/operator-intervention-runtime.md`.
---

## 4. Timeout policy

### 4.1 Normative table

| Boundary category | Timeout continuation |
| --- | --- |
| **Failure Escalation** | **Forbidden — no timeout continuation.** No deadline exists on the `human_required` macro state; ordinary resume refuses it; only explicit human action leaves it. Silence never repairs a failure. |
| **Human Decision Required** | **Allowed.** Deadline with predefined default fallback, recorded as `source="fallback"`. The only category that may continue on silence. |
| **Human Authorization Required** | **Forbidden — no timeout.** `requirement_revision_required` prohibits continuation at every seam. PLAN Revision is a separate no-timeout protocol and is not collapsed into this request category. Silence keeps the task paused, indefinitely. |
| **Human Verification** | **Forbidden — no timeout.** The HVRQ carries no deadline field; `waiting` can persist indefinitely; `deferred` intentionally leaves requirements pending. A timeout default would fabricate human verdicts. |
| **PLAN Revision** | **Forbidden — no timeout.** The pending record has `deadline=None`; resolution rejects fallback and requires explicit human action. |

The decision-timeout mechanism is **not** a failure-recovery
mechanism and **not** an approval mechanism. It answers one question
only: "which of several objective-preserving options shall we take by
default?"

### 4.2 Current implementation: `stage_decision` default is 15 minutes

The only implemented timeout is the stage-decision deadline:

- CLI flag: `--human-wait-minutes`, `default=15` ("Minutes to wait for
  human decision before using fallback"; positive integer)
  (`src/long_agent_orchestrator/cli.py`, parser and the
  `getattr(..., 15)` default-fallbacks in the resume/start paths; the
  same default is carried by the graph handler factory).
- Deadline arithmetic: `deadline = created_at +
  timedelta(minutes=human_wait_minutes)`
  (`src/long_agent_orchestrator/human_input_runtime.py:374`).
- On expiry without a timely answer, the resolution is applied with
  `source="fallback"`; in continuous mode the runtime polls inline
  (1.5 s interval) up to the deadline, then falls back; in ordinary
  mode the invocation returns to the operator and no deadline runs
  while the operator is away.

**TARGET (landed 2026-08-25, rulings D2/D2a, follow-up plan item 2.4):**
the capability-driven schema (§3.3) mechanically proves typed requests, so
the Phase G normalization now applies — to eligible requests only — as a
**30-minute protocol floor** (`PHASE_G_NORMALIZED_WAIT_MINUTES` in
`human_input_runtime.py`): shorter waits are raised to the floor (erring
toward more human time), longer explicit waits are honored. Legacy
free-text requests are not eligible and keep their exact **15-minute**
behavior. The number never expands eligibility: admission remains closed
registry membership through the frozen `phase_g_timeout_eligible` gate,
and only a proven Human Decision may time out.

### 4.3 Non-goals for timeout

No future change may add a deadline to: the `human_required` macro
state, `plan_revision` pendings, the `requirement_revision_required`
stop, or any Human Verification Request. "Configurable timeout for
authorization" is a contradiction in terms — see Section 2.3.

---

## 5. Human authority boundary

This section partitions decision authority between models and humans.
It refines the Human CAN / CANNOT lists of the Failure Classification
Map (Section 5) and the operator-intervention authority boundaries
(`docs/operator-intervention-runtime.md` Section 10); it adds no
authority and removes none.

### 5.1 What models may decide

Within the frozen requirement set, existing budgets, and protocol
contracts:

- **Technical means.** How to satisfy an unchanged requirement:
  implementation strategy, code changes, stage plans, repair plans.
  This is the Development Agent's entire legitimate discretion.
- **Proposing, never resolving.** A model may *raise* a structured
  human request — a stage-decision question, a PLAN-revision request,
  an audit verdict, a verification definition — and must then stop at
  the boundary. Proposal is a power; resolution is not.
- **Owned verdict seams.** The Task Auditor produces automated
  requirement verdicts and the Development Agent produces supporting
  claims, each through their controlled interfaces, each validated and
  persisted by the Controller. Authority here is *procedural*: the
  model speaks within its seam; the Controller owns the transition.
- **Objective-preserving choices.** Choices where every option leaves
  requirements, acceptance, and goals untouched may be taken
  autonomously; when such a choice is genuinely open and consequential,
  the correct expression is a **Human Decision Required** request with
  a predefined default — a question, asked before acting, not a
  unilateral act.

In all cases the model never chooses lifecycle transitions: routing is
table-driven Controller authority.

### 5.2 What models must never decide

- **Anything in Section 2.3's list.** No model may change
  requirements, objectives, acceptance criteria, safety constraints,
  or product scope — including authorizing itself further Development
  past an exhausted budget. If a model believes a requirement must
  change, it requests human authorization; it never edits the source.
- **Self-answering.** No model may resolve a human request it raised —
  not by direct answer, not by reinterpreting operator guidance as an
  answer, not by deadline.
- **Treating silence as consent.** Silence may select only a
  predefined Decision fallback (§2.2). Silence over an escalation or
  an authorization request must leave the task stopped.
- **Human verification.** No model may set a manual/hybrid
  requirement's human status, produce Human Evidence, or mark such a
  requirement `verified`. Product acceptance is human property
  (§3.6).
- **Completion and downgrade.** No model may declare TASK_COMPLETE
  past the Verified Gate, downgrade a `Required` requirement, or
  override the gate with natural-language justification.
- **Budgets and history.** No model may raise budgets, reset counters,
  open or extend autonomy epochs, or rewrite evidence, verdicts,
  failure history, or requirement semantics (no second model-generated
  requirement interpretation).

### 5.3 What humans decide — and how they are bounded

Humans decide: diagnosis of ambiguous failures; constraints; explicit
recovery actions (fresh Audit, PLAN Revision, or Operator Intervention); and
product outcomes (verify/reject requirements, accept or refuse the deliverable).
The *how* remains bounded: evidence and recorded verdicts are immutable;
Operator Intervention may renew only its three defined epoch families; only a
human-approved PLAN Revision may create a replacement stage with a new local
Development budget; global accounting never resets. No human path bypasses the
Verified Gate — human product decisions are recorded within it. Within those
constraints, human product decisions are final.

### 5.4 Read-only recovery explanation

`autonomous-status` exposes one advisory `human_recovery` projection in JSON and
equivalent text fields. It reports the stop reason, Failure Class, request
semantic/protocol, allowed human actions, recommendation, relevant budgets, and
recovery authority.

This projection is not a command and carries `advisory_only=true`. Allowed action
labels identify the protocol a human may invoke; they do not prove that a later
request is valid. The Controller still validates every PLAN revision, Operator
Intervention Recovery Anchor, Human Verification submission, and Requirement
authority boundary at its authoritative seam.

Optional corrupt observability records are reported as warnings without writes.
They never become evidence, approval, a recovery route, or a budget grant.

---

## 6. Migration principles

Evolution toward this boundary is constrained by five rules. They
mirror and extend the Phase 0 non-goals (Failure Classification Map
Section 8) and the operator-intervention compatibility contract.

1. **No state machine rewrite.** The existing status enum, routing
   table, and lifecycle loop remain the sole control-flow authority.
   The boundary is expressed as classification above existing
   signals — derived labels, additive fields, reason-value splits —
   never as a new engine. Old checkpoints must load and resume with
   no migration.
2. **Additive evolution.** New categories, reasons, and pending types
   are added; existing literals are never re-purposed in place.
   Overloaded states are **split** into new single-meaning values
   (`development_blocked` first), with old values still readable as
   history. Each new human-facing state must define its boundary
   category, timeout policy, authority, and budget impact *before*
   introduction (Failure Classification Map Section 7).
3. **Classification before routing.** No routing decision may consume
   a human-boundary signal semantically until that signal carries an
   explicit classification. Concretely: Stage 0 — current behavior
   unchanged, this document descriptive; Stage 1 — derive and persist
   the category (Escalation / Decision / Authorization /
   Verification) for every human-facing stop; Stage 2 — connect
   routing to the classification only where the mapped behavior is
   already identical to the current behavior (e.g. refusing deadlines
   for Authorization is already implemented; §3.3's precondition
   check is *not*, and must not be enforced until Stage 1 data
   exists).
4. **Preserve audit authority.** The Verified Gate, immutable
   verdicts and evidence, requirement-revision identity, snapshot
   binding, and rejection-through-repair are untouched by boundary
   work. Human product decisions remain recorded as verdicts; no
   category label may create a path around the gate.
5. **Preserve budget rules.** Classification grants no budget. Operator
   Intervention may open only its existing recovery/finalizer, Audit protocol,
   and Audit repair epoch windows with immutable baselines. Logical-stage
   Development attempts remain non-renewable except through a human-approved
   replacement stage in PLAN Revision; global calls/tokens/cost/runtime remain
   cumulative. A Decision fallback consumes only already-authorized
   continuation and opens no repair window, Audit Cycle, or attempt.

A change that cannot satisfy all five is not ready. The safest path is
the one already proven by the Phase 0/1.5 line: document the semantics,
map the existing signals, then tighten routing one seam at a time,
always fail-closed.

**Proven compliance (2026-08-25).** The 2.2 state-format migration
satisfied all five rules while introducing the v2 authoritative
persistence format: no state-machine rewrite (in-memory model, routing
table and lifecycle loop unchanged; v2 is projection-only at the
read/write gate), additive evolution with old values readable as
history (v1 archives and checkpoints load with zero migration; the
escalation payload survives status changes as a history block),
classification untouched, audit authority untouched, and no budget
change.

---

## 7. Non-goals

This document confers no runtime authority by itself. It does not activate the
dead `human_decision_required` reason, certify legacy `stage_decision`
producers, add a Requirement-mutation protocol, change the legacy 15-minute
current default (the normalized 30-minute floor applies only to typed
eligible requests, §4.2), grant a fallback to any no-timeout system, or
reclassify history.

Every human-facing state, waiting type, timeout, and recovery action must conform
to Sections 2–6 and pass the implementation plan's focused and full validation
gate before it becomes authoritative.
