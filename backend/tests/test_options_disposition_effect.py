"""Disposition effect for options (shared check + P&L-derived holding stats)."""

import pytest

from options_analyzer import (
    calculate_options_pnl,
    check_options_disposition_effect,
)


def _opt(
    date="2024-01-01",
    action="BTO",
    premium=2.50,
    strike=185.0,
    expiration="2024-03-15",
):
    return {
        "date": date,
        "underlying": "AAPL",
        "option_type": "CALL",
        "action": action,
        "strike": strike,
        "expiration": expiration,
        "contracts": 1,
        "premium": premium,
        "multiplier": 100,
        "fees": 0.0,
    }


def _make_pnl_data(avg_winner_days, avg_loser_days, num_winners=5, num_losers=5):
    trade_pnl = [{"pnl": 10.0} for _ in range(num_winners)] + [
        {"pnl": -10.0} for _ in range(num_losers)
    ]
    return {
        "trade_pnl": trade_pnl,
        "avg_holding_days_winners": avg_winner_days,
        "avg_holding_days_losers": avg_loser_days,
    }


def _five_winners_five_losers():
    """Winners held 5 days, losers held 20 days (ratio 4.0)."""
    trades = []
    winner_strike = 180.0
    loser_strike = 190.0
    loser_exp = "2024-04-15"
    for i in range(5):
        d = i + 1
        trades.append(
            _opt(
                action="BTO",
                date=f"2024-01-{d:02d}",
                premium=1.0,
                strike=winner_strike,
            )
        )
        trades.append(
            _opt(
                action="STC",
                date=f"2024-01-{d + 5:02d}",
                premium=3.0,
                strike=winner_strike,
            )
        )
    for i in range(5):
        d = i + 1
        trades.append(
            _opt(
                action="BTO",
                date=f"2024-02-{d:02d}",
                premium=3.0,
                strike=loser_strike,
                expiration=loser_exp,
            )
        )
        trades.append(
            _opt(
                action="STC",
                date=f"2024-02-{d + 20:02d}",
                premium=1.0,
                strike=loser_strike,
                expiration=loser_exp,
            )
        )
    return trades


class TestCheckOptionsDispositionEffectPassthrough:
    def test_triggered_warning_shape(self):
        pnl = _make_pnl_data(5.0, 20.0)
        warning = check_options_disposition_effect(pnl)
        assert warning is not None
        assert warning["type"] == "disposition_effect"
        assert warning["level"] == "warning"

    def test_below_threshold_returns_none(self):
        pnl = _make_pnl_data(10.0, 12.0)
        assert check_options_disposition_effect(pnl) is None

    @pytest.mark.parametrize(
        "num_winners,num_losers",
        [(4, 5), (5, 4)],
    )
    def test_too_few_on_either_side(self, num_winners, num_losers):
        pnl = _make_pnl_data(5.0, 20.0, num_winners=num_winners, num_losers=num_losers)
        assert check_options_disposition_effect(pnl) is None

    def test_no_winners_avg_returns_none(self):
        pnl = _make_pnl_data(None, 20.0, num_winners=0, num_losers=5)
        assert check_options_disposition_effect(pnl) is None

    def test_triggers_at_exact_threshold(self):
        pnl = _make_pnl_data(10.0, 15.0)
        assert check_options_disposition_effect(pnl) is not None

    def test_just_below_threshold(self):
        pnl = _make_pnl_data(10.0, 14.9)
        assert check_options_disposition_effect(pnl) is None


class TestOptionsDispositionFromPnl:
    def test_holding_stats_populated(self):
        pnl = calculate_options_pnl(_five_winners_five_losers())
        assert pnl["avg_holding_days_winners"] == 5.0
        assert pnl["avg_holding_days_losers"] == 20.0

    def test_warning_triggered(self):
        pnl = calculate_options_pnl(_five_winners_five_losers())
        warning = check_options_disposition_effect(pnl)
        assert warning is not None
        assert warning["type"] == "disposition_effect"
        assert "disposition effect" in warning["message"].lower()

    def test_winners_held_longer_no_warning(self):
        trades = []
        winner_strike = 180.0
        loser_strike = 190.0
        loser_exp = "2024-04-15"
        for i in range(5):
            d = i + 1
            trades.append(
                _opt(
                    action="BTO",
                    date=f"2024-01-{d:02d}",
                    premium=1.0,
                    strike=winner_strike,
                )
            )
            trades.append(
                _opt(
                    action="STC",
                    date=f"2024-01-{d + 20:02d}",
                    premium=3.0,
                    strike=winner_strike,
                )
            )
        for i in range(5):
            d = i + 1
            trades.append(
                _opt(
                    action="BTO",
                    date=f"2024-02-{d:02d}",
                    premium=3.0,
                    strike=loser_strike,
                    expiration=loser_exp,
                )
            )
            trades.append(
                _opt(
                    action="STC",
                    date=f"2024-02-{d + 5:02d}",
                    premium=1.0,
                    strike=loser_strike,
                    expiration=loser_exp,
                )
            )
        pnl = calculate_options_pnl(trades)
        assert check_options_disposition_effect(pnl) is None
