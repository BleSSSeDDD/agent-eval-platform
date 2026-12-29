"""Compare completed runs using the summary and case indexes only."""

from collections import defaultdict
from math import ulp
from statistics import fmean

from fastapi import APIRouter, Query, Request

from . import experiments, pages
from .models import Key, Summary

router = APIRouter(prefix="/api/analytics", tags=["Analytics"])

# A revision may keep its dataset ID through a fixture update. Treat the
# fingerprint and the scoring configuration together as the comparison key.
SCORING = (
    "judge_model",
    "evaluator_id",
    "evaluator_name",
    "evaluator_version",
    "evaluator_threshold",
)
METRICS = (
    "pass_rate",
    "p95_latency_ms",
    "input_tokens",
    "output_tokens",
    "cost_usd",
    "errors",
)
RUN_FIELDS = ("id", "created_at", "version", "total", "passed", *METRICS)


def _catalog(store, dataset_id, series_id, experiment_id, baseline_id):
    # Filter by the small dataset index before reading any summary JSON.
    datasets = {entry["id"]: entry["name"] for entry in store.datasets()}
    with store.session() as sql:
        for (key,) in sql("SELECT DISTINCT dataset_id FROM eval_run_index"):
            datasets.setdefault(key, key)
        revisions = [
            dict(
                zip(
                    ("dataset_id", "experiment_id", "series_id", "name", "revision"),
                    row,
                    strict=True,
                )
            )
            for row in sql(
                "SELECT d.dataset_id,e.id,e.series_id,e.name,e.revision "
                "FROM eval_experiments e JOIN eval_experiment_batches b ON e.id=b.experiment_id "
                "JOIN eval_experiment_items i ON i.batch_id=b.id "
                "JOIN eval_run_index d ON d.run_id=i.target_id "
                "GROUP BY d.dataset_id,e.id,e.series_id,e.name,e.revision ORDER BY MAX(d.created) DESC"
            )
        ]
        if baseline_id:
            base = sql(
                "SELECT dataset_id FROM eval_run_index WHERE run_id=?", (baseline_id,)
            ).fetchone()
            if not base:
                raise LookupError("Baseline run not found.")
            dataset_id = dataset_id or base[0]
        if not dataset_id:
            if experiment_id or series_id:
                dataset_id = next(
                    (
                        rev["dataset_id"]
                        for rev in revisions
                        if (not experiment_id or rev["experiment_id"] == experiment_id)
                        and (not series_id or rev["series_id"] == series_id)
                    ),
                    None,
                )
            else:
                row = sql(
                    "SELECT dataset_id FROM eval_run_index ORDER BY created DESC,run_id DESC LIMIT 1"
                ).fetchone()
                dataset_id = row[0] if row else None
        rows = sql(
            "SELECT r.summary,h.fingerprint FROM eval_run_index d "
            "JOIN eval_runs r ON r.id=d.run_id LEFT JOIN eval_headers h ON h.run_id=d.run_id "
            "WHERE d.dataset_id=? ORDER BY d.created DESC,d.run_id DESC",
            (dataset_id,),
        )
        links = experiments.run_links(store, dataset_id) if dataset_id else {}
        matches = []
        for raw, fingerprint in rows:
            run = Summary.model_validate_json(raw)
            link = links.get(run.id, {})
            if series_id and link.get("series_id") != series_id:
                continue
            if experiment_id and link.get("experiment_id") != experiment_id:
                continue
            matches.append((run, fingerprint))
    if baseline_id and not any(run.id == baseline_id for run, _ in matches):
        raise ValueError("Baseline is outside the selected dataset or experiment.")
    return datasets, revisions, dataset_id, links, matches


def _groups(store, matches, baseline_id):
    missing = [run.id for run, fingerprint in matches if not fingerprint]
    fingerprints = {}
    if missing:
        # Legacy imports have no index. Bound the number of bodies touched
        # per request, and keep unverified snapshots out of the comparison.
        if baseline_id in missing:
            missing.remove(baseline_id)
            missing.insert(0, baseline_id)
        with store.session() as sql:
            for key in missing[:10]:
                fingerprints[key] = pages.read_header(sql, key)[0]
    groups = defaultdict(list)
    for run, fingerprint in matches:
        fingerprint = fingerprint or fingerprints.get(run.id)
        if fingerprint:
            key = (fingerprint, *(getattr(run, field) for field in SCORING))
            groups[key].append(run)
    return groups, len(missing) - len(fingerprints)


def _case_stats(store, keys, baseline):
    # Neither prediction JSON nor input data crosses the SQL boundary.
    with store.session() as sql:
        rows = sql(
            "SELECT r.run_id,COUNT(*),SUM(r.scored),SUM(r.model_error),SUM(r.judge_error),"
            "SUM(CASE WHEN r.scored=0 OR b.scored=0 THEN 1 ELSE 0 END),"
            "SUM(CASE WHEN r.scored=b.scored AND r.scored=1 AND r.passed>b.passed THEN 1 ELSE 0 END),"
            "SUM(CASE WHEN r.scored=b.scored AND r.scored=1 AND r.passed<b.passed THEN 1 ELSE 0 END) "
            "FROM eval_results r JOIN eval_results b ON b.case_id=r.case_id AND b.run_id=? "
            f"WHERE r.run_id IN ({','.join('?' for _ in keys)}) GROUP BY r.run_id",
            (baseline, *keys),
        ).fetchall()
    return {key: counts for key, *counts in rows}


def _points(store, window, baseline, links):
    selected = {run.id: run for run in [baseline, *window]}
    counts = _case_stats(store, selected, baseline.id)
    points = {}
    for key, run in selected.items():
        if (
            key not in counts
            or counts[key][0] != run.total
            or run.total != baseline.total
        ):
            raise ValueError("Incomplete case index. Cannot compare these runs.")
        total, scored, agent, judge, excluded, improved, regressed = counts[key]
        point = {field: getattr(run, field) for field in RUN_FIELDS}
        point.update(
            experiment=links.get(key),
            tokens=(
                run.input_tokens + run.output_tokens
                if run.input_tokens is not None and run.output_tokens is not None
                else None
            ),
            model_errors=agent,
            judge_errors=judge,
            scored=scored,
            coverage=scored / total,
            changes=None,
            delta=None,
        )
        if key != baseline.id:
            previous = points[baseline.id]
            point["changes"] = {
                "improvements": improved,
                "regressions": regressed,
                "excluded": excluded,
            }
            point["delta"] = {
                metric: point[metric] - previous[metric]
                if point[metric] is not None and previous[metric] is not None
                else None
                for metric in (*METRICS, "tokens", "coverage")
            }
            cost, old = point["cost_usd"], previous["cost_usd"]
            if cost and old and abs(cost - old) <= 2 * max(ulp(cost), ulp(old)):
                point["delta"]["cost_usd"] = 0.0
        points[key] = point
    return points[baseline.id], [points[run.id] for run in reversed(window)]


def _versions(runs, window, links):
    # Retries and re-scores reuse predictions, so they are not independent trials.
    groups = defaultdict(list)
    visible = {}
    for run in window:
        link = links.get(run.id, {})
        visible[run.version, link.get("experiment_id")] = link
    for run in runs:
        link = links.get(run.id, {})
        key = (run.version, link.get("experiment_id"))
        if key in visible and link.get("kind") not in {"rescore", "retry"}:
            groups[key].append(run.pass_rate)
    return [
        {
            "version": key[0],
            "experiment_id": key[1],
            "name": visible[key].get("name"),
            "revision": visible[key].get("revision"),
            "count": len(rates),
            "mean": fmean(rates),
            "min": min(rates),
            "max": max(rates),
            "spread": max(rates) - min(rates) if len(rates) > 1 else None,
        }
        for key, rates in groups.items()
    ]


@router.get("")
def analytics(
    request: Request,
    dataset_id: Key | None = None,
    series_id: Key | None = None,
    experiment_id: Key | None = None,
    baseline_id: Key | None = None,
    offset: int = Query(0, ge=0),
    limit: int = Query(12, ge=1, le=50),
):
    """Page newest first, with points ordered chronologically for plotting."""
    store = getattr(request.state, "store", request.app.state.store)
    return compare_runs(
        store, dataset_id, series_id, experiment_id, baseline_id, offset, limit
    )


def compare_runs(
    store,
    dataset_id=None,
    series_id=None,
    experiment_id=None,
    baseline_id=None,
    offset=0,
    limit=12,
):
    datasets, revisions, dataset_id, links, matches = _catalog(
        store, dataset_id, series_id, experiment_id, baseline_id
    )
    groups, pending = _groups(store, matches, baseline_id)
    response = {
        "datasets": [{"id": key, "name": name} for key, name in datasets.items()],
        "experiments": revisions,
        "dataset_id": dataset_id,
        "experiment_id": experiment_id,
        "series_id": series_id,
        "groups": [],
        "pending": pending,
        "total": 0,
        "limit": limit,
        "offset": 0,
        "baseline": None,
        "runs": [],
        "versions": [],
    }
    for key, runs in groups.items():
        active = (
            any(run.id == baseline_id for run in runs)
            if baseline_id
            else not response["groups"]
        )
        response["groups"].append(
            {
                **dict(zip(SCORING, key[1:], strict=True)),
                "dataset_hash": key[0],
                "count": len(runs),
                "active": active,
                "baseline_id": runs[-1].id,
            }
        )
        if not active:
            continue
        baseline = next((run for run in runs if run.id == baseline_id), runs[-1])
        if offset >= len(runs):
            offset = (len(runs) - 1) // limit * limit
        window = runs[offset : offset + limit]
        response["baseline"], response["runs"] = _points(store, window, baseline, links)
        response.update(
            total=len(runs),
            offset=offset,
            versions=_versions(runs, window, links),
        )
    return response
