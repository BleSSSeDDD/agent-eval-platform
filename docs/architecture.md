# Module boundaries

Agent Eval runs on a local workstation. The same core serves the CLI and FastAPI. The static site has no API credentials or write access to the run store.

```mermaid
flowchart LR
  subgraph Local
    D[Cases + predictions] --> C[1. Data contracts]
    C --> V[2. Evaluation core]
    G[LangGraph demo] --> V
    V -. opt in .-> J[Ollama judge]
    V --> R[3. Reports + gates]
    R --> S[(4. SQLite / PostgreSQL)]
    R -. opt in .-> L[Langfuse]
    R --> CI[CLI + CI reports]
    S <--> API[5. FastAPI]
    API <--> UI[Runs + Datasets]
    T[CSV + event logs] --> A[6. Session adapter]
    Q[Decision pairs] --> A
    A --> F[Local JSONL]
  end
  subgraph Browser
    F --> E[7. State evaluator]
    E --> P[Paired comparisons]
    P --> U[Cluster bootstrap worker]
    U --> I[8. Session explorer]
    P --> I
    I <--> DB[(Local library)]
    I --> X[JSONL + CSV]
  end
  B[Bundled fixtures] --> H[Static build]
  H --> W[Read-only run viewer]
```

| Order | Module | Contract to verify before integration |
| --- | --- | --- |
| 1 | [Schemas](../agent_eval/models.py) | Unique case IDs, typed metrics and one prediction per case. No silent defaults for missing answers. |
| 2 | [Checks](../agent_eval/core.py) | Compare output, tool names, argument values and duplicates. A judge cannot override an exact mismatch. |
| 3 | Reports | A runtime error, regression or missed threshold fails the gate. Baselines need identical cases and judge settings. |
| 4 | [Storage](../agent_eval/store.py) | Runs contain snapshots of inputs and outputs. Human labels are separate and survive restarts. |
| 5 | [HTTP](../agent_eval/api.py) and [UI](../web/app.mjs) | Import, run, compare, label and export against the same report. Serve locally on loopback. |
| 6 | [Adapter](../agent_eval/sessions.py) | Validate session identities and align decisions by event position. Preserve both scoring revisions. |
| 7 | [Session analysis](../web/episodes.mjs) | Keep proposals, policy decisions and service effects distinct. Exclude unknown outcomes and ambiguous pairs. |
| 8 | [Explorer](../web/research.html) | Inspect side by side, recompute checks and export the selected experiment without sending recorded data over the network. |

The local UI is for a trusted single user. It has no user authentication or tenant isolation. Keep it off public interfaces. GitHub Pages serves a separate [build](../scripts/build_demo.py) using synthetic data. Imported session logs stay in memory unless explicitly saved locally. The static build never accesses a local database.
