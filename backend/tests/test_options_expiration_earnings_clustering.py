"""Tests for check_expiration_earnings_clustering in options_analyzer."""

import copy
import logging
from datetime import datetime

from options_analyzer import (
    CLUSTERING_LIFT_MARGIN,
    CLUSTERING_LIFT_RATIO,
    MIN_CLUSTERING_TRADE_COUNT,
    _clustering_exceeds_baseline,
    _is_expiration_week,
    check_expiration_earnings_clustering,
)


def _opt(
    date="2024-01-01",
    action="BTO",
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


def _opens(count, date, **kwargs):
    return [_opt(date=date, **kwargs) for _ in range(count)]


def _opens_on_dates(dates, **kwargs):
    return [_opt(date=d, **kwargs) for d in dates]


def _clustered_expiration_pattern(extra_filler_days: int) -> list[dict]:
    """Opens that exceed clustering thresholds when count >= MIN_CLUSTERING_TRADE_COUNT."""
    clustered = _opens(7, "2024-01-17")
    filler_dates = [f"2024-03-0{d}" for d in range(4, 4 + extra_filler_days)]
    return clustered + _opens_on_dates(filler_dates)


class TestIsExpirationWeek:
    def test_week_of_third_friday_january_2024(self):
        assert _is_expiration_week(datetime(2024, 1, 15))
        assert _is_expiration_week(datetime(2024, 1, 19))
        assert not _is_expiration_week(datetime(2024, 1, 12))

    def test_third_friday_itself_march_2024(self):
        assert _is_expiration_week(datetime(2024, 3, 15))

    def test_weekend_not_expiration_week(self):
        assert not _is_expiration_week(datetime(2024, 1, 20))


class TestClusteringExceedsBaseline:
    def test_observed_at_or_below_baseline(self):
        assert not _clustering_exceeds_baseline(0.2, 0.25)
        assert not _clustering_exceeds_baseline(0.25, 0.25)

    def test_zero_baseline_uses_margin(self):
        assert not _clustering_exceeds_baseline(CLUSTERING_LIFT_MARGIN - 0.01, 0.0)
        assert _clustering_exceeds_baseline(CLUSTERING_LIFT_MARGIN, 0.0)

    def test_margin_boundary(self):
        baseline = 0.5
        assert not _clustering_exceeds_baseline(
            baseline + CLUSTERING_LIFT_MARGIN - 0.001, baseline
        )
        assert _clustering_exceeds_baseline(baseline + CLUSTERING_LIFT_MARGIN, baseline)

    def test_ratio_boundary(self):
        baseline = 0.1
        assert not _clustering_exceeds_baseline(
            baseline * CLUSTERING_LIFT_RATIO - 0.001, baseline
        )
        assert _clustering_exceeds_baseline(baseline * CLUSTERING_LIFT_RATIO, baseline)


class TestCheckExpirationEarningsClusteringGuards:
    def test_empty_returns_none(self):
        assert check_expiration_earnings_clustering([]) is None

    def test_below_minimum_count_returns_none(self):
        trades = _clustered_expiration_pattern(2)
        assert len(trades) == MIN_CLUSTERING_TRADE_COUNT - 1
        assert check_expiration_earnings_clustering(trades) is None

    def test_exactly_minimum_count_warns(self):
        trades = _clustered_expiration_pattern(3)
        assert len(trades) == MIN_CLUSTERING_TRADE_COUNT
        result = check_expiration_earnings_clustering(trades)
        assert result is not None
        assert result["trades_considered"] == MIN_CLUSTERING_TRADE_COUNT

    def test_non_expiration_opens_near_baseline_returns_none(self):
        dates = [f"2024-01-{d:02d}" for d in range(2, 12)]
        result = check_expiration_earnings_clustering(_opens_on_dates(dates))
        assert result is None

    def test_skips_non_dict_rows(self):
        good = _clustered_expiration_pattern(3)
        trades = ["bad", *good]
        result = check_expiration_earnings_clustering(trades)
        assert result is not None
        assert result["trades_considered"] == MIN_CLUSTERING_TRADE_COUNT

    def test_skips_weekend_opens(self):
        weekday = _clustered_expiration_pattern(3)
        weekend = _opens(5, "2024-01-20")
        result = check_expiration_earnings_clustering(weekday + weekend)
        assert result is not None
        assert result["trades_considered"] == MIN_CLUSTERING_TRADE_COUNT

    def test_huge_span_returns_none(self):
        ancient = _opens(5, "1990-01-15")
        recent = _opens(5, "2024-01-17")
        assert check_expiration_earnings_clustering(ancient + recent) is None

    def test_out_of_range_year_skipped(self, caplog):
        trades = _opens(5, "1899-01-17") + _clustered_expiration_pattern(3)
        with caplog.at_level(logging.WARNING):
            result = check_expiration_earnings_clustering(trades)
        assert result is not None
        assert result["trades_considered"] == MIN_CLUSTERING_TRADE_COUNT
        assert "out-of-range date" in caplog.text

    def test_ignores_close_and_passive_actions(self):
        clustered = _opens(11, "2024-01-17")
        spread = _opens_on_dates(
            ["2024-02-05", "2024-02-06", "2024-02-07", "2024-02-08"]
        )
        extras = [
            _opt("2024-01-17", "BTC"),
            _opt("2024-01-17", "STC"),
            _opt("2024-01-17", "OEXP", premium=0.0),
            _opt("2024-01-17", "OASGN", premium=0.0),
        ]
        result = check_expiration_earnings_clustering(clustered + spread + extras)
        assert result is not None
        assert result["trades_considered"] == 15


class TestCheckExpirationWeekClusteringWarns:
    def test_most_opens_in_expiration_week_warns(self):
        clustered = _opens(11, "2024-01-17")
        filler = _opens_on_dates(
            ["2024-02-05", "2024-02-06", "2024-02-07", "2024-02-08"]
        )
        result = check_expiration_earnings_clustering(clustered + filler)
        assert result is not None
        assert result["type"] == "expiration_earnings_clustering"
        assert result["expiration_week_count"] == 11
        assert result["expiration_week_pct"] == round(11 / 15, 4)
        assert "third Friday" in result["message"]
        assert result["earnings_count"] is None
        assert result["earnings_pct"] is None
        assert result["expiration_week_flagged"] is True
        assert result["earnings_flagged"] is False


class TestCheckEarningsClustering:
    def test_earnings_fields_none_without_dates(self):
        trades = _opens(12, "2024-01-17") + _opens_on_dates(
            ["2024-02-05", "2024-02-06", "2024-02-07", "2024-02-08"]
        )
        result = check_expiration_earnings_clustering(trades)
        assert result is not None
        assert result["earnings_count"] is None
        assert result["earnings_baseline_pct"] is None

    def test_earnings_warns_when_opens_near_supplied_dates(self):
        earnings = {"AAPL": ["2024-02-01"]}
        near = _opens(12, "2024-01-30", underlying="AAPL")
        spread = _opens_on_dates(
            [f"2024-03-{d:02d}" for d in range(4, 14)], underlying="AAPL"
        )
        result = check_expiration_earnings_clustering(
            near + spread, earnings_dates=earnings
        )
        assert result is not None
        assert result["earnings_count"] == 12
        assert result["earnings_pct"] == round(
            result["earnings_count"] / result["trades_considered"], 4
        )
        assert "earnings" in result["message"].lower()
        assert result["earnings_flagged"] is True

    def test_earnings_window_boundary_day_three_counts(self):
        earnings = {"AAPL": ["2024-02-01"]}
        trades = _opens(12, "2024-01-29", underlying="AAPL") + _opens_on_dates(
            [f"2024-03-{d:02d}" for d in range(5, 15)], underlying="AAPL"
        )
        result = check_expiration_earnings_clustering(trades, earnings_dates=earnings)
        assert result is not None
        assert result["earnings_count"] == 12

    def test_earnings_window_day_four_does_not_count(self):
        earnings = {"AAPL": ["2024-02-01"]}
        trades = _opens(12, "2024-01-26", underlying="AAPL") + _opens_on_dates(
            [f"2024-03-{d:02d}" for d in range(5, 15)], underlying="AAPL"
        )
        result = check_expiration_earnings_clustering(trades, earnings_dates=earnings)
        assert result is None

    def test_earnings_matched_per_underlying_case_insensitive(self):
        earnings = {"aapl": ["2024-02-01"]}
        near = _opens(12, "2024-01-30", underlying="AAPL")
        other = _opens_on_dates(
            [f"2024-03-{d:02d}" for d in range(4, 14)], underlying="MSFT"
        )
        result = check_expiration_earnings_clustering(
            near + other, earnings_dates=earnings
        )
        assert result is not None
        assert result["earnings_count"] == 12
        assert result["earnings_baseline_pct"] is not None
        assert result["earnings_baseline_pct"] > 0

    def test_earnings_dates_merge_case_insensitive_keys(self):
        earnings = {
            "aapl": ["2024-02-01"],
            "AAPL": ["2024-05-01"],
        }
        normalized_trades = _opens(
            12, "2024-01-30", underlying="AAPL"
        ) + _opens_on_dates(
            [f"2024-03-{d:02d}" for d in range(4, 14)], underlying="AAPL"
        )
        result = check_expiration_earnings_clustering(
            normalized_trades, earnings_dates=earnings
        )
        assert result is not None
        assert result["earnings_baseline_pct"] is not None

    def test_non_dict_earnings_dates_ignored(self):
        trades = _clustered_expiration_pattern(3)
        assert (
            check_expiration_earnings_clustering(trades, earnings_dates="bad")
            is not None
        )


class TestCheckExpirationEarningsClusteringRobustness:
    def test_malformed_trades_and_earnings_skipped(self, caplog):
        trades = copy.deepcopy(_clustered_expiration_pattern(5))
        trades[0] = {"action": "BTO", "underlying": "AAPL", "date": "not-a-date"}
        trades[1] = {"action": "BTO", "date": "2024-01-17"}
        earnings = {"AAPL": ["2024-02-01", "bad-date"], "": ["2024-01-01"]}
        with caplog.at_level(logging.WARNING):
            result = check_expiration_earnings_clustering(
                trades, earnings_dates=earnings
            )
        assert "unparseable or out-of-range date" in caplog.text
        assert "missing underlying" in caplog.text
        assert result is not None
        assert result["trades_considered"] == MIN_CLUSTERING_TRADE_COUNT

    def test_does_not_mutate_input(self):
        trades = _opens(11, "2024-01-17") + _opens_on_dates(
            ["2024-02-05", "2024-02-06", "2024-02-07", "2024-02-08"]
        )
        before = copy.deepcopy(trades)
        check_expiration_earnings_clustering(trades)
        assert trades == before

    def test_expiration_only_still_works_with_empty_earnings_dict(self):
        trades = _opens(11, "2024-01-17") + _opens_on_dates(
            ["2024-02-05", "2024-02-06", "2024-02-07", "2024-02-08"]
        )
        result = check_expiration_earnings_clustering(trades, earnings_dates={})
        assert result is not None
        assert result["earnings_count"] is None

    def test_both_expiration_and_earnings_can_warn(self):
        earnings = {"AAPL": ["2024-01-18"]}
        clustered = _opens(11, "2024-01-17", underlying="AAPL")
        near = _opens(4, "2024-01-18", underlying="AAPL")
        filler = _opens_on_dates(
            ["2024-03-04", "2024-03-05", "2024-03-06", "2024-03-07", "2024-03-08"],
            underlying="AAPL",
        )
        result = check_expiration_earnings_clustering(
            clustered + near + filler, earnings_dates=earnings
        )
        assert result is not None
        assert result["expiration_week_count"] >= 11
        assert result["earnings_count"] is not None
        assert result["earnings_count"] >= 4
        assert result["expiration_week_flagged"] is True
        assert result["earnings_flagged"] is True
