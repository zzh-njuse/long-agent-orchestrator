#!/usr/bin/env bash

effort=""

while [[ $# -gt 0 ]]; do
    case "$1" in
        --effort)
            effort="${2:-}"
            shift 2
            ;;
        *)
            shift
            ;;
    esac
done

if [[ "$effort" != "max" ]]; then
    echo '{"is_error":true,"terminal_reason":"api_error","errors":["Expected effort max"]}'
    exit 1
fi

cat <<'JSON'
{
  "is_error": false,
  "terminal_reason": "completed",
  "subtype": "success",
  "session_id": "effort-session",
  "num_turns": 1,
  "structured_output": {
    "status": "ok",
    "effort": "max"
  }
}
JSON
