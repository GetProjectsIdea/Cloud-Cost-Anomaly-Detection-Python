"""Command-line interface: ``costwatch demo | scan | forecast | backtest | generate``."""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timedelta, timezone
from importlib import resources
from pathlib import Path

from . import __version__
from .alerts import SEVERITY_RANK, ConsoleSink, Deduper, EmailStubSink, JsonlSink, WebhookSink, dispatch
from .analyze import analyze, default_config
from .detectors import METHODS
from .forecast import backtest, daily_totals, forecast_month
from .loader import FORMATS, LoaderError, build_series, guess_granularity, read_records, write_csv
from .policy import load_policy
from .report import render
from .synth import generate, to_daily

DEMO_BUDGET = 12000.0


def demo_policy_path() -> Path:
    return Path(str(resources.files("costwatch") / "data" / "demo-policy.json"))


def _methods(text: str) -> tuple[str, ...]:
    ms = tuple(m.strip() for m in text.split(",") if m.strip())
    bad = [m for m in ms if m not in METHODS]
    if not ms or bad:
        raise argparse.ArgumentTypeError(f"methods must be a comma list of {', '.join(METHODS)}")
    return ms


def _positive(text: str) -> float:
    v = float(text)
    if v <= 0:
        raise argparse.ArgumentTypeError("must be > 0")
    return v


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="costwatch", description="Cloud cost anomaly detection for GCP, AWS and FOCUS billing exports.")
    ap.add_argument("--version", action="version", version=f"costwatch {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--budget", type=_positive, help="monthly budget in the file's currency")
        p.add_argument("--granularity", choices=["hour", "day"], help="default: detect from timestamps")
        p.add_argument("--methods", type=_methods, default=METHODS, help="comma list: zscore,mad,ewma (default all)")
        p.add_argument("--votes", type=int, default=2, help="detectors that must agree (default 2)")
        p.add_argument("--threshold", type=_positive, help="score threshold (default 4 hourly, 3.5 daily)")
        p.add_argument("--window", type=int, help="history window in intervals")
        p.add_argument("--min-delta", type=float, help="ignore spikes smaller than this amount")
        p.add_argument("--forecast", choices=["runrate", "trend"], default="runrate")
        p.add_argument("--as-of", type=date.fromisoformat, help="forecast date (YYYY-MM-DD)")
        p.add_argument("--policy", help="JSON spend-cap policy (dry run only)")
        p.add_argument("--format", choices=["text", "json", "md", "html"], default="text")
        p.add_argument("--out", help="write the report to this file")
        p.add_argument("--fail-on", choices=list(SEVERITY_RANK), help="exit 1 if an alert has at least this severity")
        p.add_argument("--alerts-jsonl", help="append alerts to this JSON-lines file")
        p.add_argument("--webhook", help="https webhook URL for alerts (dry run unless --send)")
        p.add_argument("--send", action="store_true", help="really POST to --webhook")
        p.add_argument("--email-outbox", help="save alert e-mails as .eml files in this folder (never sent)")
        p.add_argument("--email-to", default="finops@example.com")
        p.add_argument("--state", help="dedupe state file; repeat alerts are suppressed during --cooldown-hours")
        p.add_argument("--cooldown-hours", type=float, default=6.0)
        p.add_argument("--no-colour", action="store_true")

    p = sub.add_parser("demo", help="run on built-in synthetic GCP + AWS data with seeded incidents")
    common(p)
    p.add_argument("--seed", type=int, default=42)
    p.set_defaults(budget=None)

    p = sub.add_parser("scan", help="analyse one or more billing export CSV files")
    p.add_argument("files", nargs="+")
    p.add_argument("--input-format", choices=FORMATS, help="default: detect from the header")
    common(p)

    p = sub.add_parser("forecast", help="month-end forecast against a budget")
    p.add_argument("files", nargs="+")
    p.add_argument("--budget", type=_positive)
    p.add_argument("--method", choices=["runrate", "trend"], default="runrate")
    p.add_argument("--lookback", type=int, default=7)
    p.add_argument("--as-of", type=date.fromisoformat)

    p = sub.add_parser("backtest", help="forecast error (MAPE) on the last complete month")
    p.add_argument("files", nargs="+")
    p.add_argument("--method", choices=["runrate", "trend"], default="runrate")
    p.add_argument("--lookback", type=int, default=7)

    p = sub.add_parser("generate", help="write synthetic billing data (GCP, AWS or FOCUS layout)")
    p.add_argument("--format", choices=FORMATS, default="gcp", dest="fmt")
    p.add_argument("--provider", choices=["gcp", "aws", "both"], default=None,
                   help="which cloud's services to include (default: gcp for gcp, aws for aws, both for focus)")
    p.add_argument("--granularity", choices=["hour", "day"], default="hour")
    p.add_argument("--days", type=int, default=28)
    p.add_argument("--start", type=date.fromisoformat, default=date(2026, 11, 1))
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--no-incidents", action="store_true")
    p.add_argument("--out", required=True)
    return ap


def _load(files: list[str], fmt: str | None = None):
    recs = []
    for f in files:
        recs.extend(read_records(f, fmt))
    if not recs:
        raise LoaderError("no rows in input")
    return recs


def _run_analysis(args, records) -> int:
    gran = args.granularity or guess_granularity(records)
    cfg = default_config(gran)
    if args.threshold:
        cfg.threshold = args.threshold
    if args.window:
        cfg.window = args.window
    if args.min_delta is not None:
        cfg.min_delta = args.min_delta
    rules = load_policy(args.policy) if args.policy else None
    res = analyze(records, budget=args.budget, granularity=gran, methods=args.methods, votes=args.votes, cfg=cfg,
                  forecast_method=args.forecast, as_of=args.as_of, rules=rules)
    colour = not args.no_colour and args.out is None and args.format == "text" and sys.stdout.isatty()
    text = render(res, args.format, colour=colour)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"wrote {args.out} ({len(res.incidents)} incident(s), budget {res.forecast.status})")
    else:
        print(text)
    alerts = res.alerts
    if args.state:
        alerts = Deduper(timedelta(hours=args.cooldown_hours), args.state).filter(alerts)
    sinks = []
    if args.alerts_jsonl:
        sinks.append(JsonlSink(args.alerts_jsonl))
    if args.webhook:
        sinks.append(WebhookSink(args.webhook, dry_run=not args.send))
    if args.email_outbox:
        sinks.append(EmailStubSink(args.email_outbox, args.email_to))
    if sinks:
        for line in dispatch(alerts, sinks):
            if line.startswith(("DRY-RUN", "webhook", "saved")):
                print(line, file=sys.stderr)
    if args.fail_on and any(SEVERITY_RANK[a.severity] >= SEVERITY_RANK[args.fail_on] for a in alerts):
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.cmd == "demo":
            if args.budget is None:
                args.budget = DEMO_BUDGET
            if args.policy is None:
                args.policy = str(demo_policy_path())
            recs = generate(seed=args.seed)
            if args.granularity == "day":
                recs = to_daily(recs)
            return _run_analysis(args, recs)
        if args.cmd == "scan":
            return _run_analysis(args, _load(args.files, args.input_format))
        if args.cmd == "forecast":
            recs = _load(args.files)
            series = build_series(recs, "day")
            cur = {s.currency for s in series}
            fc = forecast_month(daily_totals(series), budget=args.budget, method=args.method, lookback=args.lookback,
                                as_of=args.as_of, currency=cur.pop() if len(cur) == 1 else "MIXED")
            print(json.dumps(fc.to_dict(), indent=2))
            return 1 if fc.status in ("warning", "over") else 0
        if args.cmd == "backtest":
            recs = _load(args.files)
            mape = backtest(daily_totals(build_series(recs, "day")), method=args.method, lookback=args.lookback)
            print(f"MAPE ({args.method}, lookback {args.lookback}): {mape}%")
            return 0
        if args.cmd == "generate":
            if args.days < 1:
                raise ValueError("--days must be >= 1")
            prov = args.provider or {"gcp": "gcp", "aws": "aws", "focus": "both"}[args.fmt]
            provs = ("gcp", "aws") if prov == "both" else (prov,)
            start = datetime(args.start.year, args.start.month, args.start.day, tzinfo=timezone.utc)
            recs = generate(start=start, days=args.days, seed=args.seed, providers=provs,
                            incidents=[] if args.no_incidents else None)
            if args.granularity == "day":
                recs = to_daily(recs)
            Path(args.out).parent.mkdir(parents=True, exist_ok=True)
            write_csv(recs, args.out, args.fmt)
            adj = "hourly" if args.granularity == "hour" else "daily"
            print(f"wrote {len(recs)} rows to {args.out} ({args.fmt}, {adj})")
            return 0
    except (LoaderError, ValueError, OSError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 2  # pragma: no cover


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
