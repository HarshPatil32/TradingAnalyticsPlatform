"""
options_analyzer.py
-------------------
Parses, validates, and normalises uploaded options trade history CSV files
before handing the cleaned data off to the options analysis modules.

Options row schema

Required columns (see REQUIRED_OPTIONS_COLUMNS):
    date          Trade date, YYYY-MM-DD.
    underlying    Ticker symbol of the underlying asset.
    option_type   One of VALID_OPTION_TYPES (CALL or PUT).
    action        One of VALID_OPTION_ACTIONS (BTO, STO, BTC, STC, OEXP, OASGN).
    strike        Positive float, strike price in USD per share.
    expiration    Option expiration date, YYYY-MM-DD (distinct from date;
                  must be on or after date).
    contracts     Positive integer, number of contracts.
    premium       Non-negative float, quoted per share; total cash is
                  premium * contracts * multiplier. OEXP/OASGN rows use 0.

Optional columns (see OPTIONAL_OPTIONS_COLUMNS):
    multiplier    Positive integer; defaults to DEFAULT_CONTRACT_MULTIPLIER
                  (100) when absent or blank.
    fees          Non-negative float (0.0 is valid), user-reported broker fees
                  for the leg; defaults to 0.0 when absent or blank. May include
                  '$' or ',' like premium. Use a non-negative check when parsing,
                  not a positive-only parser. Distinct from estimated costs
                  computed by options_costs when this column is missing.

Action vocabulary uses open/close semantics (BTO/STO/BTC/STC) rather than
plain BUY/SELL so P&L pairing and risk checks can distinguish opening from
closing legs. OEXP and OASGN are passive-close events (expired worthless,
assigned) with premium 0; side resolution for P&L pairing is handled later.
Broker-specific exports are normalised to this set by
normalize_options_broker_format.
"""

from __future__ import annotations

import csv
import io
import itertools
import logging
import math
import re
import statistics
from collections import Counter, deque
from datetime import datetime, timedelta
from typing import Iterator

from csv_analyzer import (
    _SYMBOL_RE,
    CONCENTRATION_RISK_THRESHOLD,
    MIN_TRADES_FOR_CONCENTRATION_CHECK,
    _detect_broker_format,
    _is_blank_csv_row,
    _map_required_columns,
    _parse_iso_date,
    _parse_mdy_date,
    _parse_positive_float,
    _require_field,
    _strip_row,
    check_disposition_effect,
    check_overtrading,
    normalize_headers,
    sanitize_csv,
)
from csv_analyzer import (
    parse_summary as _parse_stock_summary,
)
from statistical_tests import run_significance_tests
from transaction_costs import MIN_CLOSED_TRADES_FOR_CONCLUSIONS

logger = logging.getLogger(__name__)

# from options_costs import (
#     DEFAULT_OPTIONS_COMMISSION_PER_CONTRACT,
#     calculate_options_commissions,
# )
# from options_greeks import calculate_greeks

# Constants and Exceptions


REQUIRED_OPTIONS_COLUMNS: frozenset[str] = frozenset(
    {
        "date",
        "underlying",
        "option_type",
        "action",
        "strike",
        "expiration",
        "contracts",
        "premium",
    }
)

OPTIONAL_OPTIONS_COLUMNS: frozenset[str] = frozenset({"multiplier", "fees"})

# Same keys as stock summary uploads until parse_options_summary defines otherwise.
REQUIRED_OPTIONS_SUMMARY_COLUMNS: frozenset[str] = frozenset(
    {
        "initial_capital",
        "final_balance",
        "num_trades",
        "win_rate",
        "start_date",
        "end_date",
    }
)

VALID_OPTION_TYPES: frozenset[str] = frozenset({"CALL", "PUT"})

# Open/close semantics required for P&L pairing and risk detection.
VALID_OPTION_ACTIONS: frozenset[str] = frozenset(
    {"BTO", "STO", "BTC", "STC", "OEXP", "OASGN"}
)

DEFAULT_CONTRACT_MULTIPLIER: int = 100


class OptionsFreeTierLimitExceeded(ValueError):
    """Raised when the free tier options row/contract limit is exceeded."""

    pass


FREE_TIER_OPTIONS_ROW_LIMIT = 100


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------


def _parse_positive_int(value: str, field: str, row_num: int) -> int:
    """Parse a string as a positive integer, raising ValueError with a clear message."""
    try:
        result = float(value)
    except ValueError:
        raise ValueError(f"Row {row_num}: {field} '{value}' is not a number")
    if math.isnan(result) or math.isinf(result) or result <= 0 or result % 1 != 0:
        raise ValueError(
            f"Row {row_num}: {field} must be a positive integer, got '{value}'"
        )
    return int(result)


def _parse_multiplier(value: str | None, row_num: int) -> int:
    """Parse optional multiplier; default to DEFAULT_CONTRACT_MULTIPLIER when blank."""
    if value is None:
        return DEFAULT_CONTRACT_MULTIPLIER
    stripped = value.strip()
    if not stripped:
        return DEFAULT_CONTRACT_MULTIPLIER
    return _parse_positive_int(stripped, "multiplier", row_num)


def _parse_premium(value: str | None, row_num: int) -> float:
    """Parse premium, stripping '$' and ',' before validating as a non-negative float."""
    cleaned = (
        _require_field(value, row_num, "premium").replace("$", "").replace(",", "")
    )
    try:
        result = float(cleaned)
    except ValueError:
        raise ValueError(f"Row {row_num}: premium '{value}' is not a number")
    if math.isnan(result) or math.isinf(result) or result < 0:
        raise ValueError(f"Row {row_num}: premium must be non-negative, got '{value}'")
    return result


def _parse_fees(value: str | None, row_num: int) -> float:
    """Parse optional fees; default to 0.0 when absent or blank."""
    if value is None or not value.strip():
        return 0.0
    cleaned = value.strip().replace("$", "").replace(",", "")
    try:
        result = float(cleaned)
    except ValueError:
        raise ValueError(f"Row {row_num}: fees '{value}' is not a number")
    if math.isnan(result) or math.isinf(result) or result < 0:
        raise ValueError(f"Row {row_num}: fees must be non-negative, got '{value}'")
    return result


def _is_invalid_positive(val: object) -> bool:
    try:
        result = float(val)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return True
    return math.isnan(result) or math.isinf(result) or result <= 0


def _is_invalid_positive_int(val: object) -> bool:
    try:
        result = float(val)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return True
    return math.isnan(result) or math.isinf(result) or result <= 0 or result % 1 != 0


def _is_invalid_non_negative(val: object) -> bool:
    try:
        result = float(val)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return True
    return math.isnan(result) or math.isinf(result) or result < 0


# ---------------------------------------------------------------------------
# Public functions
# ---------------------------------------------------------------------------


def sanitize_options_csv(csv_data: str) -> str:
    """Strip BOM, normalise line endings, and guard against unsafe CSV content."""
    return sanitize_csv(csv_data)


def detect_options_format(csv_data: str) -> str:
    """Return 'detailed' or 'summary' based on the CSV header columns."""
    reader = csv.reader(io.StringIO(csv_data))
    try:
        header_row = next(reader)
    except StopIteration:
        raise ValueError("CSV is empty or has no header row")

    actual_cols = normalize_headers(header_row)

    if not actual_cols:
        raise ValueError("CSV is empty or has no header row")

    if REQUIRED_OPTIONS_COLUMNS <= actual_cols:
        return "detailed"

    if REQUIRED_OPTIONS_SUMMARY_COLUMNS <= actual_cols:
        return "summary"

    missing_detailed = REQUIRED_OPTIONS_COLUMNS - actual_cols
    missing_summary = REQUIRED_OPTIONS_SUMMARY_COLUMNS - actual_cols
    if len(missing_detailed) <= len(missing_summary):
        raise ValueError(
            f"Your options CSV looks like a trade-by-trade upload but is missing these columns: {sorted(missing_detailed)}. "
            "Please check your file headers."
        )
    raise ValueError(
        f"Your options CSV looks like a summary upload but is missing these columns: {sorted(missing_summary)}. "
        "Please check your file headers."
    )


def parse_options_detailed(csv_data: str, is_free_tier: bool = True) -> list[dict]:
    """Parse a detailed options trade-list CSV into a list of typed trade dicts."""
    reader = csv.DictReader(io.StringIO(csv_data))

    if reader.fieldnames is None:
        raise ValueError("CSV is empty or has no header row")

    col = _map_required_columns(
        reader.fieldnames,
        REQUIRED_OPTIONS_COLUMNS,
        "Your options CSV is missing required columns:",
        ". Please check your file headers.",
    )
    norm_to_original = {f.strip().lower(): f for f in reader.fieldnames}
    multiplier_key = norm_to_original.get("multiplier")
    fees_key = norm_to_original.get("fees")

    trades: list[dict] = []
    for row_num, raw_row in enumerate(reader, start=2):
        if _is_blank_csv_row(raw_row):
            continue

        if is_free_tier and len(trades) >= FREE_TIER_OPTIONS_ROW_LIMIT:
            raise OptionsFreeTierLimitExceeded(
                f"Options row count exceeds the free tier limit of {FREE_TIER_OPTIONS_ROW_LIMIT}"
            )

        raw_row = _strip_row(raw_row)

        date_val = _require_field(raw_row[col["date"]], row_num, "date")
        parsed_date = _parse_iso_date(date_val, "date", row_num)

        underlying_val = _require_field(
            raw_row[col["underlying"]], row_num, "underlying"
        ).upper()
        # Disallow all-digit, trailing dot/hyphen, or any space
        if (
            not _SYMBOL_RE.match(underlying_val)
            or underlying_val.isdigit()
            or underlying_val.endswith((".", "-"))
            or " " in underlying_val
        ):
            raise ValueError(
                f"Row {row_num}: underlying '{underlying_val}' contains invalid characters"
            )

        option_type_val = _require_field(
            raw_row[col["option_type"]], row_num, "option_type"
        ).upper()
        if option_type_val not in VALID_OPTION_TYPES:
            raise ValueError(
                f"Row {row_num}: option_type '{option_type_val}' is not CALL or PUT"
            )

        action_val = _require_field(raw_row[col["action"]], row_num, "action").upper()
        if action_val not in VALID_OPTION_ACTIONS:
            raise ValueError(
                f"Row {row_num}: action '{action_val}' is not one of "
                f"{', '.join(sorted(VALID_OPTION_ACTIONS))}"
            )

        strike_val = _parse_positive_float(raw_row[col["strike"]], "strike", row_num)

        expiration_val = _require_field(
            raw_row[col["expiration"]], row_num, "expiration"
        )
        parsed_expiration = _parse_iso_date(expiration_val, "expiration", row_num)

        if parsed_expiration < parsed_date:
            raise ValueError(
                f"Row {row_num}: expiration '{expiration_val}' must not be before date '{date_val}'"
            )

        contracts_val = _parse_positive_int(
            _require_field(raw_row[col["contracts"]], row_num, "contracts"),
            "contracts",
            row_num,
        )

        premium_val = _parse_premium(raw_row[col["premium"]], row_num)

        multiplier_val = _parse_multiplier(
            raw_row.get(multiplier_key) if multiplier_key else None, row_num
        )
        fees_val = _parse_fees(raw_row.get(fees_key) if fees_key else None, row_num)

        trades.append(
            {
                "date": date_val,
                "underlying": underlying_val,
                "option_type": option_type_val,
                "action": action_val,
                "strike": strike_val,
                "expiration": expiration_val,
                "contracts": contracts_val,
                "premium": premium_val,
                "multiplier": multiplier_val,
                "fees": fees_val,
            }
        )

    return trades


def parse_options_summary(csv_data: str) -> dict:
    """Parse a summary-format options CSV into a single dict of aggregate metrics."""
    return _parse_stock_summary(csv_data)


def _normalize_option_action(action: object) -> str:
    return str(action).strip().upper() if action is not None else ""


def _position_key(trade: dict) -> tuple:
    underlying = str(trade.get("underlying") or "").strip().upper()
    option_type = str(trade.get("option_type") or "").strip().upper()
    strike = trade.get("strike")
    expiration = str(trade.get("expiration") or "").strip()
    return (underlying, option_type, strike, expiration)


def _position_label(trade: dict) -> str:
    underlying = str(trade.get("underlying") or "").strip().upper()
    option_type = str(trade.get("option_type") or "").strip().upper()
    strike = trade.get("strike")
    expiration = str(trade.get("expiration") or "").strip()
    return f"{underlying} {option_type} strike {strike} exp {expiration}"


_OPEN_OPTION_ACTIONS = frozenset({"BTO", "STO"})
_CLOSE_OPTION_ACTIONS = frozenset({"BTC", "STC", "OEXP", "OASGN"})


def validate_options(trades: list[dict]) -> list[dict]:
    """Check options trades for pairing errors and data quality issues."""
    warnings: list[dict] = []

    seen: dict[tuple, int] = {}
    for trade in trades:
        action = _normalize_option_action(trade.get("action"))
        underlying = str(trade.get("underlying") or "").strip().upper()
        option_type = str(trade.get("option_type") or "").strip().upper()
        date = str(trade.get("date") or "").strip()
        strike = trade.get("strike")
        expiration = str(trade.get("expiration") or "").strip()
        key = (date, underlying, option_type, action, strike, expiration)
        seen[key] = seen.get(key, 0) + 1

    for key, count in seen.items():
        if count > 1:
            date, underlying, option_type, action, strike, expiration = key
            warnings.append(
                {
                    "type": "duplicate",
                    "level": "warning",
                    "message": (
                        f"Duplicate trade: {action} {underlying} {option_type} "
                        f"{strike} exp {expiration} on {date} appears {count} times"
                    ),
                }
            )

    open_legs: dict[tuple, list[dict]] = {}
    for trade in trades:
        action = _normalize_option_action(trade.get("action"))
        pos_key = _position_key(trade)
        if action in _OPEN_OPTION_ACTIONS:
            open_legs.setdefault(pos_key, []).append(trade)
        elif action in _CLOSE_OPTION_ACTIONS:
            if not open_legs.get(pos_key):
                date = trade.get("date") or "unknown date"
                label = _position_label(trade)
                warnings.append(
                    {
                        "type": "unmatched_close",
                        "level": "warning",
                        "message": (
                            f"{action} for {label} on {date} has no preceding open"
                        ),
                    }
                )
            else:
                matched_open = open_legs[pos_key].pop(0)
                if action in {"OEXP", "OASGN"}:
                    open_date = matched_open.get("date") or "unknown date"
                    close_date = trade.get("date") or "unknown date"
                    label = _position_label(trade)
                    underlying, option_type, strike, expiration = pos_key
                    warnings.append(
                        {
                            "type": "expired_position",
                            "level": "info",
                            "message": (
                                f"Expired: {label} (opened {open_date}, expired {close_date})"
                            ),
                            "underlying": underlying,
                            "option_type": option_type,
                            "strike": strike,
                            "expiration": expiration,
                            "open_date": open_date,
                            "date": close_date,
                            "action": action,
                        }
                    )

    for pos_key, legs in open_legs.items():
        for leg in legs:
            date = leg.get("date") or "unknown date"
            label = _position_label(leg)
            underlying, option_type, strike, expiration = pos_key
            warnings.append(
                {
                    "type": "unclosed_position",
                    "level": "info",
                    "message": (
                        f"Open position: {label} opened on {date} (no matching close yet)"
                    ),
                    "underlying": underlying,
                    "option_type": option_type,
                    "strike": strike,
                    "expiration": expiration,
                    "date": date,
                }
            )

    bto_keys: set[tuple] = {
        _position_key(t)
        for t in trades
        if _normalize_option_action(t.get("action")) == "BTO"
    }
    for pos_key, legs in open_legs.items():
        for leg in legs:
            if _normalize_option_action(leg.get("action")) != "STO":
                continue
            if pos_key not in bto_keys:
                date = leg.get("date") or "unknown date"
                label = _position_label(leg)
                warnings.append(
                    {
                        "type": "naked_short",
                        "level": "warning",
                        "message": (
                            f"Naked short: STO {label} on {date} has no offsetting long position"
                        ),
                    }
                )

    for idx, trade in enumerate(trades):
        label = _position_label(trade)
        row_num = idx + 1
        action = _normalize_option_action(trade.get("action"))

        if _is_invalid_positive_int(trade.get("contracts")):
            warnings.append(
                {
                    "type": "invalid_contracts",
                    "level": "warning",
                    "message": (
                        f"Row {row_num}: {label} has invalid contracts: "
                        f"{trade.get('contracts')}"
                    ),
                }
            )

        premium = trade.get("premium")
        if _is_invalid_non_negative(premium):
            warnings.append(
                {
                    "type": "invalid_premium",
                    "level": "warning",
                    "message": (
                        f"Row {row_num}: {label} has invalid premium: {premium}"
                    ),
                }
            )
        elif (
            action in {"OEXP", "OASGN"}
            and isinstance(premium, (int, float))
            and premium != 0
        ):
            warnings.append(
                {
                    "type": "invalid_premium",
                    "level": "warning",
                    "message": (
                        f"Row {row_num}: {label} {action} should have premium 0, "
                        f"got {premium}"
                    ),
                }
            )

        if _is_invalid_positive(trade.get("strike")):
            warnings.append(
                {
                    "type": "invalid_strike",
                    "level": "warning",
                    "message": (
                        f"Row {row_num}: {label} has invalid strike: "
                        f"{trade.get('strike')}"
                    ),
                }
            )

        if _is_invalid_positive_int(trade.get("multiplier")):
            warnings.append(
                {
                    "type": "invalid_multiplier",
                    "level": "warning",
                    "message": (
                        f"Row {row_num}: {label} has invalid multiplier: "
                        f"{trade.get('multiplier')}"
                    ),
                }
            )

        if _is_invalid_non_negative(trade.get("fees")):
            warnings.append(
                {
                    "type": "invalid_fees",
                    "level": "warning",
                    "message": (
                        f"Row {row_num}: {label} has invalid fees: {trade.get('fees')}"
                    ),
                }
            )

    return warnings


def _finite_pnl_from_trade_entry(entry: object) -> float | None:
    """Return finite P&L from a closed-position dict, or None if invalid."""
    if not isinstance(entry, dict):
        return None
    value = entry.get("pnl")
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        parsed = float(value)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            parsed = float(text)
        except ValueError:
            return None
    else:
        return None
    if not math.isfinite(parsed):
        return None
    return parsed


def _wilson_interval_pct(wins: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% Wilson score interval for a binomial proportion, as percentages."""
    if n <= 0:
        return (0.0, 0.0)
    p_hat = wins / n
    z2 = z * z
    denom = 1.0 + z2 / n
    center = (p_hat + z2 / (2.0 * n)) / denom
    margin = (z / denom) * math.sqrt(p_hat * (1.0 - p_hat) / n + z2 / (4.0 * n * n))
    lo = max(0.0, min(100.0, round((center - margin) * 100.0, 2)))
    hi = max(0.0, min(100.0, round((center + margin) * 100.0, 2)))
    return (lo, hi)


def calculate_options_win_rate(trade_pnl: list[dict]) -> dict:
    """Win rate for closed options positions with a minimum-sample guard."""
    min_sample = MIN_CLOSED_TRADES_FOR_CONCLUSIONS
    wins = 0
    n = 0
    for entry in trade_pnl:
        pnl = _finite_pnl_from_trade_entry(entry)
        if pnl is None:
            continue
        n += 1
        if pnl > 0:
            wins += 1

    sufficient = n >= min_sample
    base = {
        "num_closed_positions": n,
        "num_winning_positions": wins,
        "min_sample_size": min_sample,
        "sufficient_sample": sufficient,
        "win_rate_pct": None,
        "confidence_interval_pct": None,
    }

    if not sufficient:
        if n == 0:
            message = (
                f"No closed positions were found. At least {min_sample} are "
                "recommended before a win rate is meaningful."
            )
        else:
            winner_label = "winner" if wins == 1 else "winners"
            message = (
                f"Only {n} closed position{'s' if n != 1 else ''} ({wins} {winner_label}). "
                f"At least {min_sample} are recommended before a win rate is meaningful."
            )
        return {**base, "message": message}

    win_rate_pct = round(wins / n * 100.0, 4)
    lo, hi = _wilson_interval_pct(wins, n)
    winner_label = "winner" if wins == 1 else "winners"
    position_label = "position" if n == 1 else "positions"
    return {
        **base,
        "win_rate_pct": win_rate_pct,
        "confidence_interval_pct": [lo, hi],
        "message": (
            f"{n} closed {position_label} ({wins} {winner_label}), "
            "enough for a win rate figure."
        ),
    }


def calculate_options_significance(trade_pnl: list[dict]) -> dict | None:
    """Run significance tests on closed-position P&L (same shape as stock ``significance``)."""
    values: list[float] = []
    for entry in trade_pnl:
        pnl = _finite_pnl_from_trade_entry(entry)
        if pnl is not None:
            values.append(pnl)
    if not values:
        return None
    return run_significance_tests(values)


def _finite_nonneg_number(value: object) -> float | None:
    """Parse a non-negative finite number from a trade leg field, or None if invalid."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        parsed = float(value)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            parsed = float(text)
        except ValueError:
            return None
    else:
        return None
    if not math.isfinite(parsed) or parsed < 0:
        return None
    return parsed


def _positive_contracts(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value > 0:
        return value
    if (
        isinstance(value, float)
        and math.isfinite(value)
        and value > 0
        and value == int(value)
    ):
        return int(value)
    return None


def _leg_multiplier_valid(trade: dict) -> int | None:
    if "multiplier" not in trade:
        return DEFAULT_CONTRACT_MULTIPLIER
    mult = trade.get("multiplier")
    if mult is None or mult == "":
        return DEFAULT_CONTRACT_MULTIPLIER
    if isinstance(mult, int) and mult > 0:
        return mult
    if (
        isinstance(mult, float)
        and math.isfinite(mult)
        and mult > 0
        and mult == int(mult)
    ):
        return int(mult)
    return None


def _leg_fees_valid(trade: dict) -> float | None:
    fees = trade.get("fees", 0.0)
    if fees is None or fees == "":
        return 0.0
    return _finite_nonneg_number(fees)


def _trade_sort_key(indexed: tuple[int, dict]) -> tuple[str, int, int]:
    index, trade = indexed
    action = _normalize_option_action(trade.get("action"))
    return (
        str(trade.get("date") or ""),
        0 if action in _OPEN_OPTION_ACTIONS else 1,
        index,
    )


def _prorated_leg(leg: dict, matched: int, leg_contracts: int) -> dict:
    """Copy of a leg sized to ``matched`` contracts, with its fees split by contract."""
    part = {**leg, "contracts": matched}
    if matched != leg_contracts:
        fees = _leg_fees_valid(leg)
        if fees is not None:
            part["fees"] = fees * matched / leg_contracts
    return part


def _iter_closed_lots(trades: list[dict]) -> Iterator[tuple[dict, dict]]:
    """Yield (open_part, close_part) pairs matched FIFO by contract within a position.

    Rows are walked in date order (opens before closes on the same day), so a
    newest-first export pairs the same as an oldest-first one. A close can
    consume several open lots, and a partial close leaves the rest of its lot
    open for later closes. Each leg's fees are split by the contracts a pair uses.
    """
    open_lots: dict[tuple, deque[list]] = {}
    indexed = [(i, t) for i, t in enumerate(trades) if isinstance(t, dict)]
    for _, trade in sorted(indexed, key=_trade_sort_key):
        action = _normalize_option_action(trade.get("action"))
        pos_key = _position_key(trade)
        if action in _OPEN_OPTION_ACTIONS:
            contracts = _positive_contracts(trade.get("contracts"))
            if contracts is not None:
                open_lots.setdefault(pos_key, deque()).append([trade, contracts])
            continue
        if action not in _CLOSE_OPTION_ACTIONS:
            continue
        close_total = _positive_contracts(trade.get("contracts"))
        lots = open_lots.get(pos_key)
        if close_total is None or not lots:
            continue
        remaining = close_total
        while remaining and lots:
            lot = lots[0]
            open_leg, open_left = lot
            matched = min(remaining, open_left)
            open_total = _positive_contracts(open_leg.get("contracts")) or matched
            yield (
                _prorated_leg(open_leg, matched, open_total),
                _prorated_leg(trade, matched, close_total),
            )
            remaining -= matched
            lot[1] -= matched
            if lot[1] == 0:
                lots.popleft()


def _matched_contract_count(open_leg: dict, close_leg: dict) -> int | None:
    open_c = _positive_contracts(open_leg.get("contracts"))
    close_c = _positive_contracts(close_leg.get("contracts"))
    if open_c is None or close_c is None:
        return None
    return min(open_c, close_c)


def _closed_position_pnl(open_leg: dict, close_leg: dict) -> float | None:
    """Net P&L for one open/close pair. OASGN closes are not priced in this schema."""
    close_action = _normalize_option_action(close_leg.get("action"))
    if close_action == "OASGN":
        return None

    open_action = _normalize_option_action(open_leg.get("action"))
    if open_action not in _OPEN_OPTION_ACTIONS:
        return None

    contracts = _matched_contract_count(open_leg, close_leg)
    if contracts is None:
        return None

    mult = _leg_multiplier_valid(open_leg)
    if mult is None:
        return None

    open_premium = _finite_nonneg_number(open_leg.get("premium"))
    if open_premium is None:
        return None

    if close_action == "OEXP":
        close_premium: float | None = 0.0
    else:
        close_premium = _finite_nonneg_number(close_leg.get("premium"))
    if close_premium is None:
        return None

    open_fees = _leg_fees_valid(open_leg)
    close_fees = _leg_fees_valid(close_leg)
    if open_fees is None or close_fees is None:
        return None

    notional = contracts * mult
    fees = open_fees + close_fees

    if open_action == "BTO":
        pnl = (close_premium - open_premium) * notional - fees
    else:
        pnl = (open_premium - close_premium) * notional - fees

    return round(pnl, 4)


def calculate_options_pnl(trades: list[dict]) -> dict:
    """Compute per-position P&L, equity curve, and total return from an options trade list."""
    trade_pnl: list[dict] = []
    cumulative_pnl = 0.0
    deployed = 0.0

    for open_leg, trade in _iter_closed_lots(trades):
        action = _normalize_option_action(trade.get("action"))
        pnl = _closed_position_pnl(open_leg, trade)
        if pnl is None:
            continue
        cumulative_pnl += pnl
        contracts = _matched_contract_count(open_leg, trade)
        open_premium = _finite_nonneg_number(open_leg.get("premium"))
        mult = _leg_multiplier_valid(open_leg)
        # _closed_position_pnl already validated contracts, premium, and multiplier.
        cost = round(open_premium * contracts * mult, 4)  # type: ignore[operator]
        deployed += open_premium * contracts * mult  # type: ignore[operator]
        trade_pnl.append(
            {
                "open_date": open_leg.get("date"),
                "close_date": trade.get("date"),
                # Aliases for shared analyzers (e.g. overtrading) that expect buy/sell dates.
                "buy_date": open_leg.get("date"),
                "sell_date": trade.get("date"),
                "underlying": open_leg.get("underlying"),
                "option_type": open_leg.get("option_type"),
                "strike": open_leg.get("strike"),
                "expiration": open_leg.get("expiration"),
                "contracts": contracts,
                "open_action": _normalize_option_action(open_leg.get("action")),
                "close_action": action,
                "pnl": pnl,
                "open_premium": open_premium,
                "cost": cost,
                "cumulative_pnl": round(cumulative_pnl, 4),
            }
        )

    running_pnl = 0.0
    equity_curve: list[dict] = []
    for row in sorted(trade_pnl, key=lambda t: t["close_date"]):
        running_pnl += row["pnl"]
        equity_curve.append(
            {
                "date": row["close_date"],
                "cumulative_pnl": round(running_pnl, 4),
            }
        )

    total_return_pct = (
        round((cumulative_pnl / deployed) * 100, 4) if deployed > 0 else 0.0
    )

    def _holding_days(entry: dict) -> int | None:
        try:
            open_d = entry.get("open_date")
            close_d = entry.get("close_date")
            if not (open_d and close_d):
                return None
            days = (
                datetime.strptime(close_d, "%Y-%m-%d")
                - datetime.strptime(open_d, "%Y-%m-%d")
            ).days
            return days if days >= 0 else None
        except (TypeError, ValueError):
            return None

    winner_days = [
        d
        for t in trade_pnl
        if t["pnl"] > 0
        for d in [_holding_days(t)]
        if d is not None
    ]
    avg_holding_days_winners = (
        round(float(statistics.mean(winner_days)), 2) if winner_days else None
    )

    loser_days = [
        d
        for t in trade_pnl
        if t["pnl"] < 0
        for d in [_holding_days(t)]
        if d is not None
    ]
    avg_holding_days_losers = (
        round(float(statistics.mean(loser_days)), 2) if loser_days else None
    )

    return {
        "trade_pnl": trade_pnl,
        "equity_curve": equity_curve,
        "total_pnl": round(cumulative_pnl, 4),
        "total_return_pct": total_return_pct,
        "avg_holding_days_winners": avg_holding_days_winners,
        "avg_holding_days_losers": avg_holding_days_losers,
    }


def check_options_disposition_effect(pnl_data: dict) -> dict | None:
    """Return a disposition-effect warning for options (same rules as equities)."""
    flag = check_disposition_effect(pnl_data)
    if flag is None:
        return None
    return {
        **flag,
        "avg_winner_days": pnl_data.get("avg_holding_days_winners"),
        "avg_loser_days": pnl_data.get("avg_holding_days_losers"),
    }


def sum_options_reported_fees_usd(trades: list[dict]) -> float:
    """Sum user-reported fees on legs that formed closed positions (same pairing as P&L)."""
    total = 0.0
    for open_leg, close_leg in _iter_closed_lots(trades):
        if _closed_position_pnl(open_leg, close_leg) is None:
            continue
        open_fees = _leg_fees_valid(open_leg)
        close_fees = _leg_fees_valid(close_leg)
        if open_fees is None or close_fees is None:
            continue
        total += open_fees + close_fees
    return round(total, 4)


def check_options_overtrading(
    pnl_data: dict,
    commissions: dict,
    slippage: dict,
    bid_ask_spread: dict,
) -> dict | None:
    """Return an overtrading warning for options (same rules as equities)."""
    return check_overtrading(pnl_data, commissions, slippage, bid_ask_spread)


def check_options_concentration_risk(trades: list[dict]) -> dict | None:
    """Return a warning dict if more than 50% of option positions are in one underlying."""
    underlying_counts: dict[str, int] = {}
    for index, trade in enumerate(trades):
        if not isinstance(trade, dict):
            continue
        action = _normalize_option_action(trade.get("action"))
        if action not in _OPEN_OPTION_ACTIONS:
            continue
        underlying = str(trade.get("underlying") or "").strip().upper()
        if not underlying:
            logger.warning(
                "check_options_concentration_risk: trade skipped due to missing underlying at index %s",
                index,
            )
            continue
        underlying_counts[underlying] = underlying_counts.get(underlying, 0) + 1

    total = sum(underlying_counts.values())
    if total < MIN_TRADES_FOR_CONCENTRATION_CHECK:
        return None

    most_concentrated = max(underlying_counts, key=lambda name: underlying_counts[name])
    pct = underlying_counts[most_concentrated] / total

    if pct <= CONCENTRATION_RISK_THRESHOLD:
        return None

    pct_display = round(pct * 100, 1)
    count = underlying_counts[most_concentrated]
    return {
        "type": "concentration_risk",
        "level": "warning",
        "message": (
            f"{pct_display}% of your option positions are in {most_concentrated} "
            f"({count} of {total}). "
            "Having more than half your positions in a single underlying increases exposure to that asset. "
            "Consider diversifying across more underlyings to reduce concentration risk."
        ),
        "underlying": most_concentrated,
        "position_count": count,
        "total_positions": total,
        "concentration_pct": round(pct, 4),
    }


# Long options closed with this many days or fewer to expiry count as held into the decay window
THETA_DECAY_WINDOW_DTE = 7
# Minimum closed long (BTO) positions before theta-decay or expired-worthless warnings
MIN_LONG_POSITIONS_FOR_THETA_CHECK = 5
# Fraction of eligible long positions that must be held into the window to warn
THETA_DECAY_SHARE_THRESHOLD = 0.30

# Minimum BTO positions that expired worthless before warning
MIN_EXPIRED_WORTHLESS_COUNT = 3
# Fraction of closed long positions that must expire worthless to warn
EXPIRED_WORTHLESS_SHARE_THRESHOLD = 0.30

# Minimum naked short opens before habit warning
MIN_NAKED_SHORT_COUNT = 3
# Fraction of STO opens that must be naked to warn
NAKED_SHORT_SHARE_THRESHOLD = 0.30

# Max open premium per share to treat as a lottery ticket (proxy for low delta)
LOTTERY_MAX_PREMIUM = 0.50
# Minimum cheap longs before lottery-habit warning
MIN_LOTTERY_COUNT = 3
# Fraction of closed long positions that must be lottery tickets to warn
LOTTERY_SHARE_THRESHOLD = 0.30

# Minimum opening legs before expiration/earnings clustering warning
MIN_CLUSTERING_TRADE_COUNT = 10
# Days before/after an earnings date that count as "near earnings"
EARNINGS_WINDOW_DAYS = 3
# Warn when observed share exceeds baseline by at least this margin or ratio
CLUSTERING_LIFT_MARGIN = 0.15
CLUSTERING_LIFT_RATIO = 1.5
MAX_EARNINGS_SYMBOLS = 500
MAX_EARNINGS_DATES_PER_SYMBOL = 100
# Reject implausible spans before baseline scans (about 10 years of weekdays)
MAX_CLUSTERING_SPAN_DAYS = 365 * 10
CLUSTERING_MIN_TRADE_YEAR = 1990
CLUSTERING_MAX_TRADE_YEAR = 2100


def _is_expiration_week(trade_date: datetime) -> bool:
    """True when trade_date falls Mon-Fri of the week containing the month's third Friday."""
    if trade_date.weekday() >= 5:
        return False
    friday = trade_date + timedelta(days=4 - trade_date.weekday())
    return 15 <= friday.day <= 21


def _iter_weekdays(start: datetime, end: datetime) -> Iterator[datetime]:
    if end < start:
        return
    current = start
    while current.date() <= end.date():
        if current.weekday() < 5:
            yield current
        current += timedelta(days=1)


def _expiration_week_baseline_pct(span_start: datetime, span_end: datetime) -> float:
    total = 0
    in_week = 0
    for day in _iter_weekdays(span_start, span_end):
        total += 1
        if _is_expiration_week(day):
            in_week += 1
    return in_week / total if total else 0.0


def _parse_trade_open_date(trade: dict) -> datetime | None:
    date_s = str(trade.get("date") or "").strip()
    if not date_s:
        return None
    try:
        parsed = datetime.strptime(date_s, "%Y-%m-%d")
    except ValueError:
        return None
    if not (CLUSTERING_MIN_TRADE_YEAR <= parsed.year <= CLUSTERING_MAX_TRADE_YEAR):
        return None
    return parsed


def _normalize_earnings_dates(
    earnings_dates: object,
) -> dict[str, list[datetime]]:
    if not isinstance(earnings_dates, dict) or not earnings_dates:
        return {}
    normalized: dict[str, list[datetime]] = {}
    for raw_sym, raw_dates in itertools.islice(
        earnings_dates.items(), MAX_EARNINGS_SYMBOLS
    ):
        if not isinstance(raw_sym, str) or not isinstance(raw_dates, list):
            continue
        sym = raw_sym.strip().upper()
        if not sym:
            continue
        parsed: list[datetime] = []
        for raw in raw_dates[:MAX_EARNINGS_DATES_PER_SYMBOL]:
            if not isinstance(raw, str):
                continue
            try:
                parsed.append(datetime.strptime(raw.strip(), "%Y-%m-%d"))
            except ValueError:
                continue
        if not parsed:
            continue
        if sym in normalized:
            normalized[sym].extend(parsed)
        else:
            normalized[sym] = parsed
    return normalized


def _date_near_earnings(
    trade_date: datetime, earnings: list[datetime], window_days: int
) -> bool:
    td = trade_date.date()
    for earnings_day in earnings:
        if abs((td - earnings_day.date()).days) <= window_days:
            return True
    return False


def _earnings_window_baseline_pct(
    span_start: datetime,
    span_end: datetime,
    earnings: list[datetime],
    window_days: int,
) -> float:
    if not earnings:
        return 0.0
    total = 0
    near = 0
    for day in _iter_weekdays(span_start, span_end):
        total += 1
        if _date_near_earnings(day, earnings, window_days):
            near += 1
    return near / total if total else 0.0


def _clustering_exceeds_baseline(observed_pct: float, baseline_pct: float) -> bool:
    if observed_pct <= baseline_pct:
        return False
    if baseline_pct <= 0:
        return observed_pct >= CLUSTERING_LIFT_MARGIN
    return observed_pct >= baseline_pct + CLUSTERING_LIFT_MARGIN or (
        observed_pct >= baseline_pct * CLUSTERING_LIFT_RATIO
    )


def check_expiration_earnings_clustering(
    trades: list[dict],
    earnings_dates: dict[str, list[str]] | None = None,
) -> dict | None:
    """Warn when opening trades cluster in monthly expiration week or near earnings."""
    opens: list[tuple[datetime, str]] = []
    for index, trade in enumerate(trades):
        if not isinstance(trade, dict):
            continue
        action = _normalize_option_action(trade.get("action"))
        if action not in _OPEN_OPTION_ACTIONS:
            continue
        trade_date = _parse_trade_open_date(trade)
        if trade_date is None:
            logger.warning(
                "check_expiration_earnings_clustering: trade skipped due to "
                "unparseable or out-of-range date at index %s",
                index,
            )
            continue
        if trade_date.weekday() >= 5:
            continue
        underlying = str(trade.get("underlying") or "").strip().upper()
        if not underlying:
            logger.warning(
                "check_expiration_earnings_clustering: trade skipped due to "
                "missing underlying at index %s",
                index,
            )
            continue
        opens.append((trade_date, underlying))

    if len(opens) < MIN_CLUSTERING_TRADE_COUNT:
        return None

    span_start = min(d for d, _ in opens)
    span_end = max(d for d, _ in opens)
    if (span_end.date() - span_start.date()).days > MAX_CLUSTERING_SPAN_DAYS:
        return None
    exp_baseline = _expiration_week_baseline_pct(span_start, span_end)
    exp_count = sum(1 for d, _ in opens if _is_expiration_week(d))
    exp_pct = exp_count / len(opens)

    earnings_map = _normalize_earnings_dates(earnings_dates)

    earnings_count: int | None = None
    earnings_pct: float | None = None
    earnings_baseline: float | None = None
    earnings_warn = False

    if earnings_map:
        earnings_count = 0
        earnings_baseline_cache: dict[str, float] = {}
        open_counts = Counter(underlying for _, underlying in opens)
        baseline_sum = 0.0
        for underlying, count in open_counts.items():
            sym_dates = earnings_map.get(underlying)
            if not sym_dates:
                continue
            if underlying not in earnings_baseline_cache:
                earnings_baseline_cache[underlying] = _earnings_window_baseline_pct(
                    span_start,
                    span_end,
                    sym_dates,
                    EARNINGS_WINDOW_DAYS,
                )
            baseline_sum += count * earnings_baseline_cache[underlying]
        for trade_date, underlying in opens:
            sym_dates = earnings_map.get(underlying)
            if sym_dates and _date_near_earnings(
                trade_date, sym_dates, EARNINGS_WINDOW_DAYS
            ):
                earnings_count += 1
        earnings_pct = earnings_count / len(opens)
        earnings_baseline = baseline_sum / len(opens)
        earnings_warn = _clustering_exceeds_baseline(earnings_pct, earnings_baseline)

    exp_warn = _clustering_exceeds_baseline(exp_pct, exp_baseline)
    if not exp_warn and not earnings_warn:
        return None

    exp_pct_display = round(exp_pct * 100, 1)
    exp_base_display = round(exp_baseline * 100, 1)

    parts: list[str] = []
    if exp_warn:
        parts.append(
            f"{exp_pct_display}% of your opening option trades ({exp_count} of "
            f"{len(opens)}) fell in the calendar week of the standard monthly "
            f"expiration (third Friday), versus about {exp_base_display}% expected "
            "over the same active span. That week often brings heightened gamma, "
            "theta, and liquidity effects. Monthly expiry timing uses the third "
            "Friday and does not adjust for exchange holidays."
        )
    if earnings_warn and earnings_pct is not None and earnings_baseline is not None:
        earn_pct_display = round(earnings_pct * 100, 1)
        earn_base_display = round(earnings_baseline * 100, 1)
        parts.append(
            f"{earn_pct_display}% of opening trades ({earnings_count} of {len(opens)}) "
            f"were within {EARNINGS_WINDOW_DAYS} days of a supplied earnings date, "
            f"versus about {earn_base_display}% expected over that span. Earnings "
            "windows can bring gap and IV risk."
        )
    parts.append(
        "This flags a timing pattern in when you open trades, not proof of poor "
        "decisions."
    )

    return {
        "type": "expiration_earnings_clustering",
        "level": "warning",
        "message": " ".join(parts),
        "trades_considered": len(opens),
        "expiration_week_count": exp_count,
        "expiration_week_pct": round(exp_pct, 4),
        "expiration_week_baseline_pct": round(exp_baseline, 4),
        "expiration_week_flagged": exp_warn,
        "earnings_flagged": earnings_warn,
        "earnings_count": earnings_count,
        "earnings_pct": round(earnings_pct, 4) if earnings_pct is not None else None,
        "earnings_baseline_pct": (
            round(earnings_baseline, 4) if earnings_baseline is not None else None
        ),
    }


def check_theta_decay_risk(pnl_data: dict) -> dict | None:
    """Warn when long options are often held into rapid theta decay near expiration."""
    window: list[dict] = []
    earlier: list[dict] = []

    for entry in pnl_data.get("trade_pnl") or []:
        if not isinstance(entry, dict):
            continue
        if entry.get("open_action") != "BTO":
            continue
        pnl = _finite_pnl_from_trade_entry(entry)
        if pnl is None:
            continue

        open_date_s = entry.get("open_date")
        close_date_s = entry.get("close_date")
        expiration_s = entry.get("expiration")
        close_action = entry.get("close_action")
        if not (open_date_s and close_date_s and expiration_s):
            continue
        try:
            open_date = datetime.strptime(str(open_date_s), "%Y-%m-%d")
            close_date = datetime.strptime(str(close_date_s), "%Y-%m-%d")
            expiration = datetime.strptime(str(expiration_s), "%Y-%m-%d")
        except (TypeError, ValueError):
            continue

        dte_at_open = (expiration - open_date).days
        if close_action == "OEXP":
            dte_at_close = 0
        else:
            dte_at_close = (expiration - close_date).days
            if dte_at_close < 0:
                continue

        if dte_at_open < dte_at_close:
            continue
        if dte_at_open <= THETA_DECAY_WINDOW_DTE:
            continue

        position = {**entry, "pnl": pnl, "dte_at_close": dte_at_close}
        if dte_at_close <= THETA_DECAY_WINDOW_DTE:
            window.append(position)
        else:
            earlier.append(position)

    eligible_count = len(window) + len(earlier)
    if eligible_count < MIN_LONG_POSITIONS_FOR_THETA_CHECK:
        return None

    held_pct = len(window) / eligible_count
    if held_pct <= THETA_DECAY_SHARE_THRESHOLD:
        return None

    window_pnl = round(sum(p["pnl"] for p in window), 2)
    if window_pnl >= 0:
        return None

    window_avg_pnl = round(window_pnl / len(window), 2)
    earlier_avg_pnl = (
        round(sum(p["pnl"] for p in earlier) / len(earlier), 2) if earlier else None
    )
    avg_dte_at_close = round(
        float(statistics.mean(p["dte_at_close"] for p in window)), 2
    )
    expired_worthless = sum(1 for p in window if p.get("close_action") == "OEXP")
    held_pct_display = round(held_pct * 100, 1)

    earlier_note = ""
    if earlier_avg_pnl is not None:
        if earlier_avg_pnl >= 0:
            earlier_note = (
                f" Longs closed earlier averaged a ${earlier_avg_pnl:,.2f} "
                "gain per position."
            )
        else:
            earlier_note = (
                f" Longs closed earlier averaged a ${abs(earlier_avg_pnl):,.2f} "
                "loss per position."
            )

    return {
        "type": "theta_decay_risk",
        "level": "warning",
        "message": (
            f"{held_pct_display}% of your closed long options ({len(window)} of "
            f"{eligible_count}) were held into the final {THETA_DECAY_WINDOW_DTE} days "
            f"before expiration, with a net loss of ${abs(window_pnl):,.2f} on those "
            f"positions (about ${abs(window_avg_pnl):,.2f} per position)."
            f"{earlier_note} "
            "Theta decay accelerates sharply in that window. Consider setting a rule to "
            f"close or roll long options before {THETA_DECAY_WINDOW_DTE} days to "
            "expiration."
        ),
        "window_dte": THETA_DECAY_WINDOW_DTE,
        "long_positions_closed": eligible_count,
        "held_into_window": len(window),
        "held_into_window_pct": round(held_pct, 4),
        "expired_worthless": expired_worthless,
        "avg_dte_at_close": avg_dte_at_close,
        "window_pnl": round(window_pnl, 2),
        "window_avg_pnl": window_avg_pnl,
        "earlier_avg_pnl": earlier_avg_pnl,
    }


def check_expired_worthless_pattern(pnl_data: dict) -> dict | None:
    """Warn when closed long (BTO) options often expire worthless (OEXP) at a loss."""
    expired_losses: list[float] = []
    eligible_count = 0

    for entry in pnl_data.get("trade_pnl") or []:
        if not isinstance(entry, dict):
            continue
        if entry.get("open_action") != "BTO":
            continue
        close_action = entry.get("close_action")
        if not isinstance(close_action, str) or not close_action:
            continue
        pnl = _finite_pnl_from_trade_entry(entry)
        if pnl is None:
            continue
        eligible_count += 1
        if close_action == "OEXP" and pnl < 0:
            expired_losses.append(pnl)

    if eligible_count < MIN_LONG_POSITIONS_FOR_THETA_CHECK:
        return None

    expired_count = len(expired_losses)
    if expired_count < MIN_EXPIRED_WORTHLESS_COUNT:
        return None

    share = expired_count / eligible_count
    if share <= EXPIRED_WORTHLESS_SHARE_THRESHOLD:
        return None

    total_loss = round(abs(sum(expired_losses)), 2)
    avg_loss = round(total_loss / expired_count, 2)
    pct_display = round(share * 100, 1)

    return {
        "type": "expired_worthless_pattern",
        "level": "warning",
        "message": (
            f"{pct_display}% of your closed long options ({expired_count} of "
            f"{eligible_count}) expired worthless, with a net loss of "
            f"${total_loss:,.2f} on those positions (about ${avg_loss:,.2f} "
            "per position). Consider exiting or rolling losing longs before "
            "expiration instead of holding them to expiry."
        ),
        "expired_worthless": expired_count,
        "long_positions_closed": eligible_count,
        "expired_worthless_pct": round(share, 4),
        "total_loss": total_loss,
        "avg_loss": avg_loss,
    }


def _parse_trade_expiration_date(trade: dict) -> datetime | None:
    expiration_s = str(trade.get("expiration") or "").strip()
    if not expiration_s:
        return None
    try:
        return datetime.strptime(expiration_s, "%Y-%m-%d")
    except ValueError:
        return None


def _long_leg_for_coverage(trade: dict) -> tuple[str, str, float, datetime] | None:
    """Return (underlying, option_type, strike, expiration) for a usable BTO leg."""
    underlying = str(trade.get("underlying") or "").strip().upper()
    if not underlying:
        return None
    option_type = str(trade.get("option_type") or "").strip().upper()
    if option_type not in VALID_OPTION_TYPES:
        return None
    strike_raw = trade.get("strike")
    if _is_invalid_positive(strike_raw):
        return None
    strike = float(strike_raw)  # type: ignore[arg-type]
    expiration = _parse_trade_expiration_date(trade)
    if expiration is None:
        return None
    return (underlying, option_type, strike, expiration)


def _short_covered_by_longs(
    sto_underlying: str,
    sto_type: str,
    sto_exp: datetime,
    long_legs: list[tuple[str, str, float, datetime]],
) -> bool:
    for underlying, option_type, _long_strike, long_exp in long_legs:
        if underlying != sto_underlying or option_type != sto_type:
            continue
        if long_exp < sto_exp:
            continue
        return True
    return False


def check_naked_selling_habit(trades: list[dict]) -> dict | None:
    """Return a warning dict if naked/undefined-risk selling is a recurring habit."""
    long_legs: list[tuple[str, str, float, datetime]] = []
    for trade in trades:
        if not isinstance(trade, dict):
            continue
        if _normalize_option_action(trade.get("action")) != "BTO":
            continue
        leg = _long_leg_for_coverage(trade)
        if leg is not None:
            long_legs.append(leg)

    short_positions_opened = 0
    naked_short_count = 0
    naked_calls = 0
    naked_puts = 0
    naked_underlyings: set[str] = set()

    for index, trade in enumerate(trades):
        if not isinstance(trade, dict):
            continue
        if _normalize_option_action(trade.get("action")) != "STO":
            continue
        underlying = str(trade.get("underlying") or "").strip().upper()
        option_type = str(trade.get("option_type") or "").strip().upper()
        if not underlying:
            logger.warning(
                "check_naked_selling_habit: trade skipped due to missing underlying at index %s",
                index,
            )
            continue
        if option_type not in VALID_OPTION_TYPES:
            continue
        if _is_invalid_positive(trade.get("strike")):
            continue
        sto_exp = _parse_trade_expiration_date(trade)
        if sto_exp is None:
            continue

        short_positions_opened += 1
        if _short_covered_by_longs(underlying, option_type, sto_exp, long_legs):
            continue

        naked_short_count += 1
        naked_underlyings.add(underlying)
        if option_type == "CALL":
            naked_calls += 1
        else:
            naked_puts += 1

    if naked_short_count < MIN_NAKED_SHORT_COUNT:
        return None

    share = naked_short_count / short_positions_opened
    if share <= NAKED_SHORT_SHARE_THRESHOLD:
        return None

    pct_display = round(share * 100, 1)
    underlyings_sorted = sorted(naked_underlyings)
    underlying_note = ", ".join(underlyings_sorted)

    return {
        "type": "naked_selling_habit",
        "level": "warning",
        "message": (
            f"{pct_display}% of your short option positions ({naked_short_count} of "
            f"{short_positions_opened}) were opened without a protective long leg. "
            "Short calls can carry unlimited upside risk; short puts can involve "
            "very large losses. Consider defined-risk spreads and position-size limits. "
            "This analysis cannot detect cash-secured puts or covered calls from "
            "options data alone."
            + (
                f" Naked shorts included underlyings: {underlying_note}."
                if underlying_note
                else ""
            )
        ),
        "naked_short_count": naked_short_count,
        "short_positions_opened": short_positions_opened,
        "naked_short_pct": round(share, 4),
        "naked_calls": naked_calls,
        "naked_puts": naked_puts,
        "underlyings": underlyings_sorted,
    }


def _dte_at_open_days(entry: dict) -> int | None:
    open_date_s = entry.get("open_date")
    expiration_s = entry.get("expiration")
    if not (open_date_s and expiration_s):
        return None
    try:
        open_date = datetime.strptime(str(open_date_s), "%Y-%m-%d")
        expiration = datetime.strptime(str(expiration_s), "%Y-%m-%d")
    except (TypeError, ValueError):
        return None
    dte = (expiration - open_date).days
    return dte if dte >= 0 else None


def check_lottery_ticket_habit(pnl_data: dict) -> dict | None:
    """Warn when cheap long options (lottery tickets) are a recurring losing habit."""
    lottery: list[float] = []
    other: list[float] = []
    lottery_cost = 0.0
    total_long_cost = 0.0
    lottery_wins = 0

    for entry in pnl_data.get("trade_pnl") or []:
        if not isinstance(entry, dict):
            continue
        if entry.get("open_action") != "BTO":
            continue
        pnl = _finite_pnl_from_trade_entry(entry)
        if pnl is None:
            continue
        open_premium = _finite_nonneg_number(entry.get("open_premium"))
        cost = _finite_nonneg_number(entry.get("cost"))
        if open_premium is None or cost is None or open_premium == 0:
            continue

        dte_at_open = _dte_at_open_days(entry)
        if dte_at_open is None:
            continue

        total_long_cost += cost
        is_lottery = (
            open_premium <= LOTTERY_MAX_PREMIUM and dte_at_open > THETA_DECAY_WINDOW_DTE
        )
        if is_lottery:
            lottery.append(pnl)
            lottery_cost += cost
            if pnl > 0:
                lottery_wins += 1
        else:
            other.append(pnl)

    eligible_count = len(lottery) + len(other)
    if eligible_count < MIN_LONG_POSITIONS_FOR_THETA_CHECK:
        return None

    lottery_count = len(lottery)
    if lottery_count < MIN_LOTTERY_COUNT:
        return None

    share = lottery_count / eligible_count
    if share <= LOTTERY_SHARE_THRESHOLD:
        return None

    lottery_pnl = round(sum(lottery), 2)
    if lottery_pnl >= 0:
        return None

    other_pnl = round(sum(other), 2)
    other_avg_pnl = round(other_pnl / len(other), 2) if other else None
    lottery_avg_pnl = round(lottery_pnl / lottery_count, 2)
    premium_share = lottery_cost / total_long_cost if total_long_cost > 0 else 0.0
    lottery_win_rate = round(lottery_wins / lottery_count, 4)
    pct_display = round(share * 100, 1)
    premium_share_display = round(premium_share * 100, 1)
    win_rate_display = round(lottery_win_rate * 100, 1)

    other_note = ""
    if other_avg_pnl is not None:
        if other_avg_pnl >= 0:
            other_note = (
                f" Your other long options averaged a ${other_avg_pnl:,.2f} "
                "gain per position."
            )
        else:
            other_note = (
                f" Your other long options averaged a ${abs(other_avg_pnl):,.2f} "
                "loss per position."
            )

    return {
        "type": "lottery_ticket_habit",
        "level": "warning",
        "message": (
            f"{pct_display}% of your closed long options ({lottery_count} of "
            f"{eligible_count}) were low-priced long options "
            f"(opened at ${LOTTERY_MAX_PREMIUM:.2f} per share or less, with more "
            f"than {THETA_DECAY_WINDOW_DTE} days to expiration; premium is a "
            "stand-in because delta is not available). "
            f"They account for {premium_share_display}% of premium spent on longs "
            f"and had a {win_rate_display:.1f}% win rate, with a net loss of "
            f"${abs(lottery_pnl):,.2f} on those positions (about "
            f"${abs(lottery_avg_pnl):,.2f} per position)."
            f"{other_note} Consider treating cheap long-dated contracts as "
            "full-loss bets and sizing them so many losers do not dominate "
            "your long-options budget. Occasional big winners can hide steady "
            "losses on these positions."
        ),
        "lottery_count": lottery_count,
        "long_positions_closed": eligible_count,
        "lottery_pct": round(share, 4),
        "premium_share_pct": round(premium_share, 4),
        "lottery_win_rate_pct": lottery_win_rate,
        "lottery_pnl": lottery_pnl,
        "other_pnl": other_pnl,
        "other_avg_pnl": other_avg_pnl,
        "max_premium_per_share": LOTTERY_MAX_PREMIUM,
    }


def analyze_uploaded_options(csv_data: str) -> dict:
    """Main entry point: sanitize, detect format, parse, validate, and return analysis results."""
    # TODO:
    raise NotImplementedError


# ---------------------------------------------------------------------------
# Broker format normalisation
# Shared symbol decoders (_parse_robinhood_option_description, _parse_occ_option_symbol)
# are broker-agnostic; future broker normalizers should reuse them instead of re-parsing.
# ---------------------------------------------------------------------------


def _detect_options_broker_format(csv_data: str) -> str | None:
    """Return a broker name string if a known brokerage export is detected, else None."""
    return _detect_broker_format(csv_data)


# Trans Code values that represent actual options trades (not dividends, transfers, etc.)
_ROBINHOOD_OPTIONS_TRADE_CODES = VALID_OPTION_ACTIONS

_ROBINHOOD_OPTION_DESC_RE = re.compile(
    r"^(?P<underlying>[A-Za-z0-9.\-]+)\s+"
    r"(?P<expiration>\d{1,2}/\d{1,2}/\d{4})\s+"
    r"(?P<option_type>Call|Put)\s+"
    r"\$(?P<strike>[\d,]+(?:\.\d+)?)$",
    re.IGNORECASE,
)


def _parse_robinhood_option_description(description: str) -> dict | None:
    """Parse 'AAPL 1/19/2024 Call $185.00' into underlying/expiration/option_type/strike."""
    match = _ROBINHOOD_OPTION_DESC_RE.match(description.strip())
    if not match:
        return None
    expiration = _parse_mdy_date(match["expiration"])
    if expiration is None:
        return None
    return {
        "underlying": match["underlying"].upper(),
        "option_type": match["option_type"].upper(),
        "strike": match["strike"].replace(",", ""),
        "expiration": expiration,
    }


_OCC_SUFFIX_LEN = 15  # 6 date + 1 type + 8 strike; must match _OCC_SUFFIX_RE
_OCC_SUFFIX_RE = re.compile(
    r"^(?P<date>\d{6})(?P<type>[CP])(?P<strike>\d{8})$",
    re.IGNORECASE,
)


def _parse_occ_option_symbol(symbol: str) -> dict | None:
    """Parse an OCC symbol (root + YYMMDD + C/P + 8-digit strike*1000)."""
    stripped = symbol.strip()
    if len(stripped) <= _OCC_SUFFIX_LEN:
        return None
    root = stripped[:-_OCC_SUFFIX_LEN].strip()
    if not root:
        return None
    match = _OCC_SUFFIX_RE.match(stripped[-_OCC_SUFFIX_LEN:])
    if not match:
        return None
    try:
        # %y pivot: Python maps 00-68 -> 2000-2068, 69-99 -> 1969-1999
        expiration = datetime.strptime(match["date"], "%y%m%d").strftime("%Y-%m-%d")
    except ValueError:
        return None
    strike_int = int(match["strike"])
    strike_value = strike_int / 1000
    strike_str = (
        f"{strike_value:.2f}" if strike_int % 10 == 0 else f"{strike_value:.3f}"
    )
    return {
        "underlying": root.upper(),
        "option_type": "CALL" if match["type"].upper() == "C" else "PUT",
        "strike": strike_str,
        "expiration": expiration,
    }


def _normalize_robinhood_options(csv_data: str) -> str:
    """Convert a Robinhood options CSV export to the canonical detailed options format."""
    reader = csv.DictReader(io.StringIO(csv_data))
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(
        [
            "date",
            "underlying",
            "option_type",
            "action",
            "strike",
            "expiration",
            "contracts",
            "premium",
        ]
    )
    for row in reader:
        trans_code = (row.get("Trans Code") or "").strip().upper()
        if trans_code not in _ROBINHOOD_OPTIONS_TRADE_CODES:
            continue
        raw_date = (row.get("Activity Date") or "").strip()
        date_val = _parse_mdy_date(raw_date)
        if date_val is None:
            continue
        parsed_desc = _parse_robinhood_option_description(row.get("Description") or "")
        if parsed_desc is None:
            continue
        # Quantity is passed through as-is; positive-integer validation is in parse_options_detailed.
        contracts = (row.get("Quantity") or "").strip()
        raw_premium = (row.get("Price") or "").strip().lstrip("$").replace(",", "")
        premium = raw_premium if raw_premium else "0"
        writer.writerow(
            [
                date_val,
                parsed_desc["underlying"],
                parsed_desc["option_type"],
                trans_code,
                parsed_desc["strike"],
                parsed_desc["expiration"],
                contracts,
                premium,
            ]
        )
    return out.getvalue()


def normalize_options_broker_format(csv_data: str) -> str:
    """Detect and convert known broker export formats to the canonical options schema.

    Returns the data unchanged if no known broker format is detected.
    Currently supports: Robinhood.
    """
    broker = _detect_options_broker_format(csv_data)
    if broker == "robinhood":
        logger.info(
            "Detected Robinhood options export; normalizing to canonical format"
        )
        return _normalize_robinhood_options(csv_data)
    return csv_data
