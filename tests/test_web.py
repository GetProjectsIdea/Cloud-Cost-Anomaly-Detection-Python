import io
from pathlib import Path

import pytest

flask = pytest.importorskip("flask")
from costwatch.web import create_app  # noqa: E402

EX = Path(__file__).resolve().parent.parent / "examples"


@pytest.fixture
def client():
    app = create_app(max_upload_mb=0.05)
    app.testing = True
    return app.test_client()


def upload(client, data: bytes, name="b.csv", **form):
    return client.post("/scan", data={"file": (io.BytesIO(data), name), **form}, content_type="multipart/form-data")


def test_index(client):
    r = client.get("/")
    assert r.status_code == 200 and b"Find anomalies" in r.data
    assert "default-src 'none'" in r.headers["Content-Security-Policy"] and r.headers["X-Content-Type-Options"] == "nosniff"


def test_demo(client):
    r = client.get("/demo")
    assert r.status_code == 200 and b"Cloud cost anomaly report" in r.data and b"Spend-cap policy" in r.data


def test_upload_example(client):
    r = upload(client, (EX / "gcp-billing-export-sample.csv").read_bytes(), budget="3000")
    assert r.status_code == 200 and b"Vertex AI" in r.data and b"OVER" in r.data


def test_upload_with_granularity(client):
    r = upload(client, (EX / "aws-cur-sample.csv").read_bytes(), granularity="day")
    assert r.status_code == 200 and b"daily data" in r.data


def test_no_file(client):
    r = client.post("/scan", data={}, content_type="multipart/form-data")
    assert r.status_code == 400 and b"Choose a CSV" in r.data


@pytest.mark.parametrize("budget,msg", [("abc", b"must be a number"), ("-3", b"greater than zero")])
def test_bad_budget(client, budget, msg):
    r = upload(client, (EX / "aws-cur-sample.csv").read_bytes(), budget=budget)
    assert r.status_code == 400 and msg in r.data


def test_bad_granularity(client):
    assert upload(client, b"x", granularity="week").status_code == 400


def test_unknown_columns(client):
    r = upload(client, b"date,amount\n2026-11-01,3\n")
    assert r.status_code == 400 and b"Could not read the file" in r.data


def test_header_only(client):
    r = upload(client, b"usage_start_time,service.description,cost\n")
    assert r.status_code == 400 and b"no rows" in r.data


def test_not_utf8(client):
    r = upload(client, b"\xff\xfe\x00\x00garbage")
    assert r.status_code == 400


def test_too_large(client):
    r = upload(client, b"a" * 100_000)
    assert r.status_code == 413 and b"too large" in r.data


def test_error_message_is_escaped(client):
    r = upload(client, b"usage_start_time,service.description,cost\n<script>x</script>,A,1\n")
    assert r.status_code == 400 and b"<script>x" not in r.data
