"""The "Move to Trash" button for newsletter emails (TLDR, Finextra) in the morning brief.

A tiny web server on 127.0.0.1 that serves your brief page and moves the newsletter emails
that brief summarised to Trash in Apple Mail, only when you click. Undo moves them back.

Safety:
  - listens on 127.0.0.1 only, and answers only requests addressed to 127.0.0.1 or localhost
    (so a web page can't reach it through a trick DNS name)
  - every action needs that day's random key, which only exists in your brief page and in
    ~/.local-ai/briefs/clear/<date>.json, and must come from the brief page itself
  - it only touches the exact emails that brief summarised (by Message-ID), skips flagged ones,
    and moves them to Trash (restorable), never deletes them for good

  python clear_server.py          run the server (launchd keeps it running)
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import secrets
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
HOME = Path(os.environ.get("LOCAL_AI_HOME", Path.home() / ".local-ai")).expanduser()
BRIEFS = HOME / "briefs"
STATE = BRIEFS / "clear"
PORT = 8765
LOCK = threading.Lock()


def port() -> int:
    from mail_local import _settings

    try:
        return int(_settings().get("BRIEF_CLEAR_PORT", PORT))
    except ValueError:
        return PORT


def live_url() -> str:
    return f"http://127.0.0.1:{port()}/"


# ---------------------------------------------------------------- state (used by brief.py)
def save(day: dt.date, groups: dict[str, list[list[str]]]) -> dict:
    """Remember which emails each group's digest covered. Returns what the page needs."""
    STATE.mkdir(parents=True, exist_ok=True)
    data = {"key": secrets.token_urlsafe(24),
            "groups": {name: {"items": items, "state": "ready", "moved": 0}
                       for name, items in groups.items() if items}}
    f = STATE / f"{day}.json"
    f.write_text(json.dumps(data))
    f.chmod(0o600)
    return page_info(day)


def page_info(day: dt.date) -> dict:
    try:
        data = json.loads((STATE / f"{day}.json").read_text())
    except (OSError, ValueError):
        return {}
    return {"date": str(day), "key": data["key"], "port": port(),
            "groups": {n: len(g["items"]) for n, g in data["groups"].items()}}


def tidy(keep_days: int = 30) -> None:
    cutoff = dt.date.today() - dt.timedelta(days=keep_days)
    for f in STATE.glob("20*.json"):
        try:
            if dt.date.fromisoformat(f.stem) < cutoff:
                f.unlink()
        except ValueError:
            pass


# ---------------------------------------------------------------- actions
def act(action: str, date: str, group: str, key: str) -> tuple[int, dict]:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date or ""):
        return 400, {"error": "bad date"}
    f = STATE / f"{date}.json"
    try:
        data = json.loads(f.read_text())
    except (OSError, ValueError):
        return 404, {"error": "no record for that day"}
    if not secrets.compare_digest(str(key or ""), data.get("key", "")):
        return 403, {"error": "wrong key"}
    g = data["groups"].get(group)
    if g is None:
        return 404, {"error": "unknown group"}
    if action == "status":
        return 200, {"state": g["state"], "count": len(g["items"]), "moved": g["moved"]}
    from mail_local import trash, untrash

    with LOCK:
        if action == "clear":
            moved, why = trash(g["items"])
            if moved:
                g["state"], g["moved"] = "cleared", moved
        elif action == "undo":
            moved, why = untrash(g["items"])
            if moved:
                g["state"], g["moved"] = "ready", 0
        else:
            return 404, {"error": "unknown action"}
        f.write_text(json.dumps(data))
    if why and not moved:
        return 502, {"error": why}
    return 200, {"state": g["state"], "count": len(g["items"]), "moved": moved, "note": why}


# ---------------------------------------------------------------- server
class Handler(BaseHTTPRequestHandler):
    server_version = "local-ai-brief"

    def _host_ok(self) -> bool:
        p = self.server.server_address[1]
        return self.headers.get("Host", "") in (f"127.0.0.1:{p}", f"localhost:{p}")

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj: dict) -> None:
        self._send(code, json.dumps(obj).encode(), "application/json")

    def do_GET(self) -> None:
        if not self._host_ok():
            return self._send(403, b"", "text/plain")
        path = self.path.split("?")[0]
        if path in ("/", "/latest.html"):
            f = BRIEFS / "latest.html"
        elif re.fullmatch(r"/pages/\d{4}-\d{2}-\d{2}\.html", path):
            f = BRIEFS / path.lstrip("/")
        elif path == "/ping":
            return self._json(200, {"ok": True})
        else:
            return self._send(404, b"Not found", "text/plain")
        if not f.exists():
            return self._send(404, b"No brief yet", "text/plain")
        self._send(200, f.read_bytes(), "text/html; charset=utf-8")

    def do_POST(self) -> None:
        p = self.server.server_address[1]
        origin_ok = self.headers.get("Origin", "") in (f"http://127.0.0.1:{p}", f"http://localhost:{p}")
        if not (self._host_ok() and origin_ok):
            return self._json(403, {"error": "not from the brief page"})
        m = re.fullmatch(r"/api/(status|clear|undo)", self.path)
        if not m:
            return self._json(404, {"error": "not found"})
        try:
            n = min(int(self.headers.get("Content-Length", 0)), 4096)
            body = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return self._json(400, {"error": "bad request"})
        code, out = act(m.group(1), body.get("date", ""), body.get("group", ""), body.get("key", ""))
        self._json(code, out)

    def log_message(self, fmt: str, *args) -> None:
        if self.command == "POST":
            sys.stderr.write(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} {self.path} {args[1] if len(args) > 1 else ''}\n")


def main() -> int:
    srv = ThreadingHTTPServer(("127.0.0.1", port()), Handler)
    print(f"Brief page and Move to Trash button on {live_url()}", flush=True)
    srv.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
