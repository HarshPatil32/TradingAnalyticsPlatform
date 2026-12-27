"""Tests for what /analyze-trades charges, rejects, and sends back."""

import json

import pytest

import csv_analyzer
from app import app
from csv_analyzer import MAX_ISSUES_PER_TYPE, analyze_uploaded_trades

HEADER = "date,symbol,action,price,shares\n"
ROUND_TRIP = "2024-01-02,AAPL,BUY,100,10\n2024-01-10,AAPL,SELL,110,10\n"


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr("csv_analyzer.fetch_benchmark", lambda *_: None)
    monkeypatch.setattr("app._rate_limit_store", {})


def _post(csv_text):
    return app.test_client().post("/analyze-trades", json={"csv_data": csv_text})


class TestCostsOnClosedTradesOnly:
    def test_open_buys_and_unmatched_sells_add_no_costs(self):
        extra = "2024-01-03,MSFT,SELL,400,50\n2024-01-20,NVDA,BUY,500,30\n"
        closed_only = analyze_uploaded_trades(HEADER + ROUND_TRIP, 1.0)
        with_extra = analyze_uploaded_trades(HEADER + ROUND_TRIP + extra, 1.0)
        for section, total in (
            ("commissions", "total_commission_usd"),
            ("slippage", "total_slippage_usd"),
            ("bid_ask_spread", "total_spread_usd"),
        ):
            assert closed_only[section][total] > 0
            assert with_extra[section][total] == closed_only[section][total]

    def test_no_closed_trades_means_no_costs(self):
        result = analyze_uploaded_trades(HEADER + "2024-01-02,AAPL,BUY,100,10\n", 1.0)
        assert result["commissions"]["total_commission_usd"] == 0
        assert result["slippage"]["total_slippage_usd"] == 0
        assert result["bid_ask_spread"]["total_spread_usd"] == 0


class TestRejectedFiles:
    def test_headers_only_file_is_an_error(self):
        resp = _post(HEADER)
        assert resp.status_code == 400
        assert "no buy or sell trades" in resp.get_json()["error"]

    def test_robinhood_export_without_trades_is_an_error(self):
        resp = _post(
            "Activity Date,Process Date,Settle Date,Instrument,Description,"
            "Trans Code,Quantity,Price,Amount\n"
            "1/3/2024,1/3/2024,1/3/2024,AAPL,Cash Div,CDIV,,,$1.00\n"
        )
        assert resp.status_code == 400
        assert "no buy or sell trades" in resp.get_json()["error"]

    def test_row_cap(self, monkeypatch):
        monkeypatch.setattr(csv_analyzer, "MAX_TRADE_ROWS", 2)
        assert _post(HEADER + ROUND_TRIP).status_code == 200
        resp = _post(HEADER + ROUND_TRIP + "2024-02-01,AAPL,BUY,100,1\n")
        assert resp.status_code == 400
        assert "more than 2 trades" in resp.get_json()["error"]


class TestSlimResponse:
    def test_drops_bulky_fields_and_keeps_totals(self):
        body = _post(HEADER + ROUND_TRIP).get_json()
        assert "trades" not in body
        assert body["num_trades"] == 2
        assert "per_trade_breakdown" not in body["slippage"]
        assert "per_trade_breakdown" not in body["bid_ask_spread"]
        assert body["slippage"]["total_slippage_usd"] > 0
        assert len(body["pnl"]["trade_pnl"]) == 1

    def test_repeated_issues_are_capped_but_counted(self):
        n = MAX_ISSUES_PER_TYPE + 25
        sells = "".join(f"2024-01-02,AAPL,SELL,{100 + i},1\n" for i in range(n))
        buys = "".join(f"2024-01-03,MSFT,BUY,{100 + i},1\n" for i in range(n))
        body = _post(HEADER + sells + buys).get_json()
        unmatched = [w for w in body["warnings"] if w["type"] == "unmatched_sell"]
        assert len(unmatched) == MAX_ISSUES_PER_TYPE
        assert len(body["notices"]) == MAX_ISSUES_PER_TYPE
        assert body["issue_counts"]["unmatched_sell"] == n
        assert body["issue_counts"]["unclosed_position"] == n

    def test_summary_uploads_are_unchanged(self):
        body = _post(
            "initial_capital,final_balance,num_trades,win_rate,start_date,end_date\n"
            "1000,1100,40,0.6,2024-01-01,2024-06-01\n"
        ).get_json()
        assert body["format"] == "summary"
        assert "issue_counts" not in body

    def test_response_stays_small_for_many_rows(self):
        rows = "".join(
            f"2024-01-02,AAPL,BUY,{100 + i},1\n2024-01-03,AAPL,SELL,{101 + i},1\n"
            for i in range(1000)
        )
        body = _post(HEADER + rows).get_json()
        assert len(json.dumps(body)) < 300_000
