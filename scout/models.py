"""Which local models you use, and switching them (with undo).

  python models.py show                      current coding and chat models
  python models.py switch code <repo>        make <repo> your coding model (OpenCode)
  python models.py switch chat <repo>        make <repo> your chat model (brief, scout judge, OpenCode chat)
  python models.py switch both <repo>        one model for both jobs (saves memory)
  python models.py undo code|chat            go back to the model you had before

Your picks live in ~/.local-ai/models.json (outside the repo). They override the
champions in config/scout.json, so the scout, the brief and local-ai setup all follow them.
A switch only changes anything once the new model has loaded and answered in oMLX;
it backs up ~/.config/opencode/opencode.json first. Jan picks its model in its own
menu, so a chat switch tells you which one to choose there.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
HOME = Path(os.environ.get("LOCAL_AI_HOME", Path.home() / ".local-ai")).expanduser()
STORE = HOME / "models.json"
OPENCODE = Path.home() / ".config" / "opencode" / "opencode.json"
OMLX = Path("/opt/homebrew/opt/omlx/bin/omlx")  # a real Homebrew install wins; else the oMLX app's CLI shim
if not OMLX.exists():
    OMLX = Path.home() / ".omlx" / "bin" / "omlx"
OMLX_SETTINGS = Path.home() / ".omlx" / "settings.json"
OMLX_URL = "http://127.0.0.1:8000"
ROLES = ("code", "chat")
LIMIT = {"context": 65536, "output": 8192}


def log(msg: str) -> None:
    print(f"{dt.datetime.now():%H:%M:%S} {msg}", flush=True)


def omlx_id(repo: str) -> str:
    return repo.replace("/", "--")


def _store() -> dict:
    try:
        return json.loads(STORE.read_text())
    except (OSError, ValueError):
        return {}


def current() -> dict[str, str]:
    """{"code": repo, "chat": repo}: your picks, else the repo's champions."""
    champs = dict(json.loads((REPO / "config" / "scout.json").read_text())["champions"])
    s = _store()
    for r in ROLES:
        if s.get(r):
            champs[r] = s[r]
    return champs


# ---------------------------------------------------------------- oMLX
def _key() -> str:
    try:
        return json.loads(OMLX_SETTINGS.read_text())["auth"]["api_key"]
    except Exception:
        return os.environ.get("OMLX_API_KEY", "")


def _hdr() -> dict:
    k = _key()
    return {"Authorization": f"Bearer {k}"} if k else {}


def _ids() -> list[str] | None:
    import httpx

    try:
        r = httpx.get(f"{OMLX_URL}/v1/models", headers=_hdr(), timeout=5)
        r.raise_for_status()
        return [m["id"] for m in r.json().get("data", [])]
    except Exception:
        return None


def _omlx_up() -> bool:
    if _ids() is not None:
        return True
    subprocess.run([str(OMLX), "start"], capture_output=True)
    for _ in range(90):
        if _ids() is not None:
            return True
        time.sleep(2)
    return False


def _ensure_loaded(repo: str) -> tuple[bool, str]:
    """Download if needed, make sure oMLX lists it, and get one answer from it."""
    import httpx

    if not _omlx_up():
        return False, "oMLX isn't running and didn't start"
    mid = omlx_id(repo)
    if mid not in (_ids() or []):
        log(f"Downloading {repo}")
        from huggingface_hub import snapshot_download

        snapshot_download(repo)
        subprocess.run([str(OMLX), "stop"], capture_output=True)
        if not _omlx_up() or mid not in (_ids() or []):
            return False, f"oMLX doesn't list {mid} after downloading it"
    log(f"Loading {mid} in oMLX")
    try:
        r = httpx.post(f"{OMLX_URL}/v1/chat/completions", headers=_hdr(), timeout=600, json={
            "model": mid, "max_tokens": 5, "chat_template_kwargs": {"enable_thinking": False},
            "messages": [{"role": "user", "content": "Reply with OK"}]})
    except Exception as e:
        return False, f"{mid} didn't answer: {type(e).__name__}"
    if r.status_code >= 400:
        return False, f"oMLX couldn't run {mid}: {r.text[:200]}"
    return True, ""


# ---------------------------------------------------------------- OpenCode
def _opencode(code: str, chat: str) -> str:
    """Point OpenCode at these oMLX ids (main + small = coding model). Returns the backup path."""
    if not OPENCODE.exists():
        return ""
    cfg = json.loads(OPENCODE.read_text())
    backup = OPENCODE.with_name(f"opencode.json.bak.{dt.datetime.now():%Y%m%d%H%M%S}")
    shutil.copy2(OPENCODE, backup)
    cfg["model"] = f"local/{code}"
    cfg["small_model"] = f"local/{code}"
    models = cfg.setdefault("provider", {}).setdefault("local", {}).setdefault("models", {})
    short = lambda mid: mid.split("--")[-1]  # OpenCode shows this name in its model picker
    keep = {code: {"name": f"Coding: {short(code)}", "limit": models.get(code, {}).get("limit", LIMIT)},
            chat: {"name": f"Chat: {short(chat)}", "limit": models.get(chat, {}).get("limit", LIMIT)}}
    if code == chat:
        keep = {code: {"name": f"Coding and chat: {short(code)}", "limit": keep[code]["limit"]}}
    cfg["provider"]["local"]["models"] = keep
    tmp = OPENCODE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, indent=2) + "\n")
    tmp.replace(OPENCODE)
    return str(backup)


# ---------------------------------------------------------------- switch / undo
def switch(role: str, repo: str, _undo: dict | None = None) -> tuple[bool, str]:
    if role not in ROLES:
        return False, f"role must be one of {ROLES}"
    now = current()
    if now[role] == repo:
        return True, f"{repo} is already your {role} model"
    ok, why = _ensure_loaded(repo)
    if not ok:
        return False, why + ". Nothing was changed."
    new = dict(now, **{role: repo})
    backup = _opencode(omlx_id(new["code"]), omlx_id(new["chat"]))
    s = _store()
    hist = s.get("history", [])
    if _undo:
        hist = [h for h in hist if h != _undo]
    else:
        hist.append({"role": role, "from": now[role], "to": repo, "at": f"{dt.datetime.now():%Y-%m-%d %H:%M}",
                     "opencode_backup": backup})
    STORE.parent.mkdir(parents=True, exist_ok=True)
    STORE.write_text(json.dumps({"code": new["code"], "chat": new["chat"], "history": hist[-20:]}, indent=2))
    msg = f"{'Back to' if _undo else 'Switched to'} {repo.split('/')[-1]} for {'coding' if role == 'code' else 'chat'}."
    if role == "code":
        msg += " Restart OpenCode to pick it up."
    else:
        msg += " The brief and scout use it now. " + JAN_STEPS.format(id=omlx_id(repo))
    log(msg)
    return True, msg


JAN_STEPS = ("Jan picks its model itself: quit and reopen Jan, then in Settings > Model Providers > your local "
             "provider, refresh the model list (or add {id}), switch on Tools for it, and pick it in the chat's model menu.")


def switch_both(repo: str) -> tuple[bool, str]:
    """Same model for coding and chat: load it once, then switch each role."""
    msgs = []
    for role in ("chat", "code"):
        ok, msg = switch(role, repo)
        if not ok:
            return False, msg + (" (chat already switched; `local-ai models undo chat` reverts it)" if role == "code" else "")
        msgs.append(msg)
    return True, " ".join(msgs)


def undo(role: str) -> tuple[bool, str]:
    last = next((h for h in reversed(_store().get("history", [])) if h["role"] == role), None)
    if not last or current()[role] != last["to"]:
        return False, f"Nothing to undo for {role}"
    return switch(role, last["from"], _undo=last)


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else "show"
    if cmd == "show":
        now = current()
        for r, repo in now.items():
            print(f"{r:5} {repo}  (oMLX id {omlx_id(repo)})")
        try:  # what OpenCode actually uses, and refresh its labels to show real model names
            cfg = json.loads(OPENCODE.read_text())
            print(f"OpenCode main model: {cfg.get('model', '?').removeprefix('local/')}")
            names = [m.get("name", "") for m in cfg["provider"]["local"]["models"].values()]
            if not any(n.startswith("Coding:") or n.startswith("Coding and chat:") for n in names):
                _opencode(omlx_id(now["code"]), omlx_id(now["chat"]))
                print("Updated OpenCode's model labels to show the real names (restart OpenCode)")
        except (OSError, ValueError, KeyError):
            pass
        return 0
    if cmd == "switch" and len(argv) == 3 and argv[1] == "both":
        ok, msg = switch_both(argv[2])
    elif cmd == "switch" and len(argv) == 3:
        ok, msg = switch(argv[1], argv[2])
    elif cmd == "undo" and len(argv) == 2:
        ok, msg = undo(argv[1])
    else:
        print(__doc__)
        return 2
    print(msg)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
