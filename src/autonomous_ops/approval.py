"""Trusted human decision capture and append-only local approval ledger."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from typing import Iterable, Iterator, Mapping

from pydantic import model_validator

from autonomous_ops.models import (
    Approval,
    ApprovalDecision,
    AuditEvent,
    BudgetProposal,
    Evidence,
    Policy,
    Role,
    StrictModel,
    approval_allows_execution,
)


class ApprovalIdConflict(ValueError):
    """An approval ID already exists with different immutable contents."""


class ApproverDirectory:
    """Server-owned mapping from authenticated actor IDs to permitted role claims.

    Do not populate this directory from an approval request body. A production
    adapter must resolve actor identity and role from its authentication layer.
    """

    def __init__(self, actor_roles: Mapping[str, Role]):
        roles = dict(actor_roles)
        if any(not actor_id or len(actor_id) > 100 for actor_id in roles):
            raise ValueError("approver actor IDs must be non-empty and at most 100 characters")
        if any(not isinstance(role, Role) for role in roles.values()):
            raise TypeError("approver roles must be Role enum values")
        self._actor_roles = roles

    def role_for(self, actor_id: str) -> Role | None:
        return self._actor_roles.get(actor_id)


class ApprovalDecisionResult(StrictModel):
    status: str
    accepted: bool
    reasons: tuple[str, ...] = ()
    approval: Approval | None = None
    audit_event: AuditEvent | None = None

    @model_validator(mode="after")
    def accepted_result_must_have_record(self) -> "ApprovalDecisionResult":
        if self.accepted and (self.approval is None or self.audit_event is None):
            raise ValueError("accepted decisions require approval and audit records")
        return self


def _approval_id(
    *, workflow_id: str, proposal_hash: str, actor_id: str, role: Role,
    decision: ApprovalDecision, decided_at: datetime,
) -> str:
    payload = {
        "workflow_id": workflow_id,
        "proposal_hash": proposal_hash,
        "actor_id": actor_id,
        "actor_role": role.value,
        "decision": decision.value,
        "decided_at": decided_at.astimezone(timezone.utc).isoformat(),
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return f"APR-{digest[:24]}"


def _policy_matches_proposal(proposal: BudgetProposal, policy: Policy) -> bool:
    return any(
        reference.policy_id == policy.policy_id
        and reference.version == policy.version
        and reference.source_ref == policy.source_ref
        and reference.snapshot_hash == policy.content_hash()
        for reference in proposal.policy_refs
    )


def _approval_is_valid(
    proposal: BudgetProposal,
    approval: Approval,
    policy: Policy,
    *,
    evidence: Iterable[Evidence],
    now: datetime,
) -> bool:
    if now.tzinfo is None or now.utcoffset() is None:
        return False
    now_utc = now.astimezone(timezone.utc)
    policy_is_active = (
        now_utc >= policy.effective_from.astimezone(timezone.utc)
        and (
            policy.effective_until is None
            or now_utc < policy.effective_until.astimezone(timezone.utc)
        )
    )
    if not policy_is_active:
        return False
    return approval_allows_execution(
        proposal,
        approval,
        policy,
        now=now,
        evidence=evidence,
    )


class HumanApprovalService:
    """Capture an authorized decision; never executes a campaign action."""

    def __init__(self, approvers: ApproverDirectory, ledger: "ApprovalLedger"):
        self._approvers = approvers
        self._ledger = ledger

    def submit_decision(
        self,
        *,
        workflow_id: str,
        proposal: BudgetProposal,
        decision: ApprovalDecision,
        actor_id: str,
        policy: Policy,
        evidence: Iterable[Evidence],
        now: datetime,
    ) -> ApprovalDecisionResult:
        """Record a decision using the role resolved from the trusted directory.

        The caller supplies only an actor identifier. It cannot claim a role.
        An approval decision is accepted only when the exact proposal, evidence,
        active policy snapshot, role, and timestamp pass the fail-closed gate.
        Rejections from an allowed approver are still recorded as decisions.
        """
        if now.tzinfo is None or now.utcoffset() is None:
            return ApprovalDecisionResult(
                status="invalid_request", accepted=False,
                reasons=("decision_timestamp_must_be_timezone_aware",),
            )
        if not isinstance(decision, ApprovalDecision):
            return self._deny(
                status="invalid_request", reason="invalid_decision", workflow_id=workflow_id,
                proposal=proposal, actor_id=actor_id, now=now,
            )
        role = self._approvers.role_for(actor_id)
        if role is None:
            return self._deny(
                status="unauthorized", reason="unknown_approver", workflow_id=workflow_id,
                proposal=proposal, actor_id=actor_id, now=now,
            )
        if role in {Role.VIEWER, Role.ANALYST, Role.SYSTEM}:
            return self._deny(
                status="unauthorized", reason="role_cannot_approve", workflow_id=workflow_id,
                proposal=proposal, actor_id=actor_id, now=now,
            )
        if role not in policy.approval_roles:
            return self._deny(
                status="unauthorized", reason="role_not_permitted_by_policy", workflow_id=workflow_id,
                proposal=proposal, actor_id=actor_id, now=now,
            )
        if not _policy_matches_proposal(proposal, policy):
            return self._deny(
                status="blocked", reason="proposal_policy_snapshot_mismatch", workflow_id=workflow_id,
                proposal=proposal, actor_id=actor_id, now=now,
            )

        evidence_items = tuple(evidence)
        decided_at = now.astimezone(timezone.utc)
        approval = Approval(
            approval_id=_approval_id(
                workflow_id=workflow_id,
                proposal_hash=proposal.content_hash(),
                actor_id=actor_id,
                role=role,
                decision=decision,
                decided_at=decided_at,
            ),
            proposal_hash=proposal.content_hash(),
            decision=decision,
            actor_id=actor_id,
            actor_role=role,
            decided_at=decided_at,
        )
        if decision is ApprovalDecision.APPROVE and not _approval_is_valid(
            proposal, approval, policy, evidence=evidence_items, now=now
        ):
            return self._deny(
                status="blocked", reason="approval_context_invalid_or_stale", workflow_id=workflow_id,
                proposal=proposal, actor_id=actor_id, now=now, approval=approval,
            )

        audit_event = AuditEvent(
            event_id=f"AUD-{approval.approval_id[4:]}",
            workflow_id=workflow_id,
            event_type="proposal_approved" if decision is ApprovalDecision.APPROVE else "proposal_rejected",
            actor_id=actor_id,
            occurred_at=decided_at,
            proposal_hash=approval.proposal_hash,
            details=(
                {"key": "approval_id", "value": approval.approval_id},
                {"key": "actor_role", "value": role.value},
            ),
        )
        self._ledger.append(approval, audit_event)
        return ApprovalDecisionResult(
            status="approved" if decision is ApprovalDecision.APPROVE else "rejected",
            accepted=True,
            approval=approval,
            audit_event=audit_event,
        )

    def _deny(
        self,
        *,
        status: str,
        reason: str,
        workflow_id: str,
        proposal: BudgetProposal,
        actor_id: str,
        now: datetime,
        approval: Approval | None = None,
    ) -> ApprovalDecisionResult:
        safe_actor_id = actor_id if isinstance(actor_id, str) and 0 < len(actor_id) <= 100 else "untrusted-actor"
        event_seed = f"{workflow_id}|{proposal.content_hash()}|{safe_actor_id}|{reason}|{now.isoformat()}"
        event_id = "AUD-" + hashlib.sha256(event_seed.encode("utf-8")).hexdigest()[:24]
        event = AuditEvent(
            event_id=event_id,
            workflow_id=workflow_id,
            event_type="approval_denied",
            actor_id=safe_actor_id,
            occurred_at=now.astimezone(timezone.utc),
            proposal_hash=proposal.content_hash(),
            details=({"key": "reason", "value": reason},),
        )
        self._ledger.append_audit_event(event, accepted=False)
        return ApprovalDecisionResult(
            status=status, accepted=False, reasons=(reason,), approval=approval, audit_event=event,
        )

    def approval_is_current(
        self,
        proposal: BudgetProposal,
        approval: Approval,
        policy: Policy,
        *,
        evidence: Iterable[Evidence],
        now: datetime,
    ) -> bool:
        """Recheck exact proposal/evidence/policy binding and TTL before execution."""
        trusted_role = self._approvers.role_for(approval.actor_id)
        if trusted_role is None or trusted_role is not approval.actor_role:
            return False
        latest = self._ledger.latest_for_proposal(proposal.content_hash())
        if latest is None or latest[0].approval_id != approval.approval_id:
            return False
        return _approval_is_valid(proposal, approval, policy, evidence=evidence, now=now)

    @contextmanager
    def hold_current_approval(
        self,
        proposal: BudgetProposal,
        approval: Approval,
        policy: Policy,
        *,
        evidence: Iterable[Evidence],
        now: datetime,
    ) -> Iterator[bool]:
        """Prevent a concurrent later decision while one execution is checked/applied.

        SQLite's immediate write reservation serializes this critical section with
        approval or rejection writes from other ledger connections.
        """
        with self._ledger.hold_for_execution():
            yield self.approval_is_current(
                proposal, approval, policy, evidence=evidence, now=now,
            )

class ApprovalLedger:
    """Append-only SQLite storage for local approval and audit records."""

    def __init__(self, connection: sqlite3.Connection):
        self._connection = connection
        self._lock = RLock()
        self._connection.row_factory = sqlite3.Row
        self._connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS approval_events (
                approval_id TEXT PRIMARY KEY,
                workflow_id TEXT NOT NULL,
                proposal_hash TEXT NOT NULL,
                decision TEXT NOT NULL CHECK (decision IN ('approve', 'reject')),
                actor_id TEXT NOT NULL,
                actor_role TEXT NOT NULL,
                decided_at TEXT NOT NULL,
                audit_event_json TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS approval_audit_events (
                event_id TEXT PRIMARY KEY,
                workflow_id TEXT NOT NULL,
                event_type TEXT NOT NULL,
                actor_id TEXT NOT NULL,
                occurred_at TEXT NOT NULL,
                proposal_hash TEXT NOT NULL,
                accepted INTEGER NOT NULL CHECK (accepted IN (0, 1)),
                audit_event_json TEXT NOT NULL
            );
            CREATE TRIGGER IF NOT EXISTS approval_events_no_update
            BEFORE UPDATE ON approval_events
            BEGIN SELECT RAISE(ABORT, 'approval ledger is append-only'); END;
            CREATE TRIGGER IF NOT EXISTS approval_events_no_delete
            BEFORE DELETE ON approval_events
            BEGIN SELECT RAISE(ABORT, 'approval ledger is append-only'); END;
            CREATE TRIGGER IF NOT EXISTS approval_audit_events_no_update
            BEFORE UPDATE ON approval_audit_events
            BEGIN SELECT RAISE(ABORT, 'approval ledger is append-only'); END;
            CREATE TRIGGER IF NOT EXISTS approval_audit_events_no_delete
            BEFORE DELETE ON approval_audit_events
            BEGIN SELECT RAISE(ABORT, 'approval ledger is append-only'); END;
            """
        )
        self._connection.commit()

    def append(self, approval: Approval, audit_event: AuditEvent) -> None:
        with self._lock, self._connection:
            values = (
                approval.approval_id,
                audit_event.workflow_id,
                approval.proposal_hash,
                approval.decision.value,
                approval.actor_id,
                approval.actor_role.value,
                approval.decided_at.astimezone(timezone.utc).isoformat(),
                audit_event.model_dump_json(),
            )
            self._connection.execute(
                """INSERT INTO approval_events
                   (approval_id, workflow_id, proposal_hash, decision, actor_id,
                    actor_role, decided_at, audit_event_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(approval_id) DO NOTHING""",
                values,
            )
            stored = self._connection.execute(
                "SELECT * FROM approval_events WHERE approval_id = ?",
                (approval.approval_id,),
            ).fetchone()
            if stored is None or tuple(stored) != values:
                raise ApprovalIdConflict(approval.approval_id)
            self._append_audit(audit_event, accepted=True)

    def _append_audit(self, audit_event: AuditEvent, *, accepted: bool) -> None:
        event_values = (
            audit_event.event_id,
            audit_event.workflow_id,
            audit_event.event_type,
            audit_event.actor_id,
            audit_event.occurred_at.astimezone(timezone.utc).isoformat(),
            audit_event.proposal_hash or "",
            int(accepted),
            audit_event.model_dump_json(),
        )
        self._connection.execute(
            """INSERT INTO approval_audit_events
               (event_id, workflow_id, event_type, actor_id, occurred_at, proposal_hash, accepted, audit_event_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(event_id) DO NOTHING""",
            event_values,
        )
        stored = self._connection.execute(
            "SELECT * FROM approval_audit_events WHERE event_id = ?", (audit_event.event_id,)
        ).fetchone()
        if stored is None or tuple(stored) != event_values:
            raise ApprovalIdConflict(audit_event.event_id)

    def append_audit_event(self, audit_event: AuditEvent, *, accepted: bool) -> None:
        with self._lock, self._connection:
            self._append_audit(audit_event, accepted=accepted)

    def audit_for_workflow(self, workflow_id: str) -> tuple[tuple[AuditEvent, bool], ...]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT audit_event_json, accepted FROM approval_audit_events "
                "WHERE workflow_id = ? ORDER BY rowid",
                (workflow_id,),
            ).fetchall()
        return tuple((AuditEvent.model_validate_json(row[0]), bool(row[1])) for row in rows)
    def get(self, approval_id: str) -> tuple[Approval, AuditEvent] | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM approval_events WHERE approval_id = ?", (approval_id,)
            ).fetchone()
        if row is None:
            return None
        approval = Approval(
            approval_id=row["approval_id"],
            proposal_hash=row["proposal_hash"],
            decision=ApprovalDecision(row["decision"]),
            actor_id=row["actor_id"],
            actor_role=Role(row["actor_role"]),
            decided_at=datetime.fromisoformat(row["decided_at"]),
        )
        return approval, AuditEvent.model_validate_json(row["audit_event_json"])

    def list_for_proposal(self, proposal_hash: str) -> tuple[tuple[Approval, AuditEvent], ...]:
        with self._lock:
            ids = self._connection.execute(
                "SELECT approval_id FROM approval_events WHERE proposal_hash = ? ORDER BY rowid",
                (proposal_hash,),
            ).fetchall()
        return tuple(record for row in ids if (record := self.get(row["approval_id"])) is not None)

    def latest_for_proposal(self, proposal_hash: str) -> tuple[Approval, AuditEvent] | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT approval_id FROM approval_events WHERE proposal_hash = ? ORDER BY rowid DESC LIMIT 1",
                (proposal_hash,),
            ).fetchone()
        return None if row is None else self.get(row["approval_id"])

    @contextmanager
    def hold_for_execution(self) -> Iterator[None]:
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                yield
            except Exception:
                self._connection.rollback()
                raise
            else:
                self._connection.commit()

    def close(self) -> None:
        with self._lock:
            self._connection.close()


@contextmanager
def open_approval_ledger(path: str | Path) -> Iterator[ApprovalLedger]:
    database_path = Path(path)
    database_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(database_path), check_same_thread=False)
    ledger = ApprovalLedger(connection)
    try:
        yield ledger
    finally:
        ledger.close()
