from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from autonomous_ops.analytics import load_default_analytics
from autonomous_ops.models import CampaignAnalysisRequest, PolicyQuery
from autonomous_ops.policy_catalog import PolicyCatalog, load_default_policy_catalog
from autonomous_ops.workflow import (
    ReadOnlyWorkflowRequest,
    build_read_only_workflow,
    invoke_read_only_workflow,
    open_sqlite_checkpointer,
    WorkflowThreadConflict,
)


NOW = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)


def request(workflow_id="WF-READ-001", campaign_id="NS-US-SEARCH-01", proposed_daily_budget=None):
    value = ReadOnlyWorkflowRequest.from_analysis_request(
        workflow_id,
        CampaignAnalysisRequest(
            campaign_id=campaign_id,
            window_start=date(2026, 12, 16),
            window_end=date(2026, 12, 22),
        ),
    )
    if proposed_daily_budget is None:
        return value
    return value.model_copy(update={"proposed_daily_budget": Decimal(proposed_daily_budget)})


def graph_for(checkpointer, *, now=NOW, policy_catalog=None):
    analytics = load_default_analytics(clock=lambda: now)
    graph = build_read_only_workflow(
        checkpointer=checkpointer,
        analytics=analytics,
        policy_catalog=policy_catalog or load_default_policy_catalog(),
        clock=lambda: now,
    )
    return graph, analytics


def test_read_only_workflow_completes_with_analysis_policy_sources_and_events(tmp_path):
    with open_sqlite_checkpointer(tmp_path / "checkpoints.sqlite") as saver:
        graph, analytics = graph_for(saver)
        try:
            result = invoke_read_only_workflow(graph, request())
            repeated = invoke_read_only_workflow(graph, request())
            assert result["status"] == "completed_read_only"
            assert repeated == result
            assert result["analysis"]["spend"] == "700.00"
            assert result["policy_resolution"]["policy"]["version"] == "1.1"
            assert result["policy_resolution"]["sources"][0]["source_ref"] == "policies/northstar_us_v1_1.json"
            assert [event["event_type"] for event in result["audit_events"]] == [
                "request_validated", "campaign_loaded", "analysis_completed",
                "policy_resolved", "workflow_finished",
            ]
        finally:
            analytics.close()


def test_workflow_drafts_proposal_only_for_passing_requested_target(tmp_path):
    with open_sqlite_checkpointer(tmp_path / "checkpoints.sqlite") as saver:
        graph, analytics = graph_for(saver)
        try:
            passing = invoke_read_only_workflow(
                graph, request("WF-PROPOSAL-001", proposed_daily_budget="1050.00")
            )
            proposal_result = passing["proposal_outcome"]
            assert passing["status"] == "proposal_ready"
            assert proposal_result["validation"]["status"] == "pass"
            assert proposal_result["proposal"]["proposed_daily_budget"] == "1050.00"
            assert proposal_result["proposal"]["evidence_refs"]
            assert proposal_result["proposal"]["policy_refs"]
            assert passing["audit_events"][-2]["event_type"] == "proposal_drafted"

            rejected = invoke_read_only_workflow(
                graph, request("WF-PROPOSAL-002", proposed_daily_budget="1100.00")
            )
            assert rejected["status"] == "blocked_proposal"
            assert rejected["proposal_outcome"]["validation"]["status"] == "reject"
            assert rejected["proposal_outcome"]["proposal"] is None
        finally:
            analytics.close()


def test_missing_campaign_and_missing_data_take_bounded_terminal_routes(tmp_path):
    with open_sqlite_checkpointer(tmp_path / "checkpoints.sqlite") as saver:
        graph, analytics = graph_for(saver)
        try:
            missing_campaign = invoke_read_only_workflow(graph, request("WF-NOTFOUND-001", "NS-US-NOPE-01"))
            assert missing_campaign["status"] == "blocked_campaign"
            assert missing_campaign.get("analysis") is None

            no_rows = invoke_read_only_workflow(graph, request("WF-NODATA-001", "NS-US-VIDEO-03"))
            assert no_rows["status"] == "blocked_data"
            assert no_rows["error_code"] == "no_performance_data"
            assert no_rows.get("policy_resolution") is None
        finally:
            analytics.close()


def test_closed_analytics_service_returns_bounded_failure_state(tmp_path):
    with open_sqlite_checkpointer(tmp_path / "checkpoints.sqlite") as saver:
        graph, analytics = graph_for(saver)
        analytics.close()
        result = invoke_read_only_workflow(graph, request("WF-CLOSED-001"))
        assert result["status"] == "blocked_data"
        assert result["error_code"] == "analytics_unavailable"
        assert result["audit_events"][-1]["event_type"] == "campaign_lookup_unavailable"


def test_missing_and_conflicting_policy_block_completion(tmp_path):
    with open_sqlite_checkpointer(tmp_path / "checkpoints.sqlite") as saver:
        graph, analytics = graph_for(saver, policy_catalog=PolicyCatalog([]))
        try:
            result = invoke_read_only_workflow(graph, request())
            assert result["status"] == "blocked_policy"
            assert result["policy_resolution"]["status"] == "no_match"
        finally:
            analytics.close()

    catalog = load_default_policy_catalog()
    active = catalog.resolve(PolicyQuery(market="US", currency="USD", as_of=NOW)).policy
    assert active is not None
    overlapping = active.model_copy(update={
        "policy_id": "NORTHSTAR-EMERGENCY-BUDGET",
        "source_ref": "policies/northstar_emergency.json",
        "max_daily_budget": Decimal("10000.00"),
    })
    conflict_catalog = PolicyCatalog([*catalog.documents, overlapping])
    with open_sqlite_checkpointer(tmp_path / "conflict.sqlite") as saver:
        graph, analytics = graph_for(saver, policy_catalog=conflict_catalog)
        try:
            result = invoke_read_only_workflow(graph, request("WF-POLICY-CONFLICT-001"))
            assert result["status"] == "blocked_policy"
            assert result["policy_resolution"]["status"] == "conflict"
            assert result["policy_resolution"]["policy"] is None
            assert len(result["policy_resolution"]["sources"]) == 2
        finally:
            analytics.close()


def test_stale_data_blocks_workflow_completion(tmp_path):
    future = NOW + timedelta(hours=49)
    with open_sqlite_checkpointer(tmp_path / "checkpoints.sqlite") as saver:
        graph, analytics = graph_for(saver, now=future)
        try:
            result = invoke_read_only_workflow(graph, request())
            assert result["analysis"]["is_stale"] is True
            assert result["status"] == "blocked_stale_data"
        finally:
            analytics.close()


def test_checkpoint_survives_closing_and_reopening_saver(tmp_path):
    checkpoint_path = tmp_path / "durable.sqlite"
    workflow_request = request("WF-PERSIST-001")
    config = {"configurable": {"thread_id": workflow_request.workflow_id}}

    with open_sqlite_checkpointer(checkpoint_path) as saver:
        graph, analytics = graph_for(saver)
        try:
            invoke_read_only_workflow(graph, workflow_request)
        finally:
            analytics.close()

    with open_sqlite_checkpointer(checkpoint_path) as saver:
        graph, analytics = graph_for(saver)
        try:
            restored = graph.get_state(config)
            assert restored.values["status"] == "completed_read_only"
            assert restored.values["analysis"]["snapshot_hash"]
            assert restored.values["request"]["workflow_id"] == "WF-PERSIST-001"
        finally:
            analytics.close()


def test_interrupted_policy_node_resumes_from_checkpoint_without_duplicate_events(tmp_path):
    class FailOnceCatalog:
        def __init__(self):
            self.calls = 0
            self.delegate = load_default_policy_catalog()

        def resolve(self, query):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("injected transient policy lookup failure")
            return self.delegate.resolve(query)

    catalog = FailOnceCatalog()
    with open_sqlite_checkpointer(tmp_path / "recovery.sqlite") as saver:
        graph, analytics = graph_for(saver, policy_catalog=catalog)
        try:
            workflow_request = request("WF-RECOVER-001")
            with pytest.raises(RuntimeError, match="injected transient"):
                invoke_read_only_workflow(graph, workflow_request)

            recovered = invoke_read_only_workflow(graph, workflow_request)
            assert recovered["status"] == "completed_read_only"
            assert catalog.calls == 2
            assert [event["event_type"] for event in recovered["audit_events"]] == [
                "request_validated", "campaign_loaded", "analysis_completed",
                "policy_resolved", "workflow_finished",
            ]
        finally:
            analytics.close()

def test_workflow_id_cannot_be_reused_for_a_different_request(tmp_path):
    with open_sqlite_checkpointer(tmp_path / "checkpoints.sqlite") as saver:
        graph, analytics = graph_for(saver)
        try:
            invoke_read_only_workflow(graph, request("WF-BOUND-001", "NS-US-SEARCH-01"))
            with pytest.raises(WorkflowThreadConflict):
                invoke_read_only_workflow(graph, request("WF-BOUND-001", "NS-US-SOCIAL-02"))
        finally:
            analytics.close()

def test_invalid_raw_input_is_rejected_inside_graph(tmp_path):
    with open_sqlite_checkpointer(tmp_path / "checkpoints.sqlite") as saver:
        graph, analytics = graph_for(saver)
        try:
            result = graph.invoke(
                {"request": {"workflow_id": "bad id", "campaign_id": "NS-US-SEARCH-01"},
                 "audit_events": []},
                {"configurable": {"thread_id": "WF-INVALID-001"}, "recursion_limit": 10},
            )
            assert result["status"] == "invalid_request"
            assert result["error_code"] == "request_schema_invalid"
            assert result.get("analysis") is None
        finally:
            analytics.close()
