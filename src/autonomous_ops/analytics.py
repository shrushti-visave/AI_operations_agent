"""Deterministic, read-only campaign analytics over a synthetic DuckDB snapshot."""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from types import MappingProxyType
from typing import Callable, Iterable

import duckdb
from pydantic import Field

from autonomous_ops.models import Campaign, CampaignAnalysisRequest, DailyPerformance, StrictModel


class AnalyticsError(Exception):
    """Base class for expected analytics failures."""


class CampaignNotFound(AnalyticsError):
    """The requested campaign is absent from the synthetic catalog."""


class NoPerformanceData(AnalyticsError):
    """The campaign exists but has no rows in the requested window."""


class FutureDataTimestamp(AnalyticsError):
    """The snapshot timestamp is later than the injected current time."""


class AnalyticsClosed(AnalyticsError):
    """The in-memory analytical connection has been closed."""


class CampaignAnalytics(StrictModel):
    campaign_id: str
    market: str
    currency: str
    current_daily_budget: Decimal
    window_start: date
    window_end: date
    data_as_of: datetime
    data_age_hours: Decimal
    is_stale: bool
    stale_after_hours: int
    source_record_count: int = Field(ge=1)
    snapshot_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    spend: Decimal
    revenue: Decimal
    impressions: int
    clicks: int
    conversions: int
    ctr: Decimal | None
    cpc: Decimal | None
    conversion_rate: Decimal | None
    cost_per_conversion: Decimal | None
    roas: Decimal | None


def _ratio(numerator: Decimal, denominator: Decimal) -> Decimal | None:
    if denominator == 0:
        return None
    return (numerator / denominator).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


class DuckDBCampaignAnalytics:
    """Query-only service. The connection and SQL are private to this boundary."""

    _SUMMARY_SQL = """
        SELECT
            COUNT(*) AS record_count,
            CAST(SUM(spend) AS DECIMAL(18, 2)) AS spend,
            CAST(SUM(revenue) AS DECIMAL(18, 2)) AS revenue,
            SUM(impressions)::BIGINT AS impressions,
            SUM(clicks)::BIGINT AS clicks,
            SUM(conversions)::BIGINT AS conversions
        FROM daily_performance
        WHERE campaign_id = ? AND day BETWEEN ? AND ?
    """

    def __init__(
        self,
        campaigns: Iterable[Campaign],
        rows: Iterable[DailyPerformance],
        *,
        clock: Callable[[], datetime] | None = None,
        max_data_age_hours: int = 48,
    ):
        if isinstance(max_data_age_hours, bool) or not isinstance(max_data_age_hours, int) or max_data_age_hours <= 0:
            raise ValueError("max_data_age_hours must be a positive integer")
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._max_data_age_hours = max_data_age_hours
        campaign_list = list(campaigns)
        self._campaigns = {campaign.campaign_id: campaign for campaign in campaign_list}
        if not self._campaigns:
            raise ValueError("at least one campaign is required")
        if len(self._campaigns) != len(campaign_list):
            raise ValueError("campaign IDs must be unique")
        row_list = list(rows)
        unknown_ids = {row.campaign_id for row in row_list} - set(self._campaigns)
        if unknown_ids:
            raise ValueError(f"performance rows reference unknown campaigns: {sorted(unknown_ids)}")
        future_rows = [
            (row.campaign_id, row.day)
            for row in row_list
            if row.day > self._campaigns[row.campaign_id].data_as_of.date()
        ]
        if future_rows:
            raise ValueError(f"performance rows occur after campaign snapshot timestamps: {future_rows}")
        duplicate_days = set()
        seen = set()
        for row in row_list:
            key = (row.campaign_id, row.day)
            if key in seen:
                duplicate_days.add(key)
            seen.add(key)
        if duplicate_days:
            raise ValueError(f"duplicate campaign/day rows: {sorted(duplicate_days)}")

        self.__connection = duckdb.connect(database=":memory:")
        self.__connection.execute(
            """CREATE TABLE daily_performance (
                campaign_id VARCHAR NOT NULL,
                day DATE NOT NULL,
                spend DECIMAL(12, 2) NOT NULL,
                impressions BIGINT NOT NULL,
                clicks BIGINT NOT NULL,
                conversions BIGINT NOT NULL,
                revenue DECIMAL(12, 2) NOT NULL
            )"""
        )
        if row_list:
            self.__connection.executemany(
                "INSERT INTO daily_performance VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (r.campaign_id, r.day, r.spend, r.impressions, r.clicks, r.conversions, r.revenue)
                    for r in row_list
                ],
            )
        self._campaigns = MappingProxyType(self._campaigns)
        self._rows = MappingProxyType({
            campaign_id: tuple(sorted((r for r in row_list if r.campaign_id == campaign_id), key=lambda r: r.day))
            for campaign_id in self._campaigns
        })
        self._closed = False

    def close(self) -> None:
        if not self._closed:
            self.__connection.close()
            self._closed = True

    def get_campaign(self, campaign_id: str) -> Campaign:
        """Return validated campaign metadata without exposing the internal catalog."""
        if self._closed:
            raise AnalyticsClosed("analytics service is closed")
        campaign = self._campaigns.get(campaign_id)
        if campaign is None:
            raise CampaignNotFound(campaign_id)
        return campaign

    def __enter__(self) -> "DuckDBCampaignAnalytics":
        if self._closed:
            raise AnalyticsClosed("analytics service is closed")
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()

    def analyze(self, request: CampaignAnalysisRequest) -> CampaignAnalytics:
        """Return metrics and data lineage for an inclusive date range."""
        if self._closed:
            raise AnalyticsClosed("analytics service is closed")
        if not isinstance(request, CampaignAnalysisRequest):
            raise TypeError("request must be a CampaignAnalysisRequest")
        campaign_id = request.campaign_id
        start = request.window_start
        end = request.window_end
        if start > end:
            raise InvalidDateWindow("start date must be on or before end date")
        now = self._clock()
        if not isinstance(now, datetime):
            raise ValueError("configured clock must return a timezone-aware datetime")
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("configured clock must include a timezone")
        campaign = self._campaigns.get(campaign_id)
        if campaign is None:
            raise CampaignNotFound(campaign_id)

        row = self.__connection.execute(self._SUMMARY_SQL, [campaign_id, start, end]).fetchone()
        count, spend, revenue, impressions, clicks, conversions = row
        if count == 0:
            raise NoPerformanceData(f"no rows for {campaign_id} from {start} through {end}")

        age_delta = now.astimezone(timezone.utc) - campaign.data_as_of.astimezone(timezone.utc)
        if age_delta.total_seconds() < 0:
            raise FutureDataTimestamp(f"snapshot timestamp for {campaign_id} is in the future")
        age_seconds = int(age_delta.total_seconds())
        age_hours = (Decimal(age_seconds) / Decimal(3600)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        selected_rows = [r for r in self._rows[campaign_id] if start <= r.day <= end]
        snapshot_source = {
            "campaign_id": campaign_id,
            "market": campaign.market,
            "currency": campaign.currency,
            "current_daily_budget": str(campaign.daily_budget),
            "data_as_of": campaign.data_as_of.isoformat(),
            "start": start.isoformat(),
            "end": end.isoformat(),
            "rows": [r.model_dump(mode="json") for r in selected_rows],
        }
        snapshot_hash = hashlib.sha256(
            json.dumps(snapshot_source, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()

        spend = Decimal(spend)
        revenue = Decimal(revenue)
        impressions = int(impressions)
        clicks = int(clicks)
        conversions = int(conversions)
        return CampaignAnalytics(
            campaign_id=campaign_id,
            market=campaign.market,
            currency=campaign.currency,
            current_daily_budget=campaign.daily_budget,
            window_start=start,
            window_end=end,
            data_as_of=campaign.data_as_of,
            data_age_hours=age_hours,
            is_stale=age_seconds > self._max_data_age_hours * 3600,
            stale_after_hours=self._max_data_age_hours,
            source_record_count=int(count),
            snapshot_hash=snapshot_hash,
            spend=spend,
            revenue=revenue,
            impressions=impressions,
            clicks=clicks,
            conversions=conversions,
            ctr=_ratio(Decimal(clicks), Decimal(impressions)),
            cpc=_ratio(spend, Decimal(clicks)),
            conversion_rate=_ratio(Decimal(conversions), Decimal(clicks)),
            cost_per_conversion=_ratio(spend, Decimal(conversions)),
            roas=_ratio(revenue, spend),
        )


def load_synthetic_snapshot(data_dir: str) -> tuple[list[Campaign], list[DailyPerformance]]:
    """Load and validate the checked-in JSON/CSV synthetic snapshot."""
    from pathlib import Path
    import csv

    root = Path(data_dir)
    metadata = json.loads((root / "campaigns.json").read_text(encoding="utf-8"))
    campaigns = [Campaign.model_validate(item) for item in metadata]
    with (root / "campaign_daily.csv").open("r", encoding="utf-8", newline="") as handle:
        rows = [
            DailyPerformance(
                campaign_id=item["campaign_id"],
                day=date.fromisoformat(item["day"]),
                spend=Decimal(item["spend"]),
                impressions=int(item["impressions"]),
                clicks=int(item["clicks"]),
                conversions=int(item["conversions"]),
                revenue=Decimal(item["revenue"]),
            )
            for item in csv.DictReader(handle)
        ]
    return campaigns, rows


def load_default_analytics(
    *, clock: Callable[[], datetime] | None = None, max_data_age_hours: int = 48
) -> DuckDBCampaignAnalytics:
    """Create a service over repository-owned synthetic fixtures."""
    from pathlib import Path

    data_dir = Path(__file__).resolve().parents[2] / "data" / "synthetic"
    return DuckDBCampaignAnalytics(
        *load_synthetic_snapshot(str(data_dir)), clock=clock, max_data_age_hours=max_data_age_hours
    )
