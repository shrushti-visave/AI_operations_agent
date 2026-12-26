"""Demonstrate deterministic policy-gated proposal drafting on synthetic data."""

from datetime import date, datetime, timezone
from decimal import Decimal

from autonomous_ops.analytics import load_default_analytics
from autonomous_ops.models import BudgetChangeCandidate, CampaignAnalysisRequest, PolicyQuery
from autonomous_ops.policy_catalog import load_default_policy_catalog
from autonomous_ops.proposal_drafting import draft_budget_proposal


def main() -> None:
    # Fixed scenario clock keeps this synthetic passing example reproducible.
    # A live workflow must inject its trusted current UTC clock instead.
    now = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
    analytics = load_default_analytics(clock=lambda: now)
    try:
        report = analytics.analyze(CampaignAnalysisRequest(
            campaign_id="NS-US-SEARCH-01",
            window_start=date(2026, 12, 16),
            window_end=date(2026, 12, 22),
        ))
        resolution = load_default_policy_catalog().resolve(PolicyQuery(
            market=report.market,
            currency=report.currency,
            as_of=now,
        ))
        outcome = draft_budget_proposal(
            BudgetChangeCandidate(
                campaign_id=report.campaign_id,
                proposed_daily_budget=Decimal("1050.00"),
                currency=report.currency,
            ),
            report,
            resolution,
            now=now,
        )
        print(outcome.model_dump_json(indent=2))
    finally:
        analytics.close()


if __name__ == "__main__":
    main()
