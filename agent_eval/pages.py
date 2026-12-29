"""Read bounded case pages without deserializing the full report on every click."""

import json
from collections import Counter
from itertools import batched

from .core import calibration_from_counts, canonical, case_fingerprint, comparable
from .diagnostics import differences as vacancy_differences
from .models import Report, Result


def create_index_tables(sql):
    sql(
        "CREATE TABLE IF NOT EXISTS eval_headers "
        "(run_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, header TEXT NOT NULL)"
    )
    sql(
        "CREATE TABLE IF NOT EXISTS eval_results "
        "(run_id TEXT NOT NULL, case_id TEXT NOT NULL, ordinal INTEGER NOT NULL, "
        "passed INTEGER NOT NULL, scored INTEGER NOT NULL, model_error INTEGER NOT NULL, "
        "judge_error INTEGER NOT NULL, judge_ok INTEGER, result TEXT NOT NULL, "
        "PRIMARY KEY(run_id, case_id), UNIQUE(run_id, ordinal))"
    )
    sql(
        "CREATE TABLE IF NOT EXISTS eval_input_groups "
        "(run_id TEXT NOT NULL, ordinal INTEGER NOT NULL, input_group INTEGER NOT NULL, "
        "PRIMARY KEY(run_id, ordinal))"
    )


def index_inputs(sql, key, inputs):
    # Same input identity as a blind review kit. Persist only ordinal numbers,
    # and keep the first occurrence stable if two readers upgrade an old run.
    first = {}
    for batch in batched(inputs, 100):
        values = []
        for ordinal, value in batch:
            values.extend((key, ordinal, first.setdefault(canonical(value), ordinal)))
        sql(
            "INSERT INTO eval_input_groups VALUES "
            + ",".join(["(?,?,?)"] * len(batch))
            + " ON CONFLICT(run_id,ordinal) DO NOTHING",
            values,
        )


def header(report: Report):
    return json.dumps(
        {
            **report.model_dump(mode="json", exclude={"results", "calibration"}),
            "model_errors": sum(r.error is not None for r in report.results),
            "judge_errors": sum(r.judge_error is not None for r in report.results),
        }
    )


def index_report(sql, report: Report):
    # The header and its rows become visible in the same transaction. Concurrent
    # readers of an older database can safely race to build the missing index.
    added = sql(
        "INSERT INTO eval_headers VALUES (?,?,?) ON CONFLICT(run_id) DO NOTHING",
        (report.id, case_fingerprint(r.case for r in report.results), header(report)),
    )
    if not added.rowcount:
        return
    for start in range(0, len(report.results), 100):
        batch = report.results[start : start + 100]
        values = []
        for i, result in enumerate(batch, start):
            values.extend(
                (
                    report.id,
                    result.case.id,
                    i,
                    int(result.passed),
                    int(comparable(result)),
                    int(result.error is not None),
                    int(result.judge_error is not None),
                    None if result.judge_ok is None else int(result.judge_ok),
                    result.model_dump_json(exclude={"human_ok"}),
                )
            )
        sql(
            "INSERT INTO eval_results VALUES "
            + ",".join(["(?,?,?,?,?,?,?,?,?)"] * len(batch)),
            values,
        )
    index_inputs(
        sql,
        report.id,
        (
            (i, r.case.input)
            for i, r in enumerate(report.results)
            if r.judge_ok is not None
        ),
    )


def read_header(sql, key):
    row = sql(
        "SELECT fingerprint, header FROM eval_headers WHERE run_id=?", (key,)
    ).fetchone()
    if not row:
        original = sql("SELECT body FROM eval_runs WHERE id=?", (key,)).fetchone()
        if not original:
            raise LookupError("run not found")
        index_report(sql, Report.model_validate_json(original[0]))
        row = sql(
            "SELECT fingerprint, header FROM eval_headers WHERE run_id=?", (key,)
        ).fetchone()
    data = json.loads(row[1])
    if (data.get("judge_model") or data.get("evaluator_id")) and not sql(
        "SELECT 1 FROM eval_input_groups WHERE run_id=? LIMIT 1", (key,)
    ).fetchone():
        rows = sql(
            "SELECT ordinal,result FROM eval_results WHERE run_id=? "
            "AND judge_ok IS NOT NULL ORDER BY ordinal",
            (key,),
        )
        index_inputs(
            sql, key, ((i, json.loads(body)["case"]["input"]) for i, body in rows)
        )
    return row[0], data


def progress(sql, key):
    rows = sql(
        "SELECT l.human_ok,COUNT(*),COUNT(r.judge_ok),"
        "SUM(CASE WHEN l.human_ok=r.judge_ok THEN 1 ELSE 0 END) FROM eval_labels l "
        "JOIN eval_results r ON r.run_id=l.run_id AND r.case_id=l.case_id "
        "LEFT JOIN eval_input_groups g ON g.run_id=r.run_id AND g.ordinal=r.ordinal "
        "WHERE l.run_id=? AND l.human_ok IS NOT NULL GROUP BY l.human_ok,g.input_group",
        (key,),
    )
    labelled = 0
    counts = Counter()
    groups = {"tpr": Counter(), "tnr": Counter()}
    for human, total, paired, hits in rows:
        labelled += total
        if paired:
            counts[human, human] += hits
            counts[human, 1 - human] += paired - hits
            groups["tpr" if human else "tnr"][hits, paired] += 1
    # A histogram bounds the response even when every input is distinct.
    histogram = {
        rate: [
            {"sum": hits, "count": paired, "frequency": frequency}
            for (hits, paired), frequency in sorted(group.items())
        ]
        for rate, group in groups.items()
    }
    return labelled, calibration_from_counts(counts), histogram


def result_with_label(body, label):
    result = Result.model_validate_json(body)
    result.human_ok = bool(label) if label is not None else None
    return result


FILTERS = {
    "All": "1=1",
    "Failed": "r.passed=0",
    "Unlabelled": "l.human_ok IS NULL AND r.model_error=0",
    "Model error": "r.model_error=1",
    "Judge error": "r.judge_error=1",
    "False pass": "l.human_ok=0 AND r.judge_ok=1",
    "False fail": "l.human_ok=1 AND r.judge_ok=0",
    "Improved": "r.scored=1 AND b.scored=1 AND r.passed=1 AND b.passed=0",
    "Regression": "r.scored=1 AND b.scored=1 AND r.passed=0 AND b.passed=1",
}


def page(sql, key, *, offset, limit, filter, q, baseline_id, focus, compact=False):
    fingerprint, report = read_header(sql, key)
    if baseline_id is None:
        baseline_id = report.get("baseline_id")
    if filter not in FILTERS or (
        not baseline_id and filter in {"Improved", "Regression"}
    ):
        raise ValueError("invalid case filter for this comparison")
    base = " FROM eval_results r LEFT JOIN eval_labels l ON l.run_id=r.run_id AND l.case_id=r.case_id"
    params = []
    comparison = None
    if baseline_id:
        other, before = read_header(sql, baseline_id)
        if (
            other != fingerprint
            or report["judge_model"] != before["judge_model"]
            or report.get("evaluator_id") != before.get("evaluator_id")
            or report.get("dataset_id") != before.get("dataset_id")
        ):
            raise ValueError(
                "comparison requires identical cases, evaluator and judge model"
            )
        base += " JOIN eval_results b ON b.case_id=r.case_id AND b.run_id=?"
        base += (
            " LEFT JOIN eval_labels bl ON bl.run_id=b.run_id AND bl.case_id=b.case_id"
        )
        params.append(baseline_id)
        comparison = {"excluded": [], "improvements": [], "regressions": []}
        differences = sql(
            "SELECT r.case_id,r.passed,r.scored,b.scored"
            + base
            + " WHERE r.run_id=? AND (r.scored=0 OR b.scored=0 OR r.passed<>b.passed) ORDER BY r.case_id",
            (baseline_id, key),
        ).fetchall()
        for case_id, passed, scored, was_scored in differences:
            group = "improvements" if passed else "regressions"
            comparison[group if scored and was_scored else "excluded"].append(case_id)
    base += " WHERE r.run_id=? AND " + FILTERS[filter]
    params.append(key)
    if q:
        base += " AND LOWER(r.case_id) LIKE ? ESCAPE '!'"
        params.append(
            "%"
            + q.lower().replace("!", "!!").replace("_", "!_").replace("%", "!%")
            + "%"
        )
    matched = sql("SELECT COUNT(*)" + base, params).fetchone()[0]
    if focus:
        pos = sql(
            "SELECT r.ordinal" + base + " AND r.case_id=?", [*params, focus]
        ).fetchone()
        if pos:
            index = sql(
                "SELECT COUNT(*)" + base + " AND r.ordinal<?", [*params, pos[0]]
            ).fetchone()[0]
            offset = index // limit * limit
    if offset >= matched:
        offset = max(0, matched - 1) // limit * limit
    columns = "r.result,l.human_ok"
    if baseline_id:
        columns += ",b.result,bl.human_ok"
    items = sql(
        "SELECT " + columns + base + " ORDER BY r.ordinal LIMIT ? OFFSET ?",
        [*params, limit, offset],
    ).fetchall()
    labelled, report["calibration"], groups = progress(sql, key)
    report["results"] = [result_with_label(row[0], row[1]) for row in items]
    if compact:
        visible = {r.case.id for r in report["results"]}
        for section in (report, comparison):
            if section is None:
                continue
            section["counts"] = {}
            for name in ("improvements", "regressions", "excluded"):
                ids = section.get(name, [])
                section["counts"][name] = len(ids)
                section[name] = [cid for cid in ids if cid in visible]
    return {
        "report": report,
        "differences": vacancy_differences(report["results"]),
        "comparison": comparison,
        "matched": matched,
        "labelled": labelled,
        "calibration_groups": groups,
        "previous": [result_with_label(row[2], row[3]) for row in items]
        if baseline_id
        else [],
        "offset": offset,
        "limit": limit,
    }
