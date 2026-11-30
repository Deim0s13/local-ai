#!/usr/bin/env bash
# Morning brief. Files go to ~/.local-ai/briefs/ (outside the repo).
#   scripts/brief.sh run          build today's brief now (skips if it exists)
#   scripts/brief.sh run --force  rebuild today's brief
#   scripts/brief.sh open         open ~/.local-ai/briefs/latest.html (pin it in your browser)
#   scripts/brief.sh calendar     test: print today's calendar (asks for Calendar access once)
#   scripts/brief.sh mail         test: list unread/flagged mail from Apple Mail (asks once)
#   scripts/brief.sh last         print the latest brief
REPO="$(cd "$(dirname "$0")/.." && pwd)"
HOME_DIR="${LOCAL_AI_HOME:-$HOME/.local-ai}"
case "${1:-}" in
  open) f="$HOME_DIR/briefs/latest.html"
        [[ -f "$f" ]] && open "$f" || echo "No brief yet"; exit 0 ;;
  mail) exec "$HOME_DIR/venv/bin/python" "$REPO/brief/mail_local.py" ;;
  calendar) exec "$HOME_DIR/venv/bin/python" "$REPO/brief/calendar_local.py" ;;
  last) f="$(ls -1 "$HOME_DIR"/briefs/notes/20*.md 2>/dev/null | tail -1)"
        [[ -n "$f" ]] && cat "$f" || echo "No brief yet"; exit 0 ;;
esac
mkdir -p "$HOME_DIR/logs"
"$HOME_DIR/venv/bin/python" "$REPO/brief/brief.py" "$@" 2>&1 | tee -a "$HOME_DIR/logs/brief.log"
# run by hand: open the page straight away
f="$HOME_DIR/briefs/latest.html"
[[ "${1:-}" == "run" && -f "$f" ]] && { echo "Opening $f"; open "$f"; }
