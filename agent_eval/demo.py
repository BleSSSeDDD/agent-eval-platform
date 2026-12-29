"""A local vacancy search graph. The original policy ignores the city filter."""

from time import perf_counter
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from . import sdk
from .models import Case, Prediction

JOBS = {
    "go-1": {"skill": "Go", "city": "Kazan", "company": "Beacon"},
    "go-2": {"skill": "Go", "city": "Samara", "company": "Orbit"},
    "qa-1": {"skill": "Python", "city": "Tomsk", "company": "Sail"},
}


def search(skill: str, city: str | None = None) -> list[str]:
    return [
        key
        for key, job in JOBS.items()
        if job["skill"] == skill and (city is None or city == job["city"])
    ]


def details(job_id: str) -> dict:
    return JOBS[job_id]


# Only these built-in fixture tools opt in to retaining their JSON returns.
_search = sdk.tool(search, capture_output=True)
_details = sdk.tool(details, capture_output=True)


class State(TypedDict, total=False):
    query: dict
    version: str
    matches: list[str]
    output: dict


def find(state: State) -> dict:
    with sdk.span("Find vacancies"):
        args = state["query"].copy()
        if state["version"] == "v1":
            args.pop("city", None)
        return {"matches": _search(**args)}


def inspect_first(state: State) -> dict:
    with sdk.span("Inspect first match"):
        return {"output": _details(job_id=state["matches"][0])}


graph = StateGraph(State)
graph.add_edge(START, "find")
graph.add_node("find", find)
graph.add_node("details", inspect_first)
graph.add_conditional_edges(
    "find", lambda state: "details" if state["matches"] else END
)
graph.add_edge("details", END)
agent = graph.compile()


def predict(case: Case, version: str) -> Prediction:
    start = perf_counter()
    with sdk._recording("Vacancy search") as trace:
        state = agent.invoke({"query": case.input, "version": version})
    return trace.prediction(
        id=case.id,
        output=state.get("output"),
        latency_ms=(perf_counter() - start) * 1000,
    )
