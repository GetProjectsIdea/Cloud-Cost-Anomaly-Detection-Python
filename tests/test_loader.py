import io
from datetime import datetime, timezone

import pytest

from costwatch.loader import (AWS_NAMES, LoaderError, build_series, detect_format, floor_ts, guess_granularity,
                              parse_ts, read_records, total_series, write_csv)
from costwatch.models import CostRecord
from costwatch.synth import generate, to_daily

GCP = """usage_start_time,project.id,service.description,cost,currency,credits_amount
2026-11-01 00:00:00 UTC,proj-a,Vertex AI,10.5,USD,-0.5
2026-11-01 01:00:00 UTC,proj-a,Vertex AI,12,USD,0
2026-11-01 01:00:00 UTC,proj-a,BigQuery,1.25,USD,
"""
AWS = """lineItem/UsageStartDate,lineItem/UsageAccountId,lineItem/ProductCode,lineItem/UnblendedCost,lineItem/CurrencyCode
2026-11-01T00:00:00Z,111122223333,AmazonEC2,2.5,USD
2026-11-01T00:00:00.000Z,111122223333,AmazonBedrock,1.0,USD
2026-11-02T00:00:00Z,111122223333,SomethingNew,3,usd
"""
FOCUS = """ChargePeriodStart,SubAccountId,ServiceName,BilledCost,BillingCurrency
2026-11-01T00:00:00Z,acc-1,Amazon S3,4,EUR
2026-11-02T00:00:00Z,acc-1,Amazon S3,5,EUR
"""


@pytest.mark.parametrize("text,fmt", [(GCP, "gcp"), (AWS, "aws"), (FOCUS, "focus")])
def test_detect_format(text, fmt):
    assert detect_format(text.splitlines()[0].split(",")) == fmt


def test_detect_format_unknown():
    with pytest.raises(LoaderError):
        detect_format(["date", "amount"])


@pytest.mark.parametrize("raw,expected", [
    ("2026-11-01 00:00:00 UTC", datetime(2026, 11, 1, tzinfo=timezone.utc)),
    ("2026-11-01T05:00:00Z", datetime(2026, 11, 1, 5, tzinfo=timezone.utc)),
    ("2026-11-01T05:00:00.000Z", datetime(2026, 11, 1, 5, tzinfo=timezone.utc)),
    ("2026-11-01T05:30:00+05:30", datetime(2026, 11, 1, 0, tzinfo=timezone.utc)),
    ("2026-11-01", datetime(2026, 11, 1, tzinfo=timezone.utc)),
    ("2026-11-01 07:00:00", datetime(2026, 11, 1, 7, tzinfo=timezone.utc)),
    ("  2026-11-01T00:00:00z ", datetime(2026, 11, 1, tzinfo=timezone.utc)),
])
def test_parse_ts(raw, expected):
    assert parse_ts(raw) == expected


@pytest.mark.parametrize("raw", ["", "yesterday", "11/01/2026"])
def test_parse_ts_bad(raw):
    with pytest.raises(LoaderError):
        parse_ts(raw)


def test_read_gcp_applies_credits():
    recs = read_records(io.StringIO(GCP))
    assert [r.cost for r in recs] == [10.0, 12.0, 1.25]
    assert recs[0].provider == "gcp" and recs[0].account == "proj-a" and recs[0].service == "Vertex AI"


def test_read_aws_friendly_names_and_currency_upper():
    recs = read_records(io.StringIO(AWS))
    assert [r.service for r in recs] == ["Amazon EC2", "Amazon Bedrock", "SomethingNew"]
    assert recs[2].currency == "USD"


def test_read_focus():
    recs = read_records(io.StringIO(FOCUS))
    assert len(recs) == 2 and recs[0].currency == "EUR" and recs[0].provider == "focus"


def test_read_from_path_with_bom(tmp_path):
    p = tmp_path / "x.csv"
    p.write_text("\ufeff" + GCP, encoding="utf-8")
    assert len(read_records(p)) == 3


def test_read_forced_format_missing_columns():
    with pytest.raises(LoaderError, match="missing columns"):
        read_records(io.StringIO(GCP), fmt="aws")


def test_read_unsupported_format():
    with pytest.raises(LoaderError):
        read_records(io.StringIO(GCP), fmt="azure")


def test_read_empty_file():
    with pytest.raises(LoaderError):
        read_records(io.StringIO(""))


def test_bad_number_reports_line():
    bad = GCP.replace("12,USD", "twelve,USD")
    with pytest.raises(LoaderError, match="line 3"):
        read_records(io.StringIO(bad))


def test_number_with_thousands_separator():
    text = 'usage_start_time,service.description,cost\n2026-11-01,Vertex AI,"1,234.50"\n'
    assert read_records(io.StringIO(text))[0].cost == 1234.5


def test_missing_optional_columns_defaults():
    text = "usage_start_time,service.description,cost\n2026-11-01,Vertex AI,1\n"
    r = read_records(io.StringIO(text))[0]
    assert r.account == "-" and r.currency == "USD"


def test_blank_service_is_unknown():
    text = "usage_start_time,service.description,cost\n2026-11-01,,1\n"
    assert read_records(io.StringIO(text))[0].service == "unknown"


@pytest.mark.parametrize("gran,expected", [("hour", datetime(2026, 11, 1, 5, tzinfo=timezone.utc)),
                                           ("day", datetime(2026, 11, 1, tzinfo=timezone.utc))])
def test_floor_ts(gran, expected):
    assert floor_ts(datetime(2026, 11, 1, 5, 42, 7, tzinfo=timezone.utc), gran) == expected


def test_floor_ts_bad():
    with pytest.raises(ValueError):
        floor_ts(datetime(2026, 11, 1, tzinfo=timezone.utc), "week")


def test_guess_granularity():
    assert guess_granularity(read_records(io.StringIO(GCP))) == "hour"
    assert guess_granularity(read_records(io.StringIO(FOCUS))) == "day"


def test_build_series_sums_and_fills_gaps():
    recs = read_records(io.StringIO(GCP))
    s = {x.service: x for x in build_series(recs)}
    assert s["Vertex AI"].values == [10.0, 12.0]
    assert s["BigQuery"].values == [0.0, 1.25]   # gap at 00:00 filled with zero


def test_build_series_without_fill():
    recs = read_records(io.StringIO(GCP))
    s = {x.service: x for x in build_series(recs, fill_gaps=False)}
    assert len(s["BigQuery"].points) == 1


def test_build_series_sorted_by_total():
    recs = read_records(io.StringIO(GCP))
    assert build_series(recs)[0].service == "Vertex AI"


def test_build_series_group_by_provider_only():
    recs = generate(days=2)
    ss = build_series(recs, "day", by=("provider",))
    assert {s.key for s in ss} == {"gcp", "aws"}


def test_build_series_bad_group():
    with pytest.raises(ValueError):
        build_series(generate(days=1), by=("region",))


def test_build_series_empty():
    assert build_series([]) == []


def test_build_series_daily_from_hourly_matches_total():
    recs = generate(days=3)
    hourly = sum(s.total for s in build_series(recs, "hour"))
    daily = sum(s.total for s in build_series(recs, "day"))
    assert hourly == pytest.approx(daily, rel=1e-6)


def test_series_keyed_by_currency():
    text = FOCUS + "2026-11-02T00:00:00Z,acc-1,Amazon S3,7,USD\n"
    ss = build_series(read_records(io.StringIO(text)))
    assert sorted(s.currency for s in ss) == ["EUR", "USD"]


def test_total_series():
    ss = build_series(generate(days=2), "day")
    t = total_series(ss)
    assert t.total == pytest.approx(sum(s.total for s in ss))
    assert t.currency == "USD"


def test_total_series_mixed_currency():
    text = FOCUS + "2026-11-02T00:00:00Z,acc-1,Amazon S3,7,USD\n"
    assert total_series(build_series(read_records(io.StringIO(text)))).currency == "MIXED"


def test_total_series_empty():
    with pytest.raises(ValueError):
        total_series([])


@pytest.mark.parametrize("fmt", ["gcp", "aws", "focus"])
def test_write_then_read_roundtrip(fmt, tmp_path):
    recs = to_daily(generate(days=3))
    p = tmp_path / f"{fmt}.csv"
    write_csv(recs, p, fmt)
    back = read_records(p)
    assert len(back) == len(recs)
    assert sum(r.cost for r in back) == pytest.approx(sum(r.cost for r in recs), rel=1e-6)
    assert {r.service for r in back} == {r.service for r in recs}


def test_aws_names_roundtrip_codes(tmp_path):
    recs = [CostRecord(datetime(2026, 11, 1, tzinfo=timezone.utc), "aws", "1", "Amazon EC2", 1.0)]
    p = tmp_path / "a.csv"
    write_csv(recs, p, "aws")
    assert "AmazonEC2" in p.read_text()
    assert AWS_NAMES["AmazonEC2"] == "Amazon EC2"


def test_gcp_bigquery_alias_columns():
    text = ("usage_start_time,project_id,service_description,cost,currency,credits\n"
            "2026-11-01 00:00:00 UTC,proj-b,Cloud Run,3,USD,-1\n")
    (r,) = read_records(io.StringIO(text))
    assert (r.provider, r.account, r.service, r.cost) == ("gcp", "proj-b", "Cloud Run", 2.0)


def test_aws_cur2_snake_case_columns():
    text = ("line_item_usage_start_date,line_item_usage_account_id,line_item_product_code,"
            "line_item_unblended_cost,line_item_currency_code\n2026-11-01T00:00:00Z,999,AmazonS3,1.5,USD\n")
    (r,) = read_records(io.StringIO(text))
    assert (r.provider, r.account, r.service, r.cost) == ("aws", "999", "Amazon S3", 1.5)


def test_resolve_columns_prefers_canonical():
    from costwatch.loader import resolve_columns
    found = resolve_columns("gcp", ["usage_start_time", "project.id", "project_id", "cost", "service.description"])
    assert found["account"] == "project.id" and found["currency"] is None
