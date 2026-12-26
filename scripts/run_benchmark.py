"""Run the checked-in deterministic evaluation matrix and write measured output."""

from pathlib import Path

from autonomous_ops.evaluation import run_benchmark


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    report = run_benchmark(
        root / "scenarios" / "milestone9.json",
        report_path=root / "reports" / "benchmark-results.json",
    )
    summary = {key: value for key, value in report.items() if key != "scenario_runs"}
    print(summary)


if __name__ == "__main__":
    main()
