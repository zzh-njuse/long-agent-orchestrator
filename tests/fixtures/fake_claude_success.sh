#!/usr/bin/env bash
cat <<'JSON'
{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "fake-session",
  "num_turns": 1,
  "structured_output": {
    "status": "ok"
  }
}
JSON
