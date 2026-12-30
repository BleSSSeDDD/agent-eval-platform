"""Build a reviewer-only form and a separate organizer key. Never call a model."""

import hashlib
import io
import json
import random
import uuid
from zipfile import ZIP_DEFLATED, ZipFile

from pydantic import Field

from .core import canonical, validate_baseline
from .models import Model, Report
from .store import data_dir

SCHEMA = "agent-eval-validation/1"


class ReviewInstructions(Model):
    guidance: str = Field(default="", max_length=1000)


def as_text(value):
    # Preserve the actual JSON number, including integers over 2**53.
    return json.dumps(value, ensure_ascii=False, indent=2)


def judge_metadata(report: Report) -> dict:
    return {
        "run": report.id,
        "model": report.judge_model,
        "evaluatorId": report.evaluator_id,
        "evaluatorName": report.evaluator_name,
        "evaluatorVersion": report.evaluator_version,
    }


def _assignment(report, guidance):
    # Bind the evidence and human instructions, never the judge's decision.
    # Sort before assigning random reviewer codes. Keep raw inputs out of the key.
    content = {
        "guidance": guidance,
        "cases": {
            r.case.id: [
                r.case.model_dump(mode="json"),
                r.prediction.output,
                [call.model_dump(mode="json") for call in r.prediction.calls],
                r.error is not None,
            ]
            for r in report.results
        },
    }
    return hashlib.sha256(canonical(content).encode()).hexdigest()


def ballot(version, cards, field="answer", guidance=""):
    template = (data_dir() / "ballot.html").read_text(encoding="utf-8")
    payload = json.dumps(
        {"version": version, "cards": cards, "field": field, "guidance": guidance},
        ensure_ascii=False,
    )
    return template.replace("__REVIEW_DATA__", payload.replace("<", r"\u003c"))


def make_kit(report: Report, guidance: str = "") -> tuple[dict, dict]:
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
    guidance = guidance.strip()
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
                "category": row.case.category or row.case.match,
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
        "assignment": _assignment(report, guidance),
        "judgeInfo": judge_metadata(report),
        "excluded": len(report.results) - len(rows),
        "items": items,
    }
    return {"version": version, "cards": cards, "guidance": guidance}, organizer


def review_pack(report: Report, guidance: str = "") -> bytes:
    deck, organizer = make_kit(report, guidance)
    archive = io.BytesIO()
    with ZipFile(archive, "w", compression=ZIP_DEFLATED) as bundle:
        bundle.writestr("review.html", ballot(**deck))
        bundle.writestr("organizer.json", as_text(organizer))
    return archive.getvalue()
