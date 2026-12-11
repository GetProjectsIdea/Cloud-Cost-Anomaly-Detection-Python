import io
from datetime import date

import pytest

from costwatch.analyze import analyze, default_config
from costwatch.detectors import DetectorConfig
from costwatch.loader import read_records
from costwatch.policy import load_policy
from costwatch.synth import generate, to_daily

RES = analyze(generate(), budget=12000)


def test_demo_finds_exactly_the_three_seeded_incidents():
    keys = sorted(inc[0].key for inc in RES.incidents)
    assert keys == ["aws/123456789012/Amazon EC2", "aws/123456789012/Amazon S3", "gcp/student-ml-prod/Vertex AI"]


def test_incident_start_times():
    starts = {inc[0].service: inc[0].ts.strftime("%m-%d %H") for inc in RES.incidents}
    assert starts == {"Vertex AI": "11-26 01", "Amazon EC2": "11-18 09", "Amazon S3": "11-22 14"}


def test_vertex_incident_lasts_ten_hours():
    inc = next(i for i in RES.incidents if i[0].service == "Vertex AI")
    assert len(inc) == 10


def test_no_false_positives_on_quiet_services():
    flagged = {a.service for a in RES.anomalies}
    assert not flagged & {"Amazon Bedrock", "BigQuery", "Compute Engine", "Cloud Storage", "AWS Lambda"}


def test_clean_data_has_no_anomalies():
    for seed in (1, 2, 3):
        assert analyze(generate(seed=seed, incidents=[])).anomalies == []


def test_daily_granularity_detects_incidents():
    res = analyze(to_daily(generate()), budget=12000)
    assert res.granularity == "day"
    assert {i[0].service for i in res.incidents} == {"Vertex AI", "Amazon EC2", "Amazon S3"}


def test_budget_alert_first_and_status():
    assert RES.forecast.status == "warning"
    assert RES.alerts[0].rule == "budget" and RES.alerts[0].severity == "high"


def test_excess_total_close_to_seeded_money():
    assert 4000 < RES.excess_total < 5200


def test_start_end_properties():
    assert RES.start.isoformat().startswith("2026-11-01") and RES.end.isoformat().startswith("2026-11-28T23")


def test_votes_capped_by_number_of_methods():
    res = analyze(generate(), methods=["zscore"], votes=3)
    assert len(res.incidents) == 3


def test_custom_config_and_forecast_options():
    res = analyze(generate(), cfg=DetectorConfig(threshold=1000), forecast_method="trend", as_of=date(2026, 11, 20))
    assert res.anomalies == [] and res.forecast.method == "trend" and res.forecast.as_of == "2026-11-20"


def test_rules_produce_planned_actions():
    rules = load_policy({"rules": [{"name": "v", "service": "Vertex AI", "max_hourly": 50, "action": "pause_service"}]})
    assert len(analyze(generate(), rules=rules).planned) == 1


def test_mixed_currency_warning():
    text = ("ChargePeriodStart,SubAccountId,ServiceName,BilledCost,BillingCurrency\n"
            "2026-11-01,a,S3,1,EUR\n2026-11-01,a,S3,1,USD\n")
    res = analyze(read_records(io.StringIO(text)))
    assert res.currency == "MIXED" and "mixed currencies" in res.warnings[0]


def test_no_records():
    with pytest.raises(ValueError):
        analyze([])


@pytest.mark.parametrize("gran,window", [("hour", 24), ("day", 14)])
def test_default_config(gran, window):
    assert default_config(gran).window == window
