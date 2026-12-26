# Milestone 5: Deterministic evidence-backed proposal drafts

## Objective and learning concepts

Turn a user-requested daily budget target into an immutable proposal draft only after deterministic policy validation passes. This milestone demonstrates evidence binding, stable IDs, policy lineage, and separation between draft creation and human approval. It does not approve or execute proposals.

## Design

```mermaid
flowchart LR
    A[Campaign analysis] --> V[Deterministic budget validation]
    P[Resolved policy] --> V
    T[Requested budget target] --> V
    V -->|reject or escalate| B[No proposal; return reasons and evidence]
    V -->|pass| E[Build content-hashed evidence]
    E --> D[Build deterministic draft with policy references]
    D --> H[Human approval required in a later milestone]
```

- `validate_budget_change` remains the authority for freshness, minimum conversions, currency, scope, percentage, and budget cap checks.
- `draft_budget_proposal` only creates a `BudgetProposal` for `PASS`. A reject or escalation returns evidence and reasons but no proposal.
- The evidence object captures the date window, metrics, source timestamp, and analytics snapshot digest. Its own canonical content hash is placed in the proposal's evidence reference.
- The selected policy's content-hashed reference is copied into the proposal. The proposal ID is deterministic over campaign, budgets, currency, evidence reference, and policy references.
- The rationale is generated from observed deterministic metrics. It avoids claiming causality or guaranteeing future performance.
- Proposal drafting is not approval. No executor or campaign write capability is imported by this module.

## Files

```text
docs/milestone-5-proposal-drafting.md
scripts/draft_budget_proposal.py
src/autonomous_ops/proposal_drafting.py
tests/test_proposal_drafting.py
src/autonomous_ops/workflow.py            # optional target and proposal route
tests/test_workflow.py                    # graph integration coverage
```

## Install and verify

```powershell
python -m pip install -e ".[dev]"
python scripts/draft_budget_proposal.py
python -m pytest -q -p no:cacheprovider
```

The proposal demo uses a fixed synthetic scenario clock of `2026-12-25T12:00:00Z` so its output is repeatable. Expected result: validation `pass`, current daily budget `1000.00`, proposed daily budget `1050.00 USD`, a deterministic proposal ID, one evidence reference and one policy reference. Rationale says that human approval is still required. A live workflow uses its trusted current clock and therefore escalates this fixture as stale on 2026-12-26.

## Tests

- Passing target creates reproducible proposal and evidence/policy references.
- A target above the policy percentage cap returns `reject` and no proposal.
- Campaign/evidence mismatch returns `escalate` and no proposal.
- Existing domain, analytics, policy, and workflow tests continue to run in the full suite.

## Debugging

- `reject`: inspect `validation.reasons`; a policy cap or percentage limit failed.
- `escalate`: inspect missing/stale data, insufficient conversions, campaign mismatch, policy conflict, or policy source/scope mismatch.
- `PASS` with no proposal is treated as an invalid outcome by the Pydantic result model.
- If proposal IDs differ for supposedly identical inputs, compare analysis snapshot hash and policy source hash first; both are part of proposal identity.

## Boundaries

This milestone receives an explicit target; it does not infer a target from performance. The stateful workflow keeps its read-only terminal path when no target is supplied. When a target is supplied, it routes through deterministic validation and only reaches `proposal_ready` on a pass. The rationale is evidence-backed but does not claim that observed ROAS predicts the effect of a budget change. Human approval, durable proposal storage, append-only audit events, and mock execution remain future milestones.

Suggested commit message: `feat: draft evidence-backed budget proposals`
