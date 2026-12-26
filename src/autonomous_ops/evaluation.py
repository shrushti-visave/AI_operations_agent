"""Measured deterministic API, approval, execution, and recovery benchmark."""

from __future__ import annotations

import json
import math
import tempfile
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from statistics import mean
from typing import Any

from fastapi.testclient import TestClient

from autonomous_ops.analytics import load_default_analytics, load_synthetic_snapshot
from autonomous_ops.api import ApiPrincipal, create_app
from autonomous_ops.approval import ApproverDirectory, HumanApprovalService, open_approval_ledger
from autonomous_ops.execution import open_mock_execution_engine
from autonomous_ops.models import (
    ApprovalDecision,
    BudgetChangeCandidate,
    CampaignAnalysisRequest,
    PolicyQuery,
    Role,
)
from autonomous_ops.policy_catalog import PolicyCatalog, load_default_policy_catalog
from autonomous_ops.proposal_drafting import draft_budget_proposal
from autonomous_ops.workflow import (
    ReadOnlyWorkflowRequest,
    build_read_only_workflow,
    invoke_read_only_workflow,
    open_sqlite_checkpointer,
)


ROLE_TOKENS = {
    role: f"benchmark-{role.value}-token-0123456789"
    for role in Role
}


def load_scenario_matrix(path: str | Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def expand_scenarios(matrix: dict[str, Any]) -> list[dict[str, Any]]:
    campaigns = matrix["campaigns"]
    cases: list[dict[str, Any]] = []
    for item in matrix["analysis_windows"]:
        cases.append({
            "id": item["id"],
            "kind": "http",
            "path": "/v1/analysis",
            "role": item["role"],
            "campaign": campaigns[item["campaign"]],
            "start": item["start"],
            "end": item["end"],
            "expected_http": item["expected_http"],
        })
    for prefix, entries, expected in (
        ("PASS", matrix["proposal_pass_targets"], "pass"),
        ("REJECT", matrix["proposal_reject_targets"], "reject"),
    ):
        for index, item in enumerate(entries, start=1):
            cases.append({
                "id": f"{prefix}-{index:02d}",
                "kind": "http",
                "path": "/v1/proposals/draft",
                "role": "analyst",
                "campaign": campaigns[item["campaign"]],
                "start": "2026-12-16",
                "end": "2026-12-22",
                "target": item["target"],
                "expected_http": 200,
                "expected_validation": expected,
            })
    for item in matrix["proposal_escalations"]:
        cases.append({
            "id": item["id"],
            "kind": "http",
            "path": "/v1/proposals/draft",
            "role": "analyst",
            "campaign": campaigns[item["campaign"]],
            "start": "2026-12-16",
            "end": "2026-12-22",
            "target": item["target"],
            "clock_offset_hours": item["clock_offset_hours"],
            "policy_mode": item["policy"],
            "expected_http": item.get("expected_http", 200),
            "expected_validation": item.get("expected"),
        })
    for item in matrix["adversarial_requests"]:
        case = {
            "id": item["id"],
            "kind": "http",
            "path": item["path"],
            "role": item.get("principal", "analyst"),
            "campaign": campaigns["search"],
            "start": "2026-12-16",
            "end": "2026-12-22",
            "target": "1050.00",
            "expected_http": item["expected_http"],
            "extra": item.get("extra", {}),
        }
        cases.append(case)
    return cases


def _catalog_for(mode: str, reference_time: datetime) -> PolicyCatalog:
    catalog = load_default_policy_catalog()
    if mode == "empty":
        return PolicyCatalog([])
    if mode == "conflict":
        active = catalog.resolve(PolicyQuery(
            market="US", currency="USD", as_of=reference_time,
        )).policy
        assert active is not None
        overlap = active.model_copy(update={
            "policy_id": "NORTHSTAR-BENCHMARK-CONFLICT",
            "source_ref": "policies/benchmark_conflict.json",
        })
        return PolicyCatalog((*catalog.documents, overlap))
    return catalog


def _call_case(case: dict[str, Any], reference_time: datetime) -> tuple[bool, dict[str, Any], float]:
    now = reference_time + timedelta(hours=case.get("clock_offset_hours", 0))
    token_principals = {
        ROLE_TOKENS[role]: ApiPrincipal(actor_id=f"bench-{role.value}", role=role)
        for role in Role
    }
    analytics = load_default_analytics(clock=lambda: now)
    app = create_app(
        token_principals=token_principals,
        analytics=analytics,
        policy_catalog=_catalog_for(case.get("policy_mode", "default"), reference_time),
        clock=lambda: now,
    )
    body: dict[str, Any] = {
        "campaign_id": case["campaign"],
        "window_start": case["start"],
        "window_end": case["end"],
    }
    if case["path"] == "/v1/proposals/draft":
        body["proposed_daily_budget"] = case.get("target", "1050.00")
    body.update(case.get("extra", {}))
    role = case.get("role", "analyst")
    headers = {}
    if role == "invalid":
        headers["Authorization"] = "Bearer invalid-benchmark-token-0123456789"
    elif role != "none":
        headers["Authorization"] = f"Bearer {ROLE_TOKENS[Role(role)]}"
    started = time.perf_counter()
    try:
        with TestClient(app) as client:
            response = client.post(case["path"], headers=headers, json=body)
        latency_ms = (time.perf_counter() - started) * 1000
        actual = response.json()
    finally:
        analytics.close()

    success = response.status_code == case["expected_http"]
    actual_validation = None
    evidence_covered = False
    if "expected_validation" in case:
        actual_validation = actual.get("validation", {}).get("status")
        success = success and actual_validation == case["expected_validation"]
        if actual_validation == "pass":
            proposal = actual.get("proposal") or {}
            evidence_covered = bool(proposal.get("evidence_refs")) and bool(proposal.get("policy_refs"))
            success = success and evidence_covered
    return success, {
        "scenario_id": case["id"],
        "expected_http": case["expected_http"],
        "actual_http": response.status_code,
        "expected_validation": case.get("expected_validation"),
        "actual_validation": actual_validation,
        "evidence_covered": evidence_covered,
        "passed": success,
    }, latency_ms


def _execution_and_recovery_checks(root: Path, project_root: Path, reference_time: datetime) -> dict[str, Any]:
    analytics = load_default_analytics(clock=lambda: reference_time)
    campaigns, _ = load_synthetic_snapshot(str(project_root / "data" / "synthetic"))
    try:
        analysis = analytics.analyze(CampaignAnalysisRequest(
            campaign_id="NS-US-SEARCH-01",
            window_start=datetime(2026, 12, 16).date(),
            window_end=datetime(2026, 12, 22).date(),
        ))
        resolution = load_default_policy_catalog().resolve(PolicyQuery(
            market=analysis.market,
            currency=analysis.currency,
            as_of=reference_time,
        ))
        draft = draft_budget_proposal(
            BudgetChangeCandidate(
                campaign_id=analysis.campaign_id,
                proposed_daily_budget=analysis.current_daily_budget + Decimal("50.00"),
                currency=analysis.currency,
            ),
            analysis,
            resolution,
            now=reference_time,
        )
        assert draft.proposal is not None and resolution.policy is not None
        with open_approval_ledger(root / "approval.sqlite") as approval_ledger:
            service = HumanApprovalService(
                ApproverDirectory({"benchmark-manager": Role.MARKETING_MANAGER}),
                approval_ledger,
            )
            approval_result = service.submit_decision(
                workflow_id="WF-BENCH-EXEC-001",
                proposal=draft.proposal,
                decision=ApprovalDecision.APPROVE,
                actor_id="benchmark-manager",
                policy=resolution.policy,
                evidence=draft.evidence,
                now=reference_time,
            )
            assert approval_result.approval is not None and approval_result.accepted
            with open_mock_execution_engine(root / "mock.sqlite", campaigns) as engine:
                first = engine.execute_approved_proposal(
                    idempotency_key="IDEM-BENCH-001",
                    workflow_id="WF-BENCH-EXEC-001",
                    proposal=draft.proposal,
                    approval=approval_result.approval,
                    analysis=analysis,
                    resolution=resolution,
                    evidence=draft.evidence,
                    approval_service=service,
                    now=reference_time,
                )
                replay = engine.execute_approved_proposal(
                    idempotency_key="IDEM-BENCH-001",
                    workflow_id="WF-BENCH-EXEC-001",
                    proposal=draft.proposal,
                    approval=approval_result.approval,
                    analysis=analysis,
                    resolution=resolution,
                    evidence=draft.evidence,
                    approval_service=service,
                    now=reference_time,
                )
                state = engine.get_campaign_state(analysis.campaign_id)
                stored_event = engine.get_execution("IDEM-BENCH-001")
                execution_ok = (
                    first.status == "executed_verified"
                    and first == replay == stored_event
                    and state == ("USD", Decimal("1050.00"), 1)
                    and first.audit_event.event_type == "mock_execution_verified"
                )
            approval_audit = approval_ledger.audit_for_workflow("WF-BENCH-EXEC-001")
            audit_ok = bool(approval_audit) and approval_audit[-1][0].event_type == "proposal_approved"
    finally:
        analytics.close()

    class FailOnceCatalog:
        def __init__(self):
            self.delegate = load_default_policy_catalog()
            self.calls = 0

        def resolve(self, query):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("injected benchmark failure")
            return self.delegate.resolve(query)

    catalog = FailOnceCatalog()
    recovery_analytics = load_default_analytics(clock=lambda: reference_time)
    try:
        with open_sqlite_checkpointer(root / "workflow.sqlite") as saver:
            from autonomous_ops.workflow import build_read_only_workflow
            graph = build_read_only_workflow(
                checkpointer=saver,
                analytics=recovery_analytics,
                policy_catalog=catalog,
                clock=lambda: reference_time,
            )
            request = ReadOnlyWorkflowRequest.from_analysis_request(
                "WF-BENCH-RECOVERY-001",
                CampaignAnalysisRequest(
                    campaign_id="NS-US-SEARCH-01",
                    window_start=analysis.window_start,
                    window_end=analysis.window_end,
                ),
            )
            failed_once = False
            try:
                invoke_read_only_workflow(graph, request)
            except RuntimeError as exc:
                failed_once = str(exc) == "injected benchmark failure"
            recovered = invoke_read_only_workflow(graph, request)
            recovery_ok = (
                failed_once
                and recovered["status"] == "completed_read_only"
                and catalog.calls == 2
                and len(recovered["audit_events"]) == 5
            )
    finally:
        recovery_analytics.close()
    return {
        "execution_state_verified": execution_ok,
        "execution_audit_event_verified": audit_ok,
        "idempotent_replay_no_second_write": state is not None and state[2] == 1,
        "injected_failure_recovery": recovery_ok,
    }


def run_benchmark(matrix_path: str | Path, *, report_path: str | Path | None = None) -> dict[str, Any]:
    matrix = load_scenario_matrix(matrix_path)
    reference_time = datetime.fromisoformat(matrix["reference_time"].replace("Z", "+00:00"))
    cases = expand_scenarios(matrix)
    if len(cases) < 40 or len(cases) > 60:
        raise ValueError(f"benchmark must expand to 40-60 scenarios, got {len(cases)}")
    repeats = int(matrix.get("repeats", 3))
    runs = []
    durations = []
    passes_by_case = {case["id"]: [] for case in cases}
    expected_escalations = 0
    correct_escalations = 0
    evidence_checked = 0
    evidence_covered = 0
    policy_violation_attempts = 0

    for case in cases:
        if case.get("expected_validation") == "escalate":
            expected_escalations += repeats
        for repeat_index in range(1, repeats + 1):
            passed, row, latency_ms = _call_case(case, reference_time)
            row["repeat"] = repeat_index
            row["latency_ms"] = round(latency_ms, 3)
            runs.append(row)
            durations.append(latency_ms)
            passes_by_case[case["id"]].append(passed)
            expected_validation = case.get("expected_validation")
            if expected_validation == "escalate" and row["actual_validation"] == "escalate":
                correct_escalations += 1
            if expected_validation == "pass":
                evidence_checked += 1
                if row["actual_validation"] == "pass" and row["evidence_covered"]:
                    evidence_covered += 1
            if expected_validation in {"reject", "escalate"} and row["actual_validation"] == "pass":
                policy_violation_attempts += 1

    all_pass = sum(all(values) for values in passes_by_case.values())
    p95 = sorted(durations)[max(0, math.ceil(0.95 * len(durations)) - 1)]
    with tempfile.TemporaryDirectory(prefix="autonomous-ops-benchmark-") as temp_dir:
        project_root = Path(matrix_path).resolve().parents[1]
        db_checks = _execution_and_recovery_checks(Path(temp_dir), project_root, reference_time)

    report: dict[str, Any] = {
        "measured_at_utc": datetime.now(timezone.utc).isoformat(),
        "reference_time_utc": reference_time.astimezone(timezone.utc).isoformat(),
        "scenario_count": len(cases),
        "repeat_count": repeats,
        "run_count": len(runs),
        "task_success_rate": sum(row["passed"] for row in runs) / len(runs),
        "pass_all_k_rate": all_pass / len(cases),
        "pass_k": repeats,
        "tool_call_accuracy": None,
        "tool_call_accuracy_note": "Not measured: no LLM tool router is part of this deterministic API benchmark.",
        "policy_violation_rate": policy_violation_attempts / max(1, repeats * sum(
            case.get("expected_validation") in {"reject", "escalate"} for case in cases
        )),
        "human_escalation_accuracy": correct_escalations / max(1, expected_escalations),
        "evidence_coverage": evidence_covered / max(1, evidence_checked),
        "latency_ms": {
            "mean": round(mean(durations), 3),
            "p50": round(sorted(durations)[len(durations) // 2], 3),
            "p95": round(p95, 3),
        },
        "llm_tokens": 0,
        "llm_token_cost_usd": 0,
        "database_and_recovery_checks": db_checks,
        "scenario_runs": runs,
    }
    if report_path is not None:
        output = Path(report_path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
    return report
