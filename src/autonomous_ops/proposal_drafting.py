"""Deterministic evidence-bound draft generation; never authorizes execution."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pydantic import model_validator

from autonomous_ops.analytics import CampaignAnalytics
from autonomous_ops.models import (
    BudgetChangeCandidate,
    BudgetProposal,
    Evidence,
    EvidenceReference,
    PolicyReference,
    PolicyResolution,
    PolicyValidationReport,
    PolicyValidationStatus,
    StrictModel,
)
from autonomous_ops.policy_validation import validate_budget_change


class ProposalDraftOutcome(StrictModel):
    """Result of deterministic validation and optional proposal drafting."""

    validation: PolicyValidationReport
    evidence: tuple[Evidence, ...] = ()
    proposal: BudgetProposal | None = None

    @model_validator(mode="after")
    def validate_consistency(self) -> "ProposalDraftOutcome":
        if self.validation.status is PolicyValidationStatus.PASS and self.proposal is None:
            raise ValueError("passing validation must produce a proposal")
        if self.validation.status is not PolicyValidationStatus.PASS and self.proposal is not None:
            raise ValueError("non-passing validation cannot produce a proposal")
        return self


def _stable_id(prefix: str, value: object) -> str:
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return f"{prefix}-{hashlib.sha256(canonical.encode('utf-8')).hexdigest()[:20]}"


def _evidence_for(analysis: CampaignAnalytics) -> Evidence:
    payload = {
        "campaign_id": analysis.campaign_id,
        "window_start": analysis.window_start.isoformat(),
        "window_end": analysis.window_end.isoformat(),
        "data_as_of": analysis.data_as_of.isoformat(),
        "snapshot_hash": analysis.snapshot_hash,
    }
    source_ref = (
        f"synthetic://campaign/{analysis.campaign_id}/daily-performance"
        f"?from={analysis.window_start.isoformat()}&to={analysis.window_end.isoformat()}"
    )
    summary = (
        f"Observed {analysis.source_record_count} daily records from {analysis.window_start} through "
        f"{analysis.window_end}: spend {analysis.spend} {analysis.currency}, revenue "
        f"{analysis.revenue} {analysis.currency}, conversions {analysis.conversions}, "
        f"ROAS {analysis.roas if analysis.roas is not None else 'undefined'}. "
        f"Data timestamp {analysis.data_as_of.isoformat()}; analytics snapshot {analysis.snapshot_hash}."
    )
    return Evidence(
        evidence_id=_stable_id("EVD", payload),
        source_type="synthetic_campaign_analytics",
        source_ref=source_ref,
        observed_at=analysis.data_as_of,
        summary=summary,
    )


def draft_budget_proposal(
    candidate: BudgetChangeCandidate,
    analysis: CampaignAnalytics,
    resolution: PolicyResolution,
    *,
    now: datetime,
) -> ProposalDraftOutcome:
    """Validate a requested target and draft an immutable, evidence-bound proposal.

    A draft is never approval. Only a passing deterministic validation produces a
    proposal; execution authorization is deliberately outside this module.
    """
    validation = validate_budget_change(candidate, analysis, resolution, now=now)
    evidence = _evidence_for(analysis)
    if validation.status is not PolicyValidationStatus.PASS:
        return ProposalDraftOutcome(validation=validation, evidence=(evidence,))

    assert resolution.policy is not None
    change_percent = validation.change_percent
    assert change_percent is not None
    direction = "increase" if candidate.proposed_daily_budget > analysis.current_daily_budget else "decrease"
    rationale = (
        f"Requested {direction} from {analysis.current_daily_budget} to "
        f"{candidate.proposed_daily_budget} {analysis.currency} per day "
        f"({change_percent}% change). The {analysis.window_start} to {analysis.window_end} "
        f"analysis observed {analysis.conversions} conversions, spend {analysis.spend} "
        f"{analysis.currency}, revenue {analysis.revenue} {analysis.currency}, and ROAS "
        f"{analysis.roas if analysis.roas is not None else 'undefined'}. Deterministic policy "
        f"validation passed under {resolution.policy.policy_id}@{resolution.policy.version}; "
        "this draft still requires valid human approval before mock execution."
    )
    evidence_ref = EvidenceReference(
        evidence_id=evidence.evidence_id,
        snapshot_hash=evidence.content_hash(),
    )
    policy_refs = tuple(resolution.sources)
    proposal_payload = {
        "campaign_id": candidate.campaign_id,
        "current_daily_budget": str(analysis.current_daily_budget),
        "proposed_daily_budget": str(candidate.proposed_daily_budget),
        "currency": candidate.currency,
        "evidence_refs": [evidence_ref.model_dump(mode="json")],
        "policy_refs": [ref.model_dump(mode="json") for ref in policy_refs],
    }
    proposal = BudgetProposal(
        proposal_id=_stable_id("PROP", proposal_payload),
        campaign_id=candidate.campaign_id,
        current_daily_budget=analysis.current_daily_budget,
        proposed_daily_budget=candidate.proposed_daily_budget,
        currency=candidate.currency,
        evidence_refs=(evidence_ref,),
        policy_refs=policy_refs,
        rationale=rationale,
    )
    return ProposalDraftOutcome(validation=validation, evidence=(evidence,), proposal=proposal)
