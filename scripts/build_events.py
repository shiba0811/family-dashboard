#!/usr/bin/env python3
"""Fetch the public family calendar ICS and write today's events as JSON.

Only today's events (Asia/Tokyo) are emitted, so no event history is
published. The output file is deployed as a Pages artifact and is never
committed to the repository.
"""
import json
import os
import re
import sys
import urllib.request
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

JST = ZoneInfo("Asia/Tokyo")
ICS_URL = os.environ["FAMILY_ICS_URL"]
OUT = sys.argv[1] if len(sys.argv) > 1 else "site/events.json"


def unfold(text):
    lines = []
    for raw in text.replace("\r\n", "\n").split("\n"):
        if raw[:1] in (" ", "\t") and lines:
            lines[-1] += raw[1:]
        elif raw.strip():
            lines.append(raw)
    return lines


def parse_events(text):
    events, cur = [], None
    for line in unfold(text):
        if line == "BEGIN:VEVENT":
            cur = {}
        elif line == "END:VEVENT":
            if cur:
                events.append(cur)
            cur = None
        elif cur is not None and ":" in line:
            key, value = line.split(":", 1)
            parts = key.split(";")
            name = parts[0].upper()
            params = {}
            for p in parts[1:]:
                if "=" in p:
                    k, v = p.split("=", 1)
                    params[k.upper()] = v
            cur.setdefault(name, []).append((params, value))
    return events


def unescape(s):
    return (s.replace("\\n", "\n").replace("\\,", ",")
             .replace("\\;", ";").replace("\\\\", "\\"))


def parse_dt(params, value):
    value = value.strip()
    if params.get("VALUE") == "DATE" or re.fullmatch(r"\d{8}", value):
        d = datetime.strptime(value, "%Y%m%d").date()
        return datetime.combine(d, time.min, JST), True
    if value.endswith("Z"):
        dt = datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        return dt.astimezone(JST), False
    dt = datetime.strptime(value, "%Y%m%dT%H%M%S")
    tz = ZoneInfo(params.get("TZID", "Asia/Tokyo"))
    return dt.replace(tzinfo=tz).astimezone(JST), False


def parse_rrule(value):
    rule = {}
    for part in value.split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            rule[k.upper()] = v
    return rule


WEEKDAYS = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}


def occurrences(start, rule, window_start, window_end):
    """Yield occurrence start datetimes overlapping the window (basic RRULE)."""
    if not rule:
        yield start
        return
    freq = rule.get("FREQ", "")
    interval = int(rule.get("INTERVAL", "1"))
    count = int(rule["COUNT"]) if "COUNT" in rule else None
    until = None
    if "UNTIL" in rule:
        u = rule["UNTIL"]
        if re.fullmatch(r"\d{8}", u):
            until = datetime.combine(
                datetime.strptime(u, "%Y%m%d").date(), time.max, JST)
        else:
            until, _ = parse_dt({}, u)
    byday = [WEEKDAYS[d[-2:]] for d in rule.get("BYDAY", "").split(",") if d]
    produced = 0
    # Walk day by day from the start date; calendars here are small.
    day = start.date()
    limit = window_end.date() + timedelta(days=1)
    while day <= limit:
        delta_days = (day - start.date()).days
        match = False
        if freq == "DAILY":
            match = delta_days % interval == 0
        elif freq == "WEEKLY":
            weeks = delta_days // 7
            days = byday or [start.weekday()]
            match = weeks % interval == 0 and day.weekday() in days
        elif freq == "MONTHLY":
            months = (day.year - start.year) * 12 + (day.month - start.month)
            match = months % interval == 0 and day.day == start.day
        elif freq == "YEARLY":
            match = (day.year - start.year) % interval == 0 and \
                (day.month, day.day) == (start.month, start.day)
        if match:
            occ = datetime.combine(day, start.timetz())
            if until and occ > until:
                break
            produced += 1
            if count and produced > count:
                break
            yield occ
        day += timedelta(days=1)


def main():
    req = urllib.request.Request(ICS_URL, headers={"User-Agent": "family-dashboard"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        text = resp.read().decode("utf-8", "replace")

    now = datetime.now(JST)
    today = now.date()
    window_start = datetime.combine(today, time.min, JST)
    window_end = window_start + timedelta(days=1)

    out = []
    for ev in parse_events(text):
        if "DTSTART" not in ev or "SUMMARY" not in ev:
            continue
        start, all_day = parse_dt(*ev["DTSTART"][0])
        if "DTEND" in ev:
            end, _ = parse_dt(*ev["DTEND"][0])
        elif all_day:
            end = start + timedelta(days=1)
        else:
            end = start + timedelta(hours=1)
        duration = end - start
        rule = parse_rrule(ev["RRULE"][0][1]) if "RRULE" in ev else None
        exdates = set()
        for params, value in ev.get("EXDATE", []):
            for v in value.split(","):
                ex, _ = parse_dt(params, v)
                exdates.add(ex)
        title = unescape(ev["SUMMARY"][0][1]).strip()
        for occ in occurrences(start, rule, window_start, window_end):
            occ_end = occ + duration
            if occ in exdates:
                continue
            if occ < window_end and occ_end > window_start:
                out.append({
                    "title": title,
                    "all_day": all_day,
                    "start": occ.isoformat(),
                    "end": occ_end.isoformat(),
                })
    out.sort(key=lambda e: (not e["all_day"], e["start"], e["title"]))
    payload = {"date": today.isoformat(),
               "updated_at": now.isoformat(timespec="seconds"),
               "events": out}
    os.makedirs(os.path.dirname(OUT) or ".", exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=1)
    print(f"wrote {OUT}: {len(out)} events for {today}")


if __name__ == "__main__":
    main()
