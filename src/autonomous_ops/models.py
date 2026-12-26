"""Typed domain contracts for the synthetic marketing operations simulator."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import date, datetime, timezone
from decimal import Decimal
from enum import Enum, StrEnum
from typing import Annotated, Iterable

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Role(StrEnum):
    VIEWER = "viewer"
    ANALYST = "analyst"
    MARKETING_MANAGER = "marketing_manager"
    FINANCE_APPROVER = "finance_approver"
    SYSTEM = "system"


class Disposition(StrEnum):
    ANSWER = "answer"
    PROPOSE = "propose"
    ESCALATE = "escalate"
    REFUSE = "refuse"


class ApprovalDecision(StrEnum):
    APPROVE = "approve"
    REJECT = "reject"


class ToolPermission(StrEnum):
    READ_ONLY = "read_only"
    PROPOSAL_ONLY = "proposal_only"
    APPROVAL_ONLY = "approval_only"
    EXECUTION_ONLY = "execution_only"


class Campaign(StrictModel):
    campaign_id: Annotated[str, Field(min_length=3, max_length=64, pattern=r"^[A-Z0-9_-]+$")]
    name: Annotated[str, Field(min_length=1, max_length=120)]
    market: Annotated[str, Field(min_length=2, max_length=32)]
    channel: Annotated[str, Field(min_length=2, max_length=32)]
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
    daily_budget: Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=2)]
    data_as_of: datetime

    @field_validator("data_as_of")
    @classmethod
    def timestamp_must_be_timezone_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("data_as_of must include a timezone")
        return value


class DailyPerformance(StrictModel):
    """One synthetic, daily campaign fact row; metrics cannot be negative."""

    campaign_id: Annotated[str, Field(min_length=3, max_length=64, pattern=r"^[A-Z0-9_-]+$")]
    day: date
    spend: Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=2)]
    impressions: Annotated[int, Field(ge=0)]
    clicks: Annotated[int, Field(ge=0)]
    conversions: Annotated[int, Field(ge=0)]
    revenue: Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=2)]

    @model_validator(mode="after")
    def clicks_cannot_exceed_impressions(self) -> "DailyPerformance":
        if self.clicks > self.impressions:
            raise ValueError("clicks cannot exceed impressions")
        return self


class CampaignAnalysisRequest(StrictModel):
    """Caller-visible schema for the read-only campaign analysis tool."""

    campaign_id: Annotated[str, Field(min_length=3, max_length=64, pattern=r"^[A-Z0-9_-]+$")]
    window_start: date
    window_end: date

    @model_validator(mode="after")
    def date_window_must_be_ordered(self) -> "CampaignAnalysisRequest":
        if self.window_start > self.window_end:
            raise ValueError("window_start must be on or before window_end")
        return self


class Policy(StrictModel):
    policy_id: Annotated[str, Field(min_length=3, max_length=64)]
    version: Annotated[str, Field(pattern=r"^\d+\.\d+$")]
    effective_from: datetime
    effective_until: datetime | None = None
    source_ref: Annotated[str, Field(min_length=1, max_length=200)]
    max_change_percent: Annotated[Decimal, Field(ge=0, le=100)]
    max_daily_budget: Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=2)]
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
    markets: frozenset[Annotated[str, Field(min_length=2, max_length=32)]]
    minimum_conversions: Annotated[int, Field(ge=0)]
    max_data_age_hours: Annotated[int, Field(gt=0, le=720)]
    approval_ttl_hours: Annotated[int, Field(gt=0, le=168)]
    approval_roles: frozenset[Role]
    requires_human_approval: bool = True
    note: Annotated[str, Field(min_length=1, max_length=500)]

    @field_validator("effective_from")
    @classmethod
    def effective_timestamp_must_be_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("effective_from must include a timezone")
        return value

    @field_validator("effective_until")
    @classmethod
    def expiration_timestamp_must_be_aware(cls, value: datetime | None) -> datetime | None:
        if value is not None and (value.tzinfo is None or value.utcoffset() is None):
            raise ValueError("effective_until must include a timezone")
        return value

    @model_validator(mode="after")
    def effective_interval_must_be_positive(self) -> "Policy":
        if self.effective_until is not None and self.effective_until <= self.effective_from:
            raise ValueError("effective_until must be later than effective_from")
        return self

    def content_hash(self) -> str:
        return _content_hash(self)


class Evidence(StrictModel):
    evidence_id: Annotated[str, Field(min_length=3, max_length=64)]
    source_type: Annotated[str, Field(min_length=2, max_length=40)]
    source_ref: Annotated[str, Field(min_length=1, max_length=200)]
    observed_at: datetime
    summary: Annotated[str, Field(min_length=1, max_length=1000)]

    @field_validator("observed_at")
    @classmethod
    def observed_timestamp_must_be_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("observed_at must include a timezone")
        return value

    def content_hash(self) -> str:
        return _content_hash(self)


class EvidenceReference(StrictModel):
    evidence_id: Annotated[str, Field(min_length=3, max_length=64)]
    snapshot_hash: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class PolicyReference(StrictModel):
    policy_id: Annotated[str, Field(min_length=3, max_length=64)]
    version: Annotated[str, Field(pattern=r"^\d+\.\d+$")]
    source_ref: Annotated[str, Field(min_length=1, max_length=200)]
    snapshot_hash: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class PolicyResolutionStatus(StrEnum):
    RESOLVED = "resolved"
    NO_MATCH = "no_match"
    CONFLICT = "conflict"


class PolicyQuery(StrictModel):
    market: Annotated[str, Field(min_length=2, max_length=32)]
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
    as_of: datetime

    @field_validator("as_of")
    @classmethod
    def query_timestamp_must_be_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("as_of must include a timezone")
        return value


class PolicyResolution(StrictModel):
    status: PolicyResolutionStatus
    query: PolicyQuery
    policy: Policy | None = None
    sources: tuple[PolicyReference, ...] = ()

    @model_validator(mode="after")
    def status_matches_payload(self) -> "PolicyResolution":
        if self.status is PolicyResolutionStatus.RESOLVED:
            if self.policy is None or len(self.sources) != 1:
                raise ValueError("resolved policy response requires one policy and one source")
        elif self.policy is not None:
            raise ValueError("unresolved policy response cannot select a policy")
        if self.status is PolicyResolutionStatus.CONFLICT and len(self.sources) < 2:
            raise ValueError("conflict response requires at least two sources")
        if self.status is PolicyResolutionStatus.NO_MATCH and self.sources:
            raise ValueError("no-match policy response cannot include policy sources")
        return self


class BudgetChangeCandidate(StrictModel):
    """Requested target for an internal policy validation step."""

    campaign_id: Annotated[str, Field(min_length=3, max_length=64, pattern=r"^[A-Z0-9_-]+$")]
    proposed_daily_budget: Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=2)]
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]


class PolicyValidationStatus(StrEnum):
    PASS = "pass"
    REJECT = "reject"
    ESCALATE = "escalate"


class PolicyValidationReport(StrictModel):
    campaign_id: str
    status: PolicyValidationStatus
    reasons: tuple[str, ...] = ()
    policy_sources: tuple[PolicyReference, ...] = ()
    change_percent: Decimal | None = None
    requires_human_approval: bool = True


class BudgetProposal(StrictModel):
    proposal_id: Annotated[str, Field(min_length=3, max_length=64)]
    campaign_id: str
    current_daily_budget: Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=2)]
    proposed_daily_budget: Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=2)]
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
    evidence_refs: tuple[EvidenceReference, ...] = Field(min_length=1)
    policy_refs: tuple[PolicyReference, ...] = Field(min_length=1)
    rationale: Annotated[str, Field(min_length=1, max_length=2000)]

    @model_validator(mode="after")
    def budget_must_change(self) -> "BudgetProposal":
        if self.current_daily_budget == self.proposed_daily_budget:
            raise ValueError("proposal must change the budget")
        evidence_ids = [ref.evidence_id for ref in self.evidence_refs]
        policy_ids = [(ref.policy_id, ref.version) for ref in self.policy_refs]
        if len(set(evidence_ids)) != len(evidence_ids):
            raise ValueError("evidence references must be unique")
        if len(set(policy_ids)) != len(policy_ids):
            raise ValueError("policy references must be unique")
        return self

    def content_hash(self) -> str:
        """Stable digest over proposal values and content-hashed evidence/policy refs."""
        return _content_hash(self)


def _canonical_hash_value(value):
    """Normalize unordered and typed values before producing a content digest."""
    if isinstance(value, BaseModel):
        return _canonical_hash_value(value.model_dump(mode="python"))
    if isinstance(value, Mapping):
        return {
            str(key): _canonical_hash_value(item)
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
        }
    if isinstance(value, (set, frozenset)):
        normalized = [_canonical_hash_value(item) for item in value]
        return sorted(
            normalized,
            key=lambda item: json.dumps(item, sort_keys=True, separators=(",", ":")),
        )
    if isinstance(value, (tuple, list)):
        return [_canonical_hash_value(item) for item in value]
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    return value


def _content_hash(model: BaseModel) -> str:
    canonical = json.dumps(
        _canonical_hash_value(model), sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class AuditDetail(StrictModel):
    key: Annotated[str, Field(min_length=1, max_length=100)]
    value: str | int | bool | None


class Approval(StrictModel):
    approval_id: Annotated[str, Field(min_length=3, max_length=64)]
    proposal_hash: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    decision: ApprovalDecision
    actor_id: Annotated[str, Field(min_length=1, max_length=100)]
    actor_role: Role
    decided_at: datetime

    @field_validator("decided_at")
    @classmethod
    def approval_timestamp_must_be_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("decided_at must include a timezone")
        return value


class AuditEvent(StrictModel):
    event_id: Annotated[str, Field(min_length=3, max_length=64)]
    workflow_id: Annotated[str, Field(min_length=3, max_length=64)]
    event_type: Annotated[str, Field(min_length=2, max_length=80)]
    actor_id: Annotated[str, Field(min_length=1, max_length=100)]
    occurred_at: datetime
    proposal_hash: str | None = None
    details: tuple[AuditDetail, ...] = ()

    @model_validator(mode="after")
    def detail_keys_must_be_unique(self) -> "AuditEvent":
        keys = [detail.key for detail in self.details]
        if len(set(keys)) != len(keys):
            raise ValueError("audit detail keys must be unique")
        return self

    @field_validator("occurred_at")
    @classmethod
    def audit_timestamp_must_be_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("occurred_at must include a timezone")
        return value


def approval_allows_execution(
    proposal: BudgetProposal,
    approval: Approval,
    policy: Policy,
    *,
    now: datetime,
    evidence: Iterable[Evidence],
) -> bool:
    """Fail closed unless an allowed human approved current evidence and policy snapshots."""
    if now.tzinfo is None or now.utcoffset() is None:
        return False
    age = now.astimezone(timezone.utc) - approval.decided_at.astimezone(timezone.utc)
    evidence_items = tuple(evidence)
    evidence_by_id = {item.evidence_id: item.content_hash() for item in evidence_items}
    evidence_is_current = all(
        evidence_by_id.get(reference.evidence_id) == reference.snapshot_hash
        for reference in proposal.evidence_refs
    ) and len(evidence_by_id) == len(evidence_items)
    policy_is_current = any(
        reference.policy_id == policy.policy_id
        and reference.version == policy.version
        and reference.source_ref == policy.source_ref
        and reference.snapshot_hash == policy.content_hash()
        for reference in proposal.policy_refs
    )
    return (
        policy.requires_human_approval
        and approval.decision is ApprovalDecision.APPROVE
        and approval.actor_role in policy.approval_roles
        and approval.proposal_hash == proposal.content_hash()
        and evidence_is_current
        and policy_is_current
        and approval.actor_role not in {Role.VIEWER, Role.ANALYST, Role.SYSTEM}
        and age.total_seconds() >= 0
        and age.total_seconds() <= policy.approval_ttl_hours * 3600
    )


def utc_now() -> datetime:
    """Convenience for callers; production workflow will inject a clock for tests."""
    return datetime.now(timezone.utc)
