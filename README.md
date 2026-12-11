# Cloud Cost Anomaly Detection in Python

[![CI](https://github.com/GetProjectsIdea/Cloud-Cost-Anomaly-Detection-Python/actions/workflows/ci.yml/badge.svg)](https://github.com/GetProjectsIdea/Cloud-Cost-Anomaly-Detection-Python/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.10%20to%203.13-blue) ![License: MIT](https://img.shields.io/badge/license-MIT-green) ![Dependencies: none](https://img.shields.io/badge/dependencies-none-brightgreen)

`costwatch` is a small, explainable **cloud cost anomaly detection** tool in Python. Feed it a billing export from **Google Cloud**, **AWS** or any **FOCUS** file and it finds runaway spend (a model job stuck in a loop, a GPU instance left on, a burst of data transfer), forecasts the month against your budget, raises de-duplicated alerts and prints the spend-cap action it *would* take.

* **Loads** GCP Cloud Billing exports (BigQuery to CSV), AWS Cost and Usage Reports (legacy and CUR 2.0 column names) and FinOps FOCUS files. Hourly or daily.
* **Detects** spikes with three classic methods: rolling **z-score**, robust **MAD** z-score and an **EWMA** control chart. By default two of three must agree. A runaway that lasts ten hours stays flagged for ten hours instead of becoming the "new normal".
* **Forecasts** month-end spend (run-rate or linear trend), shows the percentage of budget used and forecast, and the day the budget runs out. A backtest command measures forecast error.
* **Alerts** go to the console, a JSON-lines file, a Slack-style webhook (dry run unless you pass `--send`) or `.eml` files in an outbox. A dedupe state file stops alert storms.
* **Spend-cap policy** in JSON. Rules plan actions such as "disable the Vertex AI API" or "stop EC2 instances" and print the exact command. **Nothing is ever executed.**
* **Reports** in text, Markdown, JSON and a self-contained HTML page with charts. Optional Flask dashboard.
* **Tests** run offline, and CI covers Python 3.10 to 3.13. No runtime dependencies.

Full tutorial: **https://getprojects.org/cloud-cost-anomaly-detection-python/**

![HTML report from costwatch](docs/screenshots/html-report.webp)

> **Safe by design.** costwatch only reads an exported billing file. It does not call cloud APIs, needs no cloud credentials and never runs the commands in its spend-cap plan. Turning services off is a human decision, because disabling an API or unlinking billing can break production.

## Install

```bash
git clone https://github.com/GetProjectsIdea/Cloud-Cost-Anomaly-Detection-Python.git
cd Cloud-Cost-Anomaly-Detection-Python
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e ".[dev]"            # add ,web for the Flask dashboard: ".[dev,web]"
```

## Usage

```bash
# Demo: 28 days of synthetic hourly GCP + AWS billing with three seeded incidents
costwatch demo
costwatch demo --format html --out report.html

# Your own exports (format is detected from the header row)
costwatch scan gcp-billing.csv --budget 500
costwatch scan aws-cur.csv gcp-billing.csv --budget 1200 --format md --out report.md
costwatch scan billing.csv --methods zscore,ewma --votes 1 --threshold 3.5 --min-delta 2
costwatch scan billing.csv --policy examples/policy.json          # dry-run spend caps
costwatch scan billing.csv --fail-on high                          # exit 1 for CI / cron

# Alerts (webhook is a dry run unless --send is given)
costwatch scan billing.csv --alerts-jsonl alerts.jsonl --state costwatch-state.json
costwatch scan billing.csv --webhook https://hooks.slack.com/services/XXX --send
costwatch scan billing.csv --email-outbox outbox/ --email-to finops@example.com

# Forecast and backtest
costwatch forecast billing.csv --budget 500 --method trend
costwatch backtest billing.csv

# Synthetic data in any layout
costwatch generate --format aws --granularity day --days 60 --out aws.csv
costwatch generate --format focus --no-incidents --out clean.csv

# Dashboard
costwatch-web                       # http://127.0.0.1:5000
```

Exit codes: `0` OK, `1` an alert at or above `--fail-on` (or, for `forecast`, the budget is forecast to be exceeded), `2` error.

![Terminal output of costwatch demo](docs/screenshots/cli-terminal.webp)

## Getting your billing data

| Cloud | Export | Query |
|---|---|---|
| Google Cloud | Cloud Billing export to BigQuery (standard usage cost) | [`examples/bigquery-hourly-export.sql`](examples/bigquery-hourly-export.sql) |
| AWS | Cost and Usage Report / Data Exports (CUR 2.0) in S3, queried with Athena | [`examples/athena-cur-hourly.sql`](examples/athena-cur-hourly.sql) |
| Any | FOCUS export (both clouds can produce one) | use the CSV as-is |

Sample files: `examples/gcp-billing-export-sample.csv`, `examples/aws-cur-sample.csv`, `examples/focus-sample.csv` (daily, 30 days, synthetic).

## How the detectors work

For every series (provider + account + service) and every interval:

| Method | Expected value | Spread | Good at |
|---|---|---|---|
| `zscore` | mean of the last *w* points | standard deviation | clean, stable series |
| `mad` | median of the last *w* points | 1.4826 x median absolute deviation | series with old spikes |
| `ewma` | exponentially weighted mean | EWMA variance | reacting to the first runaway hour |

A point is an anomaly when its score is at least `--threshold` **and** it is at least `--min-delta` money and `min_ratio` (1.5x) above the expected value, so a service that costs cents never pages you. Flagged points are replaced by the expected value in the baseline (`exclude_anomalies`), so a ten-hour runaway is reported as one ten-hour incident. See [`docs/how-it-works.md`](docs/how-it-works.md) for the maths.

![Cost charts with flagged intervals in red](docs/screenshots/cost-charts.webp)

## Project layout

```
src/costwatch/
  loader.py     GCP / AWS CUR / FOCUS CSV -> records -> hourly or daily series
  detectors.py  rolling z-score, MAD, EWMA, voting, incidents, severity
  forecast.py   run-rate and trend forecast, budget thresholds, backtest
  alerts.py     alerts, dedupe, console / JSONL / webhook / e-mail stub sinks
  policy.py     dry-run spend-cap rules and command templates
  analyze.py    glue: one call from records to a full result
  report.py     text, Markdown, JSON, HTML (inline SVG charts)
  synth.py      synthetic GCP + AWS data with seeded incidents
  cli.py        costwatch command
  web.py        optional Flask dashboard
tests/          offline pytest suite
examples/       sample CSVs, policy.json, BigQuery and Athena queries
```

## Tests

```bash
python -m pytest -vv
```

All tests run offline (a fixture blocks sockets). They cover the detector maths on seeded spikes, no false positives on noisy and slowly growing series, forecast accuracy on known curves, budget thresholds, alert dedupe and escalation, webhook dry run, e-mail stub, policy commands and quoting, HTML escaping of hostile service names, the CLI, the Flask dashboard and safety rules (no subprocess, no cloud SDKs, no execute path).

![pytest passing](docs/screenshots/pytest-passed.webp)

## Ideas to extend it

* Seasonality-aware baselines (same hour last week) for spiky batch workloads.
* Per-team budgets from labels or tags.
* A scheduled GitHub Actions or cron job that pulls yesterday's export and posts alerts.
* Compare the detectors with AWS Cost Anomaly Detection or Google Cloud cost anomalies on your own account.

## License

MIT. See [LICENSE](LICENSE).
