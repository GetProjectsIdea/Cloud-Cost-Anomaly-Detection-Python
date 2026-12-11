"""Synthetic GCP and AWS billing data with known, seeded incidents.

Used by the demo, the README screenshots and the tests. Nothing here talks
to a cloud provider. The incidents mirror common real-world runaway bills:

* ``vertex-runaway``  - a Vertex AI job stuck in a loop for 10 hours.
* ``gpu-left-on``     - an EC2 GPU instance left running after a training run.
* ``s3-egress``       - a short burst of S3 data transfer (public bucket hit).

Bedrock grows slowly (+1 %/day) and BigQuery has a nightly batch; neither
should be reported, which is what the false-positive tests check.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from .models import CostRecord

GCP_PROJECT = "student-ml-prod"
AWS_ACCOUNT = "123456789012"

# provider, account, service, base cost per hour (USD)
BASELINE = [
    ("gcp", GCP_PROJECT, "Vertex AI", 3.0),
    ("gcp", GCP_PROJECT, "Compute Engine", 1.8),
    ("gcp", GCP_PROJECT, "BigQuery", 0.6),
    ("gcp", GCP_PROJECT, "Cloud Storage", 0.4),
    ("aws", AWS_ACCOUNT, "Amazon EC2", 2.2),
    ("aws", AWS_ACCOUNT, "Amazon Bedrock", 1.2),
    ("aws", AWS_ACCOUNT, "Amazon S3", 0.3),
    ("aws", AWS_ACCOUNT, "AWS Lambda", 0.15),
]


@dataclass(frozen=True)
class Incident:
    name: str
    provider: str
    service: str
    start: datetime
    hours: int          # 0 = until the end of the data
    add_per_hour: float

    def active(self, ts: datetime) -> bool:
        if ts < self.start:
            return False
        return self.hours == 0 or ts < self.start + timedelta(hours=self.hours)


def default_incidents(start: datetime) -> list[Incident]:
    d = lambda day, hour: start + timedelta(days=day - 1, hours=hour)  # noqa: E731
    return [
        Incident("gpu-left-on", "aws", "Amazon EC2", d(18, 9), 0, 8.0),
        Incident("s3-egress", "aws", "Amazon S3", d(22, 14), 4, 45.0),
        Incident("vertex-runaway", "gcp", "Vertex AI", d(26, 1), 10, 240.0),
    ]


def diurnal(ts: datetime) -> float:
    """Daytime peak around 14:00 UTC and quieter weekends."""
    f = 1 + 0.25 * math.sin(2 * math.pi * (ts.hour - 8) / 24)
    return f * (0.8 if ts.weekday() >= 5 else 1.0)


def generate(start: datetime | None = None, days: int = 28, seed: int = 42, noise: float = 0.06,
             incidents: list[Incident] | None = None, providers: tuple[str, ...] = ("gcp", "aws")) -> list[CostRecord]:
    """Hourly records for ``days`` days starting at ``start`` (UTC midnight)."""
    if days < 1:
        raise ValueError("days must be >= 1")
    if not 0 <= noise < 1:
        raise ValueError("noise must be in [0, 1)")
    start = (start or datetime(2026, 11, 1, tzinfo=timezone.utc)).astimezone(timezone.utc)
    start = start.replace(hour=0, minute=0, second=0, microsecond=0)
    rng = random.Random(seed)
    incidents = default_incidents(start) if incidents is None else incidents
    out: list[CostRecord] = []
    for h in range(days * 24):
        ts = start + timedelta(hours=h)
        day_index = h // 24
        for provider, account, service, base in BASELINE:
            if provider not in providers:
                continue
            cost = base * diurnal(ts)
            if service == "Amazon Bedrock":
                cost *= 1.01 ** day_index
            if service == "BigQuery" and ts.hour == 2:
                cost *= 3.0   # nightly batch job: regular, not an anomaly
            cost *= max(0.0, rng.gauss(1.0, noise))
            for inc in incidents:
                if inc.provider == provider and inc.service == service and inc.active(ts):
                    cost += inc.add_per_hour * max(0.5, rng.gauss(1.0, 0.05))
            out.append(CostRecord(ts, provider, account, service, round(cost, 6), "USD"))
    return out


def to_daily(records: list[CostRecord]) -> list[CostRecord]:
    """Collapse hourly records into one record per day and service."""
    acc: dict[tuple, float] = {}
    for r in records:
        k = (r.ts.replace(hour=0, minute=0, second=0, microsecond=0), r.provider, r.account, r.service, r.currency)
        acc[k] = acc.get(k, 0.0) + r.cost
    return [CostRecord(ts, p, a, s, round(c, 6), cur) for (ts, p, a, s, cur), c in sorted(acc.items())]
