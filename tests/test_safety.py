"""costwatch must stay read-only: no cloud calls, no shell, no execution of planned actions."""
import ast
from pathlib import Path

import costwatch

SRC = Path(costwatch.__file__).parent
FILES = sorted(SRC.glob("*.py"))


def imports(path):
    tree = ast.parse(path.read_text())
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module.split(".")[0])
    return names


def test_no_subprocess_or_os_system_anywhere():
    for p in FILES:
        text = p.read_text()
        assert "subprocess" not in imports(p), p.name
        assert "os.system" not in text and "os.popen" not in text, p.name


def test_no_eval_or_exec():
    for p in FILES:
        for node in ast.walk(ast.parse(p.read_text())):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id not in ("eval", "exec"), p.name


def test_no_cloud_sdks():
    banned = {"boto3", "botocore", "google", "googleapiclient", "azure", "requests"}
    for p in FILES:
        assert not imports(p) & banned, p.name


def test_only_alerts_module_does_network():
    users = [p.name for p in FILES if "urllib.request" in p.read_text()]
    assert users == ["alerts.py"]


def test_policy_has_no_execute_path():
    text = (SRC / "policy.py").read_text()
    for word in ("execute(", "run(", "Popen", "call("):
        assert word not in text


def test_webhook_defaults_to_dry_run():
    import inspect
    from costwatch.alerts import WebhookSink
    assert inspect.signature(WebhookSink).parameters["dry_run"].default is True


def test_email_stub_never_imports_smtplib():
    for p in FILES:
        assert "smtplib" not in imports(p), p.name


def test_runtime_has_no_dependencies():
    text = (SRC.parent.parent / "pyproject.toml").read_text()
    assert "dependencies = []" in text
