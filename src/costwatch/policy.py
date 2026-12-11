"""Dry-run spend-cap policy.

A policy is a list of rules. When a rule's limit is exceeded, costwatch
prints the action it *would* take and the exact command you could run.
It never runs anything: this module does not import subprocess, does not
call cloud APIs and has no "execute" mode. Turning money off is a human
decision (disabling an API or unlinking billing can break production).

Example policy (JSON)::

    {"rules": [
      {"name": "Vertex AI hourly cap", "provider": "gcp", "service": "Vertex AI",
       "max_hourly": 50, "action": "pause_service"},
      {"name": "Whole GCP month", "provider": "gcp", "max_month_forecast": 2000,
       "action": "spend_cap"}
    ]}
"""
from __future__ import annotations

import fnmatch
import json
import shlex
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .forecast import daily_totals, forecast_month
from .models import Series

ACTIONS = ("notify", "spend_cap", "pause_service", "unlink_billing", "stop_instances", "block_model_access")

GCP_APIS = {
    "Vertex AI": "aiplatform.googleapis.com",
    "Gemini API": "generativelanguage.googleapis.com",
    "Compute Engine": "compute.googleapis.com",
    "BigQuery": "bigquery.googleapis.com",
    "Cloud Storage": "storage.googleapis.com",
    "Cloud Run": "run.googleapis.com",
    "Cloud Functions": "cloudfunctions.googleapis.com",
    "Kubernetes Engine": "container.googleapis.com",
}

WARNINGS = {
    "pause_service": "Disabling an API stops every workload in the project that uses it.",
    "unlink_billing": "Unlinking billing shuts down all paid resources in the project; some may be deleted.",
    "stop_instances": "Stopped instances keep their disks (and disk charges); check what runs on them first.",
    "block_model_access": "Blocks all model calls for the role, including legitimate production traffic.",
    "spend_cap": "Spend caps only exist for some services and are not instant; set them below what you can afford.",
    "notify": "",
}


@dataclass
class Rule:
    name: str
    action: str = "notify"
    provider: str = "*"
    account: str = "*"
    service: str = "*"
    max_hourly: float | None = None
    max_daily: float | None = None
    max_month_forecast: float | None = None

    def __post_init__(self):
        if self.action not in ACTIONS:
            raise ValueError(f"rule {self.name!r}: unknown action {self.action!r}")
        if self.max_hourly is None and self.max_daily is None and self.max_month_forecast is None:
            raise ValueError(f"rule {self.name!r}: set max_hourly, max_daily or max_month_forecast")
        for k in ("max_hourly", "max_daily", "max_month_forecast"):
            v = getattr(self, k)
            if v is not None and v <= 0:
                raise ValueError(f"rule {self.name!r}: {k} must be > 0")

    def matches(self, s: Series) -> bool:
        return all(fnmatch.fnmatch(getattr(s, f).lower(), getattr(self, f).lower())
                   for f in ("provider", "account", "service"))


@dataclass
class PlannedAction:
    rule: str
    key: str
    action: str
    reason: str
    command: str
    warning: str
    dry_run: bool = field(default=True, init=False)   # always True; there is no execute mode

    def to_dict(self) -> dict:
        return asdict(self)


def load_policy(path_or_dict: str | Path | dict) -> list[Rule]:
    data = path_or_dict if isinstance(path_or_dict, dict) else json.loads(Path(path_or_dict).read_text())
    rules = data.get("rules")
    if not isinstance(rules, list) or not rules:
        raise ValueError("policy needs a non-empty 'rules' list")
    allowed = set(Rule.__dataclass_fields__)
    out = []
    for i, r in enumerate(rules):
        if not isinstance(r, dict) or "name" not in r:
            raise ValueError(f"rule #{i + 1} needs a name")
        extra = set(r) - allowed
        if extra:
            raise ValueError(f"rule {r['name']!r}: unknown field(s) {', '.join(sorted(extra))}")
        out.append(Rule(**r))
    return out


def command_for(action: str, s: Series) -> str:
    q = shlex.quote
    if action == "notify":
        return "(no command: notification only)"
    if s.provider in ("gcp", "focus") and action == "pause_service":
        if s.service == "*":
            return f"# pause_service needs one service; list them: gcloud services list --enabled --project={q(s.account)}"
        api = GCP_APIS.get(s.service)
        if not api:
            return f"# find the API name for {s.service!r}: gcloud services list --enabled --project={q(s.account)}"
        return f"gcloud services disable {api} --project={q(s.account)}"
    if s.provider in ("gcp", "focus") and action == "unlink_billing":
        return f"gcloud billing projects unlink {q(s.account)}"
    if action == "spend_cap":
        if s.provider == "aws":
            return f"# AWS console > Billing and Cost Management > Budgets: create a budget with a budget action for account {s.account}"
        what = "each eligible service" if s.service == "*" else repr(s.service)
        return f"# Cloud console > Billing > Budgets & alerts: create a spend cap budget for {what} in project {s.account}"
    if s.provider == "aws" and action == "stop_instances":
        return "aws ec2 stop-instances --instance-ids <instance-ids>  # list them first: aws ec2 describe-instances"
    if s.provider == "aws" and action == "block_model_access":
        return "aws iam attach-role-policy --role-name <role> --policy-arn <deny-bedrock-invoke-policy-arn>"
    return f"# action {action!r} has no command template for provider {s.provider!r}; do it in the console"


def _combine(items: list[Series], provider: str, account: str) -> Series:
    acc: dict = {}
    for s in items:
        for p in s.points:
            acc[p.ts] = acc.get(p.ts, 0.0) + p.value
    from .models import Point
    return Series(f"{provider}/{account}", provider, account, "*", items[0].currency, items[0].granularity,
                  [Point(t, v) for t, v in sorted(acc.items())])


def targets(rule: Rule, series: list[Series]) -> list[Series]:
    """Series a rule applies to. A wildcard service pattern means "the whole
    account/project": matching services are summed per (provider, account)."""
    matched = [s for s in series if rule.matches(s) and s.points]
    if not any(c in rule.service for c in "*?["):
        return matched
    groups: dict[tuple[str, str], list[Series]] = {}
    for s in matched:
        groups.setdefault((s.provider, s.account), []).append(s)
    return [_combine(v, p, a) for (p, a), v in sorted(groups.items())]


def evaluate(rules: list[Rule], series: list[Series], budget_lookback: int = 7,
             recent_hours: int = 72) -> list[PlannedAction]:
    """Check every rule against its target series and plan actions.

    ``max_hourly`` looks at the peak of the last ``recent_hours`` hours (three
    days by default, so a weekend runaway is still caught on Monday);
    ``max_daily`` looks at the last day; ``max_month_forecast`` uses the
    run-rate forecast for the current month.
    """
    if recent_hours < 1:
        raise ValueError("recent_hours must be >= 1")
    planned: list[PlannedAction] = []
    for rule in rules:
        for s in targets(rule, series):
            reasons = []
            if rule.max_hourly is not None and s.granularity == "hour":
                peak = max(s.points[-recent_hours:], key=lambda p: p.value)
                if peak.value > rule.max_hourly:
                    reasons.append(f"hourly spend {peak.value:,.2f} at {peak.ts:%Y-%m-%d %H:00} UTC > cap {rule.max_hourly:,.2f}")
            days = daily_totals(s)
            if rule.max_daily is not None:
                d, v = list(days.items())[-1]
                if v > rule.max_daily:
                    reasons.append(f"daily spend {v:,.2f} on {d} > cap {rule.max_daily:,.2f}")
            if rule.max_month_forecast is not None:
                fc = forecast_month(days, lookback=budget_lookback)
                if fc.projected > rule.max_month_forecast:
                    reasons.append(f"month forecast {fc.projected:,.2f} > cap {rule.max_month_forecast:,.2f}")
            if reasons:
                planned.append(PlannedAction(rule.name, s.key, rule.action, "; ".join(reasons),
                                             command_for(rule.action, s), WARNINGS[rule.action]))
    return planned


def format_plan(planned: list[PlannedAction]) -> str:
    if not planned:
        return "Spend-cap policy: no rule triggered."
    lines = ["Spend-cap policy (DRY RUN - nothing was executed):"]
    for p in planned:
        lines.append(f"  * {p.rule} [{p.key}] -> {p.action}")
        lines.append(f"    why:  {p.reason}")
        lines.append(f"    would run: {p.command}")
        if p.warning:
            lines.append(f"    note: {p.warning}")
    return "\n".join(lines)
