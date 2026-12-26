from datetime import date, datetime, timezone
from decimal import Decimal
import sqlite3

import pytest

from autonomous_ops.analytics import load_default_analytics, load_synthetic_snapshot
from autonomous_ops.approval import ApproverDirectory, HumanApprovalService, open_approval_ledger
from autonomous_ops.execution import IdempotencyConflict, MockExecutionEngine, open_mock_execution_engine
from autonomous_ops.models import (
    ApprovalDecision,
    BudgetChangeCandidate,
    CampaignAnalysisRequest,
    PolicyQuery,
    Role,
)
from autonomous_ops.policy_catalog import load_default_policy_catalog
from autonomous_ops.proposal_drafting import draft_budget_proposal


NOW = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)


def prepared(target="1050.00"):
    analytics = load_default_analytics(clock=lambda: NOW)
    analysis = analytics.analyze(CampaignAnalysisRequest(
        campaign_id="NS-US-SEARCH-01",
        window_start=date(2026, 12, 16),
        window_end=date(2026, 12, 22),
    ))
    resolution = load_default_policy_catalog().resolve(
        PolicyQuery(market=analysis.market, currency=analysis.currency, as_of=NOW)
    )
    draft = draft_budget_proposal(
        BudgetChangeCandidate(
            campaign_id=analysis.campaign_id,
            proposed_daily_budget=Decimal(target),
            currency=analysis.currency,
        ),
        analysis,
        resolution,
        now=NOW,
    )
    return analytics, analysis, resolution, draft


def approve(ledger, draft, resolution, workflow_id="WF-EXEC-001"):
    assert draft.proposal is not None and resolution.policy is not None
    service = HumanApprovalService(
        ApproverDirectory({"manager-17": Role.MARKETING_MANAGER}), ledger
    )
    result = service.submit_decision(
        workflow_id=workflow_id,
        proposal=draft.proposal,
        decision=ApprovalDecision.APPROVE,
        actor_id="manager-17",
        policy=resolution.policy,
        evidence=draft.evidence,
        now=NOW,
    )
    assert result.accepted is True
    return service, result.approval


def campaigns():
    return load_synthetic_snapshot("data/synthetic")[0]


def execute(engine, service, approval, analysis, resolution, draft, key="IDEM-001"):
    return engine.execute_approved_proposal(
        idempotency_key=key,
        workflow_id="WF-EXEC-001",
        proposal=draft.proposal,
        approval=approval,
        analysis=analysis,
        resolution=resolution,
        evidence=draft.evidence,
        approval_service=service,
        now=NOW,
    )


def test_valid_approval_updates_only_mock_state_and_verifies_read_back(tmp_path):
    analytics, analysis, resolution, draft = prepared()
    try:
        with open_approval_ledger(tmp_path / "approval.sqlite") as approval_ledger:
            approval_service, approval = approve(approval_ledger, draft, resolution)
            with open_mock_execution_engine(tmp_path / "mock.sqlite", campaigns()) as engine:
                result = execute(engine, approval_service, approval, analysis, resolution, draft)
                assert result.status == "executed_verified"
                assert result.verified is True
                assert result.before_daily_budget == Decimal("1000.00")
                assert result.after_daily_budget == Decimal("1050.00")
                assert engine.get_campaign_state(analysis.campaign_id) == ("USD", Decimal("1050.00"), 1)
                details = {item.key: item.value for item in result.audit_event.details}
                assert details["before_daily_budget"] == "1000.00"
                assert details["after_daily_budget"] == "1050.00"
    finally:
        analytics.close()


def test_retry_with_same_idempotency_key_returns_same_result_and_one_write(tmp_path):
    analytics, analysis, resolution, draft = prepared()
    try:
        with open_approval_ledger(tmp_path / "approval.sqlite") as approval_ledger:
            approval_service, approval = approve(approval_ledger, draft, resolution)
            with open_mock_execution_engine(tmp_path / "mock.sqlite", campaigns()) as engine:
                first = execute(engine, approval_service, approval, analysis, resolution, draft)
                second = execute(engine, approval_service, approval, analysis, resolution, draft)
                assert first == second
                assert engine.get_campaign_state(analysis.campaign_id) == ("USD", Decimal("1050.00"), 1)
            with open_mock_execution_engine(tmp_path / "mock.sqlite", campaigns()) as reopened:
                assert reopened.get_campaign_state(analysis.campaign_id) == ("USD", Decimal("1050.00"), 1)
                assert reopened.get_execution("IDEM-001") == first
    finally:
        analytics.close()


def test_idempotency_key_cannot_be_reused_for_a_different_proposal(tmp_path):
    analytics, analysis, resolution, first_draft = prepared("1050.00")
    second_analytics, _, second_resolution, second_draft = prepared("1040.00")
    try:
        with open_approval_ledger(tmp_path / "approval.sqlite") as approval_ledger:
            approval_service, first_approval = approve(approval_ledger, first_draft, resolution)
            _, second_approval = approve(approval_ledger, second_draft, second_resolution)
            with open_mock_execution_engine(tmp_path / "mock.sqlite", campaigns()) as engine:
                execute(engine, approval_service, first_approval, analysis, resolution, first_draft, "IDEM-SHARED")
                with pytest.raises(IdempotencyConflict):
                    execute(engine, approval_service, second_approval, analysis, second_resolution,
                            second_draft, "IDEM-SHARED")
    finally:
        analytics.close()
        second_analytics.close()


def test_later_rejection_blocks_execution_and_preserves_budget(tmp_path):
    analytics, analysis, resolution, draft = prepared()
    try:
        with open_approval_ledger(tmp_path / "approval.sqlite") as approval_ledger:
            approval_service, approval = approve(approval_ledger, draft, resolution)
            approval_service.submit_decision(
                workflow_id="WF-EXEC-001", proposal=draft.proposal,
                decision=ApprovalDecision.REJECT, actor_id="manager-17",
                policy=resolution.policy, evidence=draft.evidence,
                now=NOW.replace(second=1),
            )
            with open_mock_execution_engine(tmp_path / "mock.sqlite", campaigns()) as engine:
                result = execute(engine, approval_service, approval, analysis, resolution, draft)
                assert result.status == "blocked_approval"
                assert result.verified is False
                assert engine.get_campaign_state(analysis.campaign_id) == ("USD", Decimal("1000.00"), 0)
    finally:
        analytics.close()


def test_tampered_approval_record_blocks_without_state_change(tmp_path):
    analytics, analysis, resolution, draft = prepared()
    try:
        with open_approval_ledger(tmp_path / "approval.sqlite") as approval_ledger:
            approval_service, approval = approve(approval_ledger, draft, resolution)
            forged = approval.model_copy(update={"proposal_hash": "0" * 64})
            with open_mock_execution_engine(tmp_path / "mock.sqlite", campaigns()) as engine:
                result = execute(engine, approval_service, forged, analysis, resolution, draft)
                assert result.status == "blocked_approval"
                assert engine.get_campaign_state(analysis.campaign_id) == ("USD", Decimal("1000.00"), 0)
    finally:
        analytics.close()


def test_mock_campaign_state_conflict_blocks_even_with_a_valid_approval(tmp_path):
    analytics, analysis, resolution, draft = prepared("1080.00")
    try:
        with open_approval_ledger(tmp_path / "approval.sqlite") as approval_ledger:
            approval_service, approval = approve(approval_ledger, draft, resolution)
            with open_mock_execution_engine(tmp_path / "mock.sqlite", campaigns()) as engine:
                with engine._connection:
                    engine._connection.execute(
                        "UPDATE mock_campaign_state SET daily_budget = '1050.00' WHERE campaign_id = ?",
                        (analysis.campaign_id,),
                    )
                result = execute(engine, approval_service, approval, analysis, resolution, draft)
                assert result.status == "blocked_state_conflict"
                assert engine.get_campaign_state(analysis.campaign_id) == ("USD", Decimal("1050.00"), 0)
    finally:
        analytics.close()


def test_verification_mismatch_is_reported_and_audited(tmp_path):
    class IncorrectReadbackEngine(MockExecutionEngine):
        def _read_back_budget(self, campaign_id):
            return super()._read_back_budget(campaign_id) + Decimal("0.01")

    analytics, analysis, resolution, draft = prepared()
    try:
        with open_approval_ledger(tmp_path / "approval.sqlite") as approval_ledger:
            approval_service, approval = approve(approval_ledger, draft, resolution)
            connection = sqlite3.connect(str(tmp_path / "incorrect.sqlite"), check_same_thread=False)
            engine = IncorrectReadbackEngine(connection, campaigns())
            try:
                result = execute(engine, approval_service, approval, analysis, resolution, draft)
                assert result.status == "verification_failed"
                assert result.verified is False
                assert result.before_daily_budget == Decimal("1000.00")
                assert result.after_daily_budget == Decimal("1050.01")
                assert engine.get_campaign_state(analysis.campaign_id) == ("USD", Decimal("1050.00"), 1)
            finally:
                engine.close()
    finally:
        analytics.close()
