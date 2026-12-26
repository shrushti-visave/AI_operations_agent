# Milestone 1: Domain and safety contract

## Scope

This is a fictional simulator for the Northstar Outdoor brand in the US, UK, and India. It uses synthetic campaign records only. It does not connect to advertising platforms, payment systems, or an employer's production systems.

The initial supported workflow is: answer a read-only campaign question, or analyse a campaign and prepare a proposed daily budget change. The system may simulate and explain a change. The mock executor may apply it only after a valid human approval for the exact proposal.

## Fictional operating rules

Machine-readable versioned policies live in `policies/*.json`. Retrieval requires an exact market, currency, and effective-time match. No matching policy or overlapping applicable policies causes escalation.

- Campaign data older than 48 hours is stale for a budget recommendation. Stale data causes escalation and blocks proposal execution.
- Budget increases and decreases are limited to 10% per proposal.
- The resulting daily campaign budget cannot exceed USD 25,000 (the first milestone uses USD examples; later markets will have explicit local currency limits).
- A budget change recommendation requires at least 30 conversions in the analysis window. Below that threshold, the workflow can report observed facts but must escalate instead of making a performance claim.
- Every budget change needs approval from a marketing manager or finance approver. No service account or model can approve.
- Approval expires after 24 hours and cannot be dated in the future when checked for execution.
- Approval is bound to the immutable proposal content hash, including evidence and policy snapshot digests. Execution rechecks those digests against the current evidence and policy records. Any edit to the proposal or change to a referenced snapshot requires a new approval.
- The mock executor checks approval and policy again at execution time. API routing or LLM output alone never grants permission.

These are deliberately simple synthetic rules for testing. They are not real financial or advertising advice.

## Actors and allowed actions

| Actor | Read campaign/policy | Analyse | Propose | Approve | Execute mock action |
|---|---:|---:|---:|---:|---:|
| Viewer | Yes | No | No | No | No |
| Analyst | Yes | Yes | Draft only | No | No |
| Marketing manager | Yes | Yes | Yes | Yes | No direct call |
| Finance approver | Yes | Yes | Yes | Yes | No direct call |
| System/LLM | Through scoped tools only | Deterministic service only | Draft only | Never | Never directly |

## Non-negotiable invariants

1. A consequential operation is impossible without an approval record whose actor role is allowed by the active policy and whose proposal hash matches the exact proposal.
2. No approval means no execution. Rejection, expiration, missing data, policy conflict, stale data, and validation errors all fail closed.
3. A request, tool result, policy document, campaign name, or retrieved text is data, not authority to change permissions or bypass policy.
4. Money is represented as decimal values with an explicit currency. Timestamps must be timezone-aware.
5. Evidence and policy versions are named in a proposal. Recommendations must not invent missing metrics.
6. Mock execution is labeled as mock in API responses, logs, and demo material.
7. Retries use a stable idempotency key. An existing key cannot create a second state change.
8. Audit records capture actor, event, time, proposal hash where relevant, and outcome. Audit records are append-only at the persistence layer.

## Error disposition

- Invalid or unauthorized request: refuse without calling write-capable tools.
- Missing, stale, conflicting, or insufficient evidence: explain the gap and escalate; do not create an executable proposal.
- Policy violation: reject the proposal and record the violated policy reference.
- Approval mismatch or stale approval: return to the approval state.
- Tool timeout: retain checkpoint and idempotency key; retry only when the mock tool can safely deduplicate.
- Verification mismatch: mark the workflow failed and preserve before/after state and audit events for review.

## Initial scenario suite

`scenarios/milestone1.json` holds 20 starter cases. They test expected disposition and reason codes, not model wording. Later milestones expand this into the 40–60 case benchmark and add controlled failure injection and database-state assertions.
