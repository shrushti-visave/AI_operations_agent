# Milestone 4: Explicit stateful read-only workflow

## Objective and concepts

Connect the typed request, synthetic campaign analytics, and policy catalog through LangGraph. Learn graph state, nodes, conditional routes, stable thread IDs, checkpoint persistence, and recovery of a saved state. This workflow deliberately has no LLM and no write-capable campaign tools.

## Design choices

- **LangGraph `StateGraph`:** explicit node order and conditional terminal routes make missing-data and policy-block paths inspectable.
- **SQLite checkpoint for local work:** the checkpoint is durable across saver/process restarts and requires no database service. The graph is built against a generic LangGraph checkpointer; PostgreSQL is the production deployment backend. Official docs describe SQLite for local workflows and PostgreSQL for production.
- **Stable workflow ID:** used as `thread_id`, so a run has a durable checkpoint history and a queryable final state.
- **Strict checkpoint serializer:** only safe/builtin msgpack types are allowed. State contains plain dictionaries, lists, numbers, and strings, not arbitrary model instances.
- **Deterministic nodes:** validate request, fetch campaign metadata, run DuckDB analytics, resolve policy, and set terminal status. No prompt or tool output can route to a mutation node because none exists in this graph.
- **Bounded steps:** recursion limit is 10. The graph is linear with early terminal branches, so expected runs use at most five application nodes.

## Graph

See [state-machine.md](state-machine.md) for terminal statuses and transitions.

```mermaid
flowchart LR
    V[Validate request] -->|valid| C[Read campaign metadata]
    V -->|invalid| I[Invalid request]
    C -->|missing| B1[Campaign blocked]
    C -->|found| A[Deterministic analysis]
    A -->|no data/error| B2[Data blocked]
    A -->|report| P[Resolve policy by market/currency/time]
    P -->|no match/conflict| B3[Policy blocked]
    P -->|stale report| B4[Stale data blocked]
    P -->|fresh and resolved| F[Completed read-only]
```

## Exact files

```text
.gitignore                         # ignores local checkpoints
docs/state-machine.md
docs/milestone-4-workflow.md
scripts/run_read_only_workflow.py
src/autonomous_ops/workflow.py
tests/test_workflow.py
src/autonomous_ops/analytics.py  # adds campaign metadata read method
pyproject.toml                    # adds LangGraph and SQLite checkpoint packages
```

## Install and run

```powershell
python -m pip install -e ".[dev]"
python scripts/run_read_only_workflow.py
python -m pytest -q -p no:cacheprovider
```

Expected demo status depends on the trusted current clock: while the fixture is within 48 hours, it is `completed_read_only`; after the fixture becomes older than 48 hours, it is `blocked_stale_data`. On 2026-12-26 the checked-in snapshot is stale, so the safe expected status is `blocked_stale_data`. The resolved policy is `NORTHSTAR-MKT-BUDGET@1.1`, campaign spend is `700.00 USD`, and the workflow records five events. The SQLite checkpoint file is written to `.state/workflow-checkpoints.sqlite` and ignored by Git.

## Test coverage

- Full successful flow, metrics, policy version/source, and node event order.
- Invalid request, missing campaign, missing performance data, unavailable analytics, no policy, policy conflict, and stale-data terminal routes.
- Durable checkpoint state after closing and reopening the SQLite saver.
- Recovery after an injected transient policy-node failure, without duplicate workflow events; repeated completed requests are idempotent and workflow IDs cannot be rebound.
- Existing model, policy, and analytics tests remain part of the suite.

## Debugging

- `request_schema_invalid`: validate workflow ID and campaign/date fields.
- `campaign_not_found`: check synthetic campaign metadata.
- `no_performance_data`: inspect selected date range and CSV rows.
- `blocked_policy`: check market/currency policy coverage and overlapping policy versions.
- `blocked_stale_data`: check source `data_as_of` and policy age limit.
- Checkpoint DB locked: close all saver contexts before opening the file again. Do not share one synchronous SQLite saver across concurrent workers.
- To inspect a persisted state, use `graph.get_state({"configurable": {"thread_id": "WF-DEMO-002"}})` while the saver is open.

## Backend boundary

SQLite proves durable local checkpoint behavior but is not the production database. The public graph builder takes any compatible LangGraph checkpointer. PostgreSQL integration, Docker service configuration, and deployment tests remain future milestone work.
