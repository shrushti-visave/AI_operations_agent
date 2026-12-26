# Autonomous AI Operations Agent

A production-minded learning project for a **bounded marketing operations agent**. It uses synthetic campaign data and fictional policies to demonstrate stateful workflows, deterministic analytics, policy checks, human approval, mock execution, verification, and audit records.

> **Safety boundary:** this project does not connect to advertising platforms or real company systems. The API cannot execute campaign changes. The mock execution service writes only to a local SQLite database and requires a valid human approval record.

## What it demonstrates

- Typed, validated requests and domain models with Pydantic.
- Deterministic campaign analytics in DuckDB, including snapshot evidence and freshness checks.
- Version-aware policy resolution from checked-in fictional policy documents.
- A checkpointed LangGraph workflow with explicit validation, analysis, policy, and proposal states.
- Evidence-backed proposal drafting and deterministic policy validation.
- Human approval bound to an exact proposal and mock execution guarded by approval, idempotency, state checks, read-back verification, and audit events.
- A FastAPI surface with server-resolved demo identities and role checks.
- A 50-scenario benchmark with repeated runs, adversarial inputs, and database-state checks.
- Optional PostgreSQL checkpoints and OpenTelemetry/Grafana services through Docker Compose.

There is no LLM tool router in this version. Tool-call accuracy is therefore reported as not measured, and prompt-injection resistance currently comes from typed inputs, strict schemas, and the absence of model-controlled tool execution.

## Architecture

```mermaid
flowchart LR
    U[Business user] --> API[FastAPI authentication and schemas]
    API --> G[LangGraph stateful read-only workflow]
    G --> A[DuckDB synthetic campaign analytics]
    G --> P[Structured fictional policy catalog]
    G --> C[SQLite checkpoints]
    C -. optional deployment .-> PG[PostgreSQL checkpoints]
    API --> D[Proposal draft and deterministic validation]
    D --> H[Human approval service]
    H --> X[Mock execution service]
    X --> S[(SQLite mock campaign state and audit)]
    API -. optional OTLP .-> O[Grafana OTel LGTM]
```

The API currently exposes analysis, proposal drafting, and read-only workflow routes. Approval and mock execution are implemented as local services and demo scripts, but are not wired into API endpoints. PostgreSQL stores workflow checkpoints only; approval and execution demo ledgers remain SQLite-based.

## Requirements

- Python 3.11 or newer.
- Docker Desktop is optional. Without it, the application uses local SQLite checkpoints and the tests/benchmark run without PostgreSQL or Grafana.

## Install on Windows PowerShell

From the repository directory:

```powershell
Set-Location D:\AI_operations_agent
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
```

If PowerShell blocks virtual environment activation, use the environment’s Python directly:

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

## Run checks

On this Windows setup, pytest’s default temporary directory may be inaccessible. Set a project-local base directory with `--basetemp`:

```powershell
python -m pytest --basetemp .tmp\pytest -q -p no:cacheprovider
python scripts/run_benchmark.py
```

The benchmark writes its measured result to [`reports/benchmark-results.json`](reports/benchmark-results.json). It runs 50 scenarios three times and verifies mock execution state, audit records, idempotent replay, and recovery after an injected failure. The recorded latency is in-process synthetic test latency, not production network latency. Because this build has no LLM, model tokens and cost are zero and tool-call accuracy is not applicable.

Latest local automated verification: **67 tests passed**; the benchmark passed **50 scenarios over 150 runs**. These results are recorded in the benchmark report above.

## Run the API without Docker

In PowerShell, configure a synthetic bearer-token principal and start Uvicorn:

```powershell
$env:AUTONOMOUS_OPS_API_TOKENS = '{"local-analyst-token-0123456789":{"actor_id":"analyst-03","role":"analyst"}}'
python -m uvicorn autonomous_ops.asgi:app --host 127.0.0.1 --port 8000
```

In a second PowerShell window, check health and run a read-only workflow:

```powershell
$headers = @{ Authorization = "Bearer local-analyst-token-0123456789" }
$body = @{
  workflow_id = "WF-LOCAL-001"
  campaign_id = "NS-US-SEARCH-01"
  window_start = "2026-12-16"
  window_end = "2026-12-22"
} | ConvertTo-Json

Invoke-RestMethod http://127.0.0.1:8000/healthz
Invoke-RestMethod -Method Post `
  -Uri http://127.0.0.1:8000/v1/workflows/read-only `
  -Headers $headers `
  -ContentType "application/json" `
  -Body $body
```

Available routes:

| Method and path | Access | Purpose |
|---|---|---|
| `GET /healthz` | Public | Liveness response for the synthetic service |
| `POST /v1/analysis` | Authenticated non-system principal | Deterministic campaign metrics |
| `POST /v1/proposals/draft` | Analyst, marketing manager, or finance approver | Draft and validate a proposed daily budget |
| `POST /v1/workflows/read-only` | Authenticated non-system principal | Run or resume the checkpointed read-only workflow |

Interactive API documentation is available at `http://127.0.0.1:8000/docs` while the server is running.

The local workflow checkpoint database is `.state/api-workflow-checkpoints.sqlite`. API checkpoint threads are isolated by authenticated actor. `.state` and `.tmp` are ignored by Git.

## Optional Docker, PostgreSQL, and Grafana stack

Docker is not required for local development. Use these steps on Windows when Docker Desktop is installed, running, and has enough free disk space for the Python, PostgreSQL, and Grafana OTel LGTM images.

### 1. Prepare environment settings

From PowerShell:

```powershell
Set-Location D:\AI_operations_agent
docker --version
docker compose version
Copy-Item .env.example .env
notepad .env
```

In `.env`, replace both sample passwords and the sample bearer tokens. Keep the PostgreSQL password URL-safe (letters, numbers, hyphens, underscores), or percent-encode reserved URL characters because Compose uses it to construct `DATABASE_URL`. Keep `.env` local; it is ignored by Git and excluded from the Docker build context.

### 2. Validate and start the stack

```powershell
docker compose config
docker compose up --build -d
docker compose ps
```

The first start downloads images and builds the API image. Check startup logs and wait for PostgreSQL and API health:

```powershell
docker compose logs --tail 100 postgres api observability
docker compose ps
```

### 3. Check the API and run a workflow

```powershell
Invoke-RestMethod http://127.0.0.1:8000/healthz

$headers = @{ Authorization = "Bearer local-analyst-token-0123456789" }
$body = @{
  workflow_id = "WF-DOCKER-001"
  campaign_id = "NS-US-SEARCH-01"
  window_start = "2026-12-16"
  window_end = "2026-12-22"
} | ConvertTo-Json

Invoke-RestMethod -Method Post `
  -Uri http://127.0.0.1:8000/v1/workflows/read-only `
  -Headers $headers `
  -ContentType "application/json" `
  -Body $body
```

Replace the example bearer token with the analyst token configured in `.env` if you changed it. The read-only workflow is checkpointed in PostgreSQL in this Compose configuration.

### 4. Inspect PostgreSQL and Grafana

With the sample `POSTGRES_USER` and `POSTGRES_DB` values unchanged, check that PostgreSQL is accepting connections and inspect API logs. Substitute your values from `.env` if you changed them:

```powershell
docker compose exec postgres pg_isready -U autonomous_ops -d autonomous_ops
docker compose logs --tail 100 api
```

Open `http://127.0.0.1:3000` and sign in as `admin` using `GRAFANA_ADMIN_PASSWORD` from `.env`. The provisioned dashboard is in the **Autonomous Operations** folder. Request traces and metrics may take a short time to appear.

### 5. Stop the stack

Stop containers and preserve PostgreSQL and Grafana data:

```powershell
docker compose down
```

To remove the containers **and delete their persisted database and telemetry volumes**:

```powershell
docker compose down -v
```

The API and Grafana bind only to localhost. PostgreSQL is not published to a host port. PostgreSQL stores workflow checkpoints only; approval and mock-execution demo ledgers remain SQLite-based.

## Project guide

- [`docs/state-machine.md`](docs/state-machine.md) — workflow states and transitions.
- [`docs/security-threat-model.md`](docs/security-threat-model.md) — trust boundaries, controls, and residual risks.
- [`docs/milestone-8-api.md`](docs/milestone-8-api.md) — API behavior and authentication boundary.
- [`docs/milestone-9-evaluation.md`](docs/milestone-9-evaluation.md) — benchmark design and measured results.
- [`docs/milestone-10-deployment-observability.md`](docs/milestone-10-deployment-observability.md) — optional deployment and observability setup.
- [`docs/domain-and-safety.md`](docs/domain-and-safety.md) and [`docs/milestone-2-analytics.md`](docs/milestone-2-analytics.md) through [`docs/milestone-7-mock-execution.md`](docs/milestone-7-mock-execution.md) — domain, analytics, policies, workflow, proposals, approval, and mock execution details.

## Demo and production limitations

- All campaign records and policies are fictional and repository-owned.
- The token-to-principal environment map is a local demonstration adapter, not OAuth/JWT verification or a production secret manager.
- No campaign platform, payment system, CRM, or other company service is connected.
- The API does not expose approval or execution endpoints; local mock execution remains approval-gated.
- PostgreSQL is used for LangGraph checkpoints in the optional Compose stack. Approval and execution audit/state stores are currently SQLite demo services.
- Docker Compose and the Grafana OTel LGTM image are for local development/demo use, not production deployment.

Before using a real identity provider or external execution system, design durable authorization, transactional approval/execution storage, production secret management, TLS, rate limiting, and operational recovery controls.
