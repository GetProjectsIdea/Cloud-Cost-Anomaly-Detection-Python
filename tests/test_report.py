import io
import json

import pytest

from costwatch.analyze import analyze
from costwatch.loader import read_records
from costwatch.policy import load_policy
from costwatch.report import render, summary, svg_chart, to_html, to_json, to_markdown, to_text
from costwatch.synth import generate
from conftest import make_series

RULES = load_policy({"rules": [{"name": "v", "service": "Vertex AI", "max_hourly": 50, "action": "pause_service"}]})
RES = analyze(generate(), budget=12000, rules=RULES)
CLEAN = analyze(generate(incidents=[]))

EVIL = ("usage_start_time,project.id,service.description,cost,currency\n" +
        "".join(f"2026-11-01 {h:02d}:00:00 UTC,<script>alert(1)</script>,Evil | <img src=x onerror=alert(1)>,"
                f"{500 if h == 20 else 2},USD\n" for h in range(24)))


def test_text_report_sections():
    t = to_text(RES)
    for part in ["Incidents", "CRITICAL", "Forecast for 2026-11", "WARNING", "DRY RUN", "Top services by cost"]:
        assert part in t
    assert "\x1b[" not in t


def test_text_report_colour():
    assert "\x1b[1;31m" in to_text(RES, colour=True)


def test_text_report_clean():
    assert "no anomalies found" in to_text(CLEAN)


def test_json_report():
    d = json.loads(to_json(RES))
    assert d["summary"]["incidents"] == 3 and d["summary"]["budget_status"] == "warning"
    assert d["forecast"]["budget"] == 12000 and len(d["planned_actions"]) == 1
    assert d["planned_actions"][0]["dry_run"] is True and len(d["series"]) == 8


def test_summary_fields():
    s = summary(RES)
    assert s["granularity"] == "hour" and s["series"] == 8 and s["excess_cost"] == RES.excess_total


def test_markdown_report():
    md = to_markdown(RES)
    assert md.startswith("# Cloud cost anomaly report") and "| critical |" in md and "Would run:" in md
    assert "No anomalies found." in to_markdown(CLEAN)


def test_html_report_structure():
    h = to_html(RES)
    assert h.startswith("<!doctype html>") and h.count("<svg") == 6 and "Spend-cap policy" in h
    assert 'class="bar"' in h and "WARNING" in h and "<script" not in h


def test_html_report_clean_no_budget():
    h = to_html(CLEAN)
    assert "No anomalies found." in h and 'class="bar"' not in h


def test_html_escapes_hostile_names():
    res = analyze(read_records(io.StringIO(EVIL)), cfg=None)
    h = to_html(res)
    assert "<script>" not in h and "<img" not in h and "&lt;script&gt;" in h


def test_markdown_escapes_pipes_and_html():
    res = analyze(read_records(io.StringIO(EVIL)))
    md = to_markdown(res)
    assert "<script>" not in md and "\\|" in md


def test_html_shows_warnings():
    text = ("ChargePeriodStart,SubAccountId,ServiceName,BilledCost,BillingCurrency\n"
            "2026-11-01,a,S3,1,EUR\n2026-11-01,a,S3,1,USD\n")
    assert 'class="warn"' in to_html(analyze(read_records(io.StringIO(text))))


def test_svg_chart_marks_anomalies():
    s = make_series([1, 2, 30, 2])
    svg = svg_chart(s, {s.points[2].ts})
    assert svg.count("<circle") == 1 and "<path" in svg


def test_svg_chart_empty_and_zero():
    assert svg_chart(make_series([]), set()) == ""
    assert "<path" in svg_chart(make_series([0, 0, 0]), set())


@pytest.mark.parametrize("fmt", ["text", "json", "md", "html"])
def test_render_formats(fmt):
    assert render(RES, fmt)


def test_render_unknown_format():
    with pytest.raises(ValueError):
        render(RES, "pdf")
