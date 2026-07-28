# ADR Template

Every Architecture Decision Record must contain these sections.

```markdown
# ADR-NN: <title>

## Status
<Proposed | Accepted | Deprecated | Superseded by ADR-XX>

## Context
<What is the issue motivating this decision or change?>

## Decision
<What is the change being proposed/made?>

## Alternatives Considered
- **Alternative A**: <description> — <why rejected>
- **Alternative B**: <description> — <why rejected>

## Trade-offs
- <benefit gained>: <cost incurred>

## Consequences
- <what becomes easier>
- <what becomes harder or impossible>
- <impact on existing code/users>

## Rollback / Migration Strategy
<How to revert or migrate if this decision is reversed>
```

## When to Require an ADR

- Adding or removing a major module or package
- Changing the state machine or phase pipeline
- Switching a dependency or persistence backend
- Altering the public CLI interface
- Changing the configuration schema in a breaking way
- Modifying the permission or security model
