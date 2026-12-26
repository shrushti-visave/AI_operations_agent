# Milestone 7: Approval-gated mock execution and verification

## Objective and learning concepts

Execute a single approved budget proposal against local synthetic campaign state, enforce idempotency, and verify the persisted result with a read-back. This milestone has no advertising platform connection. Its only write target is the SQLite mock state created by `MockExecutionEngine`.

## Sequence

```mermaid
sequenceDiagram
    participant W as Workflow caller
    participant G as Deterministic policy gate
    participant A as Approval ledger
    participant E as Mock execution engine
    participant D as Synthetic SQLite state
    W->>E: proposal, evidence, policy, approval, idempotency key
    E->>G: Revalidate current analysis and proposal
    E->>A: Lock and verify latest eligible approval
    A-->>E: Exact proposal hash, fresh approve, allowed role
    E->>D: Compare current budget and atomically update
    E->>D: Read back budget
    alt read-back equals proposal target
        E->>D: Append verified execution outcome
        E-->>W: executed_verified
    else policy, approval, state, or verification mismatch
        E->>D: Append blocked or verification_failed outcome
        E-->>W: Fail closed with reason
    end
```

## Safety and transaction design

- The execution method requires an `Approval` and rechecks the latest ledger decision while holding a SQLite immediate transaction on the approval ledger. A later rejection blocks execution; a concurrent new decision cannot slip between the gate and state write.
- It re-runs `validate_budget_change`, checks the proposal against current analysis and exact evidence/policy references, then compares the mock campaign's current currency and budget to the proposal's before-state.
- The budget update and append-only execution outcome share one SQLite transaction. A unique idempotency key makes a retry return the original result; reuse for a different proposal or approval raises `IdempotencyConflict`.
- The engine reads the campaign budget back after writing and records before/after values and verification status. It cannot call a real ad platform.
- Both execution and approval ledgers use SQLite only for local development. Production deployment must use a transactional PostgreSQL design.

## Files

```text
docs/milestone-7-mock-execution.md
scripts/run_mock_execution.py
src/autonomous_ops/execution.py
tests/test_execution.py
```

## Install and verify

```powershell
python -m pip install -e ".[dev]"
python scripts/run_mock_execution.py
python -m pytest -q -p no:cacheprovider
```

Expected demo: `executed_verified`, before budget `1000.00 USD`, after budget `1050.00 USD`, `verified=true`, and mock-state revision 1. Re-running returns the original execution record and leaves revision at 1.

## Test coverage

- Valid approved proposal changes only the mock campaign state and reads back the target.
- Idempotent retry returns the original record and does not apply twice; a changed proposal cannot reuse the key.
- Later rejection and tampered approval block execution.
- State changed after proposal blocks execution.
- An injected incorrect read-back produces `verification_failed` with before/after audit details.
- Execution ledger persists across reopen and uses append-only triggers.

## Debugging

- `blocked_approval`: inspect the latest approval decision, proposal hash, actor role, evidence/policy digest, and approval age.
- `blocked_policy`: inspect policy validation reasons, freshness, sample size, currency, and budget constraints.
- `blocked_evidence`: compare proposal values with analysis and exact referenced evidence/policy snapshots.
- `blocked_state_conflict`: the mock campaign budget changed after the proposal was drafted; draft and approve a new proposal.
- `IdempotencyConflict`: the key already belongs to another proposal or approval; use a new key for a new action.
- `verification_failed`: inspect the stored mock state and before/after values; do not claim success.

Suggested commit message: `feat: add approval-gated mock execution`
