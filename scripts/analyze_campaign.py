"""Small runnable demo for the read-only analytics milestone."""

from datetime import date

from autonomous_ops.analytics import load_default_analytics
from autonomous_ops.models import CampaignAnalysisRequest


def main() -> None:
    service = load_default_analytics()
    try:
        report = service.analyze(
            CampaignAnalysisRequest(
                campaign_id="NS-US-SEARCH-01",
                window_start=date(2026, 12, 16),
                window_end=date(2026, 12, 22),
            )
        )
        print(report.model_dump_json(indent=2))
    finally:
        service.close()


if __name__ == "__main__":
    main()
