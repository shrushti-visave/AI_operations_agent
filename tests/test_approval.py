import sqlite3
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from autonomous_ops.analytics import load_default_analytics
from autonomous_ops.approval import (
    ApproverDirectory,
    HumanApprovalService,
    open_approval_ledger,
)
from autonomous_ops.models import (
    ApprovalDecision,
    BudgetChangeCandidate,
    CampaignAnalysisRequest,
    PolicyQuery,
    PolicyReference,
    Role,
)
from autonomous_ops.policy_catalog import load_default_policy_catalog
from autonomous_ops.proposal_drafting import draft_budget_proposal


NOW = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)


def prepared():
    analytics = load_default_analytics(clock=lambda: NOW)
    analysis = analytics.analyze(CampaignAnalysisRequest(
        campaign_id="NS-US-SEARCH-01",
        window_start=date(2026, 12, 16),
        window_end=date(2026, 12, 22),
    ))
    policy = load_default_policy_catalog().resolve(
        PolicyQuery(market=analysis.market, currency=analysis.currency, as_of=NOW)
    ).policy
    assert policy is not None
    draft = draft_budget_proposal(
        BudgetChangeCandidate(
            campaign_id=analysis.campaign_id,
            proposed_daily_budget=Decimal("1050.00"),
            currency=analysis.currency,
        ),
        analysis,
        load_default_policy_catalog().resolve(
            PolicyQuery(market=analysis.market, currency=analysis.currency, as_of=NOW)
        ),
        now=NOW,
    )
    assert draft.proposal is not None
    return analytics, analysis, policy, draft.proposal, draft.evidence


def service(ledger):
    return HumanApprovalService(
        ApproverDirectory({
            "manager-17": Role.MARKETING_MANAGER,
            "finance-04": Role.FINANCE_APPROVER,
            "analyst-03": Role.ANALYST,
            "viewer-09": Role.VIEWER,
        }),
        ledger,
    )


def test_allowed_human_approval_is_bound_and_survives_reopening_ledger(tmp_path):
    analytics, analysis, policy, proposal, evidence = prepared()
    database = tmp_path / "approvals.sqlite"
    try:
        with open_approval_ledger(database) as ledger:
            result = service(ledger).submit_decision(
                workflow_id="WF-APPROVAL-001", proposal=proposal,
                decision=ApprovalDecision.APPROVE, actor_id="manager-17",
                policy=policy, evidence=evidence, now=NOW,
            )
            assert result.accepted is True
            assert result.status == "approved"
            assert result.approval.proposal_hash == proposal.content_hash()
            assert result.approval.actor_role is Role.MARKETING_MANAGER
            assert service(ledger).approval_is_current(
                proposal, result.approval, policy, evidence=evidence, now=NOW,
            ) is True
            assert ledger.list_for_proposal(proposal.content_hash()) == ((result.approval, result.audit_event),)

        with open_approval_ledger(database) as ledger:
            restored = ledger.get(result.approval.approval_id)
            assert restored is not None
            assert restored[0] == result.approval
            assert restored[1] == result.audit_event
    finally:
        analytics.close()


def test_rejection_is_durably_recorded_but_never_authorizes_execution(tmp_path):
    analytics, _, policy, proposal, evidence = prepared()
    try:
        with open_approval_ledger(tmp_path / "reject.sqlite") as ledger:
            approval_service = service(ledger)
            result = approval_service.submit_decision(
                workflow_id="WF-APPROVAL-002", proposal=proposal,
                decision=ApprovalDecision.REJECT, actor_id="finance-04",
                policy=policy, evidence=evidence, now=NOW,
            )
            assert result.accepted is True
            assert result.status == "rejected"
            assert approval_service.approval_is_current(
                proposal, result.approval, policy, evidence=evidence, now=NOW,
            ) is False
    finally:
        analytics.close()


def test_latest_rejection_invalidates_an_earlier_approval(tmp_path):
    analytics, _, policy, proposal, evidence = prepared()
    try:
        with open_approval_ledger(tmp_path / "revocation.sqlite") as ledger:
            approval_service = service(ledger)
            approved = approval_service.submit_decision(
                workflow_id="WF-APPROVAL-REVOKE-001", proposal=proposal,
                decision=ApprovalDecision.APPROVE, actor_id="manager-17",
                policy=policy, evidence=evidence, now=NOW,
            )
            rejected = approval_service.submit_decision(
                workflow_id="WF-APPROVAL-REVOKE-001", proposal=proposal,
                decision=ApprovalDecision.REJECT, actor_id="finance-04",
                policy=policy, evidence=evidence, now=NOW + timedelta(seconds=1),
            )
            assert rejected.accepted is True
            assert approval_service.approval_is_current(
                proposal, approved.approval, policy, evidence=evidence,
                now=NOW + timedelta(seconds=1),
            ) is False
    finally:
        analytics.close()


def test_unknown_or_non_approver_cannot_create_a_decision_record(tmp_path):
    analytics, _, policy, proposal, evidence = prepared()
    try:
        with open_approval_ledger(tmp_path / "unauthorized.sqlite") as ledger:
            approval_service = service(ledger)
            for actor_id in ("not-registered", "analyst-03", "viewer-09"):
                result = approval_service.submit_decision(
                    workflow_id="WF-APPROVAL-003", proposal=proposal,
                    decision=ApprovalDecision.APPROVE, actor_id=actor_id,
                    policy=policy, evidence=evidence, now=NOW,
                )
                assert result.accepted is False
                assert result.approval is None
            assert ledger.list_for_proposal(proposal.content_hash()) == ()
            assert len(ledger.audit_for_workflow("WF-APPROVAL-003")) == 3
    finally:
        analytics.close()


def test_approval_gate_fails_closed_for_tampering_staleness_and_time_bounds(tmp_path):
    analytics, _, policy, proposal, evidence = prepared()
    try:
        with open_approval_ledger(tmp_path / "gate.sqlite") as ledger:
            approval_service = service(ledger)
            result = approval_service.submit_decision(
                workflow_id="WF-APPROVAL-004", proposal=proposal,
                decision=ApprovalDecision.APPROVE, actor_id="manager-17",
                policy=policy, evidence=evidence, now=NOW,
            )
            approval = result.approval
            changed_proposal = proposal.model_copy(update={"rationale": "edited after approval"})
            assert approval_service.approval_is_current(
                changed_proposal, approval, policy, evidence=evidence, now=NOW,
            ) is False
            assert approval_service.approval_is_current(
                proposal, approval, policy, evidence=(), now=NOW,
            ) is False
            assert approval_service.approval_is_current(
                proposal, approval, policy, evidence=evidence,
                now=NOW + timedelta(hours=25),
            ) is False
            assert approval_service.approval_is_current(
                proposal, approval, policy, evidence=evidence,
                now=NOW - timedelta(seconds=1),
            ) is False
    finally:
        analytics.close()


def test_policy_expiry_invalidates_an_approval_before_approval_ttl(tmp_path):
    analytics, _, policy, proposal, evidence = prepared()
    expiring_policy = policy.model_copy(update={"effective_until": NOW + timedelta(hours=1)})
    updated_proposal = proposal.model_copy(update={
        "policy_refs": (PolicyReference(
            policy_id=expiring_policy.policy_id,
            version=expiring_policy.version,
            source_ref=expiring_policy.source_ref,
            snapshot_hash=expiring_policy.content_hash(),
        ),),
    })
    try:
        with open_approval_ledger(tmp_path / "expiry.sqlite") as ledger:
            approval_service = service(ledger)
            approved = approval_service.submit_decision(
                workflow_id="WF-APPROVAL-EXPIRY-001", proposal=updated_proposal,
                decision=ApprovalDecision.APPROVE, actor_id="manager-17",
                policy=expiring_policy, evidence=evidence, now=NOW,
            )
            assert approved.accepted is True
            assert approval_service.approval_is_current(
                updated_proposal, approved.approval, expiring_policy,
                evidence=evidence, now=NOW + timedelta(hours=2),
            ) is False
    finally:
        analytics.close()


def test_approval_ledger_rejects_update_and_delete(tmp_path):
    analytics, _, policy, proposal, evidence = prepared()
    try:
        with open_approval_ledger(tmp_path / "append-only.sqlite") as ledger:
            result = service(ledger).submit_decision(
                workflow_id="WF-APPROVAL-005", proposal=proposal,
                decision=ApprovalDecision.REJECT, actor_id="manager-17",
                policy=policy, evidence=evidence, now=NOW,
            )
            with pytest.raises(sqlite3.IntegrityError, match="append-only"):
                ledger._connection.execute(
                    "UPDATE approval_events SET actor_id = 'forged' WHERE approval_id = ?",
                    (result.approval.approval_id,),
                )
            with pytest.raises(sqlite3.IntegrityError, match="append-only"):
                ledger._connection.execute(
                    "DELETE FROM approval_events WHERE approval_id = ?",
                    (result.approval.approval_id,),
                )
    finally:
        analytics.close()
