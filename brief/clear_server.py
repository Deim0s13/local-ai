"""The brief's buttons: "Move to Trash" for newsletter emails (TLDR, Finextra), and "Switch"
for a model the scout found better (with Undo).

A tiny web server on 127.0.0.1 that serves your brief page and moves the newsletter emails
that brief summarised to Trash in Apple Mail, only when you click. Undo moves them back.

Safety:
  - listens on 127.0.0.1 only, and answers only requests addressed to 127.0.0.1 or localhost
    (so a web page can't reach it through a trick DNS name)
  - every action needs that day's random key, which only exists in your brief page and in
    ~/.local-ai/briefs/clear/<date>.json, and must come from the brief page itself
  - it only touches the exact emails that brief summarised (by Message-ID), skips flagged ones,
    and moves them to Trash (restorable), never deletes them for good

  - Switch only changes your models after the new one has loaded and answered in oMLX,
    backs up your OpenCode config first, and Undo puts the previous model back

  python clear_server.py          run the server (launchd keeps it running)
  python clear_server.py pinned   exit 0 if the live page is open in a browser tab (seen in 4 days)
  python clear_server.py browser  bundle id of the default web browser (to bring it forward)

The live page checks /ping every minute and reloads itself when a new brief lands, so a
pinned tab stays current and the brief brings that browser forward instead of opening tabs.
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


# ---------------------------------------------------------------- the pinned tab
SEEN = HOME / "state" / "brief-page-seen"   # touched each time an open live page checks in
PINNED_DAYS = 4                              # covers a weekend with the Mac asleep


def page_pinned(days: float = PINNED_DAYS) -> bool:
    """True if a browser tab with the live page has checked in recently."""
    try:
        return (dt.datetime.now().timestamp() - SEEN.stat().st_mtime) < days * 86400
    except OSError:
        return False


def default_browser() -> str:
    """Bundle id of the default browser (macOS LaunchServices), or '' if unknown."""
    import plistlib

    f = Path.home() / "Library/Preferences/com.apple.LaunchServices/com.apple.launchservices.secure.plist"
    try:
        for h in plistlib.loads(f.read_bytes()).get("LSHandlers", []):
            if h.get("LSHandlerURLScheme") in ("https", "http") and h.get("LSHandlerRoleAll"):
                return h["LSHandlerRoleAll"]
    except Exception:
        pass
    return ""


def brief_stamp() -> int:
    try:
        return int((BRIEFS / "latest.html").stat().st_mtime)
    except OSError:
        return 0


# ---------------------------------------------------------------- state (used by brief.py)
def _load(day: dt.date) -> dict:
    try:
        data = json.loads((STATE / f"{day}.json").read_text())
    except (OSError, ValueError):
        data = {}
    data.setdefault("key", secrets.token_urlsafe(24))
    data.setdefault("groups", {})
    data.setdefault("models", {})
    return data


def _write(day: dt.date, data: dict) -> None:
    STATE.mkdir(parents=True, exist_ok=True)
    f = STATE / f"{day}.json"
    f.write_text(json.dumps(data))
    f.chmod(0o600)


def save(day: dt.date, groups: dict[str, list[list[str]]]) -> dict:
    """Remember which emails each group's digest covered. Returns what the page needs."""
    data = _load(day)
    data["groups"] = {name: {"items": items, "state": "ready", "moved": 0}
                      for name, items in groups.items() if items}
    _write(day, data)
    return page_info(day)


def save_models(day: dt.date, offers: dict[str, dict]) -> dict:
    """Remember which model switches the brief offers today ({role: {repo, label, why}})."""
    data = _load(day)
    old = data["models"]
    data["models"] = {r: (old[r] if r in old and old[r]["repo"] == o["repo"] else
                          dict(o, state="ready", msg="")) for r, o in offers.items()}
    _write(day, data)
    return page_info(day)


def page_info(day: dt.date) -> dict:
    try:
        data = json.loads((STATE / f"{day}.json").read_text())
    except (OSError, ValueError):
        return {}
    return {"date": str(day), "key": data["key"], "port": port(),
            "groups": {n: len(g["items"]) for n, g in data.get("groups", {}).items()},
            "models": {r: {k: m[k] for k in ("repo", "label", "why")} for r, m in data.get("models", {}).items()}}


def tidy(keep_days: int = 30) -> None:
    cutoff = dt.date.today() - dt.timedelta(days=keep_days)
    for f in STATE.glob("20*.json"):
        try:
            if dt.date.fromisoformat(f.stem) < cutoff:
                f.unlink()
        except ValueError:
            pass


# ---------------------------------------------------------------- actions
def _run_switch(date: str, role: str, action: str) -> None:
    """Background job for Switch / Undo; the page polls model-status for the result."""
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scout"))
    try:
        from models import switch, undo

        with LOCK:
            m = json.loads((STATE / f"{date}.json").read_text())["models"][role]
        ok, msg = switch(role, m["repo"]) if action == "switch" else undo(role)
        state = ("switched" if action == "switch" else "ready") if ok else "error"
    except Exception as e:
        state, msg = "error", f"{type(e).__name__}: {e}"
    with LOCK:
        f = STATE / f"{date}.json"
        data = json.loads(f.read_text())
        data["models"][role].update(state=state, msg=msg, last=action)
        f.write_text(json.dumps(data))


def act_model(action: str, date: str, role: str, key: str) -> tuple[int, dict]:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date or ""):
        return 400, {"error": "bad date"}
    f = STATE / f"{date}.json"
    with LOCK:
        try:
            data = json.loads(f.read_text())
        except (OSError, ValueError):
            return 404, {"error": "no record for that day"}
        if not secrets.compare_digest(str(key or ""), data.get("key", "")):
            return 403, {"error": "wrong key"}
        m = data.get("models", {}).get(role)
        if m is None:
            return 404, {"error": "no switch offered for that role"}
        if action in ("switch", "undo") and m["state"] != "working":
            m.update(state="working", msg="")
            f.write_text(json.dumps(data))
            threading.Thread(target=_run_switch, args=(date, role, action), daemon=True).start()
    return 200, {"state": m["state"], "msg": m.get("msg", ""), "last": m.get("last", "")}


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
            gone_only = bool(why) and all("no longer there" in w for w in why.split("; "))
            if moved or gone_only:  # gone_only: an earlier try already moved them
                g["state"], g["moved"] = "cleared", max(moved, g["moved"]) or len(g["items"])
                if gone_only and not moved:
                    why = ""
        elif action == "undo":
            moved, why = untrash(g["items"])
            if moved:
                g["state"], g["moved"] = "ready", 0
        else:
            return 404, {"error": "unknown action"}
        f.write_text(json.dumps(data))
    if why and not moved:
        return 502, {"error": why}
    return 200, {"state": g["state"], "count": len(g["items"]),
                 "moved": g["moved"] if g["state"] == "cleared" else moved, "note": why}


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
            if "page=1" in self.path:  # the open page checking for a newer brief
                SEEN.parent.mkdir(parents=True, exist_ok=True)
                SEEN.touch()
            return self._json(200, {"ok": True, "brief": brief_stamp()})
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
        m = re.fullmatch(r"/api/(status|clear|undo|model-status|model-switch|model-undo)", self.path)
        if not m:
            return self._json(404, {"error": "not found"})
        try:
            n = min(int(self.headers.get("Content-Length", 0)), 4096)
            body = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return self._json(400, {"error": "bad request"})
        a = m.group(1)
        if a.startswith("model-"):
            code, out = act_model(a[6:], body.get("date", ""), body.get("role", ""), body.get("key", ""))
        else:
            code, out = act(a, body.get("date", ""), body.get("group", ""), body.get("key", ""))
        self._json(code, out)

    def log_message(self, fmt: str, *args) -> None:
        if self.command == "POST":
            sys.stderr.write(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} {self.path} {args[1] if len(args) > 1 else ''}\n")


def main() -> int:
    if sys.argv[1:] == ["pinned"]:
        return 0 if page_pinned() else 1
    if sys.argv[1:] == ["browser"]:
        print(default_browser())
        return 0
    srv = ThreadingHTTPServer(("127.0.0.1", port()), Handler)
    print(f"Brief page with its Move to Trash and Switch buttons on {live_url()}", flush=True)
    srv.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
