"""Concentration risk for options (opening-leg count by underlying)."""

import logging

import pytest

from options_analyzer import check_options_concentration_risk


def _opt(
    date="2024-01-01",
    action="BTO",
    underlying="AAPL",
    premium=2.50,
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


class TestCheckOptionsConcentrationRisk:
    def test_empty_returns_none(self):
        assert check_options_concentration_risk([]) is None

    def test_single_position_returns_none(self):
        assert check_options_concentration_risk([_opt()]) is None

    def test_majority_in_one_underlying_warns(self):
        trades = [
            _opt("2024-01-01", "BTO", "AAPL"),
            _opt("2024-01-02", "BTO", "AAPL", strike=190.0),
            _opt("2024-01-03", "BTO", "AAPL", expiration="2024-04-15"),
            _opt("2024-01-04", "BTO", underlying="MSFT"),
        ]
        result = check_options_concentration_risk(trades)
        assert result is not None
        assert result["type"] == "concentration_risk"
        assert result["level"] == "warning"
        assert result["underlying"] == "AAPL"
        assert result["position_count"] == 3
        assert result["total_positions"] == 4
        assert result["concentration_pct"] == 0.75
        assert "AAPL" in result["message"]

    def test_exactly_50_percent_does_not_warn(self):
        trades = [
            _opt("2024-01-01", "BTO", "AAPL"),
            _opt("2024-01-02", "BTO", "AAPL", strike=190.0),
            _opt("2024-01-03", "BTO", underlying="MSFT"),
            _opt("2024-01-04", "BTO", underlying="MSFT", strike=400.0),
        ]
        assert check_options_concentration_risk(trades) is None

    def test_even_three_way_split_no_warning(self):
        trades = [
            _opt("2024-01-01", "BTO", "AAPL"),
            _opt("2024-01-02", "BTO", underlying="MSFT"),
            _opt("2024-01-03", "BTO", underlying="TSLA"),
        ]
        assert check_options_concentration_risk(trades) is None

    def test_single_underlying_two_or_more_warns_at_100_pct(self):
        trades = [
            _opt("2024-01-01", "BTO", "AAPL"),
            _opt("2024-01-02", "BTO", "AAPL", strike=190.0),
        ]
        result = check_options_concentration_risk(trades)
        assert result is not None
        assert result["concentration_pct"] == 1.0
        assert result["position_count"] == 2
        assert result["total_positions"] == 2

    def test_closed_round_trip_counts_open_once(self):
        trades = [
            _opt("2024-01-01", "BTO", "AAPL"),
            _opt("2024-01-02", "STC", "AAPL"),
            _opt("2024-01-03", "BTO", underlying="MSFT"),
        ]
        assert check_options_concentration_risk(trades) is None

    def test_open_positions_count_toward_concentration(self):
        trades = [
            _opt("2024-01-01", "BTO", "AAPL"),
            _opt("2024-01-02", "BTO", "AAPL", strike=190.0),
            _opt("2024-01-03", "BTO", underlying="MSFT"),
        ]
        result = check_options_concentration_risk(trades)
        assert result is not None
        assert result["underlying"] == "AAPL"
        assert result["concentration_pct"] == round(2 / 3, 4)

    def test_orphan_close_ignored(self):
        trades = [
            _opt("2024-01-01", "STC", "AAPL"),
            _opt("2024-01-02", "BTO", "AAPL"),
            _opt("2024-01-03", "BTO", underlying="MSFT"),
        ]
        assert check_options_concentration_risk(trades) is None

    @pytest.mark.parametrize("close_action", ["BTC", "STC", "OEXP", "OASGN"])
    def test_close_actions_not_counted(self, close_action):
        trades = [
            _opt("2024-01-01", "BTO", "AAPL"),
            _opt("2024-01-02", close_action, "AAPL"),
            _opt("2024-01-03", "BTO", underlying="MSFT"),
        ]
        assert check_options_concentration_risk(trades) is None

    def test_below_minimum_after_filtering_closes(self):
        trades = [
            _opt("2024-01-01", "BTO", "AAPL"),
            _opt("2024-01-02", "STC", "AAPL"),
            _opt("2024-01-03", "BTC", "AAPL"),
            _opt("2024-01-04", "OEXP", "AAPL"),
        ]
        assert check_options_concentration_risk(trades) is None

    def test_missing_underlying_logs_index_only(self, caplog):
        bad = dict(_opt())
        bad["underlying"] = ""
        bad["premium"] = "SECRET_PREMIUM_VALUE"
        with caplog.at_level(logging.WARNING, logger="options_analyzer"):
            check_options_concentration_risk([bad, _opt("2024-01-02", "BTO", "AAPL")])
        assert any("index 0" in record.message for record in caplog.records)
        assert not any(
            "SECRET_PREMIUM_VALUE" in record.message for record in caplog.records
        )

    def test_missing_action_not_counted(self):
        no_action = dict(_opt())
        del no_action["action"]
        trades = [no_action, _opt("2024-01-02", "BTO", "AAPL")]
        assert check_options_concentration_risk(trades) is None

    def test_sto_opens_count_like_bto(self):
        trades = [
            _opt("2024-01-01", "STO", "AAPL"),
            _opt("2024-01-02", "STO", "AAPL", strike=190.0),
            _opt("2024-01-03", "BTO", underlying="MSFT"),
        ]
        result = check_options_concentration_risk(trades)
        assert result is not None
        assert result["underlying"] == "AAPL"
        assert result["position_count"] == 2

    def test_normalizes_underlying_and_action(self):
        trades = [
            _opt("2024-01-01", " bto ", " aapl "),
            _opt("2024-01-02", "BTO", "AAPL", strike=190.0),
            _opt("2024-01-03", "BTO", underlying="msft"),
        ]
        result = check_options_concentration_risk(trades)
        assert result is not None
        assert result["underlying"] == "AAPL"

    def test_skips_blank_underlying_and_non_dict(self):
        bad = dict(_opt())
        bad["underlying"] = ""
        trades = [
            bad,
            "not-a-dict",
            _opt("2024-01-02", "BTO", "AAPL"),
            _opt("2024-01-03", "BTO", "AAPL", strike=190.0),
        ]
        result = check_options_concentration_risk(trades)
        assert result is not None
        assert result["total_positions"] == 2
        assert result["concentration_pct"] == 1.0

    def test_same_underlying_different_strikes_and_expiries(self):
        trades = [
            _opt("2024-01-01", "BTO", "AAPL", strike=180.0, expiration="2024-03-15"),
            _opt("2024-01-02", "BTO", "AAPL", strike=200.0, expiration="2024-06-21"),
            _opt("2024-01-03", "BTO", underlying="MSFT"),
        ]
        result = check_options_concentration_risk(trades)
        assert result is not None
        assert result["underlying"] == "AAPL"
        assert result["position_count"] == 2

    def test_result_has_required_keys(self):
        trades = [_opt(f"2024-01-{i:02d}", "BTO", "AAPL") for i in range(1, 4)]
        result = check_options_concentration_risk(trades)
        assert result is not None
        for key in (
            "type",
            "level",
            "message",
            "underlying",
            "position_count",
            "total_positions",
            "concentration_pct",
        ):
            assert key in result
