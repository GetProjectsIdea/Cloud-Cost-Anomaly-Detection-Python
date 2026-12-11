import json
from datetime import date, datetime, timedelta, timezone
from email import message_from_bytes

import pytest

from costwatch.alerts import (Alert, ConsoleSink, Deduper, EmailStubSink, JsonlSink, WebhookSink, alert_from_forecast,
                              alerts_from_incidents, dispatch, money, webhook_payload)
from costwatch.detectors import detect, group_incidents
from costwatch.forecast import forecast_month
from conftest import make_series

NOW = datetime(2026, 11, 28, 12, tzinfo=timezone.utc)


def spike_incidents(level=3.0, spike=240.0, hours=10):
    v = [level] * 40 + [spike] * hours + [level] * 10
    return group_incidents(detect(make_series(v)))


def alert(sev="high", key="gcp/p/Vertex AI", rule="anomaly"):
    return Alert(rule, key, sev, "t", "m", "2026-11-26T01:00:00+00:00", 10.0)


@pytest.mark.parametrize("v,cur,out", [(1234.5, "USD", "$1,234.50"), (3, "EUR", "€3.00"), (3, "GBP", "£3.00"),
                                       (3, "INR", "₹3.00"), (3, "CAD", "3.00 CAD")])
def test_money(v, cur, out):
    assert money(v, cur) == out


def test_alert_from_incident_text():
    (a,) = alerts_from_incidents(spike_incidents())
    assert a.rule == "anomaly" and a.severity == "critical"
    assert "10 hours" in a.message and "80.0x normal" in a.message
    assert a.amount == pytest.approx(2370, rel=0.01)
    assert a.details["points"] == 10 and a.details["methods"] == ["ewma", "mad", "zscore"]


def test_single_interval_wording_and_daily_unit():
    v = [100.0] * 20 + [1000.0] + [100.0] * 3
    (a,) = alerts_from_incidents(group_incidents(detect(make_series(v, "day"))))
    assert "over 1 day," in a.message and "/day" in a.message


def test_incident_severity_uses_total_excess():
    # each point only ~$40 above baseline (medium) but 10 hours add up to ~$400 (high)
    (a,) = alerts_from_incidents(spike_incidents(3.0, 43.0, 10))
    assert a.severity == "high"


def test_no_incidents_no_alerts():
    assert alerts_from_incidents([]) == []


def fc(values, budget):
    d = {date(2026, 11, 1) + timedelta(days=i): float(v) for i, v in enumerate(values)}
    return forecast_month(d, budget=budget)


def test_budget_alert_over():
    a = alert_from_forecast(fc([10] * 10, 90))
    assert a.severity == "critical" and "over budget" in a.message and a.key == "budget:2026-11"


def test_budget_alert_warning_mentions_runout():
    a = alert_from_forecast(fc([10] * 10, 250))
    assert a.severity == "high" and "runs out on 2026-11-25" in a.message and a.amount == 50


def test_budget_alert_threshold_only():
    a = alert_from_forecast(fc([10] * 10, 120))
    assert a.severity == "high"   # forecast 300 > 120 is a warning first
    a = alert_from_forecast(fc([10] * 30, 500))
    assert a.severity == "medium" and "used 60.0%" in a.message


def test_budget_alert_none_when_fine():
    assert alert_from_forecast(fc([10] * 10, 10_000)) is None
    assert alert_from_forecast(fc([10] * 10, None)) is None


def test_deduper_suppresses_within_cooldown():
    d = Deduper(timedelta(hours=6))
    assert d.should_send(alert(), NOW)
    assert not d.should_send(alert(), NOW + timedelta(hours=1))
    assert d.should_send(alert(), NOW + timedelta(hours=7))


def test_deduper_escalation_breaks_cooldown():
    d = Deduper(timedelta(hours=6))
    d.should_send(alert("medium"), NOW)
    assert d.should_send(alert("critical"), NOW + timedelta(minutes=5))
    assert not d.should_send(alert("high"), NOW + timedelta(minutes=10))


def test_deduper_keys_are_independent():
    d = Deduper()
    assert d.should_send(alert(key="a"), NOW) and d.should_send(alert(key="b"), NOW)
    assert d.should_send(alert(rule="budget", key="a"), NOW)


def test_deduper_persists_state(tmp_path):
    p = tmp_path / "state" / "s.json"
    assert Deduper(timedelta(hours=6), p).filter([alert()], NOW) != []
    assert Deduper(timedelta(hours=6), p).filter([alert()], NOW + timedelta(hours=2)) == []
    assert json.loads(p.read_text())["anomaly:gcp/p/Vertex AI"]["severity"] == "high"


def test_deduper_corrupt_state_starts_fresh(tmp_path):
    p = tmp_path / "s.json"
    p.write_text("{not json")
    assert Deduper(state_file=p).filter([alert()], NOW)


def test_deduper_filter_default_now():
    assert len(Deduper().filter([alert(), alert()])) == 1


def test_deduper_negative_cooldown():
    with pytest.raises(ValueError):
        Deduper(timedelta(hours=-1))


def test_console_sink():
    lines = []
    out = ConsoleSink(lines.append).send(alert("critical"))
    assert lines == [out] and out.startswith("[CRITICAL]")


def test_jsonl_sink_appends(tmp_path):
    p = tmp_path / "logs" / "alerts.jsonl"
    s = JsonlSink(p)
    s.send(alert())
    s.send(alert("low"))
    rows = [json.loads(x) for x in p.read_text().splitlines()]
    assert [r["severity"] for r in rows] == ["high", "low"]


def test_webhook_payload_shape():
    p = webhook_payload(alert("critical"))
    assert p["text"].startswith(":rotating_light: *t*") and p["costwatch"]["severity"] == "critical"


@pytest.mark.parametrize("url", ["http://hooks.example.com/x", "ftp://x", "hooks.example.com", "https://"])
def test_webhook_requires_https(url):
    with pytest.raises(ValueError):
        WebhookSink(url)


def test_webhook_dry_run_does_not_call_opener():
    called = []
    s = WebhookSink("https://hooks.example.com/abc", opener=lambda *a, **k: called.append(1))
    out = s.send(alert())
    assert out.startswith("DRY-RUN") and called == [] and len(s.sent) == 1


class FakeResp:
    def __init__(self, status):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_webhook_send_posts_json():
    seen = {}

    def opener(req, timeout):
        seen["req"], seen["timeout"] = req, timeout
        return FakeResp(200)
    s = WebhookSink("https://hooks.example.com/abc", dry_run=False, opener=opener, timeout=3)
    assert s.send(alert()) == "webhook 200"
    req = seen["req"]
    assert req.get_method() == "POST" and req.get_header("Content-type") == "application/json"
    assert json.loads(req.data)["costwatch"]["key"] == "gcp/p/Vertex AI" and seen["timeout"] == 3


def test_webhook_http_error_raises():
    s = WebhookSink("https://hooks.example.com/abc", dry_run=False, opener=lambda r, timeout: FakeResp(500))
    with pytest.raises(RuntimeError):
        s.send(alert())


def test_email_stub_writes_eml(tmp_path):
    s = EmailStubSink(tmp_path / "outbox", "team@example.com")
    out = s.send(alert("critical"))
    files = list((tmp_path / "outbox").glob("*.eml"))
    assert out.startswith("saved") and len(files) == 1
    msg = message_from_bytes(files[0].read_bytes())
    assert msg["To"] == "team@example.com" and "[critical]" in msg["Subject"]


def test_email_stub_filename_is_safe(tmp_path):
    s = EmailStubSink(tmp_path, "a@b.c")
    s.send(alert(key="../../etc/passwd"))
    assert all(p.parent == tmp_path for p in tmp_path.iterdir())


def test_email_stub_bad_recipient(tmp_path):
    with pytest.raises(ValueError):
        EmailStubSink(tmp_path, "nobody")


def test_dispatch_all_sinks(tmp_path):
    lines = []
    log = dispatch([alert(), alert("low")], [ConsoleSink(lines.append), JsonlSink(tmp_path / "a.jsonl")])
    assert len(log) == 4 and len(lines) == 2


def test_alert_dedupe_key_and_dict():
    a = alert()
    assert a.dedupe_key == "anomaly:gcp/p/Vertex AI" and a.to_dict()["amount"] == 10.0
