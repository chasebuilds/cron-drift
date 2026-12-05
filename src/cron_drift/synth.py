"""Seeded synthetic jobs and run logs with planted issues, plus a scorer.

Everything here is made up: job names, hosts (*.example) and timings.
The generator plants each issue class on its own job, adds clean jobs and
hard negatives (jitter inside grace, DST fall-back double runs, a DST
spring-forward gap, a disabled task), and records what it planted as
ground truth keyed exactly like detector issues: (job, kind, time).
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from .detect import KINDS, Config, Issue, analyze
from .jobs import Job, job_from_dict
from .runlog import Run

TRUTH_KINDS = KINDS


def _xml(trigger: str, enabled: bool = True) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>Synthetic task for cron-drift demos.</Description></RegistrationInfo>
  <Triggers>
{trigger}
  </Triggers>
  <Settings><Enabled>{'true' if enabled else 'false'}</Enabled></Settings>
  <Actions><Exec><Command>synthetic.exe</Command></Exec></Actions>
</Task>
"""


XML_DAILY_REPEAT = _xml("""    <CalendarTrigger>
      <StartBoundary>2026-01-01T07:00:00</StartBoundary>
      <Enabled>true</Enabled>
      <Repetition><Interval>PT4H</Interval><Duration>PT12H</Duration></Repetition>
      <ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay>
    </CalendarTrigger>""")

XML_WEEKLY = _xml("""    <CalendarTrigger>
      <StartBoundary>2026-01-05T22:00:00</StartBoundary>
      <ScheduleByWeek>
        <WeeksInterval>1</WeeksInterval>
        <DaysOfWeek><Monday /><Tuesday /><Thursday /></DaysOfWeek>
      </ScheduleByWeek>
    </CalendarTrigger>""")

XML_DISABLED = _xml("""    <CalendarTrigger>
      <StartBoundary>2026-01-01T03:00:00</StartBoundary>
      <ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay>
    </CalendarTrigger>""", enabled=False)

# name, definition, typical duration range (s), plant
JOB_SPECS: list[tuple[dict, tuple[int, int], str]] = [
    ({"name": "etl-orders", "cron": "*/30 * * * *", "tz": "UTC"}, (60, 140), "missed"),
    ({"name": "report-sales", "cron": "0 */2 * * *", "tz": "America/New_York"}, (150, 210), "late"),
    ({"name": "warm-cache", "cron": "30 6 * * 1-5", "tz": "Europe/Berlin"}, (40, 80), "early"),
    ({"name": "invoice-sync", "cron": "0 9 * * *", "tz": "America/Chicago"}, (90, 150), "extra"),
    ({"name": "thumbs-resize", "cron": "*/10 * * * *", "tz": "UTC"}, (240, 480), "overlapping"),
    ({"name": "db-vacuum", "cron": "45 * * * *", "tz": "UTC"}, (100, 140), "long_running"),
    ({"name": "send-digest", "cron": "5 */4 * * *", "tz": "Asia/Tokyo"}, (30, 60), "failed"),
    ({"name": "api-probe", "cron": "*/15 * * * *", "tz": "UTC"}, (5, 15), "flapping"),
    ({"name": "cert-renew-check", "cron": "0 3 * * *", "tz": "UTC"}, (20, 40), "silent"),
    ({"name": "win-weekly-export", "xml_text": XML_WEEKLY, "tz": "Europe/Paris"}, (300, 420), "missed"),
    # clean jobs and hard negatives
    ({"name": "heartbeat", "cron": "*/5 * * * *", "tz": "UTC"}, (2, 6), "jitter"),
    ({"name": "nightly-backup-ny", "cron": "30 1 * * *", "tz": "America/New_York"}, (900, 1300), "clean"),
    ({"name": "ledger-close", "cron": "30 2 * * *", "tz": "America/New_York"}, (200, 260), "clean"),
    ({"name": "rollup-london", "cron": "0 * * * *", "tz": "Europe/London"}, (50, 90), "clean"),
    ({"name": "month-end-close", "cron": "0 23 L * *", "tz": "UTC"}, (600, 800), "clean"),
    ({"name": "win-report-daily", "xml_text": XML_DAILY_REPEAT, "tz": "America/Los_Angeles"}, (120, 200), "clean"),
    ({"name": "win-legacy-sync", "xml_text": XML_DISABLED, "tz": "UTC"}, (60, 90), "clean"),
    ({"name": "noisy-durations", "cron": "20 */3 * * *", "tz": "UTC"}, (30, 300), "clean"),
]

HOSTS = ["batch-01.example", "batch-02.example", "worker-a.example", "worker-b.example", "win-sched-01.example"]

SCENARIOS = {
    "autumn-dst": (datetime(2026, 10, 24, tzinfo=UTC), datetime(2026, 11, 7, tzinfo=UTC)),
    "spring-dst": (datetime(2026, 3, 2, tzinfo=UTC), datetime(2026, 3, 16, tzinfo=UTC)),
}


@dataclass
class Scenario:
    jobs: list[Job]
    runs: list[Run]
    truth: set[tuple[str, str, datetime | None]]
    start: datetime
    end: datetime
    job_dicts: list[dict] = field(default_factory=list)

    @property
    def prev_start(self) -> datetime:
        return self.start - (self.end - self.start)


def _sec(x: float) -> timedelta:
    return timedelta(seconds=int(round(x)))


def generate(seed: int = 7, start: datetime | None = None, end: datetime | None = None, stress: bool = False) -> Scenario:
    """Build one scenario. ``stress`` plants issues near and past the detector's limits."""
    rng = random.Random(seed)
    start = start or SCENARIOS["autumn-dst"][0]
    end = end or SCENARIOS["autumn-dst"][1]
    hist = start - (end - start)
    jobs: list[Job] = []
    runs: list[Run] = []
    truth: set[tuple[str, str, datetime | None]] = set()
    dicts: list[dict] = []

    for spec, (dlo, dhi), plant in JOB_SPECS:
        job = job_from_dict(spec)
        jobs.append(job)
        dicts.append(spec)
        host = rng.choice(HOSTS)
        slots = job.expected(hist, end)
        rows = []
        for s in slots:
            jit = rng.uniform(-50, 110) if plant == "jitter" else rng.uniform(0, 45)
            st = s + _sec(jit)
            rows.append({"slot": s, "start": st, "dur": rng.uniform(dlo, dhi), "exit": 0, "keep": True})
        cur = [i for i, r in enumerate(rows) if start + timedelta(hours=2) <= r["slot"] <= end - timedelta(hours=2)]
        extra_rows = []

        def pick(k: int, spacing: int = 1, cur: list[int] = cur) -> list[int]:
            chosen: list[int] = []
            pool = cur[1:-1]
            rng.shuffle(pool)
            for i in pool:
                if all(abs(i - c) >= spacing for c in chosen):
                    chosen.append(i)
                if len(chosen) == k:
                    break
            return sorted(chosen)

        if plant == "missed":
            for i in pick(2 if job.task else 3, spacing=2):
                rows[i]["keep"] = False
                truth.add((job.name, "missed", rows[i]["slot"]))
        elif plant == "late":
            for i in pick(3, spacing=2):
                rows[i]["start"] = rows[i]["slot"] + _sec(rng.uniform(150, 75 * 60) if stress else rng.uniform(8 * 60, 45 * 60))
                truth.add((job.name, "late", rows[i]["slot"]))
        elif plant == "early":
            for i in pick(2, spacing=2):
                rows[i]["start"] = rows[i]["slot"] - _sec(rng.uniform(90, 20 * 60) if stress else rng.uniform(4 * 60, 12 * 60))
                truth.add((job.name, "early", rows[i]["slot"]))
        elif plant == "extra":
            for i in pick(3, spacing=2):
                st = rows[i]["slot"] + _sec(rng.uniform(3 * 3600, 8 * 3600))
                extra_rows.append({"slot": None, "start": st, "dur": rng.uniform(dlo, dhi), "exit": 0, "keep": True})
                truth.add((job.name, "extra", st))
        elif plant == "overlapping":
            for i in pick(3, spacing=4):
                gap = (rows[i + 1]["start"] - rows[i]["start"]).total_seconds()
                rows[i]["dur"] = gap + (rng.uniform(1, 30) if stress else rng.uniform(40, 100))
                truth.add((job.name, "overlapping", rows[i + 1]["start"]))
        elif plant == "long_running":
            for i in pick(3, spacing=3):
                rows[i]["dur"] = rng.uniform(130, 600) if stress else rng.uniform(1500, 2400)
                truth.add((job.name, "long_running", rows[i]["start"]))
        elif plant == "failed":
            for i in pick(3, spacing=12):
                rows[i]["exit"] = rng.choice([1, 2, 137])
                truth.add((job.name, "failed", rows[i]["start"]))
        elif plant == "flapping":
            i0 = rng.choice(cur[1:-13])
            for k in range(12):
                if k % 2 == 0:
                    rows[i0 + k]["exit"] = 1
                    truth.add((job.name, "failed", rows[i0 + k]["start"]))
            truth.add((job.name, "flapping", None))
        elif plant == "silent":
            for r in rows:
                if r["slot"] >= start:
                    r["keep"] = False
            truth.add((job.name, "silent", None))

        for r in rows + extra_rows:
            if not r["keep"]:
                continue
            st = r["start"]
            runs.append(Run(job.name, st, st + _sec(r["dur"]), r["exit"], None, host))

    runs.sort(key=lambda r: (r.start, r.job))
    return Scenario(jobs, runs, truth, start, end, dicts)


@dataclass
class ClassScore:
    kind: str
    planted: int = 0
    detected: int = 0
    tp: int = 0

    @property
    def fp(self) -> int:
        return self.detected - self.tp

    @property
    def fn(self) -> int:
        return self.planted - self.tp

    @property
    def precision(self) -> float | None:
        return self.tp / self.detected if self.detected else None

    @property
    def recall(self) -> float | None:
        return self.tp / self.planted if self.planted else None


def score(truth: set, issues: list[Issue], scores: dict[str, ClassScore] | None = None) -> dict[str, ClassScore]:
    scores = scores if scores is not None else {k: ClassScore(k) for k in TRUTH_KINDS}
    found = {i.key() for i in issues}
    for k in TRUTH_KINDS:
        t = {x for x in truth if x[1] == k}
        f = {x for x in found if x[1] == k}
        sc = scores[k]
        sc.planted += len(t)
        sc.detected += len(f)
        sc.tp += len(t & f)
    return scores


def run_eval(seeds: list[int] | None = None, cfg: Config | None = None, stress: bool = False) -> tuple[dict[str, ClassScore], list[tuple]]:
    seeds = seeds or [1, 2, 3, 4, 5]
    scores = {k: ClassScore(k) for k in TRUTH_KINDS}
    misses: list[tuple] = []
    for name, (s, e) in SCENARIOS.items():
        for seed in seeds:
            sc = generate(seed, s, e, stress)
            results = analyze(sc.jobs, sc.runs, s, e, cfg)
            issues = [i for r in results for i in r.issues]
            score(sc.truth, issues, scores)
            found = {i.key() for i in issues}
            misses += [(name, seed, "FN", *t) for t in sorted(sc.truth - found, key=str)]
            misses += [(name, seed, "FP", *t) for t in sorted(found - sc.truth, key=str)]
    return scores, misses


def eval_table(scores: dict[str, ClassScore]) -> str:
    def f(x):
        return "-" if x is None else f"{x:.2f}"
    lines = ["| class | planted | detected | TP | FP | FN | precision | recall |", "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for k in TRUTH_KINDS:
        s = scores[k]
        lines.append(f"| {k} | {s.planted} | {s.detected} | {s.tp} | {s.fp} | {s.fn} | {f(s.precision)} | {f(s.recall)} |")
    return "\n".join(lines)
