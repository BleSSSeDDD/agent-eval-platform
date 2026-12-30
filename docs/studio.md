# Studio

[Open Studio](http://127.0.0.1:8000/studio.html) after starting the server. Use one Uvicorn worker. The queue and login sessions belong to that process.

## Run and inspect

1. **Experiments** → select Vacancy search and `demo-v1`. Save a revision, then launch it. Create a second revision with `demo-v2`. Each batch supports 1–10 repetitions.
2. **Runs & jobs** shows checkpoints. Cancel stops new work and waits for active calls. Resume continues unfinished cases. Retry errors reuses successful results.
3. **Analytics** → pick a baseline. Click a metric and a point to see regressions. Missing usage stays blank. Retries and re-scores reuse predictions and are excluded from stability estimates.
4. **Traces** → inspect the `by-city` case in v1. The highlighted tool argument differs from the reference.

Experiments pin the cases, runner configuration and evaluator version. Model and prompt fields describe the deployed agent. They do not change its inference settings. Update the runner version when changing its implementation. Re-score runs synchronously on saved predictions without calling the agent again.

## Score and review

Dataset checks cover exact JSON, vacancy fields and optional tool calls. Set `ordered: false` to ignore call order while checking duplicates. The default Ollama judge is advisory on deterministic cases and required for `match: "judge"`.

**Evaluators** can replace the output check with a text rule, a Python metric or an Ollama rubric. Tool expectations still apply. Register trusted Python metrics on server startup with `agent_eval.evaluators.register_metric(name, version, function)`. The function receives a case and a prediction and returns a score from 0 to 1.

Choose a case threshold above 0%. Token F1 v2 preserves numeric signs and compares structured values exactly. Word overlap ignores order and meaning. Saved v1 metrics keep their original scoring.

**Review queue** hides other votes by default. Rate answers before opening reports. Uncheck **Hide other reviews** to compare votes. An editor can publish a majority with at least two matching votes. Ties stay unresolved. Cohen’s κ uses only cases rated by both people.

**Human agreement** compares shared labels with evaluator decisions. TPR measures acceptance of correct answers, TNR measures rejection of wrong ones. Missing decisions are excluded. Use a held-out, independently labelled sample of both classes to validate a judge.

## Quality gates

Export **Policy JSON** from Studio. Rates in the file are fractions. Enabled limits fail when evidence is missing. Exit codes are 0 for pass, 1 for a failed gate and 2 for invalid input.

```sh
python -m agent_eval.quality --candidate run.json --baseline baseline.json --policy policy.json --json decision.json
```

The [PR policy](../.github/quality.json) applies only to the recorded Qwen sample. Its reference passes 1 of 5 cases. The separate extraction contract requires all five.

## Projects and access

Use **Workspace** to switch projects. By default anyone with local access can administer every project. Reviewer aliases are editable by all local users. Keep the service on loopback. Browser session imports, CLI access and files on disk sit outside API roles.

For named accounts, create a private `.local/users.json` outside `web/`. Replace both placeholders with different tokens generated using `python -c "import secrets; print(secrets.token_urlsafe(32))"`.

```json
{"owner":"alice","users":{"alice":"<owner-token>","bob":"<reviewer-token>"}}
```

Start with `docker compose -f compose.yml -f compose.team.yml up --build` or set `EVAL_USERS_FILE` before starting Uvicorn. Sign in as the owner and grant project roles in **Workspace**. Viewers can read and export data. Reviewers can only open their own assignments and vote. Editors can run evaluations and publish labels. Admins can manage membership. The owner creates projects. Sessions expire after 12 hours or a restart.

API clients use the session cookie from `POST /api/workspace/login` and the `X-Eval-Project` header for non-default projects. Back up the entire SQLite state directory or all PostgreSQL project schemas.

## Optional integrations

Docker includes the integrations. For Python, install `requirements-integrations.txt` for PostgreSQL and Langfuse.

| Service | Settings |
| --- | --- |
| [HTTP agents](runner.md#http) | `EVAL_RUNNERS_FILE` points to the server registry |
| Ollama | `OLLAMA_MODEL`, optional `OLLAMA_BASE_URL` and comma-separated `OLLAMA_MODELS` |
| PostgreSQL | `DATABASE_URL` locally or `EVAL_DATABASE_URL` in Compose |
| Langfuse | `LANGFUSE_BASE_URL`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` |

Configured services are shared across projects. Enabling Langfuse sends inputs, predictions and scores to the selected instance.
