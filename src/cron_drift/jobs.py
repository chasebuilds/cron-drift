"""Job definitions: a name, a schedule (cron or Task Scheduler XML) and a zone."""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass, field
from datetime import datetime, timedelta, tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo

from . import cron
from .timeutil import parse_duration
from .winxml import TaskDef, parse_task_xml


@dataclass
class Job:
    name: str
    tz_name: str = "UTC"
    cron_expr: str | None = None
    task: TaskDef | None = None
    grace: timedelta | None = None
    max_duration: timedelta | None = None
    gap: str = "skip"
    fold: str = "twice"
    source: str = ""
    _sched: cron.CronSchedule | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if (self.cron_expr is None) == (self.task is None):
            raise ValueError(f"job {self.name!r}: give exactly one of cron or xml")
        if self.cron_expr is not None:
            self._sched = cron.parse(self.cron_expr)
        if self.gap not in cron.GAP_POLICIES or self.fold not in cron.FOLD_POLICIES:
            raise ValueError(f"job {self.name!r}: bad dst policy")
        ZoneInfo(self.tz_name)  # fail early on an unknown zone

    @property
    def tz(self) -> tzinfo:
        return ZoneInfo(self.tz_name)

    @property
    def enabled(self) -> bool:
        return self.task.enabled if self.task else True

    @property
    def schedule_text(self) -> str:
        return self.cron_expr if self.cron_expr is not None else f"xml: {self.task.describe()}"

    def expected(self, start: datetime, end: datetime) -> list[datetime]:
        if self._sched is not None:
            return cron.expand(self._sched, self.tz, start, end, self.gap, self.fold)
        return self.task.occurrences(self.tz, start, end, self.gap, self.fold)


def job_from_dict(d: dict, base: Path | None = None) -> Job:
    task = None
    if "xml" in d:
        p = Path(d["xml"])
        if base is not None and not p.is_absolute():
            p = base / p
        task = parse_task_xml(p.read_bytes(), name=d.get("name", p.stem))
    elif "xml_text" in d:
        task = parse_task_xml(d["xml_text"], name=d.get("name", "task"))
    name = d.get("name") or (task.name if task else None)
    if not name:
        raise ValueError("every job needs a name")
    return Job(
        name=name,
        tz_name=d.get("tz", d.get("timezone", "UTC")),
        cron_expr=d.get("cron"),
        task=task,
        grace=parse_duration(d.get("grace")),
        max_duration=parse_duration(d.get("max_duration")),
        gap=d.get("dst_gap", "skip"),
        fold=d.get("dst_fold", "twice"),
        source=str(d.get("xml", "")),
    )


def load_jobs(path: str | Path) -> list[Job]:
    """Load jobs from a TOML file (``[[job]]`` tables) or JSON (a list or {"jobs": [...]})."""
    p = Path(path)
    raw = p.read_bytes()
    if p.suffix.lower() == ".toml":
        data = tomllib.loads(raw.decode("utf-8-sig"))
        items = data.get("job", data.get("jobs", []))
    else:
        data = json.loads(raw.decode("utf-8-sig"))
        items = data["jobs"] if isinstance(data, dict) else data
    jobs = [job_from_dict(d, p.parent) for d in items]
    names = [j.name for j in jobs]
    dup = {n for n in names if names.count(n) > 1}
    if dup:
        raise ValueError(f"duplicate job names: {sorted(dup)}")
    return jobs
