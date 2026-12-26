# Milestone 10: Local deployment and observability

## Objective

Package the authenticated API with a PostgreSQL LangGraph checkpointer and local OpenTelemetry-backed Grafana observability. The compose stack is for a synthetic demo, not a production deployment.

## Components

- **Dockerfile:** minimal Python image, installs the package, runs as a non-root application user.
- **PostgreSQL 18:** stores LangGraph workflow checkpoints via `PostgresSaver`; API lifespan calls `setup()` before serving stateful requests.
- **Grafana OTel LGTM:** local Grafana, Prometheus, Tempo, Loki, Pyroscope, and Collector stack for demo traces/metrics. It is explicitly intended for development, testing, and demos.
- **OpenTelemetry SDK:** FastAPI instrumentation exports request spans and metrics over OTLP gRPC when `OTEL_EXPORTER_OTLP_ENDPOINT` is set. Telemetry is disabled in tests unless configured.
- **Grafana dashboard:** provisioned request rate, p95 request duration, 5xx rate, and trace review guidance.

## Run locally on Windows PowerShell

Docker was not installed in this environment, so the following container commands could not be executed here.

```powershell
Copy-Item .env.example .env
# Edit .env and replace local-only passwords and sample bearer tokens. Keep the
# Postgres password URL-safe (letters, digits, hyphen, underscore) for Compose's
# DATABASE_URL interpolation, or percent-encode reserved URL characters.
docker compose config
docker compose up --build -d
docker compose ps
Invoke-RestMethod http://127.0.0.1:8000/healthz
```

Example authenticated workflow request:

```powershell
$headers = @{ Authorization = "Bearer local-analyst-token-0123456789" }
$body = '{"workflow_id":"WF-DOCKER-001","campaign_id":"NS-US-SEARCH-01","window_start":"2026-12-16","window_end":"2026-12-22"}'
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/v1/workflows/read-only -Headers $headers -ContentType "application/json" -Body $body
```

Open the provisioned Grafana dashboard at `http://127.0.0.1:3000` using the admin password from `.env`. Use **Explore → Tempo** to inspect request traces. To stop without deleting persistent data:

```powershell
docker compose down
```

`docker compose down -v` removes the local Postgres and telemetry volumes.

## PostgreSQL boundary

When `DATABASE_URL` is configured, API startup uses `PostgresSaver.from_conn_string(...)`, calls `setup()`, and builds the LangGraph workflow with that saver. Without `DATABASE_URL`, local app/test use falls back to the ignored `.state/api-workflow-checkpoints.sqlite`. Approval and mock-execution demo ledgers are currently SQLite-based and are not wired to the API; production approval/execution persistence needs a PostgreSQL transaction design and real authentication adapter.

## Observability boundary

OpenTelemetry is useful now for request timing and failures. Langfuse/LangSmith are deferred because there is no LLM call, prompt, or model-token trace to capture. Qdrant remains unjustified for four structured policy documents; exact metadata filtering is simpler and auditable. MCP is also not used because the current tool boundary is in-process and there are no external tools to expose.

## Verify without Docker

```powershell
python -m pytest -q -p no:cacheprovider
python scripts/run_benchmark.py
python -c "import yaml; yaml.safe_load(open('docker-compose.yml', encoding='utf-8')); print('compose YAML parses')"
python -c "import json; json.load(open('observability/grafana/dashboards/autonomous-ops-overview.json', encoding='utf-8')); print('dashboard JSON parses')"
```

Suggested commit message: `build: add postgres and otel local deployment stack`
