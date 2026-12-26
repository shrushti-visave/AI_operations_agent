"""Show deterministic policy resolution and source attribution for a synthetic case."""

from datetime import datetime, timezone

from autonomous_ops.models import PolicyQuery
from autonomous_ops.policy_catalog import load_default_policy_catalog


def main() -> None:
    query = PolicyQuery(
        market="US",
        currency="USD",
        as_of=datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc),
    )
    result = load_default_policy_catalog().resolve(query)
    print(result.model_dump_json(indent=2))


if __name__ == "__main__":
    main()
