"""Build the public site from the bundled cases only. Never read a user's run store."""

import json
from datetime import datetime
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory

from fastapi.encoders import jsonable_encoder

from agent_eval import analytics, experiments, traces
from agent_eval.core import evaluate
from agent_eval.diagnostics import differences
from agent_eval.models import Report, RunInput
from agent_eval.store import ROOT, Store, builtins


def snapshot():
    datasets = builtins()
    reports = []
    for version in ("v1", "v2"):
        baseline = reports[-1] if reports else None
        request = RunInput(
            dataset_id="demo",
            version=version,
            baseline_id=baseline.id if baseline else None,
        )
        reports.append(evaluate(datasets["demo"], request, baseline))
        reports[-1].id = "search-" + version

    # Real local model outputs on the bundled synthetic pages. No model is run in CI.
    prior = None
    for prompt, recorded in (
        ("current", "2026-12-29T11:49:02+00:00"),
        ("concise", "2026-12-29T11:48:13+00:00"),
    ):
        request = RunInput(
            dataset_id="internhub",
            version=f"qwen2.5:0.5b · {prompt}",
            predictions=json.loads((ROOT / "data" / f"{prompt}.json").read_bytes()),
            baseline_id=prior.id if prior else None,
        )
        result = evaluate(datasets["internhub"], request, prior)
        result.id = "internhub-" + prompt
        result.created_at = datetime.fromisoformat(recorded)
        reports.append(result)
        prior = result
    return {
        "datasets": [item.model_dump(mode="json") for item in datasets.values()],
        "runs": [item.model_dump(mode="json") for item in reversed(reports)],
        "differences": {item.id: differences(item.results) for item in reports},
    }


def studio(fixtures):
    with TemporaryDirectory() as folder:
        store = Store(sqlite_path=Path(folder) / "demo.sqlite3")
        experiments.init(store)
        details = {}
        for item in fixtures["runs"]:
            report = Report.model_validate_json(json.dumps(item))
            store.save(report)
            details[report.id] = [traces.trace_details(row) for row in report.results]
        views = {key: analytics.compare_runs(store, baseline_id=key) for key in details}
        return jsonable_encoder({"traces": details, "analytics": views})


def build(target: Path):
    copytree(ROOT / "web", target, dirs_exist_ok=True)
    for name in ("index", "studio", "research", "validation"):
        page = target / f"{name}.html"
        html = page.read_text(encoding="utf-8").replace(
            '<html lang="en">', '<html lang="en" data-demo>'
        )
        if name == "validation":
            html = html.replace("connect-src 'self'", "connect-src 'none'")
        page.write_text(
            html.replace(">Local API<", ">Read-only demo<"), encoding="utf-8"
        )
    fixtures = snapshot()
    (target / "demo.json").write_text(
        json.dumps(fixtures, ensure_ascii=False), encoding="utf-8"
    )
    (target / "studio.json").write_text(
        json.dumps(studio(fixtures), ensure_ascii=False), encoding="utf-8"
    )


if __name__ == "__main__":
    build(ROOT / "site")
