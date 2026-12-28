"""Rebuild the "Try Sample Data" report from frontend/public/sample-trades.csv.

Run this whenever the API response or cost defaults change (needs network access for
the SPY/QQQ comparison):

    python backend/scripts/build_sample_report.py
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from csv_analyzer import analyze_uploaded_trades, build_api_response  # noqa: E402

SAMPLE_CSV = ROOT / "frontend" / "public" / "sample-trades.csv"
SAMPLE_REPORT = ROOT / "frontend" / "src" / "data" / "sampleReport.json"


def main() -> None:
    result = analyze_uploaded_trades(SAMPLE_CSV.read_text())
    if result.get("error"):
        raise SystemExit(result["error"])
    if not result["spy_benchmark"] or not result["qqq_benchmark"]:
        raise SystemExit("Benchmark data was unavailable; try again with network.")
    report = {**build_api_response(result), "is_sample": True}
    SAMPLE_REPORT.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
