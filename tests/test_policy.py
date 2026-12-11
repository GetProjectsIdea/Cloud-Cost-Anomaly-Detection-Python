import json

import pytest

from costwatch.loader import build_series
from costwatch.policy import (ACTIONS, PlannedAction, Rule, command_for, evaluate, format_plan, load_policy, targets)
from costwatch.synth import generate
from conftest import make_series

SERIES = build_series(generate())


def test_load_policy_from_file(tmp_path):
    p = tmp_path / "p.json"
    p.write_text(json.dumps({"rules": [{"name": "x", "max_daily": 10}]}))
    (r,) = load_policy(p)
    assert r.action == "notify" and r.provider == "*"


@pytest.mark.parametrize("data,msg", [({}, "rules"), ({"rules": []}, "rules"), ({"rules": [{"max_daily": 1}]}, "name"),
                                      ({"rules": [{"name": "a", "max_daily": 1, "colour": "red"}]}, "unknown field"),
                                      ({"rules": [{"name": "a"}]}, "max_hourly"),
                                      ({"rules": [{"name": "a", "max_daily": 1, "action": "delete_project"}]}, "unknown action"),
                                      ({"rules": [{"name": "a", "max_daily": -1}]}, "> 0")])
def test_load_policy_validation(data, msg):
    with pytest.raises(ValueError, match=msg):
        load_policy(data)


def test_bundled_demo_policy_loads():
    from costwatch.cli import demo_policy_path
    assert len(load_policy(demo_policy_path())) == 4


def test_rule_matching_is_case_insensitive_glob():
    r = Rule("r", provider="GCP", service="vertex*", max_daily=1)
    s = make_series([1], key="gcp/p/Vertex AI")
    assert r.matches(s)
    assert not Rule("r", provider="aws", max_daily=1).matches(s)


def test_hourly_cap_triggers_on_runaway():
    plan = evaluate([Rule("cap", provider="gcp", service="Vertex AI", max_hourly=50, action="pause_service")], SERIES)
    (p,) = plan
    assert p.command == "gcloud services disable aiplatform.googleapis.com --project=student-ml-prod"
    assert "hourly spend" in p.reason and p.dry_run is True


def test_hourly_cap_respects_recent_window():
    rule = Rule("cap", provider="gcp", service="Vertex AI", max_hourly=50)
    assert evaluate([rule], SERIES, recent_hours=24) == []
    with pytest.raises(ValueError):
        evaluate([rule], SERIES, recent_hours=0)


def test_hourly_cap_ignored_for_daily_data():
    daily = build_series(generate(), "day")
    assert evaluate([Rule("cap", service="Vertex AI", max_hourly=1)], daily) == []


def test_daily_cap_uses_last_day():
    (p,) = evaluate([Rule("ec2", provider="aws", service="Amazon EC2", max_daily=150, action="stop_instances")], SERIES)
    assert "2026-11-28" in p.reason and p.command.startswith("aws ec2 stop-instances")


def test_month_forecast_cap_and_no_trigger():
    assert evaluate([Rule("b", service="Amazon Bedrock", max_month_forecast=1500)], SERIES) == []
    assert len(evaluate([Rule("b", service="Amazon Bedrock", max_month_forecast=500)], SERIES)) == 1


def test_wildcard_service_aggregates_per_project():
    rule = Rule("proj", provider="gcp", max_month_forecast=6000, action="spend_cap")
    (t,) = targets(rule, SERIES)
    assert t.key == "gcp/student-ml-prod" and t.service == "*"
    assert t.total == pytest.approx(sum(s.total for s in SERIES if s.provider == "gcp"))
    (p,) = evaluate([rule], SERIES)
    assert "each eligible service" in p.command


def test_exact_service_does_not_aggregate():
    assert len(targets(Rule("r", service="Amazon S3", max_daily=1), SERIES)) == 1


def test_multiple_reasons_joined():
    (p,) = evaluate([Rule("r", service="Vertex AI", max_hourly=50, max_month_forecast=100)], SERIES)
    assert ";" in p.reason


@pytest.mark.parametrize("action,key,expected", [
    ("notify", "gcp/p/Vertex AI", "no command"),
    ("pause_service", "gcp/my proj/Vertex AI", "--project='my proj'"),
    ("pause_service", "gcp/p/Mystery", "gcloud services list"),
    ("unlink_billing", "gcp/p/Vertex AI", "gcloud billing projects unlink p"),
    ("spend_cap", "aws/1/Amazon EC2", "Budgets"),
    ("spend_cap", "gcp/p/Vertex AI", "spend cap budget for 'Vertex AI'"),
    ("stop_instances", "aws/1/Amazon EC2", "aws ec2 stop-instances"),
    ("block_model_access", "aws/1/Amazon Bedrock", "aws iam attach-role-policy"),
    ("stop_instances", "gcp/p/Compute Engine", "no command template"),
])
def test_command_templates(action, key, expected):
    assert expected in command_for(action, make_series([1], key=key))


def test_pause_service_on_whole_project_lists_services():
    s = make_series([1], key="gcp/p/x")
    s.service = "*"
    assert "gcloud services list" in command_for("pause_service", s)


def test_command_quotes_hostile_project_name():
    cmd = command_for("unlink_billing", make_series([1], key="gcp/p; rm -rf ~/Vertex AI"))
    assert "'p; rm -rf ~'" in cmd


def test_every_action_has_a_warning_entry():
    from costwatch.policy import WARNINGS
    assert set(WARNINGS) == set(ACTIONS)


def test_planned_action_always_dry_run():
    p = PlannedAction("r", "k", "notify", "why", "cmd", "")
    assert p.dry_run is True and p.to_dict()["dry_run"] is True
    with pytest.raises(TypeError):
        PlannedAction("r", "k", "notify", "why", "cmd", "", dry_run=False)


def test_format_plan():
    assert "no rule triggered" in format_plan([])
    text = format_plan(evaluate(load_policy({"rules": [{"name": "x", "service": "Vertex AI", "max_hourly": 50,
                                                        "action": "pause_service"}]}), SERIES))
    assert "DRY RUN" in text and "would run: gcloud services disable" in text and "note:" in text
