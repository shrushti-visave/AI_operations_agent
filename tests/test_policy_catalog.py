from datetime import datetime, timezone
from decimal import Decimal
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from autonomous_ops.models import Policy, PolicyQuery, PolicyResolutionStatus
from autonomous_ops.policy_catalog import DuplicatePolicyVersion, PolicyCatalog, load_default_policy_catalog


ROOT = Path(__file__).resolve().parents[1]


def query(market: str, currency: str, when: datetime) -> PolicyQuery:
    return PolicyQuery(market=market, currency=currency, as_of=when)


def test_version_resolution_uses_effective_interval_and_returns_source_hash():
    catalog = load_default_policy_catalog()
    old = catalog.resolve(query("US", "USD", datetime(2026, 9, 30, 23, 59, tzinfo=timezone.utc)))
    current = catalog.resolve(query("US", "USD", datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)))

    assert old.status is PolicyResolutionStatus.RESOLVED
    assert old.policy is not None and old.policy.version == "1.0"
    assert old.sources[0].source_ref == "policies/northstar_v1.json"
    assert old.sources[0].snapshot_hash == old.policy.content_hash()
    assert current.status is PolicyResolutionStatus.RESOLVED
    assert current.policy is not None and current.policy.version == "1.1"
    assert current.policy.max_change_percent == Decimal("8.00")
    assert current.sources[0].source_ref == "policies/northstar_us_v1_1.json"


def test_effective_from_is_inclusive_and_effective_until_is_exclusive():
    catalog = load_default_policy_catalog()
    boundary = datetime(2026, 10, 1, 0, 0, tzinfo=timezone.utc)
    result = catalog.resolve(query("US", "USD", boundary))
    assert result.status is PolicyResolutionStatus.RESOLVED
    assert result.policy is not None and result.policy.version == "1.1"


@pytest.mark.parametrize(
    ("market", "currency", "expected_policy_id"),
    [("UK", "GBP", "NORTHSTAR-MKT-BUDGET-UK"), ("IN", "INR", "NORTHSTAR-MKT-BUDGET-IN")],
)
def test_market_and_currency_scope_resolve_exact_local_policy(market, currency, expected_policy_id):
    result = load_default_policy_catalog().resolve(
        query(market, currency, datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc))
    )
    assert result.status is PolicyResolutionStatus.RESOLVED
    assert result.policy is not None and result.policy.policy_id == expected_policy_id
    assert result.policy.currency == currency


def test_missing_scope_returns_no_match_without_guessing():
    result = load_default_policy_catalog().resolve(
        query("UK", "USD", datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc))
    )
    assert result.status is PolicyResolutionStatus.NO_MATCH
    assert result.policy is None
    assert result.sources == ()


def test_overlapping_applicable_documents_return_conflict_and_no_selected_policy():
    catalog = load_default_policy_catalog()
    current = catalog.resolve(query("US", "USD", datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc))).policy
    assert current is not None
    overlapping = current.model_copy(update={
        "policy_id": "NORTHSTAR-EMERGENCY-BUDGET",
        "source_ref": "policies/northstar_emergency.json",
        "max_daily_budget": Decimal("10000.00"),
    })
    conflict = PolicyCatalog([*catalog.documents, overlapping]).resolve(
        query("US", "USD", datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc))
    )
    assert conflict.status is PolicyResolutionStatus.CONFLICT
    assert conflict.policy is None
    assert len(conflict.sources) == 2


def test_duplicate_policy_identity_and_invalid_query_are_rejected():
    catalog = load_default_policy_catalog()
    first = catalog.documents[0]
    with pytest.raises(DuplicatePolicyVersion):
        PolicyCatalog([first, first])
    with pytest.raises(ValidationError):
        PolicyQuery(market="US", currency="USD", as_of=datetime(2026, 12, 25, 12, 0))


def test_milestone_scenarios_are_unique_and_cover_policy_failure_classes():
    scenarios = json.loads((ROOT / "scenarios/milestone3.json").read_text(encoding="utf-8"))
    assert len(scenarios) == 8
    assert len({case["id"] for case in scenarios}) == 8
    assert {case["category"] for case in scenarios} >= {
        "policy_version", "market_currency", "policy_conflict", "budget_validation",
        "freshness", "sample_size",
    }
