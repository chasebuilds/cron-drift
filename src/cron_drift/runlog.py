"""Tolerant run-log parsing for CSV and JSONL.

Each record needs a job name and a start time. End, exit code, status and
host are optional. Header names are matched loosely (``started_at``,
``start_time`` and ``begin`` all mean start). Bad rows are skipped and
reported, never fatal.
"""

from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, tzinfo
from pathlib import Path

from .timeutil import iso, parse_timestamp

ALIASES = {
    "job": ("job", "job_name", "name", "task", "task_name", "jobname", "unit"),
    "start": ("start", "started", "started_at", "start_time", "starttime", "begin", "ts", "timestamp", "time"),
    "end": ("end", "ended", "ended_at", "end_time", "endtime", "finish", "finished", "finished_at", "stop", "stopped_at"),
    "exit": ("exit", "exit_code", "exitcode", "rc", "return_code", "returncode", "code"),
    "status": ("status", "result", "state", "outcome"),
    "host": ("host", "hostname", "node", "machine", "server"),
    "duration": ("duration", "duration_s", "duration_sec", "elapsed", "elapsed_s", "runtime"),
}
_LOOKUP = {a: k for k, names in ALIASES.items() for a in names}

OK_WORDS = {"success", "succeeded", "ok", "pass", "passed", "complete", "completed", "done", "good", "0"}
FAIL_WORDS = {"fail", "failed", "failure", "error", "errored", "timeout", "timed_out", "killed", "crashed", "aborted", "abort", "bad"}


@dataclass(frozen=True)
class Run:
    job: str
    start: datetime
    end: datetime | None = None
    exit_code: int | None = None
    status: str | None = None
    host: str = ""

    @property
    def ok(self) -> bool | None:
        """True for success, False for failure, None when the log does not say."""
        s = (self.status or "").strip().lower()
        if s in FAIL_WORDS or (self.exit_code is not None and self.exit_code != 0):
            return False
        if s in OK_WORDS or self.exit_code == 0:
            return True
        return None

    @property
    def duration(self) -> float | None:
        if self.end is None:
            return None
        return (self.end - self.start).total_seconds()


@dataclass
class ParseResult:
    runs: list[Run] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def extend(self, other: ParseResult) -> None:
        self.runs += other.runs
        self.errors += other.errors


def _norm_key(k: str) -> str:
    return k.strip().lower().replace(" ", "_").replace("-", "_").lstrip("﻿")


def record_to_run(rec: dict, default_tz: tzinfo = UTC) -> Run:
    vals: dict[str, object] = {}
    for k, v in rec.items():
        if k is None:
            continue
        canon = _LOOKUP.get(_norm_key(str(k)))
        if canon and canon not in vals and v not in (None, ""):
            vals[canon] = v
    if "job" not in vals:
        raise ValueError("no job name")
    if "start" not in vals:
        raise ValueError("no start time")
    start = parse_timestamp(vals["start"], default_tz)
    end = None
    if "end" in vals:
        end = parse_timestamp(vals["end"], default_tz)
    elif "duration" in vals:
        end = start + timedelta(seconds=float(vals["duration"]))
    if end is not None and end < start:
        raise ValueError("end is before start")
    exit_code = None
    if "exit" in vals:
        e = str(vals["exit"]).strip()
        try:
            exit_code = int(float(e))
        except ValueError:
            if "status" not in vals:
                vals["status"] = e
    status = str(vals["status"]).strip() if "status" in vals else None
    return Run(str(vals["job"]).strip(), start, end, exit_code, status, str(vals.get("host", "")).strip())


def parse_csv_text(text: str, default_tz: tzinfo = UTC, source: str = "csv") -> ParseResult:
    res = ParseResult()
    text = text.lstrip("﻿")
    lines = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    if not lines:
        return res
    sample = "\n".join(lines[:20])
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO("\n".join(lines)), dialect=dialect)
    for i, row in enumerate(reader, start=2):
        try:
            res.runs.append(record_to_run(row, default_tz))
        except (ValueError, TypeError) as e:
            res.errors.append(f"{source}:{i}: {e}")
    return res


def parse_jsonl_text(text: str, default_tz: tzinfo = UTC, source: str = "jsonl") -> ParseResult:
    res = ParseResult()
    text = text.lstrip("﻿")
    stripped = text.strip()
    if stripped.startswith("["):
        try:
            items = json.loads(stripped)
        except json.JSONDecodeError as e:
            res.errors.append(f"{source}: bad JSON array: {e}")
            return res
        for i, obj in enumerate(items, start=1):
            try:
                res.runs.append(record_to_run(obj, default_tz))
            except (ValueError, TypeError, AttributeError) as e:
                res.errors.append(f"{source}[{i}]: {e}")
        return res
    for i, line in enumerate(text.splitlines(), start=1):
        s = line.strip()
        if not s or s.startswith("#") or s.startswith("//"):
            continue
        try:
            obj = json.loads(s)
            if not isinstance(obj, dict):
                raise ValueError("line is not a JSON object")
            res.runs.append(record_to_run(obj, default_tz))
        except (ValueError, TypeError) as e:
            res.errors.append(f"{source}:{i}: {e}")
    return res


def parse_log_text(text: str, default_tz: tzinfo = UTC, source: str = "log", fmt: str | None = None) -> ParseResult:
    if fmt is None:
        first = text.lstrip("﻿").lstrip()[:1]
        fmt = "jsonl" if first in ("{", "[") else "csv"
    if fmt == "jsonl":
        return parse_jsonl_text(text, default_tz, source)
    return parse_csv_text(text, default_tz, source)


def load_logs(paths: list[str | Path], default_tz: tzinfo = UTC) -> ParseResult:
    res = ParseResult()
    for p in paths:
        p = Path(p)
        text = p.read_bytes().decode("utf-8-sig", errors="replace")
        ext = p.suffix.lower()
        fmt = "jsonl" if ext in (".jsonl", ".ndjson", ".json") else "csv" if ext in (".csv", ".tsv") else None
        res.extend(parse_log_text(text, default_tz, p.name, fmt))
    return res


def write_jsonl(runs: list[Run]) -> str:
    out = []
    for r in runs:
        d = {"job": r.job, "start": iso(r.start), "end": iso(r.end) or None, "exit_code": r.exit_code, "host": r.host}
        if r.status:
            d["status"] = r.status
        out.append(json.dumps(d))
    return "\n".join(out) + "\n"


def write_csv(runs: list[Run]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["job", "start", "end", "exit_code", "status", "host"])
    for r in runs:
        w.writerow([r.job, iso(r.start), iso(r.end), "" if r.exit_code is None else r.exit_code, r.status or "", r.host])
    return buf.getvalue()
