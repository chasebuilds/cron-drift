from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from cron_drift.runlog import Run, load_logs, parse_csv_text, parse_jsonl_text, parse_log_text, write_csv, write_jsonl
from cron_drift.timeutil import fmt_duration, parse_duration, parse_timestamp


def utc(*a):
    return datetime(*a, tzinfo=UTC)


def test_csv_basic():
    text = "job,start,end,exit_code,host\nbackup,2026-01-01T02:00:05Z,2026-01-01T02:10:00Z,0,db1.example\n"
    r = parse_csv_text(text).runs[0]
    assert r.job == "backup" and r.start == utc(2026, 1, 1, 2, 0, 5) and r.ok is True and r.host == "db1.example"
    assert r.duration == 595


def test_csv_header_aliases_semicolon_and_bom():
    text = "﻿Task Name;Started At;Finished;RC\nsync;2026-01-01 03:00:00;2026-01-01 03:01:00;2\n"
    res = parse_csv_text(text)
    assert res.errors == [] and res.runs[0].job == "sync" and res.runs[0].exit_code == 2 and res.runs[0].ok is False


def test_csv_tab_delimited():
    text = "job\tstart\tstatus\nx\t2026-01-01T00:00:00Z\tsuccess\n"
    assert parse_csv_text(text).runs[0].ok is True


def test_bad_rows_are_skipped_and_reported():
    text = "job,start,end\nok,2026-01-01T00:00:00Z,\n,2026-01-01T00:00:00Z,\nbad,not-a-time,\nrev,2026-01-01T01:00:00Z,2026-01-01T00:00:00Z\n"
    res = parse_csv_text(text, source="x.csv")
    assert len(res.runs) == 1 and len(res.errors) == 3
    assert res.errors[0].startswith("x.csv:3")


def test_jsonl_with_comments_blank_and_garbage():
    text = '# header\n{"job":"a","start":"2026-01-01T00:00:00Z","exit_code":0}\n\nnot json\n[1,2]\n{"name":"b","timestamp":1767225600,"result":"FAILED"}\n'
    res = parse_jsonl_text(text)
    assert [r.job for r in res.runs] == ["a", "b"] and len(res.errors) == 2
    assert res.runs[1].ok is False and res.runs[1].start == utc(2026, 1, 1)


def test_json_array_input():
    res = parse_log_text('[{"job":"a","start":"2026-01-01T00:00:00Z"}]')
    assert len(res.runs) == 1


def test_epoch_milliseconds_and_offsets():
    assert parse_timestamp(1767225600000) == utc(2026, 1, 1)
    assert parse_timestamp("2026-01-01T05:00:00+0500") == utc(2026, 1, 1)
    assert parse_timestamp("2026-01-01T00:00:00.250Z") == utc(2026, 1, 1, 0, 0, 0, 250000)


def test_naive_timestamps_use_default_zone():
    ny = ZoneInfo("America/New_York")
    assert parse_timestamp("2026-01-01T09:00:00", ny) == utc(2026, 1, 1, 14)


def test_duration_column_fills_end():
    r = parse_csv_text("job,start,duration\na,2026-01-01T00:00:00Z,90\n").runs[0]
    assert r.end == utc(2026, 1, 1, 0, 1, 30)


def test_status_words_and_unknown():
    mk = lambda **k: Run("j", utc(2026, 1, 1), **k)  # noqa: E731
    assert mk(status="Succeeded").ok is True
    assert mk(status="timeout").ok is False
    assert mk(status="running").ok is None
    assert mk().ok is None
    assert mk(exit_code=0, status="error").ok is False


def test_non_numeric_exit_becomes_status():
    r = parse_csv_text("job,start,exit\na,2026-01-01T00:00:00Z,killed\n").runs[0]
    assert r.status == "killed" and r.ok is False


def test_round_trip_jsonl_and_csv(tmp_path):
    runs = [Run("a", utc(2026, 1, 1), utc(2026, 1, 1, 0, 5), 0, None, "h.example"),
            Run("b", utc(2026, 1, 2), None, 1, "failed", "")]
    (tmp_path / "r.jsonl").write_text(write_jsonl(runs))
    (tmp_path / "r.csv").write_text(write_csv(runs))
    a = load_logs([tmp_path / "r.jsonl"]).runs
    b = load_logs([tmp_path / "r.csv"]).runs
    assert a == runs and b == runs


@pytest.mark.parametrize("text,secs", [("90", 90), ("90s", 90), ("5m", 300), ("1h30m", 5400), ("2d", 172800),
                                       ("PT15M", 900), ("P1D", 86400), ("PT1H30M", 5400), ("P1W", 604800)])
def test_parse_duration(text, secs):
    assert parse_duration(text) == timedelta(seconds=secs)


@pytest.mark.parametrize("bad", ["5x", "PT", "m5", "1h junk"])
def test_parse_duration_bad(bad):
    with pytest.raises(ValueError):
        parse_duration(bad)


def test_parse_duration_empty_is_none():
    assert parse_duration("") is None and parse_duration(None) is None


def test_fmt_duration():
    assert [fmt_duration(x) for x in (5, 65, 3600, 5430, None, -90)] == ["5s", "1m05s", "1h00m", "1h30m", "-", "-1m30s"]
