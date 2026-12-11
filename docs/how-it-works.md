# How costwatch works

## 1. From billing lines to series

Each CSV row becomes a `CostRecord(ts, provider, account, service, cost, currency)`. GCP credits (negative numbers in `credits_amount`) are added to the cost. Records are summed per `(provider, account, service, currency)` into hourly or daily buckets, and missing buckets are filled with zero so every series has a regular time axis.

## 2. Detectors

Let `x_t` be the cost at interval `t` and `H` the baseline history before it.

* **Rolling z-score**: `z = (x_t - mean(H_w)) / max(std(H_w), 0.05 * mean, 0.01)` where `H_w` is the last `w` values.
* **MAD z-score**: `z = (x_t - median(H_w)) / max(1.4826 * MAD(H_w), ...)`. The median and MAD ignore a few extreme values, so last week's spike does not hide today's.
* **EWMA control chart**: `m_t = m_{t-1} + a (x_t - m_{t-1})`, `v_t = (1 - a)(v_{t-1} + a (x_t - m_{t-1})^2)`, `z = (x_t - m_{t-1}) / sqrt(v_{t-1})`.

The floor on the spread stops perfectly flat series from producing infinite scores.

A point is flagged when `z >= threshold`, `x_t - expected >= min_delta` and `x_t / expected >= min_ratio`. With `direction="both"` large drops are flagged too (useful to notice a broken export).

**Anomaly exclusion.** When a point is flagged, the baseline receives the expected value instead of `x_t`. Without this, a runaway job would raise the mean and standard deviation within a few hours and the rest of the incident would look normal. `relearn_after=N` accepts a new level after `N` flagged points in a row, for planned changes such as a new production service.

**Voting.** `detect()` runs several methods and keeps points that at least `votes` of them flag (default: 2 of 3). The reported expected value and score come from the method with the highest score.

**Incidents and severity.** Consecutive anomalies on the same series (allowing `max_gap` normal points) form one incident. Severity is based on money above baseline: critical >= 500, high >= 100, medium >= 20, otherwise low. An incident takes the higher of its worst point and its total excess.

## 3. Forecast

* **Run-rate**: `projected = MTD + mean(last k days) * days_left`.
* **Trend**: least-squares line through this month's daily totals, summed over the remaining days (negative values clamped to zero).

Budget status: `ok` (forecast below budget), `warning` (forecast at or above budget), `over` (month-to-date already above budget). `exhausted_on` is the first day on which cumulative spend reaches the budget at the current rate. `backtest()` replays the last complete month day by day and reports the mean absolute percentage error.

## 4. Alerts and dedupe

Incidents and budget results become `Alert` objects. `Deduper` keeps the last send time and severity per `rule:key`. A repeat inside the cooldown is suppressed unless the severity went up.

## 5. Spend-cap policy

Rules match series by glob (`provider`, `account`, `service`). A wildcard service sums all matching services per account or project. Limits: `max_hourly` (peak of the last 72 hours), `max_daily` (last day) and `max_month_forecast`. Triggered rules produce a `PlannedAction` with a command template and a warning. `dry_run` is always `True`, and the safety tests check that no code path can run a command.

## 6. Why not just use the cloud's own tools?

Use them as well. AWS Cost Anomaly Detection and Google Cloud's cost anomaly view are free and run on the provider's data. Both still depend on billing data that arrives hours later, and budgets on their own do not stop spending. Spend caps exist only for some services. costwatch is a transparent, testable version you can study, tune and run on exports from both clouds at once.
