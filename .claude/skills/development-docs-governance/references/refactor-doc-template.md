# Refactor Documentation Template

When the task involves a refactor, produce documentation covering:

```markdown
## Refactor: <title>

### Old Structure
<describe the code/layout before the refactor, with file paths>

### New Structure
<describe the code/layout after the refactor, with file paths>

### Compatibility
- Breaking changes: <list>
- Backward-compatible paths: <list>
- Deprecation timeline: <if applicable>

### Migration Steps
1. <step 1>
2. <step 2>

### Risks
- <risk 1>: <likelihood> — <mitigation>

### Rollback
<exact steps to revert to the old structure>

### Verification
<how to confirm the refactor succeeded — test commands, smoke tests>
```
