# Agent Eval

Compare agent runs, inspect tool calls and label failures. The FastAPI dashboard stores runs in SQLite or PostgreSQL.

[Interactive demo](https://blessseddd.github.io/agent-eval-platform/) · [Session explorer](https://blessseddd.github.io/agent-eval-platform/research.html) · [Import recorded sessions](docs/sessions.md) · [Architecture](docs/architecture.md)

```sh
docker compose up --build
```

Open [the dashboard](http://127.0.0.1:8000) or [API docs](http://127.0.0.1:8000/docs). Run **Vacancy search** with `v1`, then use it as the baseline for `v2`. The first policy drops the city filter.

## CLI

Use Python 3.12+ in a virtual environment. Add `--save` to keep a run in the dashboard history.

```sh
pip install -r requirements-dev.txt
python -m agent_eval run --version v1 --min-pass 0 --report baseline.json
python -m agent_eval run --version v2 --baseline baseline.json --report run.json
python -m pytest -q
python -m uvicorn agent_eval.api:app
```

The gate fails on a runtime error, a new failing case or a pass rate below `--min-pass` (default 1). Pull requests publish a Markdown summary and JSON reports.

## Bring your own predictions

Match [cases](data/internhub.json) to [predictions](data/internhub.predictions.json) by unique ID. These synthetic [InternHub](https://github.com/BleSSSeDDD/ai-internship-aggregator) fixtures check extraction without calling a model. The demo also includes [two recorded prompts](https://blessseddd.github.io/agent-eval-platform/#runs/internhub-concise) run on the same five inputs with local Qwen.

```sh
python -m agent_eval run --dataset data/internhub.json --predictions data/internhub.predictions.json
```

- `exact` compares JSON values. [Tool checks](data/demo.json) compare names, arguments and order. Set `ordered: false` to ignore order while checking duplicates.
- `vacancies` compares company, position, stack, salary, deadline and location. Case, surrounding whitespace and stack or vacancy order are ignored.
- `judge` requires `--judge` and a local Ollama model. On deterministic cases the verdict is advisory. Label answers in the dashboard to measure judge precision, recall and F1 against human acceptance.

## Optional services

Docker includes the integrations. For a Python environment, install `requirements-integrations.txt` for PostgreSQL and Langfuse.

| Service | Environment |
| --- | --- |
| Ollama | `OLLAMA_MODEL` and optionally `OLLAMA_BASE_URL` |
| PostgreSQL | `DATABASE_URL` locally or `EVAL_DATABASE_URL` in Compose |
| Langfuse | `LANGFUSE_BASE_URL`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` |

Keep this single-user app on localhost. Enabling Langfuse sends case inputs, predictions and scores to the configured instance.
