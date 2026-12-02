"""Overtrading warning for options (shared check_overtrading rules)."""

from datetime import date, timedelta

import options_costs
from csv_analyzer import (
    MIN_TRADES_FOR_FREQUENCY_SIGNAL,
    OVERTRADING_COST_DRAG_THRESHOLD,
)
from options_analyzer import calculate_options_pnl, check_options_overtrading

COMMISSIONS = {"total_commission_usd": 5.0}
SLIPPAGE = {"total_slippage_usd": 8.0}
SPREAD = {"total_spread_usd": 2.0}
TOTAL_COSTS = 15.0


def _make_pnl(num_trades: int, total_pnl: float, span_days: int = 365) -> dict:
    start = date(2023, 1, 1)
    trades = []
    for i in range(num_trades):
        buy = start + timedelta(days=i * (span_days // max(num_trades, 1)))
        sell = buy + timedelta(days=5)
        trades.append(
            {
                "buy_date": buy.strftime("%Y-%m-%d"),
                "sell_date": sell.strftime("%Y-%m-%d"),
                "pnl": total_pnl / num_trades,
            }
        )
    return {"trade_pnl": trades, "total_pnl": total_pnl}


class TestCheckOptionsOvertradingPassthrough:
    def test_fires_when_cost_drag_high(self):
        pnl = _make_pnl(25, total_pnl=50.0)
        warning = check_options_overtrading(pnl, COMMISSIONS, SLIPPAGE, SPREAD)
        assert warning is not None
        assert warning["type"] == "overtrading"
        assert warning["level"] == "warning"

    def test_none_when_too_few_trades(self):
        pnl = _make_pnl(19, total_pnl=50.0)
        assert check_options_overtrading(pnl, COMMISSIONS, SLIPPAGE, SPREAD) is None

    def test_matches_stock_cost_drag_pct(self):
        pnl = _make_pnl(25, total_pnl=50.0)
        warning = check_options_overtrading(pnl, COMMISSIONS, SLIPPAGE, SPREAD)
        assert abs(warning["cost_drag_pct"] - (TOTAL_COSTS / 50.0)) < 0.001

    def test_at_exact_threshold_fires(self):
        gross = TOTAL_COSTS / OVERTRADING_COST_DRAG_THRESHOLD
        pnl = _make_pnl(MIN_TRADES_FOR_FREQUENCY_SIGNAL, total_pnl=gross)
        assert check_options_overtrading(pnl, COMMISSIONS, SLIPPAGE, SPREAD) is not None


def _opt(leg_date, action, premium=1.0, strike=100.0, expiration="2024-06-21"):
    return {
        "date": leg_date,
        "underlying": "SPY",
        "option_type": "CALL",
        "action": action,
        "strike": strike,
        "expiration": expiration,
        "contracts": 1,
        "premium": premium,
        "multiplier": 100,
        "fees": 0.0,
    }


def _many_small_winner_round_trips(n: int) -> list[dict]:
    trades = []
    for i in range(n):
        d = i + 1
        trades.append(_opt(f"2024-01-{d:02d}", "BTO", premium=1.0))
        trades.append(_opt(f"2024-01-{d + 1:02d}", "STC", premium=1.01))
    return trades


class TestCheckOptionsOvertradingWithPnl:
    def test_pnl_rows_include_buy_sell_dates(self):
        pnl = calculate_options_pnl(_many_small_winner_round_trips(3))
        for row in pnl["trade_pnl"]:
            assert row.get("buy_date")
            assert row.get("sell_date")

    def test_high_frequency_low_profit_fires(self):
        legs = _many_small_winner_round_trips(25)
        pnl = calculate_options_pnl(legs)
        commissions = options_costs.calculate_options_commissions(legs, 0.65)
        slippage = options_costs.calculate_options_slippage(legs)
        spread = options_costs.calculate_options_bid_ask_spread(legs)
        warning = check_options_overtrading(pnl, commissions, slippage, spread)
        assert pnl["total_pnl"] > 0
        assert len(pnl["trade_pnl"]) >= MIN_TRADES_FOR_FREQUENCY_SIGNAL
        assert warning is not None
        assert warning["type"] == "overtrading"
