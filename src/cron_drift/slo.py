"""Per-job SLO numbers: on-time %, success %, duration percentiles, error budget, trend."""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass

from .detect import JobResult


def percentile(values: list[float], q: float) -> float | None:
    """Linear interpolation between closest ranks (same as numpy's default)."""
    if not values:
        return None
    v = sorted(values)
    pos = (len(v) - 1) * q
    lo, hi = math.floor(pos), math.ceil(pos)
    return v[lo] + (v[hi] - v[lo]) * (pos - lo)


@dataclass
class Slo:
    job: str
    slots: int              # judged slots (pending ones excluded)
    on_time: int            # slots whose run started inside grace / early tolerance
    good: int               # on time and successful
    runs: int
    succeeded: int
    failed: int
    on_time_pct: float | None
    success_pct: float | None
    p50: float | None
    p95: float | None
    target: float
    burn: float | None          # bad fraction / allowed bad fraction; 1.0 = budget spent
    budget_left: float | None   # 1 - burn
    prev_on_time_pct: float | None = None
    prev_success_pct: float | None = None
    prev_p95: float | None = None

    @property
    def trend_on_time(self) -> float | None:
        if self.on_time_pct is None or self.prev_on_time_pct is None:
            return None
        return self.on_time_pct - self.prev_on_time_pct

    @property
    def trend_success(self) -> float | None:
        if self.success_pct is None or self.prev_success_pct is None:
            return None
        return self.success_pct - self.prev_success_pct

    def to_dict(self) -> dict:
        d = asdict(self)
        d["trend_on_time"] = self.trend_on_time
        d["trend_success"] = self.trend_success
        return d


def compute(res: JobResult, target: float = 0.99, prev: JobResult | None = None) -> Slo:
    if not 0 < target < 1:
        raise ValueError("target must be between 0 and 1, e.g. 0.99")
    judged = [s for s in res.slots if s.state != "pending"]
    on_time = sum(1 for s in judged if s.timing == "ok")
    good = sum(1 for s in judged if s.timing == "ok" and s.run is not None and s.run.ok is not False)
    oks = [r.ok for r in res.runs]
    succeeded = sum(1 for o in oks if o is True)
    failed = sum(1 for o in oks if o is False)
    known = succeeded + failed
    durs = [d for r in res.runs if (d := r.duration) is not None]
    n = len(judged)
    burn = ((n - good) / n) / (1 - target) if n else None
    out = Slo(
        job=res.job.name, slots=n, on_time=on_time, good=good, runs=len(res.runs),
        succeeded=succeeded, failed=failed,
        on_time_pct=100.0 * on_time / n if n else None,
        success_pct=100.0 * succeeded / known if known else None,
        p50=percentile(durs, 0.5), p95=percentile(durs, 0.95),
        target=target, burn=burn, budget_left=None if burn is None else 1 - burn,
    )
    if prev is not None:
        p = compute(prev, target)
        out.prev_on_time_pct, out.prev_success_pct, out.prev_p95 = p.on_time_pct, p.success_pct, p.p95
    return out


def compute_all(results: list[JobResult], target: float = 0.99, prev: list[JobResult] | None = None) -> list[Slo]:
    pm = {p.job.name: p for p in (prev or [])}
    return [compute(r, target, pm.get(r.job.name)) for r in results]
