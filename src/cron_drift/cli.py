"""Command line interface: expand, check, slo, explain, demo, eval."""

from __future__ import annotations

import argparse
import csv
import io
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import __version__, cron, report, slo
from .detect import Config, analyze, unknown_jobs
from .jobs import Job, load_jobs
from .runlog import load_logs, write_csv, write_jsonl
from .synth import SCENARIOS, eval_table, generate, run_eval
from .timeutil import iso, parse_duration, parse_timestamp
from .winxml import parse_task_xml


def _ts(s: str) -> datetime:
    try:
        return parse_timestamp(s)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from e


def _dur(s: str) -> timedelta:
    try:
        d = parse_duration(s)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from e
    if d is None:
        raise argparse.ArgumentTypeError("empty duration")
    return d


def _emit(text: str, out: str | None) -> None:
    if out:
        Path(out).write_text(text, encoding="utf-8", newline="\n")
        print(f"wrote {out}", file=sys.stderr)
    else:
        sys.stdout.write(text)


def _config(a: argparse.Namespace) -> Config:
    c = Config()
    for name in ("grace", "early_tolerance", "late_window", "early_window"):
        v = getattr(a, name, None)
        if v is not None:
            setattr(c, name, v)
    if getattr(a, "mad_k", None) is not None:
        c.mad_k = a.mad_k
    if getattr(a, "flap_rate", None) is not None:
        c.flap_rate = a.flap_rate
    return c


def _apply_dst(jobs: list[Job], a: argparse.Namespace) -> None:
    for j in jobs:
        if getattr(a, "dst_gap", None):
            j.gap = a.dst_gap
        if getattr(a, "dst_fold", None):
            j.fold = a.dst_fold


def _window(a: argparse.Namespace, runs) -> tuple[datetime, datetime]:
    start, end = a.start, a.end
    if start is None or end is None:
        if not runs:
            raise SystemExit("error: no runs in the logs; give --start and --end")
        lo = min(r.start for r in runs)
        hi = max(r.start for r in runs)
        if end is None:
            end = (hi + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        if start is None:
            start = max(lo.replace(hour=0, minute=0, second=0, microsecond=0), end - timedelta(days=7))
    if end <= start:
        raise SystemExit("error: --end must be after --start")
    return start, end


def _analysis(a: argparse.Namespace):
    jobs = load_jobs(a.jobs)
    _apply_dst(jobs, a)
    tz = ZoneInfo(a.log_tz) if a.log_tz else UTC
    parsed = load_logs(a.logs, tz)
    for e in parsed.errors[:20]:
        print(f"warning: skipped {e}", file=sys.stderr)
    if len(parsed.errors) > 20:
        print(f"warning: {len(parsed.errors) - 20} more bad rows skipped", file=sys.stderr)
    for name in unknown_jobs(jobs, parsed.runs):
        print(f"warning: runs for unknown job {name!r} ignored", file=sys.stderr)
    for j in jobs:
        for w in (j.task.warnings if j.task else []):
            print(f"warning: {j.name}: {w}", file=sys.stderr)
    start, end = _window(a, parsed.runs)
    cfg = _config(a)
    results = analyze(jobs, parsed.runs, start, end, cfg)
    # trend needs logs that cover the previous window; otherwise it would read as "was silent"
    span = end - start
    covered = parsed.runs and min(r.start for r in parsed.runs) <= start - span + span / 10
    prev = analyze(jobs, parsed.runs, start - span, start, cfg) if covered else None
    slos = slo.compute_all(results, a.target, prev)
    return results, slos, start, end


def cmd_expand(a: argparse.Namespace) -> int:
    end = a.end or a.start + timedelta(days=1)
    if a.cron:
        jobs = [Job(name="expr", tz_name=a.tz, cron_expr=a.cron)]
    elif a.xml:
        jobs = [Job(name=Path(a.xml).stem, tz_name=a.tz, task=parse_task_xml(Path(a.xml).read_bytes(), Path(a.xml).stem))]
    elif a.jobs:
        jobs = load_jobs(a.jobs)
        if a.job:
            jobs = [j for j in jobs if j.name in a.job]
            if not jobs:
                raise SystemExit("error: no job matched --job")
    else:
        raise SystemExit("error: give --cron, --xml or --jobs")
    _apply_dst(jobs, a)
    rows = []
    for j in jobs:
        for t in j.expected(a.start, end):
            rows.append({"job": j.name, "utc": iso(t), "local": t.astimezone(j.tz).isoformat(), "tz": j.tz_name})
    if a.format == "json":
        _emit(json.dumps(rows, indent=2) + "\n", a.out)
    elif a.format == "csv":
        buf = io.StringIO()
        w = csv.DictWriter(buf, ["job", "utc", "local", "tz"], lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
        _emit(buf.getvalue(), a.out)
    else:
        lines = [f"{r['job']:<24} {r['utc']}  ({r['local']} {r['tz']})" for r in rows]
        lines.append(f"{len(rows)} expected run(s) from {iso(a.start)} to {iso(end)}")
        _emit("\n".join(lines) + "\n", a.out)
    return 0


def cmd_check(a: argparse.Namespace) -> int:
    results, slos, start, end = _analysis(a)
    p = report.payload(results, slos, start, end, {"label": "check"})
    fmt = a.format
    text = {
        "text": report.render_text, "json": report.render_json, "csv": report.render_csv,
        "md": report.render_markdown, "html": report.render_html,
    }[fmt](p)
    _emit(text, a.out)
    serious = any(i["severity"] == "bad" for i in p["issues"])
    return 1 if serious and not a.exit_zero else 0


def cmd_slo(a: argparse.Namespace) -> int:
    results, slos, start, end = _analysis(a)
    if a.format == "json":
        _emit(json.dumps([s.to_dict() for s in slos], indent=2) + "\n", a.out)
    elif a.format == "csv":
        rows = [s.to_dict() for s in slos]
        buf = io.StringIO()
        w = csv.DictWriter(buf, list(rows[0].keys()) if rows else ["job"], lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
        _emit(buf.getvalue(), a.out)
    elif a.format == "md":
        p = report.payload(results, slos, start, end)
        _emit(report.render_markdown(p), a.out)
    else:
        head = f"SLO  {iso(start)} -> {iso(end)}  target {a.target * 100:.2f}% of slots on time and successful\n\n"
        _emit(head + report.render_slo_text(slos), a.out)
    return 0


def cmd_explain(a: argparse.Namespace) -> int:
    try:
        sched = cron.parse(a.expr)
    except cron.CronError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    tz = ZoneInfo(a.tz)
    start = a.from_ or datetime.now(UTC)
    print(cron.explain(sched))
    print(f"Time zone: {a.tz}. DST: gap={a.dst_gap or 'skip'}, fold={a.dst_fold or 'twice'}.")
    runs = cron.next_runs(sched, tz, start, a.n, a.dst_gap or "skip", a.dst_fold or "twice")
    if not runs:
        print("No runs in the next six years (the expression may never match, e.g. 30 February).")
    else:
        print(f"Next {len(runs)} run(s) after {iso(start)}:")
        for t in runs:
            loc = t.astimezone(tz)
            print(f"  {loc:%a %Y-%m-%d %H:%M %Z}  ({iso(t)})")
    return 0


def _toml_str(s: str) -> str:
    return json.dumps(s)


def cmd_demo(a: argparse.Namespace) -> int:
    s, e = SCENARIOS[a.scenario]
    sc = generate(a.seed, s, e)
    out = Path(a.out)
    (out / "tasks").mkdir(parents=True, exist_ok=True)
    lines = ["# Synthetic jobs written by `cron-drift demo`. Names and hosts are made up.", ""]
    for d in sc.job_dicts:
        lines.append("[[job]]")
        lines.append(f"name = {_toml_str(d['name'])}")
        if "cron" in d:
            lines.append(f"cron = {_toml_str(d['cron'])}")
        else:
            xml_path = out / "tasks" / f"{d['name']}.xml"
            xml_path.write_text(d["xml_text"], encoding="utf-8", newline="\n")
            lines.append(f"xml = {_toml_str('tasks/' + xml_path.name)}")
        lines.append(f"tz = {_toml_str(d['tz'])}")
        lines.append("")
    (out / "jobs.toml").write_text("\n".join(lines), encoding="utf-8", newline="\n")
    (out / "runs.jsonl").write_text(write_jsonl(sc.runs), encoding="utf-8", newline="\n")
    (out / "runs.csv").write_text(write_csv(sc.runs), encoding="utf-8", newline="\n")

    jobs = load_jobs(out / "jobs.toml")
    results = analyze(jobs, sc.runs, sc.start, sc.end)
    prev = analyze(jobs, sc.runs, sc.prev_start, sc.start)
    slos = slo.compute_all(results, a.target, prev)
    p = report.payload(results, slos, sc.start, sc.end, {"label": f"synthetic demo, seed {a.seed}"})
    (out / "report.html").write_text(report.render_html(p), encoding="utf-8", newline="\n")
    (out / "report.md").write_text(report.render_markdown(p), encoding="utf-8", newline="\n")
    (out / "report.json").write_text(report.render_json(p), encoding="utf-8", newline="\n")
    (out / "issues.csv").write_text(report.render_csv(p), encoding="utf-8", newline="\n")
    print(report.render_text(p) if a.verbose else report.render_text({**p, "issues": []}), end="")
    print()
    print(f"wrote {out / 'jobs.toml'}, {out / 'runs.jsonl'}, {out / 'runs.csv'}")
    print(f"wrote {out / 'report.html'}, report.md, report.json, issues.csv")
    print(f"try: cron-drift check --jobs {out / 'jobs.toml'} --logs {out / 'runs.jsonl'} --start {iso(sc.start)} --end {iso(sc.end)}")
    return 0


def cmd_eval(a: argparse.Namespace) -> int:
    seeds = list(range(1, a.seeds + 1))
    scores, misses = run_eval(seeds, stress=a.stress)
    mode = "stress" if a.stress else "standard"
    print(f"Seeded eval ({mode}): {len(SCENARIOS)} scenarios x {len(seeds)} seeds, synthetic data only.\n")
    print(eval_table(scores))
    if a.show_misses and misses:
        print("\nmisses:")
        for m in misses:
            print("  " + "  ".join(iso(x) if isinstance(x, datetime) else str(x) for x in m))
    return 0


def _dst_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--dst-gap", choices=cron.GAP_POLICIES, help="spring-forward policy (default per job, else skip)")
    p.add_argument("--dst-fold", choices=cron.FOLD_POLICIES, help="fall-back policy (default per job, else twice)")


def _analysis_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--jobs", required=True, help="jobs file (.toml or .json)")
    p.add_argument("--logs", required=True, nargs="+", help="run logs (.csv, .jsonl)")
    p.add_argument("--start", type=_ts, help="window start (default: inferred from logs, at most 7 days)")
    p.add_argument("--end", type=_ts, help="window end, exclusive (default: midnight after the last run)")
    p.add_argument("--log-tz", help="zone for naive log timestamps (default UTC)")
    p.add_argument("--grace", type=_dur, help="late after this (default 2m); a job's own grace wins")
    p.add_argument("--early-tolerance", type=_dur, help="early before this (default 1m)")
    p.add_argument("--late-window", type=_dur, help="furthest a late run still matches its slot (default 1h)")
    p.add_argument("--early-window", type=_dur, help="furthest an early run still matches its slot (default 15m)")
    p.add_argument("--mad-k", type=float, help="long-running if duration > median + k x MAD (default 5)")
    p.add_argument("--flap-rate", type=float, help="flapping if flips / window >= rate (default 0.5)")
    p.add_argument("--target", type=float, default=0.99, help="SLO target as a fraction (default 0.99)")
    p.add_argument("--out", "-o", help="write to a file instead of stdout")
    _dst_args(p)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="cron-drift", description="Scheduled job health from definitions plus run logs.")
    ap.add_argument("--version", action="version", version=f"cron-drift {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("expand", help="list expected run times for a window")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--cron", help="a cron expression")
    g.add_argument("--xml", help="a Task Scheduler XML export")
    g.add_argument("--jobs", help="jobs file (.toml or .json)")
    p.add_argument("--job", action="append", help="only this job (repeatable)")
    p.add_argument("--tz", default="UTC", help="zone for --cron / --xml (default UTC)")
    p.add_argument("--start", type=_ts, required=True)
    p.add_argument("--end", type=_ts, help="default: start + 1 day")
    p.add_argument("--format", choices=("text", "json", "csv"), default="text")
    p.add_argument("--out", "-o")
    _dst_args(p)
    p.set_defaults(func=cmd_expand)

    p = sub.add_parser("check", help="find missed, late, failed... runs")
    _analysis_args(p)
    p.add_argument("--format", choices=("text", "json", "csv", "md", "html"), default="text")
    p.add_argument("--exit-zero", action="store_true", help="exit 0 even when serious issues are found")
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("slo", help="per-job SLO table with error budget and trend")
    _analysis_args(p)
    p.add_argument("--format", choices=("text", "json", "csv", "md"), default="text")
    p.set_defaults(func=cmd_slo)

    p = sub.add_parser("explain", help="a cron expression in plain English plus next runs")
    p.add_argument("expr")
    p.add_argument("--tz", default="UTC")
    p.add_argument("-n", type=int, default=5, help="how many next runs (default 5)")
    p.add_argument("--from", dest="from_", type=_ts, help="start from this time (default now)")
    _dst_args(p)
    p.set_defaults(func=cmd_explain)

    p = sub.add_parser("demo", help="write synthetic jobs, logs and reports to a folder")
    p.add_argument("--out", default="cron-drift-demo")
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--scenario", choices=sorted(SCENARIOS), default="autumn-dst")
    p.add_argument("--target", type=float, default=0.99)
    p.add_argument("--verbose", "-v", action="store_true", help="print every issue")
    p.set_defaults(func=cmd_demo)

    p = sub.add_parser("eval", help="precision and recall per issue class on seeded synthetic data")
    p.add_argument("--seeds", type=int, default=5)
    p.add_argument("--stress", action="store_true", help="plant issues near and past the detection limits")
    p.add_argument("--show-misses", action="store_true")
    p.set_defaults(func=cmd_eval)
    return ap


def main(argv: list[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    try:
        return a.func(a)
    except (ValueError, FileNotFoundError, ZoneInfoNotFoundError, cron.CronError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
