# Recovery Policy Matrix

Version: 1.0
Status: normative target; migration must preserve current authority until each
route is explicitly validated and activated

This matrix maps trusted Failure Classification plus Controller-owned context
to the six allowed Recovery Routes. A class never grants an attempt. Budgets,
durable state, route preconditions, and validators remain authoritative.

## Route registry

1. Retry Current Execution
2. Verification Repair
3. Development Repair
4. Audit Recovery
5. PLAN Revision
6. Human Resolution

No model-authored string is a route. A model may produce structured diagnosis
or a proposal; the Controller validates it and chooses only an allowed route.

## Phase C activation boundary

The typed Controller projection is now authoritative for the legacy
`next_action` precedence, with an independently tested compatibility adapter.
Semantic route activation remains deliberately narrower than action routing:

- `verification_failed`, `finalizer_stage_acceptance_incomplete`, legacy
  `finalizer_development_required`, `max_turns`, and `api_retry_exhausted`
  project to Retry Current Execution while preserving their prior action;
- marker-only re-entry, `no_marker`, invalid structured-finalizer output, and
  unhandled states preserve the prior action as legacy compatibility and expose
  no semantic route;
- the other five route names remain the frozen registry and target vocabulary,
  not newly activated automatic behavior.

A projected route records Controller ownership only. It does not establish
budget capacity, bypass a validator, count events, or accept a model/operator
Recovery Anchor. Existing attempt, recovery, Audit, epoch, and global-resource
guards remain authoritative for execution eligibility.

## Class policy

| Failure Class | Chinese meaning | Current Signals | Current Runtime Behavior | Target Runtime Behavior | Default Recovery Route | Default Handling | Automatic Budget | Escalation Condition | Human Action | Budget Impact |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `PRODUCT_DEFECT` | 产品缺陷 | finalizer acceptance/development-required; confirmed Audit gap; human rejection | String-keyed same-stage retry and bounded repair; human rejection already re-enters bounded Development Repair | Trusted product failure enters Controller-governed Development Repair | Development Repair | AUTO | Existing logical-stage Development attempts and repair-round/epoch authority | stage/repair authority exhausted, unsafe repair, or requested semantic change | diagnose constraints; explicitly authorize any PLAN/Requirement change | Consumes existing Development/repair capacity only; never creates attempts |
| `VERIFICATION_INFRASTRUCTURE` | 验证基础设施问题 | preflight category; rejected command; typed setup/launcher fault | Preflight blocks execution and persists failure; untyped legacy timeout/setup/rejected routing is unchanged; no dedicated verification-only budget exists yet | Only a mechanically typed transient launcher fault retries the existing verifier; matching preflight failure outranks a stale result, model-assisted repair is out of scope, and every untyped case remains fail-closed | Verification Repair | AUTO only for the typed transient launcher case | Dedicated cumulative maximum of two attempts, reserved before each run; never borrowed from Development or renewed by an Operator Intervention epoch | preflight failure, untrusted or durable cause, identical no-progress result, or two-attempt exhaustion | restore the missing prerequisite or resolve the verifier definition; authorize semantic change separately | Must not consume, refund, or grant a Development attempt |
| `VERIFICATION_FAILURE` | 验证失败 | executed failed/timeout result without decisive attribution | Executed `failed` results persist a bounded diagnosis bound to the exact PLAN/result identity; timeout remains conservatively ambiguous | Controller maps validated PRODUCT_DEFECT to Development Repair, VERIFICATION_INFRASTRUCTURE to Verification Repair, and second unresolved diagnosis to Failure Escalation | Retry Current Execution while diagnosis remains within bound | AUTO only within the fixed diagnosis bound | Two persisted diagnosis occurrences per task/PLAN revision/stage; never inferred from events and never stores raw output | attribution remains unresolved after two occurrences, malformed history, or no validated verifier-repair path | provide diagnostic facts or repair the underlying failure; this is not an ordinary decision | Diagnosis creates no Development authority; the selected route must use its existing budget |
| `ENVIRONMENT_FAILURE` | 环境失败 | typed transient API/network/service/runtime unavailability | Harness transient retry and bounded recovery exist; durable unavailability escalates | Trusted transient causes retry under Controller policy; durable causes fail closed | Retry Current Execution | AUTO | Existing transient retry and recovery/finalizer epoch windows | durable cause, blocked account/credential, no progress, or retry/recovery exhaustion | restore prerequisite or explicitly resume within existing authority | Consumes only retry/recovery capacity; global usage remains cumulative |
| `AUDIT_PROTOCOL_FAILURE` | 审计协议失败 | Audit schema, evidence binding, correction, or protocol-budget failure | Per-surface correction budgets operate inside a cycle, then hard-stop escalation | Typed policy preserves bounded correction and explicit fresh-cycle authority | Audit Recovery | AUTO | Existing Phase A, Phase B, and Audit Result protocol-correction windows only; product Audit Repair rounds are a separate authority | applicable protocol-correction bound exhausted or trustworthy result impossible | resolve hard stop; explicitly authorize a fresh Audit Cycle where existing protocol permits | Consumes only the matching protocol window; never Requirement, Development, or Audit Repair budget |
| `CONTROL_PLANE_FAILURE` | 控制平面失败 | clear PLAN/state/accounting/lifecycle invariant violation | Distributed fail-closed structural guards and string-keyed stops | Immediate Controller fail-closed Human Resolution with immutable facts | Human Resolution | HUMAN | None | immediate | diagnose and choose an already-legal recovery; PLAN Revision is a separate explicit protocol | No automatic budget; intervention cannot replenish Development/global budgets |
| `UNKNOWN_FAILURE` | 未知失败 | ambiguous legacy `development_blocked`, `process_error`, timeout, insufficient evidence | May surface as deferral, generic stop, or human hard stop without one semantic record | Record unknown + ambiguity and stop for human resolution until typed facts permit reclassification | Human Resolution | HUMAN | None | immediate | provide typed diagnosis/constraints; silence does nothing | No automatic budget and no retry authority |

## Precedence and ambiguity

- A verified mechanical preflight failure is
  `VERIFICATION_INFRASTRUCTURE`, never a product defect.
- A completed verification with a non-passing result is initially
  `VERIFICATION_FAILURE` unless typed evidence establishes a more specific
  class.
- An Audit schema/evidence-binding/correction failure is
  `AUDIT_PROTOCOL_FAILURE`; an audit verdict about the product is not.
- A clear persisted-state or lifecycle invariant violation is
  `CONTROL_PLANE_FAILURE`.
- Legacy `development_blocked`, `process_error`, verification timeout without
  provenance, and `insufficient_evidence` without diagnostic context are
  `UNKNOWN_FAILURE` with ambiguity recorded. Phase B provenance may support a
  later, more specific classification; free text may not.
- A normal completion, wait, pause, or human choice is not a failure.

## Budget invariants

- Classification and EventLedger history never create or replenish budgets.
- A logical-stage incarnation's Development-attempt limit is a hard lifetime
  boundary. Only a human-approved PLAN Revision may create a replacement stage
  with a new local budget; the original counters remain immutable.
- Verification recovery has a dedicated cumulative maximum of two attempts,
  reserved before execution. It must neither consume, refund, nor grant a
  Development attempt and is not renewed by Operator Intervention.
- Operator Intervention may renew only recovery/finalizer, Audit protocol, and
  Audit repair epoch windows. Operator/model text cannot select or override the
  Controller-derived Recovery Anchor.
- Model calls, tokens, cost, and runtime remain cumulative across every resume,
  recovery, revision, fresh Audit Cycle, and intervention.
- Retry exhaustion is evidence for escalation, not permission for a different
  unbudgeted retry family.

## Human boundary

Human Resolution for a failure is a hard stop without timeout. PLAN Revision,
Human Authorization Required, and Human Verification also have no timeout.
Only a true objective-preserving Human Decision may carry a pre-recorded,
conservative fallback. See `docs/human-autonomy-boundary.md`.
