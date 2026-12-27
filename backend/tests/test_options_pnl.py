"""Tests for calculate_options_pnl()."""

import math

from options_analyzer import calculate_options_pnl


def _opt(
    date="2024-01-01",
    underlying="AAPL",
    option_type="CALL",
    action="BTO",
    strike=185.0,
    expiration="2024-03-15",
    contracts=1,
    premium=2.50,
    multiplier=100,
    fees=0.0,
):
    return {
        "date": date,
        "underlying": underlying,
        "option_type": option_type,
        "action": action,
        "strike": strike,
        "expiration": expiration,
        "contracts": contracts,
        "premium": premium,
        "multiplier": multiplier,
        "fees": fees,
    }


class TestCalculateOptionsPnlEmpty:
    def test_empty_trades(self):
        result = calculate_options_pnl([])
        assert result["trade_pnl"] == []
        assert result["total_pnl"] == 0.0
        assert result["avg_holding_days_winners"] is None
        assert result["avg_holding_days_losers"] is None


class TestCalculateOptionsPnlLong:
    def test_long_winner(self):
        trades = [
            _opt(action="BTO", date="2024-01-01", premium=2.0, fees=1.0),
            _opt(action="STC", date="2024-01-11", premium=4.0, fees=0.5),
        ]
        result = calculate_options_pnl(trades)
        assert len(result["trade_pnl"]) == 1
        row = result["trade_pnl"][0]
        assert row["pnl"] == (4.0 - 2.0) * 100 - 1.5
        assert row["close_action"] == "STC"
        assert row["open_premium"] == 2.0
        assert row["cost"] == 200.0
        assert result["total_pnl"] == row["pnl"]
        assert row["cumulative_pnl"] == row["pnl"]

    def test_long_loser(self):
        trades = [
            _opt(action="BTO", date="2024-01-01", premium=3.0),
            _opt(action="STC", date="2024-01-21", premium=1.0),
        ]
        result = calculate_options_pnl(trades)
        assert result["trade_pnl"][0]["pnl"] == (1.0 - 3.0) * 100


class TestCalculateOptionsPnlShort:
    def test_short_winner(self):
        trades = [
            _opt(action="STO", date="2024-01-01", premium=3.0),
            _opt(action="BTC", date="2024-01-15", premium=1.0),
        ]
        result = calculate_options_pnl(trades)
        row = result["trade_pnl"][0]
        assert row["pnl"] == (3.0 - 1.0) * 100
        assert row["open_premium"] == 3.0
        assert row["cost"] == 300.0

    def test_short_loser(self):
        trades = [
            _opt(action="STO", date="2024-01-01", premium=1.0),
            _opt(action="BTC", date="2024-01-15", premium=4.0),
        ]
        result = calculate_options_pnl(trades)
        assert result["trade_pnl"][0]["pnl"] == (1.0 - 4.0) * 100


class TestCalculateOptionsPnlExpiry:
    def test_long_expires_worthless(self):
        trades = [
            _opt(action="BTO", date="2024-01-01", premium=2.5),
            _opt(action="OEXP", date="2024-01-19", premium=0.0),
        ]
        result = calculate_options_pnl(trades)
        assert len(result["trade_pnl"]) == 1
        assert result["trade_pnl"][0]["pnl"] == -250.0
        assert result["trade_pnl"][0]["close_action"] == "OEXP"

    def test_oexp_ignores_nonzero_close_premium(self):
        trades = [
            _opt(action="BTO", date="2024-01-01", premium=2.0),
            _opt(action="OEXP", date="2024-01-19", premium=5.0),
        ]
        result = calculate_options_pnl(trades)
        assert result["trade_pnl"][0]["pnl"] == -200.0

    def test_short_expires_full_win(self):
        trades = [
            _opt(action="STO", date="2024-01-01", premium=2.0),
            _opt(action="OEXP", date="2024-01-19", premium=0.0),
        ]
        result = calculate_options_pnl(trades)
        assert result["trade_pnl"][0]["pnl"] == 200.0

    def test_oasgn_excluded_from_pnl(self):
        trades = [
            _opt(action="BTO", date="2024-01-01", premium=2.0),
            _opt(action="OASGN", date="2024-01-19", premium=0.0),
        ]
        result = calculate_options_pnl(trades)
        assert result["trade_pnl"] == []

    def test_oasgn_consumes_open_then_next_pair_prices(self):
        trades = [
            _opt(action="BTO", date="2024-01-01", premium=2.0, strike=185.0),
            _opt(action="OASGN", date="2024-01-10", premium=0.0, strike=185.0),
            _opt(action="BTO", date="2024-01-11", premium=1.0, strike=185.0),
            _opt(action="STC", date="2024-01-20", premium=3.0, strike=185.0),
        ]
        result = calculate_options_pnl(trades)
        assert len(result["trade_pnl"]) == 1
        assert result["trade_pnl"][0]["pnl"] == 200.0


class TestCalculateOptionsPnlPairing:
    def test_unmatched_close_ignored(self):
        trades = [_opt(action="STC", date="2024-01-10", premium=3.0)]
        assert calculate_options_pnl(trades)["trade_pnl"] == []

    def test_unpaired_open_excluded(self):
        trades = [_opt(action="BTO", date="2024-01-01", premium=2.0)]
        assert calculate_options_pnl(trades)["trade_pnl"] == []

    def test_fifo_different_strikes(self):
        trades = [
            _opt(action="BTO", strike=180.0, date="2024-01-01", premium=1.0),
            _opt(action="BTO", strike=190.0, date="2024-01-02", premium=2.0),
            _opt(action="STC", strike=180.0, date="2024-01-10", premium=2.0),
            _opt(action="STC", strike=190.0, date="2024-01-12", premium=4.0),
        ]
        pnls = [r["pnl"] for r in calculate_options_pnl(trades)["trade_pnl"]]
        assert pnls == [100.0, 200.0]

    def test_fifo_same_key_open_order(self):
        trades = [
            _opt(action="BTO", date="2024-01-01", premium=1.0),
            _opt(action="BTO", date="2024-01-02", premium=3.0),
            _opt(action="STC", date="2024-01-10", premium=2.0),
            _opt(action="STC", date="2024-01-12", premium=5.0),
        ]
        pnls = [r["pnl"] for r in calculate_options_pnl(trades)["trade_pnl"]]
        assert pnls == [100.0, 200.0]


class TestCalculateOptionsPnlContractsAndMultiplier:
    def test_close_more_contracts_clamped_to_open(self):
        trades = [
            _opt(action="BTO", contracts=1, premium=2.0),
            _opt(action="STC", contracts=3, premium=4.0),
        ]
        result = calculate_options_pnl(trades)
        assert len(result["trade_pnl"]) == 1
        assert result["trade_pnl"][0]["pnl"] == (4.0 - 2.0) * 100
        assert result["trade_pnl"][0]["contracts"] == 1

    def test_multi_contract_trade(self):
        trades = [
            _opt(action="BTO", contracts=2, premium=1.5, multiplier=100),
            _opt(action="STC", contracts=2, premium=2.5),
        ]
        result = calculate_options_pnl(trades)
        row = result["trade_pnl"][0]
        assert row["pnl"] == (2.5 - 1.5) * 2 * 100
        assert row["open_premium"] == 1.5
        assert row["cost"] == 300.0

    def test_custom_multiplier(self):
        trades = [
            _opt(action="BTO", premium=1.0, multiplier=10),
            _opt(action="STC", premium=2.0, multiplier=10),
        ]
        result = calculate_options_pnl(trades)
        assert result["trade_pnl"][0]["pnl"] == 10.0

    def test_short_with_fees(self):
        trades = [
            _opt(action="STO", premium=3.0, fees=2.0),
            _opt(action="BTC", premium=1.0, fees=1.0),
        ]
        result = calculate_options_pnl(trades)
        assert result["trade_pnl"][0]["pnl"] == (3.0 - 1.0) * 100 - 3.0


class TestCalculateOptionsPnlInvalidInputs:
    def test_nan_premium_skips_pair(self):
        trades = [
            _opt(action="BTO", premium=2.0),
            _opt(action="STC", premium=float("nan")),
        ]
        assert calculate_options_pnl(trades)["trade_pnl"] == []

    def test_bool_premium_skips_pair(self):
        trades = [
            _opt(action="BTO", premium=True),
            _opt(action="STC", premium=3.0),
        ]
        assert calculate_options_pnl(trades)["trade_pnl"] == []

    def test_invalid_multiplier_skips_pair(self):
        trades = [
            _opt(action="BTO", premium=2.0, multiplier=0),
            _opt(action="STC", premium=4.0),
        ]
        assert calculate_options_pnl(trades)["trade_pnl"] == []


class TestCalculateOptionsPnlHoldingDays:
    def test_avg_holding_days_winners_and_losers(self):
        winner_strike = 180.0
        loser_strike = 190.0
        trades = []
        for i in range(3):
            day = i + 1
            trades.append(
                _opt(
                    action="BTO",
                    date=f"2024-01-{day:02d}",
                    premium=1.0,
                    strike=winner_strike,
                )
            )
            trades.append(
                _opt(
                    action="STC",
                    date=f"2024-01-{day + 5:02d}",
                    premium=3.0,
                    strike=winner_strike,
                )
            )
        loser_exp = "2024-04-15"
        for i in range(3):
            day = i + 1
            trades.append(
                _opt(
                    action="BTO",
                    date=f"2024-02-{day:02d}",
                    premium=3.0,
                    strike=loser_strike,
                    expiration=loser_exp,
                )
            )
            trades.append(
                _opt(
                    action="STC",
                    date=f"2024-02-{day + 10:02d}",
                    premium=1.0,
                    strike=loser_strike,
                    expiration=loser_exp,
                )
            )
        result = calculate_options_pnl(trades)
        assert result["avg_holding_days_winners"] == 5.0
        assert result["avg_holding_days_losers"] == 10.0

    def test_breakeven_excluded_from_holding_avgs(self):
        trades = [
            _opt(action="BTO", date="2024-01-01", premium=1.0, strike=180.0),
            _opt(action="STC", date="2024-01-06", premium=3.0, strike=180.0),
            _opt(action="BTO", date="2024-01-01", premium=2.0, strike=190.0),
            _opt(action="STC", date="2024-01-06", premium=2.0, strike=190.0),
            _opt(action="BTO", date="2024-02-01", premium=3.0, strike=195.0),
            _opt(action="STC", date="2024-02-11", premium=1.0, strike=195.0),
        ]
        result = calculate_options_pnl(trades)
        assert result["avg_holding_days_winners"] == 5.0
        assert result["avg_holding_days_losers"] == 10.0


class TestCalculateOptionsPnlEquityCurve:
    def test_equity_curve_sorted_by_close_date(self):
        trades = [
            _opt(action="BTO", date="2024-01-01", premium=1.0),
            _opt(action="BTO", date="2024-01-01", premium=1.0, strike=190.0),
            _opt(action="STC", date="2024-01-20", premium=2.0, strike=190.0),
            _opt(action="STC", date="2024-01-10", premium=2.0),
        ]
        curve = calculate_options_pnl(trades)["equity_curve"]
        dates = [c["date"] for c in curve]
        assert dates == ["2024-01-10", "2024-01-20"]
        assert curve[1]["cumulative_pnl"] == 200.0


class TestCalculateOptionsPnlTotalReturn:
    def test_total_return_pct_on_open_premium(self):
        trades = [
            _opt(action="BTO", premium=2.0),
            _opt(action="STC", premium=4.0),
        ]
        result = calculate_options_pnl(trades)
        pnl = 200.0
        deployed = 2.0 * 100
        assert result["total_pnl"] == pnl
        assert result["total_return_pct"] == round(pnl / deployed * 100, 4)

    def test_total_return_short_uses_open_premium_denominator(self):
        trades = [
            _opt(action="STO", premium=3.0),
            _opt(action="BTC", premium=1.0),
        ]
        result = calculate_options_pnl(trades)
        pnl = 200.0
        deployed = 3.0 * 100
        assert result["total_return_pct"] == round(pnl / deployed * 100, 4)
        assert not math.isnan(result["total_return_pct"])


class TestCalculateOptionsPnlLotMatching:
    def test_partial_closes_use_remaining_contracts(self):
        trades = [
            _opt(action="BTO", date="2024-01-01", contracts=5, premium=1.0),
            _opt(action="STC", date="2024-01-05", contracts=2, premium=2.0),
            _opt(action="STC", date="2024-01-08", contracts=3, premium=2.0),
        ]
        result = calculate_options_pnl(trades)
        assert [r["contracts"] for r in result["trade_pnl"]] == [2, 3]
        assert result["total_pnl"] == 500.0

    def test_scale_in_closed_at_once(self):
        trades = [
            _opt(action="BTO", date="2024-01-01", contracts=1, premium=1.0),
            _opt(action="BTO", date="2024-01-02", contracts=1, premium=1.5),
            _opt(action="STC", date="2024-01-10", contracts=2, premium=2.0),
        ]
        result = calculate_options_pnl(trades)
        assert [r["open_date"] for r in result["trade_pnl"]] == [
            "2024-01-01",
            "2024-01-02",
        ]
        assert result["total_pnl"] == 150.0

    def test_newest_first_rows_pair_like_oldest_first(self):
        oldest_first = [
            _opt(action="BTO", date="2024-01-01", premium=1.0),
            _opt(action="STC", date="2024-01-05", premium=2.0),
            _opt(action="STO", date="2024-01-06", strike=190.0, premium=3.0),
            _opt(action="BTC", date="2024-01-09", strike=190.0, premium=1.0),
        ]
        forward = calculate_options_pnl(oldest_first)
        backward = calculate_options_pnl(list(reversed(oldest_first)))
        assert backward["total_pnl"] == forward["total_pnl"] == 300.0
        assert backward["trade_pnl"] == forward["trade_pnl"]

    def test_same_day_open_and_close_listed_close_first(self):
        trades = [
            _opt(action="STC", date="2024-01-02", premium=2.0),
            _opt(action="BTO", date="2024-01-02", premium=1.0),
        ]
        assert calculate_options_pnl(trades)["total_pnl"] == 100.0

    def test_fees_split_across_partial_closes(self):
        trades = [
            _opt(action="BTO", date="2024-01-01", contracts=4, premium=1.0, fees=4.0),
            _opt(action="STC", date="2024-01-05", contracts=1, premium=1.0, fees=1.0),
            _opt(action="STC", date="2024-01-06", contracts=3, premium=1.0, fees=1.0),
        ]
        pnls = [r["pnl"] for r in calculate_options_pnl(trades)["trade_pnl"]]
        assert pnls == [-2.0, -4.0]
