"""Plain data classes shared by every module."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime


@dataclass(frozen=True)
class CostRecord:
    """One billing line, normalised from any supported export format."""

    ts: datetime          # usage start time, timezone-aware UTC
    provider: str         # "gcp", "aws" or "focus"
    account: str          # GCP project id / AWS account id / FOCUS sub-account
    service: str          # e.g. "Vertex AI", "Amazon EC2"
    cost: float           # cost in `currency` (credits already applied)
    currency: str = "USD"


@dataclass
class Point:
    ts: datetime
    value: float


@dataclass
class Series:
    """A time series of cost for one (provider, account, service) key."""

    key: str
    provider: str
    account: str
    service: str
    currency: str
    granularity: str      # "hour" or "day"
    points: list[Point] = field(default_factory=list)

    @property
    def values(self) -> list[float]:
        return [p.value for p in self.points]

    @property
    def total(self) -> float:
        return sum(self.values)


@dataclass
class Anomaly:
    key: str
    provider: str
    account: str
    service: str
    ts: datetime
    actual: float
    expected: float
    score: float          # z-like score from the detector
    methods: list[str]
    severity: str
    currency: str = "USD"
    granularity: str = "hour"

    @property
    def excess(self) -> float:
        """Spend above the expected baseline for this interval."""
        return max(0.0, self.actual - self.expected)

    @property
    def ratio(self) -> float:
        return self.actual / self.expected if self.expected > 0 else float("inf")

    def to_dict(self) -> dict:
        d = asdict(self)
        d["ts"] = self.ts.isoformat()
        d["excess"] = round(self.excess, 4)
        d["ratio"] = None if self.ratio == float("inf") else round(self.ratio, 3)
        return d
