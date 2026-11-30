#!/usr/bin/env bash
# Patrick's long-term memory (stored in ~/.local-ai/memory/, outside the repo).
#   scripts/memory.sh add Prefers UK spelling   save a fact
#   scripts/memory.sh list                      saved facts with ids
#   scripts/memory.sh forget 12                 delete fact #12
#   scripts/memory.sh search AIOps demo         test recall (facts + past chats)
#   scripts/memory.sh import [--dry-run]        pull in new Jan and OpenCode chats
#   scripts/memory.sh status                    counts and paths
#   scripts/memory.sh auto                      what the weekday job runs (skips Sat/Sun)
REPO="$(cd "$(dirname "$0")/.." && pwd)"
PY="${LOCAL_AI_HOME:-$HOME/.local-ai}/venv/bin/python"
if [[ "${1:-}" == "auto" ]]; then
  [[ "$(date +%u)" -ge 6 ]] && { echo "$(date '+%F %T') weekend, skipped"; exit 0; }
  echo "$(date '+%F %T') importing chats"
  "$PY" "$REPO/servers/memory_server.py" import
  "$PY" "$REPO/servers/memory_server.py" notes >/dev/null
  # copy today's remembered facts into Jan's instructions (recall works live in between)
  "$REPO/scripts/sync-jan-profile.sh" || true
  exit 0
fi
exec "$PY" "$REPO/servers/memory_server.py" "$@"
