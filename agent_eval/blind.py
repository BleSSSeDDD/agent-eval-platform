"""Build a reviewer-only form and a separate organizer key. Never call a model."""

import io
import json
import random
import uuid
from zipfile import ZIP_DEFLATED, ZipFile

from pydantic import Field

from .core import validate_baseline
from .models import Model, Report
from .store import data_dir

SCHEMA = "agent-eval-validation/1"


class ReviewInstructions(Model):
    guidance: str = Field(default="", max_length=1000)


def as_text(value):
    # Preserve the actual JSON number, including integers over 2**53.
    return json.dumps(value, ensure_ascii=False, indent=2)


def ballot(version, cards, field="answer", guidance=""):
    template = (data_dir() / "ballot.html").read_text(encoding="utf-8")
    payload = json.dumps(
        {"version": version, "cards": cards, "field": field, "guidance": guidance},
        ensure_ascii=False,
    )
    return template.replace("__REVIEW_DATA__", payload.replace("<", r"\u003c"))


def review_pack(report: Report, guidance: str = "") -> bytes:
    validate_baseline(
        [r.case for r in report.results],
        report.judge_model,
        report,
        report.evaluator_id,
    )
    if not (report.judge_model or report.evaluator_id):
        raise ValueError("This run has no judge or evaluator to validate.")
    rows = [r for r in report.results if r.error is None]
    if not rows:
        raise ValueError("No agent answers to review.")
    random.SystemRandom().shuffle(rows)
    version = uuid.uuid4().hex
    cards = []
    items = []
    groups = {}
    for number, row in enumerate(rows, 1):
        key = f"B{number:04d}"
        # The reviewer never receives the original IDs, other labels, prompts,
        # tools, trace metadata, judge reasons or the model name.
        cards.append(
            {
                "key": key,
                "input": as_text(row.case.input),
                "reference": as_text(row.case.expected),
                "answer": as_text(row.prediction.output),
            }
        )
        identity = json.dumps(row.case.input, sort_keys=True, ensure_ascii=False)
        group = groups.setdefault(identity, f"g{len(groups) + 1}")
        items.append(
            {
                "key": key,
                "group": group,
                "case": row.case.id,
                "sample": "run",
                "track": "answers",
                "checks": [
                    {"metric": "answer", "field": "answer", "decision": row.judge_ok}
                ],
            }
        )
    source = report.judge_model
    if report.evaluator_id:
        source = f"{report.evaluator_name} v{report.evaluator_version}"
    organizer = {
        "schema": SCHEMA,
        "version": version,
        "source": source,
        "run": report.id,
        "excluded": len(report.results) - len(rows),
        "items": items,
    }
    archive = io.BytesIO()
    with ZipFile(archive, "w", compression=ZIP_DEFLATED) as bundle:
        bundle.writestr(
            "review.html", ballot(version, cards, guidance=guidance.strip())
        )
        bundle.writestr("organizer.json", as_text(organizer))
    return archive.getvalue()
