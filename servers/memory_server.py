"""Memory MCP server: what Patrick should remember about you, plus your past chats.

Store:  ~/.local-ai/memory/memory.sqlite  (outside the repo)
Notes:  ~/.local-ai/memory/notes.md       (regenerated on every change; read by OpenCode
                                            and synced into Jan's instructions)
Embeds: the same on-device MiniLM model as the docs index

Two kinds of memory:
  notes  short facts and preferences, saved with remember() or `memory.sh add`
  chats  past Jan threads and OpenCode sessions, imported by `memory.sh import`
         (a weekday-evening launchd job runs it for you)

CLI (used by `local-ai memory`):
  python memory_server.py add <text>          remember a fact
  python memory_server.py list                show saved facts with their ids
  python memory_server.py forget <id>         delete a fact
  python memory_server.py search <words>      test recall
  python memory_server.py import [--dry-run]  import new or changed chats
  python memory_server.py status              counts and paths
  python memory_server.py                     run as an MCP server (stdio)

Tools: remember(fact, tags), recall(query, k), forget(memory_id), list_memories(limit)
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from docs_server import embed  # noqa: E402  same MiniLM model, loaded lazily

HOME = Path(os.environ.get("LOCAL_AI_HOME", Path.home() / ".local-ai")).expanduser()
MEM_DIR = HOME / "memory"
DB_PATH = MEM_DIR / "memory.sqlite"
NOTES_MD = MEM_DIR / "notes.md"
JAN_DATA = Path(os.environ.get("JAN_DATA", Path.home() / "Library/Application Support/Jan/data")).expanduser()
OPENCODE_DATA = Path(os.environ.get("OPENCODE_DATA", Path.home() / ".local/share/opencode")).expanduser()

SAME_FACT = 0.90       # a new fact this close to an old one replaces it
CHUNK_CHARS = 1500     # chat passages
NOTES_MD_CHARS = 6000  # cap on facts copied into the system prompt (newest first)
MIN_SCORE = 0.25       # recall ignores weaker matches


def db() -> sqlite3.Connection:
    MEM_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(MEM_DIR, 0o700)
    con = sqlite3.connect(DB_PATH)
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS notes(
            id INTEGER PRIMARY KEY, text TEXT, tags TEXT, created REAL, updated REAL, vec BLOB);
        CREATE TABLE IF NOT EXISTS threads(
            source TEXT, thread_id TEXT, title TEXT, started REAL, updated REAL,
            PRIMARY KEY(source, thread_id));
        CREATE TABLE IF NOT EXISTS chats(
            id INTEGER PRIMARY KEY, source TEXT, thread_id TEXT, idx INTEGER, ts REAL,
            text TEXT, vec BLOB);
        CREATE INDEX IF NOT EXISTS chats_thread ON chats(source, thread_id);
        """
    )
    return con


def _day(ts: float | None) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d") if ts else "unknown date"


def _secs(t) -> float | None:
    """Accept seconds, milliseconds or ISO strings."""
    if t is None or t == "":
        return None
    if isinstance(t, (int, float)):
        t = t / 1000 if t > 1e11 else float(t)
    else:
        try:
            t = datetime.fromisoformat(str(t).replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return t if t > 1e9 else None  # ignore counters that are not real times


# ---------- notes ----------
_SECRET = re.compile(
    r"(password|passwd|passphrase|api[_ -]?key|secret|token)\s*[:=]|"
    r"\b(sk-|ghp_|gho_|github_pat_|xox[bp]-|AKIA)[A-Za-z0-9_-]{8,}|"
    r"-----BEGIN [A-Z ]*PRIVATE KEY", re.I)


def remember(text: str, tags: str = "") -> dict:
    text = " ".join(text.split())
    if not text:
        return {"saved": False, "reason": "empty"}
    if _SECRET.search(text):
        return {"saved": False, "reason": "looks like a password or key; secrets belong in Bitwarden"}
    con = db()
    vec = embed([text])[0]
    now = time.time()
    best_id, best = None, 0.0
    for nid, v in con.execute("SELECT id, vec FROM notes"):
        s = float(np.frombuffer(v, dtype=np.float32) @ vec)
        if s > best:
            best_id, best = nid, s
    if best_id is not None and best >= SAME_FACT:
        old = con.execute("SELECT text FROM notes WHERE id = ?", (best_id,)).fetchone()[0]
        con.execute("UPDATE notes SET text=?, tags=?, updated=?, vec=? WHERE id=?",
                    (text, tags, now, vec.tobytes(), best_id))
        res = {"saved": True, "id": best_id, "replaced": old}
    else:
        cur = con.execute("INSERT INTO notes(text, tags, created, updated, vec) VALUES (?,?,?,?,?)",
                          (text, tags, now, now, vec.tobytes()))
        res = {"saved": True, "id": cur.lastrowid}
    con.commit()
    con.close()
    write_notes_md()
    return res


def forget(note_id: int) -> dict:
    con = db()
    row = con.execute("SELECT text FROM notes WHERE id = ?", (note_id,)).fetchone()
    con.execute("DELETE FROM notes WHERE id = ?", (note_id,))
    con.commit()
    con.close()
    write_notes_md()
    return {"forgotten": bool(row), "text": row[0] if row else None}


def list_notes(limit: int = 200) -> list[dict]:
    con = db()
    rows = con.execute("SELECT id, text, tags, updated FROM notes ORDER BY updated DESC LIMIT ?",
                       (limit,)).fetchall()
    con.close()
    return [{"id": i, "text": t, "tags": g, "date": _day(u)} for i, t, g, u in rows]


def write_notes_md() -> None:
    """Facts in a plain file the assistants load as instructions. Newest first, capped."""
    lines, size = [], 0
    for n in list_notes(1000):
        line = f"- {n['text']}"
        if size + len(line) > NOTES_MD_CHARS:
            break
        lines.append(line)
        size += len(line) + 1
    body = "\n".join(lines) if lines else "- (nothing saved yet)"
    out = (
        "\n## What you remember about the user\n"
        "Saved with the remember tool. Trust these over older chat history.\n"
        f"{body}\n"
    )
    MEM_DIR.mkdir(parents=True, exist_ok=True)
    tmp = NOTES_MD.with_suffix(".tmp")
    tmp.write_text(out)
    if not NOTES_MD.exists() or NOTES_MD.read_text() != out:
        tmp.replace(NOTES_MD)
    else:
        tmp.unlink()


# ---------- chat import ----------
_THINK = re.compile(r"<think>.*?</think>", re.S)


def _clean(text: str) -> str:
    return _THINK.sub("", text or "").strip()


def _jan_text(content) -> str:
    if isinstance(content, str):
        return content
    out = []
    for c in content or []:
        if isinstance(c, dict) and c.get("type", "text") == "text":
            t = c.get("text")
            out.append(t.get("value", "") if isinstance(t, dict) else str(t or ""))
    return "\n".join(out)


def jan_threads():
    """Yield (thread_id, title, started, updated, [(role, text, ts)]) from Jan's data folder."""
    root = JAN_DATA / "threads"
    if not root.is_dir():
        return
    for d in sorted(root.iterdir()):
        msgs_file = d / "messages.jsonl"
        if not msgs_file.is_file():
            continue
        meta = {}
        if (d / "thread.json").is_file():
            try:
                meta = json.loads((d / "thread.json").read_text())
            except ValueError:
                pass
        msgs = []
        for line in msgs_file.read_text(errors="ignore").splitlines():
            try:
                m = json.loads(line)
            except ValueError:
                continue
            role = m.get("role")
            if role not in ("user", "assistant"):
                continue
            text = _clean(_jan_text(m.get("content")))
            if text:
                msgs.append((role, text, _secs(m.get("created_at") or m.get("created"))))
        if msgs:
            started = _secs(meta.get("created")) or msgs[0][2]
            yield (d.name, meta.get("title") or "Jan chat", started,
                   msgs_file.stat().st_mtime, msgs)


def _opencode_sqlite(path: Path):
    """OpenCode 1.x keeps sessions in opencode.db (tables session, message, part with JSON data)."""
    with tempfile.TemporaryDirectory() as td:  # copy so a running OpenCode is never touched
        for suffix in ("", "-wal", "-shm"):
            src = Path(str(path) + suffix)
            if src.exists():
                shutil.copy2(src, Path(td) / (path.name + suffix))
        con = sqlite3.connect(Path(td) / path.name)
        con.row_factory = sqlite3.Row
        cols = lambda t: {r[1] for r in con.execute(f"PRAGMA table_info({t})")}  # noqa: E731
        if not {"session", "message", "part"} <= {r[0] for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}:
            con.close()
            return
        scols = cols("session")
        parent = "parent_id" if "parent_id" in scols else None
        sessions = con.execute(
            "SELECT * FROM session" + (f" WHERE {parent} IS NULL" if parent else "")).fetchall()
        for s in sessions:
            sid = s["id"]
            msgs = []
            for m in con.execute("SELECT * FROM message WHERE session_id = ? ORDER BY time_created, id", (sid,)):
                md = json.loads(m["data"]) if "data" in m.keys() and m["data"] else {}
                role = md.get("role") or (m["role"] if "role" in m.keys() else None)
                if role not in ("user", "assistant"):
                    continue
                parts = []
                for p in con.execute("SELECT data FROM part WHERE message_id = ? ORDER BY time_created, id", (m["id"],)):
                    pd = json.loads(p["data"]) if p["data"] else {}
                    if pd.get("type") == "text" and not pd.get("synthetic"):
                        parts.append(pd.get("text", ""))
                text = _clean("\n".join(parts))
                if text:
                    msgs.append((role, text, _secs(m["time_created"])))
            if msgs:
                keys = s.keys()
                yield (sid, s["title"] if "title" in keys else "OpenCode session",
                       _secs(s["time_created"]) if "time_created" in keys else msgs[0][2],
                       _secs(s["time_updated"]) if "time_updated" in keys else msgs[-1][2], msgs)
        con.close()


def _opencode_json(root: Path):
    """Older OpenCode: storage/session/<project>/<id>.json, message/<sid>/*.json, part/<mid>/*.json."""
    for sf in sorted((root / "session").glob("*/*.json")):
        try:
            s = json.loads(sf.read_text())
        except ValueError:
            continue
        if s.get("parentID"):
            continue  # sub-agent sessions
        msgs = []
        for mf in sorted((root / "message" / s["id"]).glob("*.json")):
            m = json.loads(mf.read_text())
            if m.get("role") not in ("user", "assistant"):
                continue
            parts = []
            for pf in sorted((root / "part" / m["id"]).glob("*.json")):
                p = json.loads(pf.read_text())
                if p.get("type") == "text" and not p.get("synthetic"):
                    parts.append(p.get("text", ""))
            text = _clean("\n".join(parts))
            if text:
                msgs.append((m["role"], text, _secs((m.get("time") or {}).get("created"))))
        if msgs:
            t = s.get("time") or {}
            yield (s["id"], s.get("title") or "OpenCode session", _secs(t.get("created")),
                   _secs(t.get("updated")) or sf.stat().st_mtime, msgs)


def opencode_threads():
    dbf = OPENCODE_DATA / "opencode.db"
    if dbf.is_file():
        yield from _opencode_sqlite(dbf)
    if (OPENCODE_DATA / "storage" / "session").is_dir():
        yield from _opencode_json(OPENCODE_DATA / "storage")


def chunk_chat(title: str, started, msgs) -> list[tuple[str, float | None]]:
    """Passages of whole turns, each headed with the chat title and date so recall can cite it."""
    head = f"[{title} · {_day(started)}]"
    out, cur, cur_ts = [], "", None
    for role, text, ts in msgs:
        turn = f"{'You' if role == 'user' else 'Assistant'}: {text}"
        while len(turn) > CHUNK_CHARS:
            if cur:
                out.append((f"{head}\n{cur}", cur_ts))
                cur = ""
            out.append((f"{head}\n{turn[:CHUNK_CHARS]}", ts))
            turn = "…" + turn[CHUNK_CHARS - 200:]
        if cur and len(cur) + len(turn) > CHUNK_CHARS:
            out.append((f"{head}\n{cur}", cur_ts))
            cur = ""
        if not cur:
            cur_ts = ts
        cur = f"{cur}\n{turn}" if cur else turn
    if cur:
        out.append((f"{head}\n{cur}", cur_ts))
    return out


def import_chats(dry_run: bool = False) -> dict:
    con = db()
    known = {(s, t): u for s, t, u in con.execute("SELECT source, thread_id, updated FROM threads")}
    report = {}
    for source, gen in (("jan", jan_threads), ("opencode", opencode_threads)):
        new = changed = same = passages = 0
        try:
            for tid, title, started, updated, msgs in gen():
                prev = known.get((source, tid))
                if prev is not None and updated is not None and abs(prev - updated) < 1:
                    same += 1
                    continue
                pieces = chunk_chat(title, started, msgs)
                passages += len(pieces)
                if prev is None:
                    new += 1
                else:
                    changed += 1
                if dry_run:
                    continue
                vecs = embed([p for p, _ in pieces])
                con.execute("DELETE FROM chats WHERE source=? AND thread_id=?", (source, tid))
                con.executemany(
                    "INSERT INTO chats(source, thread_id, idx, ts, text, vec) VALUES (?,?,?,?,?,?)",
                    [(source, tid, i, ts or started, p, v.tobytes())
                     for i, ((p, ts), v) in enumerate(zip(pieces, vecs))])
                con.execute("INSERT OR REPLACE INTO threads VALUES (?,?,?,?,?)",
                            (source, tid, title, started, updated))
                con.commit()
            report[source] = {"new": new, "changed": changed, "unchanged": same, "passages": passages}
        except Exception as e:  # one broken source must not stop the other
            report[source] = {"error": f"{type(e).__name__}: {e}"}
    con.close()
    return report


# ---------- recall ----------
_cache: dict = {"mtime": None}


def _load():
    m = DB_PATH.stat().st_mtime if DB_PATH.exists() else None
    if m != _cache["mtime"]:
        con = db()
        rows = [("note", i, v) for i, v in con.execute("SELECT id, vec FROM notes")]
        rows += [("chat", i, v) for i, v in con.execute("SELECT id, vec FROM chats")]
        con.close()
        _cache["keys"] = [(k, i) for k, i, _ in rows]
        _cache["mat"] = (np.frombuffer(b"".join(v for *_, v in rows), dtype=np.float32).reshape(len(rows), -1)
                         if rows else np.zeros((0, 384), dtype=np.float32))
        _cache["mtime"] = m
    return _cache["keys"], _cache["mat"]


def recall(query: str, k: int = 6) -> list[dict]:
    keys, mat = _load()
    if not keys:
        return []
    scores = mat @ embed([query])[0]
    scores = scores + np.array([0.08 if kind == "note" else 0.0 for kind, _ in keys], dtype=np.float32)
    con = db()
    out = []
    for i in np.argsort(-scores)[: max(1, min(k, 20))]:
        if scores[i] < MIN_SCORE:
            break
        kind, rid = keys[i]
        if kind == "note":
            text, tags, upd = con.execute("SELECT text, tags, updated FROM notes WHERE id=?", (rid,)).fetchone()
            out.append({"type": "saved fact", "id": rid, "date": _day(upd), "text": text,
                        "score": round(float(scores[i]), 3)})
        else:
            src, text, ts = con.execute("SELECT source, text, ts FROM chats WHERE id=?", (rid,)).fetchone()
            out.append({"type": f"past {'Jan chat' if src == 'jan' else 'OpenCode session'}",
                        "date": _day(ts), "text": text, "score": round(float(scores[i]), 3)})
    con.close()
    return out


def status() -> dict:
    con = db()
    res = {
        "facts": con.execute("SELECT COUNT(*) FROM notes").fetchone()[0],
        "chats": {s: n for s, n in con.execute("SELECT source, COUNT(*) FROM threads GROUP BY source")},
        "chat_passages": con.execute("SELECT COUNT(*) FROM chats").fetchone()[0],
        "store": str(DB_PATH),
        "notes_file": str(NOTES_MD),
    }
    con.close()
    return res


def serve():
    from mcp.server import MCPServer

    server = MCPServer(
        name="memory",
        log_level="WARNING",
        instructions=(
            "Long-term memory about the user. Call recall before answering anything that may depend on "
            "the user's preferences, past decisions or earlier conversations. Call remember when the user "
            "states a lasting preference, fact about themselves or decision, or says 'remember'. "
            "Keep each fact to one short sentence."
        ),
    )

    @server.tool()
    def remember(fact: str, tags: str = "") -> dict:
        """Save one lasting fact or preference about the user. A fact that says nearly the same as an
        older one replaces it, so updated preferences win.

        Args:
            fact: one short sentence, e.g. "Prefers UK spelling in written work".
            tags: optional comma-separated labels, e.g. "writing,style".
        """
        return globals()["remember"](fact, tags)

    @server.tool()
    def recall(query: str, k: int = 6) -> list[dict]:
        """Search saved facts and past Jan and OpenCode conversations by meaning.

        Args:
            query: what to look for, e.g. "what did we decide about the AIOps demo".
            k: number of results (1-20).
        """
        return globals()["recall"](query, k)

    @server.tool()
    def forget(memory_id: int) -> dict:
        """Delete a saved fact by its id (ids come from recall or list_memories). Only when the user asks."""
        return globals()["forget"](memory_id)

    @server.tool()
    def list_memories(limit: int = 30) -> list[dict]:
        """List the most recently saved facts with their ids."""
        return list_notes(limit)

    server.run("stdio")


def main(argv: list[str]) -> int:
    if not argv:
        serve()
        return 0
    cmd, args = argv[0], argv[1:]
    if cmd == "add" and args:
        r = remember(" ".join(args))
        if not r["saved"]:
            print(f"not saved: {r['reason']}")
            return 1
        print(f"saved #{r['id']}" + (f" (replaced: {r['replaced']})" if r.get("replaced") else ""))
    elif cmd == "list":
        for n in list_notes():
            print(f"#{n['id']:<4} {n['date']}  {n['text']}")
        print(f"(file read by Jan and OpenCode: {NOTES_MD})")
    elif cmd == "forget" and args:
        r = forget(int(args[0].lstrip("#")))
        print(f"forgot: {r['text']}" if r["forgotten"] else "no fact with that id")
    elif cmd == "search" and args:
        for h in recall(" ".join(args)):
            print(f"{h['score']:.3f}  {h['type']}, {h['date']}\n    {h['text'][:200]!r}")
    elif cmd == "import":
        dry = "--dry-run" in args
        for src, r in import_chats(dry).items():
            print(f"{src}: {r}" + ("  (dry run, nothing saved)" if dry else ""))
    elif cmd == "status":
        print(json.dumps(status(), indent=2))
    elif cmd == "notes":
        write_notes_md()
        print(f"wrote {NOTES_MD}")
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
