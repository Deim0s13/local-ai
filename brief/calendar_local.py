"""Today's events from the Mac's Calendar app (EventKit), read-only and fully local.

Works with any account added in System Settings > Internet Accounts (e.g. your work
Google calendar). No tokens or API keys: macOS asks once for Calendar access.

  python calendar_local.py          print today's and tomorrow's first events (test)
"""
from __future__ import annotations

import datetime as dt
import os
import sys
import threading
import time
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


def _grant(store, ek) -> tuple[bool, str]:
    status = ek.EKEventStore.authorizationStatusForEntityType_(ek.EKEntityTypeEvent)
    if status == 3:  # authorized / full access
        return True, ""
    if status in (1, 2, 4):  # restricted, denied, write-only
        return False, ("Calendar access is off. Turn it on in System Settings > Privacy & Security > "
                       "Calendars for python (or Terminal).")
    import Foundation

    done, res = threading.Event(), {}

    def cb(granted, err):
        res["ok"] = bool(granted)
        done.set()

    if hasattr(store, "requestFullAccessToEventsWithCompletion_"):
        store.requestFullAccessToEventsWithCompletion_(cb)
    else:
        store.requestAccessToEntityType_completion_(ek.EKEntityTypeEvent, cb)
    end = time.time() + 120
    while not done.is_set() and time.time() < end:
        Foundation.NSRunLoop.currentRunLoop().runUntilDate_(
            Foundation.NSDate.dateWithTimeIntervalSinceNow_(0.2))
    return (True, "") if res.get("ok") else (False, "Calendar access was not granted.")


def events(day: dt.date, days: int = 1) -> tuple[list[dict] | None, str]:
    """Events from `day` for `days` days. Returns (events, problem)."""
    if sys.platform != "darwin":
        return None, "Calendar is only available on the Mac."
    try:
        import EventKit as ek
        import Foundation
    except ImportError:
        return None, "pyobjc EventKit missing (run ./setup.sh)."
    store = ek.EKEventStore.alloc().init()
    ok, why = _grant(store, ek)
    if not ok:
        return None, why
    store = ek.EKEventStore.alloc().init()  # fresh store sees calendars after a new grant
    s = _settings()
    include = {x.strip() for x in s.get("BRIEF_CALENDARS", "").split(",") if x.strip()}
    cals = [c for c in store.calendarsForEntityType_(ek.EKEntityTypeEvent)
            if c.title() not in DEFAULT_EXCLUDE and (not include or c.title() in include)]
    if not cals:
        return [], ""
    start = dt.datetime.combine(day, dt.time()).astimezone()
    end = start + dt.timedelta(days=days)
    pred = store.predicateForEventsWithStartDate_endDate_calendars_(
        Foundation.NSDate.dateWithTimeIntervalSince1970_(start.timestamp()),
        Foundation.NSDate.dateWithTimeIntervalSince1970_(end.timestamp()), cals)
    out = []
    for e in store.eventsMatchingPredicate_(pred) or []:
        if e.status() == 3:  # cancelled
            continue
        mine = [a for a in (e.attendees() or []) if a.isCurrentUser()]
        if mine and mine[0].participantStatus() == 3:  # you declined
            continue
        out.append({
            "title": str(e.title() or "(no title)"),
            "start": dt.datetime.fromtimestamp(e.startDate().timeIntervalSince1970()).astimezone(),
            "end": dt.datetime.fromtimestamp(e.endDate().timeIntervalSince1970()).astimezone(),
            "all_day": bool(e.isAllDay()),
            "location": str(e.location() or ""),
            "calendar": str(e.calendar().title()),
            "tentative": bool(mine and mine[0].participantStatus() in (1, 4)),  # unknown / tentative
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
