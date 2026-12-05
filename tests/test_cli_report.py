import csv
import io
import json
import re
from datetime import UTC, datetime, timedelta

import pytest

from cron_drift import report, slo
from cron_drift.cli import main
from cron_drift.detect import analyze
from cron_drift.jobs import load_jobs
from cron_drift.runlog import Run, write_jsonl

S = "2026-10-24T00:00:00Z"
E = "2026-11-07T00:00:00Z"


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    out = tmp_path_factory.mktemp("demo")
    assert main(["demo", "--out", str(out), "--seed", "5"]) == 0
    return out


def test_demo_writes_all_outputs(demo):
    for name in ("jobs.toml", "runs.jsonl", "runs.csv", "report.html", "report.md", "report.json", "issues.csv"):
        assert (demo / name).stat().st_size > 0, name
    assert len(list((demo / "tasks").glob("*.xml"))) == 3


def test_demo_jobs_file_round_trips(demo):
    jobs = load_jobs(demo / "jobs.toml")
    assert len(jobs) == 18 and any(j.task for j in jobs)


def test_check_text_and_exit_code(demo, capsys):
    rc = main(["check", "--jobs", str(demo / "jobs.toml"), "--logs", str(demo / "runs.jsonl"), "--start", S, "--end", E])
    out = capsys.readouterr().out
    assert rc == 1 and "silent 1" in out and "OK heartbeat" in out


def test_check_exit_zero_flag(demo):
    assert main(["check", "--jobs", str(demo / "jobs.toml"), "--logs", str(demo / "runs.csv"),
                 "--start", S, "--end", E, "--exit-zero", "--format", "json", "-o", str(demo / "c.json")]) == 0
    data = json.loads((demo / "c.json").read_text())
    assert data["summary"]["silent"] == 1 and len(data["jobs"]) == 18


def test_check_csv_and_md(demo, capsys):
    main(["check", "--jobs", str(demo / "jobs.toml"), "--logs", str(demo / "runs.jsonl"), "--start", S, "--end", E, "--format", "csv"])
    rows = list(csv.DictReader(io.StringIO(capsys.readouterr().out)))
    assert rows and {"job", "kind", "severity", "at", "detail"} <= set(rows[0])
    main(["check", "--jobs", str(demo / "jobs.toml"), "--logs", str(demo / "runs.jsonl"), "--start", S, "--end", E, "--format", "md"])
    md = capsys.readouterr().out
    assert md.startswith("# cron-drift report") and "| job | schedule |" in md


def test_check_window_inferred_from_logs(demo, capsys):
    main(["check", "--jobs", str(demo / "jobs.toml"), "--logs", str(demo / "runs.jsonl"), "--exit-zero"])
    out = capsys.readouterr().out
    assert "2026-10-31T00:00:00Z -> 2026-11-07T00:00:00Z" in out


def test_slo_text_json(demo, capsys):
    assert main(["slo", "--jobs", str(demo / "jobs.toml"), "--logs", str(demo / "runs.jsonl"), "--start", S, "--end", E]) == 0
    out = capsys.readouterr().out
    assert "x burn" in out and "% left" in out and "etl-orders" in out
    main(["slo", "--jobs", str(demo / "jobs.toml"), "--logs", str(demo / "runs.jsonl"), "--start", S, "--end", E, "--format", "json", "--target", "0.95"])
    data = json.loads(capsys.readouterr().out)
    assert data[0]["target"] == 0.95 and "trend_on_time" in data[0]


def test_expand_cron(capsys):
    assert main(["expand", "--cron", "30 1 * * *", "--tz", "America/New_York", "--start", "2026-11-01T00:00:00Z"]) == 0
    out = capsys.readouterr().out
    assert "2026-11-01T05:30:00Z" in out and "2026-11-01T06:30:00Z" in out and "2 expected run(s)" in out


def test_expand_dst_fold_once(capsys):
    main(["expand", "--cron", "30 1 * * *", "--tz", "America/New_York", "--start", "2026-11-01T00:00:00Z", "--dst-fold", "once", "--format", "json"])
    assert len(json.loads(capsys.readouterr().out)) == 1


def test_expand_jobs_filter_csv(demo, capsys):
    main(["expand", "--jobs", str(demo / "jobs.toml"), "--job", "win-report-daily", "--start", "2026-03-01T00:00:00Z", "--format", "csv"])
    rows = list(csv.DictReader(io.StringIO(capsys.readouterr().out)))
    assert len(rows) == 4 and rows[0]["tz"] == "America/Los_Angeles"


def test_expand_xml(demo, capsys):
    main(["expand", "--xml", str(demo / "tasks" / "win-weekly-export.xml"), "--start", "2026-11-02T00:00:00Z", "--end", "2026-11-09T00:00:00Z"])
    assert "3 expected run(s)" in capsys.readouterr().out


def test_explain(capsys):
    assert main(["explain", "0 9 * * 1-5", "--tz", "Europe/London", "-n", "3", "--from", "2026-12-04T12:00:00Z"]) == 0
    out = capsys.readouterr().out
    assert "Monday through Friday" in out and "Mon 2026-12-07 09:00 GMT" in out and sum(ln.startswith("  ") for ln in out.splitlines()) == 3


def test_explain_bad_expression(capsys):
    assert main(["explain", "61 * * * *"]) == 2
    assert "out of range" in capsys.readouterr().err


def test_explain_never(capsys):
    main(["explain", "0 0 30 2 *", "--from", "2026-01-01T00:00:00Z"])
    assert "may never match" in capsys.readouterr().out


def test_eval_command(capsys):
    assert main(["eval", "--seeds", "1"]) == 0
    out = capsys.readouterr().out
    assert "| missed |" in out and "| silent |" in out


def test_bad_zone_is_clean_error(tmp_path, capsys):
    (tmp_path / "j.json").write_text('[{"name": "a", "cron": "0 * * * *", "tz": "Mars/Base"}]')
    (tmp_path / "r.csv").write_text("job,start\na,2026-01-01T00:00:00Z\n")
    assert main(["check", "--jobs", str(tmp_path / "j.json"), "--logs", str(tmp_path / "r.csv")]) == 2


def test_warnings_for_unknown_jobs_and_bad_rows(tmp_path, capsys):
    (tmp_path / "j.json").write_text('{"jobs": [{"name": "a", "cron": "0 * * * *"}]}')
    (tmp_path / "r.csv").write_text("job,start\na,2026-01-01T00:00:00Z\nghost,2026-01-01T00:00:00Z\na,yesterday\n")
    main(["check", "--jobs", str(tmp_path / "j.json"), "--logs", str(tmp_path / "r.csv"), "--start", "2026-01-01T00:00:00Z", "--end", "2026-01-01T03:00:00Z"])
    err = capsys.readouterr().err
    assert "unknown job 'ghost'" in err and "skipped" in err


def test_duplicate_job_names_rejected(tmp_path):
    (tmp_path / "j.json").write_text('[{"name": "a", "cron": "0 * * * *"}, {"name": "a", "cron": "5 * * * *"}]')
    with pytest.raises(ValueError, match="duplicate"):
        load_jobs(tmp_path / "j.json")


# -- HTML report -------------------------------------------------------------

def _small_payload():
    from cron_drift.jobs import Job
    s = datetime(2026, 6, 1, tzinfo=UTC)
    job = Job(name="x<script>", cron_expr="0 * * * *")
    runs = [Run(job.name, s + timedelta(hours=h), s + timedelta(hours=h, minutes=1), 0) for h in range(24) if h != 3]
    res = analyze([job], runs, s, s + timedelta(days=1))
    return report.payload(res, slo.compute_all(res), s, s + timedelta(days=1))


def test_html_is_self_contained(demo):
    html = (demo / "report.html").read_text(encoding="utf-8")
    assert not re.search(r"""(src|href)\s*=\s*["']?(https?:)?//""", html)
    assert "@import" not in html and "fonts.googleapis" not in html
    assert "prefers-reduced-motion" in html and 'data-theme="dark"' in html and "prefers-color-scheme: dark" in html
    assert 'id="theme"' in html


def test_html_escapes_script_close():
    html = report.render_html(_small_payload())
    body = html.split('id="data">', 1)[1].split("</script>", 1)[0]
    assert "</" not in body
    assert json.loads(body.replace("<\\/", "</"))["jobs"][0]["name"] == "x<script>"


def test_heat_strip_levels():
    p = _small_payload()
    h = p["jobs"][0]["heat"]
    assert len(h) == 84 and max(h) == 3 and 1 in h


def test_text_render_lists_clean_jobs():
    p = _small_payload()
    out = report.render_text(p)
    assert "missed 1" in out and "details:" in out


def test_jsonl_written_by_demo_matches_writer(demo):
    first = (demo / "runs.jsonl").read_text().splitlines()[0]
    rec = json.loads(first)
    assert set(rec) >= {"job", "start", "end", "exit_code", "host"}
    assert write_jsonl([]) == "\n"


def test_budget_text():
    assert report.budget_text(0.55, 0.45) == "55% left"
    assert report.budget_text(-99.0, 100.0) == "100.0x burn"
    assert report.budget_text(None, None) == "-"


def test_examples_folder(capsys):
    from pathlib import Path
    ex = Path(__file__).resolve().parents[1] / "examples"
    args = ["--jobs", str(ex / "jobs.toml"), "--logs", str(ex / "runs.csv"), "--start", "2026-11-01T00:00:00Z", "--end", "2026-11-02T00:00:00Z"]
    assert main(["check", *args]) == 1
    out = capsys.readouterr().out
    assert "OK backup" in out and "missed 1, late 1" in out and "long_running 1, failed 1" in out
    main(["slo", *args, "--format", "json"])
    data = json.loads(capsys.readouterr().out)
    assert all(d["trend_on_time"] is None for d in data)  # logs do not cover the previous day
