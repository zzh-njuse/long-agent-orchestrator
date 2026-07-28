#!/usr/bin/env bash

resume_id=""

while [[ $# -gt 0 ]]; do
    case "$1" in
        --resume)
            resume_id="${2:-}"
            shift 2
            ;;
        *)
            shift
            ;;
    esac
done

if [[ -z "$resume_id" ]]; then
    cat <<'JSON'
{
  "is_error": true,
  "terminal_reason": "api_error",
  "subtype": "error_missing_resume",
  "errors": ["Missing --resume argument"]
}
JSON
    exit 1
fi

cat <<JSON
{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "$resume_id",
  "num_turns": 1,
  "structured_output": {
    "status": "ok",
    "resumed": true
  }
}
JSON
