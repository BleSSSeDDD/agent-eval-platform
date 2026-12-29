"""Versioned gates over immutable reports. No judge, runner or export calls."""

import argparse
import json
import sys
from datetime import UTC, datetime
from decimal import Decimal
from html import escape
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field, ValidationError, model_validator

from .core import comparable, compare, validate_baseline
from .models import MAX_MEASUREMENT, Key, Milliseconds, Model, Name, Rate, Report
from .numbers import checked_json
from .paths import protected

router = APIRouter(prefix="/api/quality", tags=["Quality gates"])
Count = Annotated[int, Field(ge=0, le=MAX_MEASUREMENT)]
Amount = Annotated[float, Field(ge=0, le=MAX_MEASUREMENT)]


class Limits(Model):
    """Rates and rate drops are fractions. Increases are in original units."""

    min_pass: Rate | None = None
    min_coverage: Rate | None = None
    max_errors: Count | None = None
    max_regressions: Count | None = None
    max_p95_ms: Milliseconds | None = None
    max_cost_usd: Amount | None = None
    max_tokens: Count | None = None
    max_pass_drop: Rate | None = None
    max_coverage_drop: Rate | None = None
    max_error_increase: Count | None = None
    max_p95_increase_ms: Milliseconds | None = None
    max_cost_increase_usd: Amount | None = None
    max_token_increase: Count | None = None

    @model_validator(mode="after")
    def enabled(self):
        if not self.model_dump(exclude_none=True):
            raise ValueError("Enable at least one check.")
        return self


class Policy(Model):
    name: Name = Field(pattern=r"^[^\x00-\x1f\x7f]+$")
    limits: Limits


class Draft(Policy):
    previous_id: Key | None = None


class Revision(Draft):
    id: Key
    version: int = Field(ge=1)
    created_at: datetime


class Evaluation(Model):
    run_id: Key
    baseline_id: Key | None = None
    policy_id: Key | None = None
    policy: Policy | None = None

    @model_validator(mode="after")
    def one_policy(self):
        if (self.policy is None) == (self.policy_id is None):
            raise ValueError("Provide either a saved policy ID or a draft policy.")
        return self


def _measure(report: Report):
    scored = sum(map(comparable, report.results))
    # Sum decimal prices from the evidence to avoid rounding across budget
    # boundaries (e.g. $0.10 + $0.20). Usage totals were verified separately.
    cost = None
    if report.cost_usd is not None:
        cost = sum(Decimal(str(r.prediction.cost_usd)) for r in report.results)
    tokens = None
    if report.input_tokens is not None and report.output_tokens is not None:
        tokens = report.input_tokens + report.output_tokens
    return {
        "id": report.id,
        "total": report.total,
        "passed": report.passed,
        "scored": scored,
        "pass_rate": report.pass_rate,
        "coverage": scored / report.total,
        "errors": report.errors,
        "p95_ms": report.p95_latency_ms,
        "cost_usd": float(cost) if cost is not None else None,
        "tokens": tokens,
    }


def evaluate_gate(candidate: Report, policy: Policy, baseline: Report | None = None):
    """Recheck the evidence on both sides, ignoring any previous comparison."""
    try:
        validate_baseline(
            [r.case for r in candidate.results],
            candidate.judge_model,
            candidate,
            candidate.evaluator_id,
        )
    except ValueError as exc:
        raise ValueError(str(exc).replace("baseline", "candidate")) from None
    changes = previous = None
    if baseline:
        if candidate.id == baseline.id:
            raise ValueError("Choose different candidate and baseline runs.")
        if candidate.dataset_id != baseline.dataset_id:
            raise ValueError("Comparison requires identical dataset IDs.")
        if any(
            getattr(candidate, key) != getattr(baseline, key)
            for key in ("evaluator_name", "evaluator_version", "evaluator_threshold")
        ):
            raise ValueError("Comparison requires identical evaluator settings.")
        changes = compare(
            candidate.results, candidate.judge_model, baseline, candidate.evaluator_id
        )
        previous = _measure(baseline)
    current = _measure(candidate)
    checks = []

    def check(rule, label, value, missing=None):
        limit = getattr(policy.limits, rule)
        if limit is None:
            return
        minimum = rule.startswith("min_")
        ok = value is not None and (value >= limit if minimum else value <= limit)
        checks.append(
            {
                "rule": rule,
                "label": label,
                "operator": ">=" if minimum else "<=",
                "limit": limit,
                "value": value,
                "passed": ok,
                "reason": missing if value is None else None,
            }
        )

    need_base = "Select a baseline run."
    check("min_pass", "Pass rate", current["pass_rate"])
    check("min_coverage", "Coverage", current["coverage"])
    check("max_errors", "Errors", current["errors"])
    check(
        "max_regressions",
        "Regressions",
        len(changes.regressions) if changes and not changes.excluded else None,
        f"{len(changes.excluded)} unscored pairs. Re-run failed cases."
        if changes
        else need_base,
    )
    for metric, name, rule, delta_rule, evidence in (
        (
            "p95_ms",
            "Latency p95 (ms)",
            "max_p95_ms",
            "max_p95_increase_ms",
            "latency_ms",
        ),
        ("cost_usd", "Cost (USD)", "max_cost_usd", "max_cost_increase_usd", "cost_usd"),
        (
            "tokens",
            "Total tokens",
            "max_tokens",
            "max_token_increase",
            "input_tokens and output_tokens",
        ),
    ):
        value = current[metric]
        missing = f"Record {evidence} for every candidate case."
        check(rule, name, value, missing)
        change = None
        if previous is None:
            missing = need_base
        elif previous[metric] is None:
            missing = f"Record {evidence} for every baseline case."
        elif value is not None:
            delta = Decimal(str(value)) - Decimal(str(previous[metric]))
            change = int(delta) if metric == "tokens" else float(delta)
        check(delta_rule, f"{name} increase", change, missing)

    for key, rule, label in (
        ("passed", "max_pass_drop", "Pass rate drop"),
        ("scored", "max_coverage_drop", "Coverage drop"),
    ):
        # Identical cases imply identical denominators.
        drop = (previous[key] - current[key]) / candidate.total if previous else None
        check(rule, label, drop, need_base)
    check(
        "max_error_increase",
        "Error increase",
        current["errors"] - previous["errors"] if previous else None,
        need_base,
    )
    return {
        "passed": all(item["passed"] for item in checks),
        "policy": policy.model_dump(mode="json", exclude_none=True),
        "dataset_id": candidate.dataset_id,
        "candidate": current,
        "baseline": previous,
        "comparison": changes.model_dump() if changes else None,
        "checks": checks,
    }


def init(store):
    with store.session() as sql:
        sql(
            "CREATE TABLE IF NOT EXISTS eval_quality_policies (id TEXT PRIMARY KEY, "
            "series TEXT NOT NULL, version INTEGER NOT NULL, body TEXT NOT NULL, "
            "UNIQUE(series,version))"
        )


def _store(request):
    return getattr(request.state, "store", request.app.state.store)


def _revision(sql, key):
    row = sql("SELECT body FROM eval_quality_policies WHERE id=?", (key,)).fetchone()
    if row is None:
        raise LookupError("Policy version not found.")
    return Revision.model_validate_json(row[0])


@router.get("/policies")
def policies(request: Request):
    with _store(request).session() as sql:
        rows = sql(
            "SELECT body FROM eval_quality_policies ORDER BY series,version DESC"
        ).fetchall()
    return [Revision.model_validate_json(body) for (body,) in rows]


@router.post("/policies", status_code=201)
def publish(request: Request, payload: Draft):
    with _store(request).session() as sql:
        previous = _revision(sql, payload.previous_id) if payload.previous_id else None
        if previous and previous.name != payload.name:
            raise ValueError("Keep the name when publishing a new version.")
        revision = Revision(
            **payload.model_dump(),
            id=uuid4().hex,
            version=previous.version + 1 if previous else 1,
            created_at=datetime.now(UTC),
        )
        inserted = sql(
            "INSERT INTO eval_quality_policies (id,series,version,body) VALUES (?,?,?,?) "
            "ON CONFLICT(series,version) DO NOTHING",
            (
                revision.id,
                revision.name.casefold(),
                revision.version,
                revision.model_dump_json(),
            ),
        )
        if not inserted.rowcount:
            raise HTTPException(
                409, "Version already exists. Open the latest version or rename."
            )
    return revision


@router.post("/check")
def check_policy(request: Request, payload: Evaluation):
    store = _store(request)
    policy = payload.policy
    if payload.policy_id:
        with store.session() as sql:
            policy = _revision(sql, payload.policy_id)
    return evaluate_gate(
        store.report(payload.run_id),
        policy,
        store.report(payload.baseline_id) if payload.baseline_id else None,
    )


def _format(rule, value):
    if value is None:
        return "Missing"
    if rule in ("min_pass", "min_coverage", "max_pass_drop", "max_coverage_drop"):
        percent = Decimal(str(value)).scaleb(2).normalize()
        number = str(percent) if percent.adjusted() < -6 else format(percent, "f")
        return number + ("%" if rule.startswith("min_") else " pp")
    return str(value)


def markdown(result):
    """Keep arbitrary predictions, traces and exception text out of CI logs."""
    verdict = "PASS" if result["passed"] else "FAIL"
    policy = result["policy"]
    title = escape(" ".join(policy["name"].split())).replace("`", "&#96;")
    if "version" in policy:
        title += f" v{policy['version']}"
    lines = [
        f"### {verdict} · Quality gate · `{title}`",
        "",
        "| Run | Passed | Scored | Errors | p95 (ms) | USD | Tokens |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for role in ("baseline", "candidate"):
        if run := result[role]:
            cells = [
                f"{role.title()} `{run['id']}`",
                f"{run['passed']}/{run['total']}",
                f"{run['scored']}/{run['total']}",
                *(
                    _format("", run[key])
                    for key in ("errors", "p95_ms", "cost_usd", "tokens")
                ),
            ]
            lines.append("| " + " | ".join(cells) + " |")
    lines += [
        "",
        "| Check | Actual | Limit | Result |",
        "| --- | ---: | ---: | --- |",
    ]
    for item in result["checks"]:
        actual = _format(item["rule"], item["value"])
        limit = _format(item["rule"], item["limit"])
        status = "Pass" if item["passed"] else "**Fail**"
        if item["reason"]:
            status += " · " + item["reason"]
        lines.append(
            f"| {item['label']} | {actual} | {item['operator']} {limit} | {status} |"
        )
    for category, ids in (result["comparison"] or {}).items():
        if ids:
            sample = ", ".join(f"`{key}`" for key in ids[:10])
            if len(ids) > 10:
                sample += f" (+{len(ids) - 10} more)"
            lines.extend(["", f"**{category.title()} ({len(ids)})** {sample}"])
    return "\n".join(lines) + "\n"


def _read(path, role, model):
    try:
        data = checked_json(path.read_bytes())
        if (
            model is Policy
            and isinstance(raw := json.loads(data), dict)
            and "id" in raw
        ):
            model = Revision
        return model.model_validate_json(data)
    except ValidationError as exc:
        error = exc.errors(include_input=False, include_url=False)[0]
        field = ".".join(map(str, error["loc"]))
        raise ValueError(f"Invalid {role} {field} ({error['type']})") from None
    except (ValueError, RecursionError):
        raise ValueError(f"Invalid {role} JSON or numeric precision.") from None
    except OSError:
        raise ValueError(f"Cannot read the {role} file.") from None


def _write(path: Path, text: str, inputs):
    if protected(path) or path.resolve() in {file.resolve() for file in inputs if file}:
        raise ValueError("Choose a separate JSON output file.")
    with NamedTemporaryFile(dir=path.parent, delete=False) as temporary:
        temp = Path(temporary.name)
    try:
        temp.write_text(text, encoding="utf-8")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Check exported reports and print a Markdown step summary.",
        epilog="Exit codes: 0 passed, 1 failed gate, 2 invalid input or output.",
    )
    parser.add_argument(
        "--candidate", required=True, type=Path, help="candidate run JSON"
    )
    parser.add_argument(
        "--baseline", type=Path, help="baseline run JSON for relative checks"
    )
    parser.add_argument("--policy", required=True, type=Path, help="Studio policy JSON")
    parser.add_argument(
        "--json",
        metavar="PATH",
        help="write the decision JSON, or - for JSON on stdout",
    )
    args = parser.parse_args(argv)
    try:
        result = evaluate_gate(
            _read(args.candidate, "candidate", Report),
            _read(args.policy, "policy", Policy),
            _read(args.baseline, "baseline", Report) if args.baseline else None,
        )
        if args.json:
            text = json.dumps(result, indent=2, allow_nan=False) + "\n"
            if args.json == "-":
                print(text, end="")
            else:
                _write(
                    Path(args.json), text, (args.candidate, args.policy, args.baseline)
                )
        if args.json != "-":
            print(markdown(result))
        return 0 if result["passed"] else 1
    except (ValueError, OSError, RecursionError) as exc:
        if args.json != "-":
            print(
                "### ERROR · Quality gate could not evaluate these reports. See job logs."
            )
        print("Quality gate · " + " ".join(str(exc).split())[:320], file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
