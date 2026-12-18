"""Shared OI/spot target and stop management for CASH and FUTURES Swing trades.

Each instrument mode runs in its own scheduler module. Trade progression is persisted
on the trade so a restart cannot move a target backwards.
"""
from __future__ import annotations

import asyncio
import logging
import math
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import text

from app.db.session import get_engine
from app.providers.apiplatform.registry import get_apiplatform_client
from app.services import live_market_data, trade_terminal
from app.services.live_quotes import live_quotes

logger = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")
POLL_SECONDS = 5
MAX_SPOT_QUOTE_AGE_SECONDS = 30
MAX_CHAIN_SPOT_DEVIATION_PERCENT = 0.75
TERMINAL = {"CLOSED", "CANCELLED", "REJECTED", "EXPIRED"}


def _num(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(str(value).replace(",", "").replace("%", "").strip())
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def _resolve_option_metadata(symbol: str) -> tuple[str, int] | None:
    exchange = "BFO" if symbol in {"SENSEX", "BANKEX"} else "NFO"
    today = datetime.now(IST).date()
    with get_engine().connect() as connection:
        row = connection.execute(text("""
            SELECT expiry, MAX(lot_size) AS lot_size
            FROM instruments
            WHERE source = 'KITE' AND is_active = TRUE
              AND exchange = :exchange AND name = :symbol
              AND instrument_type IN ('CE', 'PE') AND expiry >= :today
            GROUP BY expiry ORDER BY expiry ASC LIMIT 1
        """), {"exchange": exchange, "symbol": symbol, "today": today}).mappings().first()
    if not row:
        return None
    expiry = row["expiry"].strftime("%Y-%m-%d") if hasattr(row["expiry"], "strftime") else str(row["expiry"])
    return expiry, max(1, int(row["lot_size"] or 1))


def _resolve_spot_instrument_token(symbol: str) -> int | None:
    exchange = "BSE" if symbol in {"SENSEX", "BANKEX"} else "NSE"
    with get_engine().connect() as connection:
        row = connection.execute(text("""
            SELECT instrument_token
            FROM instruments
            WHERE source = 'KITE' AND is_active = TRUE
              AND exchange = :exchange AND tradingsymbol = :symbol
              AND instrument_type = 'EQ'
            ORDER BY instrument_version DESC LIMIT 1
        """), {"exchange": exchange, "symbol": symbol}).first()
    return int(row[0]) if row and row[0] else None


def _fresh_spot_quote(symbol: str, now: datetime | None = None) -> dict[str, Any] | None:
    """Return a recent Kite quote for the underlying spot instrument, never a futures contract."""
    token = _resolve_spot_instrument_token(symbol)
    if token is None:
        logger.warning("OI monitor cannot resolve underlying spot instrument: %s", symbol)
        return None
    quote = live_quotes.get(token)
    if quote is None:
        live_market_data.subscribe([token], mode="quote")
        quote = live_quotes.get(token)
    if quote is None:
        return None
    price = _num(quote.get("last_price", quote.get("lastPrice")))
    received_at = quote.get("received_at")
    if price is None or price <= 0 or not received_at:
        return None
    try:
        received = datetime.fromisoformat(str(received_at))
        if received.tzinfo is None:
            received = received.replace(tzinfo=UTC)
        current = now or datetime.now(UTC)
        if current.tzinfo is None:
            current = current.replace(tzinfo=UTC)
        age = (current - received).total_seconds()
    except (TypeError, ValueError):
        return None
    if age < -5 or age > MAX_SPOT_QUOTE_AGE_SECONDS:
        logger.info("OI monitor waiting for fresh underlying quote: %s age_seconds=%.1f", symbol, age)
        return None
    return {"price": price, "received_at": received.isoformat(), "age_seconds": age, "instrument_token": token}


def _chain_spot_matches_quote(chain_spot: float, quote_spot: float) -> bool:
    if chain_spot <= 0 or quote_spot <= 0:
        return False
    return abs(chain_spot - quote_spot) / quote_spot * 100 <= MAX_CHAIN_SPOT_DEVIATION_PERCENT


def _chain_snapshot(symbol: str) -> tuple[float, list[dict[str, Any]]] | None:
    metadata = _resolve_option_metadata(symbol)
    if not metadata:
        return None
    expiry, lot_size = metadata
    payload = get_apiplatform_client().fetch_option_chain(symbol, expiry, lot_size)
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    rows = data.get("OptionChain") if isinstance(data, dict) else None
    spot = _num(data.get("Price_S")) if isinstance(data, dict) else None
    if spot is None or spot <= 0 or not isinstance(rows, list):
        return None
    clean = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        strike = _num(row.get("strike"))
        if strike is not None:
            clean.append({**row, "strike": strike})
    clean.sort(key=lambda row: row["strike"])
    return (spot, clean) if clean else None


def _reversal(row: dict[str, Any] | None, field: str) -> float | None:
    return _num(row.get(field)) if row else None


def _initial_state(rows: list[dict[str, Any]], spot: float, bullish: bool) -> dict[str, Any] | None:
    atm_index = min(range(len(rows)), key=lambda i: (abs(rows[i]["strike"] - spot), rows[i]["strike"]))
    atm = rows[atm_index]
    lower = rows[atm_index - 1] if atm_index > 0 else None
    higher = rows[atm_index + 1] if atm_index + 1 < len(rows) else None
    if bullish:
        target_row = higher if spot > atm["strike"] and higher else atm
        stop_row = lower
        target = _reversal(target_row, "calReversal")
        stop = _reversal(stop_row, "putReversal")
    else:
        target_row = lower if spot < atm["strike"] and lower else atm
        stop_row = higher
        target = _reversal(target_row, "putReversal")
        stop = _reversal(stop_row, "calReversal")
    if target is None or stop is None:
        return None
    # OI reversal levels are underlying spot levels and must be on the correct side.
    if bullish and not (target > spot and stop < spot):
        return None
    if not bullish and not (target < spot and stop > spot):
        return None
    return {
        "version": 1,
        "direction": "BULLISH" if bullish else "BEARISH",
        "previous_spot": spot,
        "target_strike": target_row["strike"],
        "target": target,
        "stop_loss": stop,
        "final_concentration_strike": _final_concentration(rows, target_row["strike"], bullish),
        "last_processed_spot": spot,
        "initialized_at": datetime.now(IST).isoformat(),
        "progression_count": 0,
    }


def _final_concentration(rows: list[dict[str, Any]], from_strike: float, bullish: bool) -> float:
    """Use the outermost local OI peak in the trade direction as the terminal checkpoint.

    No arbitrary percentage threshold is imposed. A peak is a listed strike whose
    side-specific OI is not lower than either adjacent listed strike.
    """
    field = "callOI" if bullish else "putOI"
    candidates = []
    for index, row in enumerate(rows):
        strike = row["strike"]
        if (bullish and strike < from_strike) or (not bullish and strike > from_strike):
            continue
        oi = _num(row.get(field))
        if oi is None or oi <= 0:
            continue
        left = _num(rows[index - 1].get(field)) if index > 0 else None
        right = _num(rows[index + 1].get(field)) if index + 1 < len(rows) else None
        if (left is None or oi >= left) and (right is None or oi >= right):
            candidates.append(strike)
    if candidates:
        return max(candidates) if bullish else min(candidates)
    # If the current checkpoint is itself the only available concentration,
    # do not invent a farther target.
    return from_strike


def _strictly_crossed(bullish: bool, previous: float, current: float, strike: float) -> bool:
    return previous <= strike < current if bullish else previous >= strike > current


def _next_row(rows: list[dict[str, Any]], strike: float, bullish: bool) -> dict[str, Any] | None:
    index = next((i for i, row in enumerate(rows) if row["strike"] == strike), None)
    if index is None:
        return None
    next_index = index + 1 if bullish else index - 1
    return rows[next_index] if 0 <= next_index < len(rows) else None


def _improves_stop(bullish: bool, proposed: float, existing: float | None) -> bool:
    return existing is None or (proposed > existing if bullish else proposed < existing)


def _close_for_oi_stop_if_breached(
    trade: dict[str, Any], spot: float, stop: float | None
) -> bool:
    bullish = str(trade.get("direction") or "").upper() == "BUY"
    breached = stop is not None and (spot <= stop if bullish else spot >= stop)
    if not breached:
        return False
    latest = trade_terminal.get_trade(trade["trade_id"]) or trade
    exit_price = _num(latest.get("last_price"))
    if exit_price is None or exit_price <= 0:
        logger.warning("OI stop breached but traded-instrument LTP unavailable; retaining trade %s", trade.get("trade_id"))
        return False
    trade_terminal.update_trade(trade["trade_id"], {
        "status": "CLOSED", "exit_price": exit_price, "average_exit_price": exit_price,
        "exit_method": "OI_SPOT_STOP_LOSS",
        "exit_reason": f"Underlying spot breached OI stop level {stop:.4f}",
        "auto_exit": True, "auto_exit_at": datetime.now(IST).isoformat(),
        "auto_exit_reason": "OI_SPOT_STOP_LOSS_BREACHED",
    }, event_type="SWING_OI_STOP_EXIT")
    return True


def _process_trade(trade: dict[str, Any], spot: float, rows: list[dict[str, Any]]) -> None:
    bullish = str(trade.get("direction") or "").upper() == "BUY"
    state = trade.get("oi_target_state")
    if not isinstance(state, dict) or state.get("version") != 1:
        state = _initial_state(rows, spot, bullish)
        if not state:
            logger.info("OI monitor waiting for valid initial reversal levels: %s", trade.get("trade_id"))
            return
        trade_terminal.update_trade(trade["trade_id"], {
            "risk_management_mode": "OI_SPOT",
            "target": state["target"],
            "stop_loss": state["stop_loss"],
            "oi_target_state": state,
        }, event_type="SWING_OI_INITIALIZED")
        _close_for_oi_stop_if_breached(trade, spot, state["stop_loss"])
        return

    previous = _num(state.get("last_processed_spot"))
    if previous is None:
        previous = spot
    current_target_strike = _num(state.get("target_strike"))
    final_strike = _num(state.get("final_concentration_strike"))
    if current_target_strike is None or final_strike is None:
        return

    updates: dict[str, Any] = {}
    target = _num(state.get("target"))
    stop = _num(state.get("stop_loss"))
    progression_count = int(state.get("progression_count") or 0)
    blocked_on_missing_reversal = False

    # Process every strictly crossed listed strike in order. A missing reversal
    # blocks progression at that strike; it is never skipped or marked processed.
    while _strictly_crossed(bullish, previous, spot, current_target_strike):
        if current_target_strike == final_strike:
            break
        next_row = _next_row(rows, current_target_strike, bullish)
        if not next_row:
            break
        next_strike = next_row["strike"]
        target_field = "calReversal" if bullish else "putReversal"
        next_target = _reversal(next_row, target_field)
        if next_target is None:
            blocked_on_missing_reversal = True
            break
        current_target_strike = next_strike
        target = next_target
        progression_count += 1
        # Trail to the opposing reversal at the adjacent strike behind the
        # new target checkpoint. Stop is monotonic and never loosened.
        protective_row = _next_row(rows, current_target_strike, not bullish)
        stop_field = "putReversal" if bullish else "calReversal"
        proposed_stop = _reversal(protective_row, stop_field)
        if proposed_stop is not None and _improves_stop(bullish, proposed_stop, stop):
            stop = proposed_stop
        if current_target_strike == final_strike:
            break

    # Persist spot on every successful chain read, including pullbacks. This
    # prevents a pullback from undoing a completed strike crossing.
    new_state = {
        **state,
        "previous_spot": previous,
        # Keep the prior spot when blocked so a later valid reversal can
        # retry the same already-crossed checkpoint without requiring a recross.
        "last_processed_spot": previous if blocked_on_missing_reversal else spot,
        "target_strike": current_target_strike,
        "target": target,
        "stop_loss": stop,
        "progression_count": progression_count,
        "last_evaluated_at": datetime.now(IST).isoformat(),
    }
    if (
        target != _num(state.get("target"))
        or stop != _num(state.get("stop_loss"))
        or spot != previous
    ):
        updates.update({"oi_target_state": new_state, "target": target, "stop_loss": stop})
        trade_terminal.update_trade(trade["trade_id"], updates, event_type="SWING_OI_PROGRESS")

    # Trigger uses underlying spot; simulated exit uses the traded instrument LTP.
    _close_for_oi_stop_if_breached(trade, spot, stop)


async def run_mode(mode: str) -> None:
    mode = mode.upper()
    if mode not in {"CASH", "FUTURES"}:
        raise ValueError("OI monitor mode must be CASH or FUTURES")
    logger.info("%s Swing OI monitor started", mode)
    while True:
        try:
            trades = [
                trade for trade in trade_terminal.list_trades(source="SWING")
                if str(trade.get("status") or "OPEN").upper() not in TERMINAL
                and str((trade.get("entry_signal_snapshot") or {}).get("instrument") or "").upper() == mode
            ]
            for trade in trades:
                symbol = str(trade.get("underlying") or "").strip().upper()
                if not symbol:
                    continue
                try:
                    quote = await asyncio.to_thread(_fresh_spot_quote, symbol)
                    if not quote:
                        continue
                    snapshot = await asyncio.to_thread(_chain_snapshot, symbol)
                    if not snapshot:
                        logger.info("%s OI monitor has no valid option-chain snapshot for %s", mode, symbol)
                        continue
                    chain_spot, rows = snapshot
                    # The option-chain request can take time; re-read the Kite cache
                    # after it returns so a previously fresh quote cannot go stale in flight.
                    quote = await asyncio.to_thread(_fresh_spot_quote, symbol)
                    if not quote:
                        continue
                    if not _chain_spot_matches_quote(chain_spot, quote["price"]):
                        logger.warning(
                            "%s OI monitor rejected inconsistent spot for %s: chain=%.4f kite=%.4f deviation=%.3f%%",
                            mode, symbol, chain_spot, quote["price"],
                            abs(chain_spot - quote["price"]) / quote["price"] * 100,
                        )
                        continue
                    logger.debug(
                        "%s OI monitor processing %s: spot=%.4f quote_age=%.1fs rows=%d",
                        mode, symbol, chain_spot, quote["age_seconds"], len(rows),
                    )
                    await asyncio.to_thread(_process_trade, trade, chain_spot, rows)
                except Exception:
                    logger.exception("%s OI monitor failed for trade %s", mode, trade.get("trade_id"))
        except Exception:
            logger.exception("%s Swing OI monitor cycle failed", mode)
        await asyncio.sleep(POLL_SECONDS)
