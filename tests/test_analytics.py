from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from pydantic import ValidationError

from autonomous_ops.analytics import (
    CampaignNotFound,
    DuckDBCampaignAnalytics,
    FutureDataTimestamp,
    AnalyticsClosed,
    NoPerformanceData,
    load_default_analytics,
)
from autonomous_ops.models import Campaign, CampaignAnalysisRequest, DailyPerformance


NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
START = date(2026, 12, 16)
END = date(2026, 12, 22)


@pytest.fixture
def service():
    analytics = load_default_analytics(clock=lambda: NOW)
    yield analytics
    analytics.close()


def run(service, campaign_id="NS-US-SEARCH-01", start=START, end=END):
    return service.analyze(CampaignAnalysisRequest(
        campaign_id=campaign_id, window_start=start, window_end=end,
    ))


def test_seven_day_aggregate_and_metrics_are_deterministic(service):
    result = run(service)
    repeated = run(service)
    assert result.spend == Decimal("700.00")
    assert result.revenue == Decimal("3560.00")
    assert (result.impressions, result.clicks, result.conversions) == (85900, 1718, 89)
    assert result.ctr == Decimal("0.0200")
    assert result.cpc == Decimal("0.4075")
    assert result.conversion_rate == Decimal("0.0518")
    assert result.cost_per_conversion == Decimal("7.8652")
    assert result.roas == Decimal("5.0857")
    assert result.source_record_count == 7
    assert result.data_age_hours == Decimal("24.00")
    assert result.is_stale is False
    assert len(result.snapshot_hash) == 64
    assert repeated.snapshot_hash == result.snapshot_hash


def test_window_is_inclusive_and_injection_like_ids_are_rejected(service):
    result = run(service, start=START, end=START)
    assert result.spend == Decimal("80.00")
    assert result.impressions == 10000
    # Pydantic rejects the ID before it can become a query value.
    with pytest.raises(ValidationError):
        run(service, campaign_id="x' OR 1=1 --")


def test_missing_campaign_and_empty_window_are_distinct(service):
    with pytest.raises(CampaignNotFound):
        run(service, campaign_id="NS-US-NOPE-00")
    with pytest.raises(NoPerformanceData):
        run(service, campaign_id="NS-US-VIDEO-03")


def test_staleness_boundary_is_exact_and_future_snapshot_fails_closed():
    fresh_campaign = Campaign(
        campaign_id="NS-US-SEARCH-01",
        name="Search",
        market="US",
        channel="search",
        currency="USD",
        daily_budget=Decimal("1000.00"),
        data_as_of=datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc),
    )
    row = DailyPerformance(
        campaign_id="NS-US-SEARCH-01", day=START, spend=Decimal("10.00"),
        impressions=100, clicks=10, conversions=1, revenue=Decimal("20.00"),
    )
    clock_now = [NOW]
    analytics = DuckDBCampaignAnalytics([fresh_campaign], [row], clock=lambda: clock_now[0])
    try:
        at_limit = run(analytics, fresh_campaign.campaign_id, START, START)
        assert at_limit.data_age_hours == Decimal("48.00")
        assert at_limit.is_stale is False
        clock_now[0] = NOW.replace(second=1)
        stale = run(analytics, fresh_campaign.campaign_id, START, START)
        assert stale.is_stale is True
        clock_now[0] = datetime(2026, 12, 22, 11, 59, tzinfo=timezone.utc)
        with pytest.raises(FutureDataTimestamp):
            run(analytics, fresh_campaign.campaign_id, START, START)
    finally:
        analytics.close()


def test_zero_denominators_are_null_not_zero():
    campaign = Campaign(
        campaign_id="NS-US-SEARCH-01", name="Search", market="US", channel="search",
        currency="USD", daily_budget=Decimal("1000.00"), data_as_of=NOW,
    )
    row = DailyPerformance(
        campaign_id=campaign.campaign_id, day=START, spend=Decimal("0.00"),
        impressions=0, clicks=0, conversions=0, revenue=Decimal("0.00"),
    )
    analytics = DuckDBCampaignAnalytics([campaign], [row], clock=lambda: NOW)
    try:
        result = run(analytics, campaign.campaign_id, START, START)
        assert result.ctr is None
        assert result.cpc is None
        assert result.conversion_rate is None
        assert result.cost_per_conversion is None
        assert result.roas is None
    finally:
        analytics.close()


def test_invalid_rows_duplicate_days_and_date_ranges_are_rejected():
    with pytest.raises(ValidationError):
        DailyPerformance(
            campaign_id="NS-US-SEARCH-01", day=START, spend=Decimal("1.00"),
            impressions=10, clicks=11, conversions=1, revenue=Decimal("2.00"),
        )
    campaign = Campaign(
        campaign_id="NS-US-SEARCH-01", name="Search", market="US", channel="search",
        currency="USD", daily_budget=Decimal("1000.00"), data_as_of=NOW,
    )
    duplicate = DailyPerformance(
        campaign_id=campaign.campaign_id, day=START, spend=Decimal("1.00"),
        impressions=10, clicks=1, conversions=1, revenue=Decimal("2.00"),
    )
    with pytest.raises(ValueError, match="duplicate"):
        DuckDBCampaignAnalytics([campaign], [duplicate, duplicate])
    analytics = DuckDBCampaignAnalytics([campaign], [duplicate], clock=lambda: NOW)
    try:
        with pytest.raises(ValidationError):
            CampaignAnalysisRequest(campaign_id=campaign.campaign_id, window_start=END, window_end=START)
    finally:
        analytics.close()


def test_snapshot_hash_changes_when_a_source_fact_changes():
    campaign = Campaign(
        campaign_id="NS-US-SEARCH-01", name="Search", market="US", channel="search",
        currency="USD", daily_budget=Decimal("1000.00"), data_as_of=NOW,
    )
    original = DailyPerformance(
        campaign_id=campaign.campaign_id, day=START, spend=Decimal("10.00"),
        impressions=100, clicks=10, conversions=1, revenue=Decimal("20.00"),
    )
    changed = original.model_copy(update={"spend": Decimal("11.00")})
    first_service = DuckDBCampaignAnalytics([campaign], [original], clock=lambda: NOW)
    changed_service = DuckDBCampaignAnalytics([campaign], [changed], clock=lambda: NOW)
    try:
        first = run(first_service, campaign.campaign_id, START, START)
        second = run(changed_service, campaign.campaign_id, START, START)
        assert first.snapshot_hash != second.snapshot_hash
        assert first.spend != second.spend
    finally:
        first_service.close()
        changed_service.close()


def test_catalog_and_snapshot_consistency_are_validated():
    campaign = Campaign(
        campaign_id="NS-US-SEARCH-01", name="Search", market="US", channel="search",
        currency="USD", daily_budget=Decimal("1000.00"), data_as_of=NOW,
    )
    with pytest.raises(ValueError, match="campaign IDs must be unique"):
        DuckDBCampaignAnalytics([campaign, campaign], [])

    future_fact = DailyPerformance(
        campaign_id=campaign.campaign_id, day=date(2026, 12, 25), spend=Decimal("1.00"),
        impressions=10, clicks=1, conversions=0, revenue=Decimal("0.00"),
    )
    with pytest.raises(ValueError, match="after campaign snapshot"):
        DuckDBCampaignAnalytics([campaign], [future_fact])

    unknown_fact = future_fact.model_copy(update={"campaign_id": "NS-US-NOPE-00", "day": START})
    with pytest.raises(ValueError, match="unknown campaigns"):
        DuckDBCampaignAnalytics([campaign], [unknown_fact])


def test_analyze_rejects_invalid_runtime_arguments_and_closed_service(service):
    with pytest.raises(ValidationError):
        CampaignAnalysisRequest(campaign_id="NS-US-SEARCH-01", window_start=END, window_end=START)
    with pytest.raises(ValidationError):
        CampaignAnalysisRequest(
            campaign_id="NS-US-SEARCH-01", window_start=START, window_end=END,
            now=NOW, max_data_age_hours=720,
        )
    with pytest.raises(ValueError, match="positive integer"):
        load_default_analytics(clock=lambda: NOW, max_data_age_hours=True)
    naive_clock_service = load_default_analytics(clock=lambda: datetime(2026, 12, 24, 12, 0))
    try:
        with pytest.raises(ValueError, match="timezone"):
            run(naive_clock_service)
    finally:
        naive_clock_service.close()
    service.close()
    with pytest.raises(AnalyticsClosed, match="closed"):
        run(service)
