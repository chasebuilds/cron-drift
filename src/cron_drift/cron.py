"""Cron expression parsing and expansion.

Five fields (minute hour day-of-month month day-of-week) with Vixie-style
semantics, plus nicknames (@daily etc.) and the optional Quartz-style
extensions L, LW, nW (day of month) and xL, x#n (day of week).

Day matching follows Vixie cron: when the day-of-month or the day-of-week
field starts with "*", a day must match both fields; when both are
restricted, a day matches if either field matches (see crontab(5)).
"""

from __future__ import annotations

import calendar
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, tzinfo

NICKNAMES = {
    "@yearly": "0 0 1 1 *",
    "@annually": "0 0 1 1 *",
    "@monthly": "0 0 1 * *",
    "@weekly": "0 0 * * 0",
    "@daily": "0 0 * * *",
    "@midnight": "0 0 * * *",
    "@hourly": "0 * * * *",
}

MONTH_NAMES = {n.lower(): i for i, n in enumerate(calendar.month_abbr) if n}
DOW_NAMES = {"sun": 0, "mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6}

GAP_POLICIES = ("skip", "shift")
FOLD_POLICIES = ("twice", "once")


class CronError(ValueError):
    """Raised for an expression that cannot be parsed."""


@dataclass(frozen=True)
class CronSchedule:
    expr: str
    fields: tuple[str, str, str, str, str]
    minutes: frozenset[int]
    hours: frozenset[int]
    doms: frozenset[int]
    months: frozenset[int]
    dows: frozenset[int]
    dom_star: bool
    dow_star: bool
    dom_last: bool = False
    dom_last_weekday: bool = False
    dom_nearest_weekday: frozenset[int] = field(default_factory=frozenset)
    dow_last: frozenset[int] = field(default_factory=frozenset)
    dow_nth: frozenset[tuple[int, int]] = field(default_factory=frozenset)

    # -- day matching -------------------------------------------------
    def dom_matches(self, d: date) -> bool:
        if d.day in self.doms:
            return True
        last = calendar.monthrange(d.year, d.month)[1]
        if self.dom_last and d.day == last:
            return True
        if self.dom_last_weekday and d == _last_weekday(d.year, d.month):
            return True
        return any(_nearest_weekday(d.year, d.month, n) == d for n in self.dom_nearest_weekday)

    def dow_matches(self, d: date) -> bool:
        cdow = (d.weekday() + 1) % 7
        if cdow in self.dows:
            return True
        last = calendar.monthrange(d.year, d.month)[1]
        if cdow in self.dow_last and d.day + 7 > last:
            return True
        return (cdow, (d.day - 1) // 7 + 1) in self.dow_nth

    def day_matches(self, d: date) -> bool:
        if d.month not in self.months:
            return False
        if self.dom_star or self.dow_star:
            return self.dom_matches(d) and self.dow_matches(d)
        return self.dom_matches(d) or self.dow_matches(d)


def _last_weekday(year: int, month: int) -> date:
    d = date(year, month, calendar.monthrange(year, month)[1])
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def _nearest_weekday(year: int, month: int, n: int) -> date | None:
    last = calendar.monthrange(year, month)[1]
    if n > last:
        return None
    d = date(year, month, n)
    if d.weekday() == 5:  # Saturday: Friday before, or Monday after if that leaves the month
        return d - timedelta(days=1) if n > 1 else d + timedelta(days=2)
    if d.weekday() == 6:  # Sunday: Monday after, or Friday before if that leaves the month
        return d + timedelta(days=1) if n < last else d - timedelta(days=2)
    return d


def _value(tok: str, lo: int, hi: int, names: dict[str, int] | None, what: str) -> int:
    t = tok.strip().lower()
    if names and t in names:
        return names[t]
    if not t.isdigit():
        raise CronError(f"bad {what} value {tok!r}")
    v = int(t)
    if not lo <= v <= hi:
        raise CronError(f"{what} value {v} out of range {lo}-{hi}")
    return v


def _parse_field(text: str, lo: int, hi: int, names: dict[str, int] | None, what: str) -> set[int]:
    out: set[int] = set()
    if text == "":
        raise CronError(f"empty {what} field")
    for item in text.split(","):
        if item == "":
            raise CronError(f"empty list item in {what} field {text!r}")
        base, step = item, 1
        if "/" in item:
            base, s = item.split("/", 1)
            if not s.isdigit() or int(s) == 0:
                raise CronError(f"bad step {s!r} in {what} field")
            step = int(s)
        if base == "*":
            a, b = lo, hi
        elif "-" in base:
            x, y = base.split("-", 1)
            a, b = _value(x, lo, hi, names, what), _value(y, lo, hi, names, what)
            if a > b:
                raise CronError(f"range {base!r} in {what} field runs backwards")
        else:
            a = _value(base, lo, hi, names, what)
            b = hi if "/" in item else a  # "5/15" means 5-max/15 (cronie extension)
        out.update(range(a, b + 1, step))
    return out


def parse(expr: str) -> CronSchedule:
    """Parse a cron expression into a CronSchedule."""
    raw = " ".join(expr.split())
    if raw.startswith("@"):
        if raw.lower() == "@reboot":
            raise CronError("@reboot has no time schedule and cannot be expanded")
        if raw.lower() not in NICKNAMES:
            raise CronError(f"unknown nickname {raw!r}")
        text = NICKNAMES[raw.lower()]
    else:
        text = raw
    parts = text.split(" ")
    if len(parts) != 5:
        raise CronError(f"expected 5 fields, got {len(parts)} in {expr!r}")
    mi, ho, dm, mo, dw = parts

    minutes = _parse_field(mi, 0, 59, None, "minute")
    hours = _parse_field(ho, 0, 23, None, "hour")
    months = _parse_field(mo, 1, 12, MONTH_NAMES, "month")

    doms: set[int] = set()
    dom_last = dom_lw = False
    near: set[int] = set()
    plain: list[str] = []
    for item in dm.split(","):
        u = item.upper()
        if u == "L":
            dom_last = True
        elif u == "LW":
            dom_lw = True
        elif u.endswith("W") and u[:-1].isdigit():
            n = int(u[:-1])
            if not 1 <= n <= 31:
                raise CronError(f"day-of-month value {n} out of range 1-31")
            near.add(n)
        else:
            plain.append(item)
    if plain:
        doms = _parse_field(",".join(plain), 1, 31, None, "day-of-month")

    dows: set[int] = set()
    dow_last: set[int] = set()
    nth: set[tuple[int, int]] = set()
    plain = []
    for item in dw.split(","):
        u = item.lower()
        if "#" in u:
            d, n = u.split("#", 1)
            if not n.isdigit() or not 1 <= int(n) <= 5:
                raise CronError(f"bad nth weekday {item!r} (use 1-5)")
            nth.add((_value(d, 0, 7, DOW_NAMES, "day-of-week") % 7, int(n)))
        elif u.endswith("l") and len(u) > 1:
            dow_last.add(_value(u[:-1], 0, 7, DOW_NAMES, "day-of-week") % 7)
        else:
            plain.append(item)
    if plain:
        dows = {v % 7 for v in _parse_field(",".join(plain), 0, 7, DOW_NAMES, "day-of-week")}

    return CronSchedule(
        expr=raw,
        fields=(mi, ho, dm, mo, dw),
        minutes=frozenset(minutes),
        hours=frozenset(hours),
        doms=frozenset(doms),
        months=frozenset(months),
        dows=frozenset(dows),
        dom_star=dm.startswith("*"),
        dow_star=dw.startswith("*"),
        dom_last=dom_last,
        dom_last_weekday=dom_lw,
        dom_nearest_weekday=frozenset(near),
        dow_last=frozenset(dow_last),
        dow_nth=frozenset(nth),
    )


# -- local time resolution -------------------------------------------------

def resolve_local(naive: datetime, tz: tzinfo, gap: str = "skip", fold: str = "twice") -> list[datetime]:
    """Turn a wall-clock time in ``tz`` into zero, one or two UTC instants.

    gap  (spring forward, the wall time does not exist):
      "skip"  -> no run (crontab(5): non-existent times never match)
      "shift" -> run at the pre-transition offset, i.e. pushed later by the gap
    fold (fall back, the wall time happens twice):
      "twice" -> run at both instants (crontab(5): such jobs run twice)
      "once"  -> run only at the first instant
    """
    if gap not in GAP_POLICIES:
        raise ValueError(f"gap policy must be one of {GAP_POLICIES}")
    if fold not in FOLD_POLICIES:
        raise ValueError(f"fold policy must be one of {FOLD_POLICIES}")
    a0 = naive.replace(tzinfo=tz, fold=0)
    a1 = naive.replace(tzinfo=tz, fold=1)
    if a0.utcoffset() == a1.utcoffset():
        return [a0.astimezone(UTC)]
    exists = a0.astimezone(UTC).astimezone(tz).replace(tzinfo=None) == naive
    if not exists:
        return [] if gap == "skip" else [a0.astimezone(UTC)]
    if fold == "once":
        return [a0.astimezone(UTC)]
    return sorted({a0.astimezone(UTC), a1.astimezone(UTC)})


def is_gap(naive: datetime, tz: tzinfo) -> bool:
    return resolve_local(naive, tz, "skip") == []


def is_ambiguous(naive: datetime, tz: tzinfo) -> bool:
    return len(resolve_local(naive, tz, "skip", "twice")) == 2


def iter_runs(
    sched: CronSchedule,
    tz: tzinfo,
    start: datetime,
    gap: str = "skip",
    fold: str = "twice",
    max_days: int = 366 * 6,
) -> Iterator[datetime]:
    """Yield UTC run instants at or after ``start`` in order."""
    start = start.astimezone(UTC)
    day = start.astimezone(tz).date() - timedelta(days=1)
    hours, minutes = sorted(sched.hours), sorted(sched.minutes)
    for _ in range(max_days):
        if sched.day_matches(day):
            todays: set[datetime] = set()
            for h in hours:
                for m in minutes:
                    todays.update(resolve_local(datetime(day.year, day.month, day.day, h, m), tz, gap, fold))
            for t in sorted(todays):
                if t >= start:
                    yield t
        day += timedelta(days=1)


def expand(
    sched: CronSchedule,
    tz: tzinfo,
    start: datetime,
    end: datetime,
    gap: str = "skip",
    fold: str = "twice",
) -> list[datetime]:
    """All UTC run instants in [start, end)."""
    end = end.astimezone(UTC)
    days = (end - start).days + 3
    out: list[datetime] = []
    for t in iter_runs(sched, tz, start, gap, fold, max_days=max(days, 1)):
        if t >= end:
            break
        out.append(t)
    return out


def next_runs(sched: CronSchedule, tz: tzinfo, start: datetime, n: int, gap: str = "skip", fold: str = "twice") -> list[datetime]:
    out: list[datetime] = []
    for t in iter_runs(sched, tz, start, gap, fold):
        out.append(t)
        if len(out) >= n:
            break
    return out


# -- plain English -----------------------------------------------------------

_DAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]
_ORD = {1: "first", 2: "second", 3: "third", 4: "fourth", 5: "fifth"}


def _join(items: list[str], word: str = "and") -> str:
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + f" {word} " + items[-1]


def _runs_of(vals: list[int]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for v in vals:
        if out and v == out[-1][1] + 1:
            out[-1] = (out[-1][0], v)
        else:
            out.append((v, v))
    return out


def _step_of(vals: list[int], lo: int, hi: int) -> int | None:
    if len(vals) < 3 or vals[0] != lo:
        return None
    s = vals[1] - vals[0]
    if s > 1 and all(b - a == s for a, b in zip(vals, vals[1:], strict=False)) and vals[-1] + s > hi:
        return s
    return None


def _set_phrase(vals: list[int], name, lo: int, hi: int) -> str:
    parts = []
    for a, b in _runs_of(vals):
        if a == b:
            parts.append(name(a))
        elif b == a + 1:
            parts += [name(a), name(b)]
        else:
            parts.append(f"{name(a)} through {name(b)}")
    return _join(parts)


def explain(sched: CronSchedule) -> str:
    """Describe a schedule in plain English."""
    mins, hrs = sorted(sched.minutes), sorted(sched.hours)
    if len(mins) * len(hrs) <= 6:
        when = "at " + _join([f"{h:02d}:{m:02d}" for h in hrs for m in mins])
    else:
        if len(mins) == 60:
            mp = "every minute"
        elif (s := _step_of(mins, 0, 59)) is not None:
            mp = f"every {s} minutes"
        elif len(mins) == 1:
            mp = f"at minute {mins[0]}"
        else:
            mp = "at minutes " + _set_phrase(mins, str, 0, 59)
        if len(hrs) == 24:
            hp = "" if len(mins) == 60 or _step_of(mins, 0, 59) else " of every hour"
        elif (s := _step_of(hrs, 0, 23)) is not None:
            hp = f", every {s} hours"
        else:
            spans = [f"{a:02d}:00 and {b:02d}:59" if a != b else f"{a:02d}:00 and {a:02d}:59" for a, b in _runs_of(hrs)]
            hp = ", between " + _join(spans, "or")
        when = mp + hp

    dom_bits: list[str] = []
    if not sched.dom_star:
        if sched.doms:
            dom_bits.append("day " + _set_phrase(sorted(sched.doms), str, 1, 31) + " of the month")
        if sched.dom_last:
            dom_bits.append("the last day of the month")
        if sched.dom_last_weekday:
            dom_bits.append("the last weekday of the month")
        for n in sorted(sched.dom_nearest_weekday):
            dom_bits.append(f"the weekday nearest day {n}")
    elif len(sched.doms) < 31:
        dom_bits.append("day " + _set_phrase(sorted(sched.doms), str, 1, 31) + " of the month")

    dow_bits: list[str] = []
    if len(sched.dows) < 7 or not sched.dow_star:
        if sched.dows and len(sched.dows) < 7:
            dow_bits.append(_set_phrase(sorted(sched.dows), lambda d: _DAYS[d], 0, 6))
        elif len(sched.dows) == 7:
            dow_bits.append("any day of the week")
        for d in sorted(sched.dow_last):
            dow_bits.append(f"the last {_DAYS[d]} of the month")
        for d, n in sorted(sched.dow_nth):
            dow_bits.append(f"the {_ORD[n]} {_DAYS[d]} of the month")

    days = ""
    if dom_bits and dow_bits:
        joiner = "and also on" if not (sched.dom_star or sched.dow_star) else "if it is also"
        if joiner == "and also on":
            days = f", on {_join(dom_bits, 'or')}, and also on {_join(dow_bits, 'or')} (either one matches)"
        else:
            days = f", on {_join(dom_bits, 'or')}, only if it is also {_join(dow_bits, 'or')} (both must match)"
    elif dom_bits:
        days = ", on " + _join(dom_bits, "or")
    elif dow_bits:
        days = ", on " + _join(dow_bits, "or")

    month = ""
    if len(sched.months) < 12:
        month = ", in " + _set_phrase(sorted(sched.months), lambda m: calendar.month_name[m], 1, 12)
    text = when + days + month
    return text[0].upper() + text[1:] + "."
