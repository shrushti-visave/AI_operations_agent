from datetime import datetime, timezone
from contextlib import contextmanager

from fastapi.testclient import TestClient

from autonomous_ops.analytics import load_default_analytics
from autonomous_ops.api import ApiPrincipal, create_app
from autonomous_ops.models import Role
from autonomous_ops.policy_catalog import load_default_policy_catalog


NOW = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
TOKEN_ANALYST = "local-analyst-token-0123456789"
TOKEN_VIEWER = "local-viewer-token-0123456789"
TOKEN_MANAGER = "local-manager-token-0123456789"
TOKEN_OTHER_ANALYST = "local-analyst-token-9876543210"


def client_fixture():
    analytics = load_default_analytics(clock=lambda: NOW)
    app = create_app(
        token_principals={
            TOKEN_ANALYST: ApiPrincipal(actor_id="analyst-03", role=Role.ANALYST),
            TOKEN_VIEWER: ApiPrincipal(actor_id="viewer-09", role=Role.VIEWER),
            TOKEN_MANAGER: ApiPrincipal(actor_id="manager-17", role=Role.MARKETING_MANAGER),
            TOKEN_OTHER_ANALYST: ApiPrincipal(actor_id="analyst-04", role=Role.ANALYST),
        },
        analytics=analytics,
        policy_catalog=load_default_policy_catalog(),
        clock=lambda: NOW,
    )
    return TestClient(app), analytics


def test_health_and_authentication_boundaries():
    client, analytics = client_fixture()
    try:
        assert client.get("/healthz").json() == {"status": "ok", "mode": "synthetic"}
        response = client.post("/v1/analysis", json={
            "campaign_id": "NS-US-SEARCH-01",
            "window_start": "2026-12-16",
            "window_end": "2026-12-22",
        })
        assert response.status_code == 401
        assert response.headers["www-authenticate"] == "Bearer"
        invalid = client.post(
            "/v1/analysis",
            headers={"Authorization": "Bearer invalid-token-0123456789"},
            json={
                "campaign_id": "NS-US-SEARCH-01",
                "window_start": "2026-12-16",
                "window_end": "2026-12-22",
            },
        )
        assert invalid.status_code == 401
    finally:
        analytics.close()
        client.close()


def test_authenticated_analysis_returns_deterministic_metrics():
    client, analytics = client_fixture()
    try:
        response = client.post(
            "/v1/analysis",
            headers={"Authorization": f"Bearer {TOKEN_VIEWER}"},
            json={
                "campaign_id": "NS-US-SEARCH-01",
                "window_start": "2026-12-16",
                "window_end": "2026-12-22",
            },
        )
        assert response.status_code == 200
        assert response.json()["spend"] == "700.00"
        assert response.json()["conversions"] == 89
    finally:
        analytics.close()
        client.close()


def test_proposal_roles_and_server_resolved_identity():
    client, analytics = client_fixture()
    payload = {
        "campaign_id": "NS-US-SEARCH-01",
        "window_start": "2026-12-16",
        "window_end": "2026-12-22",
        "proposed_daily_budget": "1050.00",
    }
    try:
        denied = client.post(
            "/v1/proposals/draft",
            headers={"Authorization": f"Bearer {TOKEN_VIEWER}"},
            json=payload,
        )
        assert denied.status_code == 403

        result = client.post(
            "/v1/proposals/draft",
            headers={"Authorization": f"Bearer {TOKEN_ANALYST}"},
            json=payload,
        )
        assert result.status_code == 200
        assert result.json()["validation"]["status"] == "pass"
        assert result.json()["proposal"]["proposed_daily_budget"] == "1050.00"
        assert "actor_role" not in result.json()
    finally:
        analytics.close()
        client.close()


def test_request_cannot_claim_a_role_and_invalid_date_window_is_rejected():
    client, analytics = client_fixture()
    headers = {"Authorization": f"Bearer {TOKEN_MANAGER}"}
    try:
        forged = client.post(
            "/v1/proposals/draft",
            headers=headers,
            json={
                "campaign_id": "NS-US-SEARCH-01",
                "window_start": "2026-12-16",
                "window_end": "2026-12-22",
                "proposed_daily_budget": "1050.00",
                "role": "finance_approver",
            },
        )
        assert forged.status_code == 422
        invalid_dates = client.post(
            "/v1/analysis",
            headers=headers,
            json={
                "campaign_id": "NS-US-SEARCH-01",
                "window_start": "2026-12-22",
                "window_end": "2026-12-16",
            },
        )
        assert invalid_dates.status_code == 422
    finally:
        analytics.close()
        client.close()


def test_missing_campaign_maps_to_404():
    client, analytics = client_fixture()
    try:
        response = client.post(
            "/v1/analysis",
            headers={"Authorization": f"Bearer {TOKEN_ANALYST}"},
            json={
                "campaign_id": "NS-US-NOPE-99",
                "window_start": "2026-12-16",
                "window_end": "2026-12-22",
            },
        )
        assert response.status_code == 404
        assert response.json()["detail"] == "campaign_not_found"
    finally:
        analytics.close()
        client.close()


def test_stateful_workflow_api_persists_and_rejects_workflow_id_rebinding():
    client, analytics = client_fixture()
    headers = {"Authorization": f"Bearer {TOKEN_ANALYST}"}
    body = {
        "workflow_id": "WF-API-STATEFUL-001",
        "campaign_id": "NS-US-SEARCH-01",
        "window_start": "2026-12-16",
        "window_end": "2026-12-22",
    }
    try:
        with client:
            first = client.post("/v1/workflows/read-only", headers=headers, json=body)
            assert first.status_code == 200
            assert first.json()["status"] == "completed_read_only"
            assert len(first.json()["audit_events"]) == 5
            repeated = client.post("/v1/workflows/read-only", headers=headers, json=body)
            assert repeated.status_code == 200
            assert repeated.json() == first.json()

            rebound = client.post(
                "/v1/workflows/read-only",
                headers=headers,
                json={**body, "campaign_id": "NS-US-SOCIAL-02"},
            )
            assert rebound.status_code == 409
            assert rebound.json()["detail"] == "workflow_id_already_bound"
    finally:
        analytics.close()
        client.close()


def test_workflow_checkpoints_are_isolated_by_authenticated_actor():
    client, analytics = client_fixture()
    body = {
        "workflow_id": "WF-ACTOR-ISOLATION-001",
        "campaign_id": "NS-US-SEARCH-01",
        "window_start": "2026-12-16",
        "window_end": "2026-12-22",
    }
    try:
        with client:
            first = client.post(
                "/v1/workflows/read-only",
                headers={"Authorization": f"Bearer {TOKEN_ANALYST}"},
                json=body,
            )
            second = client.post(
                "/v1/workflows/read-only",
                headers={"Authorization": f"Bearer {TOKEN_OTHER_ANALYST}"},
                json={**body, "campaign_id": "NS-US-SOCIAL-02"},
            )
        assert first.status_code == second.status_code == 200
        assert first.json()["analysis"]["campaign_id"] == "NS-US-SEARCH-01"
        assert second.json()["analysis"]["campaign_id"] == "NS-US-SOCIAL-02"
    finally:
        analytics.close()
        client.close()


def test_configured_database_url_initializes_postgres_checkpointer(monkeypatch):
    import langgraph.checkpoint.postgres
    from langgraph.checkpoint.memory import InMemorySaver

    calls = {"url": None, "setup": False}

    class FakeSaver(InMemorySaver):
        def setup(self):
            calls["setup"] = True

    @contextmanager
    def fake_context(url):
        calls["url"] = url
        yield FakeSaver()

    monkeypatch.setenv("DATABASE_URL", "postgresql://test:secret@localhost:5432/test")
    monkeypatch.setattr(
        langgraph.checkpoint.postgres.PostgresSaver,
        "from_conn_string",
        classmethod(lambda cls, url: fake_context(url)),
    )
    analytics = load_default_analytics(clock=lambda: NOW)
    app = create_app(
        token_principals={TOKEN_ANALYST: ApiPrincipal(actor_id="analyst-03", role=Role.ANALYST)},
        analytics=analytics,
        policy_catalog=load_default_policy_catalog(),
        clock=lambda: NOW,
    )
    try:
        with TestClient(app) as client:
            assert client.get("/healthz").status_code == 200
        assert calls == {"url": "postgresql://test:secret@localhost:5432/test", "setup": True}
    finally:
        analytics.close()
