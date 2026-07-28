---
name: midcourse-reassessment
description: >
  Structured mid-course reassessment for long-running tasks. Called explicitly
  by the orchestrator to evaluate plan validity, surface drift, and produce a
  next-step decision. Not auto-triggered.
---

# Mid-Course Reassessment

Compare reality (evidence bundle) against the original plan, surface problems,
and produce a decision. This skill is a decision-making checkpoint, not a
progress report.

## Input

The caller must supply an **evidence bundle** (structured JSON) containing:

| Field | Required | Description |
|-------|----------|-------------|
| `task` | yes | Task description and original goal |
| `plan` | yes | Current plan (steps, dependencies, milestones) |
| `completed_steps` | yes | Steps marked done, with claimed artifacts |
| `remaining_steps` | yes | Steps not yet started |
| `git_evidence` | no | Diff, recent commits, changed files |
| `test_evidence` | no | Pass/fail counts, new failures, flaky tests |
| `review_evidence` | no | Review reports from completed steps |
| `budget` | no | Tokens/cost consumed vs. limits |
| `failure_history` | no | Retries, recovery attempts, repeated errors |

If any required field is missing, return `decision: block` with a
`blocking_questions` entry requesting it.

## Assessment

Work through the checklist in `references/assessment-checklist.md`.
For every conclusion, label it:

- **fact** — directly supported by evidence in the bundle
- **inference** — reasonable deduction from facts
- **unknown** — cannot determine from available evidence

Do **not** run tests, access SQLite, read checkpoint files, or execute
project tooling. Work only from the evidence bundle provided.

## Decision

Exactly one of:

| Decision | Meaning |
|----------|---------|
| `continue` | Plan is valid; remaining steps are sound |
| `revise` | Plan needs adjustment; overall goal still achievable |
| `research` | Knowledge gap blocks progress; investigate before deciding |
| `block` | Cannot proceed without human input |

## Output

Return strict JSON matching this schema. No Markdown wrapping.

```json
{
  "decision": "continue | revise | research | block",
  "summary": "1-3 sentence executive summary",
  "evidence": [
    {"claim": "...", "label": "fact|inference|unknown", "source": "which bundle field"}
  ],
  "new_findings": [
    {"finding": "...", "impact": "...", "label": "fact|inference|unknown"}
  ],
  "invalidated_assumptions": [
    {"assumption": "...", "reason": "...", "label": "fact|inference"}
  ],
  "risks": [
    {"risk": "...", "likelihood": "low|medium|high", "impact": "low|medium|high", "label": "inference|unknown"}
  ],
  "steps_to_keep": [
    {"step": "N", "title": "...", "rationale": "..."}
  ],
  "steps_to_replace": [
    {"step": "N", "old_title": "...", "new_title": "...", "reason": "..."}
  ],
  "suggested_new_steps": [
    {"description": "...", "insert_after": "N", "rationale": "..."}
  ],
  "research_gaps": [
    {"gap": "...", "importance": "..."}
  ],
  "blocking_questions": [
    {"question": "...", "consequence": "..."}
  ],
  "missing_evidence": [
    {"field": "...", "why_needed": "..."}
  ]
}
```

## Rules

1. **No hiding problems.** If a step claims done but evidence is missing, say so.
2. **Every claim gets a label.** If unverifiable, use `unknown`.
3. **Evidence over self-report.** The execution log is one data point, not proof.
4. **This skill does not modify orchestrator state.** It produces a recommendation.
5. **Be concise.** One line per entry. No paragraphs of rationale.
6. **Empty arrays are fine.** Do not manufacture problems.
7. **Missing evidence → block or research.** Never guess to fill gaps.
8. **No "when in doubt reassess".** The orchestrator decides when to call this.
