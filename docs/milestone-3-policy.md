# Milestone 3: Versioned policy retrieval and deterministic checks

## Objective

Resolve fictional policy by market, currency, and an explicit timezone-aware effective date; surface exact source references and content hashes; fail closed when no policy applies or applicable documents conflict; and apply deterministic budget checks before a proposal can be drafted.

## Design

- Policy files are small structured JSON documents. Retrieval uses exact metadata filters rather than semantic similarity.
- `effective_from` is inclusive and `effective_until` is exclusive. A future-effective document cannot be selected early.
- More than one matching active document is a conflict. The catalog returns all source references and no selected policy; it does not guess or silently merge constraints.
- The source reference is checked against the file path when the catalog loads. Duplicate policy ID/version pairs are rejected.
- Proposal checks use the current daily budget and conversion count from the validated analytics result. They compare the exact decimal change and daily cap against the resolved policy.
- The validator also verifies that the resolution was made for the same market/currency at the trusted validation time, that its source hash matches the selected policy, and that analytics used the policy's freshness threshold.
- A `PASS` means a proposal may be drafted. It never means a human approved execution.
- No Qdrant dependency is added: four structured policy documents do not justify vector search. If policy language later becomes a larger unstructured corpus, retrieval quality can be benchmarked before adding a vector store.

## Policy corpus

```text
policies/
  northstar_v1.json                 # US/USD, effective Jan–Sep 2026
  northstar_us_v1_1.json            # US/USD, effective Oct 2026 onward
  northstar_uk_v1_0.json            # UK/GBP
  northstar_india_v1_0.json         # IN/INR
```

All policies are fictional. The current US version reduces the maximum proposed budget change from 10% to 8%. UK and India use explicit GBP and INR caps; no currency conversion is inferred.

## Exact additions

```text
docs/milestone-3-policy.md
policies/northstar_us_v1_1.json
policies/northstar_uk_v1_0.json
policies/northstar_india_v1_0.json
scenarios/milestone3.json
scripts/resolve_policy.py
src/autonomous_ops/policy_catalog.py
src/autonomous_ops/policy_validation.py
tests/test_policy_catalog.py
tests/test_policy_validation.py
```

`models.py` adds policy query/resolution, source reference, budget candidate, and validation result schemas. `analytics.py` also includes current budget and market in the analysis output and evidence hash.

## Run locally

```powershell
python -m pip install -e ".[dev]"
python scripts/resolve_policy.py
python scripts/analyze_campaign.py
python -m pytest -q -p no:cacheprovider
```

Expected policy demo result: `status=resolved`, `policy_id=NORTHSTAR-MKT-BUDGET`, `version=1.1`, source `policies/northstar_us_v1_1.json`. Expected policy-validation tests include pass at exactly 8%, reject above 8% or above the daily cap, and escalate for stale data, insufficient conversions, no match, conflict, or source mismatch.

## Error handling and debugging

- `NO_MATCH`: check market, currency, and effective interval. The catalog does not convert currencies.
- `CONFLICT`: inspect all returned source references and resolve the overlap in policy data; no selected policy is returned.
- Duplicate policy ID/version: keep one authoritative file for that pair.
- Wrong policy source: make the declared `source_ref` match the repository-relative catalog path.
- `ESCALATE`: evidence, policy, or scope is missing/ambiguous; do not draft an executable proposal.
- `REJECT`: a deterministic budget or percentage limit failed.
- `PASS`: a proposal may be drafted, but human approval is still required before any mock action.

The catalog validates source paths and dates at load time. Production persistence and policy-change audit history remain later work; this milestone reads repository-owned synthetic documents only.
