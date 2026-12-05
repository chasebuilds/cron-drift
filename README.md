# cron-drift

Scheduled job health from job definitions plus run logs. Give it cron expressions or Windows Task Scheduler XML exports, and a CSV or JSONL log of what actually ran. It works out which runs were expected, lines the real runs up against them, and reports what went wrong: missed, late, early, extra, overlapping, long-running, failed, flapping and silent jobs. It also gives per-job SLO numbers with an error budget and a trend against the previous window.

This is a portfolio project by chasebuilds. It is not affiliated with any monitoring vendor or scheduler project. It has only been run on synthetic data (see [Evaluation and limits](#evaluation-and-limits)).

Sibling project: [cron-cal](https://github.com/chasebuilds/cron-cal) lints schedule expressions. cron-drift does not lint; it checks run logs against schedules.

![Overview, light theme](docs/overview-light.png)

| Dark theme | Issues view |
|---|---|
| ![Overview, dark theme](docs/overview-dark.png) | ![Issues view](docs/issues.png) |

![SLO view, dark theme](docs/slo-dark.png)

The example report is [docs/example-report.html](docs/example-report.html): one self-contained file, no external fonts or scripts, light and dark themes with a toggle, and no animation when the system asks for reduced motion.

## Install

```
pip install -e ".[dev]"
```

Python 3.11 or newer. The only run-time dependency is `tzdata`, and only on Windows: Python's `zoneinfo` reads the operating system's IANA time zone database, Windows does not ship one, and the `zoneinfo` docs recommend depending on `tzdata` for that case. Linux and macOS use the system database.

PyPI name check: `https://pypi.org/pypi/cron-drift/json` returned 404 on 2026-12-05, so the distribution name is `cron-drift`. Nothing has been published.

## Quick start

```
cron-drift demo --out cron-drift-demo     # synthetic jobs, logs and reports
cron-drift check --jobs examples/jobs.toml --logs examples/runs.csv \
    --start 2026-11-01T00:00:00Z --end 2026-11-02T00:00:00Z
```

```
cron-drift check  2026-11-01T00:00:00Z -> 2026-11-02T00:00:00Z

issues: missed 1, late 1, long_running 1, failed 1

OK backup  slots    2  runs    2  clean
!! report  slots    4  runs    3  missed 1, late 1
!! export  slots    4  runs    4  long_running 1, failed 1

details:
  2026-11-01T06:00:00Z  report  late          started 14m05s after slot (grace 5m)
  2026-11-01T18:00:00Z  report  missed        no run for slot 2026-11-01T18:00:00Z
  2026-11-01T19:00:18Z  export  long_running  ran 23m43s, over hard max 15m
  2026-11-01T19:00:18Z  export  failed        run failed (exit 1)
```

`backup` runs at 01:30 New York time, and 1 November 2026 is the fall-back night, so 01:30 happened twice. Two runs that night are expected, not flagged.

## Commands

| Command | What it does |
|---|---|
| `expand` | Expected run times for a window, from `--cron`, `--xml` or a `--jobs` file. Text, JSON or CSV. |
| `check` | Matches runs to slots and lists issues. Text, JSON, CSV, Markdown or HTML (`--format html -o report.html`). Exits 1 when a serious issue (missed, failed, flapping, silent) is found, unless `--exit-zero`. |
| `slo` | Per-job on-time %, success %, p50/p95 duration, error budget for `--target` (default 0.99), trend against the previous window. |
| `explain` | A cron expression in plain English plus the next N runs in a zone. |
| `demo` | Writes a synthetic jobs file, Task Scheduler XML, logs and all report formats to a folder. |
| `eval` | Precision and recall per issue class on seeded synthetic data (`--stress` for the hard version). |

```
$ cron-drift explain "0 9 * * 1-5" --tz Europe/London -n 3 --from 2026-12-04T12:00:00Z
At 09:00, on Monday through Friday.
Time zone: Europe/London. DST: gap=skip, fold=twice.
Next 3 run(s) after 2026-12-04T12:00:00Z:
  Mon 2026-12-07 09:00 GMT  (2026-12-07T09:00:00Z)
  Tue 2026-12-08 09:00 GMT  (2026-12-08T09:00:00Z)
  Wed 2026-12-09 09:00 GMT  (2026-12-09T09:00:00Z)
```

Window: `--start` and `--end` (end exclusive). Without them, the window is the last 7 days of the log, ending at the midnight after the last run.

## Inputs

### Jobs file (TOML or JSON)

```toml
[[job]]
name = "report"
cron = "0 */6 * * *"
tz = "UTC"
grace = "5m"            # optional, overrides --grace for this job
max_duration = "15m"    # optional hard limit for long_running
dst_gap = "skip"        # optional: skip | shift
dst_fold = "twice"      # optional: twice | once

[[job]]
name = "export"
xml = "tasks/export.xml"   # Task Scheduler export, path relative to this file
tz = "America/Los_Angeles"
```

JSON takes a list of the same objects, or `{"jobs": [...]}`. Durations accept `90`, `90s`, `5m`, `1h30m`, `2d` or ISO 8601 (`PT15M`).

### Cron expressions

Five fields (minute, hour, day of month, month, day of week) with `*`, lists, ranges, steps, month and day names (case-insensitive) and `7` as Sunday. Nicknames: `@yearly`, `@annually`, `@monthly`, `@weekly`, `@daily`, `@midnight`, `@hourly`. `@reboot` is rejected because it has no clock time.

Day matching follows Vixie cron and crontab(5): when both day fields are restricted, a day matches if **either** matches (`30 4 1,15 * 5` runs on the 1st, the 15th and every Friday). A field that starts with `*` counts as unrestricted for that rule, so `0 0 */2 * 1` means odd days that are also Mondays. That is how Vixie cron and cronie check the flag; it surprises people, and `explain` says "both must match" when it applies.

Optional extensions (not in Vixie cron; Quartz-style): `L` (last day of month), `LW` (last weekday), `15W` (weekday nearest the 15th, never leaving the month), `5L` (last Friday) and `5#3` (third Friday). Not supported: `?`, years, seconds, and the `~` random syntax.

### Task Scheduler XML

`TimeTrigger` and `CalendarTrigger` with `ScheduleByDay` (`DaysInterval`), `ScheduleByWeek` (`WeeksInterval`, `DaysOfWeek`), `ScheduleByMonth` (`DaysOfMonth` including `Last`, `Months`), plus `StartBoundary`, `EndBoundary`, the trigger `Enabled` flag, the task's `Settings/Enabled` and `Repetition` (`Interval`, `Duration`; no duration means indefinitely). Exports in UTF-16 with a byte order mark parse as-is. Boot, logon, event and idle triggers and `ScheduleByMonthDayOfWeek` have no fixed clock time here and are reported as warnings. A disabled task expects nothing, so any run it logs is `extra`.

Assumptions not checked against a live Task Scheduler: a `StartBoundary` without an offset is wall-clock time in the job's zone (with an offset it is pinned to that offset and ignores DST); repetition counts elapsed time and the end of the duration is inclusive (the schema page's example: interval 1 minute, duration 4 minutes, five launches); `WeeksInterval` counts 7-day blocks from the Sunday on or before the start date.

### Run logs (CSV or JSONL)

One record per run: job, start, and optionally end (or duration), exit code, status, host. Header names are matched loosely (`job`/`name`/`task`, `start`/`started_at`/`timestamp`, `end`/`finished`, `exit_code`/`rc`, `status`/`result`, `host`/`hostname`). CSV delimiter is sniffed (comma, semicolon, tab, pipe); a byte order mark is ignored. Timestamps can be ISO 8601 with or without an offset, or epoch seconds or milliseconds; naive ones are read in `--log-tz` (default UTC). JSONL may contain blank lines and `#` comments, or be a single JSON array. Bad rows are skipped and counted on stderr; runs for jobs not in the jobs file are ignored with a warning.

A run fails when the exit code is non-zero or the status is a failure word (`failed`, `error`, `timeout`, `killed` ...). A run with neither is "unknown" and counts as neither success nor failure.

## How matching works

1. Each job's schedule is expanded into expected slots in its own time zone.
2. Each run goes to the nearest slot. A slot's window reaches back at most `--early-window` (15m) and forward at most `--late-window` (1h), and never past halfway to the neighbouring slot.
3. The run closest to the slot is the match. Its lag decides `late` (more than `--grace`, default 2m) or `early` (more than `--early-tolerance` before, default 1m).
4. Other runs in the same window, and runs that land in no window, are `extra`.
5. Slots with no run are `missed`, unless the job had no runs at all in the window, which is one `silent` issue instead. Slots less than the grace period before the window end are `pending`, not missed.
6. `overlapping`: a run starts before an earlier run of the same job has ended.
7. `long_running`: duration above max(median + k x 1.4826 x MAD, 1.5 x median) over the job's known durations (k = `--mad-k`, default 5; at least 5 samples), or above the job's `max_duration`.
8. `failed`: each failing run. `flapping`: in some stretch of 10 consecutive runs, the status flips at least `--flap-rate` (0.5) of the time.

### Daylight saving time

Expansion walks wall-clock times in the job's zone and converts each to UTC with `zoneinfo`.

- **Spring forward (`dst_gap`)**: a wall time that does not exist (02:30 on 8 March 2026 in New York) is **skipped** by default. crontab(5) says such non-existent times never match. `shift` runs it at the old offset instead, which lands an hour later (03:30); if that collides with an existing slot, the two merge.
- **Fall back (`dst_fold`)**: a wall time that happens twice (01:30 on 1 November 2026 in New York) expects **two runs** by default, one at each offset. crontab(5) says jobs in a repeated time run twice. `once` expects only the first.

The defaults match the crontab(5) text. Real cron daemons differ here (some have special handling for small clock changes), so set the policy per job to match the scheduler you run. Task Scheduler jobs use the same policy; how Windows itself behaves in the gap and the repeat was not verified.

### SLO numbers

- on-time % = slots whose matched run started inside the grace and early tolerance / judged slots
- success % = successful runs / runs with a known outcome
- a good slot is on time and not failed; error budget burn = (bad slots / slots) / (1 - target); "55% left" while burn is below 1, "3.0x burn" after
- p50 and p95 duration use linear interpolation between ranks
- trend = on-time % minus the same number for the previous window of the same length, only when the logs reach back that far

## Evaluation and limits

`cron-drift eval` generates 18 synthetic jobs (10 with one planted issue class each, 8 clean or hard negatives) over two 14-day windows, one around the autumn DST changes and one around the US spring change, for 5 seeds. The ground truth is keyed the same way as issues (job, class, slot or run start), so a detection counts only if it names the exact slot or run.

Hard negatives: start jitter from 50 s early to 110 s late (inside the defaults), a daily 01:30 New York job that runs twice on the fall-back night, a 02:30 New York job with no run on the spring-forward day, an hourly London job across the London fall-back, a `L` month-end job, a Task Scheduler job with repetition, a disabled Task Scheduler job, and a job with wide but normal duration spread.

Standard plants (clear cases):

| class | planted | detected | TP | FP | FN | precision | recall |
|---|---:|---:|---:|---:|---:|---:|---:|
| missed | 50 | 50 | 50 | 0 | 0 | 1.00 | 1.00 |
| late | 30 | 30 | 30 | 0 | 0 | 1.00 | 1.00 |
| early | 20 | 20 | 20 | 0 | 0 | 1.00 | 1.00 |
| extra | 30 | 30 | 30 | 0 | 0 | 1.00 | 1.00 |
| overlapping | 30 | 30 | 30 | 0 | 0 | 1.00 | 1.00 |
| long_running | 30 | 30 | 30 | 0 | 0 | 1.00 | 1.00 |
| failed | 90 | 90 | 90 | 0 | 0 | 1.00 | 1.00 |
| flapping | 10 | 10 | 10 | 0 | 0 | 1.00 | 1.00 |
| silent | 10 | 10 | 10 | 0 | 0 | 1.00 | 1.00 |

Stress plants (`--stress`: late up to 75 min, early up to 20 min, long runs from 1.1x the median, overlaps by 1 to 30 s):

| class | planted | detected | TP | FP | FN | precision | recall |
|---|---:|---:|---:|---:|---:|---:|---:|
| missed | 50 | 57 | 50 | 7 | 0 | 0.88 | 1.00 |
| late | 30 | 24 | 24 | 0 | 6 | 1.00 | 0.80 |
| early | 20 | 19 | 19 | 0 | 1 | 1.00 | 0.95 |
| extra | 30 | 37 | 30 | 7 | 0 | 0.81 | 1.00 |
| overlapping | 30 | 30 | 30 | 0 | 0 | 1.00 | 1.00 |
| long_running | 30 | 28 | 28 | 0 | 2 | 1.00 | 0.93 |
| failed | 90 | 90 | 90 | 0 | 0 | 1.00 | 1.00 |
| flapping | 10 | 10 | 10 | 0 | 0 | 1.00 | 1.00 |
| silent | 10 | 10 | 10 | 0 | 0 | 1.00 | 1.00 |

The stress misses are by design: a run more than an hour late (or 15 minutes early) leaves its slot's window, so it shows up as a missed slot plus an extra run instead of a late or early one. Long runs only slightly above the median fall under the MAD limit.

Read these numbers with care:

- **One author wrote both the detector and the generator.** The plants match the detector's own idea of each class, so the standard table mostly shows that the code does what it was written to do. It is not evidence of accuracy on real systems.
- **It has never been run on real job logs.** Real logs have clock skew, retries, manual reruns, partial lines, time zones written in odd ways and schedules that change mid-window. None of that is modelled.
- The generator uses the same expansion code as the detector to place runs, so an expansion bug would cancel out in the eval. Expansion is tested separately against hand-worked dates (DOM/DOW rules, month ends, leap days, DST in New York, London and Sydney, the Task Scheduler repetition example).
- Matching is greedy per slot. For jobs that run every few minutes, a run late by more than half the interval is assigned to the next slot as early.
- `flapping` and `silent` are job-level, so their counts are small.

## Sources

Pages read while building this:

- crontab(5) man page: https://man7.org/linux/man-pages/man5/crontab.5.html (fields, names, ranges and steps, the day-of-month / day-of-week OR rule, nicknames, DST behaviour)
- Python `zoneinfo` docs: https://docs.python.org/3/library/zoneinfo.html (`fold`, the `tzdata` fallback on Windows)
- Microsoft Learn, Task Scheduler schema:
  - CalendarTrigger: https://learn.microsoft.com/en-us/windows/win32/taskschd/taskschedulerschema-calendartrigger-triggergroup-element
  - Repetition: https://learn.microsoft.com/en-us/windows/win32/taskschd/taskschedulerschema-repetition-triggerbasetype-element
  - Daily trigger example: https://learn.microsoft.com/en-us/windows/win32/taskschd/daily-trigger-example--xml-
  - weeklyScheduleType: https://learn.microsoft.com/en-us/windows/win32/taskschd/taskschedulerschema-weeklyscheduletype-complextype
  - daysOfWeekType: https://learn.microsoft.com/en-us/windows/win32/taskschd/taskschedulerschema-daysofweektype-complextype
  - monthlyScheduleType: https://learn.microsoft.com/en-us/windows/win32/taskschd/taskschedulerschema-monthlyscheduletype-complextype
  - daysOfMonthType: https://learn.microsoft.com/en-us/windows/win32/taskschd/taskschedulerschema-daysofmonthtype-complextype
  - dayOfMonthType: https://learn.microsoft.com/en-us/windows/win32/taskschd/taskschedulerschema-dayofmonthtype-simpletype
  - monthsType: https://learn.microsoft.com/en-us/windows/win32/taskschd/taskschedulerschema-monthstype-complextype

## Development

```
pip install -e ".[dev]"
ruff check .
pytest -q
```

CI runs ruff and pytest on Ubuntu and Windows with Python 3.11 and 3.14. All data in the repo, tests and demo is synthetic: made-up job names and `*.example` hosts.

## Related projects

- [cron-cal](https://github.com/chasebuilds/cron-cal): schedule linter and calendar for cron and systemd timers
- [sla-calc](https://github.com/chasebuilds/sla-calc): offline support ticket SLA engine
- [oncall-rot](https://github.com/chasebuilds/oncall-rot): on-call rotation planner with fairness balancing

## License

MIT, see [LICENSE](LICENSE).
