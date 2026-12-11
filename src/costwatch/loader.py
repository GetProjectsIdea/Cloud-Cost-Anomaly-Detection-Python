"""Load billing exports (GCP, AWS CUR, FOCUS) and turn them into time series.

Supported CSV layouts, detected from the header row:

* **GCP** Cloud Billing export to BigQuery, flattened to CSV
  (``usage_start_time``, ``service.description``, ``project.id``, ``cost``,
  ``currency``, optional ``credits_amount``).
* **AWS** Cost and Usage Report (legacy CUR column names such as
  ``lineItem/UsageStartDate``, ``lineItem/ProductCode``,
  ``lineItem/UnblendedCost``, ``lineItem/UsageAccountId``).
* **FOCUS** FinOps Open Cost and Usage Specification
  (``ChargePeriodStart``, ``ServiceName``, ``BilledCost``, ``SubAccountId``,
  ``BillingCurrency``). Both GCP and AWS can export FOCUS data.
"""
from __future__ import annotations

import csv
import io
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, Iterator

from .models import CostRecord, Point, Series

FORMATS = ("gcp", "aws", "focus")

# Canonical column name first, then accepted aliases (BigQuery cannot use dots
# in aliases, and AWS CUR 2.0 / Data Exports use snake_case names).
COLUMNS = {
    "gcp": {"ts": ("usage_start_time",), "service": ("service.description", "service_description"),
            "account": ("project.id", "project_id"), "cost": ("cost",), "currency": ("currency",),
            "credits": ("credits_amount", "credits")},
    "aws": {"ts": ("lineItem/UsageStartDate", "line_item_usage_start_date"),
            "service": ("lineItem/ProductCode", "line_item_product_code"),
            "account": ("lineItem/UsageAccountId", "line_item_usage_account_id"),
            "cost": ("lineItem/UnblendedCost", "line_item_unblended_cost"),
            "currency": ("lineItem/CurrencyCode", "line_item_currency_code"), "credits": ()},
    "focus": {"ts": ("ChargePeriodStart",), "service": ("ServiceName",), "account": ("SubAccountId",),
              "cost": ("BilledCost",), "currency": ("BillingCurrency",), "credits": ()},
}


def resolve_columns(fmt: str, header: Iterable[str]) -> dict[str, str | None]:
    """Map logical fields to the column names actually present in a header."""
    cols = {h.strip() for h in header}
    return {field: next((c for c in names if c in cols), None) for field, names in COLUMNS[fmt].items()}


# AWS CUR uses product codes; show friendly names in reports.
AWS_NAMES = {
    "AmazonEC2": "Amazon EC2", "AmazonS3": "Amazon S3", "AWSLambda": "AWS Lambda",
    "AmazonBedrock": "Amazon Bedrock", "AmazonRDS": "Amazon RDS", "AmazonSageMaker": "Amazon SageMaker",
    "AmazonCloudWatch": "Amazon CloudWatch", "AWSDataTransfer": "AWS Data Transfer",
}


class LoaderError(ValueError):
    """Raised for files that cannot be parsed."""


def detect_format(header: Iterable[str]) -> str:
    header = list(header)
    for fmt in FORMATS:
        found = resolve_columns(fmt, header)
        if found["ts"] and found["service"] and found["cost"]:
            return fmt
    raise LoaderError("unknown billing export format; expected GCP, AWS CUR or FOCUS columns")


def parse_ts(text: str) -> datetime:
    """Parse the timestamp styles used by GCP, AWS and FOCUS exports into aware UTC."""
    s = (text or "").strip()
    if not s:
        raise LoaderError("empty timestamp")
    if s.endswith(" UTC"):
        s = s[:-4]
    if s.endswith("Z") or s.endswith("z"):
        s = s[:-1] + "+00:00"
    s = s.replace("T", " ", 1) if "T" in s else s
    # AWS sometimes writes 2026-11-01T00:00:00.000Z
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        try:
            dt = datetime.strptime(s[:10], "%Y-%m-%d")
        except ValueError as exc:
            raise LoaderError(f"bad timestamp: {text!r}") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _num(text: str | None) -> float:
    if text is None or str(text).strip() == "":
        return 0.0
    try:
        return float(str(text).replace(",", ""))
    except ValueError as exc:
        raise LoaderError(f"bad number: {text!r}") from exc


def read_records(source: str | Path | io.TextIOBase, fmt: str | None = None) -> list[CostRecord]:
    """Read a CSV file (path or open text stream) into CostRecords."""
    if isinstance(source, (str, Path)):
        with open(source, newline="", encoding="utf-8-sig") as fh:
            return read_records(fh, fmt)
    reader = csv.DictReader(source)
    if not reader.fieldnames:
        raise LoaderError("empty file")
    fieldnames = [f.strip() for f in reader.fieldnames]
    fmt = fmt or detect_format(fieldnames)
    if fmt not in FORMATS:
        raise LoaderError(f"unsupported format {fmt!r}")
    cols = resolve_columns(fmt, fieldnames)
    missing = [COLUMNS[fmt][k][0] for k in ("ts", "service", "cost") if not cols[k]]
    if missing:
        raise LoaderError(f"missing columns for {fmt}: {', '.join(missing)}")
    out: list[CostRecord] = []
    for n, row in enumerate(reader, start=2):
        row = {(k or "").strip(): v for k, v in row.items()}
        try:
            cost = _num(row.get(cols["cost"]))
            if cols["credits"]:
                cost += _num(row.get(cols["credits"]))   # credits are negative in GCP exports
            service = (row.get(cols["service"]) or "unknown").strip() or "unknown"
            if fmt == "aws":
                service = AWS_NAMES.get(service, service)
            out.append(CostRecord(
                ts=parse_ts(row.get(cols["ts"], "")),
                provider=fmt,
                account=(row.get(cols["account"] or "") or "-").strip() or "-",
                service=service,
                cost=cost,
                currency=((row.get(cols["currency"] or "") or "USD").strip() or "USD").upper(),
            ))
        except LoaderError as exc:
            raise LoaderError(f"line {n}: {exc}") from None
    return out


def floor_ts(ts: datetime, granularity: str) -> datetime:
    if granularity == "hour":
        return ts.replace(minute=0, second=0, microsecond=0)
    if granularity == "day":
        return ts.replace(hour=0, minute=0, second=0, microsecond=0)
    raise ValueError(f"granularity must be 'hour' or 'day', not {granularity!r}")


def guess_granularity(records: list[CostRecord]) -> str:
    """'hour' when the export has sub-daily timestamps, otherwise 'day'."""
    return "hour" if any(r.ts.hour or r.ts.minute for r in records) else "day"


def _step(granularity: str) -> timedelta:
    return timedelta(hours=1) if granularity == "hour" else timedelta(days=1)


def build_series(records: list[CostRecord], granularity: str | None = None,
                 by: tuple[str, ...] = ("provider", "account", "service"),
                 fill_gaps: bool = True) -> list[Series]:
    """Aggregate records into one Series per key, sorted by total cost (desc).

    Missing intervals inside a series are filled with 0.0 so detectors see a
    regular time axis.
    """
    if not records:
        return []
    granularity = granularity or guess_granularity(records)
    for b in by:
        if b not in ("provider", "account", "service"):
            raise ValueError(f"cannot group by {b!r}")
    sums: dict[tuple, dict[datetime, float]] = defaultdict(lambda: defaultdict(float))
    meta: dict[tuple, tuple[str, str, str, str]] = {}
    for r in records:
        k = tuple(getattr(r, b) for b in by) + (r.currency,)
        sums[k][floor_ts(r.ts, granularity)] += r.cost
        meta[k] = (r.provider if "provider" in by else "*", r.account if "account" in by else "*",
                   r.service if "service" in by else "*", r.currency)
    lo = min(floor_ts(r.ts, granularity) for r in records)
    hi = max(floor_ts(r.ts, granularity) for r in records)
    step = _step(granularity)
    series = []
    for k, buckets in sums.items():
        provider, account, service, currency = meta[k]
        pts = []
        if fill_gaps:
            t = lo
            while t <= hi:
                pts.append(Point(t, round(buckets.get(t, 0.0), 6)))
                t += step
        else:
            pts = [Point(t, round(v, 6)) for t, v in sorted(buckets.items())]
        key = "/".join(x for x in (provider, account, service) if x != "*")
        series.append(Series(key, provider, account, service, currency, granularity, pts))
    series.sort(key=lambda s: (-s.total, s.key))
    return series


def total_series(series: list[Series]) -> Series:
    """Sum all series on the same time axis (one currency assumed)."""
    if not series:
        raise ValueError("no series")
    acc: dict[datetime, float] = defaultdict(float)
    for s in series:
        for p in s.points:
            acc[p.ts] += p.value
    cur = {s.currency for s in series}
    return Series("total", "*", "*", "All services", cur.pop() if len(cur) == 1 else "MIXED",
                  series[0].granularity, [Point(t, round(v, 6)) for t, v in sorted(acc.items())])


def iter_csv_rows(records: list[CostRecord], fmt: str) -> Iterator[dict]:
    """Inverse of read_records, used by the synthetic data generator."""
    cols = {k: (v[0] if v else None) for k, v in COLUMNS[fmt].items()}
    inv = {v: k for k, v in AWS_NAMES.items()}
    for r in records:
        if fmt == "gcp":
            ts = r.ts.strftime("%Y-%m-%d %H:%M:%S UTC")
        elif fmt == "aws":
            ts = r.ts.strftime("%Y-%m-%dT%H:%M:%SZ")
        else:
            ts = r.ts.strftime("%Y-%m-%dT%H:%M:%SZ")
        row = {cols["ts"]: ts, cols["service"]: inv.get(r.service, r.service) if fmt == "aws" else r.service,
               cols["account"]: r.account, cols["cost"]: f"{r.cost:.6f}", cols["currency"]: r.currency}
        if cols["credits"]:
            row[cols["credits"]] = "0"
        yield row


def write_csv(records: list[CostRecord], path_or_stream, fmt: str) -> None:
    cols = {k: (v[0] if v else None) for k, v in COLUMNS[fmt].items()}
    fields = [c for c in (cols["ts"], cols["account"], cols["service"], cols["cost"], cols["currency"], cols["credits"]) if c]
    if isinstance(path_or_stream, (str, Path)):
        with open(path_or_stream, "w", newline="", encoding="utf-8") as fh:
            return write_csv(records, fh, fmt)
    w = csv.DictWriter(path_or_stream, fieldnames=fields, lineterminator="\n")
    w.writeheader()
    for row in iter_csv_rows(records, fmt):
        w.writerow(row)
