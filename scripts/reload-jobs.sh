#!/usr/bin/env bash
# Reload the brew, morning-brief, brief-helper and SearXNG launchd jobs after they change (no full setup needed).
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
LOCAL_AI_HOME="${LOCAL_AI_HOME:-$HOME/.local-ai}"
PY="$LOCAL_AI_HOME/venv/bin/python"
for job in brew-daily morning-brief brief-clear searxng; do
  PLIST="$HOME/Library/LaunchAgents/com.local-ai.$job.plist"
  sed -e "s|__REPO__|$REPO|g" -e "s|__PY__|$PY|g" -e "s|__HOME__|$LOCAL_AI_HOME|g" "$REPO/launchd/com.local-ai.$job.plist" >"$PLIST"
  launchctl bootout "gui/$(id -u)" "$PLIST" 2>/dev/null || true
  launchctl bootstrap "gui/$(id -u)" "$PLIST"
done
echo "Reloaded: brew at 08:45, morning brief at 09:00 (weekdays), live brief page on http://127.0.0.1:8765/, SearXNG at login"
