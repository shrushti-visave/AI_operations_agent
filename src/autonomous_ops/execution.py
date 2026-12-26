"""Approval-gated, idempotent mock budget execution over local SQLite state."""

from __future__ import annotations

import hashlib
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from threading import RLock
from typing import Iterable, Iterator

from pydantic import Field

from autonomous_ops.analytics import CampaignAnalytics
from autonomous_ops.approval import HumanApprovalService
from autonomous_ops.models import (
    Approval,
    AuditEvent,
    BudgetChangeCandidate,
    BudgetProposal,
    Campaign,
    Evidence,
    EvidenceReference,
    PolicyResolution,
    PolicyValidationStatus,
    StrictModel,
)
from autonomous_ops.policy_validation import validate_budget_change


class IdempotencyConflict(ValueError):
    """An idempotency key was reused for a different action or approval."""


class ExecutionOutcome(StrictModel):
    execution_id: str
    idempotency_key: str
    status: str
    campaign_id: str
    proposal_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    approval_id: str | None = None
    before_daily_budget: Decimal | None = None
    after_daily_budget: Decimal | None = None
    currency: str
    verified: bool
    audit_event: AuditEvent


def _outcome_from_row(row: sqlite3.Row) -> ExecutionOutcome:
    return ExecutionOutcome.model_validate_json(row["outcome_json"])


class MockExecutionEngine:
    """Apply a budget change only after rechecking approval and policy.

    This engine mutates only its own local synthetic SQLite state. It has no
    advertising-platform client or production system connection.
    """

    def __init__(self, connection: sqlite3.Connection, campaigns: Iterable[Campaign]):
        self._connection = connection
        self._connection.row_factory = sqlite3.Row
        self._lock = RLock()
        self._connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS mock_campaign_state (
                campaign_id TEXT PRIMARY KEY,
                currency TEXT NOT NULL,
                daily_budget TEXT NOT NULL,
                revision INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS mock_execution_events (
                execution_id TEXT PRIMARY KEY,
                idempotency_key TEXT NOT NULL UNIQUE,
                campaign_id TEXT NOT NULL,
                proposal_hash TEXT NOT NULL,
                approval_id TEXT,
                status TEXT NOT NULL,
                outcome_json TEXT NOT NULL
            );
            CREATE TRIGGER IF NOT EXISTS mock_execution_events_no_update
            BEFORE UPDATE ON mock_execution_events
            BEGIN SELECT RAISE(ABORT, 'execution ledger is append-only'); END;
            CREATE TRIGGER IF NOT EXISTS mock_execution_events_no_delete
            BEFORE DELETE ON mock_execution_events
            BEGIN SELECT RAISE(ABORT, 'execution ledger is append-only'); END;
            """
        )
        with self._connection:
            for campaign in campaigns:
                self._connection.execute(
                    "INSERT INTO mock_campaign_state (campaign_id, currency, daily_budget) "
                    "VALUES (?, ?, ?) ON CONFLICT(campaign_id) DO NOTHING",
                    (campaign.campaign_id, campaign.currency, str(campaign.daily_budget)),
                )

    def get_campaign_state(self, campaign_id: str) -> tuple[str, Decimal, int] | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT currency, daily_budget, revision FROM mock_campaign_state WHERE campaign_id = ?",
                (campaign_id,),
            ).fetchone()
        if row is None:
            return None
        return row["currency"], Decimal(row["daily_budget"]), row["revision"]

    def get_execution(self, idempotency_key: str) -> ExecutionOutcome | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT outcome_json FROM mock_execution_events WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
        return None if row is None else _outcome_from_row(row)

    @contextmanager
    def _immediate_transaction(self) -> Iterator[None]:
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                yield
            except Exception:
                self._connection.rollback()
                raise
            else:
                self._connection.commit()

    def execute_approved_proposal(
        self,
        *,
        idempotency_key: str,
        workflow_id: str,
        proposal: BudgetProposal,
        approval: Approval,
        analysis: CampaignAnalytics,
        resolution: PolicyResolution,
        evidence: Iterable[Evidence],
        approval_service: HumanApprovalService,
        now: datetime,
    ) -> ExecutionOutcome:
        if not re.fullmatch(r"[A-Z0-9_-]{3,128}", idempotency_key):
            raise ValueError("idempotency key must be 3-128 uppercase letters, digits, '_' or '-'")
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("execution time must be timezone-aware")
        evidence_items = tuple(evidence)
        proposal_hash = proposal.content_hash()
        policy = resolution.policy
        if policy is None:
            return self._record_block(
                idempotency_key=idempotency_key, workflow_id=workflow_id,
                proposal=proposal, approval=approval, status="blocked_policy",
                reason="no_resolved_policy", now=now,
            )

        existing = self.get_execution(idempotency_key)
        if existing is not None:
            if existing.proposal_hash != proposal_hash or existing.approval_id != approval.approval_id:
                raise IdempotencyConflict("idempotency key is already bound to another execution context")
            return existing

        candidate = BudgetChangeCandidate(
            campaign_id=proposal.campaign_id,
            proposed_daily_budget=proposal.proposed_daily_budget,
            currency=proposal.currency,
        )
        validation = validate_budget_change(candidate, analysis, resolution, now=now)
        proposal_matches_analysis = (
            proposal.campaign_id == analysis.campaign_id
            and proposal.current_daily_budget == analysis.current_daily_budget
            and proposal.currency == analysis.currency
        )
        expected_evidence_refs = tuple(
            EvidenceReference(evidence_id=item.evidence_id, snapshot_hash=item.content_hash())
            for item in evidence_items
        )
        proposal_matches_sources = bool(proposal.evidence_refs) and (
            proposal.policy_refs == resolution.sources
            and tuple(proposal.evidence_refs) == expected_evidence_refs
        )
        if validation.status is not PolicyValidationStatus.PASS:
            return self._record_block(
                idempotency_key=idempotency_key, workflow_id=workflow_id,
                proposal=proposal, approval=approval, status="blocked_policy",
                reason=";".join(validation.reasons) or "policy_validation_failed", now=now,
            )
        if not proposal_matches_analysis or not proposal_matches_sources:
            return self._record_block(
                idempotency_key=idempotency_key, workflow_id=workflow_id,
                proposal=proposal, approval=approval, status="blocked_evidence",
                reason="proposal_analysis_or_source_mismatch", now=now,
            )
        with approval_service.hold_current_approval(
            proposal, approval, policy, evidence=evidence_items, now=now,
        ) as approval_is_current:
            if not approval_is_current:
                return self._record_block(
                    idempotency_key=idempotency_key, workflow_id=workflow_id,
                    proposal=proposal, approval=approval, status="blocked_approval",
                    reason="approval_missing_stale_rejected_or_mismatched", now=now,
                )
            return self._apply_approved_change(
                idempotency_key=idempotency_key,
                workflow_id=workflow_id,
                proposal=proposal,
                approval=approval,
                now=now,
            )

    def _apply_approved_change(
        self,
        *,
        idempotency_key: str,
        workflow_id: str,
        proposal: BudgetProposal,
        approval: Approval,
        now: datetime,
    ) -> ExecutionOutcome:
        proposal_hash = proposal.content_hash()
        with self._immediate_transaction():
            existing_row = self._connection.execute(
                "SELECT * FROM mock_execution_events WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            if existing_row is not None:
                existing_outcome = _outcome_from_row(existing_row)
                if existing_outcome.proposal_hash != proposal_hash or existing_outcome.approval_id != approval.approval_id:
                    raise IdempotencyConflict("idempotency key is already bound to another execution context")
                return existing_outcome

            state = self._connection.execute(
                "SELECT currency, daily_budget FROM mock_campaign_state WHERE campaign_id = ?",
                (proposal.campaign_id,),
            ).fetchone()
            if state is None:
                return self._record_block(
                    idempotency_key=idempotency_key, workflow_id=workflow_id,
                    proposal=proposal, approval=approval, status="blocked_campaign",
                    reason="mock_campaign_not_found", now=now,
                )
            current_currency = state["currency"]
            before = Decimal(state["daily_budget"])
            if current_currency != proposal.currency or before != proposal.current_daily_budget:
                return self._record_block(
                    idempotency_key=idempotency_key, workflow_id=workflow_id,
                    proposal=proposal, approval=approval, status="blocked_state_conflict",
                    reason="mock_campaign_state_changed_since_proposal", now=now,
                    before=before,
                )
            self._connection.execute(
                "UPDATE mock_campaign_state SET daily_budget = ?, revision = revision + 1 "
                "WHERE campaign_id = ? AND currency = ? AND daily_budget = ?",
                (str(proposal.proposed_daily_budget), proposal.campaign_id, proposal.currency, str(before)),
            )
            after = self._read_back_budget(proposal.campaign_id)
            verified = after == proposal.proposed_daily_budget
            status = "executed_verified" if verified else "verification_failed"
            outcome = self._make_outcome(
                idempotency_key=idempotency_key, workflow_id=workflow_id,
                proposal=proposal, approval=approval, status=status,
                reason="budget_updated_and_read_back" if verified else "read_back_mismatch",
                now=now, before=before, after=after, verified=verified,
            )
            return self._insert_execution(outcome)

    def _read_back_budget(self, campaign_id: str) -> Decimal:
        row = self._connection.execute(
            "SELECT daily_budget FROM mock_campaign_state WHERE campaign_id = ?",
            (campaign_id,),
        ).fetchone()
        if row is None:
            raise RuntimeError("mock campaign disappeared during verification")
        return Decimal(row["daily_budget"])

    def _record_block(
        self,
        *,
        idempotency_key: str,
        workflow_id: str,
        proposal: BudgetProposal,
        approval: Approval | None,
        status: str,
        reason: str,
        now: datetime,
        before: Decimal | None = None,
    ) -> ExecutionOutcome:
        with self._lock:
            if self._connection.in_transaction:
                return self._write_block(
                    idempotency_key=idempotency_key, workflow_id=workflow_id,
                    proposal=proposal, approval=approval, status=status, reason=reason,
                    now=now, before=before,
                )
            with self._immediate_transaction():
                return self._write_block(
                    idempotency_key=idempotency_key, workflow_id=workflow_id,
                    proposal=proposal, approval=approval, status=status, reason=reason,
                    now=now, before=before,
                )

    def _write_block(
        self,
        *,
        idempotency_key: str,
        workflow_id: str,
        proposal: BudgetProposal,
        approval: Approval | None,
        status: str,
        reason: str,
        now: datetime,
        before: Decimal | None,
    ) -> ExecutionOutcome:
        existing = self.get_execution(idempotency_key)
        if existing is not None:
            if existing.proposal_hash != proposal.content_hash() or existing.approval_id != (approval.approval_id if approval else None):
                raise IdempotencyConflict("idempotency key is already bound to another execution context")
            return existing
        outcome = self._make_outcome(
            idempotency_key=idempotency_key, workflow_id=workflow_id,
            proposal=proposal, approval=approval, status=status, reason=reason,
            now=now, before=before, after=before, verified=False,
        )
        return self._insert_execution(outcome)

    def _make_outcome(
        self,
        *,
        idempotency_key: str,
        workflow_id: str,
        proposal: BudgetProposal,
        approval: Approval | None,
        status: str,
        reason: str,
        now: datetime,
        before: Decimal | None,
        after: Decimal | None,
        verified: bool,
    ) -> ExecutionOutcome:
        event_id = "AUD-" + hashlib.sha256(
            f"{idempotency_key}|{proposal.content_hash()}|{status}".encode("utf-8")
        ).hexdigest()[:24]
        event = AuditEvent(
            event_id=event_id,
            workflow_id=workflow_id,
            event_type="mock_execution_verified" if verified else "mock_execution_blocked",
            actor_id="mock-executor",
            occurred_at=now.astimezone(timezone.utc),
            proposal_hash=proposal.content_hash(),
            details=(
                {"key": "idempotency_key", "value": idempotency_key},
                {"key": "status", "value": status},
                {"key": "reason", "value": reason},
                {"key": "approval_id", "value": approval.approval_id if approval else "none"},
                {"key": "before_daily_budget", "value": str(before) if before is not None else "none"},
                {"key": "after_daily_budget", "value": str(after) if after is not None else "none"},
                {"key": "currency", "value": proposal.currency},
            ),
        )
        return ExecutionOutcome(
            execution_id="EXE-" + event_id[4:],
            idempotency_key=idempotency_key,
            status=status,
            campaign_id=proposal.campaign_id,
            proposal_hash=proposal.content_hash(),
            approval_id=approval.approval_id if approval else None,
            before_daily_budget=before,
            after_daily_budget=after,
            currency=proposal.currency,
            verified=verified,
            audit_event=event,
        )

    def _insert_execution(self, outcome: ExecutionOutcome) -> ExecutionOutcome:
        self._connection.execute(
            """INSERT INTO mock_execution_events
               (execution_id, idempotency_key, campaign_id, proposal_hash, approval_id, status, outcome_json)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(idempotency_key) DO NOTHING""",
            (
                outcome.execution_id,
                outcome.idempotency_key,
                outcome.campaign_id,
                outcome.proposal_hash,
                outcome.approval_id,
                outcome.status,
                outcome.model_dump_json(),
            ),
        )
        stored = self._connection.execute(
            "SELECT outcome_json FROM mock_execution_events WHERE idempotency_key = ?",
            (outcome.idempotency_key,),
        ).fetchone()
        if stored is None:
            raise IdempotencyConflict("idempotency key already stores a different execution result")
        stored_outcome = _outcome_from_row(stored)
        if stored_outcome.proposal_hash != outcome.proposal_hash or stored_outcome.approval_id != outcome.approval_id:
            raise IdempotencyConflict("idempotency key already stores a different execution context")
        return stored_outcome

    def close(self) -> None:
        with self._lock:
            self._connection.close()


@contextmanager
def open_mock_execution_engine(path: str | Path, campaigns: Iterable[Campaign]) -> Iterator[MockExecutionEngine]:
    database_path = Path(path)
    database_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(database_path), check_same_thread=False)
    engine = MockExecutionEngine(connection, campaigns)
    try:
        yield engine
    finally:
        engine.close()
