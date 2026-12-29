import argparse
import sys
from pathlib import Path

import httpx
from pydantic import TypeAdapter

from .core import evaluate
from .integrations import Ollama, export_traces
from .models import DatasetInput, Prediction, Report, RunInput
from .store import Store, builtins, identify, read_cases


def markdown(report: Report) -> str:
    gate = "PASS" if report.gate_passed else "FAIL"
    rows = [
        f"### {gate} · {report.passed}/{report.total} cases · minimum {report.min_pass:.1%}",
        "",
        "| Case | Result | Issues |",
        "| --- | --- | --- |",
    ]
    for item in report.results:
        issues = []
        if item.error:
            issues.append("runtime")
        if item.judge_error:
            issues.append(item.judge_error)
        if item.calls_ok is False:
            issues.append("calls")
        if item.output_ok is False:
            issues.append("output")
        if item.case.match == "judge" and item.judge_ok is False:
            issues.append("judge")
        result = "pass" if item.passed else "fail"
        rows.append(f"| {item.case.id} | {result} | {', '.join(issues)} |")
    for title, ids in (("Regressions", report.regressions), ("Improvements", report.improvements)):
        if ids:
            rows.extend(["", f"**{title}** " + ", ".join(ids)])
    return "\n".join(rows)


def run(args) -> Report:
    catalog = builtins()
    data = catalog["demo"]
    if args.dataset:
        source = DatasetInput(name=args.dataset.stem, cases=read_cases(args.dataset))
        data = identify(source, catalog)
    predictions = None
    if args.predictions:
        predictions = TypeAdapter(list[Prediction]).validate_json(args.predictions.read_bytes())
    baseline = Report.model_validate_json(args.baseline.read_bytes()) if args.baseline else None
    payload = RunInput(
        dataset_id=data.id,
        version=args.version or ("import" if predictions is not None else "v2"),
        predictions=predictions,
        min_pass=args.min_pass,
        judge=args.judge,
    )
    report = evaluate(data, payload, baseline, Ollama() if args.judge else None)
    if args.save:
        store = Store()
        if data.id not in catalog:
            store.add_dataset(data)
        store.save(report)
    if args.report:
        args.report.write_text(report.model_dump_json(indent=2), encoding="utf-8")
    export_traces(report)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run the offline demo or score predictions.")
    parser.add_argument("command", choices=["run"])
    parser.add_argument("--version", help="demo v1/v2 or an imported run name")
    parser.add_argument("--dataset", type=Path)
    parser.add_argument("--predictions", type=Path)
    parser.add_argument("--report", type=Path, help="write the full JSON report")
    parser.add_argument("--baseline", type=Path, help="compare against a JSON report")
    parser.add_argument("--min-pass", type=float, default=1.0)
    parser.add_argument("--judge", action="store_true", help="grade with local Ollama")
    parser.add_argument("--save", action="store_true", help="save to the UI history")
    try:
        report = run(parser.parse_args(argv))
    except (ValueError, OSError, httpx.HTTPError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(markdown(report))
    return 0 if report.gate_passed else 1


if __name__ == "__main__":
    sys.exit(main())
