"""Plain-English user messages for options behavioral flags."""

from __future__ import annotations

import math
from collections.abc import Callable

from csv_analyzer import _SYMBOL_RE

_FALLBACK = "We spotted a pattern in your trades that is worth a closer look."

_MAX_UNDERLYINGS_LISTED = 5


def _finite_number(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if math.isfinite(value):
            return float(value)
    return None


def _pct_display(fraction: object) -> str | None:
    val = _finite_number(fraction)
    if val is None:
        return None
    return f"{round(val * 100, 1)}%"


def _usd_display(value: object) -> str | None:
    val = _finite_number(value)
    if val is None:
        return None
    return f"${abs(val):,.2f}"


def _int_display(value: object) -> int | None:
    val = _finite_number(value)
    if val is None:
        return None
    return int(round(val))


def _plural(count: int, singular: str, plural: str) -> str:
    return singular if count == 1 else plural


def _safe_ticker(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    sym = value.strip().upper()
    if not sym or not _SYMBOL_RE.match(sym) or sym.isdigit():
        return None
    if sym.endswith((".", "-")):
        return None
    return sym


def _format_ticker_list(underlyings: object) -> str:
    if not isinstance(underlyings, list):
        return ""
    tickers: list[str] = []
    for item in underlyings[:_MAX_UNDERLYINGS_LISTED]:
        sym = _safe_ticker(item)
        if sym and sym not in tickers:
            tickers.append(sym)
    if not tickers:
        return ""
    if len(tickers) == 1:
        return tickers[0]
    if len(tickers) == 2:
        return f"{tickers[0]} and {tickers[1]}"
    return ", ".join(tickers[:-1]) + f", and {tickers[-1]}"


def _disposition_effect(flag: dict) -> str:
    winners = _finite_number(flag.get("avg_winner_days"))
    losers = _finite_number(flag.get("avg_loser_days"))
    if winners is None or losers is None or winners <= 0:
        return _FALLBACK
    win_d = int(round(winners))
    lose_d = int(round(losers))
    return (
        f"You held losing options for about {lose_d} days on average, "
        f"but winning ones for only {win_d}. "
        "Many traders hang on to losers hoping they will bounce back and "
        "sell winners too soon. "
        "Consider setting a loss limit before you open a trade and closing "
        "when you reach it."
    )


def _overtrading(flag: dict) -> str:
    costs = _usd_display(flag.get("total_costs_usd"))
    drag = _pct_display(flag.get("cost_drag_pct"))
    closed = _int_display(flag.get("num_closed_trades"))
    if costs is None or drag is None or closed is None:
        return _FALLBACK
    trades_per_year = _finite_number(flag.get("trades_per_year"))
    year_bit = ""
    if trades_per_year is not None and trades_per_year > 0:
        year_bit = f", around {int(round(trades_per_year))} a year"
    return (
        f"Fees and trading costs took {costs}, about {drag} of your profit before costs."
        f" You closed {closed} {_plural(closed, 'trade', 'trades')}{year_bit}. "
        "Every trade has a cost, so many small trades can eat your profit. "
        "Consider making fewer, higher-conviction trades."
    )


def _concentration_risk(flag: dict) -> str:
    pct = _pct_display(flag.get("concentration_pct"))
    pos = _int_display(flag.get("position_count"))
    total = _int_display(flag.get("total_positions"))
    ticker = _safe_ticker(flag.get("underlying"))
    if pct is None or pos is None or total is None:
        return _FALLBACK
    where = f"on {ticker}" if ticker else "on one stock"
    return (
        f"{pct} of your option trades ({pos} of {total}) are {where}. "
        "If that one stock moves against you, it can hurt your whole account. "
        "Consider spreading your trades across more companies."
    )


def _theta_decay_risk(flag: dict) -> str:
    window_dte = _int_display(flag.get("window_dte"))
    held = _int_display(flag.get("held_into_window"))
    eligible = _int_display(flag.get("long_positions_closed"))
    held_pct = _pct_display(flag.get("held_into_window_pct"))
    window_pnl = _finite_number(flag.get("window_pnl"))
    if (
        window_dte is None
        or held is None
        or eligible is None
        or held_pct is None
        or window_pnl is None
        or window_pnl >= 0
    ):
        return _FALLBACK
    loss = _usd_display(window_pnl)
    if loss is None:
        return _FALLBACK
    return (
        f"{held} of your {eligible} closed long options ({held_pct}) were still open "
        f"in the last {window_dte} days before they expired, and together they lost {loss}. "
        "Options lose value fastest in their final days, even if the stock does not move. "
        f"Consider closing or moving to a later expiry before the last {window_dte} days."
    )


def _expired_worthless_pattern(flag: dict) -> str:
    expired = _int_display(flag.get("expired_worthless"))
    eligible = _int_display(flag.get("long_positions_closed"))
    share = _pct_display(flag.get("expired_worthless_pct"))
    total_loss = _usd_display(flag.get("total_loss"))
    avg_loss = _usd_display(flag.get("avg_loss"))
    if (
        expired is None
        or eligible is None
        or share is None
        or total_loss is None
        or avg_loss is None
    ):
        return _FALLBACK
    return (
        f"{expired} of your {eligible} closed long options ({share}) expired with no "
        f"value left, costing you {total_loss} (about {avg_loss} each). "
        "Holding until expiry often leaves you with nothing to recover. "
        "Consider selling a losing option before it expires so you keep whatever "
        "value is left."
    )


def _naked_selling_habit(flag: dict) -> str:
    naked = _int_display(flag.get("naked_short_count"))
    opened = _int_display(flag.get("short_positions_opened"))
    share = _pct_display(flag.get("naked_short_pct"))
    calls = _int_display(flag.get("naked_calls"))
    if naked is None or opened is None or share is None:
        return _FALLBACK
    tickers = _format_ticker_list(flag.get("underlyings"))
    ticker_note = f" Mostly on {tickers}." if tickers else ""
    call_note = ""
    if calls is not None and calls > 0:
        call_note = (
            " A sold call can lose more than you collected if the stock rises sharply."
        )
    return (
        f"{share} of the options you sold ({naked} of {opened}) were not protected "
        f"by another option you own.{ticker_note} "
        "Selling this way can lose far more than you collected. "
        "We cannot tell whether some were backed by shares you own."
        f"{call_note} "
        "Consider pairing each sale with a protective option and capping the risk "
        "on each trade."
    )


def _lottery_ticket_habit(flag: dict) -> str:
    lottery_count = _int_display(flag.get("lottery_count"))
    eligible = _int_display(flag.get("long_positions_closed"))
    share = _pct_display(flag.get("lottery_pct"))
    win_rate = _pct_display(flag.get("lottery_win_rate_pct"))
    lottery_pnl = _finite_number(flag.get("lottery_pnl"))
    max_px = _finite_number(flag.get("max_premium_per_share"))
    if (
        lottery_count is None
        or eligible is None
        or share is None
        or win_rate is None
        or lottery_pnl is None
        or max_px is None
        or lottery_count <= 0
    ):
        return _FALLBACK
    if lottery_pnl >= 0:
        return _FALLBACK
    loss = _usd_display(lottery_pnl)
    if loss is None:
        return _FALLBACK
    max_px_str = f"{max_px:.2f}"
    return (
        f"{share} of your closed long options ({lottery_count} of {eligible}) were "
        f"cheap contracts costing ${max_px_str} or less per share, and only "
        f"{win_rate} of those made money. Together they lost {loss}. "
        "A few big wins can hide a steady stream of small losses. "
        "Consider limiting how much you spend on cheap long shots."
    )


def _expiration_earnings_clustering(flag: dict) -> str:
    total = _int_display(flag.get("trades_considered"))
    exp_flagged = flag.get("expiration_week_flagged") is True
    earn_flagged = flag.get("earnings_flagged") is True
    if total is None or (not exp_flagged and not earn_flagged):
        return _FALLBACK

    parts: list[str] = []
    if exp_flagged:
        exp_count = _int_display(flag.get("expiration_week_count"))
        exp_pct = _pct_display(flag.get("expiration_week_pct"))
        exp_base = _pct_display(flag.get("expiration_week_baseline_pct"))
        if exp_count is None or exp_pct is None or exp_base is None:
            return _FALLBACK
        parts.append(
            f"{exp_pct} of the trades you opened ({exp_count} of {total}) came in "
            f"the week options expire each month, versus about {exp_base} you would "
            "expect. Prices can move fast that week."
        )

    if earn_flagged:
        earn_count = _int_display(flag.get("earnings_count"))
        earn_pct = _pct_display(flag.get("earnings_pct"))
        earn_base = _pct_display(flag.get("earnings_baseline_pct"))
        if earn_count is None or earn_pct is None or earn_base is None:
            if not parts:
                return _FALLBACK
        else:
            parts.append(
                f"{earn_pct} of the trades you opened ({earn_count} of {total}) were "
                "within a few days of a company reporting earnings, versus about "
                f"{earn_base} expected. Prices can jump on earnings news."
            )

    if not parts:
        return _FALLBACK

    body = " ".join(parts)
    return (
        f"{body} "
        "This shows when you trade, not that the trades were wrong. "
        "Consider checking how your results compare across different weeks."
    )


_BUILDERS: dict[str, Callable[[dict], str]] = {
    "disposition_effect": _disposition_effect,
    "overtrading": _overtrading,
    "concentration_risk": _concentration_risk,
    "theta_decay_risk": _theta_decay_risk,
    "expired_worthless_pattern": _expired_worthless_pattern,
    "naked_selling_habit": _naked_selling_habit,
    "lottery_ticket_habit": _lottery_ticket_habit,
    "expiration_earnings_clustering": _expiration_earnings_clustering,
}


def build_plain_message(flag: dict | None) -> str:
    """Return a jargon-free plain-English message for an options behavioral flag."""
    if not isinstance(flag, dict):
        return _FALLBACK
    flag_type = flag.get("type")
    if not isinstance(flag_type, str):
        return _FALLBACK
    builder = _BUILDERS.get(flag_type)
    if builder is None:
        return _FALLBACK
    try:
        text = builder(flag)
    except (TypeError, ValueError, ArithmeticError):
        return _FALLBACK
    if not isinstance(text, str) or not text.strip():
        return _FALLBACK
    return text.strip()
