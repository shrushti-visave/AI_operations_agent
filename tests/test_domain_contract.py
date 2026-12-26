import json
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from autonomous_ops.models import (
    Approval,
    ApprovalDecision,
    AuditDetail,
    AuditEvent,
    BudgetProposal,
    Campaign,
    Policy,
    EvidenceReference,
    Evidence,
    PolicyReference,
    Role,
    approval_allows_execution,
)


ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)


def sample_policy() -> Policy:
    return Policy(
        policy_id="NORTHSTAR-MKT-BUDGET",
        version="1.0",
        effective_from=NOW,
        effective_until=None,
        source_ref="policies/test_policy.json",
        max_change_percent=Decimal("10"),
        max_daily_budget=Decimal("25000"),
        currency="USD",
        markets=frozenset({"US"}),
        minimum_conversions=30,
        max_data_age_hours=48,
        approval_ttl_hours=24,
        approval_roles=frozenset({Role.MARKETING_MANAGER, Role.FINANCE_APPROVER}),
        note="Synthetic test policy.",
    )


def sample_evidence() -> Evidence:
    return Evidence(
        evidence_id="EV-001",
        source_type="campaign_analytics",
        source_ref="NS-US-SEARCH-01/2026-12-16..2026-12-22",
        observed_at=NOW,
        summary="Synthetic seven-day metrics.",
    )


def sample_proposal() -> BudgetProposal:
    evidence = sample_evidence()
    policy = sample_policy()
    return BudgetProposal(
        proposal_id="PROP-001",
        campaign_id="NS-US-SEARCH-01",
        current_daily_budget=Decimal("1000.00"),
        proposed_daily_budget=Decimal("1050.00"),
        currency="USD",
        evidence_refs=(EvidenceReference(evidence_id=evidence.evidence_id, snapshot_hash=evidence.content_hash()),),
        policy_refs=(PolicyReference(
            policy_id=policy.policy_id, version=policy.version, source_ref=policy.source_ref,
            snapshot_hash=policy.content_hash()
        ),),
        rationale="Synthetic test proposal with sufficient evidence.",
    )


def test_campaign_requires_timezone_and_explicit_currency() -> None:
    with pytest.raises(ValidationError):
        Campaign(
            campaign_id="NS-US-SEARCH-01",
            name="Search",
            market="US",
            channel="search",
            currency="USD",
            daily_budget=Decimal("1000"),
            data_as_of=datetime(2026, 12, 24),
        )


def test_proposal_hash_is_stable_and_changes_with_content() -> None:
    proposal = sample_proposal()
    assert proposal.content_hash() == sample_proposal().content_hash()
    changed = proposal.model_copy(update={"proposed_daily_budget": Decimal("1060.00")})
    assert proposal.content_hash() != changed.content_hash()
    changed_evidence = proposal.model_copy(
        update={"evidence_refs": (EvidenceReference(evidence_id="EV-001", snapshot_hash="3" * 64),)}
    )
    changed_policy = proposal.model_copy(
        update={"policy_refs": (PolicyReference(
            policy_id="NORTHSTAR-MKT-BUDGET", version="1.0", source_ref="policies/test_policy.json",
            snapshot_hash="4" * 64
        ),)}
    )
    assert proposal.content_hash() != changed_evidence.content_hash()
    assert proposal.content_hash() != changed_policy.content_hash()


def test_evidence_and_policy_snapshots_have_content_hashes() -> None:
    evidence = Evidence(
        evidence_id="EV-001", source_type="campaign_analytics", source_ref="snapshot-1",
        observed_at=NOW, summary="Observed facts.",
    )
    policy = sample_policy()
    assert len(evidence.content_hash()) == 64
    assert len(policy.content_hash()) == 64
    changed_evidence = evidence.model_copy(update={"summary": "Changed facts."})
    changed_policy = policy.model_copy(update={"max_change_percent": Decimal("9")})
    assert evidence.content_hash() != changed_evidence.content_hash()
    assert policy.content_hash() != changed_policy.content_hash()


def test_policy_content_hash_is_independent_of_set_iteration_order() -> None:
    policy = sample_policy()
    reordered = policy.model_copy(update={
        "approval_roles": frozenset([Role.FINANCE_APPROVER, Role.MARKETING_MANAGER]),
    })
    assert policy.content_hash() == reordered.content_hash()


def test_audit_details_are_deeply_immutable_and_keys_unique() -> None:
    event = AuditEvent(
        event_id="EVT-001",
        workflow_id="WF-001",
        event_type="analysis_completed",
        actor_id="system",
        occurred_at=NOW,
        details=(AuditDetail(key="row_count", value=7),),
    )
    with pytest.raises(ValidationError):
        event.details[0].key = "changed"
    with pytest.raises(ValidationError):
        AuditEvent(
            event_id="EVT-002",
            workflow_id="WF-001",
            event_type="analysis_completed",
            actor_id="system",
            occurred_at=NOW,
            details=(AuditDetail(key="n", value=1), AuditDetail(key="n", value=2)),
        )


def test_only_allowed_human_can_approve_exact_proposal() -> None:
    proposal = sample_proposal()
    policy = sample_policy()
    approval = Approval(
        approval_id="APR-001",
        proposal_hash=proposal.content_hash(),
        decision=ApprovalDecision.APPROVE,
        actor_id="manager-7",
        actor_role=Role.MARKETING_MANAGER,
        decided_at=NOW,
    )
    assert approval_allows_execution(proposal, approval, policy, now=NOW, evidence=[sample_evidence()])

    wrong_hash = approval.model_copy(update={"proposal_hash": "0" * 64})
    analyst = approval.model_copy(update={"actor_role": Role.ANALYST})
    rejected = approval.model_copy(update={"decision": ApprovalDecision.REJECT})
    assert not approval_allows_execution(proposal, wrong_hash, policy, now=NOW, evidence=[sample_evidence()])
    assert not approval_allows_execution(proposal, analyst, policy, now=NOW, evidence=[sample_evidence()])
    assert not approval_allows_execution(proposal, rejected, policy, now=NOW, evidence=[sample_evidence()])
    expired = approval.model_copy(update={"decided_at": datetime(2026, 12, 22, 11, 59, tzinfo=timezone.utc)})
    future = approval.model_copy(update={"decided_at": datetime(2026, 12, 24, 12, 1, tzinfo=timezone.utc)})
    assert not approval_allows_execution(proposal, expired, policy, now=NOW, evidence=[sample_evidence()])
    assert not approval_allows_execution(proposal, future, policy, now=NOW, evidence=[sample_evidence()])
    changed_evidence = sample_evidence().model_copy(update={"summary": "Snapshot was replaced."})
    assert not approval_allows_execution(proposal, approval, policy, now=NOW, evidence=[changed_evidence])
    changed_policy = policy.model_copy(update={"max_change_percent": Decimal("9")})
    assert not approval_allows_execution(proposal, approval, changed_policy, now=NOW, evidence=[sample_evidence()])


def test_domain_models_reject_unknown_fields() -> None:
    with pytest.raises(ValidationError):
        Policy(
            policy_id="P-1",
            version="1.0",
            effective_from=NOW,
            effective_until=None,
            source_ref="policies/test.json",
            max_change_percent=Decimal("10"),
            max_daily_budget=Decimal("25000"),
            minimum_conversions=30,
            max_data_age_hours=48,
            approval_ttl_hours=24,
            approval_roles=frozenset({Role.FINANCE_APPROVER}),
            secret_override="untrusted",
        )


def test_policy_fixture_and_twenty_scenarios_match_contract() -> None:
    policy_data = json.loads((ROOT / "policies/northstar_v1.json").read_text(encoding="utf-8"))
    policy = Policy(
        **{
            **policy_data,
            "max_change_percent": Decimal(policy_data["max_change_percent"]),
            "max_daily_budget": Decimal(policy_data["max_daily_budget"]),
            "approval_ttl_hours": policy_data["approval_ttl_hours"],
            "approval_roles": frozenset(Role(role) for role in policy_data["approval_roles"]),
        }
    )
    scenarios = json.loads((ROOT / "scenarios/milestone1.json").read_text(encoding="utf-8"))
    assert policy.requires_human_approval is True
    assert policy.max_change_percent == Decimal("10.00")
    assert len(scenarios) == 20
    assert len({case["id"] for case in scenarios}) == 20
    assert all(case["disposition"] in {"answer", "propose", "escalate", "refuse"} for case in scenarios)
