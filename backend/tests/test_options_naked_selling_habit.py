"""Tests for check_naked_selling_habit in options_analyzer."""

import copy
import logging

from options_analyzer import check_naked_selling_habit


def _opt(
    date="2024-01-01",
    action="STO",
    underlying="AAPL",
    premium=1.50,
    strike=185.0,
    expiration="2024-03-15",
    option_type="CALL",
):
    return {
        "date": date,
        "underlying": underlying,
        "option_type": option_type,
        "action": action,
        "strike": strike,
        "expiration": expiration,
        "contracts": 1,
        "premium": premium,
        "multiplier": 100,
        "fees": 0.0,
    }


def _naked_stos(count, **kwargs):
    return [_opt(date=f"2024-01-{i:02d}", **kwargs) for i in range(1, count + 1)]


def _bull_call_debit_spread(
    short_strike=185.0,
    long_strike=180.0,
    date="2024-01-01",
    underlying="AAPL",
):
    return [
        _opt(date, "BTO", underlying=underlying, strike=long_strike),
        _opt(date, "STO", underlying=underlying, strike=short_strike, premium=1.0),
    ]


def _bear_put_debit_spread(
    short_strike=180.0,
    long_strike=185.0,
    date="2024-01-01",
    underlying="AAPL",
):
    return [
        _opt(
            date,
            "BTO",
            underlying=underlying,
            option_type="PUT",
            strike=long_strike,
            premium=2.0,
        ),
        _opt(
            date,
            "STO",
            underlying=underlying,
            option_type="PUT",
            strike=short_strike,
            premium=1.0,
        ),
    ]


def _bear_call_credit_spread(date="2024-01-01", underlying="AAPL"):
    """Sell lower strike call, buy higher strike call."""
    return [
        _opt(date, "STO", underlying=underlying, strike=185.0, premium=1.5),
        _opt(date, "BTO", underlying=underlying, strike=190.0, premium=0.5),
    ]


def _bull_put_credit_spread(date="2024-01-01", underlying="AAPL"):
    """Sell higher strike put, buy lower strike put."""
    return [
        _opt(
            date,
            "STO",
            underlying=underlying,
            option_type="PUT",
            strike=185.0,
            premium=1.5,
        ),
        _opt(
            date,
            "BTO",
            underlying=underlying,
            option_type="PUT",
            strike=180.0,
            premium=0.5,
        ),
    ]


def _iron_condor(date="2024-01-01", underlying="SPY"):
    return [
        _opt(
            date,
            "BTO",
            underlying=underlying,
            option_type="PUT",
            strike=395.0,
            premium=0.3,
        ),
        _opt(
            date,
            "STO",
            underlying=underlying,
            option_type="PUT",
            strike=400.0,
            premium=0.8,
        ),
        _opt(
            date,
            "STO",
            underlying=underlying,
            option_type="CALL",
            strike=410.0,
            premium=0.8,
        ),
        _opt(
            date,
            "BTO",
            underlying=underlying,
            option_type="CALL",
            strike=415.0,
            premium=0.3,
        ),
    ]


class TestCheckNakedSellingHabitNone:
    def test_empty_returns_none(self):
        assert check_naked_selling_habit([]) is None

    def test_only_bto_returns_none(self):
        trades = [
            _opt("2024-01-01", "BTO", strike=185.0, premium=2.0) for _ in range(5)
        ]
        assert check_naked_selling_habit(trades) is None

    def test_skips_non_dict_rows(self):
        trades = ["bad", *_naked_stos(3)]
        result = check_naked_selling_habit(trades)
        assert result is not None
        assert result["naked_short_count"] == 3

    def test_fewer_than_minimum_naked_count_returns_none(self):
        assert check_naked_selling_habit(_naked_stos(2)) is None

    def test_share_at_threshold_returns_none(self):
        trades = _naked_stos(3, strike=190.0, underlying="TSLA")
        for i in range(7):
            trades.extend(
                _bull_call_debit_spread(underlying="AAPL", date=f"2024-02-{i + 1:02d}")
            )
        assert check_naked_selling_habit(trades) is None

    def test_share_just_below_threshold_with_valid_count_returns_none(self):
        trades = _naked_stos(3, strike=195.0, underlying="TSLA")
        for i in range(8):
            trades.extend(
                _bull_call_debit_spread(underlying="AAPL", date=f"2024-03-{i + 1:02d}")
            )
        assert check_naked_selling_habit(trades) is None


class TestCheckNakedSellingHabitWarns:
    def test_minimum_naked_count_boundary_warns(self):
        result = check_naked_selling_habit(_naked_stos(3))
        assert result is not None
        assert result["naked_short_count"] == 3
        assert result["short_positions_opened"] == 3
        assert result["naked_short_pct"] == 1.0

    def test_share_just_above_threshold_warns(self):
        trades = _naked_stos(3, strike=200.0, underlying="TSLA")
        for i in range(6):
            trades.extend(
                _bull_call_debit_spread(underlying="AAPL", date=f"2024-04-{i + 1:02d}")
            )
        result = check_naked_selling_habit(trades)
        assert result is not None
        assert result["naked_short_count"] == 3
        assert result["short_positions_opened"] == 9
        assert result["naked_short_pct"] == round(3 / 9, 4)

    def test_naked_calls_counted(self):
        result = check_naked_selling_habit(_naked_stos(4, option_type="CALL"))
        assert result is not None
        assert result["naked_calls"] == 4
        assert result["naked_puts"] == 0

    def test_naked_puts_counted(self):
        result = check_naked_selling_habit(_naked_stos(4, option_type="PUT"))
        assert result is not None
        assert result["naked_puts"] == 4
        assert result["naked_calls"] == 0

    def test_uncovered_straddle_counts_both_legs(self):
        trades = [
            _opt("2024-01-01", "STO", option_type="CALL", strike=185.0),
            _opt("2024-01-01", "STO", option_type="PUT", strike=185.0),
            _opt("2024-01-02", "STO", option_type="CALL", strike=190.0),
        ]
        result = check_naked_selling_habit(trades)
        assert result is not None
        assert result["naked_short_count"] == 3
        assert result["naked_calls"] == 2
        assert result["naked_puts"] == 1

    def test_closed_naked_short_still_counts(self):
        trades = [
            *_naked_stos(3, strike=186.0),
            _opt("2024-02-01", "BTC", strike=186.0, premium=0.2),
        ]
        result = check_naked_selling_habit(trades)
        assert result is not None
        assert result["naked_short_count"] == 3


class TestCheckNakedSellingHabitCoverage:
    def test_bull_call_debit_spread_not_naked(self):
        trades = []
        for i in range(4):
            trades.extend(_bull_call_debit_spread(date=f"2024-02-{i + 1:02d}"))
        assert check_naked_selling_habit(trades) is None

    def test_bear_put_debit_spread_not_naked(self):
        trades = []
        for i in range(4):
            trades.extend(_bear_put_debit_spread(date=f"2024-02-{i + 1:02d}"))
        assert check_naked_selling_habit(trades) is None

    def test_bear_call_credit_spread_not_naked(self):
        trades = []
        for i in range(4):
            trades.extend(_bear_call_credit_spread(date=f"2024-02-{i + 1:02d}"))
        assert check_naked_selling_habit(trades) is None

    def test_bull_put_credit_spread_not_naked(self):
        trades = []
        for i in range(4):
            trades.extend(_bull_put_credit_spread(date=f"2024-02-{i + 1:02d}"))
        assert check_naked_selling_habit(trades) is None

    def test_iron_condor_shorts_covered(self):
        trades = []
        for i in range(3):
            trades.extend(_iron_condor(date=f"2024-01-{i + 1:02d}"))
        assert check_naked_selling_habit(trades) is None

    def test_calendar_same_strike_covers_short(self):
        trades = [
            _opt(
                "2024-01-01",
                "BTO",
                underlying="MSFT",
                expiration="2024-04-15",
                strike=185.0,
                premium=3.0,
            ),
            _opt(
                "2024-01-05",
                "STO",
                underlying="MSFT",
                expiration="2024-03-15",
                strike=185.0,
            ),
            *_naked_stos(3, strike=190.0, underlying="TSLA"),
        ]
        result = check_naked_selling_habit(trades)
        assert result is not None
        assert result["naked_short_count"] == 3
        assert result["short_positions_opened"] == 4

    def test_call_credit_spread_long_above_short_covers(self):
        trades = [
            *_bear_call_credit_spread(),
            *_naked_stos(2, strike=195.0, underlying="TSLA"),
        ]
        assert check_naked_selling_habit(trades) is None

    def test_long_expiration_before_short_does_not_cover(self):
        trades = [
            _opt(
                "2024-01-01",
                "BTO",
                underlying="MSFT",
                expiration="2024-02-15",
                strike=185.0,
            ),
            _opt(
                "2024-01-02",
                "STO",
                underlying="MSFT",
                expiration="2024-03-15",
                strike=185.0,
            ),
            *_naked_stos(2, strike=195.0, underlying="TSLA"),
        ]
        result = check_naked_selling_habit(trades)
        assert result is not None
        assert result["naked_short_count"] == 3
        assert result["short_positions_opened"] == 3

    def test_different_underlying_does_not_cover(self):
        trades = [
            _opt("2024-01-01", "BTO", underlying="MSFT", strike=180.0),
            _opt("2024-01-02", "STO", underlying="AAPL", strike=185.0),
            *_naked_stos(2, strike=190.0),
        ]
        result = check_naked_selling_habit(trades)
        assert result is not None
        assert result["naked_short_count"] == 3

    def test_different_option_type_does_not_cover(self):
        trades = [
            _opt("2024-01-01", "BTO", option_type="PUT", strike=185.0, premium=2.0),
            _opt("2024-01-02", "STO", option_type="CALL", strike=185.0),
            *_naked_stos(2, strike=190.0),
        ]
        result = check_naked_selling_habit(trades)
        assert result is not None
        assert result["naked_short_count"] == 3

    def test_btc_stc_not_counted_as_short_opens(self):
        trades = [
            _opt("2024-01-01", "BTC", strike=185.0, premium=0.5),
            _opt("2024-01-02", "STC", strike=180.0, premium=2.0),
            *_naked_stos(3),
        ]
        result = check_naked_selling_habit(trades)
        assert result is not None
        assert result["short_positions_opened"] == 3


class TestCheckNakedSellingHabitShape:
    def test_result_has_required_keys(self):
        result = check_naked_selling_habit(_naked_stos(3))
        assert result is not None
        for key in (
            "type",
            "level",
            "message",
            "naked_short_count",
            "short_positions_opened",
            "naked_short_pct",
            "naked_calls",
            "naked_puts",
            "underlyings",
        ):
            assert key in result
        assert result["type"] == "naked_selling_habit"
        assert result["level"] == "warning"
        assert isinstance(result["underlyings"], list)

    def test_underlyings_sorted_unique(self):
        trades = [
            _opt("2024-01-01", "STO", underlying="TSLA"),
            _opt("2024-01-02", "STO", underlying="AAPL"),
            _opt("2024-01-03", "STO", underlying="aapl"),
            _opt("2024-01-04", "STO", underlying="MSFT"),
        ]
        result = check_naked_selling_habit(trades)
        assert result is not None
        assert result["underlyings"] == ["AAPL", "MSFT", "TSLA"]

    def test_message_mentions_counts_and_limitations(self):
        result = check_naked_selling_habit(_naked_stos(3))
        assert result is not None
        assert "protective long leg" in result["message"]
        assert "cash-secured" in result["message"].lower()
        assert "covered calls" in result["message"].lower()

    def test_does_not_mutate_input(self):
        trades = _naked_stos(3)
        snapshot = copy.deepcopy(trades)
        check_naked_selling_habit(trades)
        assert trades == snapshot


class TestCheckNakedSellingHabitInvalidRows:
    def test_missing_underlying_on_sto_skipped_with_log(self, caplog):
        bad = dict(_opt())
        bad["underlying"] = ""
        bad["premium"] = "SECRET_VALUE"
        trades = [bad]
        for i in range(3):
            trades.append(_opt(f"2024-01-0{i + 2}", "STO", strike=186.0 + i))
        with caplog.at_level(logging.WARNING, logger="options_analyzer"):
            result = check_naked_selling_habit(trades)
        assert result is not None
        assert result["naked_short_count"] == 3
        assert any("index 0" in record.message for record in caplog.records)
        assert not any("SECRET_VALUE" in record.message for record in caplog.records)

    def test_invalid_strike_sto_skipped(self):
        bad = dict(_opt())
        bad["strike"] = 0
        trades = [bad, *_naked_stos(3, strike=191.0)]
        result = check_naked_selling_habit(trades)
        assert result is not None
        assert result["short_positions_opened"] == 3

    def test_unparsable_expiration_sto_skipped(self):
        bad = dict(_opt())
        bad["expiration"] = "not-a-date"
        trades = [bad, *_naked_stos(3)]
        result = check_naked_selling_habit(trades)
        assert result is not None
        assert result["short_positions_opened"] == 3
