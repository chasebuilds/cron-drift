"""Align actual runs to expected slots and classify what went wrong.

Issue classes:
  missed        an expected slot with no run
  late          matched run started more than ``grace`` after its slot
  early         matched run started more than ``early_tolerance`` before its slot
  extra         a run that belongs to no slot (or a second run for one slot)
  overlapping   a run started while an earlier run of the same job was still going
  long_running  duration far above the job's median (median + k * MAD), or above a hard max
  failed        non-zero exit code or a failure status
  flapping      status flips between success and failure at or above a rate
  silent        the job has expected slots but no runs at all in the window
"""

from __future__ import annotations

import bisect
import statistics
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .jobs import Job
from .runlog import Run
from .timeutil import fmt_duration, iso

KINDS = ("missed", "late", "early", "extra", "overlapping", "long_running", "failed", "flapping", "silent")
SEVERITY = {
    "missed": "bad", "failed": "bad", "silent": "bad", "flapping": "bad",
    "late": "warn", "early": "warn", "extra": "warn", "overlapping": "warn", "long_running": "warn",
}
MAD_SCALE = 1.4826


@dataclass
class Config:
    grace: timedelta = timedelta(minutes=2)
    early_tolerance: timedelta = timedelta(minutes=1)
    late_window: timedelta = timedelta(hours=1)
    early_window: timedelta = timedelta(minutes=15)
    mad_k: float = 5.0
    long_min_ratio: float = 1.5
    min_samples: int = 5
    flap_rate: float = 0.5
    flap_min_runs: int = 6
    flap_window: int = 10


@dataclass
class Issue:
    job: str
    kind: str
    at: datetime | None
    detail: str
    slot: datetime | None = None
    run: Run | None = None

    @property
    def severity(self) -> str:
        return SEVERITY[self.kind]

    def key(self) -> tuple[str, str, datetime | None]:
        return (self.job, self.kind, self.at)

    def to_dict(self) -> dict:
        return {
            "job": self.job, "kind": self.kind, "severity": self.severity, "at": iso(self.at) or None,
            "slot": iso(self.slot) or None, "run_start": iso(self.run.start) if self.run else None,
            "host": self.run.host if self.run else None, "detail": self.detail,
        }


@dataclass
class SlotResult:
    slot: datetime
    state: str              # ok | late | early | missed | failed | pending
    run: Run | None = None
    lag: float | None = None
    timing: str = ""        # ok | late | early | missed | pending (state ignoring failure)

    def __post_init__(self) -> None:
        if not self.timing:
            self.timing = self.state


@dataclass
class JobResult:
    job: Job
    start: datetime
    end: datetime
    slots: list[SlotResult] = field(default_factory=list)
    runs: list[Run] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)
    median: float | None = None
    mad: float | None = None


def _bucket_bounds(slots: list[datetime], i: int, cfg: Config) -> tuple[datetime, datetime]:
    s = slots[i]
    lo = s - cfg.early_window
    hi = s + cfg.late_window
    if i > 0:
        lo = max(lo, slots[i - 1] + (s - slots[i - 1]) / 2)
    if i + 1 < len(slots):
        hi = min(hi, s + (slots[i + 1] - s) / 2)
    return lo, hi


def analyze_job(job: Job, runs: list[Run], start: datetime, end: datetime, cfg: Config | None = None) -> JobResult:
    cfg = cfg or Config()
    grace = job.grace if job.grace is not None else cfg.grace
    slots = job.expected(start - cfg.late_window, end + cfg.early_window)
    runs = sorted((r for r in runs if r.job == job.name), key=lambda r: r.start)
    in_win = [r for r in runs if start <= r.start < end]
    res = JobResult(job, start, end, runs=in_win)

    # 1. assign every run (including ones just outside the window) to a slot bucket
    starts = slots
    assigned: dict[int, list[Run]] = {}
    orphans: list[Run] = []
    for r in runs:
        if not (start - cfg.early_window <= r.start < end + cfg.late_window):
            continue
        j = bisect.bisect_left(starts, r.start)
        cands = [k for k in (j - 1, j) if 0 <= k < len(starts)]
        hit = None
        for k in cands:
            lo, hi = _bucket_bounds(starts, k, cfg)
            if lo <= r.start < hi or (r.start == hi and k + 1 == len(starts)):
                hit = k
                break
        if hit is None:
            orphans.append(r)
        else:
            assigned.setdefault(hit, []).append(r)

    issues: list[Issue] = []
    judged = [i for i, s in enumerate(slots) if start <= s < end]
    silent = bool(judged) and not in_win and any(slots[i] + grace <= end for i in judged)
    for i in judged:
        s = slots[i]
        cands = assigned.get(i, [])
        if not cands:
            if s + grace > end:
                res.slots.append(SlotResult(s, "pending"))
                continue
            res.slots.append(SlotResult(s, "missed"))
            if not silent:
                issues.append(Issue(job.name, "missed", s, f"no run for slot {iso(s)}", slot=s))
            continue
        cands.sort(key=lambda r: abs((r.start - s).total_seconds()))
        best, rest = cands[0], cands[1:]
        lag = (best.start - s).total_seconds()
        state = "ok"
        if lag > grace.total_seconds():
            state = "late"
            issues.append(Issue(job.name, "late", s, f"started {fmt_duration(lag)} after slot (grace {fmt_duration(grace)})", s, best))
        elif lag < -cfg.early_tolerance.total_seconds():
            state = "early"
            issues.append(Issue(job.name, "early", s, f"started {fmt_duration(-lag)} before slot", s, best))
        timing = state
        if best.ok is False:
            state = "failed"
        res.slots.append(SlotResult(s, state, best, lag, timing))
        for r in rest:
            if start <= r.start < end:
                issues.append(Issue(job.name, "extra", r.start, f"second run for slot {iso(s)}", s, r))
    # runs assigned to slots outside the judged range are ignored; orphans in window are extra
    for r in orphans:
        if start <= r.start < end:
            why = "job is disabled" if not job.enabled else "no slot nearby" if slots else "no expected slots"
            issues.append(Issue(job.name, "extra", r.start, f"unexpected run ({why})", run=r))

    if silent:
        n = sum(1 for x in res.slots if x.state == "missed")
        issues.append(Issue(job.name, "silent", None, f"no runs at all; {n} expected slot(s) in window"))

    # 2. overlapping: a run starts while an earlier one is still running
    latest_end: datetime | None = None
    for r in runs:
        if latest_end is not None and r.start < latest_end and start <= r.start < end:
            issues.append(Issue(job.name, "overlapping", r.start, f"started while previous run was busy until {iso(latest_end)}", run=r))
        if r.end is not None and (latest_end is None or r.end > latest_end):
            latest_end = r.end

    # 3. long-running: robust stats over all known durations for this job
    durs = [d for r in runs if (d := r.duration) is not None]
    if len(durs) >= cfg.min_samples:
        med = statistics.median(durs)
        mad = statistics.median(abs(d - med) for d in durs)
        res.median, res.mad = med, mad
        limit = max(med + cfg.mad_k * MAD_SCALE * mad, med * cfg.long_min_ratio)
    else:
        limit = None
    hard = job.max_duration.total_seconds() if job.max_duration else None
    for r in in_win:
        d = r.duration
        if d is None:
            continue
        if hard is not None and d > hard:
            issues.append(Issue(job.name, "long_running", r.start, f"ran {fmt_duration(d)}, over hard max {fmt_duration(hard)}", run=r))
        elif limit is not None and d > limit:
            issues.append(Issue(job.name, "long_running", r.start,
                                f"ran {fmt_duration(d)}; median {fmt_duration(res.median)}, limit {fmt_duration(limit)}", run=r))

    # 4. failed runs
    for r in in_win:
        if r.ok is False:
            code = f"exit {r.exit_code}" if r.exit_code is not None else r.status
            issues.append(Issue(job.name, "failed", r.start, f"run failed ({code})", run=r))

    # 5. flapping: the worst run of `flap_window` consecutive known statuses
    seq = [r.ok for r in in_win if r.ok is not None]
    if len(seq) >= cfg.flap_min_runs:
        w = min(cfg.flap_window, len(seq))
        flips = [1 if a != b else 0 for a, b in zip(seq, seq[1:], strict=False)]
        best = max(sum(flips[i:i + w - 1]) for i in range(len(flips) - w + 2))
        rate = best / (w - 1)
        if rate >= cfg.flap_rate:
            issues.append(Issue(job.name, "flapping", None, f"{best} status flips within {w} consecutive runs ({rate:.0%})"))

    issues.sort(key=lambda x: (x.at or start, KINDS.index(x.kind)))
    res.issues = issues
    return res


def analyze(jobs: list[Job], runs: list[Run], start: datetime, end: datetime, cfg: Config | None = None) -> list[JobResult]:
    by_job: dict[str, list[Run]] = {}
    for r in runs:
        by_job.setdefault(r.job, []).append(r)
    return [analyze_job(j, by_job.get(j.name, []), start, end, cfg) for j in jobs]


def unknown_jobs(jobs: list[Job], runs: list[Run]) -> list[str]:
    known = {j.name for j in jobs}
    return sorted({r.job for r in runs} - known)
