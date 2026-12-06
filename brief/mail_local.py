"""Inbox mail from the Mac's Mail app, read-only and fully local.

Uses AppleScript (Mail must have your account switched on in System Settings >
Internet Accounts). No tokens or API keys: macOS asks once to let this control Mail.
Reading never marks, moves, sends or deletes anything. `trash()` and `untrash()` move only
the messages you name (by Message-ID) and only when you click the button in the brief.

  python mail_local.py          print what the brief would see (test)
"""
from __future__ import annotations

import datetime as dt
import os
import subprocess
import sys
import time
from pathlib import Path

HOME = Path(os.environ.get("LOCAL_AI_HOME", Path.home() / ".local-ai")).expanduser()
US, RS = "\x1f", "\x1e"  # field and record separators, safe inside subjects

SCRIPT = r'''
on run argv
  set hrs to (item 1 of argv) as integer
  set maxBody to (item 2 of argv) as integer
  set wanted to item 3 of argv
  set cutoff to (current date) - (hrs * hours)
  set US to ASCII character 31
  set RS to ASCII character 30
  set out to ""
  tell application "Mail"
    repeat with acc in accounts
      set ok to (wanted is "")
      if not ok then
        if wanted contains ("," & (name of acc) & ",") then set ok to true
        try
          set addrs to email addresses of acc
          repeat with i from 1 to count of addrs
            if wanted contains ("," & (item i of addrs as text) & ",") then set ok to true
          end repeat
        end try
      end if
      if enabled of acc and ok then
        set mb to missing value
        repeat with nm in {"INBOX", "Inbox"}
          try
            set mb to mailbox (contents of nm) of acc
            exit repeat
          end try
        end repeat
        if mb is not missing value then
          set msgs to (messages of mb whose date received > cutoff)
          repeat with m in msgs
            -- a message archived, deleted or moved by Gmail sync while we read is gone; skip it
            try
            set c to ""
            try
              set c to content of m
              if length of c > maxBody then set c to text 1 thru maxBody of c
            end try
            set h to ""
            try
              set h to all headers of m
              if length of h > 6000 then set h to text 1 thru 6000 of h
            end try
            set mid to ""
            try
              set mid to message id of m
            end try
            set out to out & (name of acc) & US & ((date received of m) as «class isot» as string) & US & (sender of m) & US & (subject of m) & US & (read status of m) & US & (flagged status of m) & US & c & US & h & US & mid & RS
            end try
          end repeat
        end if
      end if
    end repeat
  end tell
  return out
end run
'''


def _settings() -> dict:
    out = {}
    f = HOME / "settings.env"
    if f.exists():
        for line in f.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def _mail_running() -> bool:
    return subprocess.run(["pgrep", "-x", "Mail"], capture_output=True).returncode == 0


def fetch(hours: int = 24, max_body: int = 8000, sync_wait: int = 60) -> tuple[list[dict] | None, str]:
    """Inbox messages received in the last `hours` (read or not). Returns (messages, problem)."""
    if sys.platform != "darwin":
        return None, "Mail is only available on the Mac."
    started = False
    if not _mail_running():  # Mail only syncs while open: start it hidden, give it a minute
        subprocess.run(["open", "-g", "-j", "-a", "Mail"], capture_output=True)
        started = True
        time.sleep(sync_wait)
    accounts = _settings().get("BRIEF_MAIL_ACCOUNTS", "")
    # allow-list by account name or email address, e.g. BRIEF_MAIL_ACCOUNTS="you@work.com"
    wanted = "," + ",".join(a.strip() for a in accounts.split(",") if a.strip()) + "," if accounts else ""
    try:
        r = subprocess.run(["/usr/bin/osascript", "-e", SCRIPT, str(hours), str(max_body), wanted],
                           capture_output=True, text=True, timeout=900)
    except subprocess.TimeoutExpired:
        return None, "Mail took too long to answer."
    finally:
        if started:
            subprocess.run(["/usr/bin/osascript", "-e", 'tell application "Mail" to quit'], capture_output=True)
    if r.returncode != 0:
        err = r.stderr.strip()
        if "-1743" in err or "Not authorized" in err:
            return None, ("Mail access is off. Turn it on in System Settings > Privacy & Security > "
                          "Automation (let python or Terminal control Mail).")
        return None, f"Mail could not be read: {err[:160]}"
    msgs = []
    for rec in r.stdout.split(RS):
        f = rec.strip("\n").split(US)
        if len(f) < 8:
            continue
        hdr = f[7]
        try:
            when = dt.datetime.fromisoformat(f[1])
        except ValueError:
            when = None
        msgs.append({"account": f[0], "when": when, "from": f[2].strip(), "subject": f[3].strip(),
                     "unread": f[4] == "false", "flagged": f[5] == "true",
                     "body": " ".join(f[6].split()), "list": is_list(hdr),
                     "to": _header(hdr, "To"), "cc": _header(hdr, "Cc"),
                     "id": f[8].strip() if len(f) > 8 else ""})
    msgs.sort(key=lambda m: m["when"].timestamp() if m["when"] else 0, reverse=True)
    msgs.sort(key=lambda m: not m["flagged"])  # flagged first, then newest
    return msgs, ""


MOVE_SCRIPT = r'''
on run argv
  set accName to item 1 of argv
  set mode to item 2 of argv
  set n to 0
  tell application "Mail"
    set acc to account accName
    set inboxMb to missing value
    repeat with nm in {"INBOX", "Inbox"}
      try
        set inboxMb to mailbox (contents of nm) of acc
        get name of inboxMb
        exit repeat
      on error
        set inboxMb to missing value
      end try
    end repeat
    if inboxMb is missing value then error "No inbox found"
    if mode is "trash" then
      set src to inboxMb
    else
      set src to missing value
      repeat with nm in {"Trash", "[Gmail]/Trash", "[Google Mail]/Trash", "Deleted Messages", "Bin", "[Gmail]/Bin"}
        try
          set src to mailbox (contents of nm) of acc
          get name of src
          exit repeat
        on error
          set src to missing value
        end try
      end repeat
      if src is missing value then error "No Trash mailbox found"
    end if
    set missing to 0
    repeat with i from 3 to count of argv
      set mid to item i of argv
      -- resolve the search into a real list first: looping over a live "whose" search
      -- breaks as soon as Mail's answer changes underneath it
      set hits to {}
      try
        set hits to (every message of src whose message id is mid)
      end try
      if (count of hits) is 0 then set missing to missing + 1
      repeat with j from 1 to count of hits
        try
          set m to item j of hits
          if mode is "trash" then
            if not (flagged status of m) then
              delete m
              set n to n + 1
            end if
          else
            move m to inboxMb
            set n to n + 1
          end if
        end try
      end repeat
    end repeat
  end tell
  return (n as text) & "|" & (missing as text)
end run
'''


def _move(items: list[list[str]], mode: str) -> tuple[int, str]:
    """items: [[account, message_id], ...]. Returns (messages moved, problem)."""
    if sys.platform != "darwin":
        return 0, "Mail is only available on the Mac."
    started = not _mail_running()
    if started:
        subprocess.run(["open", "-g", "-j", "-a", "Mail"], capture_output=True)
        time.sleep(10)
    by_acc: dict[str, list[str]] = {}
    for acc, mid in items:
        if mid:
            by_acc.setdefault(acc, []).append(mid)
    moved, problems = 0, []
    for acc, ids in by_acc.items():
        try:
            r = subprocess.run(["/usr/bin/osascript", "-e", MOVE_SCRIPT, acc, mode, *ids],
                               capture_output=True, text=True, timeout=300)
        except subprocess.TimeoutExpired:
            problems.append("Mail took too long to answer.")
            continue
        if r.returncode != 0:
            err = r.stderr.strip()
            problems.append("Mail access is off: allow it in System Settings > Privacy & Security > Automation."
                            if ("-1743" in err or "Not authorized" in err) else f"Mail said: {err[-160:]}")
            continue
        try:
            got, _, gone = r.stdout.strip().partition("|")
            moved += int(got or 0)
            if gone and int(gone):
                problems.append(f"{gone} were no longer there (already moved or archived).")
        except ValueError:
            pass
    if started:  # give Mail time to pass the change to the server, then close it again
        subprocess.Popen(["/bin/sh", "-c", "sleep 60; /usr/bin/osascript -e 'tell application \"Mail\" to quit'"])
    return moved, "; ".join(problems)


def trash(items: list[list[str]]) -> tuple[int, str]:
    """Move these inbox messages to Trash (flagged ones are skipped). Reversible with untrash()."""
    return _move(items, "trash")


def untrash(items: list[list[str]]) -> tuple[int, str]:
    """Move these messages from Trash back to the inbox."""
    return _move(items, "undo")


def _header(headers: str, name: str) -> str:
    """Value of one header, unfolded."""
    import re

    m = re.search(rf"^{name}:(.*(?:\n[ \t].*)*)", headers, re.I | re.M)
    return " ".join(m.group(1).split()) if m else ""


def is_list(headers: str) -> bool:
    """Mailing list, newsletter or bulk mail (not written to you personally)."""
    import re

    if re.search(r"^(List-Id|List-Unsubscribe|List-Post|X-Campaign|X-Mailchimp)", headers, re.I | re.M):
        return True
    return bool(re.search(r"^Precedence:\s*(bulk|list|junk)", headers, re.I | re.M))


def direct_to(m: dict, me: list[str]) -> bool:
    """Sent to you personally: not a list, and your address is in To or Cc."""
    rcpt = (m["to"] + " " + m["cc"]).lower()
    return not m["list"] and any(a.lower() in rcpt for a in me)


def sender_name(s: str) -> str:
    name = s.split("<")[0].strip().strip('"')
    return name or s.strip("<>")


if __name__ == "__main__":
    msgs, why = fetch()
    if msgs is None:
        print(why)
        sys.exit(1)
    accts = _settings().get("BRIEF_MAIL_ACCOUNTS", "") or "all accounts (set BRIEF_MAIL_ACCOUNTS to limit)"
    print(f"Reading: {accts}")
    me = [a.strip() for a in _settings().get("BRIEF_MAIL_ACCOUNTS", "").split(",") if "@" in a]
    print(f"{len(msgs)} received in the last 24 h  (D = direct to you, L = list/newsletter)")
    for m in msgs[:40]:
        kind = "D" if direct_to(m, me) else ("L" if m["list"] else " ")
        print(f"  {kind} {sender_name(m['from'])[:28]:28}  {m['subject'][:70]}")
