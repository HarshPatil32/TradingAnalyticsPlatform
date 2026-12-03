"""Tests for calculate_options_cost_drag_summary."""

import math
from datetime import date, timedelta

import pytest

import options_costs
from csv_analyzer import (
    MIN_TRADES_FOR_FREQUENCY_SIGNAL,
    OVERTRADING_COST_DRAG_THRESHOLD,
)
from options_analyzer import (
    calculate_options_pnl,
    check_options_overtrading,
    sum_options_reported_fees_usd,
)

COMMISSIONS = {"total_commission_usd": 5.0}
SLIPPAGE = {"total_slippage_usd": 8.0}
SPREAD = {"total_spread_usd": 2.0}
TOTAL_MODELLED = 15.0
ACCOUNT_SIZE = 10_000.0


def _pnl(total_pnl: float, num_trades: int = 25, span_days: int = 365) -> dict:
    start = date(2023, 1, 1)
    trades = []
    per = total_pnl / max(num_trades, 1)
    step = span_days // max(num_trades, 1)
    for i in range(num_trades):
        buy = start + timedelta(days=i * step)
        sell = buy + timedelta(days=5)
        trades.append(
            {
                "buy_date": buy.strftime("%Y-%m-%d"),
                "sell_date": sell.strftime("%Y-%m-%d"),
                "pnl": per,
            }
        )
    return {"trade_pnl": trades, "total_pnl": total_pnl}


def _summary(**kwargs):
    defaults = dict(
        pnl_data=_pnl(100.0),
        commissions=COMMISSIONS,
        slippage=SLIPPAGE,
        bid_ask_spread=SPREAD,
    )
    defaults.update(kwargs)
    return options_costs.calculate_options_cost_drag_summary(**defaults)


class TestOptionsCostDragSummaryBasics:
    def test_zero_trades(self):
        result = _summary(pnl_data={"trade_pnl": [], "total_pnl": 0.0})
        assert result["cost_per_trade_usd"] is None
        assert result["cost_drag_pct"] is None
        assert result["flagged"] is False
        assert "win_rate_pct" not in result

    def test_cost_per_trade(self):
        result = _summary(pnl_data=_pnl(200.0, num_trades=10))
        assert result["cost_per_trade_usd"] == pytest.approx(TOTAL_MODELLED / 10)

    def test_reported_fees_adjust_gross_and_total(self):
        trade_net = 90.0
        reported = 10.0
        result = _summary(pnl_data=_pnl(trade_net), reported_fees_usd=reported)
        assert result["gross_pnl_usd"] == pytest.approx(100.0)
        assert result["total_costs_usd"] == pytest.approx(TOTAL_MODELLED + reported)
        assert result["net_pnl_usd"] == pytest.approx(100.0 - TOTAL_MODELLED - reported)

    def test_negative_gross_no_drag_pct(self):
        result = _summary(pnl_data=_pnl(-50.0))
        assert result["cost_drag_pct"] is None
        assert result["flagged"] is False

    def test_zero_gross_no_drag_pct(self):
        pnl = _pnl(0.0, num_trades=5)
        for row in pnl["trade_pnl"]:
            row["pnl"] = 0.0
        result = _summary(pnl_data=pnl)
        assert result["cost_drag_pct"] is None


class TestOptionsCostDragSummaryFlagged:
    def test_too_few_trades_not_flagged(self):
        gross = 100.0
        result = _summary(
            pnl_data=_pnl(gross, num_trades=MIN_TRADES_FOR_FREQUENCY_SIGNAL - 1)
        )
        assert result["flagged"] is False

    def test_at_threshold_flagged(self):
        gross = TOTAL_MODELLED / OVERTRADING_COST_DRAG_THRESHOLD
        result = _summary(
            pnl_data=_pnl(gross, num_trades=MIN_TRADES_FOR_FREQUENCY_SIGNAL)
        )
        assert result["flagged"] is True

    def test_just_below_threshold_not_flagged(self):
        gross = (TOTAL_MODELLED / OVERTRADING_COST_DRAG_THRESHOLD) + 1.0
        result = _summary(
            pnl_data=_pnl(gross, num_trades=MIN_TRADES_FOR_FREQUENCY_SIGNAL)
        )
        drag = TOTAL_MODELLED / gross
        assert drag < OVERTRADING_COST_DRAG_THRESHOLD
        assert result["flagged"] is False

    def test_flagged_parity_with_check_overtrading(self):
        pnl = _pnl(50.0, num_trades=25)
        summary = _summary(pnl_data=pnl, reported_fees_usd=0.0)
        warning = check_options_overtrading(pnl, COMMISSIONS, SLIPPAGE, SPREAD)
        assert summary["flagged"] == (warning is not None)

    def test_reported_fees_can_change_flag(self):
        pnl = _pnl(80.0, num_trades=25)
        without = _summary(pnl_data=pnl, reported_fees_usd=0.0)
        with_fees = _summary(pnl_data=pnl, reported_fees_usd=10.0)
        assert with_fees["gross_pnl_usd"] == pytest.approx(90.0)
        assert with_fees["cost_drag_pct"] > without["cost_drag_pct"]


class TestOptionsCostDragSummaryTradesPerYear:
    def test_computed_with_dates(self):
        span_days = 365
        num_trades = 25
        pnl = _pnl(200.0, num_trades=num_trades, span_days=span_days)
        result = _summary(pnl_data=pnl)
        buys = [t["buy_date"] for t in pnl["trade_pnl"]]
        sells = [t["sell_date"] for t in pnl["trade_pnl"]]
        total_days = (
            date.fromisoformat(max(sells)) - date.fromisoformat(min(buys))
        ).days
        expected = round(num_trades * 252 / total_days, 1)
        assert result["trades_per_year"] == pytest.approx(expected)

    def test_none_without_dates(self):
        pnl = {
            "trade_pnl": [{"pnl": 1.0} for _ in range(25)],
            "total_pnl": 25.0,
        }
        result = _summary(pnl_data=pnl)
        assert result["trades_per_year"] is None

    def test_same_day_span_none(self):
        pnl = {
            "trade_pnl": [
                {
                    "buy_date": "2024-01-01",
                    "sell_date": "2024-01-01",
                    "pnl": 1.0,
                }
                for _ in range(25)
            ],
            "total_pnl": 25.0,
        }
        result = _summary(pnl_data=pnl)
        assert result["trades_per_year"] is None

    def test_non_dict_pnl_data_no_crash(self):
        result = options_costs.calculate_options_cost_drag_summary(
            "not a dict", COMMISSIONS, SLIPPAGE, SPREAD
        )
        assert result["trades_per_year"] is None


class TestOptionsCostDragSummaryAccountSize:
    def test_omitted_no_return_fields(self):
        result = _summary()
        for key in (
            "gross_return_pct",
            "total_costs_pct",
            "after_costs_profit_usd",
            "after_costs_pct",
        ):
            assert key not in result

    def test_with_account_size(self):
        result = _summary(account_size=ACCOUNT_SIZE)
        assert "gross_return_pct" in result
        assert "after_costs_pct" in result

    @pytest.mark.parametrize("bad_size", [0, -1.0, math.nan, True, "10000"])
    def test_invalid_account_size_raises(self, bad_size):
        with pytest.raises(ValueError, match="account_size"):
            _summary(account_size=bad_size)


class TestOptionsCostDragSummaryGuards:
    def test_bad_cost_dicts_treated_as_zero(self):
        result = options_costs.calculate_options_cost_drag_summary(
            _pnl(100.0),
            "bad",
            SLIPPAGE,
            SPREAD,
        )
        assert result["total_costs_usd"] == pytest.approx(
            SLIPPAGE["total_slippage_usd"] + SPREAD["total_spread_usd"]
        )

    @pytest.mark.parametrize("bad", [-1.0, math.nan, math.inf, True, "5"])
    def test_invalid_reported_fees_raises(self, bad):
        with pytest.raises(ValueError, match="reported_fees_usd"):
            _summary(reported_fees_usd=bad)

    def test_regulatory_in_components(self):
        regulatory = {"total_regulatory_fees_usd": 3.0}
        result = _summary(regulatory_fees=regulatory)
        assert result["components_usd"]["regulatory_fees"] == pytest.approx(3.0)
        assert result["total_costs_usd"] == pytest.approx(TOTAL_MODELLED + 3.0)


def _paired_opt(leg_date, action, fees=0.0, strike=100.0):
    return {
        "date": leg_date,
        "underlying": "SPY",
        "option_type": "CALL",
        "action": action,
        "strike": strike,
        "expiration": "2024-06-21",
        "contracts": 1,
        "premium": 2.0 if action == "BTO" else 2.5,
        "multiplier": 100,
        "fees": fees,
    }


class TestSumOptionsReportedFees:
    def test_sums_closed_pair_only(self):
        trades = [
            _paired_opt("2024-01-01", "BTO", fees=1.0),
            _paired_opt("2024-01-02", "STC", fees=2.5),
        ]
        assert sum_options_reported_fees_usd(trades) == pytest.approx(3.5)

    def test_ignores_unmatched_open_with_fees(self):
        trades = [
            _paired_opt("2024-01-01", "BTO", fees=50.0),
            _paired_opt("2024-01-02", "BTO", fees=1.0, strike=101.0),
            _paired_opt("2024-01-03", "STC", fees=2.0, strike=101.0),
        ]
        assert sum_options_reported_fees_usd(trades) == pytest.approx(3.0)

    def test_matches_pnl_fee_subtraction(self):
        trades = [
            _paired_opt("2024-01-01", "BTO", fees=1.0),
            _paired_opt("2024-01-02", "STC", fees=2.0),
        ]
        pnl = calculate_options_pnl(trades)
        reported = sum_options_reported_fees_usd(trades)
        assert pnl["total_pnl"] == pytest.approx(50.0 - 3.0)
        summary = options_costs.calculate_options_cost_drag_summary(
            pnl,
            {"total_commission_usd": 0.0},
            {"total_slippage_usd": 0.0},
            {"total_spread_usd": 0.0},
            reported_fees_usd=reported,
        )
        assert summary["gross_pnl_usd"] == pytest.approx(50.0)

    def test_invalid_fees_on_open_skips_pair(self):
        trades = [
            {
                "date": "2024-01-01",
                "underlying": "SPY",
                "option_type": "CALL",
                "action": "BTO",
                "strike": 100.0,
                "expiration": "2024-06-21",
                "contracts": 1,
                "premium": 2.0,
                "multiplier": 100,
                "fees": "bad",
            },
            _paired_opt("2024-01-02", "STC", fees=1.0),
        ]
        assert sum_options_reported_fees_usd(trades) == pytest.approx(0.0)


class TestOptionsCostDragIntegration:
    def test_matches_aggregate_plus_reported(self):
        trades = [
            {"action": "BTO", "contracts": 2, "premium": 3.0},
            {"action": "STC", "contracts": 2, "premium": 4.0},
        ]
        commissions = options_costs.calculate_options_commissions(trades, 0.65)
        slippage = options_costs.calculate_options_slippage(trades)
        spread = options_costs.calculate_options_bid_ask_spread(trades)
        regulatory = options_costs.calculate_options_regulatory_fees(trades)
        pnl = {"trade_pnl": [{"pnl": 200.0}], "total_pnl": 200.0}
        agg = options_costs.aggregate_options_total_costs(
            pnl, commissions, slippage, spread, regulatory_fees=regulatory
        )
        reported = 5.0
        summary = options_costs.calculate_options_cost_drag_summary(
            pnl,
            commissions,
            slippage,
            spread,
            regulatory_fees=regulatory,
            reported_fees_usd=reported,
        )
        assert summary["total_costs_usd"] == pytest.approx(
            agg["total_costs_usd"] + reported
        )
        assert summary["gross_pnl_usd"] == pytest.approx(200.0 + reported)


class TestSumOptionsReportedFeesLotMatching:
    def test_partial_closes_count_each_fee_once(self):
        trades = [
            {**_paired_opt("2024-01-01", "BTO", fees=4.0), "contracts": 4},
            {**_paired_opt("2024-01-05", "STC", fees=1.0), "contracts": 1},
            {**_paired_opt("2024-01-06", "STC", fees=1.0), "contracts": 3},
        ]
        assert sum_options_reported_fees_usd(trades) == pytest.approx(6.0)

    def test_newest_first_rows(self):
        trades = [
            _paired_opt("2024-01-02", "STC", fees=2.5),
            _paired_opt("2024-01-01", "BTO", fees=1.0),
        ]
        assert sum_options_reported_fees_usd(trades) == pytest.approx(3.5)
