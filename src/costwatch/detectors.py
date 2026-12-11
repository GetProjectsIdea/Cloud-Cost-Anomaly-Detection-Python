"""Anomaly detectors for cost time series.

Three classic, explainable methods (no machine-learning black box):

* ``zscore`` - rolling z-score: compare each point with the mean and standard
  deviation of the previous ``window`` points.
* ``mad``    - robust z-score: median and median absolute deviation (MAD) of
  the window, so one old spike does not hide the next one.
* ``ewma``   - exponentially weighted moving average with an EWMA variance
  band (a control chart). Reacts fast to sudden runaway spend.

All detectors share the same guard rails:

* ``min_history`` points are needed before anything is flagged.
* ``min_delta`` (absolute money) and ``min_ratio`` stop tiny services from
  alerting on cents.
* With ``exclude_anomalies=True`` (default) a flagged point is replaced by the
  expected value in the baseline, so a runaway that lasts ten hours keeps
  being flagged instead of becoming the "new normal" after two hours.
"""
from __future__ import annotations

import math
import statistics
from dataclasses import dataclass
from typing import Callable

from .models import Anomaly, Series

METHODS = ("zscore", "mad", "ewma")
MAD_SCALE = 1.4826  # makes MAD comparable to a standard deviation for normal data


@dataclass
class DetectorConfig:
    window: int = 24            # history length for zscore / mad
    threshold: float = 4.0      # score needed to flag a point
    min_history: int = 12       # points needed before flagging
    min_delta: float = 5.0      # actual - expected must be at least this (money)
    min_ratio: float = 1.5      # actual / expected must be at least this
    alpha: float = 0.2          # EWMA smoothing factor (0 < alpha <= 1)
    direction: str = "up"       # "up" (spend spikes) or "both"
    exclude_anomalies: bool = True
    std_floor_ratio: float = 0.05   # std never below 5% of the baseline ...
    std_floor_abs: float = 0.01     # ... or 0.01, so flat series do not divide by ~0
    relearn_after: int = 0      # >0: accept a new level after this many flagged points in a row

    def validate(self) -> "DetectorConfig":
        if self.window < 2:
            raise ValueError("window must be >= 2")
        if self.threshold <= 0:
            raise ValueError("threshold must be > 0")
        if self.min_history < 2:
            raise ValueError("min_history must be >= 2")
        if not 0 < self.alpha <= 1:
            raise ValueError("alpha must be in (0, 1]")
        if self.direction not in ("up", "both"):
            raise ValueError("direction must be 'up' or 'both'")
        if self.min_ratio < 1:
            raise ValueError("min_ratio must be >= 1")
        if self.relearn_after < 0:
            raise ValueError("relearn_after must be >= 0")
        return self


def _floor(std: float, baseline: float, cfg: DetectorConfig) -> float:
    return max(std, abs(baseline) * cfg.std_floor_ratio, cfg.std_floor_abs)


def rolling_zscore(history: list[float], x: float, cfg: DetectorConfig) -> tuple[float, float]:
    """Return (expected, score) of x given the trailing window."""
    w = history[-cfg.window:]
    mean = statistics.fmean(w)
    std = statistics.stdev(w) if len(w) > 1 else 0.0
    return mean, (x - mean) / _floor(std, mean, cfg)


def mad_zscore(history: list[float], x: float, cfg: DetectorConfig) -> tuple[float, float]:
    w = history[-cfg.window:]
    med = statistics.median(w)
    mad = statistics.median(abs(v - med) for v in w) * MAD_SCALE
    return med, (x - med) / _floor(mad, med, cfg)


def _passes(actual: float, expected: float, score: float, cfg: DetectorConfig) -> bool:
    if cfg.direction == "up":
        if score < cfg.threshold:
            return False
        if actual - expected < cfg.min_delta:
            return False
        if expected > 0 and actual / expected < cfg.min_ratio:
            return False
        return True
    # both directions: drops matter too (e.g. a broken export or a dead service)
    if abs(score) < cfg.threshold or abs(actual - expected) < cfg.min_delta:
        return False
    if score > 0 and expected > 0 and actual / expected < cfg.min_ratio:
        return False
    return True


def _window_detector(fn: Callable[[list[float], float, DetectorConfig], tuple[float, float]]):
    def run(values: list[float], cfg: DetectorConfig) -> list[tuple[int, float, float]]:
        cfg.validate()
        hits: list[tuple[int, float, float]] = []
        history: list[float] = []
        streak = 0
        for i, x in enumerate(values):
            if len(history) >= cfg.min_history:
                expected, score = fn(history, x, cfg)
                if _passes(x, expected, score, cfg):
                    hits.append((i, expected, score))
                    streak += 1
                    relearn = cfg.relearn_after and streak >= cfg.relearn_after
                    history.append(expected if cfg.exclude_anomalies and not relearn else x)
                    continue
            streak = 0
            history.append(x)
        return hits
    return run


detect_zscore = _window_detector(rolling_zscore)
detect_mad = _window_detector(mad_zscore)


def detect_ewma(values: list[float], cfg: DetectorConfig) -> list[tuple[int, float, float]]:
    """EWMA control chart. Expected value is the EWMA before seeing x."""
    cfg.validate()
    hits: list[tuple[int, float, float]] = []
    if not values:
        return hits
    a = cfg.alpha
    seed = values[: cfg.min_history]
    mean = statistics.fmean(seed)
    var = statistics.pvariance(seed) if len(seed) > 1 else 0.0
    streak = 0
    for i, x in enumerate(values):
        if i < cfg.min_history:
            continue
        std = _floor(math.sqrt(var), mean, cfg)
        score = (x - mean) / std
        if _passes(x, mean, score, cfg):
            hits.append((i, mean, score))
            streak += 1
            relearn = cfg.relearn_after and streak >= cfg.relearn_after
            if cfg.exclude_anomalies and not relearn:
                continue          # do not let the spike drag the baseline up
        else:
            streak = 0
        diff = x - mean
        incr = a * diff
        mean = mean + incr
        var = (1 - a) * (var + diff * incr)
    return hits


DETECTORS = {"zscore": detect_zscore, "mad": detect_mad, "ewma": detect_ewma}


def severity_for(excess: float, score: float, levels: dict[str, float] | None = None) -> str:
    """Map money above baseline to a severity label (critical/high/medium/low)."""
    lv = levels or {"critical": 500.0, "high": 100.0, "medium": 20.0}
    if excess >= lv["critical"]:
        return "critical"
    if excess >= lv["high"]:
        return "high"
    if excess >= lv["medium"] or score >= 10:
        return "medium"
    return "low"


def detect(series: Series, methods: list[str] | tuple[str, ...] = METHODS, cfg: DetectorConfig | None = None,
           votes: int = 1, severity_levels: dict[str, float] | None = None) -> list[Anomaly]:
    """Run one or more detectors on a series and merge their hits.

    A point is reported when at least ``votes`` methods flag it. The expected
    value and score of the merged anomaly come from the method with the highest
    score.
    """
    cfg = (cfg or DetectorConfig()).validate()
    bad = [m for m in methods if m not in DETECTORS]
    if bad:
        raise ValueError(f"unknown method(s): {', '.join(bad)}")
    if not 1 <= votes <= len(methods):
        raise ValueError("votes must be between 1 and the number of methods")
    vals = series.values
    merged: dict[int, list[tuple[str, float, float]]] = {}
    for m in methods:
        for i, exp, score in DETECTORS[m](vals, cfg):
            merged.setdefault(i, []).append((m, exp, score))
    out: list[Anomaly] = []
    for i in sorted(merged):
        hits = merged[i]
        if len(hits) < votes:
            continue
        best = max(hits, key=lambda h: abs(h[2]))
        actual = vals[i]
        exp = round(best[1], 6)
        excess = max(0.0, actual - exp)
        out.append(Anomaly(series.key, series.provider, series.account, series.service, series.points[i].ts,
                           actual, exp, round(best[2], 3), sorted(h[0] for h in hits),
                           severity_for(excess, abs(best[2]), severity_levels), series.currency, series.granularity))
    return out


def group_incidents(anomalies: list[Anomaly], max_gap: int = 1) -> list[list[Anomaly]]:
    """Group consecutive anomalies of the same key into incidents.

    ``max_gap`` is the number of normal intervals allowed inside one incident.
    """
    from datetime import timedelta
    by_key: dict[str, list[Anomaly]] = {}
    for a in sorted(anomalies, key=lambda a: (a.key, a.ts)):
        by_key.setdefault(a.key, []).append(a)
    incidents: list[list[Anomaly]] = []
    for items in by_key.values():
        step = timedelta(hours=1) if items[0].granularity == "hour" else timedelta(days=1)
        cur = [items[0]]
        for a in items[1:]:
            if a.ts - cur[-1].ts <= step * (max_gap + 1):
                cur.append(a)
            else:
                incidents.append(cur)
                cur = [a]
        incidents.append(cur)
    incidents.sort(key=lambda inc: -sum(a.excess for a in inc))
    return incidents
