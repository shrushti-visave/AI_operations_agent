"""Deterministic validation of a candidate budget target against retrieved policy."""

from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP

from autonomous_ops.analytics import CampaignAnalytics
from autonomous_ops.models import (
    BudgetChangeCandidate,
    PolicyResolution,
    PolicyResolutionStatus,
    PolicyValidationReport,
    PolicyValidationStatus,
)


def validate_budget_change(
    candidate: BudgetChangeCandidate,
    analysis: CampaignAnalytics,
    resolution: PolicyResolution,
    *,
    now: datetime,
) -> PolicyValidationReport:
    """Check data lineage, active policy, sample size, change cap, and budget cap.

    This function only decides whether a proposal may be drafted. A PASS is not
    human approval and does not authorize execution.
    """
    if candidate.campaign_id != analysis.campaign_id:
        return PolicyValidationReport(
            campaign_id=candidate.campaign_id,
            status=PolicyValidationStatus.ESCALATE,
            reasons=("campaign_evidence_mismatch",),
        )
    if now.tzinfo is None or now.utcoffset() is None:
        return PolicyValidationReport(
            campaign_id=candidate.campaign_id,
            status=PolicyValidationStatus.ESCALATE,
            reasons=("invalid_policy_validation_time",),
            policy_sources=resolution.sources,
        )

    if resolution.status is PolicyResolutionStatus.CONFLICT:
        return PolicyValidationReport(
            campaign_id=candidate.campaign_id,
            status=PolicyValidationStatus.ESCALATE,
            reasons=("conflicting_applicable_policies",),
            policy_sources=resolution.sources,
        )
    if resolution.status is PolicyResolutionStatus.NO_MATCH or resolution.policy is None:
        return PolicyValidationReport(
            campaign_id=candidate.campaign_id,
            status=PolicyValidationStatus.ESCALATE,
            reasons=("no_applicable_policy",),
        )

    policy = resolution.policy
    now_utc = now.astimezone(timezone.utc)
    policy_active_now = (
        now_utc >= policy.effective_from.astimezone(timezone.utc)
        and (policy.effective_until is None or now_utc < policy.effective_until.astimezone(timezone.utc))
    )
    active_source_is_bound = any(
        reference.policy_id == policy.policy_id
        and reference.version == policy.version
        and reference.source_ref == policy.source_ref
        and reference.snapshot_hash == policy.content_hash()
        for reference in resolution.sources
    )
    if not active_source_is_bound:
        return PolicyValidationReport(
            campaign_id=candidate.campaign_id,
            status=PolicyValidationStatus.ESCALATE,
            reasons=("policy_source_hash_mismatch",),
            policy_sources=resolution.sources,
        )
    if (
        not policy_active_now
        or resolution.query.as_of.astimezone(timezone.utc) != now_utc
        or resolution.query.market != analysis.market
        or resolution.query.market not in policy.markets
        or resolution.query.currency != analysis.currency
        or candidate.currency != analysis.currency
        or policy.currency != analysis.currency
    ):
        return PolicyValidationReport(
            campaign_id=candidate.campaign_id,
            status=PolicyValidationStatus.ESCALATE,
            reasons=("policy_scope_mismatch",),
            policy_sources=resolution.sources,
        )

    escalation_reasons: list[str] = []
    rejection_reasons: list[str] = []
    if analysis.stale_after_hours != policy.max_data_age_hours:
        escalation_reasons.append("freshness_policy_mismatch")
    if analysis.is_stale:
        escalation_reasons.append("campaign_data_stale")
    if analysis.conversions < policy.minimum_conversions:
        escalation_reasons.append("insufficient_conversion_sample")

    current = analysis.current_daily_budget
    if candidate.proposed_daily_budget == current:
        rejection_reasons.append("budget_unchanged")
    percent_change = (abs(candidate.proposed_daily_budget - current) / current) * Decimal("100")
    displayed_percent = percent_change.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if percent_change > policy.max_change_percent:
        rejection_reasons.append("change_exceeds_policy_limit")
    if candidate.proposed_daily_budget > policy.max_daily_budget:
        rejection_reasons.append("budget_exceeds_policy_cap")

    reasons = tuple(escalation_reasons + rejection_reasons)
    if escalation_reasons:
        status = PolicyValidationStatus.ESCALATE
    elif rejection_reasons:
        status = PolicyValidationStatus.REJECT
    else:
        status = PolicyValidationStatus.PASS
    return PolicyValidationReport(
        campaign_id=candidate.campaign_id,
        status=status,
        reasons=reasons,
        policy_sources=resolution.sources,
        change_percent=displayed_percent,
        requires_human_approval=True,
    )
