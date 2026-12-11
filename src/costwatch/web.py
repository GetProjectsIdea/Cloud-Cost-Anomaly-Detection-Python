"""Optional Flask dashboard: upload a billing CSV (or use the demo data) and
see the HTML report in the browser. Install with ``pip install -e ".[web]"``
and run ``costwatch-web`` (http://127.0.0.1:5000).

The upload is parsed in memory and never stored. Nothing is sent anywhere.
"""
from __future__ import annotations

import io
import os

from flask import Flask, Response, abort, request

from .analyze import analyze
from .cli import DEMO_BUDGET, demo_policy_path
from .loader import LoaderError, read_records
from .policy import load_policy
from .report import to_html
from .synth import generate

FORM = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>costwatch: cloud cost anomaly detection</title><style>
body{font-family:system-ui,sans-serif;background:#f1f5f9;margin:0}main{max-width:720px;margin:40px auto;background:#fff;padding:28px;border-radius:14px;box-shadow:0 1px 4px #0002}
label{display:block;margin:14px 0 6px;font-weight:600}input,select{font-size:15px;padding:8px;width:100%;box-sizing:border-box}
button,a.btn{margin-top:18px;background:#0f766e;color:#fff;border:0;padding:10px 18px;border-radius:8px;font-size:15px;cursor:pointer;text-decoration:none;display:inline-block}
p.err{background:#fee2e2;padding:10px;border-radius:8px}small{color:#64748b}</style></head><body><main>
<h1>costwatch</h1><p>Cloud cost anomaly detection for GCP, AWS and FOCUS billing exports. Your file is analysed in memory and not stored.</p>
{error}<form method="post" action="/scan" enctype="multipart/form-data">
<label for="file">Billing export (CSV)</label><input id="file" type="file" name="file" accept=".csv,text/csv" required>
<label for="budget">Monthly budget (optional)</label><input id="budget" name="budget" type="number" min="0" step="0.01" placeholder="e.g. 500">
<label for="granularity">Granularity</label><select id="granularity" name="granularity"><option value="">detect</option><option value="hour">hourly</option><option value="day">daily</option></select>
<button type="submit">Find anomalies</button></form>
<p><a class="btn" href="/demo">Run the demo</a> <small>synthetic GCP + AWS data with three seeded incidents</small></p>
</main></body></html>"""


def create_app(max_upload_mb: float = 20.0) -> Flask:
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = int(max_upload_mb * 1024 * 1024)

    def page(html_text: str, status: int = 200) -> Response:
        resp = Response(html_text, status=status, mimetype="text/html")
        resp.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; form-action 'self'"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        return resp

    def form(error: str = "", status: int = 200) -> Response:
        from html import escape
        return page(FORM.replace("{error}", f'<p class="err">{escape(error)}</p>' if error else ""), status)

    @app.get("/")
    def index():
        return form()

    @app.get("/demo")
    def demo():
        res = analyze(generate(), budget=DEMO_BUDGET, rules=load_policy(demo_policy_path()))
        return page(to_html(res))

    @app.post("/scan")
    def scan():
        f = request.files.get("file")
        if not f or not f.filename:
            return form("Choose a CSV file first.", 400)
        budget = None
        if request.form.get("budget"):
            try:
                budget = float(request.form["budget"])
            except ValueError:
                return form("Budget must be a number.", 400)
            if budget <= 0:
                return form("Budget must be greater than zero.", 400)
        gran = request.form.get("granularity") or None
        if gran not in (None, "hour", "day"):
            abort(400)
        try:
            text = f.read().decode("utf-8-sig")
            records = read_records(io.StringIO(text))
            if not records:
                return form("The file has a header but no rows.", 400)
            res = analyze(records, budget=budget, granularity=gran)
        except UnicodeDecodeError:
            return form("The file is not UTF-8 text.", 400)
        except (LoaderError, ValueError) as exc:
            return form(f"Could not read the file: {exc}", 400)
        return page(to_html(res))

    @app.errorhandler(413)
    def too_big(_e):
        return form(f"File too large (limit {max_upload_mb:g} MB).", 413)

    return app


def main() -> None:  # pragma: no cover
    host = os.environ.get("COSTWATCH_HOST", "127.0.0.1")
    port = int(os.environ.get("COSTWATCH_PORT", "5000"))
    create_app().run(host=host, port=port, debug=False)
