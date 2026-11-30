#!/usr/bin/env bash
# Your local models, and switching them with undo. Picks live in ~/.local-ai/models.json.
#   scripts/models.sh show                  (also shows what OpenCode uses)
#   scripts/models.sh switch code <repo>    e.g. mlx-community/KAT-Coder-V2.5-Dev-OptiQ-4bit
#   scripts/models.sh switch chat <repo>
#   scripts/models.sh undo code|chat
REPO="$(cd "$(dirname "$0")/.." && pwd)"
HOME_DIR="${LOCAL_AI_HOME:-$HOME/.local-ai}"
exec "$HOME_DIR/venv/bin/python" "$REPO/scout/models.py" "$@"
