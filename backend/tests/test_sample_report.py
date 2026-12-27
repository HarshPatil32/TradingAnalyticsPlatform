"""The saved sample report must match what the API returns for its CSV today."""

import json
from pathlib import Path

from csv_analyzer import analyze_uploaded_trades, build_api_response

FRONTEND = Path(__file__).resolve().parents[2] / "frontend"


def test_sample_report_is_up_to_date(monkeypatch):
    monkeypatch.setattr("csv_analyzer.fetch_benchmark", lambda *_: None)
    csv_text = (FRONTEND / "public" / "sample-trades.csv").read_text()
    fresh = build_api_response(analyze_uploaded_trades(csv_text))
    saved = json.loads((FRONTEND / "src" / "data" / "sampleReport.json").read_text())

    assert saved.pop("is_sample") is True
    for benchmark in ("spy_benchmark", "qqq_benchmark"):
        assert saved.pop(benchmark)["total_return_pct"] is not None
        fresh.pop(benchmark)
    assert (
        saved == fresh
    ), "Out of date: run python backend/scripts/build_sample_report.py"
