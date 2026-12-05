from datetime import UTC, datetime, timedelta

from cron_drift.detect import Config, analyze, analyze_job, unknown_jobs
from cron_drift.jobs import Job
from cron_drift.runlog import Run

S = datetime(2026, 6, 1, tzinfo=UTC)
E = S + timedelta(days=1)


def at(h, m=0, s=0, day=0):
    return S + timedelta(days=day, hours=h, minutes=m, seconds=s)


def hourly(name="j", **kw):
    return Job(name=name, cron_expr="0 * * * *", **kw)


def clean_runs(job="j", dur=60, skip=(), shift=None, fail=(), day_offset=0):
    out = []
    for h in range(24):
        if h in skip:
            continue
        st = at(h, day=day_offset) + timedelta(seconds=20)
        if shift and h in shift:
            st = at(h, day=day_offset) + shift[h]
        code = 1 if h in fail else 0
        out.append(Run(job, st, st + timedelta(seconds=dur), code, None, "h1.example"))
    return out


def kinds(res):
    return [i.kind for i in res.issues]


def test_clean_job_has_no_issues():
    r = analyze_job(hourly(), clean_runs(), S, E)
    assert r.issues == [] and len(r.slots) == 24 and all(s.state == "ok" for s in r.slots)


def test_missed():
    r = analyze_job(hourly(), clean_runs(skip={5, 9}), S, E)
    assert kinds(r) == ["missed", "missed"] and [i.at for i in r.issues] == [at(5), at(9)]


def test_late_beyond_grace():
    r = analyze_job(hourly(), clean_runs(shift={7: timedelta(minutes=12)}), S, E)
    assert kinds(r) == ["late"] and r.issues[0].at == at(7)


def test_within_grace_is_clean():
    r = analyze_job(hourly(), clean_runs(shift={7: timedelta(seconds=119), 8: timedelta(seconds=-59)}), S, E)
    assert r.issues == []


def test_job_grace_overrides_default():
    runs = clean_runs(shift={7: timedelta(minutes=4)})
    assert kinds(analyze_job(hourly(), runs, S, E)) == ["late"]
    assert analyze_job(hourly(grace=timedelta(minutes=5)), runs, S, E).issues == []


def test_early():
    r = analyze_job(hourly(), clean_runs(shift={10: timedelta(minutes=-6)}), S, E)
    assert kinds(r) == ["early"] and r.issues[0].at == at(10)


def test_late_past_late_window_becomes_missed_plus_extra():
    job = Job(name="j", cron_expr="0 */4 * * *")
    runs = [Run("j", at(h) + timedelta(seconds=10), at(h) + timedelta(minutes=1), 0) for h in (0, 4, 12, 16, 20)]
    runs.append(Run("j", at(9, 30), at(9, 31), 0))  # 90 min after the 08:00 slot
    r = analyze_job(job, runs, S, E)
    assert sorted(kinds(r)) == ["extra", "missed"]


def test_extra_run_between_slots():
    job = Job(name="d", cron_expr="0 9 * * *")
    runs = [Run("d", at(9), at(9, 1), 0), Run("d", at(15), at(15, 1), 0)]
    r = analyze_job(job, runs, S, E)
    assert kinds(r) == ["extra"] and r.issues[0].at == at(15)


def test_duplicate_run_for_one_slot_is_extra():
    runs = clean_runs() + [Run("j", at(3, 5), at(3, 6), 0)]
    r = analyze_job(hourly(), runs, S, E)
    assert kinds(r) == ["extra"] and r.issues[0].at == at(3, 5)


def test_overlapping():
    runs = clean_runs()
    runs[4] = Run("j", runs[4].start, runs[4].start + timedelta(minutes=65), 0)
    r = analyze_job(hourly(), runs, S, E)
    assert "overlapping" in kinds(r)
    assert [i.at for i in r.issues if i.kind == "overlapping"] == [runs[5].start]


def test_long_running_by_mad():
    runs = clean_runs(dur=60)
    runs[12] = Run("j", runs[12].start, runs[12].start + timedelta(minutes=20), 0)
    r = analyze_job(hourly(), runs, S, E)
    assert kinds(r) == ["long_running"] and r.median == 60


def test_long_running_needs_enough_samples():
    runs = clean_runs(dur=60)[:4]
    runs[1] = Run("j", runs[1].start, runs[1].start + timedelta(minutes=20), 0)
    r = analyze_job(hourly(), runs, S, at(4))
    assert "long_running" not in kinds(r)


def test_long_running_hard_max():
    r = analyze_job(hourly(max_duration=timedelta(seconds=30)), clean_runs(dur=60)[:3], S, at(3))
    assert kinds(r) == ["long_running"] * 3


def test_natural_variance_is_not_long_running():
    runs = clean_runs()
    runs = [Run("j", x.start, x.start + timedelta(seconds=40 + 7 * i), 0) for i, x in enumerate(runs)]
    assert analyze_job(hourly(), runs, S, E).issues == []


def test_failed():
    r = analyze_job(hourly(), clean_runs(fail={2, 14}), S, E)
    assert kinds(r) == ["failed", "failed"]
    assert [s.state for s in r.slots if s.state != "ok"] == ["failed", "failed"]


def test_flapping():
    r = analyze_job(hourly(), clean_runs(fail={6, 8, 10, 12, 14}), S, E)
    assert kinds(r).count("flapping") == 1 and kinds(r).count("failed") == 5


def test_isolated_failures_do_not_flap():
    r = analyze_job(hourly(), clean_runs(fail={1, 12, 23}), S, E)
    assert "flapping" not in kinds(r)


def test_flap_rate_is_configurable():
    runs = clean_runs(fail={6, 8, 10})
    assert "flapping" in kinds(analyze_job(hourly(), runs, S, E, Config(flap_rate=0.5)))
    assert "flapping" not in kinds(analyze_job(hourly(), runs, S, E, Config(flap_rate=0.9)))


def test_silent_replaces_missed():
    r = analyze_job(hourly(), [], S, E)
    assert kinds(r) == ["silent"] and all(s.state in ("missed", "pending") for s in r.slots)


def test_silent_even_with_runs_outside_window():
    r = analyze_job(hourly(), clean_runs(day_offset=-1), S, E)
    assert kinds(r) == ["silent"]


def test_pending_slot_at_window_end_not_missed():
    end = at(10, 1)  # the 10:00 slot is only 1 minute old
    r = analyze_job(hourly(), clean_runs()[:10], S, end)
    assert r.issues == [] and r.slots[-1].state == "pending"


def test_disabled_xml_job_runs_are_extra():
    from cron_drift.winxml import parse_task_xml
    xml = """<Task xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task"><Triggers><CalendarTrigger>
      <StartBoundary>2026-01-01T03:00:00</StartBoundary><ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay>
      </CalendarTrigger></Triggers><Settings><Enabled>false</Enabled></Settings></Task>"""
    job = Job(name="w", task=parse_task_xml(xml))
    r = analyze_job(job, [Run("w", at(3), at(3, 2), 0)], S, E)
    assert kinds(r) == ["extra"] and "disabled" in r.issues[0].detail
    assert analyze_job(job, [], S, E).issues == []


def test_dst_fall_back_double_run_is_clean():
    job = Job(name="ny", cron_expr="30 1 * * *", tz_name="America/New_York")
    s, e = datetime(2026, 10, 31, tzinfo=UTC), datetime(2026, 11, 3, tzinfo=UTC)
    runs = [Run("ny", t + timedelta(seconds=30), t + timedelta(minutes=10), 0) for t in job.expected(s, e)]
    assert len(runs) == 4
    assert analyze_job(job, runs, s, e).issues == []


def test_dst_fall_back_single_run_is_missed_under_twice_policy():
    job = Job(name="ny", cron_expr="30 1 * * *", tz_name="America/New_York")
    s, e = datetime(2026, 10, 31, tzinfo=UTC), datetime(2026, 11, 3, tzinfo=UTC)
    slots = job.expected(s, e)
    runs = [Run("ny", t, t + timedelta(minutes=10), 0) for t in slots if t != datetime(2026, 11, 1, 6, 30, tzinfo=UTC)]
    assert kinds(analyze_job(job, runs, s, e)) == ["missed"]
    job.fold = "once"
    assert analyze_job(job, runs, s, e).issues == []


def test_dst_spring_gap_no_run_is_clean():
    job = Job(name="ny", cron_expr="30 2 * * *", tz_name="America/New_York")
    s, e = datetime(2026, 3, 7, tzinfo=UTC), datetime(2026, 3, 10, tzinfo=UTC)
    runs = [Run("ny", t, t + timedelta(minutes=1), 0) for t in job.expected(s, e)]
    assert len(runs) == 2 and analyze_job(job, runs, s, e).issues == []


def test_analyze_groups_by_job_and_flags_unknown():
    a, b = hourly("a"), hourly("b")
    runs = clean_runs("a") + clean_runs("b", skip={1}) + [Run("zzz", at(1), None, 0)]
    res = analyze([a, b], runs, S, E)
    assert [kinds(r) for r in res] == [[], ["missed"]]
    assert unknown_jobs([a, b], runs) == ["zzz"]


def test_issue_to_dict_is_json_ready():
    r = analyze_job(hourly(), clean_runs(skip={5}), S, E)
    d = r.issues[0].to_dict()
    assert d["kind"] == "missed" and d["severity"] == "bad" and d["at"] == "2026-06-01T05:00:00Z"
