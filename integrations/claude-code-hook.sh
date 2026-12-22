#!/usr/bin/env bash
# Drop-in Claude Code / AI Coding Agent hook for Vision Master E290.
# Reads Claude Code hook JSON from stdin and pushes a 1-second desktop E-Ink alert.
#
# Example ~/.claude/settings.json:
# {
#   "hooks": {
#     "Stop": [{ "hooks": [{ "type": "command", "command": "/path/to/integrations/claude-code-hook.sh" }] }],
#     "Notification": [{ "hooks": [{ "type": "command", "command": "/path/to/integrations/claude-code-hook.sh" }] }]
#   }
# }

set -euo pipefail
E290_SERVER="${E290_SERVER_URL:-http://127.0.0.1:8790}"
PAYLOAD="$(cat)"

if [ -z "${PAYLOAD}" ]; then
  PAYLOAD='{"title":"CLAUDE CODE","status":"DONE","body":"Task completed!"}'
fi

curl -fsS -m 3 -X POST "${E290_SERVER}/api/hook" \
  -H "Content-Type: application/json" \
  -d "${PAYLOAD}" >/dev/null 2>&1 || true
