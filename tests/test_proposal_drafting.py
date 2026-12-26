from datetime import date, datetime, timezone
from decimal import Decimal

from autonomous_ops.analytics import load_default_analytics
from autonomous_ops.models import (
    BudgetChangeCandidate,
    CampaignAnalysisRequest,
    PolicyQuery,
    PolicyValidationStatus,
)
from autonomous_ops.policy_catalog import load_default_policy_catalog
from autonomous_ops.proposal_drafting import draft_budget_proposal


NOW = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)


def setup():
    analytics = load_default_analytics(clock=lambda: NOW)
    report = analytics.analyze(CampaignAnalysisRequest(
        campaign_id="NS-US-SEARCH-01",
        window_start=date(2026, 12, 16),
        window_end=date(2026, 12, 22),
    ))
    policy = load_default_policy_catalog().resolve(
        PolicyQuery(market=report.market, currency=report.currency, as_of=NOW)
    )
    return analytics, report, policy


def test_valid_target_produces_deterministic_evidence_bound_draft():
    analytics, report, resolution = setup()
    candidate = BudgetChangeCandidate(
        campaign_id=report.campaign_id,
        proposed_daily_budget=Decimal("1050.00"),
        currency=report.currency,
    )
    try:
        first = draft_budget_proposal(candidate, report, resolution, now=NOW)
        second = draft_budget_proposal(candidate, report, resolution, now=NOW)
        assert first.validation.status is PolicyValidationStatus.PASS
        assert first.proposal is not None
        assert first.proposal == second.proposal
        assert first.proposal.content_hash() == second.proposal.content_hash()
        assert first.proposal.evidence_refs[0].snapshot_hash == first.evidence[0].content_hash()
        assert first.proposal.policy_refs == resolution.sources
        assert "89 conversions" in first.proposal.rationale
        assert "still requires valid human approval" in first.proposal.rationale
    finally:
        analytics.close()


def test_policy_rejection_returns_no_executable_proposal():
    analytics, report, resolution = setup()
    candidate = BudgetChangeCandidate(
        campaign_id=report.campaign_id,
        proposed_daily_budget=Decimal("1100.00"),
        currency=report.currency,
    )
    try:
        outcome = draft_budget_proposal(candidate, report, resolution, now=NOW)
        assert outcome.validation.status is PolicyValidationStatus.REJECT
        assert "change_exceeds_policy_limit" in outcome.validation.reasons
        assert outcome.proposal is None
    finally:
        analytics.close()


def test_campaign_mismatch_or_insufficient_evidence_escalates_without_draft():
    analytics, report, resolution = setup()
    candidate = BudgetChangeCandidate(
        campaign_id="NS-US-SOCIAL-02",
        proposed_daily_budget=Decimal("1050.00"),
        currency=report.currency,
    )
    try:
        outcome = draft_budget_proposal(candidate, report, resolution, now=NOW)
        assert outcome.validation.status is PolicyValidationStatus.ESCALATE
        assert outcome.proposal is None
    finally:
        analytics.close()
