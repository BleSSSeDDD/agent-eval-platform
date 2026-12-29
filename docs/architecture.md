# Agent Eval modules

```mermaid
flowchart LR
  UI[Studio + Runs] --> A[FastAPI]
  A --> W[9. Workspace]
  W --> X[4. Experiment revisions]
  X --> Q[2. Job queue]
  Q --> R[1. Agent runners]
  R --> E[3. Evaluators]
  SDK[Python SDK + CLI] --> R
  P[Recorded predictions] --> E
  X -. re-score .-> E
  E --> D[(Project store)]
  D --> M[5. Analytics]
  D --> T[6. Trace explorer]
  D <--> H[7. Human review]
  D --> G[8. Quality gates]
  CI[GitHub Actions] --> G
  E -. optional .-> O[Ollama]
  E -. optional .-> L[Langfuse]
```

| Module | Responsibility |
| --- | --- |
| [Runners](../agent_eval/runner.py) | [Python SDK](../agent_eval/sdk.py) runs trusted code locally. HTTP agents receive only case ID and input. |
| [Jobs](../agent_eval/jobs.py) | One process owns the queue. Checkpoints separate prediction from scoring so a failed evaluator can retry without repeating a successful call. |
| [Evaluators](../agent_eval/evaluators.py) | A versioned metric can replace the output check. Expected tool calls still have to match. |
| [Experiments](../agent_eval/experiments.py) | Pin cases and scoring configuration. Link repetitions, retries and re-scores to their source. |
| [Analytics](../agent_eval/analytics.py) | Compare matching datasets and scoring revisions. Exclude reused predictions from repeat statistics. |
| [Traces](../agent_eval/traces.py) | Inspect timing, nested steps and tool argument differences for one case. |
| [Review](../agent_eval/review.py) | Keep personal votes separate from shared labels and judge calibration. |
| [Gates](../agent_eval/quality.py) | Use the same threshold checks in Studio and CI. Missing evidence fails an enabled check. |
| [Workspace](../agent_eval/workspace.py) | Resolve project and role before an API action. Projects use separate SQLite files or PostgreSQL schemas. |

[Session analysis](sessions.md) runs separately in the browser. The [static build](../scripts/build_demo.py) generates reports, comparisons and trace details in a disposable store from bundled fixtures. It has no connection to the running server.
