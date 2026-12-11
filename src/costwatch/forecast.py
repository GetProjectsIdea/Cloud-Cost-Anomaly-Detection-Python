"""Month-end spend forecast and budget checks.

Two simple, explainable forecasts:

* ``runrate`` - month-to-date spend plus the average of the last ``lookback``
  days multiplied by the days left. Good at catching a sudden jump.
* ``trend``   - least-squares line through this month's daily totals,
  extrapolated to month end. Good for steady growth.

The budget check reports the percentage of budget used now and forecast,
which alert thresholds (50/80/100 % by default) are crossed, and when the
budget runs out at the current rate.
"""
from __future__ import annotations

import calendar
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta

from .models import Series


@dataclass
class Forecast:
    month: str                 # "2026-11"
    as_of: str                 # last day with data (ISO date)
    days_elapsed: int
    days_in_month: int
    mtd: float                 # month-to-date spend
    daily_rate: float          # spend per day used for the projection
    projected: float           # forecast for the whole month
    method: str
    currency: str = "USD"
    budget: float | None = None
    pct_used: float | None = None        # mtd / budget * 100
    pct_projected: float | None = None   # projected / budget * 100
    thresholds_crossed: list[int] = field(default_factory=list)       # by actual spend
    thresholds_forecast: list[int] = field(default_factory=list)      # by forecast
    exhausted_on: str | None = None      # date the budget runs out at daily_rate
    status: str = "no-budget"            # ok / warning / over / no-budget

    def to_dict(self) -> dict:
        return asdict(self)


def daily_totals(series: Series | list[Series]) -> dict[date, float]:
    """Sum hourly or daily points into calendar-day totals (UTC)."""
    items = series if isinstance(series, list) else [series]
    out: dict[date, float] = defaultdict(float)
    for s in items:
        for p in s.points:
            out[p.ts.date()] += p.value
    return dict(sorted(out.items()))


def linear_fit(xs: list[float], ys: list[float]) -> tuple[float, float]:
    """Return (slope, intercept) of the least-squares line. One point -> flat line."""
    n = len(xs)
    if n == 0:
        raise ValueError("no points")
    if n == 1:
        return 0.0, ys[0]
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        return 0.0, my
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    return slope, my - slope * mx


def forecast_month(days: dict[date, float], budget: float | None = None, method: str = "runrate",
                   lookback: int = 7, as_of: date | None = None, thresholds: tuple[int, ...] = (50, 80, 100),
                   currency: str = "USD", partial_last_day: bool = False) -> Forecast:
    """Forecast spend for the month that contains ``as_of`` (default: last day in data).

    ``partial_last_day=True`` drops the last day from the rate because exports
    usually lag and today's total is incomplete.
    """
    if method not in ("runrate", "trend"):
        raise ValueError("method must be 'runrate' or 'trend'")
    if lookback < 1:
        raise ValueError("lookback must be >= 1")
    if budget is not None and budget <= 0:
        raise ValueError("budget must be > 0")
    if not days:
        raise ValueError("no data")
    as_of = as_of or max(days)
    first = as_of.replace(day=1)
    dim = calendar.monthrange(as_of.year, as_of.month)[1]
    month_days = [first + timedelta(days=i) for i in range(as_of.day)]
    vals = [days.get(d, 0.0) for d in month_days]
    mtd = sum(vals)
    rate_vals = vals[:-1] if partial_last_day and len(vals) > 1 else vals
    remaining = dim - as_of.day
    if method == "runrate":
        recent = rate_vals[-lookback:]
        rate = sum(recent) / len(recent)
        projected = mtd + rate * remaining
    else:
        xs = list(range(1, len(rate_vals) + 1))
        slope, icpt = linear_fit([float(x) for x in xs], rate_vals)
        future = [max(0.0, slope * d + icpt) for d in range(as_of.day + 1, dim + 1)]
        projected = mtd + sum(future)
        rate = (sum(future) / len(future)) if future else max(0.0, slope * as_of.day + icpt)
    fc = Forecast(month=f"{as_of.year:04d}-{as_of.month:02d}", as_of=as_of.isoformat(), days_elapsed=as_of.day,
                  days_in_month=dim, mtd=round(mtd, 2), daily_rate=round(rate, 2), projected=round(projected, 2),
                  method=method, currency=currency)
    if budget is not None:
        fc.budget = round(budget, 2)
        fc.pct_used = round(mtd / budget * 100, 1)
        fc.pct_projected = round(projected / budget * 100, 1)
        fc.thresholds_crossed = [t for t in sorted(thresholds) if mtd >= budget * t / 100]
        fc.thresholds_forecast = [t for t in sorted(thresholds) if projected >= budget * t / 100]
        if mtd >= budget:
            fc.exhausted_on = as_of.isoformat()
            fc.status = "over"
        else:
            if rate > 0:
                days_left = (budget - mtd) / rate
                ex = as_of + timedelta(days=max(1, int(-(-days_left // 1))))
                last = first.replace(day=dim)
                fc.exhausted_on = ex.isoformat() if ex <= last else None
            fc.status = "warning" if projected >= budget else "ok"
    return fc


def backtest(days: dict[date, float], method: str = "runrate", lookback: int = 7) -> float:
    """Mean absolute percentage error of the forecast made at each day of the
    last complete month in ``days`` versus that month's real total."""
    if not days:
        raise ValueError("no data")
    by_month: dict[tuple[int, int], dict[date, float]] = defaultdict(dict)
    for d, v in days.items():
        by_month[(d.year, d.month)][d] = v
    full = [m for m, dd in by_month.items() if len(dd) == calendar.monthrange(*m)[1]]
    if not full:
        raise ValueError("need at least one complete month")
    y, m = max(full)
    month = by_month[(y, m)]
    actual = sum(month.values())
    if actual == 0:
        raise ValueError("month total is zero")
    errs = []
    for d in sorted(month)[:-1]:
        fc = forecast_month({k: v for k, v in month.items() if k <= d}, method=method, lookback=lookback, as_of=d)
        errs.append(abs(fc.projected - actual) / actual)
    return round(sum(errs) / len(errs) * 100, 2)


def as_datetime_date(value: str | date | datetime | None) -> date | None:
    if value is None or isinstance(value, date) and not isinstance(value, datetime):
        return value  # type: ignore[return-value]
    if isinstance(value, datetime):
        return value.date()
    return date.fromisoformat(value)
