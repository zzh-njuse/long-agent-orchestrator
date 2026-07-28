# Reader Test Procedure

Generate questions that a reader of each document would need answered.
Used to test whether the document actually serves its audience.

## Steps

1. For each document, infer the target audience.
2. Generate 3-5 questions that audience would ask.
3. Answer each question using only the document content.
4. If the document cannot answer a question, flag it as a gap.

## Output

Included in audit-mode JSON as `reader_test_questions`:

```json
{
  "doc_path": "...",
  "audience": "...",
  "question": "...",
  "answerable": true,
  "gap": "..."
}
```
