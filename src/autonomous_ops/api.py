"""Authenticated FastAPI boundary for synthetic analysis and proposal drafting."""

from __future__ import annotations

import hmac
import hashlib
import json
import os
from contextlib import ExitStack, asynccontextmanager
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Callable, Mapping

from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import Field, ValidationError, model_validator

from autonomous_ops.analytics import (
    CampaignAnalytics,
    CampaignNotFound,
    DuckDBCampaignAnalytics,
    FutureDataTimestamp,
    NoPerformanceData,
    load_default_analytics,
)
from autonomous_ops.models import (
    BudgetChangeCandidate,
    CampaignAnalysisRequest,
    PolicyQuery,
    Role,
    StrictModel,
)
from autonomous_ops.observability import instrument_fastapi
from autonomous_ops.policy_catalog import PolicyCatalog, load_default_policy_catalog
from autonomous_ops.proposal_drafting import ProposalDraftOutcome, draft_budget_proposal
from autonomous_ops.workflow import (
    ReadOnlyWorkflowRequest,
    WorkflowThreadConflict,
    build_read_only_workflow,
    invoke_read_only_workflow,
    open_sqlite_checkpointer,
)


class ApiPrincipal(StrictModel):
    actor_id: str = Field(min_length=1, max_length=100)
    role: Role


class AnalysisBody(StrictModel):
    campaign_id: str = Field(min_length=3, max_length=64, pattern=r"^[A-Z0-9_-]+$")
    window_start: date
    window_end: date

    @model_validator(mode="after")
    def validate_window(self) -> "AnalysisBody":
        if self.window_start > self.window_end:
            raise ValueError("window_start must be on or before window_end")
        return self

    def to_request(self) -> CampaignAnalysisRequest:
        return CampaignAnalysisRequest(
            campaign_id=self.campaign_id,
            window_start=self.window_start,
            window_end=self.window_end,
        )


class ProposalDraftBody(AnalysisBody):
    proposed_daily_budget: Decimal = Field(gt=0, max_digits=12, decimal_places=2)


class TokenPrincipalRegistry:
    """Constant-time token comparison over explicitly configured demo/service tokens."""

    def __init__(self, token_principals: Mapping[str, ApiPrincipal]):
        if any(not isinstance(token, str) or len(token) < 16 for token in token_principals):
            raise ValueError("bearer tokens must be strings of at least 16 characters")
        if any(not isinstance(principal, ApiPrincipal) for principal in token_principals.values()):
            raise TypeError("token principals must be validated ApiPrincipal values")
        self._entries = tuple((token, principal) for token, principal in token_principals.items())

    @classmethod
    def from_environment(cls, variable: str = "AUTONOMOUS_OPS_API_TOKENS") -> "TokenPrincipalRegistry":
        raw = os.environ.get(variable, "")
        if not raw:
            return cls({})
        try:
            value = json.loads(raw)
            if not isinstance(value, dict):
                raise ValueError
            principals = {token: ApiPrincipal.model_validate(principal) for token, principal in value.items()}
        except (json.JSONDecodeError, TypeError, ValueError, ValidationError) as exc:
            raise ValueError(f"{variable} must be a JSON object of bearer token to principal") from exc
        return cls(principals)

    def resolve(self, token: str) -> ApiPrincipal | None:
        supplied = hashlib.sha256(token.encode("utf-8")).digest()
        matched = None
        for candidate, principal in self._entries:
            expected = hashlib.sha256(candidate.encode("utf-8")).digest()
            equal = hmac.compare_digest(expected, supplied)
            if equal:
                matched = principal
        return matched


def create_app(
    *,
    token_principals: Mapping[str, ApiPrincipal] | None = None,
    analytics: DuckDBCampaignAnalytics | None = None,
    policy_catalog: PolicyCatalog | None = None,
    clock: Callable[[], datetime] | None = None,
    checkpointer=None,
) -> FastAPI:
    """Create an API with injected synthetic services and trusted token claims.

    In production, replace the static token registry with an identity-provider
    adapter that validates signed credentials and returns verified actor claims.
    """
    owns_analytics = analytics is None
    database_url = os.environ.get("DATABASE_URL")

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        with ExitStack() as stack:
            saver = checkpointer
            if saver is None and database_url:
                from langgraph.checkpoint.postgres import PostgresSaver

                saver = stack.enter_context(PostgresSaver.from_conn_string(database_url))
                saver.setup()
            elif saver is None:
                saver = stack.enter_context(
                    open_sqlite_checkpointer(Path(".state") / "api-workflow-checkpoints.sqlite")
                )
            application.state.workflow_graph = build_read_only_workflow(
                checkpointer=saver,
                analytics=application.state.analytics,
                policy_catalog=application.state.policy_catalog,
                clock=application.state.clock,
            )
            try:
                yield
            finally:
                if owns_analytics:
                    application.state.analytics.close()

    app = FastAPI(
        title="Autonomous Operations Agent Simulator",
        version="0.1.0",
        description="Synthetic campaign analytics and bounded proposal drafting.",
        lifespan=lifespan,
    )
    instrument_fastapi(app)
    app.state.analytics = analytics or load_default_analytics(clock=clock)
    app.state.policy_catalog = policy_catalog or load_default_policy_catalog()
    app.state.clock = clock or (lambda: datetime.now(timezone.utc))
    app.state.tokens = (
        TokenPrincipalRegistry(token_principals)
        if token_principals is not None
        else TokenPrincipalRegistry.from_environment()
    )
    bearer = HTTPBearer(auto_error=False)

    def current_principal(
        credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    ) -> ApiPrincipal:
        if credentials is None or credentials.scheme.lower() != "bearer":
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Bearer authentication required",
                headers={"WWW-Authenticate": "Bearer"},
            )
        principal = app.state.tokens.resolve(credentials.credentials)
        if principal is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid bearer token",
                headers={"WWW-Authenticate": "Bearer"},
            )
        return principal

    def require_proposal_role(principal: ApiPrincipal) -> None:
        if principal.role not in {Role.ANALYST, Role.MARKETING_MANAGER, Role.FINANCE_APPROVER}:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Role cannot draft proposals")

    @app.get("/healthz", tags=["system"])
    def health() -> dict[str, str]:
        return {"status": "ok", "mode": "synthetic"}

    @app.post("/v1/analysis", response_model=CampaignAnalytics, tags=["analytics"])
    def analyze(
        body: AnalysisBody,
        principal: ApiPrincipal = Depends(current_principal),
    ) -> CampaignAnalytics:
        if principal.role is Role.SYSTEM:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="System principal is not a human API user")
        try:
            return app.state.analytics.analyze(body.to_request())
        except CampaignNotFound as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="campaign_not_found") from exc
        except NoPerformanceData as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="no_performance_data") from exc
        except FutureDataTimestamp as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="future_data_timestamp") from exc

    @app.post("/v1/workflows/read-only", tags=["workflows"])
    def run_read_only_workflow(
        body: ReadOnlyWorkflowRequest,
        principal: ApiPrincipal = Depends(current_principal),
    ) -> dict:
        if principal.role is Role.SYSTEM:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="System principal is not a human API user")
        try:
            return invoke_read_only_workflow(app.state.workflow_graph, body, actor_id=principal.actor_id)
        except WorkflowThreadConflict as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="workflow_id_already_bound") from exc

    @app.post("/v1/proposals/draft", response_model=ProposalDraftOutcome, tags=["proposals"])
    def draft_proposal(
        body: ProposalDraftBody,
        principal: ApiPrincipal = Depends(current_principal),
    ) -> ProposalDraftOutcome:
        require_proposal_role(principal)
        now = app.state.clock()
        try:
            analysis = app.state.analytics.analyze(body.to_request())
        except CampaignNotFound as exc:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="campaign_not_found") from exc
        except NoPerformanceData as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="no_performance_data") from exc
        except FutureDataTimestamp as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="future_data_timestamp") from exc
        resolution = app.state.policy_catalog.resolve(PolicyQuery(
            market=analysis.market,
            currency=analysis.currency,
            as_of=now,
        ))
        return draft_budget_proposal(
            BudgetChangeCandidate(
                campaign_id=body.campaign_id,
                proposed_daily_budget=body.proposed_daily_budget,
                currency=analysis.currency,
            ),
            analysis,
            resolution,
            now=now,
        )

    return app


