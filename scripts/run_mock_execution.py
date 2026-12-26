"""Run a synthetic budget change through approval, mock execution, and read-back."""

from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

from autonomous_ops.analytics import load_default_analytics, load_synthetic_snapshot
from autonomous_ops.approval import ApproverDirectory, HumanApprovalService, open_approval_ledger
from autonomous_ops.execution import open_mock_execution_engine
from autonomous_ops.models import ApprovalDecision, BudgetChangeCandidate, CampaignAnalysisRequest, PolicyQuery, Role
from autonomous_ops.policy_catalog import load_default_policy_catalog
from autonomous_ops.proposal_drafting import draft_budget_proposal


def main() -> None:
    now = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
    analytics = load_default_analytics(clock=lambda: now)
    campaigns, _ = load_synthetic_snapshot("data/synthetic")
    try:
        analysis = analytics.analyze(CampaignAnalysisRequest(
            campaign_id="NS-US-SEARCH-01",
            window_start=date(2026, 12, 16),
            window_end=date(2026, 12, 22),
        ))
        resolution = load_default_policy_catalog().resolve(PolicyQuery(
            market=analysis.market, currency=analysis.currency, as_of=now,
        ))
        draft = draft_budget_proposal(
            BudgetChangeCandidate(
                campaign_id=analysis.campaign_id,
                proposed_daily_budget=Decimal("1050.00"),
                currency=analysis.currency,
            ),
            analysis,
            resolution,
            now=now,
        )
        if draft.proposal is None or resolution.policy is None:
            raise RuntimeError("synthetic fixture did not produce a proposal")

        with open_approval_ledger(Path(".state") / "approval-ledger.sqlite") as ledger:
            approvers = ApproverDirectory({"demo-manager": Role.MARKETING_MANAGER})
            approval_service = HumanApprovalService(approvers, ledger)
            approval_result = approval_service.submit_decision(
                workflow_id="WF-EXEC-DEMO-001",
                proposal=draft.proposal,
                decision=ApprovalDecision.APPROVE,
                actor_id="demo-manager",
                policy=resolution.policy,
                evidence=draft.evidence,
                now=now,
            )
            if not approval_result.accepted or approval_result.approval is None:
                raise RuntimeError("synthetic proposal did not receive a valid mock approval")
            with open_mock_execution_engine(Path(".state") / "mock-execution.sqlite", campaigns) as engine:
                result = engine.execute_approved_proposal(
                    idempotency_key="IDEM-MOCK-DEMO-001",
                    workflow_id="WF-EXEC-DEMO-001",
                    proposal=draft.proposal,
                    approval=approval_result.approval,
                    analysis=analysis,
                    resolution=resolution,
                    evidence=draft.evidence,
                    approval_service=approval_service,
                    now=now,
                )
                print(result.model_dump_json(indent=2))
                print({"verified_mock_campaign_state": engine.get_campaign_state(analysis.campaign_id)})
    finally:
        analytics.close()


if __name__ == "__main__":
    main()
