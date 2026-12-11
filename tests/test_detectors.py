import random

import pytest

from costwatch.detectors import (DETECTORS, METHODS, DetectorConfig, detect, detect_ewma, detect_mad, detect_zscore,
                                 group_incidents, mad_zscore, rolling_zscore, severity_for)
from conftest import make_series


def flat(n=48, level=10.0, noise=0.0, seed=1):
    rng = random.Random(seed)
    return [level * (1 + rng.gauss(0, noise)) if noise else level for _ in range(n)]


CFG = DetectorConfig(window=24, min_history=12, threshold=4.0, min_delta=5.0)


@pytest.mark.parametrize("method", METHODS)
def test_single_spike_found(method):
    v = flat(48, 10, 0.05)
    v[30] = 200
    hits = DETECTORS[method](v, CFG)
    assert [h[0] for h in hits] == [30]


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("seed", range(5))
def test_no_false_positive_on_noise(method, seed):
    assert DETECTORS[method](flat(200, 10, 0.06, seed), CFG) == []


@pytest.mark.parametrize("method", METHODS)
def test_flat_series_no_hits(method):
    assert DETECTORS[method](flat(60), CFG) == []


@pytest.mark.parametrize("method", METHODS)
def test_drop_ignored_when_direction_up(method):
    v = flat(48, 100, 0.02)
    v[30] = 0
    assert DETECTORS[method](v, CFG) == []


@pytest.mark.parametrize("method", METHODS)
def test_drop_found_when_direction_both(method):
    v = flat(48, 100, 0.02)
    v[30] = 0
    cfg = DetectorConfig(window=24, min_history=12, threshold=4.0, min_delta=5.0, direction="both")
    assert 30 in [h[0] for h in DETECTORS[method](v, cfg)]


@pytest.mark.parametrize("method", METHODS)
def test_min_history_respected(method):
    v = flat(48, 10, 0.05)
    v[5] = 500
    assert all(h[0] >= CFG.min_history for h in DETECTORS[method](v, CFG))


@pytest.mark.parametrize("method", METHODS)
def test_min_delta_suppresses_tiny_spikes(method):
    v = flat(48, 0.10, 0.05)
    v[30] = 3.0          # 30x but only $2.90 above baseline
    assert DETECTORS[method](v, CFG) == []
    cfg = DetectorConfig(window=24, min_history=12, threshold=4.0, min_delta=1.0)
    assert [h[0] for h in DETECTORS[method](v, cfg)] == [30]


@pytest.mark.parametrize("method", METHODS)
def test_min_ratio_suppresses_small_relative_change(method):
    v = flat(48, 1000, 0.001)
    v[30] = 1100          # big z on a very stable series, but only +10 %
    assert DETECTORS[method](v, CFG) == []


@pytest.mark.parametrize("method", METHODS)
def test_sustained_runaway_stays_flagged_with_exclusion(method):
    v = flat(60, 3, 0.05)
    for i in range(30, 40):
        v[i] = 240
    hits = [h[0] for h in DETECTORS[method](v, CFG)]
    assert hits == list(range(30, 40))


@pytest.mark.parametrize("method", ["zscore", "mad"])
def test_without_exclusion_runaway_becomes_normal(method):
    v = flat(80, 3, 0.05)
    for i in range(30, 70):
        v[i] = 240
    cfg = DetectorConfig(window=24, min_history=12, threshold=4.0, min_delta=5.0, exclude_anomalies=False)
    hits = [h[0] for h in DETECTORS[method](v, cfg)]
    assert 30 in hits and len(hits) < 40


@pytest.mark.parametrize("method", METHODS)
def test_relearn_after_accepts_new_level(method):
    v = flat(120, 3, 0.03)
    for i in range(30, 120):
        v[i] = 60
    cfg = DetectorConfig(window=24, min_history=12, threshold=4.0, min_delta=5.0, relearn_after=6)
    hits = [h[0] for h in DETECTORS[method](v, cfg)]
    assert hits[0] == 30
    assert len(hits) < 60


@pytest.mark.parametrize("method", METHODS)
def test_expected_value_close_to_baseline(method):
    v = flat(48, 10, 0.02)
    v[30] = 200
    (_, expected, score), = DETECTORS[method](v, CFG)
    assert expected == pytest.approx(10, rel=0.1)
    assert score > CFG.threshold


def test_rolling_zscore_math():
    mean, z = rolling_zscore([1, 2, 3, 4, 5], 8, DetectorConfig(window=5))
    assert mean == 3
    assert z == pytest.approx(5 / 1.5811388, rel=1e-6)


def test_rolling_zscore_uses_window_only():
    mean, _ = rolling_zscore([100] * 10 + [1, 1, 1], 1, DetectorConfig(window=3))
    assert mean == 1


def test_mad_zscore_math():
    med, z = mad_zscore([1, 2, 3, 4, 100], 10, DetectorConfig(window=5))
    assert med == 3
    assert z == pytest.approx(7 / 1.4826, rel=1e-6)


def test_mad_ignores_old_outlier():
    hist = [10] * 23 + [500]
    _, z_mad = mad_zscore(hist, 60, DetectorConfig(window=24))
    _, z_std = rolling_zscore(hist, 60, DetectorConfig(window=24))
    assert z_mad > z_std


def test_std_floor_prevents_division_by_zero():
    _, z = rolling_zscore([5.0] * 10, 5.0, DetectorConfig(window=10))
    assert z == 0
    _, z = rolling_zscore([0.0] * 10, 1.0, DetectorConfig(window=10))
    assert z == pytest.approx(100)


def test_ewma_empty():
    assert detect_ewma([], CFG) == []


def test_ewma_reacts_to_first_runaway_point():
    v = flat(30, 2, 0.05) + [50]
    assert [h[0] for h in detect_ewma(v, CFG)] == [30]


def test_ewma_tracks_slow_growth_without_alerts():
    v = [10 * 1.01 ** i for i in range(200)]
    assert detect_ewma(v, CFG) == []


@pytest.mark.parametrize("kwargs", [dict(window=1), dict(threshold=0), dict(min_history=1), dict(alpha=0),
                                    dict(alpha=1.5), dict(direction="down"), dict(min_ratio=0.5), dict(relearn_after=-1)])
def test_config_validation(kwargs):
    with pytest.raises(ValueError):
        DetectorConfig(**kwargs).validate()


@pytest.mark.parametrize("excess,score,expected", [(600, 5, "critical"), (500, 5, "critical"), (150, 5, "high"),
                                                   (25, 5, "medium"), (5, 12, "medium"), (5, 5, "low"), (0, 0, "low")])
def test_severity_for(excess, score, expected):
    assert severity_for(excess, score) == expected


def test_severity_custom_levels():
    assert severity_for(60, 5, {"critical": 50, "high": 10, "medium": 1}) == "critical"


def test_detect_merges_methods_and_votes():
    v = flat(48, 10, 0.05)
    v[30] = 200
    s = make_series(v)
    (a,) = detect(s, votes=3)
    assert a.methods == ["ewma", "mad", "zscore"]
    assert a.ts == s.points[30].ts and a.actual == 200
    assert a.excess == pytest.approx(190, rel=0.05)
    assert a.severity == "high"


def test_detect_votes_filters():
    v = flat(48, 10, 0.05)
    v[30] = 200
    assert len(detect(make_series(v), methods=["zscore"], votes=1)) == 1


def test_detect_unknown_method():
    with pytest.raises(ValueError):
        detect(make_series(flat(30)), methods=["prophet"])


@pytest.mark.parametrize("votes", [0, 4])
def test_detect_bad_votes(votes):
    with pytest.raises(ValueError):
        detect(make_series(flat(30)), votes=votes)


def test_anomaly_to_dict_and_ratio():
    v = flat(48, 10, 0.05)
    v[30] = 200
    a = detect(make_series(v))[0]
    d = a.to_dict()
    assert d["ts"].startswith("2026-11-02T06:00") and d["ratio"] > 15 and d["excess"] > 150


def test_anomaly_ratio_infinite_when_expected_zero():
    v = [0.0] * 30 + [50.0]
    a = detect(make_series(v))[0]
    assert a.to_dict()["ratio"] is None


def test_group_incidents_consecutive_and_gap():
    v = flat(80, 3, 0.03)
    for i in list(range(30, 35)) + [36] + list(range(60, 63)):
        v[i] = 200
    anoms = detect(make_series(v))
    inc = group_incidents(anoms, max_gap=1)
    assert [len(x) for x in inc] == [6, 3]
    inc0 = group_incidents(anoms, max_gap=0)
    assert sorted(len(x) for x in inc0) == [1, 3, 5]


def test_group_incidents_separate_keys():
    v = flat(48, 3, 0.03)
    v[30] = 200
    a = detect(make_series(v, key="gcp/p/A")) + detect(make_series(v, key="gcp/p/B"))
    assert len(group_incidents(a)) == 2


def test_group_incidents_sorted_by_excess():
    v1, v2 = flat(48, 3, 0.03), flat(48, 3, 0.03)
    v1[30], v2[30] = 50, 900
    a = detect(make_series(v1, key="gcp/p/A")) + detect(make_series(v2, key="gcp/p/B"))
    assert group_incidents(a)[0][0].service == "B"


def test_group_incidents_daily():
    v = flat(40, 100, 0.03, seed=3)
    v[20] = v[21] = 1000
    inc = group_incidents(detect(make_series(v, "day")))
    assert len(inc) == 1 and len(inc[0]) == 2


def test_group_incidents_empty():
    assert group_incidents([]) == []


def test_detect_on_mad_and_zscore_functions_directly():
    v = flat(40, 10, 0.05)
    v[25] = 300
    assert detect_zscore(v, CFG)[0][0] == 25
    assert detect_mad(v, CFG)[0][0] == 25
