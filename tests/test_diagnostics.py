from agent_eval.diagnostics import vacancy_changes
from scripts.build_demo import snapshot


def vacancy(city, salary):
    return {
        "company_name": "Example",
        "position_name": "Engineer",
        "location": city,
        "min_salary": salary,
        "tech_stack": ["Go", "SQL"],
    }


def test_unchanged_reordered_rows_never_appear_as_differences():
    one, two = vacancy("Kazan", 0), vacancy("Moscow", 100)
    actual = [{**two, "min_salary": 50}, {**one, "tech_stack": ["sql", "go"]}, one]
    assert vacancy_changes([one, one, two], actual) == [
        {"kind": "changed", "expected": 2, "actual": 0, "fields": ["min_salary"]}
    ]
    assert vacancy_changes([one, two], [one, one, two]) == [
        {"kind": "extra", "actual": 1}
    ]
    assert vacancy_changes([one, two], [two]) == [{"kind": "missing", "expected": 0}]
    assert vacancy_changes([one], [{**one, "min_salary": "0"}])[0]["kind"] == "invalid"


def test_ambiguous_pairs_are_left_unmatched():
    old = [vacancy("A", 10), vacancy("B", 20)]
    new = [vacancy("C", 30), vacancy("D", 40)]
    assert [row["kind"] for row in vacancy_changes(old, new)] == [
        "missing",
        "missing",
        "extra",
        "extra",
    ]


def test_bundled_qwen_errors_are_explained_per_field():
    fixture = snapshot()
    changes = fixture["differences"]
    before, after = changes["internhub-current"], changes["internhub-concise"]
    assert "application_deadline" in before["single"][0]["fields"]
    assert "single" not in after
    assert after["no-salary"][0]["fields"] == ["min_salary"]
    assert after["no-openings"] == [{"kind": "extra", "actual": 0}]
    assert [issue["fields"] for issue in after["two-tracks"]] == [
        ["min_salary"],
        ["min_salary"],
    ]
