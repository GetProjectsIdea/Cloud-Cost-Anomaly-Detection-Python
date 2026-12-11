"""Alerts: build, de-duplicate and deliver.

Sinks:

* ``ConsoleSink``  - prints one line per alert.
* ``JsonlSink``    - appends alerts to a JSON-lines file (easy to audit).
* ``WebhookSink``  - Slack/Teams/Discord-style JSON POST. Dry-run by default;
  only https URLs are accepted, and the HTTP opener is injectable for tests.
* ``EmailStubSink``- builds a real e-mail message and saves it as ``.eml`` in
  an outbox folder. It never connects to an SMTP server; wire that up
  yourself once you are happy with the alerts.
"""
from __future__ import annotations

import json
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Callable, Iterable, Protocol
from urllib.parse import urlparse

from .forecast import Forecast
from .detectors import severity_for
from .models import Anomaly

SEVERITY_RANK = {"low": 0, "medium": 1, "high": 2, "critical": 3}


@dataclass
class Alert:
    rule: str            # "anomaly" or "budget"
    key: str             # series key or "budget"
    severity: str
    title: str
    message: str
    ts: str              # ISO timestamp of the event (not of sending)
    amount: float = 0.0  # money at stake (excess or overrun)
    currency: str = "USD"
    details: dict = field(default_factory=dict)

    @property
    def dedupe_key(self) -> str:
        return f"{self.rule}:{self.key}"

    def to_dict(self) -> dict:
        return asdict(self)


def money(v: float, cur: str = "USD") -> str:
    sym = {"USD": "$", "EUR": "€", "GBP": "£", "INR": "₹"}.get(cur.upper())
    return f"{sym}{v:,.2f}" if sym else f"{v:,.2f} {cur}"


def alerts_from_incidents(incidents: list[list[Anomaly]]) -> list[Alert]:
    """One alert per incident (a run of consecutive anomalies on one series)."""
    out = []
    for inc in incidents:
        first, last = inc[0], inc[-1]
        worst = max(inc, key=lambda a: SEVERITY_RANK[a.severity])
        excess = sum(a.excess for a in inc)
        sev = max(worst.severity, severity_for(excess, 0.0), key=lambda x: SEVERITY_RANK[x])
        peak = max(inc, key=lambda a: a.actual)
        unit = "hour" if first.granularity == "hour" else "day"
        span = f"{len(inc)} {unit}{'s' if len(inc) != 1 else ''}"
        ratio = "" if peak.expected <= 0 else f" ({peak.actual / peak.expected:.1f}x normal)"
        out.append(Alert(
            rule="anomaly", key=first.key, severity=sev,
            title=f"{first.service} spend spike on {first.account}",
            message=(f"{first.provider.upper()} {first.service} ({first.account}) spent {money(excess, first.currency)} "
                     f"above baseline over {span}, from {first.ts:%Y-%m-%d %H:%M} UTC. Peak {money(peak.actual, first.currency)}"
                     f"/{unit} vs expected {money(peak.expected, first.currency)}{ratio}. Detected by {', '.join(worst.methods)}."),
            ts=first.ts.isoformat(), amount=round(excess, 2), currency=first.currency,
            details={"start": first.ts.isoformat(), "end": last.ts.isoformat(), "points": len(inc),
                     "peak": peak.actual, "expected": peak.expected, "methods": sorted({m for a in inc for m in a.methods})}))
    return out


def alert_from_forecast(fc: Forecast) -> Alert | None:
    """Budget alert when a threshold is crossed (actual) or forecast to be crossed."""
    if fc.budget is None or (not fc.thresholds_crossed and not fc.thresholds_forecast):
        return None
    if fc.status == "over":
        sev, what = "critical", f"is over budget: {money(fc.mtd, fc.currency)} of {money(fc.budget, fc.currency)} ({fc.pct_used}%)"
    elif fc.status == "warning":
        sev = "high"
        what = (f"is forecast to reach {money(fc.projected, fc.currency)} ({fc.pct_projected}% of "
                f"{money(fc.budget, fc.currency)})" + (f"; budget runs out on {fc.exhausted_on}" if fc.exhausted_on else ""))
    else:
        top = max(fc.thresholds_crossed or [0])
        if not top:
            return None
        sev, what = "medium", f"has used {fc.pct_used}% of the {money(fc.budget, fc.currency)} budget"
    overrun = max(0.0, fc.projected - fc.budget)
    return Alert(rule="budget", key=f"budget:{fc.month}", severity=sev, title=f"Cloud budget {fc.month}",
                 message=f"Spend for {fc.month} {what}. Month-to-date {money(fc.mtd, fc.currency)}, "
                         f"rate {money(fc.daily_rate, fc.currency)}/day ({fc.method}).",
                 ts=f"{fc.as_of}T00:00:00+00:00", amount=round(overrun, 2), currency=fc.currency, details=fc.to_dict())


class Deduper:
    """Suppress repeat alerts for the same key within ``cooldown`` unless the
    severity goes up. State can be persisted to a JSON file between runs."""

    def __init__(self, cooldown: timedelta = timedelta(hours=6), state_file: str | Path | None = None):
        if cooldown < timedelta(0):
            raise ValueError("cooldown must be >= 0")
        self.cooldown = cooldown
        self.state_file = Path(state_file) if state_file else None
        self.state: dict[str, dict] = {}
        if self.state_file and self.state_file.exists():
            try:
                self.state = json.loads(self.state_file.read_text())
            except (OSError, json.JSONDecodeError):
                self.state = {}

    def should_send(self, alert: Alert, now: datetime) -> bool:
        prev = self.state.get(alert.dedupe_key)
        if prev:
            last = datetime.fromisoformat(prev["sent"])
            escalated = SEVERITY_RANK[alert.severity] > SEVERITY_RANK.get(prev["severity"], 0)
            if now - last < self.cooldown and not escalated:
                return False
        self.state[alert.dedupe_key] = {"sent": now.isoformat(), "severity": alert.severity}
        return True

    def filter(self, alerts: Iterable[Alert], now: datetime | None = None) -> list[Alert]:
        now = now or datetime.now(timezone.utc)
        out = [a for a in alerts if self.should_send(a, now)]
        self.save()
        return out

    def save(self) -> None:
        if self.state_file:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            self.state_file.write_text(json.dumps(self.state, indent=1, sort_keys=True))


class Sink(Protocol):
    def send(self, alert: Alert) -> str: ...


class ConsoleSink:
    def __init__(self, write: Callable[[str], object] = print):
        self.write = write

    def send(self, alert: Alert) -> str:
        line = f"[{alert.severity.upper()}] {alert.title}: {alert.message}"
        self.write(line)
        return line


class JsonlSink:
    def __init__(self, path: str | Path):
        self.path = Path(path)

    def send(self, alert: Alert) -> str:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(alert.to_dict(), ensure_ascii=False, sort_keys=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        return line


def webhook_payload(alert: Alert) -> dict:
    """Slack-compatible payload (also accepted by many chat tools via 'text')."""
    emoji = {"critical": ":rotating_light:", "high": ":warning:", "medium": ":large_orange_diamond:", "low": ":information_source:"}
    return {"text": f"{emoji.get(alert.severity, '')} *{alert.title}* ({alert.severity})\n{alert.message}".strip(),
            "costwatch": {"rule": alert.rule, "key": alert.key, "severity": alert.severity,
                          "amount": alert.amount, "currency": alert.currency, "ts": alert.ts}}


class WebhookSink:
    def __init__(self, url: str, dry_run: bool = True, opener: Callable | None = None, timeout: float = 10.0):
        u = urlparse(url)
        if u.scheme != "https" or not u.netloc:
            raise ValueError("webhook URL must be https://")
        self.url, self.dry_run, self.timeout = url, dry_run, timeout
        self.opener = opener or urllib.request.urlopen
        self.sent: list[dict] = []

    def send(self, alert: Alert) -> str:
        payload = webhook_payload(alert)
        self.sent.append(payload)
        if self.dry_run:
            return f"DRY-RUN webhook to {urlparse(self.url).netloc}: {payload['text'][:80]}"
        req = urllib.request.Request(self.url, data=json.dumps(payload).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "User-Agent": "costwatch/1.0"})
        with self.opener(req, timeout=self.timeout) as resp:
            status = getattr(resp, "status", 200)
        if status >= 300:
            raise RuntimeError(f"webhook returned HTTP {status}")
        return f"webhook {status}"


class EmailStubSink:
    """Writes alerts as .eml files. Never sends anything."""

    def __init__(self, outbox: str | Path, to: str, sender: str = "costwatch@localhost"):
        if "@" not in to:
            raise ValueError("recipient must be an e-mail address")
        self.outbox, self.to, self.sender = Path(outbox), to, sender

    def build(self, alert: Alert) -> EmailMessage:
        msg = EmailMessage()
        msg["Subject"] = f"[costwatch][{alert.severity}] {alert.title}"
        msg["From"], msg["To"] = self.sender, self.to
        msg.set_content(alert.message + "\n\n" + json.dumps(alert.details, indent=1, default=str))
        return msg

    def send(self, alert: Alert) -> str:
        self.outbox.mkdir(parents=True, exist_ok=True)
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in alert.dedupe_key)[:80]
        path = self.outbox / f"{alert.ts[:13].replace(':', '')}-{safe}.eml"
        path.write_bytes(bytes(self.build(alert)))
        return f"saved {path.name}"


def dispatch(alerts: Iterable[Alert], sinks: list) -> list[str]:
    log = []
    for a in alerts:
        for s in sinks:
            log.append(s.send(a))
    return log
