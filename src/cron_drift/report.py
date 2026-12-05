"""Render results as text, JSON, CSV, Markdown or a self-contained HTML report."""

from __future__ import annotations

import csv
import io
import json
from collections import Counter
from datetime import datetime

from .detect import KINDS, JobResult
from .slo import Slo
from .timeutil import fmt_duration, iso

LEVEL = {"ok": 1, "pending": 0, "late": 2, "early": 2, "missed": 3, "failed": 3}
RUN_WARN = ("extra", "overlapping", "long_running")


def _pct(x: float | None) -> str:
    return "-" if x is None else f"{x:.1f}%"


def budget_text(left: float | None, burn: float | None) -> str:
    """"55% left" while budget remains, "3.2x burn" once it is spent."""
    if left is None or burn is None:
        return "-"
    return f"{left * 100:.0f}% left" if left >= 0 else f"{burn:.1f}x burn"


def _delta(x: float | None) -> str:
    return "-" if x is None else f"{x:+.1f} pts"


def heat(res: JobResult, buckets: int = 84) -> list[int]:
    """Per bucket: -1 no slot, 0 pending, 1 ok, 2 warn, 3 bad."""
    span = (res.end - res.start).total_seconds()
    out = [-1] * buckets

    def b(t: datetime) -> int:
        return min(buckets - 1, max(0, int((t - res.start).total_seconds() / span * buckets)))

    for s in res.slots:
        i = b(s.slot)
        out[i] = max(out[i], LEVEL[s.state])
    for iss in res.issues:
        if iss.kind in RUN_WARN and iss.at is not None:
            i = b(iss.at)
            out[i] = max(out[i], 2)
    if any(i.kind == "silent" for i in res.issues):
        out = [3 if v >= 0 else v for v in out]
    return out


def payload(results: list[JobResult], slos: list[Slo], start: datetime, end: datetime, meta: dict | None = None) -> dict:
    sm = {s.job: s for s in slos}
    jobs = []
    for r in results:
        s = sm.get(r.job.name)
        jobs.append({
            "name": r.job.name, "schedule": r.job.schedule_text, "tz": r.job.tz_name, "enabled": r.job.enabled,
            "slots": len([x for x in r.slots if x.state != "pending"]), "runs": len(r.runs),
            "issues": dict(Counter(i.kind for i in r.issues)), "heat": heat(r),
            "median_s": r.median, "slo": s.to_dict() if s else None,
        })
    issues = [i.to_dict() for r in results for i in r.issues]
    return {
        "tool": "cron-drift", "window": {"start": iso(start), "end": iso(end)},
        "meta": meta or {}, "summary": dict(Counter(i["kind"] for i in issues)),
        "jobs": jobs, "issues": issues,
    }


def render_json(p: dict) -> str:
    return json.dumps(p, indent=2) + "\n"


def render_csv(p: dict) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    cols = ["job", "kind", "severity", "at", "slot", "run_start", "host", "detail"]
    w.writerow(cols)
    for i in p["issues"]:
        w.writerow(["" if i[c] is None else i[c] for c in cols])
    return buf.getvalue()


def render_text(p: dict) -> str:
    w = p["window"]
    lines = [f"cron-drift check  {w['start']} -> {w['end']}", ""]
    summ = p["summary"]
    lines.append("issues: " + (", ".join(f"{k} {summ[k]}" for k in KINDS if k in summ) or "none"))
    lines.append("")
    width = max([len(j["name"]) for j in p["jobs"]] + [4])
    for j in p["jobs"]:
        flag = "OK " if not j["issues"] else "!! "
        counts = ", ".join(f"{k} {j['issues'][k]}" for k in KINDS if k in j["issues"]) or "clean"
        dis = " [disabled]" if not j["enabled"] else ""
        lines.append(f"{flag}{j['name']:<{width}}  slots {j['slots']:>4}  runs {j['runs']:>4}  {counts}{dis}")
    if p["issues"]:
        lines += ["", "details:"]
        for i in p["issues"]:
            lines.append(f"  {i['at'] or '(window)':<20}  {i['job']:<{width}}  {i['kind']:<12}  {i['detail']}")
    return "\n".join(lines) + "\n"


def render_slo_text(slos: list[Slo]) -> str:
    width = max([len(s.job) for s in slos] + [4])
    head = f"{'job':<{width}}  {'slots':>5}  {'on-time':>8}  {'success':>8}  {'p50':>7}  {'p95':>7}  {'budget':>11}  {'trend on-time':>13}"
    lines = [head, "-" * len(head)]
    for s in slos:
        left = budget_text(s.budget_left, s.burn)
        lines.append(f"{s.job:<{width}}  {s.slots:>5}  {_pct(s.on_time_pct):>8}  {_pct(s.success_pct):>8}  "
                     f"{fmt_duration(s.p50):>7}  {fmt_duration(s.p95):>7}  {left:>11}  {_delta(s.trend_on_time):>13}")
    return "\n".join(lines) + "\n"


def render_markdown(p: dict) -> str:
    w = p["window"]
    out = ["# cron-drift report", "", f"Window: `{w['start']}` to `{w['end']}`", ""]
    out += ["## Jobs", "", "| job | schedule | zone | slots | runs | on-time | success | p95 | budget | issues |",
            "|---|---|---|---:|---:|---:|---:|---:|---:|---|"]
    for j in p["jobs"]:
        s = j["slo"] or {}
        left = budget_text(s.get("budget_left"), s.get("burn"))
        issues = ", ".join(f"{k} {v}" for k, v in j["issues"].items()) or "clean"
        sched = j["schedule"].replace("|", "\\|")
        out.append(f"| {j['name']} | `{sched}` | {j['tz']} | {j['slots']} | {j['runs']} | {_pct(s.get('on_time_pct'))} | "
                   f"{_pct(s.get('success_pct'))} | {fmt_duration(s.get('p95'))} | {left} | {issues} |")
    out += ["", "## Issues", ""]
    if not p["issues"]:
        out.append("No issues found.")
    else:
        out += ["| at | job | class | detail |", "|---|---|---|---|"]
        for i in p["issues"]:
            out.append(f"| {i['at'] or '(window)'} | {i['job']} | {i['kind']} | {i['detail']} |")
    return "\n".join(out) + "\n"


def render_html(p: dict) -> str:
    data = json.dumps(p).replace("</", "<\\/")
    return HTML.replace("__DATA__", data)


HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>cron-drift report</title>
<style>
:root {
  --wall: #cdb9a3; --wall-2: #e9ddcf; --wood: #6b4a33; --wood-2: #8a6447; --floor: #b89a80; --glow: #fff6e6; --leaf: #6f7f52; --sofa-1: #4a3a30; --sofa-2: #2c221c;
  --ink: #2a2019; --ink-2: rgba(42, 32, 25, .66); --ink-3: rgba(42, 32, 25, .42);
  --glass: rgba(255, 250, 244, .22); --glass-edge: rgba(255, 255, 255, .55); --card: rgba(255, 252, 248, .52); --card-hi: rgba(255, 255, 255, .78); --solidcard: rgba(255, 252, 248, .86);
  --shadow: rgba(70, 40, 20, .22); --face: #fbf5ee;
  --me: #e2583a; --good: #1f9a72; --good-bg: rgba(31, 154, 114, .14); --bad: #c8452c; --bad-bg: rgba(226, 88, 58, .14); --warn: #a8670f; --warn-bg: rgba(200, 130, 20, .15);
  --cell-none: rgba(42, 32, 25, .07); --cell-pend: rgba(42, 32, 25, .18);
  --solid: #2a2019; --solid-fg: #fbf5ee;
  --f-ui: "Segoe UI", system-ui, -apple-system, "Helvetica Neue", Arial, sans-serif; --f-num: ui-monospace, "Cascadia Mono", "SF Mono", Consolas, monospace;
  --r-lg: 28px; --r-md: 18px; --r-pill: 999px;
}
@media (prefers-color-scheme: dark) { :root:not([data-theme="light"]) {
  --wall: #2a1f19; --wall-2: #3b2c22; --wood: #1d140e; --wood-2: #33241a; --floor: #241a14; --glow: #ffb867; --leaf: #2f3a24;
  --ink: #f6ece2; --ink-2: rgba(246, 236, 226, .68); --ink-3: rgba(246, 236, 226, .42);
  --glass: rgba(34, 24, 18, .34); --glass-edge: rgba(255, 255, 255, .14); --card: rgba(48, 36, 28, .58); --card-hi: rgba(70, 54, 42, .78); --solidcard: rgba(40, 30, 23, .9);
  --shadow: rgba(0, 0, 0, .45); --face: #3b2c22; --me: #ff7a55; --good: #4fd1a1; --good-bg: rgba(79, 209, 161, .14); --bad: #ff8a6a; --bad-bg: rgba(255, 122, 85, .16); --warn: #f0b45a; --warn-bg: rgba(240, 180, 90, .15);
  --cell-none: rgba(246, 236, 226, .06); --cell-pend: rgba(246, 236, 226, .16);
  --solid: #f6ece2; --solid-fg: #2a2019; color-scheme: dark } }
:root[data-theme="dark"] {
  --wall: #2a1f19; --wall-2: #3b2c22; --wood: #1d140e; --wood-2: #33241a; --floor: #241a14; --glow: #ffb867; --leaf: #2f3a24;
  --ink: #f6ece2; --ink-2: rgba(246, 236, 226, .68); --ink-3: rgba(246, 236, 226, .42);
  --glass: rgba(34, 24, 18, .34); --glass-edge: rgba(255, 255, 255, .14); --card: rgba(48, 36, 28, .58); --card-hi: rgba(70, 54, 42, .78); --solidcard: rgba(40, 30, 23, .9);
  --shadow: rgba(0, 0, 0, .45); --face: #3b2c22; --me: #ff7a55; --good: #4fd1a1; --good-bg: rgba(79, 209, 161, .14); --bad: #ff8a6a; --bad-bg: rgba(255, 122, 85, .16); --warn: #f0b45a; --warn-bg: rgba(240, 180, 90, .15);
  --cell-none: rgba(246, 236, 226, .06); --cell-pend: rgba(246, 236, 226, .16);
  --solid: #f6ece2; --solid-fg: #2a2019; color-scheme: dark }

* { box-sizing: border-box }
html, body { min-height: 100%; margin: 0 }
body { background: var(--wall); color: var(--ink); font-family: var(--f-ui); font-size: 14px; line-height: 1.5; -webkit-font-smoothing: antialiased }
.num { font-family: var(--f-num); font-variant-numeric: tabular-nums; letter-spacing: -.02em }

.room { position: fixed; inset: 0; z-index: 0; overflow: hidden;
  background: radial-gradient(60% 50% at 78% 18%, var(--glow), transparent 70%), linear-gradient(180deg, var(--wall-2) 0%, var(--wall) 62%, var(--floor) 62.2%, var(--floor) 100%) }
.room i { position: absolute; display: block }
.room .panel { left: 0; top: 0; width: 13%; height: 70%; background: repeating-linear-gradient(90deg, var(--wood) 0 18px, var(--wood-2) 18px 22px) }
.room .shelf { right: 6%; top: 8%; width: 30%; height: 46%; border-radius: 6px; background: linear-gradient(180deg, var(--wood-2), var(--wood)); box-shadow: inset 0 -14px 0 rgba(0,0,0,.18) }
.room .window { right: 9%; top: 11%; width: 24%; height: 34%; border-radius: 4px; background: linear-gradient(160deg, var(--glow), var(--wall-2)); opacity: .9 }
.room .clock { left: 30%; top: 9%; width: 150px; height: 150px; border-radius: 50%; background: var(--face); border: 9px solid var(--wood); box-shadow: 0 10px 30px -8px var(--shadow) }
.room .clock::before, .room .clock::after { content: ""; position: absolute; left: 50%; bottom: 50%; width: 6px; margin-left: -3px; border-radius: 3px; background: var(--wood); transform-origin: 50% 100% }
.room .clock::before { height: 38%; transform: rotate(-60deg) }
.room .clock::after { height: 30%; transform: rotate(95deg); background: var(--me) }
.room .sofa { left: -4%; bottom: 8%; width: 34%; height: 22%; border-radius: 40px 40px 12px 12px; background: linear-gradient(180deg, var(--sofa-1), var(--sofa-2)) }
.room .plant { right: 2%; bottom: 14%; width: 120px; height: 240px; border-radius: 60px 60px 20px 20px; background: radial-gradient(ellipse at 50% 30%, var(--leaf), transparent 70%) }
.room .table { left: 40%; bottom: 4%; width: 26%; height: 9%; border-radius: 50%; background: radial-gradient(ellipse, var(--wood-2), var(--wood) 70%, transparent 72%) }

.glass { background: var(--glass); -webkit-backdrop-filter: blur(26px) saturate(150%); backdrop-filter: blur(26px) saturate(150%);
  border: 1px solid var(--glass-edge); box-shadow: inset 0 1px 0 var(--glass-edge), 0 24px 60px -20px var(--shadow) }
.card { background: var(--card); border: 1px solid var(--glass-edge); border-radius: var(--r-md); box-shadow: inset 0 1px 0 var(--glass-edge); transition: transform .25s cubic-bezier(.2,.8,.2,1), background .25s }
.card.lift:hover { transform: translateY(-4px); background: var(--card-hi) }
.card.solid-read { background: var(--solidcard) }

.app { position: relative; z-index: 1; max-width: 1180px; margin: 0 auto; display: flex; flex-direction: column; gap: 14px; padding: 18px 16px 110px }
.bar { display: flex; align-items: center; gap: 12px; padding: 7px 8px; border-radius: var(--r-pill) }
.who { display: flex; align-items: center; gap: 10px; font-weight: 600; font-size: 13px; white-space: nowrap }
.who b { width: 30px; height: 30px; border-radius: 50%; display: grid; place-items: center; background: var(--solid); color: var(--solid-fg); font-size: 11px; letter-spacing: .04em }
.mid { flex: 1; min-width: 0; display: flex; align-items: center; gap: 8px; max-width: 460px; margin: 0 auto; padding: 7px 14px; border-radius: var(--r-pill); background: var(--card); font-size: 13px; color: var(--ink-2); overflow: hidden; white-space: nowrap; text-overflow: ellipsis }
.mid .orb { flex: none; width: 14px; height: 14px; border-radius: 50%; background: radial-gradient(circle at 35% 35%, #fff, var(--me) 55%, #3f6532) }
.chip { font-size: 12px; padding: 6px 12px; border-radius: var(--r-pill); background: var(--card); white-space: nowrap; color: var(--ink-2) }
.theme { font: inherit; font-size: 12px; border: 0; cursor: pointer; padding: 6px 12px; border-radius: var(--r-pill); background: var(--solid); color: var(--solid-fg); white-space: nowrap }

.stage { border-radius: var(--r-lg); padding: clamp(18px, 3vw, 30px); min-height: 60vh }
.head { display: flex; flex-wrap: wrap; align-items: flex-end; justify-content: space-between; gap: 12px; margin-bottom: 20px }
h1 { margin: 0; font-size: clamp(24px, 3.4vw, 32px); font-weight: 600; letter-spacing: -.025em }
.sub { margin: 4px 0 0; color: var(--ink-2); max-width: 70ch }
.tag { font-family: var(--f-num); font-size: 11px; padding: 7px 12px; border-radius: var(--r-pill); background: var(--solid); color: var(--solid-fg); white-space: nowrap }
.view { animation: unfrost .45s cubic-bezier(.2,.8,.2,1) both; display: flex; flex-direction: column; gap: 14px }
@keyframes unfrost { from { filter: blur(14px); opacity: .25; transform: scale(.985) } to { filter: none; opacity: 1; transform: none } }

.tiles { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px }
.tile { padding: 16px 18px; display: flex; flex-direction: column; gap: 6px; min-width: 0 }
.tile .lbl { font-size: 12px; color: var(--ink-2); display: flex; align-items: center; gap: 6px }
.tile .big { font-size: 30px; font-weight: 500 }
.tile .big small { font-size: 16px; opacity: .5 }
.tile.solid { background: var(--solid); color: var(--solid-fg); border-color: transparent }
.tile.solid .lbl, .tile.solid .note { color: inherit; opacity: .78 }
.note { font-size: 12px; color: var(--ink-2) }
.pill { display: inline-flex; align-items: center; gap: 4px; font-size: 11px; font-weight: 600; padding: 2px 8px; border-radius: var(--r-pill); width: fit-content; white-space: nowrap }
.pill.good { background: var(--good-bg); color: var(--good) } .pill.bad { background: var(--bad-bg); color: var(--bad) }
.pill.warn { background: var(--warn-bg); color: var(--warn) } .pill.flat { background: var(--card); color: var(--ink-2) }

.panel-card { padding: 18px 20px; min-width: 0 }
.panel-card h2 { margin: 0 0 8px; font-size: 15px; font-weight: 600; display: flex; align-items: center; gap: 6px; flex-wrap: wrap }
.panel-card p { margin: 0 0 10px; max-width: 72ch }
.row-head { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: flex-start; gap: 8px; margin-bottom: 12px }
.row-head h2 { margin: 0 }
.legend { display: flex; gap: 14px; font-size: 12px; color: var(--ink-2); flex-wrap: wrap }
.legend span { display: inline-flex; align-items: center; gap: 6px }
.legend .sw { width: 12px; height: 12px; border-radius: 3px; background: var(--c) }

.strips { display: grid; grid-template-columns: minmax(140px, 210px) minmax(0, 1fr) 92px; column-gap: 14px; row-gap: 6px; align-items: center }
.strips .name { font-size: 13px; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap }
.strips .name small { display: block; font-size: 11px; color: var(--ink-3); font-family: var(--f-num) }
.strip { display: grid; grid-auto-flow: column; grid-auto-columns: minmax(0, 1fr); gap: 2px; height: 22px; cursor: help; border-radius: 6px }
.strip i { border-radius: 2px; background: var(--cell-none) }
.strip i.l0 { background: var(--cell-pend) } .strip i.l1 { background: var(--good); opacity: .75 }
.strip i.l2 { background: var(--warn) } .strip i.l3 { background: var(--bad) }
.strips .cnt { text-align: right; font-size: 12px }
.axis { display: flex; justify-content: space-between; font-size: 10.5px; color: var(--ink-3); margin-top: 4px }

table { width: 100%; border-collapse: collapse; font-size: 13px }
th { text-align: left; font-weight: 500; color: var(--ink-2); font-size: 12px; padding: 0 10px 10px; white-space: nowrap }
td { padding: 9px 10px; border-top: 1px solid var(--glass-edge); vertical-align: top }
tbody tr:hover td { background: var(--card) }
td.n, th.n { text-align: right; white-space: nowrap }
.scroll { overflow-x: auto } .scroll table { min-width: 640px }
.filters { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 12px }
.filters button { font: inherit; font-size: 12px; border: 1px solid var(--glass-edge); background: var(--card); color: var(--ink-2); padding: 5px 11px; border-radius: var(--r-pill); cursor: pointer }
.filters button[aria-pressed="true"] { background: var(--solid); color: var(--solid-fg) }
.steps { margin: 0; padding-left: 20px; display: flex; flex-direction: column; gap: 8px; max-width: 76ch }
.grid2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 340px), 1fr)); gap: 14px }
code { font-family: var(--f-num); font-size: 12px }

.i { flex: none; display: inline-grid; place-items: center; width: 15px; height: 15px; border-radius: 50%; font-size: 10px; font-weight: 700; line-height: 1; border: 1px solid currentColor; opacity: .7; cursor: help }
.tip { position: fixed; z-index: 30; left: 0; top: 0; max-width: min(320px, calc(100vw - 24px)); padding: 11px 13px; border-radius: 14px; background: var(--solid); color: var(--solid-fg);
  font-size: 12.5px; line-height: 1.5; box-shadow: 0 14px 34px -10px var(--shadow); pointer-events: none; opacity: 0; transform: translateY(4px); transition: opacity .15s, transform .15s }
.tip.on { opacity: 1; transform: none }
.tip .t { display: block; font-weight: 600; margin-bottom: 3px }

.dock { position: fixed; z-index: 5; left: 50%; transform: translateX(-50%); bottom: 16px; display: flex; gap: 4px; padding: 6px; border-radius: var(--r-pill); max-width: calc(100vw - 24px); overflow-x: auto }
.dock button { font: inherit; font-size: 13px; font-weight: 500; color: var(--ink-2); background: transparent; border: 0; padding: 9px 15px; border-radius: var(--r-pill); cursor: pointer; white-space: nowrap }
.dock button[aria-current="page"] { background: var(--card-hi); color: var(--ink); box-shadow: 0 4px 14px -6px var(--shadow) }
button:focus-visible, [tabindex]:focus-visible { outline: 2px solid var(--me); outline-offset: 2px }

@media (prefers-reduced-motion: reduce) { .view { animation: none } .card, .tip { transition: none } .card.lift:hover { transform: none } }
@media (max-width: 860px) { .tiles { grid-template-columns: repeat(2, minmax(0, 1fr)) } .bar .chip { display: none } }
@media (max-width: 560px) { .who span { display: none } .strips { grid-template-columns: minmax(0, 1fr) 70px } .strips .name { grid-column: 1 / -1 } .tile .big { font-size: 24px } }
</style>
</head>
<body>
<div class="room" aria-hidden="true"><i class="panel"></i><i class="shelf"></i><i class="window"></i><i class="clock"></i><i class="sofa"></i><i class="plant"></i><i class="table"></i></div>
<div class="app">
  <header class="bar glass">
    <div class="who"><b>CD</b><span>cron-drift</span></div>
    <div class="mid"><span class="orb" aria-hidden="true"></span><span id="mid">Scheduled job health</span></div>
    <span class="chip num" id="win"></span>
    <button class="theme" type="button" id="theme" aria-label="Switch light or dark theme">Dark</button>
  </header>
  <main class="stage glass" id="stage"></main>
</div>
<nav class="dock glass" aria-label="Views">
  <button type="button" data-view="overview">Overview</button>
  <button type="button" data-view="issues">Issues</button>
  <button type="button" data-view="slo">SLO</button>
  <button type="button" data-view="method">Method</button>
</nav>
<div class="tip" id="tip" role="tooltip"></div>
<script type="application/json" id="data">__DATA__</script>
<script>
const D = JSON.parse(document.getElementById("data").textContent);
const KINDS = ["missed","late","early","extra","overlapping","long_running","failed","flapping","silent"];
const SEV = {missed:"bad",failed:"bad",silent:"bad",flapping:"bad",late:"warn",early:"warn",extra:"warn",overlapping:"warn",long_running:"warn"};
const TIPS = {
  missed: "An expected slot passed with no run inside its matching window.",
  late: "The run started after the slot plus the grace period.",
  early: "The run started more than the early tolerance before its slot.",
  extra: "A run that matches no slot, or a second run for a slot that already had one.",
  overlapping: "A run started while an earlier run of the same job was still going.",
  long_running: "Duration above median + k x MAD of this job's runs, or above its hard max.",
  failed: "Non-zero exit code or a failure status.",
  flapping: "Success and failure alternate often within a short run of consecutive runs.",
  silent: "The job had expected slots but logged no runs at all in the window.",
  heat: "Each cell is one slice of the window. Green: every slot on time. Amber: late, early, extra, overlap or long run. Red: missed or failed. Grey: no slot expected.",
  budget: "Error budget: the share of bad slots the target allows. 100% left means no bad slots. Once it is spent the cell shows the burn: 3.0x means three times the allowed bad slots.",
  trend: "Change in on-time % against the previous window of the same length."
};
const stage = document.getElementById("stage"), tip = document.getElementById("tip");
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const info = k => `<span class="i" data-tip="${k}" tabindex="0" aria-label="What does this mean?">?</span>`;
const budget = s => s.budget_left == null ? "-" : s.budget_left >= 0 ? Math.round(s.budget_left * 100) + "% left" : s.burn.toFixed(1) + "x burn";
const pct = x => x == null ? "-" : x.toFixed(1) + "%";
const dur = s => { if (s == null) return "-"; s = Math.round(s); if (s < 60) return s + "s"; if (s < 3600) return Math.floor(s/60) + "m" + String(s%60).padStart(2,"0") + "s"; return Math.floor(s/3600) + "h" + String(Math.floor(s%3600/60)).padStart(2,"0") + "m" };
const total = D.issues.length, bad = D.issues.filter(i => i.severity === "bad").length;
const clean = D.jobs.filter(j => !Object.keys(j.issues).length).length;
document.getElementById("win").textContent = D.window.start.slice(0,10) + " to " + D.window.end.slice(0,10);

function overview() {
  const judged = D.jobs.reduce((a, j) => a + (j.slo ? j.slo.slots : 0), 0);
  const good = D.jobs.reduce((a, j) => a + (j.slo ? j.slo.good : 0), 0);
  const worst = [...D.jobs].filter(j => j.slo && j.slo.budget_left != null).sort((a, b) => a.slo.budget_left - b.slo.budget_left)[0];
  return `<div class="head"><div><h1>Scheduled job health</h1>
    <p class="sub">Expected runs from each job's schedule, matched against the run log. ${clean} of ${D.jobs.length} jobs are clean; ${total} issues found, ${bad} of them serious.</p></div>
    <span class="tag">${esc(D.meta.label || "run log check")}</span></div>
  <div class="tiles">
    <div class="card lift tile"><span class="lbl">Jobs</span><span class="big num">${D.jobs.length}</span><span class="pill good">${clean} clean</span></div>
    <div class="card lift tile solid"><span class="lbl">Issues</span><span class="big num">${total}</span><span class="note">${bad} missed, failed, flapping or silent</span></div>
    <div class="card lift tile"><span class="lbl">Good slots ${info("budget")}</span><span class="big num">${judged ? (100*good/judged).toFixed(1) : "-"}<small>%</small></span><span class="pill flat">${good} of ${judged}</span></div>
    <div class="card lift tile"><span class="lbl">Most budget burned</span><span class="big num" style="font-size:20px">${esc(worst ? worst.name : "-")}</span><span class="pill ${worst && worst.slo.budget_left < 0 ? "bad" : "warn"}">${worst ? budget(worst.slo) : "-"}</span></div>
  </div>
  <section class="card panel-card"><div class="row-head"><h2>Heat strip per job ${info("heat")}</h2>
    <div class="legend"><span><i class="sw" style="--c:var(--good)"></i>On time</span><span><i class="sw" style="--c:var(--warn)"></i>Drift</span><span><i class="sw" style="--c:var(--bad)"></i>Missed or failed</span><span><i class="sw" style="--c:var(--cell-none)"></i>No slot</span></div></div>
    <div class="strips">${D.jobs.map((j, n) => `<div class="name" title="${esc(j.name)}">${esc(j.name)}${j.enabled ? "" : " (disabled)"}<small>${esc(j.schedule.length > 34 ? j.schedule.slice(0, 33) + "..." : j.schedule)}</small></div>
      <div class="strip" data-job="${n}" tabindex="0" aria-label="${esc(j.name)} heat strip">${j.heat.map(v => `<i class="l${v < 0 ? "x" : v}"></i>`).join("")}</div>
      <div class="cnt num">${Object.values(j.issues).reduce((a, b) => a + b, 0) || "clean"}</div>`).join("")}
      <div></div><div class="axis num"><span>${D.window.start.slice(0,16).replace("T"," ")}</span><span>${D.window.end.slice(0,16).replace("T"," ")} UTC</span></div><div></div></div>
    <p class="note" style="margin-top:12px">Hover or focus a strip for its issue counts.</p></section>`;
}

let filter = null;
function issues() {
  const rows = D.issues.filter(i => !filter || i.kind === filter);
  const counts = {}; D.issues.forEach(i => counts[i.kind] = (counts[i.kind] || 0) + 1);
  return `<div class="head"><div><h1>Issues</h1><p class="sub">Every finding, oldest first. Filter by class; hover a class name for what it means.</p></div><span class="tag">${total} total</span></div>
  <div class="filters"><button type="button" data-filter="" aria-pressed="${!filter}">All ${total}</button>${KINDS.filter(k => counts[k]).map(k => `<button type="button" data-filter="${k}" data-tip="${k}" aria-pressed="${filter === k}">${k.replace("_"," ")} ${counts[k]}</button>`).join("")}</div>
  <section class="card panel-card solid-read"><div class="scroll"><table><thead><tr><th>When (UTC)</th><th>Job</th><th>Class</th><th>Detail</th></tr></thead><tbody>
  ${rows.map(i => `<tr><td class="num">${esc(i.at ? i.at.replace("T"," ").replace("Z","") : "whole window")}</td><td>${esc(i.job)}</td><td><span class="pill ${SEV[i.kind]}" data-tip="${i.kind}">${i.kind.replace("_"," ")}</span></td><td>${esc(i.detail)}</td></tr>`).join("") || `<tr><td colspan="4">No issues.</td></tr>`}
  </tbody></table></div></section>`;
}

function slo() {
  const target = D.jobs.find(j => j.slo) ? D.jobs.find(j => j.slo).slo.target : 0.99;
  return `<div class="head"><div><h1>SLO per job</h1><p class="sub">Target: ${(target*100).toFixed(1)}% of slots on time and successful. Trend compares on-time % with the previous window of the same length.</p></div></div>
  <section class="card panel-card solid-read"><div class="scroll"><table><thead><tr><th>Job</th><th class="n">Slots</th><th class="n">On time</th><th class="n">Success</th><th class="n">p50</th><th class="n">p95</th><th class="n">Budget ${info("budget")}</th><th class="n">Trend ${info("trend")}</th></tr></thead><tbody>
  ${D.jobs.map(j => { const s = j.slo || {}; const left = s.budget_left == null ? null : s.budget_left * 100; const tr = s.trend_on_time;
    return `<tr><td>${esc(j.name)}</td><td class="n num">${s.slots ?? "-"}</td><td class="n num">${pct(s.on_time_pct)}</td><td class="n num">${pct(s.success_pct)}</td>
    <td class="n num">${dur(s.p50)}</td><td class="n num">${dur(s.p95)}</td>
    <td class="n"><span class="pill ${left == null ? "flat" : left < 0 ? "bad" : left < 50 ? "warn" : "good"} num">${budget(s)}</span></td>
    <td class="n num">${tr == null ? "-" : (tr >= 0 ? "+" : "") + tr.toFixed(1) + " pts"}</td></tr>` }).join("")}
  </tbody></table></div></section>`;
}

function method() {
  return `<div class="head"><div><h1>How it decides</h1><p class="sub">Rules used for this report. All thresholds are configurable on the command line.</p></div></div>
  <div class="grid2">
    <section class="card panel-card solid-read"><h2>Matching</h2><ol class="steps">
      <li>Expand each schedule into expected slots in its own time zone.</li>
      <li>Each run goes to the nearest slot, inside a window that stops halfway to the neighbouring slot and at most the late or early window away.</li>
      <li>One run per slot is the match; any other run in that window is extra.</li>
      <li>Slots within the grace period of the window end are pending, not missed.</li></ol></section>
    <section class="card panel-card solid-read"><h2>Daylight saving time</h2><ol class="steps">
      <li>Spring forward: a wall time that does not exist is skipped by default (as crontab(5) describes), or shifted later with <code>--dst-gap shift</code>.</li>
      <li>Fall back: a wall time that happens twice expects two runs by default, so a double run that night is not flagged. <code>--dst-fold once</code> expects only the first.</li></ol></section>
    <section class="card panel-card solid-read"><h2>Classes</h2><ol class="steps">${KINDS.map(k => `<li><b>${k.replace("_"," ")}</b>: ${esc(TIPS[k])}</li>`).join("")}</ol></section>
  </div>`;
}

function stripTip(el) {
  const j = D.jobs[+el.dataset.job]; const c = Object.entries(j.issues);
  return `<span class="t">${esc(j.name)}</span>${esc(j.schedule)} (${esc(j.tz)})<br>${j.slots} slots, ${j.runs} runs<br>${c.length ? c.map(([k, v]) => `${k.replace("_"," ")}: ${v}`).join("<br>") : "No issues"}`;
}
function showTip(el) {
  const html = el.dataset.job != null ? stripTip(el) : (TIPS[el.dataset.tip] ? `<span class="t">${esc(el.dataset.tip.replace("_"," "))}</span>${esc(TIPS[el.dataset.tip])}` : "");
  if (!html) return hideTip();
  tip.innerHTML = html; tip.classList.add("on");
  const r = el.getBoundingClientRect(), t = tip.getBoundingClientRect();
  let left = Math.max(12, Math.min(r.left + r.width / 2 - t.width / 2, innerWidth - t.width - 12));
  let top = r.top - t.height - 10; if (top < 12) top = r.bottom + 10;
  tip.style.left = left + "px"; tip.style.top = top + "px";
}
function hideTip() { tip.classList.remove("on") }
const SEL = "[data-tip],[data-job]";
document.addEventListener("pointerover", e => { const el = e.target.closest(SEL); el ? showTip(el) : hideTip() });
document.addEventListener("focusin", e => { const el = e.target.closest(SEL); if (el) showTip(el) });
document.addEventListener("focusout", hideTip);
document.addEventListener("keydown", e => { if (e.key === "Escape") hideTip() });
addEventListener("scroll", hideTip, {passive: true});
document.addEventListener("click", e => {
  const f = e.target.closest("[data-filter]");
  if (f) { filter = f.dataset.filter || null; show("issues", true) }
});

const VIEWS = {overview, issues, slo, method};
let current = "overview";
function show(name, keep) {
  hideTip(); current = VIEWS[name] ? name : "overview";
  stage.innerHTML = `<div class="view">${VIEWS[current]()}</div>`;
  document.querySelectorAll(".dock button").forEach(b => b.dataset.view === current ? b.setAttribute("aria-current", "page") : b.removeAttribute("aria-current"));
  if (!keep) { try { history.replaceState(null, "", location.search + "#" + current) } catch (_) {} }
}
document.querySelectorAll(".dock button").forEach(b => b.addEventListener("click", () => show(b.dataset.view)));
addEventListener("hashchange", () => show(location.hash.slice(1), true));

const root = document.documentElement, themeBtn = document.getElementById("theme");
const isDark = () => root.dataset.theme ? root.dataset.theme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
function setTheme(t) { root.dataset.theme = t; themeBtn.textContent = t === "dark" ? "Light" : "Dark"; try { localStorage.setItem("cron-drift-theme", t) } catch (_) {} }
const q = new URLSearchParams(location.search).get("theme");
let saved = null; try { saved = localStorage.getItem("cron-drift-theme") } catch (_) {}
if (q === "dark" || q === "light") setTheme(q); else if (saved) setTheme(saved); else themeBtn.textContent = isDark() ? "Light" : "Dark";
themeBtn.addEventListener("click", () => setTheme(isDark() ? "light" : "dark"));
show(location.hash.slice(1), true);
</script>
</body>
</html>
"""
