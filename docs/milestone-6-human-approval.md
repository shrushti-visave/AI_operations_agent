# Milestone 6: Human approval capture and durable decision history

## Objective and learning concepts

Capture an explicit human approve/reject decision against an immutable proposal, resolve the approver role from trusted server-side identity configuration, and persist an append-only decision/audit record. A valid approval remains only a prerequisite; no campaign execution is included.

## Architecture

```mermaid
sequenceDiagram
    participant H as Human reviewer
    participant A as Auth adapter / trusted identity
    participant S as Approval service
    participant P as Proposal + evidence + policy
    participant L as SQLite append-only ledger
    H->>A: Authenticate and choose approve/reject
    A->>S: actor ID and decision (role is not caller supplied)
    S->>P: Recheck proposal hash, policy, evidence, role, and time
    alt authorized decision
        S->>L: Append approval and audit event
        L-->>S: Durable record
        S-->>H: Decision recorded
    else invalid or unauthorized
        S-->>H: Reject request with reason; no approval record
    end
```

- `ApproverDirectory` is an injected trust boundary. The caller submits an actor ID; the service resolves the role from the server-owned directory. Never populate it from request JSON.
- `submit_decision` checks that the role is eligible under the active policy and binds the `Approval` to `BudgetProposal.content_hash()`.
- For an approve decision, evidence and policy snapshot hashes, the required role, decision, and approval TTL are checked by the fail-closed approval gate.
- A valid rejection is durably recorded, but can never pass the execution gate. A later rejection supersedes an earlier approval because the gate checks the latest ledger decision.
- The local SQLite ledger stores accepted decisions and all validly timestamped denial attempts in append-only tables, with updates/deletes blocked by database triggers. Accepted decisions and their audit events are committed in one transaction. It is a local milestone backend, not the future PostgreSQL service.
- No approval API accepts a role claim from the user and this module has no execution method.

## Files

```text
docs/milestone-6-human-approval.md
scripts/record_human_approval.py
src/autonomous_ops/approval.py
tests/test_approval.py
```

## Install and verify

```powershell
python -m pip install -e ".[dev]"
python scripts/record_human_approval.py
python -m pytest -q -p no:cacheprovider
```

The demo uses fictional `demo-manager` identity configured in code, the synthetic proposal, and a fixed test clock. It writes `.state/approval-ledger.sqlite`, which is ignored by Git. Re-running the identical decision is idempotent.

## Test coverage

- Authorized manager approval is proposal-hash-bound and persists after reopening SQLite.
- Finance rejection is recorded but never authorizes execution.
- Unknown, analyst, and viewer identities cannot create decisions.
- Denied attempts still create durable audit events without creating approval records.
- Tampered proposal, stale evidence, expired approval, and future approval fail closed.
- A later rejection invalidates an earlier approval.
- SQLite triggers reject update and delete operations.

## Debugging

- `unknown_approver`: actor ID is absent from the server-owned directory.
- `role_not_permitted_by_policy` / `role_cannot_approve`: directory role is not an allowed human approver.
- `proposal_policy_snapshot_mismatch`: active policy does not match the proposal's hashed source reference.
- `approval_context_invalid_or_stale`: the proposal/evidence/policy/approval context did not satisfy the deterministic gate.
- `approval ledger is append-only`: the application attempted an update or delete; append a new decision instead.

## Security boundary and next work

The demo allowlist is not authentication. A FastAPI endpoint must derive actor identity from a real authentication provider and pass only that trusted identity into this service. Local SQLite is for development; a later persistence milestone should move approval and audit rows to PostgreSQL with transactionally enforced uniqueness. Approval capture itself never invokes the mock executor.

Suggested commit message: `feat: add human approval ledger and validation`
