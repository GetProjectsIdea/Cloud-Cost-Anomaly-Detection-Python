from datetime import datetime, timedelta, timezone

import pytest

from costwatch.synth import BASELINE, Incident, default_incidents, diurnal, generate, to_daily

T0 = datetime(2026, 11, 1, tzinfo=timezone.utc)


def test_generate_is_deterministic():
    assert generate(days=2, seed=7) == generate(days=2, seed=7)
    assert generate(days=2, seed=7) != generate(days=2, seed=8)


def test_generate_row_count_and_range():
    recs = generate(days=3)
    assert len(recs) == 3 * 24 * len(BASELINE)
    assert min(r.ts for r in recs) == T0 and max(r.ts for r in recs) == T0 + timedelta(days=3) - timedelta(hours=1)


@pytest.mark.parametrize("providers,n", [(("gcp",), 4), (("aws",), 4), (("gcp", "aws"), 8)])
def test_generate_providers(providers, n):
    assert len({r.service for r in generate(days=1, providers=providers)}) == n


def test_costs_are_non_negative():
    assert all(r.cost >= 0 for r in generate(days=5, noise=0.5))


def test_start_is_normalised_to_midnight_utc():
    recs = generate(start=datetime(2026, 11, 1, 15, 30, tzinfo=timezone.utc), days=1)
    assert recs[0].ts == T0


def test_incident_windows():
    inc = Incident("x", "gcp", "Vertex AI", T0 + timedelta(hours=5), 2, 100)
    assert not inc.active(T0 + timedelta(hours=4))
    assert inc.active(T0 + timedelta(hours=5)) and inc.active(T0 + timedelta(hours=6))
    assert not inc.active(T0 + timedelta(hours=7))
    forever = Incident("y", "aws", "Amazon EC2", T0, 0, 1)
    assert forever.active(T0 + timedelta(days=300))


def test_default_incidents_dates():
    names = {i.name: i for i in default_incidents(T0)}
    assert names["vertex-runaway"].start == datetime(2026, 11, 26, 1, tzinfo=timezone.utc)
    assert names["vertex-runaway"].hours == 10
    assert names["gpu-left-on"].hours == 0


def test_runaway_adds_expected_money():
    with_inc = sum(r.cost for r in generate() if r.service == "Vertex AI")
    without = sum(r.cost for r in generate(incidents=[]) if r.service == "Vertex AI")
    assert with_inc - without == pytest.approx(2400, rel=0.05)


def test_diurnal_shape():
    weekday = datetime(2026, 11, 2, 14, tzinfo=timezone.utc)   # Monday 14:00
    weekend = datetime(2026, 11, 1, 14, tzinfo=timezone.utc)   # Sunday 14:00
    night = datetime(2026, 11, 2, 2, tzinfo=timezone.utc)
    assert diurnal(weekday) > diurnal(night)
    assert diurnal(weekend) == pytest.approx(diurnal(weekday) * 0.8)


def test_to_daily_preserves_totals():
    recs = generate(days=4)
    daily = to_daily(recs)
    assert len(daily) == 4 * len(BASELINE)
    assert sum(r.cost for r in daily) == pytest.approx(sum(r.cost for r in recs), rel=1e-6)
    assert all(r.ts.hour == 0 for r in daily)


@pytest.mark.parametrize("kwargs", [dict(days=0), dict(noise=1.0), dict(noise=-0.1)])
def test_generate_validation(kwargs):
    with pytest.raises(ValueError):
        generate(**kwargs)
