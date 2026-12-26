# Security and threat model

## Scope

This simulator uses fictional Northstar campaigns and repository-owned synthetic policies. It has no advertising platform, payment, CRM, or company-system connector. Mock execution changes only its local SQLite state.

## Assets and trust boundaries

| Asset | Protected property | Boundary |
|---|---|---|
| API bearer credentials | Confidentiality and caller authentication | HTTP ingress to token registry |
| Actor role | Integrity | Auth adapter/server-side principal registry; never request JSON |
| Campaign analytics and evidence | Integrity, freshness, lineage | DuckDB synthetic snapshot |
| Policy corpus | Integrity and version binding | Checked-in structured JSON catalog |
| Proposal and approval | Exact content binding, authorization, expiry | Pydantic models, deterministic gate, approval ledger |
| Mock campaign budget | Correct before/after state | SQLite mock execution transaction |
| Workflow checkpoint | State integrity and recovery | LangGraph saver (SQLite local, PostgreSQL compose) |
| Audit events | Append-only application behavior | SQLite triggers in local ledgers |
| Telemetry | Operational usefulness without secrets | OTel exporter to local LGTM stack |

## Threats and controls

- **Prompt injection or hostile free text:** current API accepts typed fields and forbids unknown fields; no LLM or free-text planner can invoke tools. If an LLM is added, retrieved text must remain untrusted data and tool permissions must stay deterministic.
- **Role spoofing and workflow cross-actor access:** proposal and approval request bodies cannot supply roles. The local API resolves actor roles from configured bearer-token principals, compares fixed-length token digests, and hashes the authenticated actor ID into API checkpoint thread IDs; the approval service uses its server-owned `ApproverDirectory`. Replace both demo adapters with verified identity-provider claims before production use.
- **Unauthorized or replayed approval:** approval binds to the exact proposal hash, current evidence and policy hashes, allowed role, timestamp, and TTL. The latest decision wins, so a later rejection invalidates an earlier approval.
- **Duplicate or conflicting execution:** an execution rechecks policy and approval, compares stored before-state, uses an idempotency key, updates mock state transactionally, and reads back the result. A reused key with a different context fails.
- **Stale or missing data / policy conflict:** validators and workflow routes fail closed. No proposal is produced on reject/escalate; no execution occurs without current approval and passing checks.
- **Checkpoint deserialization risk:** checkpoint values are built-in JSON-like values and the local SQLite saver uses an empty msgpack module allowlist.
- **Audit tampering by application code:** approval and execution SQLite event tables block update/delete with triggers. A local database administrator can still alter the file or schema; production needs least-privilege database roles, backups, monitoring, and possibly external immutable retention.
- **Credential exposure:** `.env` is ignored by Git and Docker build context. The checked-in `.env.example` uses explicitly local sample values. Do not use those values beyond localhost.
- **Telemetry leakage:** instrumentation exports HTTP request metrics/spans without adding authorization headers or body fields as attributes. Review any future custom span attributes before deployment.
- **Network exposure:** Compose binds API and Grafana to loopback. It does not enable TLS, rate limiting, or production authentication; deploy behind a TLS-terminating ingress with a real identity provider.

## Residual risks

The token registry and approver directory are demonstrations, not production authentication. Approval and mock-execution ledgers remain SQLite and are not exposed through the FastAPI surface. Docker Compose and the LGTM stack are local development/demo infrastructure. PostgreSQL currently backs LangGraph checkpoints only. The current app does not contain an LLM tool router, so model-specific prompt-injection and tool-call accuracy are not measured.
