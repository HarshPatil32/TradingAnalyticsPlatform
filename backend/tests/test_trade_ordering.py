"""Trades must be paired in date order, whatever order the CSV lists them in."""

import pytest

from csv_analyzer import analyze_uploaded_trades, sort_trades_chronologically

HEADER = "date,symbol,action,price,shares"
OLDEST_FIRST = [
    "2024-01-02,AAPL,BUY,100,10",
    "2024-01-10,AAPL,SELL,110,10",
    "2024-02-01,MSFT,BUY,200,5",
    "2024-02-15,MSFT,SELL,190,5",
]

RH_HEADER = (
    "Activity Date,Process Date,Settle Date,Instrument,Description,"
    "Trans Code,Quantity,Price,Amount"
)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    monkeypatch.setattr("csv_analyzer.fetch_benchmark", lambda *_: None)


def _csv(rows, header=HEADER):
    return "\n".join([header, *rows]) + "\n"


def _rh_row(date, symbol, code, qty, price):
    return f"{date},{date},{date},{symbol},{symbol} Inc,{code},{qty},${price},$1.00"


def _types(result):
    return [w["type"] for w in result["warnings"]]


@pytest.mark.parametrize(
    "rows",
    [
        OLDEST_FIRST,
        OLDEST_FIRST[::-1],
        [OLDEST_FIRST[1], OLDEST_FIRST[2], OLDEST_FIRST[0], OLDEST_FIRST[3]],
    ],
    ids=["oldest-first", "newest-first", "shuffled"],
)
def test_row_order_does_not_change_the_result(rows):
    result = analyze_uploaded_trades(_csv(rows))
    assert result["pnl"]["total_pnl"] == pytest.approx(50.0)
    assert len(result["pnl"]["trade_pnl"]) == 2
    assert result["notices"] == []
    assert "unmatched_sell" not in _types(result)


def test_newest_first_file_keeps_same_day_round_trip_order():
    # Bought then sold on Jan 3; a newest-first file lists the SELL above the BUY.
    rows = [
        "2024-01-05,MSFT,BUY,200,1",
        "2024-01-03,AAPL,SELL,105,10",
        "2024-01-03,AAPL,BUY,100,10",
    ]
    result = analyze_uploaded_trades(_csv(rows))
    assert result["pnl"]["total_pnl"] == pytest.approx(50.0)
    assert "unmatched_sell" not in _types(result)


def test_robinhood_newest_first_export_closes_every_round_trip():
    rows = [
        _rh_row("3/5/2024", "TSLA", "Sell", 5, "180.00"),
        _rh_row("2/20/2024", "AAPL", "Sell", 10, "195.00"),
        _rh_row("2/1/2024", "TSLA", "Buy", 5, "200.00"),
        _rh_row("1/15/2024", "AAPL", "Buy", 10, "185.00"),
    ]
    result = analyze_uploaded_trades(_csv(rows, RH_HEADER))
    assert result["pnl"]["total_pnl"] == pytest.approx(0.0)
    assert len(result["pnl"]["trade_pnl"]) == 2
    assert result["notices"] == []


def test_robinhood_export_covering_one_day_is_read_newest_first():
    rows = [
        _rh_row("1/3/2024", "AAPL", "Sell", 10, "105.00"),
        _rh_row("1/3/2024", "AAPL", "Buy", 10, "100.00"),
    ]
    result = analyze_uploaded_trades(_csv(rows, RH_HEADER))
    assert result["pnl"]["total_pnl"] == pytest.approx(50.0)


def test_sort_does_not_modify_its_input():
    trades = [{"date": "2024-02-01"}, {"date": "2024-01-01"}]
    assert [t["date"] for t in sort_trades_chronologically(trades)] == [
        "2024-01-01",
        "2024-02-01",
    ]
    assert trades[0]["date"] == "2024-02-01"
