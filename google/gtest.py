"""Read-only Google API test: can this Mac read your Gmail and Calendar?

  python google/gtest.py           sign in (first time) and print a short summary
  python google/gtest.py --forget  delete the saved sign-in token

Scopes are read-only: gmail.readonly and calendar.readonly. Nothing is changed or sent.
The OAuth client and the token stay outside the repo:
  client: Bitwarden item "local-ai google oauth client" (notes = the JSON), when `bw` is
          unlocked (BW_SESSION set); otherwise ~/.local-ai/secrets/google-client.json
  token:  ~/.local-ai/secrets/google-token.json (chmod 600)
"""
from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path

import httpx

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly",
          "https://www.googleapis.com/auth/calendar.readonly"]
HOME = Path(os.environ.get("LOCAL_AI_HOME", Path.home() / ".local-ai")).expanduser()
SECRETS = HOME / "secrets"
CLIENT_FILE = SECRETS / "google-client.json"
TOKEN_FILE = SECRETS / "google-token.json"
BW_ITEM = "local-ai google oauth client"


def client_config() -> dict:
    if os.environ.get("BW_SESSION"):
        r = subprocess.run(["bw", "get", "notes", BW_ITEM], capture_output=True, text=True)
        if r.returncode == 0 and r.stdout.strip():
            return json.loads(r.stdout)
    if CLIENT_FILE.exists():
        return json.loads(CLIENT_FILE.read_text())
    sys.exit(f"No OAuth client found. Save the downloaded JSON to {CLIENT_FILE}\n"
             f"(or as the notes of Bitwarden item '{BW_ITEM}' and unlock bw).")


def credentials():
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow

    SECRETS.mkdir(parents=True, exist_ok=True)
    os.chmod(SECRETS, 0o700)
    creds = None
    if TOKEN_FILE.exists():
        creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES)
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
    if not creds or not creds.valid:
        flow = InstalledAppFlow.from_client_config(client_config(), SCOPES)
        creds = flow.run_local_server(host="127.0.0.1", port=0, open_browser=True)
    TOKEN_FILE.write_text(creds.to_json())
    os.chmod(TOKEN_FILE, 0o600)
    return creds


def get(creds, url: str, **params) -> dict:
    r = httpx.get(url, params=params, headers={"Authorization": f"Bearer {creds.token}"}, timeout=30)
    if r.status_code >= 400:
        sys.exit(f"{url.split('/')[2]} said {r.status_code}: {r.text[:300]}")
    return r.json()


def main(argv: list[str]) -> int:
    if "--forget" in argv:
        TOKEN_FILE.unlink(missing_ok=True)
        print("Token deleted.")
        return 0
    creds = credentials()
    gm = "https://gmail.googleapis.com/gmail/v1/users/me"
    prof = get(creds, f"{gm}/profile")
    inbox = get(creds, f"{gm}/labels/INBOX")
    print(f"Gmail OK: {prof['emailAddress']}, inbox unread {inbox.get('messagesUnread', 0)}")
    ids = get(creds, f"{gm}/messages", q="is:unread in:inbox newer_than:2d", maxResults=5).get("messages", [])
    for m in ids:
        msg = get(creds, f"{gm}/messages/{m['id']}", format="metadata", metadataHeaders=["From", "Subject"])
        h = {x["name"]: x["value"] for x in msg["payload"]["headers"]}
        print(f"  - {h.get('From', '')[:40]:40}  {h.get('Subject', '')[:70]}")

    now = dt.datetime.now().astimezone()
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    ev = get(creds, "https://www.googleapis.com/calendar/v3/calendars/primary/events",
             timeMin=start.isoformat(), timeMax=(start + dt.timedelta(days=1)).isoformat(),
             singleEvents="true", orderBy="startTime", maxResults=20).get("items", [])
    print(f"Calendar OK: {len(ev)} event(s) today")
    for e in ev:
        s = e["start"].get("dateTime", e["start"].get("date", ""))
        when = s[11:16] if "T" in s else "all day"
        print(f"  - {when:7} {e.get('summary', '(no title)')[:70]}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
