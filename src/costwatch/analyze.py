"""Glue: records -> series -> anomalies -> incidents -> alerts -> forecast -> policy."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from .alerts import Alert, alert_from_forecast, alerts_from_incidents
from .detectors import DetectorConfig, METHODS, detect, group_incidents
from .forecast import Forecast, daily_totals, forecast_month
from .loader import build_series, guess_granularity
from .models import Anomaly, CostRecord, Series
from .policy import PlannedAction, Rule, evaluate


@dataclass
class Result:
    granularity: str
    currency: str
    series: list[Series]
    anomalies: list[Anomaly]
    incidents: list[list[Anomaly]]
    alerts: list[Alert]
    forecast: Forecast
    planned: list[PlannedAction] = field(default_factory=list)
    methods: tuple[str, ...] = METHODS
    warnings: list[str] = field(default_factory=list)

    @property
    def excess_total(self) -> float:
        return round(sum(a.excess for a in self.anomalies), 2)

    @property
    def start(self):
        return min(s.points[0].ts for s in self.series)

    @property
    def end(self):
        return max(s.points[-1].ts for s in self.series)


def default_config(granularity: str) -> DetectorConfig:
    if granularity == "hour":
        return DetectorConfig(window=24, min_history=12, threshold=4.0, min_delta=5.0, alpha=0.2)
    return DetectorConfig(window=14, min_history=7, threshold=3.5, min_delta=20.0, alpha=0.3)


def analyze(records: list[CostRecord], budget: float | None = None, granularity: str | None = None,
            methods: tuple[str, ...] | list[str] = METHODS, votes: int = 2, cfg: DetectorConfig | None = None,
            forecast_method: str = "runrate", lookback: int = 7, as_of: date | None = None,
            rules: list[Rule] | None = None, max_gap: int = 1) -> Result:
    if not records:
        raise ValueError("no billing records")
    granularity = granularity or guess_granularity(records)
    series = build_series(records, granularity)
    warnings = []
    currencies = sorted({s.currency for s in series})
    if len(currencies) > 1:
        warnings.append(f"mixed currencies {', '.join(currencies)}: totals and the forecast mix them; split the file per currency")
    cfg = cfg or default_config(granularity)
    votes = min(votes, len(methods))
    anomalies: list[Anomaly] = []
    for s in series:
        anomalies.extend(detect(s, methods, cfg, votes=votes))
    anomalies.sort(key=lambda a: (a.ts, a.key))
    incidents = group_incidents(anomalies, max_gap=max_gap)
    alerts = alerts_from_incidents(incidents)
    currency = currencies[0] if len(currencies) == 1 else "MIXED"
    fc = forecast_month(daily_totals(series), budget=budget, method=forecast_method, lookback=lookback,
                        as_of=as_of, currency=currency)
    b = alert_from_forecast(fc)
    if b:
        alerts.insert(0, b)
    planned = evaluate(rules, series, lookback) if rules else []
    return Result(granularity, currency, series, anomalies, incidents, alerts, fc, planned, tuple(methods), warnings)
