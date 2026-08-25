# Failure Classification Map

Version: 1.0
Status: normative frozen classification contract; implementation is phased

Companion policy: `docs/recovery-policy-matrix.md`. Implementation ledger:
`docs/recovery-architecture-implementation-plan.md`.

## 1. Purpose

This document defines the **semantic failure taxonomy** for
Long-Agent-Orchestrator: a closed registry of Failure Classes, their
recovery policies, and the boundary of human authority over failure
handling.

Failure Classification is a **semantic layer above existing runtime
signals**. Runtime signals (`failure_kind`, `last_stage_result`,
`human_required_reason`, verification status, audit exceptions) describe
*what mechanically happened*. Failure Classes describe *what kind of
thing went wrong* — where the fault lives and who is responsible for
recovering it.

The taxonomy is a classification of meaning, not a new mechanism. It
does **not** replace:

- **the existing state machine** — task status, autonomous status, and
  routing remain the sole authority for control flow;
- **the existing budgets** — stage attempt budgets, recovery epochs,
  repair rounds, and protocol budgets remain the sole authority for
  resource limits;
- **the existing audit system** — requirement verdicts, evidence, and
  the verified gate remain the sole authority for product truth.

At baseline `03dc08f` this classification is **descriptive**: existing
signals are mapped so later phases can reason semantically. Candidate
observation-only code in the current worktree may construct events and compare
shadow recommendations, but the authoritative router reads only legacy durable
state. No classifier, event, ledger, or shadow recommendation may route,
allocate budget, or override validators until a separately validated migration.

### Classification principles

1. **One event, one class.** Each failure event is attributed to exactly
   one Failure Class. Ambiguity is resolved by the precedence rules
   below, or — when it cannot be resolved — by fail-closed assignment to
   `UNKNOWN_FAILURE`.
2. **Infrastructure faults are never product faults.** A failure of the
   verification machinery, the audit protocol, or the environment must
   never be recorded or accounted as a defect of the product under
   development. This mirrors the existing rule that audit-protocol
   budget exhaustion must not be misreported as a Requirement failure.
3. **Fail closed.** When a signal cannot be confidently classified, the
   system classifies it as `UNKNOWN_FAILURE` and routes to human
   resolution. Unhandled means stop, not guess.
4. **Classification is derived, never authoritative.** A class label
   explains a signal; it does not overwrite it. Signals and their
   persisted history remain the record of record.
5. **Reclassification is forward-only.** As diagnosis improves, an event
   may be reclassified in a *new* recorded judgment. Existing history is
   never rewritten to match (see Section 6).

## 2. Failure Class Registry

The registry is closed: exactly these seven classes exist. Adding a
class requires the extension procedure in Section 7.

### 2.1 PRODUCT_DEFECT（产品缺陷）

- **Definition:** The deliverable under development genuinely fails to
  satisfy a requirement. The fault lives in the product; the machinery
  that built and checked it worked correctly.
- **Examples:** A required requirement is judged `confirmed_gap` after
  audit; a verification command executes cleanly and decisively reports
  the product does not pass; the structured finalizer determines the
  stage output does not satisfy acceptance and that more development is
  required; a human verifies a requirement and rejects it.
- **Typical symptoms:** Blocking requirement verdicts (`confirmed_gap`,
  human `rejected`); decisive `verification_failed`; acceptance-incomplete
  finalizer outcomes; repair requests generated against the product.

### 2.2 VERIFICATION_INFRASTRUCTURE（验证基础设施问题）

- **Definition:** The verification apparatus itself is defective — the
  verification definitions, their contract with the runtime, or the
  artifacts they persist are invalid. The failure describes the
  *verifier*, never the product.
- **Examples:** A verification definition is rejected at preflight
  because it violates command policy, the verifier contract, or a setup
  precondition; a persisted verification result fails schema validation;
  a verification definition is syntactically or semantically invalid and
  is paused as `verification_invalid`.
- **Typical symptoms:** Preflight failure categories (`command_policy`,
  `verifier_contract`, `setup_precondition`); verification result
  parse/schema errors; a command-policy refusal (`rejected`) from the
  verification layer; verification stops before any execution report
  exists.

### 2.3 VERIFICATION_FAILURE（验证失败）

- **Definition:** Verification was attempted and did not produce a pass,
  but the fault attribution is not yet confirmed. This is the *undecided*
  verification outcome: the run itself completed or timed out without
  infrastructure error, and the question "is this a product defect, a
  flaky check, or a slow environment?" is still open.
- **Examples:** A verification command runs and reports failure
  (candidate evidence of `PRODUCT_DEFECT`); a verification command times
  out (attribution ambiguous); repeated verification attempts produce
  inconsistent outcomes.
- **Typical symptoms:** `verification_failed` / `verification_timeout`
  stage results; same-stage re-verification being scheduled; no
  preflight or setup errors present.
- **Diagnosis authority:** Executed `failed` results are bound to an append-only
  diagnosis record containing bounded evidence references, never raw command
  output. The Controller alone maps `PRODUCT_DEFECT` to Development Repair and
  `VERIFICATION_INFRASTRUCTURE` to Verification Repair. Two unresolved
  occurrences exhaust diagnosis and enter Failure Escalation; they never become
  Human Decision Required.

### 2.4 ENVIRONMENT_FAILURE（环境失败）

- **Definition:** The external execution environment failed to support
  the run: API availability, credentials, quotas, process spawning,
  sandbox permissions, or session continuity. Neither the product nor
  the orchestration logic is at fault.
- **Examples:** Rate limiting; API quota exhaustion, invalid
  subscription, frozen or blocked accounts; transient API errors;
  process spawn or setup failures for verification commands; session
  interruption (idle timeout, model progress timeout, tool execution
  timeout); the verification environment being durably unavailable;
  design-level external blockers such as missing credentials or
  inaccessible external resources.
- **Typical symptoms:** The API/transport failure kinds (`rate_limited`,
  `api_error`, quota and account-status kinds); `interrupted`;
  transient-retry exhaustion (`api_retry_exhausted`);
  `verification_environment_unavailable`; spawn/setup errors with an
  external cause.

### 2.5 AUDIT_PROTOCOL_FAILURE（审计协议失败）

- **Definition:** The Task Auditor or its supporting protocol violated
  its own operating contract. The audit machinery failed to produce a
  trustworthy audit within its protocol — schema violations, phase
  protocol errors, interaction limits, or protocol budget exhaustion.
- **Examples:** A Phase A planning surface or Phase B auditor turn
  returns protocol-invalid output; the final verdict violates the audit
  result schema; the auditor exceeds its interaction limit for a cycle;
  audit protocol correction budgets are exhausted.
- **Typical symptoms:** Audit protocol exception types; audit result
  schema/validation errors; `audit_protocol_failed` escalation;
  protocol-budget exhaustion records. Symptomatically *disjoint from*
  requirement verdicts: an `insufficient_evidence` verdict is a
  legitimate audit outcome, not a protocol failure.

### 2.6 CONTROL_PLANE_FAILURE（控制平面失败）

- **Definition:** The orchestration layer itself failed to uphold its
  structural contracts: invalid plan structures, invalid structured
  output from the model at a contract seam, invalid handoff between
  stages, failed finalization, invalid persisted resolution artifacts,
  or corrupted persisted state.
- **Examples:** A plan is structurally invalid (`plan_invalid`,
  `plan_incomplete`); the model emits no required structural marker
  (`no_marker`) or an invalid stage result; a structured finalizer is
  invalid; a stage handoff is invalid; a plan-revision or
  requirement-revision resolution artifact fails validation.
- **Typical symptoms:** Structural-invalidity stage results; recovery
  epochs engaging (bounded finalizer recovery); fail-closed stops on
  persisted-state inconsistency; routing reaching the unhandled stop.

### 2.7 UNKNOWN_FAILURE（未知失败）

- **Definition:** The failure cannot be confidently attributed to any
  class above. This is the fail-closed terminal class: it exists so that
  no unclassifiable condition is silently folded into a confident class.
- **Examples:** A generic `process_error` with no further attribution;
  `unknown` / `invalid_json` failures whose cause cannot be isolated;
  any signal combination the mapping in Section 3 marks as unresolved.
- **Typical symptoms:** Catch-all failure kinds; outcomes the routing
  table cannot handle; recovery leaving the task in an unexpected
  state.

## 3. Existing Signal Mapping

This section maps current runtime signals onto the class registry. It
is descriptive: it records how signals *should be read* semantically.
Where a signal legitimately carries more than one meaning, the row is
marked **AMBIGUOUS** and the required future separation is noted.

### 3.1 `failure_kind`

The run-harness classifier and the controller both write this field,
so its value space is broader than any single literal set.

| Signal values | Class | Notes |
| --- | --- | --- |
| `rate_limited`, `api_error`, quota / subscription / account-status kinds | ENVIRONMENT_FAILURE | Transient-retry policy already treats most of these as retryable. |
| `timeout`, `idle_timeout`, `model_progress_timeout`, `tool_execution_timeout` | UNKNOWN_FAILURE | **AMBIGUOUS** without typed producer/cause provenance. A harness/environment timeout, product hang, and verifier timeout require different routes. |
| `process_error`, spawn/setup failures | UNKNOWN_FAILURE | **AMBIGUOUS** — cause may be control-plane, environment, repository/git, review, or model subprocess. Phase B producer provenance narrows it only for the contract-mapped pairs in §3.6; every other record leaves it UNKNOWN_FAILURE + ambiguous. |
| `permission_denied` | UNKNOWN_FAILURE | **AMBIGUOUS** without producer provenance. A verification-definition policy refusal is infrastructure; an external credential/policy denial is environment. |
| `invalid_json`, `unknown` | UNKNOWN_FAILURE | Model-output contract violations; attribution between CONTROL_PLANE and environment is not derivable from the kind alone. |
| `plan_invalid`, `plan_incomplete`, `plan_blocked`, `plan_revision_invalid`, `plan_revision_resolution_invalid`, `requirement_revision_invalid` | CONTROL_PLANE_FAILURE | Structural/contract validation failures of orchestration artifacts. |
| `verification_invalid` | VERIFICATION_INFRASTRUCTURE | Invalid persisted verification artifact. |
| `budget_exhausted` | — (not a failure by itself) | Normal enforcement boundary. Classify the already-existing underlying failure; exhaustion grants no retry and creates no control-plane defect. |
| `max_turns`, `context_limit` | — (not a failure) | **AMBIGUOUS** — the runtime correctly treats these as non-blocking pauses. If ever classified, they sit between CONTROL_PLANE (session contract) and ENVIRONMENT (resource exhaustion). Future decision required. |

### 3.2 `last_stage_result`

A routing fact, not a failure taxonomy. Mapping of the failure-bearing
values:

| Signal values | Class | Notes |
| --- | --- | --- |
| `verification_failed` | VERIFICATION_FAILURE → candidate PRODUCT_DEFECT | Decisive failure after re-verification confirms PRODUCT_DEFECT. |
| `verification_timeout` | UNKNOWN_FAILURE | **AMBIGUOUS** without typed execution/cause provenance: product hang vs. slow environment vs. verifier definition. |
| `verification_setup_error` | UNKNOWN_FAILURE | **AMBIGUOUS** without typed launcher/verifier/environment provenance. |
| `verification_rejected` | VERIFICATION_INFRASTRUCTURE | Mechanical command-policy refusal before trusted verification. |
| `verification_invalid` | VERIFICATION_INFRASTRUCTURE | See 3.1. |
| `finalizer_stage_acceptance_incomplete`, `finalizer_development_required` | PRODUCT_DEFECT | Stage output does not satisfy acceptance; handled today as same-stage retry. |
| `no_marker`, `stage_result_invalid`, `structured_finalizer_invalid`, `handoff_invalid`, `recovery_incomplete` | UNKNOWN_FAILURE | **AMBIGUOUS** without typed producer provenance; a proven persisted-state/lifecycle invariant violation may later classify as CONTROL_PLANE_FAILURE. |
| `plan_invalid`, `plan_incomplete`, `plan_revision_invalid`, `plan_revision_resolution_invalid`, `requirement_revision_invalid` | CONTROL_PLANE_FAILURE | See 3.1. |
| `error:<failure_kind>` | inherits the kind's class | Composition; classification follows the embedded kind. |
| `interrupted`, `api_retry_exhausted` | ENVIRONMENT_FAILURE | Session interruption; transient-retry exhaustion. |
| `human_required`, `*_pending_input` | — (not failures) | Escalation outcomes and waiting states, not failure events. |
| `plan_exhausted`, `task_complete`, `stage_complete` | — (not failures) | Normal termination and progress facts. |

### 3.3 `human_required_reason`

Escalation terminals. Each reason is the *end state* of a failure
history, so each maps to the class whose escalation it terminates:

| Reason | Terminal of | Notes |
| --- | --- | --- |
| `repair_limit_reached` | PRODUCT_DEFECT | Repair-round budget exhausted. |
| `audit_protocol_failed` | AUDIT_PROTOCOL_FAILURE | Protocol budget/corrections exhausted. |
| `verification_environment_unavailable` | ENVIRONMENT_FAILURE | Durable unavailability of the verification environment. |
| `development_blocked` | UNKNOWN_FAILURE | **AMBIGUOUS — multiple meanings.** At least four senses coexist: (a) stage-local Development attempt exhaustion; (b) Development-side repair-planning/protocol failure; (c) an external blocker; (d) the macro-state that opens human PLAN Revision. Phase B typed producer provenance distinguishes the senses per §3.6; records without provenance remain UNKNOWN_FAILURE + ambiguous and legacy records stay loadable. |
| `requirement_revision_required` | — (authorization request) | Requirement-source drift is an authority/consistency event, not an execution failure. It is a hard stop requiring explicit human authorization and has no timeout. |
| `human_decision_required` | — (reserved) | Defined in the legacy reason taxonomy with no production writer. It must not be activated as a `human_required` hard-stop shortcut for timeout-able decisions. |

### 3.4 Verification status

| Status / outcome | Class | Notes |
| --- | --- | --- |
| `passed` | — (not a failure) | |
| `failed` | VERIFICATION_FAILURE | Candidate evidence of PRODUCT_DEFECT. |
| `timeout` | UNKNOWN_FAILURE | **AMBIGUOUS** — see 3.2. |
| `setup_error` | UNKNOWN_FAILURE | **AMBIGUOUS** until typed facts distinguish verifier contract/launcher from external environment. |
| `rejected` | VERIFICATION_INFRASTRUCTURE | Command-policy refusal by the verification layer. |
| Preflight failures (`command_policy`, `verifier_contract`, `setup_precondition`) | VERIFICATION_INFRASTRUCTURE | Describes the verifier, never the product; no execution occurs. |
| Verification result JSON/schema errors | VERIFICATION_INFRASTRUCTURE | Persisted artifact invalid. |

### 3.5 Audit exceptions and verdicts

| Signal | Class | Notes |
| --- | --- | --- |
| Automated verdict `confirmed_gap` | PRODUCT_DEFECT | Evidence-backed gap. |
| Automated verdict `insufficient_evidence` | UNKNOWN_FAILURE | **AMBIGUOUS** without diagnostic context: product evidence gap vs. audit/evidence capability shortfall. It is a failure, not an ordinary human choice. |
| Human verdict `rejected` | PRODUCT_DEFECT | Confirmed by human authority. |
| Automated verdicts `verified` / `not_required` | — (not failures) | |
| Phase A/B/final-verdict protocol errors, audit result schema/validation errors | AUDIT_PROTOCOL_FAILURE | |
| Protocol/interaction budget exhaustion | AUDIT_PROTOCOL_FAILURE | Explicitly must not be misreported as a Requirement failure. |
| Evidence result `execution_error` | ENVIRONMENT_FAILURE or VERIFICATION_FAILURE | Follows the underlying execution signal. |

### 3.6 Phase B normalized durable provenance

`AutonomousState` now accepts two optional, immutable observation records while
retaining schema version 1 and defaulting both to `None` for legacy JSON:

| Record | Trusted writers | Preserved meaning |
| --- | --- | --- |
| `FailureSignalProvenance` | stage-attempt Controller; repair-planning boundary; model subprocess; autonomous invocation exception boundary; stage outcome resolver | Identifies `development_blocked` or `process_error` producer domain and cause without replacing the legacy scalar. Stage accounting is an all-or-none snapshot and may faithfully retain historical over-budget evidence. |
| `UnhandledStopProvenance` | concrete Controller `stop_unhandled` graph node | Retains status, stage result, failure kind, handoff/PLAN/retry facts, and stage-window inputs before returning the unchanged break directive. |

The invocation control plane also persists `last_call_failure_kind` and
`last_call_subtype` separately from `last_call_terminal_reason`. This preserves,
for example, a computed `context_limit` even when the provider terminal reason is
`api_error`; it does not alter transient-retry classification or counts.

These fields are descriptive only: they grant no routing, retry, or budget
authority. The observation-only failure classifier consumes provenance to
narrow the two ambiguous scalars (`development_blocked`, `process_error`)
exactly per the frozen table below; the legacy router, recovery eligibility,
Development commencement, Operator Intervention epochs, Audit windows, and
budget accounting do not consume them. Missing provenance therefore remains
`UNKNOWN_FAILURE + ambiguous`; the classifier never infers facts from
error/detail text or retroactively rewrites history.

Provenance refinement contract (classifier-only, authority-free):

| `producer_domain:cause` | Signal | Refinement |
| --- | --- | --- |
| `verification_failure_diagnosis:diagnosis_history_invalid` | `development_blocked` | → CONTROL_PLANE_FAILURE (corrupted durable diagnosis history) |
| `repair_planning:repair_planning_protocol_invalid` | `development_blocked` | → CONTROL_PLANE_FAILURE (invalid structured output at a contract seam) |
| `stage_outcome_resolver:outcome_resolution_exception` | `process_error` | → CONTROL_PLANE_FAILURE (Controller cannot resolve a produced outcome) |
| `model_subprocess:runner_reported_process_error` | `process_error` | → ENVIRONMENT_FAILURE (external execution-environment process failure) |
| `stage_attempt_budget:stage_attempt_exhausted` | `development_blocked` | no refinement — attempt exhaustion routes to Human Resolution per §4, never PRODUCT_DEFECT |
| `verification_failure_diagnosis:diagnosis_exhausted` | `development_blocked` | no refinement — unresolved attribution remains UNKNOWN |
| `autonomous_invocation:invocation_exception` | `process_error` | no refinement — unresolved attribution remains UNKNOWN |

A record whose signal kind does not match the ambiguous scalar it accompanies
is ignored fail-closed. Non-refining records are still surfaced as grounding
signals so the classification carries the facts that grounded it.

The Phase B retry-set audit found only the existing CLI verification identity
alias safe to share. Continuous-loop auto-development is intentionally a strict
subset of same-stage retry records, while terminated Development attempts,
classic task retry, transient API retry, and finalizer eligibility are separate
authorities and remain separate sets. Classic `TaskState` review/git/recovery
`process_error` producers and untyped verification timeouts remain explicit
future migration seams.

## 4. Recovery Policy Matrix

Recovery Routes (closed set):

- **Retry Current Execution（重试当前执行）** — re-run the same execution
  unit under existing budgets: same-stage retry, transient API retry,
  bounded finalizer recovery, interrupted-session resume.
- **Verification Repair（验证修复）** — repair the verification
  definitions or their persisted artifacts; re-run preflight.
- **Development Repair（开发修复）** — route a repair request through a
  repair PLAN into ordinary Development, then re-audit.
- **Audit Recovery（审计恢复）** — bounded auditor protocol correction
  within a cycle; or, after explicit human authorization, a fresh Audit
  Cycle over a fresh Project Snapshot.
- **Plan Revision（计划修订）** — the human plan-revision workflow
  (approve / reject / revise the PLAN).
- **Human Resolution（人工裁决）** — HUMAN_REQUIRED terminal handling;
  resolution requires explicit human action on the reason.

The table is the frozen **target** default. At baseline, routing remains
distributed and string-keyed; there is no dedicated verification-recovery or
diagnosis budget, and CONTROL/UNKNOWN conditions reach several legacy stops.
Those differences are migrated only by the gated implementation plan.

| Failure Class | Target Default Recovery Route | Default Handling | Escalation Conditions |
| --- | --- | --- | --- |
| PRODUCT_DEFECT | Development Repair | AUTO | Existing Development/repair authority exhausted or semantic change required → Human Resolution/Authorization. Human rejection first enters bounded Development Repair under the existing authority. |
| VERIFICATION_INFRASTRUCTURE | Verification Repair | AUTO when a trusted, agent-owned repair/retry is valid; otherwise the automatic path immediately exhausts | Dedicated bound/no-progress condition exhausted, external ownership/precondition, or no trusted verifier execution possible → Human Resolution. |
| VERIFICATION_FAILURE | Retry Current Execution (bounded same-stage re-verification) | AUTO | Decisive failure confirmed → reclassify PRODUCT_DEFECT → Development Repair. Repeated non-decisive outcomes → reclassify to ENVIRONMENT_FAILURE or VERIFICATION_INFRASTRUCTURE once attributed. Same-stage attempt budget exhausted → `development_blocked` → Human Resolution. |
| ENVIRONMENT_FAILURE | Retry Current Execution | AUTO for typed transient conditions; durable conditions have zero automatic capacity | Transient-retry/recovery bound, no-progress, or durable unavailability → Human Resolution. |
| AUDIT_PROTOCOL_FAILURE | Audit Recovery | AUTO within the existing per-surface correction/repair bounds | Applicable bound exhausted → `audit_protocol_failed` → Human Resolution; a fresh cycle requires existing explicit authority and is never a silent restart. |
| CONTROL_PLANE_FAILURE | Human Resolution | HUMAN | Immediate fail-closed stop with the affected authoritative artifacts. |
| UNKNOWN_FAILURE | Human Resolution | HUMAN | Immediate — this class *is* the escalation terminal. With human diagnosis the event may be reclassified and follow the corresponding route. |

## 5. Human Authority Boundary

Human intervention authorizes a new bounded autonomy epoch. It does not
erase history.

**Human CAN:**

- **Provide diagnosis** — classify or reclassify an ambiguous failure,
  supply context the runtime cannot derive.
- **Provide constraints** — state boundaries within which autonomous
  recovery must operate (what may be retried, what must not be touched).
- **Authorize recovery** — open a fresh audit cycle, approve a plan
  revision, resume after HUMAN_REQUIRED.
- **Approve/reject product outcomes** — verify or reject requirements,
  accept or refuse the deliverable.

**Human CANNOT:**

- **Modify evidence** — recorded evidence stands as captured.
- **Rewrite audit result** — a recorded verdict is immutable; disagreement
  is expressed through a new recorded judgment.
- **Rewrite history** — persisted failure, recovery, and budget history
  is append-only.
- **Silently increase budgets** — budget changes are visible
  authorizations that open new epochs, never background adjustments.
- **Bypass verification** — no path to completion exists that skips the
  verified gate; human product decisions are themselves recorded as
  verdicts within the audit system.

The CANNOT list bounds *how* humans act. It does not reduce *what*
humans may decide: within these constraints, human product decisions are
final.

## 6. Budget Rules

1. **Immutable history.** Failure, recovery, repair, and protocol usage
   are recorded append-only and monotonically. Totals never decrease;
   historical events are never edited or deleted. Classification or
   reclassification adds a new judgment; it never alters the prior
   record.
2. **Logical-stage Development attempts are a hard lifetime budget.**
   Resume, recovery, finalizer retry, fresh Audit, and Operator
   Intervention cannot replenish an incarnation's attempts. More
   Development requires a human-approved PLAN Revision that creates a
   replacement stage with a new local budget while preserving the old
   stage and its counters.
3. **Operator Intervention epochs are narrow.** An intervention may renew
   only the existing recovery/finalizer, Audit protocol correction, and
   Audit repair windows. Usage is a delta from immutable baselines; totals
   are not reset. It cannot renew Development attempts.
4. **Global accounting is cumulative.** Model calls, tokens, cost, and
   runtime never reset across resume, recovery, PLAN Revision, fresh
   Audit Cycle, or intervention.
5. **No silent reset.** No model action, retry, resume, new Audit Cycle,
   or re-planning operation may reset, hide, or re-baseline a budget.
   A new epoch changes only an explicitly authorized epoch-local capacity
   and preserves all prior history.
6. **Failure class does not grant budget.** Classification determines
   routing, not resources. Every route in Section 4 draws on existing
   budgets; a class label never introduces new attempts by itself.

## 7. Future Extension Rules

Any new failure state — new signal value, new escalation reason, or new
exception category — **must** define all five of the following before it
is introduced:

1. **Failure Class** — which registry class it belongs to (or a properly
   motivated registry extension, which itself requires updating this
   document first);
2. **Recovery Route** — which of the six routes in Section 4 applies by
   default;
3. **Auto/Human policy** — AUTO, HUMAN, or CONDITIONAL, with the
   condition stated;
4. **Escalation condition** — the concrete budget or state condition
   under which it escalates to Human Resolution;
5. **Budget impact** — which existing budget it consumes, and
   confirmation that it creates no path around Section 6.

A failure state that cannot satisfy all five is not ready to be
introduced. Overloaded states (Section 3's AMBIGUOUS rows) must be
*separated* rather than extended — `development_blocked` is the primary
example.

## 8. Non Goals

This document confers no runtime authority by itself. In particular it does
not:

- make a classifier or EventLedger authoritative;
- replace the deterministic router before an equivalence-gated migration;
- grant retries, repair rounds, attempts, epochs, or timeouts;
- change Human Verification, PLAN Revision, Operator Intervention, Audit, or
  Requirement authority.

New failure states and recovery designs must conform to Sections 2, 4–7, and
9. Each runtime change remains governed by the implementation plan's focused
and full validation gate.

## 9. Human Decision Boundary（人工决策边界）

**Failure Recovery and Human Decision are different concepts.** They
answer different questions and must not be conflated in signals,
escalation reasons, or routing:

- **Failure（失败）** — *the system cannot complete the current
  objective.*
- **Decision Request（决策请求）** — *the system can continue, but a
  choice requires human input.*

### 9.1 Separation Principle（分离原则）

- **Failure Classification handles failures.** Sections 2–4 classify
  events in which the system cannot complete the current objective and
  route them to recovery.
- **The Human Decision Boundary handles unresolved decisions during
  normal execution.** Execution is healthy; a legitimate choice is
  open. The question is "which way forward?", not "what went wrong?" —
  so the event sits outside the failure taxonomy.
- **Human Decision is NOT a Failure Class.** A decision request is not
  an eighth registry class, is never recorded as a failure event, and
  draws on no recovery route. This also resolves the reserved
  `human_decision_required` reason (Section 3.3): it is a decision
  boundary state, not a failure terminal.

### 9.2 Human Decision Required（人工决策请求）

**Definition:** Used when multiple valid approaches exist while the
objective is untouched:

- requirements unchanged;
- acceptance criteria unchanged;
- user goals unchanged.

**Examples:**

- implementation strategy selection;
- engineering trade-offs;
- resource allocation choices.

This request type may use **Decision Timeout（决策超时）** — see 9.4.

### 9.3 Human Authorization Required（人工授权请求）

**Definition:** Used when continuing requires **changing** any of:

- requirements;
- objectives;
- acceptance criteria;
- safety constraints;
- product scope.

**Examples:**

- adding features;
- lowering acceptance criteria;
- changing product direction;
- changing user-defined goals.

**Handling:** Must pause until explicit human authorization. **No
automatic continuation.**

### 9.4 Timeout Policy（超时策略）

| Request Type | Timeout Allowed |
| --- | --- |
| Failure Escalation / Human Resolution | No |
| Human Decision Required | Yes, with a pre-recorded conservative fallback |
| Human Authorization Required | No |
| Human Verification | No |
| PLAN Revision | No |

**CURRENT:** the only implemented timeout-able surface, legacy
`stage_decision`, defaults to 15 minutes. It is not yet mechanically proven
that every producer is objective-preserving.

**TARGET:** after the Phase F authority audit and separation, a true Human
Decision may use a configurable default of approximately 30 minutes. The exact
fallback must be persisted before waiting and stay within frozen Requirements,
Acceptance Criteria, goals, scope, and safety. Silence never resolves a failure,
accepts authorization, verifies a product, or revises a PLAN.

### 9.5 Relationship With Human Authority

The Human Decision Boundary adds no new authority. It partitions how
requests reach the human authority defined in Section 5. Human
authority includes:

- **diagnosis** — *Provide diagnosis* (Section 5): classify ambiguous
  failures, supply context the runtime cannot derive;
- **constraints** — *Provide constraints* (Section 5): state the
  boundaries within which autonomous recovery must operate;
- **recovery authorization** — *Authorize recovery* (Section 5): open a
  fresh audit cycle, approve a plan revision, resume after
  HUMAN_REQUIRED;
- **product outcome approval** — *Approve/reject product outcomes*
  (Section 5): verify or reject requirements, accept or refuse the
  deliverable.

Human Decision Required (9.2) and Human Authorization Required (9.3)
are request types **addressed to** this authority — they do not extend
it.
