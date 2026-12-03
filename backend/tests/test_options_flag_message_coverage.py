"""Every options behavioral flag, built from real trades, gets its own plain message.

The jargon tests in test_options_flag_messages.py use hand-written flag dicts, so a
key renamed in options_analyzer would not break them; these build each flag with
its real check function and fail if the UI would fall back to the generic text.
"""

from datetime import date, timedelta

import pytest

from options_analyzer import (
    calculate_options_pnl,
    check_expiration_earnings_clustering,
    check_expired_worthless_pattern,
    check_lottery_ticket_habit,
    check_naked_selling_habit,
    check_options_concentration_risk,
    check_options_disposition_effect,
    check_options_overtrading,
    check_theta_decay_risk,
)
from options_flag_messages import _BUILDERS, _FALLBACK, build_plain_message


def _leg(day, action, premium, expiration, contracts=1, strike=100.0, **extra):
    return {
        "date": day.isoformat(),
        "underlying": extra.pop("underlying", "AAPL"),
        "option_type": extra.pop("option_type", "CALL"),
        "action": action,
        "strike": strike,
        "expiration": expiration.isoformat(),
        "contracts": contracts,
        "premium": premium,
        "multiplier": 100,
        "fees": 0.0,
        **extra,
    }


def _round_trip(open_day, close_day, open_premium, close_premium, dte, strike):
    expiration = open_day + timedelta(days=dte)
    return [
        _leg(open_day, "BTO", open_premium, expiration, strike=strike),
        _leg(close_day, "STC", close_premium, expiration, strike=strike),
    ]


def _concentration_flag():
    start = date(2024, 1, 2)
    trades = [
        _leg(start, "BTO", 1.0, start + timedelta(days=30), strike=100.0 + i)
        for i in range(3)
    ]
    trades.append(
        _leg(start, "BTO", 1.0, start + timedelta(days=30), underlying="MSFT")
    )
    return check_options_concentration_risk(trades)


def _disposition_flag():
    trades = []
    start = date(2024, 1, 2)
    for i in range(5):
        day = start + timedelta(days=i * 20)
        trades += _round_trip(day, day + timedelta(days=2), 1.0, 2.0, 60, 100.0 + i)
        trades += _round_trip(day, day + timedelta(days=12), 1.0, 0.5, 60, 200.0 + i)
    return check_options_disposition_effect(calculate_options_pnl(trades))


def _overtrading_flag():
    start = date(2024, 1, 2)
    trade_pnl = [
        {
            "buy_date": (start + timedelta(days=i * 14)).isoformat(),
            "sell_date": (start + timedelta(days=i * 14 + 5)).isoformat(),
            "pnl": 2.0,
        }
        for i in range(25)
    ]
    return check_options_overtrading(
        {"trade_pnl": trade_pnl, "total_pnl": 50.0},
        {"total_commission_usd": 5.0},
        {"total_slippage_usd": 8.0},
        {"total_spread_usd": 2.0},
    )


def _theta_flag():
    trades = []
    start = date(2024, 1, 2)
    for i in range(5):
        day = start + timedelta(days=i * 40)
        trades += _round_trip(day, day + timedelta(days=27), 2.0, 0.5, 30, 100.0 + i)
    return check_theta_decay_risk(calculate_options_pnl(trades))


def _expired_worthless_flag():
    trades = []
    start = date(2024, 1, 2)
    for i in range(5):
        day = start + timedelta(days=i * 40)
        expiration = day + timedelta(days=30)
        trades.append(_leg(day, "BTO", 1.0, expiration, strike=100.0 + i))
        trades.append(_leg(expiration, "OEXP", 0.0, expiration, strike=100.0 + i))
    return check_expired_worthless_pattern(calculate_options_pnl(trades))


def _naked_selling_flag():
    start = date(2024, 1, 2)
    return check_naked_selling_habit(
        [
            _leg(start + timedelta(days=i), "STO", 1.5, date(2024, 3, 15), strike=150.0)
            for i in range(3)
        ]
    )


def _lottery_flag():
    trades = []
    start = date(2024, 1, 2)
    for i in range(5):
        day = start + timedelta(days=i * 40)
        trades += _round_trip(day, day + timedelta(days=5), 0.2, 0.05, 30, 300.0 + i)
    return check_lottery_ticket_habit(calculate_options_pnl(trades))


def _clustering_flag():
    # Monday of each month's third-Friday week, for twelve months of 2024.
    opens = []
    for month in range(1, 13):
        first = date(2024, month, 1)
        third_friday = first + timedelta(days=(4 - first.weekday()) % 7 + 14)
        monday = third_friday - timedelta(days=4)
        opens.append(
            _leg(monday, "BTO", 1.0, monday + timedelta(days=30), strike=100.0 + month)
        )
    return check_expiration_earnings_clustering(opens)


FLAG_FACTORIES = {
    "concentration_risk": _concentration_flag,
    "disposition_effect": _disposition_flag,
    "overtrading": _overtrading_flag,
    "theta_decay_risk": _theta_flag,
    "expired_worthless_pattern": _expired_worthless_flag,
    "naked_selling_habit": _naked_selling_flag,
    "lottery_ticket_habit": _lottery_flag,
    "expiration_earnings_clustering": _clustering_flag,
}


def test_every_message_builder_has_a_real_flag_here():
    assert set(FLAG_FACTORIES) == set(_BUILDERS)


@pytest.mark.parametrize("flag_type", sorted(FLAG_FACTORIES))
def test_real_flag_gets_its_own_message(flag_type):
    flag = FLAG_FACTORIES[flag_type]()
    assert flag is not None, f"{flag_type} did not fire for its sample trades"
    assert flag["type"] == flag_type
    message = build_plain_message(flag)
    assert message != _FALLBACK
    assert "None" not in message
    assert "nan" not in message.lower().split()
