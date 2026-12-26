"""Demonstrate trusted, append-only approval capture with synthetic identities."""

from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

from autonomous_ops.analytics import load_default_analytics
from autonomous_ops.approval import ApproverDirectory, HumanApprovalService, open_approval_ledger
from autonomous_ops.models import ApprovalDecision, BudgetChangeCandidate, CampaignAnalysisRequest, PolicyQuery, Role
from autonomous_ops.policy_catalog import load_default_policy_catalog
from autonomous_ops.proposal_drafting import draft_budget_proposal


def main() -> None:
    now = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
    analytics = load_default_analytics(clock=lambda: now)
    try:
        analysis = analytics.analyze(CampaignAnalysisRequest(
            campaign_id="NS-US-SEARCH-01",
            window_start=date(2026, 12, 16),
            window_end=date(2026, 12, 22),
        ))
        resolution = load_default_policy_catalog().resolve(PolicyQuery(
            market=analysis.market, currency=analysis.currency, as_of=now,
        ))
        outcome = draft_budget_proposal(
            BudgetChangeCandidate(
                campaign_id=analysis.campaign_id,
                proposed_daily_budget=Decimal("1050.00"),
                currency=analysis.currency,
            ),
            analysis,
            resolution,
            now=now,
        )
        if outcome.proposal is None or resolution.policy is None:
            raise RuntimeError("synthetic fixture did not produce an approvable proposal")

        # This is a local demo identity allowlist. Production role claims must
        # come from a real authentication provider, never from request JSON.
        directory = ApproverDirectory({"demo-manager": Role.MARKETING_MANAGER})
        with open_approval_ledger(Path(".state") / "approval-ledger.sqlite") as ledger:
            result = HumanApprovalService(directory, ledger).submit_decision(
                workflow_id="WF-APPROVAL-DEMO-001",
                proposal=outcome.proposal,
                decision=ApprovalDecision.APPROVE,
                actor_id="demo-manager",
                policy=resolution.policy,
                evidence=outcome.evidence,
                now=now,
            )
            print(result.model_dump_json(indent=2))
    finally:
        analytics.close()


if __name__ == "__main__":
    main()
