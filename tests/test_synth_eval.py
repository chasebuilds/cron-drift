from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from cron_drift.detect import KINDS, analyze
from cron_drift.synth import SCENARIOS, generate, run_eval, score

S, E = SCENARIOS["autumn-dst"]


def test_generator_is_deterministic():
    a, b = generate(3, S, E), generate(3, S, E)
    assert a.runs == b.runs and a.truth == b.truth
    assert generate(4, S, E).runs != a.runs


def test_every_class_is_planted():
    sc = generate(1, S, E)
    assert {k for _, k, _ in sc.truth} == set(KINDS)


def test_hosts_are_example_domains():
    sc = generate(1, S, E)
    assert all(r.host.endswith(".example") for r in sc.runs)


def test_clean_and_hard_negative_jobs_stay_clean():
    sc = generate(2, S, E)
    res = {r.job.name: r for r in analyze(sc.jobs, sc.runs, S, E)}
    for name in ("heartbeat", "nightly-backup-ny", "ledger-close", "rollup-london", "month-end-close",
                 "win-report-daily", "win-legacy-sync", "noisy-durations"):
        assert res[name].issues == [], name


def test_fall_back_night_has_two_runs_for_the_daily_job():
    sc = generate(2, S, E)
    nov1 = [r for r in sc.runs if r.job == "nightly-backup-ny" and r.start.date() == datetime(2026, 11, 1).date()]
    assert len(nov1) == 2


def test_spring_scenario_gap_day_has_no_slot_or_run():
    s, e = SCENARIOS["spring-dst"]
    sc = generate(2, s, e)
    ny = ZoneInfo("America/New_York")
    days = [r.start.astimezone(ny).day for r in sc.runs if r.job == "ledger-close" and r.start.month == 3 and r.start >= s]
    assert 8 not in days and 7 in days and 9 in days


def test_standard_eval_is_perfect_on_its_own_generator():
    scores, misses = run_eval([1, 2])
    assert misses == []
    assert all(s.precision == 1 and s.recall == 1 for s in scores.values())


def test_stress_eval_exposes_limits():
    scores, misses = run_eval([3], stress=True)
    assert misses  # some planted late/early runs fall outside the matching windows
    assert scores["failed"].recall == 1


def test_score_counts():
    t = datetime(2026, 1, 1, tzinfo=UTC)

    class Fake:  # minimal stand-in for Issue
        def __init__(self, k):
            self.k = k

        def key(self):
            return self.k
    truth = {("a", "missed", t), ("a", "silent", None)}
    got = score(truth, [Fake(("a", "missed", t)), Fake(("b", "missed", t))])
    assert (got["missed"].tp, got["missed"].fp, got["missed"].fn) == (1, 1, 0)
    assert got["silent"].recall == 0 and got["silent"].precision is None
