"""Try python -m agent_eval run --agent examples.vacancy_agent:answer"""

from agent_eval import demo, sdk

search = sdk.tool(demo.search)
details = sdk.tool(demo.details)


def answer(query: dict):
    matches = search(**query)
    return details(matches[0]) if matches else None
