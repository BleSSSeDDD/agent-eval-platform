"""Build the public site from the bundled cases only. Never read a user's run store."""

import json
from datetime import datetime
from pathlib import Path
from shutil import copytree

from agent_eval.core import evaluate
from agent_eval.models import RunInput
from agent_eval.store import ROOT, builtins


def snapshot():
    datasets = builtins()
    reports = []
    for version in ("v1", "v2"):
        baseline = reports[-1] if reports else None
        request = RunInput(
            dataset_id="demo", version=version, baseline_id=baseline.id if baseline else None
        )
        reports.append(evaluate(datasets["demo"], request, baseline))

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
    }


def build(target: Path):
    copytree(ROOT / "web", target, dirs_exist_ok=True)
    index = target / "index.html"
    html = index.read_text(encoding="utf-8").replace('<html lang="en">', '<html lang="en" data-demo>')
    local_link = '<a class="local-only" href="./studio.html">Studio</a>'
    index.write_text(html.replace(local_link, ""), encoding="utf-8")
    research = target / "research.html"
    research.write_text(research.read_text(encoding="utf-8").replace(local_link, ""), encoding="utf-8")
    (target / "studio.html").unlink(missing_ok=True)
    (target / "demo.json").write_text(json.dumps(snapshot(), ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    build(ROOT / "site")
