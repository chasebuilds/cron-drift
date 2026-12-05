"""Expected run times from Windows Task Scheduler exported XML.

Supported: TimeTrigger and CalendarTrigger (ScheduleByDay, ScheduleByWeek,
ScheduleByMonth), StartBoundary, EndBoundary, the trigger Enabled flag, the
task-level Settings/Enabled flag and Repetition (Interval, Duration).
Other triggers (boot, logon, event, idle, ScheduleByMonthDayOfWeek) have no
fixed clock time here; they are recorded as warnings and produce no slots.

Assumptions that were not checked against a live Task Scheduler:
  * A StartBoundary without an offset is wall-clock time in the job's zone;
    with an offset or "Z" the trigger is pinned to that fixed offset.
  * Repetition is measured in elapsed time from each trigger start, and the
    end of the duration is inclusive (the schema page's example: interval
    1 minute, duration 4 minutes, five launches).
  * Week numbering for WeeksInterval counts 7-day blocks from the Sunday on
    or before the StartBoundary date.
  * Wall-clock gaps and repeats around DST use the same policy as cron jobs.
"""

from __future__ import annotations

import calendar
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, tzinfo

from .cron import resolve_local
from .timeutil import parse_duration

DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
MONTHS = [calendar.month_name[i] for i in range(1, 13)]


def _local(el: ET.Element) -> str:
    return el.tag.rsplit("}", 1)[-1]


def _child(el: ET.Element | None, name: str) -> ET.Element | None:
    if el is None:
        return None
    for c in el:
        if _local(c) == name:
            return c
    return None


def _text(el: ET.Element | None, name: str) -> str | None:
    c = _child(el, name)
    return c.text.strip() if c is not None and c.text and c.text.strip() else None


def _bool(v: str | None, default: bool = True) -> bool:
    return default if v is None else v.strip().lower() in ("true", "1")


@dataclass
class Boundary:
    wall: datetime          # naive wall-clock time
    fixed: tzinfo | None    # fixed offset if one was written, else None


def _boundary(v: str) -> Boundary:
    t = v.strip()
    if t.endswith("Z"):
        t = t[:-1] + "+00:00"
    dt = datetime.fromisoformat(t)
    if dt.tzinfo is not None:
        return Boundary(dt.replace(tzinfo=None), dt.tzinfo)
    return Boundary(dt, None)


@dataclass
class Trigger:
    kind: str                       # time | daily | weekly | monthly
    start: Boundary
    end: Boundary | None = None
    enabled: bool = True
    days_interval: int = 1
    weeks_interval: int = 1
    weekdays: frozenset[int] = frozenset()   # Python weekday numbers
    month_days: frozenset[int] = frozenset()
    month_last: bool = False
    months: frozenset[int] = frozenset(range(1, 13))
    rep_interval: timedelta | None = None
    rep_duration: timedelta | None = None   # None with an interval = indefinitely

    def _day_ok(self, d: date) -> bool:
        s = self.start.wall.date()
        if d < s:
            return False
        if self.kind == "time":
            return d == s
        if self.kind == "daily":
            return (d - s).days % self.days_interval == 0
        if self.kind == "weekly":
            anchor = s - timedelta(days=(s.weekday() + 1) % 7)
            week = (d - anchor).days // 7
            days = self.weekdays or frozenset({s.weekday()})
            return week % self.weeks_interval == 0 and d.weekday() in days
        if self.kind == "monthly":
            if d.month not in self.months:
                return False
            last = calendar.monthrange(d.year, d.month)[1]
            return d.day in self.month_days or (self.month_last and d.day == last)
        return False

    def occurrences(self, tz: tzinfo, start: datetime, end: datetime, gap: str, fold: str) -> list[datetime]:
        if not self.enabled:
            return []
        zone = self.start.fixed or tz
        indefinite = self.rep_interval is not None and self.rep_duration is None
        reach = self.rep_duration if self.rep_interval and self.rep_duration else timedelta(0)
        hi_day = end.astimezone(zone).date() + timedelta(days=1)
        end_b = None
        if self.end is not None:
            end_b = resolve_local(self.end.wall, self.end.fixed or tz, "shift", "once")[0]
        tod = self.start.wall.time()
        bases: list[datetime] = []
        d = self.start.wall.date()
        while d <= hi_day:
            if self._day_ok(d):
                bases += resolve_local(datetime.combine(d, tod), zone, gap, fold)
            d += timedelta(days=1)
        bases = [b for b in bases if end_b is None or b < end_b]
        if indefinite:
            # every earlier base repeats forever; the latest one before the window is enough
            early = [b for b in bases if b < start]
            bases = early[-1:] + [b for b in bases if b >= start]
        else:
            bases = [b for b in bases if b + reach >= start]
        out: set[datetime] = set()
        for b in bases:
            if not self.rep_interval:
                out.add(b)
                continue
            stop = end if indefinite else b + reach
            k = max(0, -(-(start - b) // self.rep_interval)) if b < start else 0
            while True:
                t = b + k * self.rep_interval
                if t > stop or t >= end or (end_b is not None and t >= end_b):
                    break
                out.add(t)
                k += 1
        return sorted(t for t in out if start <= t < end)


@dataclass
class TaskDef:
    name: str
    enabled: bool
    triggers: list[Trigger] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def occurrences(self, tz: tzinfo, start: datetime, end: datetime, gap: str = "skip", fold: str = "twice") -> list[datetime]:
        if not self.enabled:
            return []
        out: set[datetime] = set()
        for t in self.triggers:
            out.update(t.occurrences(tz, start.astimezone(UTC), end.astimezone(UTC), gap, fold))
        return sorted(out)

    def describe(self) -> str:
        bits = []
        for t in self.triggers:
            when = t.start.wall.strftime("%H:%M")
            if t.kind == "time":
                s = f"once at {t.start.wall:%Y-%m-%d %H:%M}"
            elif t.kind == "daily":
                s = f"every {t.days_interval} day(s) at {when}"
            elif t.kind == "weekly":
                days = ", ".join(DAY_NAMES[d] for d in sorted(t.weekdays)) or DAY_NAMES[t.start.wall.weekday()]
                s = f"every {t.weeks_interval} week(s) on {days} at {when}"
            else:
                days = [str(x) for x in sorted(t.month_days)] + (["last"] if t.month_last else [])
                s = f"monthly on day {', '.join(days)} at {when}"
            if t.rep_interval:
                dur = "indefinitely" if t.rep_duration is None else f"for {t.rep_duration}"
                s += f", repeating every {t.rep_interval} {dur}"
            if not t.enabled:
                s += " (trigger disabled)"
            bits.append(s)
        return "; ".join(bits) + ("" if self.enabled else " [task disabled]")


def parse_task_xml(text: str | bytes, name: str = "task") -> TaskDef:
    root = ET.fromstring(text)  # bytes keep the BOM, so UTF-16 exports parse as-is
    if _local(root) != "Task":
        raise ValueError(f"root element is <{_local(root)}>, expected <Task>")
    settings = _child(root, "Settings")
    task = TaskDef(name=name, enabled=_bool(_text(settings, "Enabled")))
    triggers = _child(root, "Triggers")
    for trig in list(triggers) if triggers is not None else []:
        kind = _local(trig)
        if kind not in ("TimeTrigger", "CalendarTrigger"):
            task.warnings.append(f"{kind} has no fixed clock time; skipped")
            continue
        sb = _text(trig, "StartBoundary")
        if not sb:
            task.warnings.append(f"{kind} without StartBoundary; skipped")
            continue
        t = Trigger(kind="time", start=_boundary(sb), enabled=_bool(_text(trig, "Enabled")))
        eb = _text(trig, "EndBoundary")
        if eb:
            t.end = _boundary(eb)
        rep = _child(trig, "Repetition")
        if rep is not None and _text(rep, "Interval"):
            t.rep_interval = parse_duration(_text(rep, "Interval"))
            t.rep_duration = parse_duration(_text(rep, "Duration"))
        if kind == "CalendarTrigger":
            by_day, by_week, by_month = (_child(trig, n) for n in ("ScheduleByDay", "ScheduleByWeek", "ScheduleByMonth"))
            if by_day is not None:
                t.kind, t.days_interval = "daily", int(_text(by_day, "DaysInterval") or 1)
            elif by_week is not None:
                t.kind, t.weeks_interval = "weekly", int(_text(by_week, "WeeksInterval") or 1)
                dow = _child(by_week, "DaysOfWeek")
                t.weekdays = frozenset(DAY_NAMES.index(_local(c)) for c in (dow if dow is not None else []) if _local(c) in DAY_NAMES)
            elif by_month is not None:
                t.kind = "monthly"
                dom = _child(by_month, "DaysOfMonth")
                days = [(c.text or "").strip() for c in (dom if dom is not None else []) if _local(c) == "Day"]
                t.month_last = "Last" in days
                t.month_days = frozenset(int(x) for x in days if x.isdigit())
                mon = _child(by_month, "Months")
                if mon is not None and len(mon):
                    t.months = frozenset(MONTHS.index(_local(c)) + 1 for c in mon if _local(c) in MONTHS)
            else:
                other = [_local(c) for c in trig if _local(c).startswith("Schedule")]
                task.warnings.append(f"CalendarTrigger with {other or 'no schedule'} is not supported; skipped")
                continue
            if t.days_interval < 1 or t.weeks_interval < 1:
                raise ValueError("DaysInterval and WeeksInterval must be at least 1")
        task.triggers.append(t)
    return task
