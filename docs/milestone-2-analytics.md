# Milestone 2: Read-only data and deterministic analytics

## What this milestone adds

The synthetic snapshot has campaign metadata in JSON and daily facts in CSV. Pydantic validates every campaign and row before it enters DuckDB. `DuckDBCampaignAnalytics` exposes one read-only analysis operation that aggregates only the requested campaign and inclusive date range. SQL values are bound as parameters.

The service returns spend, revenue, impressions, clicks, conversions, CTR, CPC, conversion rate, cost per conversion, and ROAS. Undefined ratios (for example, clicks equal zero) are `null`; they are never replaced with zero. Ratios are rounded deterministically to four decimal places using `ROUND_HALF_UP`. Freshness is calculated using an injected, timezone-aware clock and the policy's age limit.

Every result includes its source row count and a SHA-256 snapshot hash over campaign identity, currency, as-of timestamp, requested window, and selected input rows. The Pydantic request schema contains only campaign ID and date bounds. The freshness threshold is trusted service configuration, and the clock comes from the service; callers cannot spoof either value. Later proposal and approval code can cite this immutable analysis snapshot.

The freshness calculation trusts the campaign catalog's `data_as_of` timestamp as the source's snapshot timestamp. The loader rejects fact rows dated after that snapshot, but this synthetic contract cannot detect a source that incorrectly reports a recent snapshot timestamp for old facts. The production-minded workflow will carry source lineage and independently validate freshness before proposing an action.

## Why DuckDB is used here

DuckDB provides local analytical SQL without requiring a database server for a small, reproducible synthetic snapshot. PostgreSQL remains planned for durable workflow, policies, approvals, and audit state. This separation lets us test analytics independently while reserving PostgreSQL for application state and audit history.

The connection is in-memory for this milestone. The class owns the connection privately and exposes no mutation operation; table writes only happen during fixture loading. The official DuckDB Python API documents `connect(":memory:")`, DB-API `execute`, and bound parameters. See [DuckDB Python DB API](https://duckdb.org/docs/2.0/clients/python/dbapi.html) and [DuckDB Python overview](https://duckdb.org/docs/2.0/clients/python/overview).

This service instance is intended for sequential calls. Do not share one instance across concurrent FastAPI worker threads; the later API layer must use separate connections or a concurrency-safe adapter. The fixture has only 14 rows, so row-by-row parameterized loading is appropriate here; bulk ingestion will need a different path.

## Exact layout additions

```text
data/synthetic/
  campaigns.json
  campaign_daily.csv
docs/
  milestone-2-analytics.md
scripts/
  analyze_campaign.py
src/autonomous_ops/
  analytics.py
  models.py                 # adds DailyPerformance
tests/
  test_analytics.py
pyproject.toml              # adds DuckDB runtime dependency
```

## Run it

```powershell
python -m pip install -e ".[dev]"
python scripts/analyze_campaign.py
python -m pytest -q
```

Expected analysis values for `NS-US-SEARCH-01`, 2026-12-16 through 2026-12-22:

```text
spend=700.00 USD; revenue=3560.00 USD
impressions=85900; clicks=1718; conversions=89
CTR=0.0200; CPC=0.4075; conversion_rate=0.0518
cost_per_conversion=7.8652; ROAS=5.0857
is_stale=false; stale_after_hours=48; source_record_count=7
```

`data_age_hours` is measured against the real clock when the demo runs, so its displayed value changes over time. The hash is deterministic but depends on the exact fixture rows, requested window, and metadata. A changed fixture therefore changes the hash.

## Errors and debugging

- `CampaignNotFound`: campaign ID absent from metadata. Check the campaign catalog spelling.
- `NoPerformanceData`: campaign exists but has no rows in the selected date window. Check the inclusive window and CSV rows.
- Invalid date windows fail Pydantic request validation before analytics runs.
- Fixture validation errors: check IDs, non-negative metrics, clicks not exceeding impressions, date format, explicit currency, and timezone-aware metadata.
- Unexpected metric output: verify raw totals first, then independently check denominator and four-place `ROUND_HALF_UP` calculation. A zero denominator must result in `null`.
- To inspect one run, use `python scripts/analyze_campaign.py`; no real platform or external account is contacted.
