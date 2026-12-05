from datetime import UTC, datetime, timedelta

import pytest

from cron_drift import slo
from cron_drift.detect import analyze_job
from cron_drift.jobs import Job
from cron_drift.runlog import Run

S = datetime(2026, 6, 1, tzinfo=UTC)
E = S + timedelta(days=1)
JOB = Job(name="j", cron_expr="0 * * * *")


def runs(skip=(), late=(), fail=(), dur=lambda h: 60, day=0):
    out = []
    for h in range(24):
        if h in skip:
            continue
        st = S + timedelta(days=day, hours=h, seconds=10)
        if h in late:
            st += timedelta(minutes=10)
        out.append(Run("j", st, st + timedelta(seconds=dur(h)), 1 if h in fail else 0))
    return out


def test_percentile_linear():
    assert slo.percentile([1, 2, 3, 4], 0.5) == 2.5
    assert slo.percentile([10], 0.95) == 10
    assert slo.percentile([], 0.5) is None
    assert slo.percentile(list(range(1, 101)), 0.95) == pytest.approx(95.05)


def test_perfect_job():
    s = slo.compute(analyze_job(JOB, runs(), S, E), 0.99)
    assert s.on_time_pct == 100 and s.success_pct == 100 and s.burn == 0 and s.budget_left == 1
    assert s.p50 == 60 and s.p95 == 60


def test_counts_and_budget():
    # 24 slots: 1 missed, 1 late, 2 failed -> good = 20, bad = 4
    r = analyze_job(JOB, runs(skip={1}, late={2}, fail={3, 4}), S, E)
    s = slo.compute(r, 0.9)
    assert (s.slots, s.on_time, s.good, s.runs, s.failed) == (24, 22, 20, 23, 2)
    assert s.on_time_pct == pytest.approx(100 * 22 / 24)
    assert s.success_pct == pytest.approx(100 * 21 / 23)
    assert s.burn == pytest.approx((4 / 24) / 0.1)
    assert s.budget_left == pytest.approx(1 - (4 / 24) / 0.1)


def test_budget_exactly_spent():
    r = analyze_job(JOB, runs(skip={0, 1, 2, 3, 4, 5}), S, E)  # 6 of 24 bad = 25%
    s = slo.compute(r, 0.75)
    assert s.burn == pytest.approx(1.0) and s.budget_left == pytest.approx(0.0)


def test_duration_percentiles():
    r = analyze_job(JOB, runs(dur=lambda h: 10 * (h + 1)), S, E)
    s = slo.compute(r)
    assert s.p50 == pytest.approx(125) and s.p95 == pytest.approx(slo.percentile([10 * (h + 1) for h in range(24)], 0.95))


def test_trend_against_previous_window():
    allruns = runs(day=-1, skip={1, 2, 3, 4, 5, 6}) + runs()
    cur = analyze_job(JOB, allruns, S, E)
    prev = analyze_job(JOB, allruns, S - timedelta(days=1), S)
    s = slo.compute(cur, 0.99, prev)
    assert s.prev_on_time_pct == pytest.approx(75) and s.trend_on_time == pytest.approx(25)
    assert s.to_dict()["trend_on_time"] == pytest.approx(25)


def test_no_slots_gives_none():
    s = slo.compute(analyze_job(Job(name="j", cron_expr="0 0 30 2 *"), [], S, E))
    assert s.on_time_pct is None and s.burn is None and s.trend_on_time is None


@pytest.mark.parametrize("bad", [0, 1, 1.5, -0.1])
def test_target_validation(bad):
    with pytest.raises(ValueError):
        slo.compute(analyze_job(JOB, runs(), S, E), bad)
