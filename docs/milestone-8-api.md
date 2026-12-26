# Milestone 8: Authenticated local API

## Objective

Expose deterministic campaign analysis and policy-gated proposal drafting through a typed FastAPI boundary. Establish an authentication/authorization interface without accepting actor roles from request bodies and without exposing approval or execution routes at this stage.

## Components

- **FastAPI:** HTTP routing, Pydantic request/response schemas, status mapping, and generated OpenAPI documentation.
- **HTTP Bearer dependency:** extracts the bearer credential and authenticates it before endpoint logic. The route then applies role authorization from the resolved principal.
- **`TokenPrincipalRegistry`:** local demonstration adapter that resolves configured tokens to server-side `actor_id` and `Role`. SHA-256 digests are compared with `hmac.compare_digest`, so comparisons have fixed length; tokens are never returned in responses.
- **Synthetic services:** DuckDB analytics and the structured policy catalog remain the only data sources. No remote integrations or LLM are called.

## API surface

| Method/path | Access | Behavior |
|---|---|---|
| `GET /healthz` | Public | Returns synthetic service health only |
| `POST /v1/analysis` | Authenticated non-system roles | Deterministic metrics; missing campaign returns 404, no data 422, future timestamp 409 |
| `POST /v1/proposals/draft` | Analyst, marketing manager, finance approver | Returns evidence-backed draft only on policy pass; rejects viewer role with 403 |
| `POST /v1/workflows/read-only` | Authenticated non-system roles | Runs the checkpointed read-only LangGraph workflow; rebinding a workflow ID returns 409 |

The request schema uses `extra="forbid"`; a caller cannot add `role` or approval claims. Approval and execution stay outside the HTTP surface until persistence and identity-provider integration are designed.

## Local run

Install and test:

```powershell
python -m pip install -e ".[dev]"
python -m pytest -q -p no:cacheprovider
```

Set a clearly synthetic local token map and start Uvicorn:

```powershell
$env:AUTONOMOUS_OPS_API_TOKENS = '{"local-analyst-token-0123456789":{"actor_id":"analyst-03","role":"analyst"},"local-viewer-token-0123456789":{"actor_id":"viewer-09","role":"viewer"}}'
python -m uvicorn autonomous_ops.asgi:app --host 127.0.0.1 --port 8000
```

Example requests:

```powershell
curl.exe http://127.0.0.1:8000/healthz
curl.exe -X POST http://127.0.0.1:8000/v1/analysis -H "Authorization: Bearer local-viewer-token-0123456789" -H "Content-Type: application/json" -d "{\"campaign_id\":\"NS-US-SEARCH-01\",\"window_start\":\"2026-12-16\",\"window_end\":\"2026-12-22\"}"
```

OpenAPI docs are available at `http://127.0.0.1:8000/docs` while the local server is running.

## Tests and acceptance

Tests cover health, missing/invalid token, authenticated reads, role-based proposal access, forged role fields, invalid date ranges, and missing campaign status mapping. `TestClient` exercises the ASGI app directly without a network listener.

## Security limitations

The token-to-principal JSON environment variable is a local mock auth adapter, not OAuth/JWT verification or a production secret-management mechanism. A deployment must replace it with verified identity-provider claims, use TLS at the ingress, and store durable workflow/proposal/approval state in PostgreSQL. The API currently does not expose an approve or execute route.

Suggested commit message: `feat: add authenticated FastAPI operations endpoints`
