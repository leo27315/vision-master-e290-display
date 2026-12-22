#!/usr/bin/env bash
# Push any quick shell / Cursor / CI / AI Agent notification to your E290 in <1 second.
# Usage:
#   ./integrations/ai-notify.sh "Build passed!" "CURSOR" "DONE"
#   npm test && ./integrations/ai-notify.sh "All tests green!" || ./integrations/ai-notify.sh "Tests failed!" "CI" "ALERT"

set -euo pipefail
E290_SERVER="${E290_SERVER_URL:-http://127.0.0.1:8790}"
BODY="${1:-Task completed!}"
TITLE="${2:-AI AGENT}"
STATUS="${3:-DONE}"

python3 - "$E290_SERVER" "$TITLE" "$STATUS" "$BODY" <<'PY'
import json, sys, urllib.request
url, title, status, body = sys.argv[1:5]
data = json.dumps({"title": title, "status": status, "body": body}, ensure_ascii=False).encode("utf-8")
req = urllib.request.Request(f"{url}/api/hook", data=data, method="POST", headers={"Content-Type": "application/json"})
with urllib.request.urlopen(req, timeout=4) as r:
    print(r.read().decode("utf-8"))
PY
