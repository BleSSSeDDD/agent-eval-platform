import argparse
import asyncio
import importlib
import os
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile

import httpx
from pydantic import TypeAdapter

from .core import comparable, evaluate
from .integrations import Ollama, try_export, validate_export
from .models import DatasetInput, Prediction, Report, RunInput
from .numbers import checked_json
from .runner import resolve
from .sdk import python_runner
from .store import Store, builtins, identify, read_cases


def markdown(report: Report) -> str:
    gate = "PASS" if report.gate_passed else "FAIL"
    rows = [
        f"### {gate} · {report.passed}/{report.total} cases · minimum {report.min_pass:.1%}",
        f"Scored {report.scored}/{report.total} · errors {report.errors}",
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
        result = ("pass" if item.passed else "fail") if comparable(item) else "unscored"
        rows.append(f"| {item.case.id} | {result} | {', '.join(issues)} |")
    for title, ids in (
        ("Regressions", report.regressions),
        ("Improvements", report.improvements),
        ("Excluded from comparison", report.excluded),
    ):
        if ids:
            rows.extend(["", f"**{title}** " + ", ".join(ids)])
    return "\n".join(rows)


def write_report(report: Report, path: Path) -> None:
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
    try:
        temp.write_text(report.model_dump_json(indent=2), encoding="utf-8")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def local_agent(target: str):
    """Local CLI only. Never resolve Python imports from an API request."""
    module, separator, name = target.partition(":")
    if (
        not separator
        or not name.isidentifier()
        or not all(part.isidentifier() for part in module.split("."))
    ):
        raise ValueError("use --agent module:callable")
    try:
        return getattr(importlib.import_module(module), name)
    except Exception:  # noqa: BLE001 - local module initialization can fail with secrets
        raise ValueError("cannot load --agent module:callable") from None


def run(args) -> Report:
    database = os.getenv("EVAL_SQLITE", "agent-eval.sqlite3")
    protected = [Path(database + suffix) for suffix in ("", "-wal", "-shm", "-journal")]
    protected.extend(
        Path(os.environ[k])
        for k in ("EVAL_RUNNERS_FILE", "EVAL_WORKSPACE_FILE", "EVAL_METRICS_FILE")
        if os.getenv(k)
    )
    paths = [args.baseline, args.dataset, args.predictions, *protected]
    if args.report and args.report.resolve() in {
        path.resolve() for path in paths if path
    }:
        raise ValueError("use a separate output file for the report")
    export = validate_export()
    catalog = builtins()
    data = catalog["demo"]
    if args.dataset:
        source = DatasetInput(name=args.dataset.stem, cases=read_cases(args.dataset))
        data = identify(source, catalog)
    predictions = None
    if args.predictions:
        predictions = TypeAdapter(list[Prediction]).validate_json(
            checked_json(args.predictions.read_bytes())
        )
    baseline = (
        Report.model_validate_json(checked_json(args.baseline.read_bytes()))
        if args.baseline
        else None
    )
    if baseline and baseline.dataset_id != data.id:
        raise ValueError("comparison requires identical cases and dataset IDs")
    runner = resolve(args.runner) if args.runner else None
    version = args.version or (runner.version if runner else None)
    if args.agent:
        version = version or args.agent
        runner = python_runner(local_agent(args.agent), version)
    payload = RunInput(
        dataset_id=data.id,
        version=version or ("import" if predictions is not None else "v2"),
        predictions=predictions,
        min_pass=args.min_pass,
        judge=args.judge,
        baseline_id=baseline.id if baseline else None,
    )
    judge = Ollama() if args.judge else None
    if runner:
        payload.predictions = asyncio.run(runner.batch(data, baseline, judge))
    report = evaluate(data, payload, baseline, judge)
    if export:
        report.export_status = "pending"
    store = Store() if args.save else None
    if store:
        if data.id not in catalog:
            store.add_dataset(data)
        if baseline:
            store.save(baseline, if_absent=True)
        store.save(report)
    if args.report:
        write_report(report, args.report)
    if export:
        report = try_export(report)
        if store:
            store.update_export(report)
        if args.report:
            write_report(report, args.report)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run an agent or score predictions.")
    parser.add_argument("command", choices=["run"])
    parser.add_argument("--version", help="demo v1/v2 or version label for this run")
    parser.add_argument("--dataset", type=Path)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--predictions", type=Path)
    source.add_argument("--runner", help="named demo or configured HTTP runner")
    source.add_argument("--agent", help="trusted local Python module:callable")
    parser.add_argument("--report", type=Path, help="write the full JSON report")
    parser.add_argument("--baseline", type=Path, help="compare against a JSON report")
    parser.add_argument("--min-pass", type=float, default=1.0)
    parser.add_argument("--judge", action="store_true", help="grade with local Ollama")
    parser.add_argument("--save", action="store_true", help="save to the UI history")
    try:
        report = run(parser.parse_args(argv))
    except (ValueError, OSError, LookupError, httpx.HTTPError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(markdown(report))
    if report.export_error:
        print(report.export_error, file=sys.stderr)
        return 2
    return 0 if report.gate_passed else 1


if __name__ == "__main__":
    sys.exit(main())
