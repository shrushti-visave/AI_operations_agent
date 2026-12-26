from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from autonomous_ops.analytics import load_default_analytics
from autonomous_ops.models import (
    BudgetChangeCandidate,
    CampaignAnalysisRequest,
    PolicyQuery,
    PolicyReference,
    PolicyResolution,
    PolicyResolutionStatus,
    PolicyValidationStatus,
)
from autonomous_ops.policy_catalog import load_default_policy_catalog
from autonomous_ops.policy_validation import validate_budget_change


NOW = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)


def setup_analysis(*, data_as_of_now=NOW, campaign_id="NS-US-SEARCH-01"):
    analytics = load_default_analytics(clock=lambda: data_as_of_now)
    report = analytics.analyze(CampaignAnalysisRequest(
        campaign_id=campaign_id,
        window_start=date(2026, 12, 16),
        window_end=date(2026, 12, 22),
    ))
    resolution = load_default_policy_catalog().resolve(
        PolicyQuery(market=report.market, currency=report.currency, as_of=NOW)
    )
    return analytics, report, resolution


def candidate(report, target="1050.00", currency="USD"):
    return BudgetChangeCandidate(
        campaign_id=report.campaign_id,
        proposed_daily_budget=Decimal(target),
        currency=currency,
    )


def test_valid_target_passes_with_policy_source_and_approval_still_required():
    analytics, report, resolution = setup_analysis()
    try:
        result = validate_budget_change(candidate(report), report, resolution, now=NOW)
        assert result.status is PolicyValidationStatus.PASS
        assert result.reasons == ()
        assert result.change_percent == Decimal("5.00")
        assert result.requires_human_approval is True
        assert result.policy_sources == resolution.sources
        assert result.policy_sources[0].version == "1.1"
    finally:
        analytics.close()


@pytest.mark.parametrize(
    ("target", "expected_reason"),
    [("1100.00", "change_exceeds_policy_limit"), ("26000.00", "budget_exceeds_policy_cap")],
)
def test_budget_and_percent_limits_reject_candidates(target, expected_reason):
    analytics, report, resolution = setup_analysis()
    try:
        result = validate_budget_change(candidate(report, target), report, resolution, now=NOW)
        assert result.status is PolicyValidationStatus.REJECT
        assert expected_reason in result.reasons
    finally:
        analytics.close()


def test_exact_change_limit_passes():
    analytics, report, resolution = setup_analysis()
    try:
        result = validate_budget_change(candidate(report, "1080.00"), report, resolution, now=NOW)
        assert result.status is PolicyValidationStatus.PASS
        assert result.change_percent == Decimal("8.00")
        unchanged = validate_budget_change(candidate(report, "1000.00"), report, resolution, now=NOW)
        assert unchanged.status is PolicyValidationStatus.REJECT
        assert unchanged.reasons == ("budget_unchanged",)
    finally:
        analytics.close()


def test_stale_data_or_insufficient_sample_escalates():
    analytics, report, resolution = setup_analysis(data_as_of_now=datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc))
    try:
        result = validate_budget_change(candidate(report), report, resolution, now=NOW)
        assert result.status is PolicyValidationStatus.ESCALATE
        assert "campaign_data_stale" in result.reasons
    finally:
        analytics.close()

    analytics, report, resolution = setup_analysis()
    try:
        insufficient = report.model_copy(update={"conversions": 29})
        result = validate_budget_change(candidate(insufficient), insufficient, resolution, now=NOW)
        assert result.status is PolicyValidationStatus.ESCALATE
        assert result.reasons == ("insufficient_conversion_sample",)
    finally:
        analytics.close()


def test_conflict_missing_policy_scope_or_wrong_evidence_escalates():
    analytics, report, resolution = setup_analysis()
    try:
        conflict = PolicyResolution(
            status=PolicyResolutionStatus.CONFLICT,
            query=resolution.query,
            sources=resolution.sources + (resolution.sources[0].model_copy(update={"version": "2.0"}),),
        )
        conflict_result = validate_budget_change(candidate(report), report, conflict, now=NOW)
        assert conflict_result.status is PolicyValidationStatus.ESCALATE
        assert conflict_result.reasons == ("conflicting_applicable_policies",)

        no_policy = PolicyResolution(status=PolicyResolutionStatus.NO_MATCH, query=resolution.query)
        no_policy_result = validate_budget_change(candidate(report), report, no_policy, now=NOW)
        assert no_policy_result.reasons == ("no_applicable_policy",)

        wrong_scope = load_default_policy_catalog().resolve(
            PolicyQuery(market="UK", currency="GBP", as_of=NOW)
        )
        scope_result = validate_budget_change(candidate(report), report, wrong_scope, now=NOW)
        assert scope_result.reasons == ("policy_scope_mismatch",)
    finally:
        analytics.close()


def test_evidence_identity_and_policy_source_hash_are_checked():
    analytics, report, resolution = setup_analysis()
    try:
        mismatched = candidate(report).model_copy(update={"campaign_id": "NS-US-SOCIAL-02"})
        result = validate_budget_change(mismatched, report, resolution, now=NOW)
        assert result.reasons == ("campaign_evidence_mismatch",)

        bad_source = resolution.model_copy(update={
            "sources": (PolicyReference(
                policy_id=resolution.policy.policy_id,
                version=resolution.policy.version,
                source_ref=resolution.policy.source_ref,
                snapshot_hash="0" * 64,
            ),),
        })
        result = validate_budget_change(candidate(report), report, bad_source, now=NOW)
        assert result.reasons == ("policy_source_hash_mismatch",)

        wrong_freshness_contract = report.model_copy(update={"stale_after_hours": 24})
        result = validate_budget_change(candidate(wrong_freshness_contract), wrong_freshness_contract,
                                        resolution, now=NOW)
        assert result.status is PolicyValidationStatus.ESCALATE
        assert result.reasons == ("freshness_policy_mismatch",)
    finally:
        analytics.close()
