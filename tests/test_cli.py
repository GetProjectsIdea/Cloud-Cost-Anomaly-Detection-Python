import json
from pathlib import Path

import pytest

from costwatch import __version__
from costwatch.cli import build_parser, main

EX = Path(__file__).resolve().parent.parent / "examples"


def run(capsys, *argv):
    code = main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


def test_version(capsys):
    with pytest.raises(SystemExit) as e:
        main(["--version"])
    assert e.value.code == 0 and __version__ in capsys.readouterr().out


def test_demo_text(capsys):
    code, out, _ = run(capsys, "demo", "--no-colour")
    assert code == 0 and "CRITICAL" in out and "DRY RUN" in out and "$12,000.00" in out


def test_demo_daily(capsys):
    code, out, _ = run(capsys, "demo", "--granularity", "day", "--no-colour")
    assert code == 0 and "daily data" in out


@pytest.mark.parametrize("fmt,needle", [("json", '"incidents": 3'), ("md", "# Cloud cost anomaly report"),
                                        ("html", "<!doctype html>")])
def test_demo_formats_to_file(capsys, tmp_path, fmt, needle):
    out_file = tmp_path / "sub" / f"r.{fmt}"
    code, out, _ = run(capsys, "demo", "--format", fmt, "--out", str(out_file))
    assert code == 0 and "wrote" in out and needle in out_file.read_text()


@pytest.mark.parametrize("level,code", [("critical", 1), ("high", 1), ("low", 1)])
def test_fail_on(capsys, level, code):
    assert run(capsys, "demo", "--fail-on", level)[0] == code


def test_fail_on_not_reached(capsys, tmp_path):
    f = tmp_path / "clean.csv"
    main(["generate", "--no-incidents", "--out", str(f)])
    assert run(capsys, "scan", str(f), "--fail-on", "low")[0] == 0


def test_generate_and_scan_each_format(capsys, tmp_path):
    for fmt in ("gcp", "aws", "focus"):
        f = tmp_path / f"{fmt}.csv"
        assert run(capsys, "generate", "--format", fmt, "--out", str(f))[0] == 0
        code, out, _ = run(capsys, "scan", str(f), "--no-colour")
        assert code == 0 and "Incidents" in out


def test_generate_daily_wording(capsys, tmp_path):
    _, out, _ = run(capsys, "generate", "--granularity", "day", "--days", "3", "--out", str(tmp_path / "d.csv"))
    assert "daily" in out and "wrote 12 rows" in out


def test_generate_provider_both(capsys, tmp_path):
    f = tmp_path / "b.csv"
    run(capsys, "generate", "--format", "gcp", "--provider", "both", "--days", "1", "--out", str(f))
    assert "Amazon EC2" in f.read_text()


def test_generate_bad_days(capsys, tmp_path):
    assert run(capsys, "generate", "--days", "0", "--out", str(tmp_path / "x.csv"))[0] == 2


def test_scan_bundled_examples_together(capsys):
    code, out, _ = run(capsys, "scan", str(EX / "gcp-billing-export-sample.csv"), str(EX / "aws-cur-sample.csv"),
                       "--budget", "9000", "--no-colour")
    assert code == 0 and "Vertex AI" in out and "OVER" in out


def test_scan_options(capsys):
    code, out, _ = run(capsys, "scan", str(EX / "focus-sample.csv"), "--methods", "zscore", "--votes", "1",
                       "--threshold", "3", "--window", "10", "--min-delta", "1", "--forecast", "trend",
                       "--as-of", "2026-11-20", "--input-format", "focus", "--no-colour")
    assert code == 0 and "(trend)" in out


def test_scan_with_policy(capsys):
    code, out, _ = run(capsys, "scan", str(EX / "gcp-billing-export-sample.csv"), "--policy", str(EX / "policy.json"))
    assert code == 0 and "would run" in out


def test_alert_sinks_and_state(capsys, tmp_path):
    args = ["demo", "--alerts-jsonl", str(tmp_path / "a.jsonl"), "--webhook", "https://hooks.example.com/x",
            "--email-outbox", str(tmp_path / "outbox"), "--state", str(tmp_path / "state.json"), "--format", "json",
            "--out", str(tmp_path / "r.json")]
    code, _, err = run(capsys, *args)
    assert code == 0 and "DRY-RUN webhook" in err
    assert len((tmp_path / "a.jsonl").read_text().splitlines()) == 4
    assert len(list((tmp_path / "outbox").glob("*.eml"))) == 4
    run(capsys, *args)   # second run: everything is a repeat inside the cooldown
    assert len((tmp_path / "a.jsonl").read_text().splitlines()) == 4


def test_webhook_send_never_used_in_tests_but_http_rejected(capsys):
    code, _, err = run(capsys, "demo", "--webhook", "http://insecure.example.com")
    assert code == 2 and "https" in err


def test_forecast_command(capsys):
    code, out, _ = run(capsys, "forecast", str(EX / "focus-sample.csv"), "--budget", "100000")
    d = json.loads(out)
    assert code == 0 and d["status"] == "ok" and d["days_in_month"] == 30


def test_forecast_command_warning_exit(capsys):
    code, out, _ = run(capsys, "forecast", str(EX / "focus-sample.csv"), "--budget", "5000", "--method", "trend",
                       "--as-of", "2026-11-20")
    assert code == 1 and json.loads(out)["method"] == "trend"


def test_backtest_command(capsys):
    code, out, _ = run(capsys, "backtest", str(EX / "focus-sample.csv"))
    assert code == 0 and out.startswith("MAPE (runrate")


def test_missing_file(capsys):
    code, _, err = run(capsys, "scan", "/nonexistent/billing.csv")
    assert code == 2 and "error" in err


def test_bad_csv(capsys, tmp_path):
    f = tmp_path / "bad.csv"
    f.write_text("date,amount\n2026-11-01,3\n")
    assert run(capsys, "scan", str(f))[0] == 2


def test_header_only_csv(capsys, tmp_path):
    f = tmp_path / "empty.csv"
    f.write_text("usage_start_time,service.description,cost\n")
    code, _, err = run(capsys, "scan", str(f))
    assert code == 2 and "no rows" in err


def test_bad_policy_file(capsys, tmp_path):
    p = tmp_path / "p.json"
    p.write_text("{oops")
    assert run(capsys, "demo", "--policy", str(p))[0] == 2


@pytest.mark.parametrize("argv", [["scan", "x.csv", "--methods", "prophet"], ["scan", "x.csv", "--budget", "-1"],
                                  ["scan", "x.csv", "--methods", ""], ["demo", "--format", "pdf"], []])
def test_argument_errors(argv):
    with pytest.raises(SystemExit) as e:
        build_parser().parse_args(argv)
    assert e.value.code == 2
