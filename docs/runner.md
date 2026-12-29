# Run your own agent

From the clone, use Python 3.12+ and `python -m pip install -e .`. The SDK and CLI also work with `python -m pip install .`. Run the dashboard from the clone to serve its web files.

## Python

```python
from agent_eval import sdk

@sdk.tool
def lookup(city):
    return {"Kazan": "Beacon"}.get(city)

cases = [{
    "id": "city", "input": "Kazan", "expected": "Beacon",
    "calls": [{"name": "lookup", "arguments": {"city": "Kazan"}}],
}]
before = sdk.run(lambda city: None, cases, version="v1")
after = sdk.run(lookup, cases, version="v2", baseline=before, save=True)
print(after.gate_passed, after.improvements)
```

The agent receives a copy of each input and returns any JSON value. Pass a function, coroutine function or compiled LangGraph graph. For a graph with extra state, wrap it in a function returning just the answer. In a notebook or event loop use `await sdk.arun(...)`.

`@sdk.tool` records JSON arguments in invocation order and measures each duration. For external callbacks use `sdk.record_call("lookup", {"city": city}, latency_ms=12)`. Add measured usage per model request with `sdk.record_usage(input_tokens=42, output_tokens=8, cost_usd=0)`. Keep credentials out of inputs, tool arguments and return values. Reports contain all three. Use the same `EVAL_SQLITE` path or database as the dashboard for saved runs.

Use `with sdk.span("Plan", kind="llm", model="local") as step:` to group nested operations. Call `step.set_output(value)` to retain a result or use `@sdk.tool(capture_output=True)` for a tool. Capture only data safe to store and export.

## CLI

```sh
python -m agent_eval run --runner demo-v1 --min-pass 0 --report before.json
python -m agent_eval run --agent examples.vacancy_agent:answer --version local --baseline before.json --save
```

The [example](../examples/vacancy_agent.py) uses the default demo cases. Add `--dataset cases.json` for your own JSON array. Only import trusted Python code with `--agent`. An agent exception fails that case and the gate. The remaining cases still run.

## HTTP

Set `EVAL_RUNNERS_FILE` in the server or CLI environment to a local UTF-8 JSON file. Only server administrators should be able to edit it. The web client selects a registered name, including the built-in `demo-v1` and `demo-v2`.

```json
{
  "search": {
    "version": "search-3",
    "url": "http://127.0.0.1:9001/predict",
    "timeout_s": 30,
    "token_env": "SEARCH_AGENT_TOKEN"
  }
}
```

Set `SEARCH_AGENT_TOKEN` to a bearer token in the process environment or omit `token_env` for an unauthenticated service. Use HTTPS beyond localhost. The endpoint must be trusted to handle every submitted input. URLs cannot contain credentials, query strings or fragments. Redirects are disabled.

Run `python -m agent_eval run --runner search --dataset cases.json`. Each case sends one JSON POST containing only `{"id":"city","input":"Kazan"}`. Return an uncompressed JSON object of at most 2 MiB within the configured timeout (default 30 seconds, maximum 300).

```json
{"output":"Beacon","calls":[{"name":"lookup","arguments":{"city":"Kazan"}}],"call_latencies_ms":[12]}
```

Only `output` is required on success, including explicit `null`. Optional fields include matching `id`, `input_tokens`, `output_tokens` and `cost_usd`. The runner measures end-to-end latency. Return an HTTP error or `{"error":"failed"}` on failure.
