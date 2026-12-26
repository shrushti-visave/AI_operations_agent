# Milestone 9: Scenario benchmark and measured report

## Benchmark design

`scenarios/milestone9.json` expands to 50 named cases across analysis, valid/rejected proposals, stale/missing/conflicting data and policy, authorization, and adversarial request fields. It runs each case three times through FastAPI's in-process `TestClient` and records each outcome and latency in `reports/benchmark-results.json`.

The benchmark also runs real local SQLite checks for approved mock execution, actual campaign-state read-back, approval/execution audit records, idempotent replay, and a checkpoint recovery after an injected policy lookup failure.

## Metrics

- **Task success:** observed responses and validation outcomes match scenario expectations.
- **Pass^k:** fraction of scenarios that pass on all three repeated runs.
- **Policy violation rate:** reject/escalate scenarios that incorrectly produce a passing proposal.
- **Human escalation accuracy:** expected escalation cases that return escalation.
- **Evidence coverage:** passing proposal drafts with both evidence and policy references.
- **Latency:** in-process request handling, including per-case app and synthetic service setup; it is not deployed network latency.
- **Token cost:** zero because this build contains no LLM.
- **Tool-call accuracy:** not measured; the system does not have an LLM tool router yet.

## Measured result

The committed report was measured on 2026-12-26 UTC using reference fixture time `2026-12-25T12:00:00Z`:

| Measure | Result |
|---|---:|
| Scenarios / repeated runs | 50 / 150 |
| Task success rate | 100% |
| Pass^3 | 100% |
| Policy violation rate | 0% |
| Human escalation accuracy | 100% |
| Evidence coverage | 100% |
| Mean / p50 / p95 latency | 11.431 / 10.768 / 15.333 ms |
| LLM tokens / cost | 0 / $0 |
| DB state, audit, idempotency, recovery checks | all passed |

These measurements describe this deterministic synthetic simulator and this host. They are not evidence of real campaign performance, production throughput, or model behavior. Tool-call accuracy remains not applicable until a tool-using agent is introduced.

## Run locally

```powershell
python scripts/run_benchmark.py
python -m pytest -q -p no:cacheprovider
```

The script rewrites the measured report at `reports/benchmark-results.json`. Results are generated at runtime; do not copy the table above as a new measurement without rerunning the benchmark.

Suggested commit message: `test: add 50-scenario adversarial evaluation benchmark`
