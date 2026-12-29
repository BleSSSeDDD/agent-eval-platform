from agent_eval.core import check
from agent_eval.models import Prediction
from agent_eval.store import builtins


def test_vacancy_deadlines_and_unknown_salary():
    case = builtins()["internhub"].cases[0]
    job = case.expected[0]
    assert check(case, Prediction(id=case.id, output=[job])).passed
    missing = {key: value for key, value in job.items() if key != "application_deadline"}
    assert not check(case, Prediction(id=case.id, output=[missing])).passed
    for changes in ({"application_deadline": "2027-05-11"}, {"min_salary": 0}):
        assert not check(case, Prediction(id=case.id, output=[{**job, **changes}])).passed
