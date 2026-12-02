"""Theta decay risk for long options held near expiration."""

import pytest

from options_analyzer import (
    THETA_DECAY_SHARE_THRESHOLD,
    THETA_DECAY_WINDOW_DTE,
    calculate_options_pnl,
    check_theta_decay_risk,
)


def _opt(
    date="2024-01-01",
    action="BTO",
    premium=2.50,
    strike=185.0,
    expiration="2024-03-15",
    contracts=1,
):
    return {
        "date": date,
        "underlying": "AAPL",
        "option_type": "CALL",
        "action": action,
        "strike": strike,
        "expiration": expiration,
        "contracts": contracts,
        "premium": premium,
        "multiplier": 100,
        "fees": 0.0,
    }


def _entry(
    open_date="2024-01-01",
    close_date="2024-03-10",
    expiration="2024-03-15",
    pnl=-50.0,
    close_action="STC",
    open_action="BTO",
):
    return {
        "open_date": open_date,
        "close_date": close_date,
        "expiration": expiration,
        "open_action": open_action,
        "close_action": close_action,
        "pnl": pnl,
    }


def _five_in_window_losers():
    """Five BTO losers closed at 5 DTE (expiration 2024-03-15, close 2024-03-10)."""
    return {
        "trade_pnl": [
            _entry(
                open_date=f"2024-01-{d:02d}",
                close_date="2024-03-10",
                pnl=-40.0 - d,
            )
            for d in range(1, 6)
        ]
    }


class TestCheckThetaDecayRiskEmpty:
    @pytest.mark.parametrize("payload", [{}, {"trade_pnl": []}])
    def test_empty_returns_none(self, payload):
        assert check_theta_decay_risk(payload) is None


class TestCheckThetaDecayRiskGuards:
    def test_fewer_than_minimum_returns_none(self):
        data = {"trade_pnl": [_entry() for _ in range(4)]}
        assert check_theta_decay_risk(data) is None

    def test_share_at_threshold_returns_none(self):
        # 10 eligible: 3 in window (30%), 7 earlier
        trade_pnl = [
            _entry(open_date=f"2024-01-{i:02d}", close_date="2024-03-10", pnl=-10.0)
            for i in range(1, 4)
        ] + [
            _entry(open_date=f"2024-02-{i:02d}", close_date="2024-02-20", pnl=-5.0)
            for i in range(1, 8)
        ]
        assert check_theta_decay_risk({"trade_pnl": trade_pnl}) is None

    def test_share_just_above_threshold_warns(self):
        # 4 of 13 eligible (~30.8%) is just above the 30% threshold
        trade_pnl = [
            _entry(open_date=f"2024-01-{i:02d}", close_date="2024-03-10", pnl=-20.0)
            for i in range(1, 5)
        ] + [
            _entry(open_date=f"2024-02-{i:02d}", close_date="2024-02-20", pnl=-5.0)
            for i in range(1, 10)
        ]
        result = check_theta_decay_risk({"trade_pnl": trade_pnl})
        assert result is not None
        assert result["held_into_window_pct"] == round(4 / 13, 4)
        assert result["held_into_window_pct"] > THETA_DECAY_SHARE_THRESHOLD

    def test_window_net_profit_returns_none(self):
        trade_pnl = [
            _entry(close_date="2024-03-10", pnl=50.0, open_date=f"2024-01-{d:02d}")
            for d in range(1, 6)
        ]
        assert check_theta_decay_risk({"trade_pnl": trade_pnl}) is None

    def test_window_net_zero_returns_none(self):
        trade_pnl = [
            _entry(open_date=f"2024-01-{d:02d}", close_date="2024-03-10", pnl=pnl)
            for d, pnl in enumerate([0.3, -0.1, -0.2, 0.0, 0.0], start=1)
        ]
        assert check_theta_decay_risk({"trade_pnl": trade_pnl}) is None

    def test_trade_pnl_none_treated_as_empty(self):
        assert check_theta_decay_risk({"trade_pnl": None}) is None


class TestCheckThetaDecayRiskWarning:
    def test_full_metrics_on_warning(self):
        result = check_theta_decay_risk(_five_in_window_losers())
        assert result is not None
        assert result["type"] == "theta_decay_risk"
        assert result["level"] == "warning"
        assert result["window_dte"] == THETA_DECAY_WINDOW_DTE
        assert result["long_positions_closed"] == 5
        assert result["held_into_window"] == 5
        assert result["held_into_window_pct"] == 1.0
        assert result["expired_worthless"] == 0
        assert result["avg_dte_at_close"] == 5.0
        assert result["window_pnl"] == sum(-40.0 - d for d in range(1, 6))
        assert result["window_avg_pnl"] == round(result["window_pnl"] / 5, 2)
        assert result["earlier_avg_pnl"] is None
        assert "net loss of $" in result["message"]
        assert "$-" not in result["message"]
        assert "7 days" in result["message"]


class TestCheckThetaDecayRiskDteWindow:
    def test_dte_seven_in_window(self):
        # expiration 2024-03-15, close 2024-03-08 -> 7 DTE
        data = {
            "trade_pnl": [
                _entry(
                    open_date=f"2024-01-{d:02d}",
                    close_date="2024-03-08",
                    pnl=-10.0,
                )
                for d in range(1, 6)
            ]
        }
        assert check_theta_decay_risk(data) is not None

    def test_dte_eight_not_in_window(self):
        data = {
            "trade_pnl": [
                _entry(
                    open_date=f"2024-01-{d:02d}",
                    close_date="2024-03-07",
                    pnl=-10.0,
                )
                for d in range(1, 6)
            ]
        }
        assert check_theta_decay_risk(data) is None

    def test_opened_inside_window_excluded(self):
        # Open 7 DTE before expiry (2024-03-08), close at expiry
        data = {
            "trade_pnl": [
                _entry(
                    open_date="2024-03-08",
                    close_date="2024-03-15",
                    pnl=-10.0,
                    close_action="OEXP",
                )
                for _ in range(5)
            ]
        }
        assert check_theta_decay_risk(data) is None

    def test_dte_eight_at_open_still_eligible(self):
        # Opened at 8 DTE (not inside window), closed at 5 DTE
        data = {
            "trade_pnl": [
                _entry(
                    open_date="2024-03-07",
                    close_date="2024-03-10",
                    expiration="2024-03-15",
                    pnl=-10.0,
                )
                for _ in range(5)
            ]
        }
        result = check_theta_decay_risk(data)
        assert result is not None
        assert result["held_into_window"] == 5


class TestCheckThetaDecayRiskCloseTypes:
    def test_oexp_counts_expired_worthless_and_dte_zero(self):
        trade_pnl = [
            _entry(
                open_date=f"2024-01-{d:02d}",
                close_date="2024-03-16",
                close_action="OEXP",
                pnl=-100.0,
            )
            for d in range(1, 4)
        ] + [
            _entry(
                open_date=f"2024-01-{d:02d}",
                close_date="2024-03-10",
                close_action="STC",
                pnl=-50.0,
            )
            for d in range(4, 7)
        ]
        result = check_theta_decay_risk({"trade_pnl": trade_pnl})
        assert result is not None
        assert result["expired_worthless"] == 3
        assert result["avg_dte_at_close"] == round((0 + 0 + 0 + 5 + 5 + 5) / 6, 2)

    def test_stc_after_expiry_skipped(self):
        trade_pnl = [
            _entry(
                open_date=f"2024-01-{d:02d}",
                close_date="2024-03-20",
                pnl=-50.0,
            )
            for d in range(1, 6)
        ]
        assert check_theta_decay_risk({"trade_pnl": trade_pnl}) is None

    def test_sto_positions_excluded(self):
        trade_pnl = [
            _entry(
                open_date=f"2024-01-{d:02d}",
                open_action="STO",
                close_action="BTC",
                close_date="2024-03-10",
                pnl=-10.0,
            )
            for d in range(1, 6)
        ]
        assert check_theta_decay_risk({"trade_pnl": trade_pnl}) is None


class TestCheckThetaDecayRiskComparison:
    def test_earlier_avg_pnl(self):
        trade_pnl = [
            _entry(open_date=f"2024-01-{i:02d}", close_date="2024-03-10", pnl=-30.0)
            for i in range(1, 4)
        ] + [
            _entry(open_date=f"2024-02-{i:02d}", close_date="2024-02-20", pnl=10.0)
            for i in range(1, 4)
        ]
        result = check_theta_decay_risk({"trade_pnl": trade_pnl})
        assert result is not None
        assert result["earlier_avg_pnl"] == 10.0


class TestCheckThetaDecayRiskMalformed:
    @pytest.mark.parametrize(
        "entry",
        [
            "not-a-dict",
            _entry(open_date=None),
            _entry(expiration="bad"),
            _entry(pnl="nope"),
            _entry(pnl=float("nan")),
            {"open_action": "BTO", "pnl": -1.0},
        ],
        ids=[
            "non-dict",
            "missing-open-date",
            "bad-expiration",
            "string-pnl",
            "nan-pnl",
            "missing-dates",
        ],
    )
    def test_bad_entries_skipped(self, entry):
        base = _five_in_window_losers()["trade_pnl"]
        data = {"trade_pnl": [entry, *base[:4]]}
        assert check_theta_decay_risk(data) is None

    def test_bad_entry_among_valid_still_warns(self):
        base = _five_in_window_losers()["trade_pnl"]
        data = {"trade_pnl": [_entry(pnl=float("nan")), *base]}
        result = check_theta_decay_risk(data)
        assert result is not None
        assert result["long_positions_closed"] == 5

    def test_inconsistent_dte_skipped(self):
        window_losers = [
            _entry(open_date=f"2024-01-{i:02d}", close_date="2024-03-10", pnl=-15.0)
            for i in range(1, 4)
        ]
        earlier = [
            _entry(open_date="2024-02-01", close_date="2024-02-20", pnl=-5.0),
            _entry(open_date="2024-02-02", close_date="2024-02-21", pnl=-5.0),
        ]
        # Close before open, but DTE at open > 7; must hit dte_at_open < dte_at_close guard
        inconsistent = [
            _entry(open_date="2024-02-20", close_date="2024-02-10", pnl=-99.0)
            for _ in range(5)
        ]
        data = {"trade_pnl": window_losers + earlier + inconsistent}
        result = check_theta_decay_risk(data)
        assert result is not None
        assert result["long_positions_closed"] == 5
        assert result["held_into_window"] == 3


class TestCheckThetaDecayRiskIntegration:
    def test_via_calculate_options_pnl(self):
        expiration = "2024-03-15"
        trades = []
        for i in range(5):
            d = i + 1
            trades.append(
                _opt(
                    action="BTO",
                    date=f"2024-01-{d:02d}",
                    premium=3.0,
                    strike=180.0 + i,
                )
            )
            trades.append(
                _opt(
                    action="STC",
                    date="2024-03-10",
                    premium=1.0,
                    strike=180.0 + i,
                    expiration=expiration,
                )
            )
        pnl_data = calculate_options_pnl(trades)
        result = check_theta_decay_risk(pnl_data)
        assert result is not None
        assert result["held_into_window"] == 5

    def test_partial_close_one_position(self):
        trades = [
            _opt(action="BTO", date="2024-01-01", premium=2.0, contracts=3),
            _opt(action="STC", date="2024-03-10", premium=1.0, contracts=1),
        ]
        pnl_data = calculate_options_pnl(trades)
        assert len(pnl_data["trade_pnl"]) == 1
        # One position is not enough for warning
        assert check_theta_decay_risk(pnl_data) is None
