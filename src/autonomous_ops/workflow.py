"""Bounded read-only LangGraph workflow with durable local checkpoints."""

from __future__ import annotations

import operator
import hashlib
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Callable, Iterator

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import END, START, StateGraph
from pydantic import Field, ValidationError, model_validator
from typing_extensions import TypedDict

from autonomous_ops.analytics import (
    AnalyticsClosed,
    CampaignAnalytics,
    CampaignNotFound,
    DuckDBCampaignAnalytics,
    FutureDataTimestamp,
    NoPerformanceData,
)
from autonomous_ops.models import (
    BudgetChangeCandidate,
    CampaignAnalysisRequest,
    PolicyQuery,
    PolicyResolution,
    PolicyResolutionStatus,
    PolicyValidationStatus,
    StrictModel,
)
from autonomous_ops.policy_catalog import PolicyCatalog
from autonomous_ops.proposal_drafting import draft_budget_proposal


class WorkflowThreadConflict(ValueError):
    """A checkpoint thread cannot be reused for a different workflow request."""


class ReadOnlyWorkflowRequest(StrictModel):
    workflow_id: str = Field(min_length=3, max_length=64, pattern=r"^[A-Z0-9_-]+$")
    campaign_id: str = Field(min_length=3, max_length=64, pattern=r"^[A-Z0-9_-]+$")
    window_start: date
    window_end: date
    proposed_daily_budget: Decimal | None = Field(default=None, gt=0, max_digits=12, decimal_places=2)

    @model_validator(mode="after")
    def date_window_must_be_ordered(self) -> "ReadOnlyWorkflowRequest":
        if self.window_start > self.window_end:
            raise ValueError("window_start must be on or before window_end")
        return self

    @classmethod
    def from_analysis_request(
        cls, workflow_id: str, request: CampaignAnalysisRequest
    ) -> "ReadOnlyWorkflowRequest":
        return cls(
            workflow_id=workflow_id,
            campaign_id=request.campaign_id,
            window_start=request.window_start,
            window_end=request.window_end,
        )


class WorkflowState(TypedDict, total=False):
    request: dict
    status: str
    error_code: str | None
    campaign: dict | None
    analysis: dict | None
    policy_resolution: dict | None
    proposal_outcome: dict | None
    audit_events: Annotated[list[dict[str, str]], operator.add]


def _event(workflow_id: str, event_type: str, clock: Callable[[], datetime], **details: str) -> dict[str, str]:
    timestamp = clock()
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise ValueError("workflow clock must return a timezone-aware datetime")
    return {
        "workflow_id": workflow_id,
        "event_type": event_type,
        "occurred_at": timestamp.astimezone(timezone.utc).isoformat(),
        **details,
    }


def build_read_only_workflow(
    *,
    checkpointer,
    analytics: DuckDBCampaignAnalytics,
    policy_catalog: PolicyCatalog,
    clock: Callable[[], datetime] | None = None,
):
    """Compile a read-only workflow. No node has a write-capable campaign tool."""
    current_time = clock or (lambda: datetime.now(timezone.utc))

    def validate_request(state: WorkflowState) -> dict:
        raw = state.get("request") or {}
        workflow_id = raw.get("workflow_id", "unknown") if isinstance(raw, dict) else "unknown"
        try:
            request = ReadOnlyWorkflowRequest.model_validate(raw)
        except ValidationError:
            return {
                "status": "invalid_request",
                "error_code": "request_schema_invalid",
                "audit_events": [_event(str(workflow_id), "request_rejected", current_time)],
            }
        return {
            "request": request.model_dump(mode="json"),
            "status": "request_valid",
            "error_code": None,
            "audit_events": [_event(request.workflow_id, "request_validated", current_time)],
        }

    def route_after_validation(state: WorkflowState) -> str:
        return "continue" if state.get("status") == "request_valid" else "stop"

    def lookup_campaign(state: WorkflowState) -> dict:
        request = ReadOnlyWorkflowRequest.model_validate(state["request"])
        try:
            campaign = analytics.get_campaign(request.campaign_id)
        except CampaignNotFound:
            return {
                "status": "blocked_campaign",
                "error_code": "campaign_not_found",
                "audit_events": [_event(request.workflow_id, "campaign_not_found", current_time)],
            }
        except AnalyticsClosed:
            return {
                "status": "blocked_data",
                "error_code": "analytics_unavailable",
                "audit_events": [_event(request.workflow_id, "campaign_lookup_unavailable", current_time)],
            }
        return {
            "campaign": campaign.model_dump(mode="json"),
            "status": "campaign_found",
            "audit_events": [_event(request.workflow_id, "campaign_loaded", current_time)],
        }

    def route_after_lookup(state: WorkflowState) -> str:
        return "continue" if state.get("status") == "campaign_found" else "stop"

    def analyze_campaign(state: WorkflowState) -> dict:
        request = ReadOnlyWorkflowRequest.model_validate(state["request"])
        try:
            report = analytics.analyze(CampaignAnalysisRequest(
                campaign_id=request.campaign_id,
                window_start=request.window_start,
                window_end=request.window_end,
            ))
        except NoPerformanceData:
            return {
                "status": "blocked_data",
                "error_code": "no_performance_data",
                "audit_events": [_event(request.workflow_id, "analysis_missing_data", current_time)],
            }
        except (CampaignNotFound, FutureDataTimestamp, AnalyticsClosed):
            return {
                "status": "blocked_data",
                "error_code": "analysis_unavailable",
                "audit_events": [_event(request.workflow_id, "analysis_unavailable", current_time)],
            }
        return {
            "analysis": report.model_dump(mode="json"),
            "status": "analysis_ready",
            "audit_events": [_event(request.workflow_id, "analysis_completed", current_time,
                                     evidence_hash=report.snapshot_hash)],
        }

    def route_after_analysis(state: WorkflowState) -> str:
        return "continue" if state.get("status") == "analysis_ready" else "stop"

    def resolve_policy(state: WorkflowState) -> dict:
        request = ReadOnlyWorkflowRequest.model_validate(state["request"])
        analysis = CampaignAnalytics.model_validate(state["analysis"])
        now = current_time()
        resolution = policy_catalog.resolve(PolicyQuery(
            market=analysis.market,
            currency=analysis.currency,
            as_of=now,
        ))
        event_type = {
            PolicyResolutionStatus.RESOLVED: "policy_resolved",
            PolicyResolutionStatus.NO_MATCH: "policy_missing",
            PolicyResolutionStatus.CONFLICT: "policy_conflict",
        }[resolution.status]
        return {
            "policy_resolution": resolution.model_dump(mode="json"),
            "status": "policy_checked",
            "audit_events": [_event(request.workflow_id, event_type, current_time,
                                     policy_status=resolution.status.value)],
        }

    def route_after_policy(state: WorkflowState) -> str:
        resolution = state.get("policy_resolution") or {}
        request = state.get("request") or {}
        if resolution.get("status") != PolicyResolutionStatus.RESOLVED.value:
            return "finalize"
        if request.get("proposed_daily_budget") is None:
            return "finalize"
        return "draft"

    def draft_proposal(state: WorkflowState) -> dict:
        request = ReadOnlyWorkflowRequest.model_validate(state["request"])
        assert request.proposed_daily_budget is not None
        analysis = CampaignAnalytics.model_validate(state["analysis"])
        resolution = state["policy_resolution"]
        outcome = draft_budget_proposal(
            BudgetChangeCandidate(
                campaign_id=request.campaign_id,
                proposed_daily_budget=request.proposed_daily_budget,
                currency=analysis.currency,
            ),
            analysis,
            PolicyResolution.model_validate(resolution),
            # Validate against the exact trusted instant used to resolve policy.
            now=PolicyResolution.model_validate(resolution).query.as_of,
        )
        event_type = (
            "proposal_drafted"
            if outcome.validation.status is PolicyValidationStatus.PASS
            else "proposal_blocked"
        )
        return {
            "proposal_outcome": outcome.model_dump(mode="json"),
            "status": "proposal_ready" if outcome.proposal is not None else "proposal_blocked",
            "audit_events": [_event(
                request.workflow_id,
                event_type,
                current_time,
                validation_status=outcome.validation.status.value,
                proposal_id=outcome.proposal.proposal_id if outcome.proposal else "none",
            )],
        }

    def finalize(state: WorkflowState) -> dict:
        request = ReadOnlyWorkflowRequest.model_validate(state["request"])
        analysis = CampaignAnalytics.model_validate(state["analysis"])
        resolution = state["policy_resolution"]
        if analysis.is_stale:
            status = "blocked_stale_data"
        elif resolution["status"] != PolicyResolutionStatus.RESOLVED.value:
            status = "blocked_policy"
        elif state.get("proposal_outcome") is not None:
            status = (
                "proposal_ready"
                if state["proposal_outcome"].get("proposal") is not None
                else "blocked_proposal"
            )
        else:
            status = "completed_read_only"
        return {
            "status": status,
            "error_code": None if status == "completed_read_only" else status,
            "audit_events": [_event(request.workflow_id, "workflow_finished", current_time,
                                     final_status=status)],
        }

    builder = StateGraph(WorkflowState)
    builder.add_node("validate_request", validate_request)
    builder.add_node("lookup_campaign", lookup_campaign)
    builder.add_node("analyze_campaign", analyze_campaign)
    builder.add_node("resolve_policy", resolve_policy)
    builder.add_node("draft_proposal", draft_proposal)
    builder.add_node("finalize", finalize)
    builder.add_edge(START, "validate_request")
    builder.add_conditional_edges("validate_request", route_after_validation,
                                  {"continue": "lookup_campaign", "stop": END})
    builder.add_conditional_edges("lookup_campaign", route_after_lookup,
                                  {"continue": "analyze_campaign", "stop": END})
    builder.add_conditional_edges("analyze_campaign", route_after_analysis,
                                  {"continue": "resolve_policy", "stop": END})
    builder.add_conditional_edges("resolve_policy", route_after_policy,
                                  {"draft": "draft_proposal", "finalize": "finalize"})
    builder.add_edge("draft_proposal", "finalize")
    builder.add_edge("finalize", END)
    return builder.compile(checkpointer=checkpointer)


def invoke_read_only_workflow(
    graph,
    request: ReadOnlyWorkflowRequest,
    *,
    actor_id: str | None = None,
) -> WorkflowState:
    """Invoke/resume idempotently, optionally isolating a thread to one actor.

    API callers supply the authenticated actor ID. The stored thread ID is an
    opaque digest so one actor cannot collide with or resume another actor's
    checkpoint by choosing the same public workflow ID. Local demos may omit
    actor_id and retain the public workflow ID as their thread ID.
    """
    thread_id = request.workflow_id
    if actor_id is not None:
        thread_id = hashlib.sha256(f"{actor_id}\0{request.workflow_id}".encode("utf-8")).hexdigest()
    config = {"configurable": {"thread_id": thread_id}, "recursion_limit": 10}
    request_value = request.model_dump(mode="json")
    existing = graph.get_state(config)
    if existing.values:
        if existing.values.get("request") != request_value:
            raise WorkflowThreadConflict("workflow ID is already bound to a different request")
        if not existing.next:
            return existing.values
        return graph.invoke(None, config)
    return graph.invoke({"request": request_value, "audit_events": []}, config)


@contextmanager
def open_sqlite_checkpointer(path: str | Path) -> Iterator[SqliteSaver]:
    """Open a durable local saver with strict msgpack deserialization allowlisting."""
    database_path = Path(path)
    database_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(database_path), check_same_thread=False)
    saver = SqliteSaver(connection, serde=JsonPlusSerializer(allowed_msgpack_modules=()))
    try:
        yield saver
    finally:
        connection.close()
