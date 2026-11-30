#!/usr/bin/env bash
# Build the tiny Calendar reader (Swift, EventKit) into ~/.local-ai/bin/local-ai-calendar.
# The Info.plist is embedded so macOS can ask for Calendar access properly.
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
OUT="${LOCAL_AI_HOME:-$HOME/.local-ai}/bin"
mkdir -p "$OUT"
command -v swiftc >/dev/null || { echo "swiftc missing: run  xcode-select --install"; exit 1; }
swiftc -O "$REPO/helpers/calendar/main.swift" -o "$OUT/local-ai-calendar" \
  -Xlinker -sectcreate -Xlinker __TEXT -Xlinker __info_plist -Xlinker "$REPO/helpers/calendar/Info.plist"
codesign --force --sign - --identifier com.local-ai.calendar "$OUT/local-ai-calendar"
echo "Built $OUT/local-ai-calendar"
