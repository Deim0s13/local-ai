#!/usr/bin/env bash
# Read-only test of Gmail + Calendar API access. See google/gtest.py for where secrets live.
#   scripts/google-test.sh            sign in (first time) and print a short summary
#   scripts/google-test.sh --forget   delete the saved token
REPO="$(cd "$(dirname "$0")/.." && pwd)"
PY="${LOCAL_AI_HOME:-$HOME/.local-ai}/venv/bin/python"
"$PY" -c "import google_auth_oauthlib" 2>/dev/null || uv pip install --python "$PY" -q google-auth-oauthlib
exec "$PY" "$REPO/google/gtest.py" "$@"
