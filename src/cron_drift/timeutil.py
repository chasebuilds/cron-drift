"""Small parsing helpers for durations and timestamps."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta, tzinfo

_HUMAN = re.compile(r"(\d+(?:\.\d+)?)\s*(ms|s|m|h|d|w)", re.I)
_ISO = re.compile(
    r"^P(?:(?P<w>\d+)W)?(?:(?P<d>\d+)D)?(?:T(?:(?P<h>\d+)H)?(?:(?P<m>\d+)M)?(?:(?P<s>\d+(?:\.\d+)?)S)?)?$"
)
_UNITS = {"ms": 0.001, "s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}


def parse_duration(text: str | int | float | None) -> timedelta | None:
    """Parse "90", "90s", "5m", "1h30m", "2d" or ISO 8601 "PT15M"/"P1D".

    Returns None for None or an empty string (an unset or indefinite duration).
    """
    if text is None:
        return None
    if isinstance(text, (int, float)):
        return timedelta(seconds=float(text))
    t = text.strip()
    if not t:
        return None
    if t.upper().startswith("P"):
        m = _ISO.match(t.upper())
        if not m or t.upper() in ("P", "PT"):
            raise ValueError(f"bad ISO 8601 duration {text!r}")
        g = {k: float(v) if v else 0.0 for k, v in m.groupdict().items()}
        return timedelta(weeks=g["w"], days=g["d"], hours=g["h"], minutes=g["m"], seconds=g["s"])
    try:
        return timedelta(seconds=float(t))
    except ValueError:
        pass
    pos, total = 0, 0.0
    for m in _HUMAN.finditer(t):
        if t[pos:m.start()].strip():
            raise ValueError(f"bad duration {text!r}")
        total += float(m.group(1)) * _UNITS[m.group(2).lower()]
        pos = m.end()
    if pos == 0 or t[pos:].strip():
        raise ValueError(f"bad duration {text!r}")
    return timedelta(seconds=total)


def fmt_duration(td: timedelta | float | None) -> str:
    if td is None:
        return "-"
    s = td.total_seconds() if isinstance(td, timedelta) else float(td)
    sign = "-" if s < 0 else ""
    s = abs(s)
    if s < 60:
        return f"{sign}{s:.0f}s"
    if s < 3600:
        m, sec = divmod(int(round(s)), 60)
        return f"{sign}{m}m{sec:02d}s" if sec else f"{sign}{m}m"
    h, rem = divmod(int(round(s)), 3600)
    return f"{sign}{h}h{rem // 60:02d}m"


def parse_timestamp(value, default_tz: tzinfo = UTC) -> datetime:
    """Parse ISO 8601 (with or without offset, "Z" allowed) or epoch seconds/ms.

    Naive timestamps are read in ``default_tz``. Returns an aware UTC datetime.
    """
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        v = float(value)
        return datetime.fromtimestamp(v / 1000 if v > 1e11 else v, UTC)
    else:
        t = str(value).strip()
        if not t:
            raise ValueError("empty timestamp")
        if re.fullmatch(r"\d+(\.\d+)?", t):
            return parse_timestamp(float(t))
        if t[-1] in "zZ":
            t = t[:-1] + "+00:00"
        t = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", t)  # +0000 -> +00:00
        dt = datetime.fromisoformat(t.replace("/", "-"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=default_tz)
    return dt.astimezone(UTC)


def iso(dt: datetime | None) -> str:
    if dt is None:
        return ""
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
