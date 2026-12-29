# Agent Eval

Run the same cases against two agents, find regressions and inspect the tool call that changed. Agent Eval runs locally with FastAPI, SQLite or PostgreSQL. The bundled examples work offline.

[Try the demo](https://blessseddd.github.io/agent-eval-platform/) · [Inspect a failed tool call](https://blessseddd.github.io/agent-eval-platform/studio.html#traces?run=search-v1&case=by-city) · [Compare two recorded prompts](https://blessseddd.github.io/agent-eval-platform/studio.html#analytics?baseline_id=internhub-current) · [Architecture](docs/architecture.md)

```sh
docker compose up --build
```

Open [Runs](http://127.0.0.1:8000) and click **Run v1 and v2**. In the first run, open `by-city` → **Trace**. The search tool received the skill but lost the city filter.

## Evaluate your agent

- Connect a [Python function, LangGraph graph or HTTP endpoint](docs/runner.md). You can also import [cases](data/internhub.json) and [predictions](data/internhub.predictions.json) matched by ID.
- Use [Studio](docs/studio.md) to compare pass rate, cost and p95 latency, [validate a judge against independent reviews](docs/validation.md) and set release thresholds.
- Explore [recorded sessions](https://blessseddd.github.io/agent-eval-platform/research.html) in the browser or [import your own](docs/sessions.md). Session files stay in the browser.

## CLI

Use Python 3.12+ in a virtual environment. Add `--save` to keep a report in the local dashboard.

```sh
pip install -r requirements-dev.txt
python -m agent_eval run --version v1 --min-pass 0 --report baseline.json
python -m agent_eval run --version v2 --baseline baseline.json --report run.json
python -m pytest -q
python -m uvicorn agent_eval.api:app
```

The default gate fails on a runtime error, a new failure or a pass rate below `--min-pass` (default 1). Pull requests also compare recorded Qwen outputs with the base commit and publish a Markdown summary and JSON reports.

Keep the API on localhost. [Project roles and optional services](docs/studio.md#projects-and-access) require explicit setup. The public demo reads bundled fixtures only.
