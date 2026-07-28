# Assessment Checklist

Work through each item. For every conclusion, label it
**fact**, **inference**, or **unknown**.

## 1. Original Requirements Coverage

- List each original requirement or goal from the plan.
- For each: covered / partially covered / not covered / superseded.
- Cite evidence (commit, test, file) that proves coverage.

## 2. Completed Results & Evidence

- For each "done" step, verify it produced the claimed artifact.
- Check: does the code compile? Do tests for that step pass?
- Flag any step marked "done" lacking verification evidence.

## 3. Unverified Assumptions

- List assumptions the original plan relied on.
- For each: still holds / questionable / invalidated.
- Example: "Assumed the API returns JSON" → check actual response format.

## 4. New Findings, Technical Debt, and Risks

- New dependencies discovered during implementation.
- Performance or scalability issues found.
- TODOs/FIXMEs introduced.
- Security concerns surfaced.
- Any finding not anticipated in the plan.

## 5. Architecture Alignment

- Does current code structure still support remaining planned steps?
- Have completed steps created coupling that constrains future steps?
- Is there architectural drift (e.g., a utility module grew into a framework)?

## 6. Remaining Plan Validity

For each remaining step:
- **Still needed?** — or has a prior step made it redundant?
- **Still accurate?** — or does it need updated detail?
- **Correct order?** — or do dependencies now require reordering?
- **Dependencies intact?** — or has a prior step broken assumed preconditions?

## 7. Consistency Check

- Do docs match code? (README, docstrings vs. actual behavior)
- Do tests match code? (assertions vs. current implementation)
- Do config files match reality? (pyproject.toml vs. actual dependencies)

## 8. Budget & Failure Review

- Tokens/cost consumed vs. budget.
- Steps that required retry or recovery — why?
- Repeated failure patterns (same error on multiple steps).
- Approaching budget exhaustion before completion?
