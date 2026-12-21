"""Independent APIPLATFORM monitor for open Swing trades.

Each underlying is fetched independently through the shared APIPLATFORM client.
The last observed RS status and market snapshot are persisted on the canonical
trade record so status transitions survive backend restarts.
"""
from __future__ import annotations

import asyncio
import logging
import math
import time
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import text

from app.db.session import get_engine
from app.providers.apiplatform.registry import get_apiplatform_client
from app.services import trade_terminal

logger = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")
SYMBOL_GAP_SECONDS = 3
CYCLE_WAIT_SECONDS = 10
MAX_EXIT_QUOTE_AGE_SECONDS = 30
TERMINAL = {"CLOSED", "CANCELLED", "REJECTED", "EXPIRED"}
PRE_EXIT_STATUSES = {"STRONG", "WTT", "STRONG/WTT", "STRING/WTT"}


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(str(value).replace(",", "").replace("%", "").strip())
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _status(value: Any) -> str:
    return str(value or "").strip().upper().replace(" ", "")


def _status_field(side: str) -> str:
    normalized = str(side or "").strip().upper()
    if normalized in {"BULLISH", "BULL", "BUY"}:
        return "S_OI_Status"
    if normalized in {"BEARISH", "BEAR", "SELL"}:
        return "R_OI_Status"
    raise ValueError("Swing entry snapshot must identify BULLISH or BEARISH side")


def _status_transition(previous: Any, current: Any) -> bool:
    return _status(previous) in PRE_EXIT_STATUSES and _status(current) == "WTB"


def _target_reached(side: str, spot: float | None, target: float | None) -> bool:
    if spot is None or target is None:
        return False
    normalized = str(side or "").strip().upper()
    if normalized in {"BULLISH", "BULL", "BUY"}:
        return spot >= target
    if normalized in {"BEARISH", "BEAR", "SELL"}:
        return spot <= target
    return False


def _symbol_metadata(symbol: str) -> tuple[str, int] | None:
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


def _payload_data(payload: dict[str, Any]) -> dict[str, Any]:
    nested = payload.get("data")
    return nested if isinstance(nested, dict) else payload


def _extract_snapshot(payload: dict[str, Any], symbol: str, side: str) -> dict[str, Any]:
    data = _payload_data(payload)
    rs_rows = data.get("RS_Status")
    if not isinstance(rs_rows, list) or not rs_rows or not isinstance(rs_rows[-1], dict):
        raise ValueError(f"APIPLATFORM response for {symbol} has no valid RS_Status record")
    fetch_time = data.get("FetchTime")
    if not fetch_time:
        raise ValueError(f"APIPLATFORM response for {symbol} is missing FetchTime")
    field = _status_field(side)
    rs = rs_rows[-1]
    symbol_market = data.get("symbolMarketDirection")
    symbol_market = symbol_market if isinstance(symbol_market, dict) else {}
    return {
        "symbol": symbol,
        "side": str(side).upper(),
        "status_field": field,
        "status": _status(rs.get(field)),
        "price": _number(data.get("Price_S")),
        "fetch_time": str(fetch_time),
        "market_direction": symbol_market.get("marketDirection"),
        "reversal_model": symbol_market.get("reversalModel"),
    }


def _entry_side(trade: dict[str, Any]) -> str:
    snapshot = trade.get("entry_signal_snapshot")
    if isinstance(snapshot, dict):
        side = str(snapshot.get("side") or "").strip().upper()
        if side in {"BULLISH", "BEARISH"}:
            return side
    raise ValueError("Swing trade is missing its persisted bullish/bearish entry side")


def _underlying_target(trade: dict[str, Any]) -> float | None:
    entry = trade.get("entry_signal_snapshot")
    if isinstance(entry, dict):
        target = _number(entry.get("opposite_level"))
        if target is not None and target > 0:
            return target
    target = _number(trade.get("underlying_target"))
    return target if target is not None and target > 0 else None


def _fresh_exit_price(trade: dict[str, Any], now: datetime | None = None) -> float | None:
    price = _number(trade.get("last_price"))
    timestamp = trade.get("last_market_data_at") or trade.get("quote_received_at") or trade.get("quote_timestamp")
    if price is None or price <= 0 or not timestamp:
        return None
    try:
        received = datetime.fromisoformat(str(timestamp).replace("Z", "+00:00"))
        if received.tzinfo is None:
            received = received.replace(tzinfo=UTC)
        current = now or datetime.now(UTC)
        if current.tzinfo is None:
            current = current.replace(tzinfo=UTC)
        age = (current - received.astimezone(UTC)).total_seconds()
    except (TypeError, ValueError):
        return None
    if age < -5 or age > MAX_EXIT_QUOTE_AGE_SECONDS:
        return None
    return price


def _process_trade_snapshot(trade: dict[str, Any], market: dict[str, Any]) -> str:
    """Persist one symbol snapshot and close PAPER trades on confirmed exit rules."""
    trade_id = str(trade["trade_id"])
    latest = trade_terminal.get_trade(trade_id) or trade
    if str(latest.get("status") or "OPEN").upper() in TERMINAL:
        return "TERMINAL"
    if str(latest.get("execution_mode") or "PAPER").upper() != "PAPER":
        return "SKIPPED_LIVE_BROKER_MANAGED"

    side = _entry_side(latest)
    previous_snapshot = latest.get("active_trade_monitor_snapshot")
    previous_snapshot = previous_snapshot if isinstance(previous_snapshot, dict) else {}
    previous_status = previous_snapshot.get("last_status")
    current_status = market["status"]
    target = _underlying_target(latest)
    target_hit = _target_reached(side, market.get("price"), target)
    status_hit = _status_transition(previous_status, current_status)
    pending_reason = previous_snapshot.get("pending_exit_reason")
    exit_reason = pending_reason or (
        "UNDERLYING_TARGET_REACHED" if target_hit else
        "RS_STATUS_STRONG_WTT_TO_WTB" if status_hit else None
    )

    same_fetch = previous_snapshot.get("last_fetch_time") == market["fetch_time"]
    if same_fetch and not exit_reason:
        return "UNCHANGED"

    snapshot = {
        **market,
        "previous_status": previous_status,
        "last_status": current_status if not same_fetch else previous_status,
        "last_fetch_time": market["fetch_time"],
        "target": target,
        "target_reached": target_hit,
        "status_transition_detected": status_hit,
        "checked_at": datetime.now(IST).isoformat(),
        "pending_exit_reason": exit_reason,
    }

    if exit_reason:
        exit_price = _fresh_exit_price(latest)
        if exit_price is None:
            snapshot["exit_pending_reason"] = "Waiting for a fresh Kite traded-instrument quote before recording the exit."
            trade_terminal.update_trade(
                trade_id, {"active_trade_monitor_snapshot": snapshot},
                event_type="SWING_ACTIVE_MONITOR_PENDING_EXIT",
            )
            return "EXIT_PENDING_QUOTE"
        trade_terminal.update_trade(trade_id, {
            "status": "CLOSED",
            "exit_price": exit_price,
            "average_exit_price": exit_price,
            "exit_method": "APIPLATFORM_ACTIVE_TRADE_MONITOR",
            "exit_reason": exit_reason,
            "auto_exit": True,
            "auto_exit_at": datetime.now(IST).isoformat(),
            "auto_exit_reason": exit_reason,
            "active_trade_monitor_snapshot": {**snapshot, "pending_exit_reason": None, "exited_at": datetime.now(IST).isoformat()},
        }, event_type="SWING_ACTIVE_MONITOR_EXIT")
        logger.info("Swing Active Trade exited: trade_id=%s symbol=%s reason=%s", trade_id, market["symbol"], exit_reason)
        return "CLOSED"

    trade_terminal.update_trade(
        trade_id, {"active_trade_monitor_snapshot": snapshot},
        event_type="SWING_ACTIVE_MONITOR_SNAPSHOT",
    )
    return "UPDATED"


def _monitor_symbol(symbol: str, trades: list[dict[str, Any]]) -> dict[str, int]:
    metadata = _symbol_metadata(symbol)
    if not metadata:
        logger.warning("Active Trade monitor has no current option metadata for %s", symbol)
        return {"updated": 0, "closed": 0, "skipped": len(trades), "errors": 1}
    expiry, lot_size = metadata
    payload = get_apiplatform_client().fetch_option_chain(symbol, expiry, lot_size)
    counts = {"updated": 0, "closed": 0, "skipped": 0, "errors": 0}
    for trade in trades:
        try:
            market = _extract_snapshot(payload, symbol, _entry_side(trade))
            result = _process_trade_snapshot(trade, market)
            if result == "CLOSED":
                counts["closed"] += 1
            elif result in {"UPDATED", "EXIT_PENDING_QUOTE"}:
                counts["updated"] += 1
            else:
                counts["skipped"] += 1
        except Exception:
            counts["errors"] += 1
            logger.exception("Active Trade monitor failed for %s trade_id=%s", symbol, trade.get("trade_id"))
    return counts


def run_monitor_cycle() -> dict[str, int]:
    """Fetch active Swing symbols sequentially, with the configured inter-symbol gap."""
    trades = trade_terminal.list_trades(source="SWING", status_filter="OPEN")
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for trade in trades:
        symbol = str(trade.get("underlying") or "").strip().upper()
        if symbol:
            grouped[symbol].append(trade)
    total = {"symbols": len(grouped), "updated": 0, "closed": 0, "skipped": 0, "errors": 0}
    for index, (symbol, symbol_trades) in enumerate(sorted(grouped.items())):
        result = _monitor_symbol(symbol, symbol_trades)
        for key in ("updated", "closed", "skipped", "errors"):
            total[key] += result[key]
        if index < len(grouped) - 1:
            time.sleep(SYMBOL_GAP_SECONDS)
    return total


async def run_scheduler() -> None:
    """Run independent symbol fetches, then wait before the next monitoring cycle."""
    while True:
        try:
            result = await asyncio.to_thread(run_monitor_cycle)
            if result["symbols"]:
                logger.info("Swing Active Trade monitor cycle: %s", result)
        except Exception:
            logger.exception("Swing Active Trade monitor cycle failed")
        await asyncio.sleep(CYCLE_WAIT_SECONDS)
