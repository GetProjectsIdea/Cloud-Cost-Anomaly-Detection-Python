import socket
from datetime import datetime, timedelta, timezone

import pytest

from costwatch.models import Point, Series

T0 = datetime(2026, 11, 1, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Every test runs offline: opening a real socket fails the test."""
    def guard(*a, **k):
        raise RuntimeError("network access is not allowed in tests")
    monkeypatch.setattr(socket.socket, "connect", guard)
    monkeypatch.setattr(socket, "create_connection", guard)


def make_series(values, granularity="hour", key="gcp/p/Vertex AI", start=T0, currency="USD"):
    step = timedelta(hours=1) if granularity == "hour" else timedelta(days=1)
    provider, account, service = key.split("/", 2)
    return Series(key, provider, account, service, currency, granularity,
                  [Point(start + i * step, float(v)) for i, v in enumerate(values)])


@pytest.fixture
def series_factory():
    return make_series
