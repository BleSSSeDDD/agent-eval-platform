"""Explain vacancy mismatches without changing the grade or the evidence."""

from collections import defaultdict, deque

from pydantic import ValidationError

from .core import vacancy_keys

FIELDS = (
    "company_name",
    "position_name",
    "min_salary",
    "location",
    "application_deadline",
    "tech_stack",
)


def vacancy_changes(reference, answer):
    expected = vacancy_keys(reference)
    try:
        actual = vacancy_keys(answer)
    except ValidationError as error:
        issue = error.errors(include_input=False, include_url=False)[0]
        return [
            {"kind": "invalid", "path": list(issue["loc"]), "reason": issue["type"]}
        ]

    # Reserve exact matches first, including repeated and out-of-order records.
    remaining = defaultdict(deque)
    for i, record in enumerate(expected):
        remaining[record].append(i)
    unmatched = {}
    for j, record in enumerate(actual):
        if remaining[record]:
            remaining[record].popleft()
        else:
            unmatched[j] = record
    missing = {i: expected[i] for indices in remaining.values() for i in indices}
    changes = []
    # Pair only unambiguous records. Avoid inventing a salary change between
    # unrelated vacancies just because they occupied the same array position.
    for identity in (lambda row: row[:2], lambda row: row[1]):
        left, right = defaultdict(list), defaultdict(list)
        for i, record in missing.items():
            left[identity(record)].append(i)
        for j, record in unmatched.items():
            right[identity(record)].append(j)
        for key, indices in left.items():
            if len(indices) != 1 or len(right[key]) != 1:
                continue
            i, j = indices[0], right[key][0]
            old, new = missing.pop(i), unmatched.pop(j)
            changed = [
                field for field, a, b in zip(FIELDS, old, new, strict=True) if a != b
            ]
            changes.append(
                {"kind": "changed", "expected": i, "actual": j, "fields": changed}
            )
    changes.extend({"kind": "missing", "expected": i} for i in sorted(missing))
    changes.extend({"kind": "extra", "actual": j} for j in unmatched)
    return changes


def differences(results):
    return {
        row.case.id: vacancy_changes(row.case.expected, row.prediction.output)
        for row in results
        if row.case.match == "vacancies" and row.output_ok is False
    }
