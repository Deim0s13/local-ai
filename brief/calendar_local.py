"""Today's events from the Mac's Calendar app (EventKit, via a small Swift helper), read-only and fully local.

Works with any account added in System Settings > Internet Accounts (e.g. your work
Google calendar). No tokens or API keys: macOS asks once to let local-ai-calendar
(a tiny Swift helper, helpers/calendar) read your calendars.

  python calendar_local.py          print today's and tomorrow's first events (test)
"""
from __future__ import annotations

import datetime as dt
import os
import sys
import json
import subprocess
from pathlib import Path

HOME = Path(os.environ.get("LOCAL_AI_HOME", Path.home() / ".local-ai")).expanduser()
# never useful in a brief
DEFAULT_EXCLUDE = {"Siri Suggestions", "Scheduled Reminders", "Birthdays"}


def _settings() -> dict:
    out = {}
    f = HOME / "settings.env"
    if f.exists():
        for line in f.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip().strip('"').strip("'")
    return out


HELPER = HOME / "bin" / "local-ai-calendar"  # built by scripts/build-calendar-helper.sh


def events(day: dt.date, days: int = 1) -> tuple[list[dict] | None, str]:
    """Events from `day` for `days` days. Returns (events, problem).
    Uses a tiny signed Swift helper: plain python can't get a Calendar permission prompt."""
    if sys.platform != "darwin":
        return None, "Calendar is only available on the Mac."
    if not HELPER.exists():
        return None, "Calendar reader not built yet: run scripts/build-calendar-helper.sh"
    start = dt.datetime.combine(day, dt.time()).astimezone()
    end = start + dt.timedelta(days=days)
    try:
        r = subprocess.run([str(HELPER), str(int(start.timestamp())), str(int(end.timestamp()))],
                           capture_output=True, text=True, timeout=180)
    except subprocess.TimeoutExpired:
        return None, "Calendar took too long to answer."
    if r.returncode == 2:
        return None, ("Calendar access is off. Turn on local-ai-calendar in System Settings > "
                      "Privacy & Security > Calendars, then run scripts/brief.sh calendar.")
    if r.returncode != 0:
        return None, f"Calendar could not be read: {r.stderr.strip()[:160]}"
    s = _settings()
    include = {x.strip() for x in s.get("BRIEF_CALENDARS", "").split(",") if x.strip()}
    out = []
    for e in json.loads(r.stdout or "[]"):
        if e["calendar"] in DEFAULT_EXCLUDE or (include and e["calendar"] not in include):
            continue
        if e["status"] == 3 or e["me"] == 3:  # cancelled, or you declined
            continue
        out.append({
            "title": e["title"] or "(no title)",
            "start": dt.datetime.fromtimestamp(e["start"]).astimezone(),
            "end": dt.datetime.fromtimestamp(e["end"]).astimezone(),
            "all_day": bool(e["all_day"]),
            "location": e["location"],
            "calendar": e["calendar"],
            "tentative": e["me"] in (1, 4),  # pending or tentative
        })
    out.sort(key=lambda x: (not x["all_day"], x["start"]))
    return out, ""


def free_blocks(evs: list[dict], day: dt.date, start_h: int = 8, end_h: int = 18) -> list[tuple]:
    t = dt.datetime.combine(day, dt.time(start_h)).astimezone()
    stop = dt.datetime.combine(day, dt.time(end_h)).astimezone()
    gaps = []
    for e in sorted((e for e in evs if not e["all_day"]), key=lambda x: x["start"]):
        if e["start"] > t:
            gaps.append((t, min(e["start"], stop)))
        t = max(t, e["end"])
    if t < stop:
        gaps.append((t, stop))
    return [g for g in gaps if (g[1] - g[0]).total_seconds() >= 3600]


def _short_loc(loc: str) -> str:
    loc = loc.replace("\n", " ").strip()
    if "meet.google.com" in loc or "zoom.us" in loc:
        return "video call"
    return loc[:60]


def render(day: dt.date) -> str:
    """Markdown 'Your day' section, or a one-line note if the calendar can't be read."""
    evs, why = events(day, days=2)
    if evs is None:
        return f"## Your day\n\n_{why}_\n"
    today = [e for e in evs if ((e["start"].date() <= day < e["end"].date()) if e["all_day"]
                                else e["start"].date() == day)]
    tomorrow = [e for e in evs if e["start"].date() == day + dt.timedelta(days=1) and not e["all_day"]]
    out = ["## Your day", ""]
    timed = [e for e in today if not e["all_day"]]
    if not today:
        out += ["Nothing in your calendar today.", ""]
    else:
        hours = sum((e["end"] - e["start"]).total_seconds() for e in timed) / 3600
        gaps = free_blocks(timed, day)
        line = f"{len(timed)} meeting{'s' if len(timed) != 1 else ''}, about {hours:.1f} h."
        if gaps:
            g = max(gaps, key=lambda x: x[1] - x[0])
            line += f" Longest free block {g[0]:%H:%M} to {g[1]:%H:%M}."
        out += [line, ""]
        for e in today:
            when = "All day" if e["all_day"] else f"{e['start']:%H:%M}-{e['end']:%H:%M}"
            extra = ", ".join(x for x in (_short_loc(e["location"]),
                                          "tentative" if e["tentative"] else "") if x)
            out.append(f"- {when} **{e['title']}**" + (f" ({extra})" if extra else "") + f" _{e['calendar']}_")
        out.append("")
    if tomorrow:
        f = tomorrow[0]
        out += [f"Tomorrow starts at {f['start']:%H:%M} with {f['title']}.", ""]
    return "\n".join(out)


if __name__ == "__main__":
    print(render(dt.date.today()))
