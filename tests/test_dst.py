"""DST behaviour per job zone. US 2026: spring forward 8 March, fall back 1 November.
Europe 2026: 29 March and 25 October. Australia/Sydney: DST starts 4 October 2026."""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from cron_drift.cron import expand, is_ambiguous, is_gap, parse, resolve_local

NY = ZoneInfo("America/New_York")
LON = ZoneInfo("Europe/London")
SYD = ZoneInfo("Australia/Sydney")


def utc(*a):
    return datetime(*a, tzinfo=UTC)


def test_gap_detection():
    assert is_gap(datetime(2026, 3, 8, 2, 30), NY)
    assert not is_gap(datetime(2026, 3, 8, 3, 30), NY)
    assert not is_gap(datetime(2026, 3, 7, 2, 30), NY)


def test_ambiguous_detection():
    assert is_ambiguous(datetime(2026, 11, 1, 1, 30), NY)
    assert not is_ambiguous(datetime(2026, 11, 1, 2, 30), NY)


def test_spring_forward_skip_is_default():
    runs = expand(parse("30 2 * * *"), NY, utc(2026, 3, 7), utc(2026, 3, 10))
    assert [r.astimezone(NY).day for r in runs] == [7, 9]


def test_spring_forward_shift_runs_later():
    runs = expand(parse("30 2 * * *"), NY, utc(2026, 3, 8), utc(2026, 3, 9), gap="shift")
    assert runs == [utc(2026, 3, 8, 7, 30)]  # 03:30 EDT
    assert runs[0].astimezone(NY).hour == 3


def test_shift_dedupes_with_existing_slot():
    # hourly at :00 - the 02:00 slot shifts onto 03:00, which already exists
    runs = expand(parse("0 * * * *"), NY, utc(2026, 3, 8, 5), utc(2026, 3, 8, 9), gap="shift")
    assert runs == [utc(2026, 3, 8, 5), utc(2026, 3, 8, 6), utc(2026, 3, 8, 7), utc(2026, 3, 8, 8)]


def test_spring_forward_day_has_23_hourly_runs():
    runs = expand(parse("0 * * * *"), NY, utc(2026, 3, 8, 5), utc(2026, 3, 9, 4))
    assert len(runs) == 23


def test_fall_back_twice_is_default():
    runs = expand(parse("30 1 * * *"), NY, utc(2026, 11, 1), utc(2026, 11, 2))
    assert runs == [utc(2026, 11, 1, 5, 30), utc(2026, 11, 1, 6, 30)]
    assert [r.astimezone(NY).utcoffset().total_seconds() / 3600 for r in runs] == [-4, -5]


def test_fall_back_once_takes_first():
    runs = expand(parse("30 1 * * *"), NY, utc(2026, 11, 1), utc(2026, 11, 2), fold="once")
    assert runs == [utc(2026, 11, 1, 5, 30)]


def test_fall_back_day_has_25_hourly_runs():
    runs = expand(parse("0 * * * *"), NY, utc(2026, 11, 1, 4), utc(2026, 11, 2, 5))
    assert len(runs) == 25


def test_fall_back_outside_repeated_hour_is_single():
    runs = expand(parse("30 3 * * *"), NY, utc(2026, 11, 1), utc(2026, 11, 2))
    assert len(runs) == 1


def test_london_dates_differ_from_new_york():
    # On 1 Nov 2026 London is already on GMT; nothing repeats there
    assert len(expand(parse("30 1 * * *"), LON, utc(2026, 11, 1), utc(2026, 11, 2))) == 1
    assert len(expand(parse("30 1 * * *"), LON, utc(2026, 10, 25), utc(2026, 10, 26))) == 2
    assert expand(parse("30 1 * * *"), LON, utc(2026, 3, 29), utc(2026, 3, 30)) == []


def test_southern_hemisphere_spring_forward_in_october():
    assert expand(parse("30 2 * * *"), SYD, utc(2026, 10, 3, 14), utc(2026, 10, 4, 14)) == []


def test_utc_never_has_gaps_or_folds():
    assert len(expand(parse("0 * * * *"), UTC, utc(2026, 3, 8), utc(2026, 3, 9))) == 24


def test_resolve_rejects_unknown_policy():
    with pytest.raises(ValueError):
        resolve_local(datetime(2026, 1, 1), NY, gap="later")
    with pytest.raises(ValueError):
        resolve_local(datetime(2026, 1, 1), NY, fold="both")


def test_results_are_sorted_through_fold():
    runs = expand(parse("0,30 1 * * *"), NY, utc(2026, 11, 1), utc(2026, 11, 2))
    assert runs == sorted(runs) and len(runs) == 4
