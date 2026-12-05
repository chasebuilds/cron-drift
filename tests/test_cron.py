from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import pytest

from cron_drift import cron
from cron_drift.cron import CronError, expand, next_runs, parse


def utc(*a):
    return datetime(*a, tzinfo=UTC)


def days(expr, start, end):
    return [t.date() for t in expand(parse(expr), UTC, start, end)]


# -- parsing ---------------------------------------------------------------

def test_star_fields_are_full():
    s = parse("* * * * *")
    assert len(s.minutes) == 60 and len(s.hours) == 24 and len(s.doms) == 31
    assert s.months == frozenset(range(1, 13)) and s.dows == frozenset(range(7))


def test_list_range_step_combined():
    s = parse("0,15-20,50-59/5 * * * *")
    assert sorted(s.minutes) == [0, 15, 16, 17, 18, 19, 20, 50, 55]


def test_star_step():
    assert sorted(parse("*/20 * * * *").minutes) == [0, 20, 40]
    assert sorted(parse("0 */6 * * *").hours) == [0, 6, 12, 18]


def test_step_does_not_wrap_across_hours():
    # crontab(5): */35 in minutes is 0 and 35, not every 35 minutes
    assert sorted(parse("*/35 * * * *").minutes) == [0, 35]


def test_single_value_with_step_runs_to_max():
    assert sorted(parse("5/20 * * * *").minutes) == [5, 25, 45]


def test_month_and_day_names_case_insensitive():
    s = parse("0 0 * JAN-mar Mon,WED,fri")
    assert s.months == frozenset({1, 2, 3})
    assert s.dows == frozenset({1, 3, 5})


def test_dow_seven_is_sunday():
    assert parse("0 0 * * 7").dows == frozenset({0})
    assert parse("0 0 * * 5-7").dows == frozenset({5, 6, 0})


def test_name_range_with_step():
    assert parse("0 0 * * mon-fri/2").dows == frozenset({1, 3, 5})


def test_whitespace_is_normalised():
    assert parse("  0   12  *  * *  ").expr == "0 12 * * *"


@pytest.mark.parametrize("bad", [
    "60 * * * *", "* 24 * * *", "* * 0 * *", "* * 32 * *", "* * * 13 *", "* * * * 8",
    "* * * *", "* * * * * *", "*/0 * * * *", "5-1 * * * *", "a * * * *", "1,,2 * * * *",
    "@every5m", "* * * * fri-mon", "0 0 * * 5#6", "0 0 32W * *",
])
def test_bad_expressions_raise(bad):
    with pytest.raises(CronError):
        parse(bad)


def test_reboot_is_rejected_with_reason():
    with pytest.raises(CronError, match="no time schedule"):
        parse("@reboot")


@pytest.mark.parametrize("nick,equiv", [
    ("@yearly", "0 0 1 1 *"), ("@annually", "0 0 1 1 *"), ("@monthly", "0 0 1 * *"),
    ("@weekly", "0 0 * * 0"), ("@daily", "0 0 * * *"), ("@midnight", "0 0 * * *"), ("@hourly", "0 * * * *"),
])
def test_nicknames(nick, equiv):
    a, b = parse(nick), parse(equiv)
    assert (a.minutes, a.hours, a.doms, a.months, a.dows) == (b.minutes, b.hours, b.doms, b.months, b.dows)


# -- day-of-month / day-of-week semantics ----------------------------------

def test_dom_dow_or_when_both_restricted():
    # crontab(5) example: 4:30 on the 1st and 15th and every Friday
    got = days("30 4 1,15 * 5", utc(2026, 12, 1), utc(2027, 1, 1))
    assert got == [date(2026, 12, d) for d in (1, 4, 11, 15, 18, 25)]


def test_dow_only_when_dom_is_star():
    got = days("0 9 * * 1", utc(2026, 12, 1), utc(2026, 12, 31))
    assert got == [date(2026, 12, d) for d in (7, 14, 21, 28)]


def test_dom_only_when_dow_is_star():
    assert days("0 9 13 * *", utc(2026, 1, 1), utc(2027, 1, 1)) == [date(2026, m, 13) for m in range(1, 13)]


def test_star_step_in_dom_means_and_with_dow():
    # Vixie quirk: a field starting with "*" counts as unrestricted for the OR rule,
    # so "*/2" in day-of-month ANDs with day-of-week
    got = days("0 0 */2 * 1", utc(2026, 12, 1), utc(2027, 1, 1))
    assert got == [date(2026, 12, d) for d in (7, 21)]  # odd days that are Mondays


def test_friday_13th_is_or_not_and():
    got = days("0 0 13 * 5", utc(2026, 2, 1), utc(2026, 3, 1))
    assert date(2026, 2, 13) in got and date(2026, 2, 6) in got and len(got) == 4


# -- month ends and leap years ---------------------------------------------

def test_day_31_skips_short_months():
    got = days("0 0 31 * *", utc(2026, 1, 1), utc(2027, 1, 1))
    assert [d.month for d in got] == [1, 3, 5, 7, 8, 10, 12]


def test_feb_29_only_in_leap_years():
    got = days("0 0 29 2 *", utc(2025, 1, 1), utc(2033, 1, 1))
    assert got == [date(2028, 2, 29), date(2032, 2, 29)]


def test_century_rule_2100_not_leap():
    assert next_runs(parse("0 0 29 2 *"), UTC, utc(2099, 1, 1), 1, ) == [] or \
        next_runs(parse("0 0 29 2 *"), UTC, utc(2099, 1, 1), 1)[0].year == 2104


def test_never_matching_expression_returns_empty():
    assert next_runs(parse("0 0 30 2 *"), UTC, utc(2026, 1, 1), 3) == []


def test_last_day_of_month():
    got = days("0 0 L * *", utc(2028, 1, 1), utc(2028, 5, 1))
    assert got == [date(2028, 1, 31), date(2028, 2, 29), date(2028, 3, 31), date(2028, 4, 30)]


def test_last_weekday_of_month():
    # 2026-05-31 is a Sunday, so the last weekday is Friday the 29th
    assert days("0 0 LW * *", utc(2026, 5, 1), utc(2026, 6, 1)) == [date(2026, 5, 29)]


def test_nearest_weekday_rules():
    # 2026-08-15 is Saturday -> Friday 14th; 2026-11-01 is Sunday, 1W stays in month -> Monday 2nd
    assert days("0 0 15W * *", utc(2026, 8, 1), utc(2026, 9, 1)) == [date(2026, 8, 14)]
    assert days("0 0 1W * *", utc(2026, 11, 1), utc(2026, 12, 1)) == [date(2026, 11, 2)]
    # 2026-08-01 is a Saturday: 1W cannot go back into July, so Monday the 3rd
    assert days("0 0 1W * *", utc(2026, 8, 1), utc(2026, 9, 1)) == [date(2026, 8, 3)]


def test_nth_and_last_weekday():
    assert days("0 0 * * 5#3", utc(2026, 11, 1), utc(2026, 12, 1)) == [date(2026, 11, 20)]
    assert days("0 0 * * 1L", utc(2026, 11, 1), utc(2026, 12, 1)) == [date(2026, 11, 30)]
    assert days("0 0 * * 5#5", utc(2026, 2, 1), utc(2026, 3, 1)) == []  # Feb 2026 has four Fridays


def test_expand_window_is_half_open():
    runs = expand(parse("0 * * * *"), UTC, utc(2026, 1, 1, 0), utc(2026, 1, 1, 3))
    assert runs == [utc(2026, 1, 1, h) for h in (0, 1, 2)]


def test_every_minute_count_for_a_day():
    assert len(expand(parse("* * * * *"), UTC, utc(2026, 1, 1), utc(2026, 1, 2))) == 1440


def test_zone_offset_applied():
    ny = ZoneInfo("America/New_York")
    runs = expand(parse("0 9 * * *"), ny, utc(2026, 1, 5), utc(2026, 1, 6))
    assert runs == [utc(2026, 1, 5, 14)]


# -- explain ---------------------------------------------------------------

@pytest.mark.parametrize("expr,needle", [
    ("30 4 1,15 * 5", "either one matches"),
    ("0 0 */2 * 1", "both must match"),
    ("*/15 9-17 * * mon-fri", "Every 15 minutes, between 09:00 and 17:59, on Monday through Friday"),
    ("0 0 L * *", "last day of the month"),
    ("0 0 * * 5#3", "third Friday"),
    ("0 0 * * 1L", "last Monday"),
    ("0 0 15W * *", "weekday nearest day 15"),
    ("0 12 * jan,jul *", "in January and July"),
    ("* * * * *", "Every minute"),
    ("@daily", "At 00:00"),
])
def test_explain_phrases(expr, needle):
    assert needle in cron.explain(parse(expr))


def test_explain_ends_with_period_and_capital():
    text = cron.explain(parse("5 3 * * *"))
    assert text == "At 03:05."
