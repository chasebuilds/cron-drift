from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from cron_drift.jobs import Job
from cron_drift.winxml import parse_task_xml

NS = 'xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task"'


def utc(*a):
    return datetime(*a, tzinfo=UTC)


def task(triggers: str, enabled: str = "true", ns: str = NS) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<Task version="1.2" {ns}><Triggers>{triggers}</Triggers>
<Settings><Enabled>{enabled}</Enabled></Settings><Actions><Exec><Command>x.exe</Command></Exec></Actions></Task>"""


def occ(xml, start, end, tz="UTC", **kw):
    return parse_task_xml(xml).occurrences(ZoneInfo(tz), start, end, **kw)


def test_daily_trigger():
    x = task("<CalendarTrigger><StartBoundary>2026-01-01T08:00:00</StartBoundary><ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay></CalendarTrigger>")
    assert occ(x, utc(2026, 2, 1), utc(2026, 2, 4)) == [utc(2026, 2, d, 8) for d in (1, 2, 3)]


def test_daily_interval_counts_from_start_boundary():
    x = task("<CalendarTrigger><StartBoundary>2026-01-01T08:00:00</StartBoundary><ScheduleByDay><DaysInterval>3</DaysInterval></ScheduleByDay></CalendarTrigger>")
    assert [t.day for t in occ(x, utc(2026, 1, 1), utc(2026, 1, 12))] == [1, 4, 7, 10]


def test_nothing_before_start_boundary():
    x = task("<CalendarTrigger><StartBoundary>2026-06-10T08:00:00</StartBoundary><ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay></CalendarTrigger>")
    assert [t.day for t in occ(x, utc(2026, 6, 8), utc(2026, 6, 12))] == [10, 11]


def test_weekly_days_of_week():
    x = task("""<CalendarTrigger><StartBoundary>2026-11-02T22:00:00</StartBoundary><ScheduleByWeek><WeeksInterval>1</WeeksInterval>
      <DaysOfWeek><Monday /><Thursday /></DaysOfWeek></ScheduleByWeek></CalendarTrigger>""")
    assert [t.day for t in occ(x, utc(2026, 11, 1), utc(2026, 11, 15))] == [2, 5, 9, 12]


def test_weekly_every_other_week():
    x = task("""<CalendarTrigger><StartBoundary>2026-11-02T06:00:00</StartBoundary><ScheduleByWeek><WeeksInterval>2</WeeksInterval>
      <DaysOfWeek><Monday /></DaysOfWeek></ScheduleByWeek></CalendarTrigger>""")
    assert [t.day for t in occ(x, utc(2026, 11, 1), utc(2026, 12, 1))] == [2, 16, 30]


def test_monthly_days_and_last():
    x = task("""<CalendarTrigger><StartBoundary>2026-01-01T01:00:00</StartBoundary><ScheduleByMonth>
      <DaysOfMonth><Day>15</Day><Day>Last</Day></DaysOfMonth><Months><February /><April /></Months></ScheduleByMonth></CalendarTrigger>""")
    got = occ(x, utc(2026, 1, 1), utc(2026, 6, 1))
    assert [(t.month, t.day) for t in got] == [(2, 15), (2, 28), (4, 15), (4, 30)]


def test_monthly_without_months_means_every_month():
    x = task("""<CalendarTrigger><StartBoundary>2026-01-01T01:00:00</StartBoundary><ScheduleByMonth>
      <DaysOfMonth><Day>31</Day></DaysOfMonth></ScheduleByMonth></CalendarTrigger>""")
    assert [t.month for t in occ(x, utc(2026, 1, 1), utc(2026, 7, 1))] == [1, 3, 5]


def test_time_trigger_once():
    x = task("<TimeTrigger><StartBoundary>2026-05-01T12:00:00Z</StartBoundary></TimeTrigger>")
    assert occ(x, utc(2026, 4, 1), utc(2026, 6, 1)) == [utc(2026, 5, 1, 12)]


def test_repetition_end_is_inclusive_like_schema_example():
    # interval 1 minute for 4 minutes -> five launches (Microsoft Learn Repetition page)
    x = task("""<TimeTrigger><StartBoundary>2026-05-01T12:00:00</StartBoundary>
      <Repetition><Interval>PT1M</Interval><Duration>PT4M</Duration></Repetition></TimeTrigger>""")
    assert len(occ(x, utc(2026, 5, 1), utc(2026, 5, 2))) == 5


def test_daily_with_repetition():
    x = task("""<CalendarTrigger><StartBoundary>2026-01-01T07:00:00</StartBoundary>
      <Repetition><Interval>PT4H</Interval><Duration>PT12H</Duration></Repetition>
      <ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay></CalendarTrigger>""")
    assert [t.hour for t in occ(x, utc(2026, 3, 1), utc(2026, 3, 2))] == [7, 11, 15, 19]


def test_indefinite_repetition_fills_window():
    x = task("""<TimeTrigger><StartBoundary>2025-01-01T00:00:00</StartBoundary>
      <Repetition><Interval>PT30M</Interval></Repetition></TimeTrigger>""")
    got = occ(x, utc(2026, 3, 1), utc(2026, 3, 1, 3))
    assert got == [utc(2026, 3, 1, h, m) for h in range(3) for m in (0, 30)]


def test_end_boundary_stops_trigger():
    x = task("""<CalendarTrigger><StartBoundary>2026-01-01T08:00:00</StartBoundary><EndBoundary>2026-01-03T00:00:00</EndBoundary>
      <ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay></CalendarTrigger>""")
    assert [t.day for t in occ(x, utc(2026, 1, 1), utc(2026, 1, 10))] == [1, 2]


def test_disabled_trigger_and_disabled_task():
    trig = "<CalendarTrigger><StartBoundary>2026-01-01T08:00:00</StartBoundary><Enabled>false</Enabled><ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay></CalendarTrigger>"
    assert occ(task(trig), utc(2026, 1, 1), utc(2026, 1, 5)) == []
    on = trig.replace("<Enabled>false</Enabled>", "")
    t = parse_task_xml(task(on, enabled="false"))
    assert not t.enabled and t.occurrences(UTC, utc(2026, 1, 1), utc(2026, 1, 5)) == []


def test_unsupported_triggers_warn():
    t = parse_task_xml(task("<BootTrigger><Enabled>true</Enabled></BootTrigger><LogonTrigger />"))
    assert len(t.warnings) == 2 and t.triggers == []


def test_wall_clock_follows_zone_dst():
    x = task("<CalendarTrigger><StartBoundary>2026-01-01T09:00:00</StartBoundary><ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay></CalendarTrigger>")
    got = occ(x, utc(2026, 3, 7), utc(2026, 3, 10), tz="America/New_York")
    assert [t.hour for t in got] == [14, 13, 13]  # EST then EDT


def test_fixed_offset_ignores_zone_dst():
    x = task("<CalendarTrigger><StartBoundary>2026-01-01T09:00:00-05:00</StartBoundary><ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay></CalendarTrigger>")
    got = occ(x, utc(2026, 3, 7), utc(2026, 3, 10), tz="America/New_York")
    assert [t.hour for t in got] == [14, 14, 14]


def test_utf16_export_with_bom_parses():
    raw = task("<TimeTrigger><StartBoundary>2026-05-01T12:00:00</StartBoundary></TimeTrigger>").replace("UTF-8", "UTF-16")
    t = parse_task_xml(raw.encode("utf-16"))
    assert len(t.triggers) == 1


def test_namespace_is_optional():
    x = task("<TimeTrigger><StartBoundary>2026-05-01T12:00:00</StartBoundary></TimeTrigger>", ns="")
    assert occ(x, utc(2026, 5, 1), utc(2026, 5, 2)) == [utc(2026, 5, 1, 12)]


def test_wrong_root_raises():
    with pytest.raises(ValueError):
        parse_task_xml("<NotATask />")


def test_job_wrapper_and_describe():
    x = task("""<CalendarTrigger><StartBoundary>2026-01-01T07:00:00</StartBoundary>
      <Repetition><Interval>PT4H</Interval><Duration>PT12H</Duration></Repetition>
      <ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay></CalendarTrigger>""")
    j = Job(name="w", task=parse_task_xml(x), tz_name="UTC")
    assert "every 1 day(s) at 07:00" in j.schedule_text and "repeating every 4:00:00" in j.schedule_text
    assert len(j.expected(utc(2026, 3, 1), utc(2026, 3, 3))) == 8
