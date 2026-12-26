"""Run the checkpointed synthetic read-only workflow."""

from datetime import date
from pathlib import Path

from autonomous_ops.analytics import load_default_analytics
from autonomous_ops.models import CampaignAnalysisRequest
from autonomous_ops.policy_catalog import load_default_policy_catalog
from autonomous_ops.workflow import (
    ReadOnlyWorkflowRequest,
    build_read_only_workflow,
    invoke_read_only_workflow,
    open_sqlite_checkpointer,
)


def main() -> None:
    request = ReadOnlyWorkflowRequest.from_analysis_request(
        "WF-DEMO-003",
        CampaignAnalysisRequest(
            campaign_id="NS-US-SEARCH-01",
            window_start=date(2026, 12, 16),
            window_end=date(2026, 12, 22),
        ),
    )
    analytics = load_default_analytics()
    try:
        with open_sqlite_checkpointer(Path(".state") / "workflow-checkpoints.sqlite") as saver:
            graph = build_read_only_workflow(
                checkpointer=saver,
                analytics=analytics,
                policy_catalog=load_default_policy_catalog(),
            )
            print(invoke_read_only_workflow(graph, request))
    finally:
        analytics.close()


if __name__ == "__main__":
    main()
