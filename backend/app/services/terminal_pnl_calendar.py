"""Daily realised P&L aggregated only from canonical Trading Terminal records."""
from __future__ import annotations

import json
import logging
import math
from collections import defaultdict
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

from sqlalchemy import text

from app.db.session import get_engine

logger = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")


def _parse_timestamp(value: object) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.astimezone(IST)
    except (TypeError, ValueError):
        return None


def _number(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = Decimal(str(value))
        if not parsed.is_finite():
            return None
        result = float(parsed)
        return result if math.isfinite(result) else None
    except (InvalidOperation, TypeError, ValueError):
        return None


def _paper_realized_pnl(trade: dict) -> float | None:
    """Backfill older PAPER rows only from their own saved terminal entry/exit fields."""
    entry = _number(trade.get("average_entry_price"))
    if entry is None:
        entry = _number(trade.get("entry_price"))
    exit_price = _number(trade.get("average_exit_price"))
    if exit_price is None:
        exit_price = _number(trade.get("exit_price"))
    quantity = _number(trade.get("quantity"))
    if entry is None or exit_price is None or quantity is None or quantity <= 0:
        return None
    difference = exit_price - entry
    if str(trade.get("direction") or "BUY").upper() == "SELL":
        difference = -difference
    return difference * quantity


def get_terminal_pnl_calendar(year: int) -> dict:
    """Read closed PAPER and LIVE trades from trade_records; never call a broker."""
    with get_engine().connect() as connection:
        rows = connection.execute(text("""
            SELECT execution_mode, payload
            FROM trade_records
            WHERE status = 'CLOSED'
        """)).mappings().all()

    daily: dict[str, dict] = defaultdict(lambda: {
        "date": "", "gross_realized_pnl": 0.0, "realized_instruments": 0,
        "closed_trades": 0, "paper_trades": 0, "live_trades": 0,
        "paper_realized_pnl": 0.0, "live_realized_pnl": 0.0,
        "missing_pnl_trades": 0, "_symbols": set(),
    })
    year_missing = 0
    for row in rows:
        payload = row["payload"]
        try:
            trade = json.loads(payload) if isinstance(payload, str) else payload
        except (TypeError, ValueError):
            logger.warning("Skipping malformed terminal trade payload in P&L calendar")
            continue
        if not isinstance(trade, dict):
            continue
        closed_at = _parse_timestamp(trade.get("closed_at"))
        if closed_at is None or closed_at.year != year:
            continue
        mode = str(row["execution_mode"] or trade.get("execution_mode") or "").upper()
        if mode not in {"PAPER", "LIVE"}:
            continue

        day = closed_at.date().isoformat()
        bucket = daily[day]
        bucket["date"] = day
        bucket["closed_trades"] += 1
        bucket["paper_trades" if mode == "PAPER" else "live_trades"] += 1
        pnl = _number(trade.get("gross_realized_pnl"))
        if pnl is None and mode == "PAPER":
            pnl = _paper_realized_pnl(trade)
        if pnl is None:
            bucket["missing_pnl_trades"] += 1
            year_missing += 1
            continue

        bucket["gross_realized_pnl"] += pnl
        bucket["paper_realized_pnl" if mode == "PAPER" else "live_realized_pnl"] += pnl
        symbol = str(trade.get("instrument_symbol") or "").strip().upper()
        if symbol:
            bucket["_symbols"].add(symbol)

    result = []
    for day in sorted(daily):
        bucket = daily[day]
        bucket["gross_realized_pnl"] = round(bucket["gross_realized_pnl"], 2)
        bucket["paper_realized_pnl"] = round(bucket["paper_realized_pnl"], 2)
        bucket["live_realized_pnl"] = round(bucket["live_realized_pnl"], 2)
        bucket["realized_instruments"] = len(bucket.pop("_symbols"))
        result.append(bucket)

    return {
        "year": year, "source": "TRADING_TERMINAL", "basis": "GROSS_REALISED",
        "execution_modes": ["PAPER", "LIVE"], "daily": result,
        "closed_trades_without_saved_realized_pnl": year_missing,
        "message": None if result else "No closed Trading Terminal trades were found for this year.",
    }



def get_terminal_pnl_calendar_trades(trading_date: str) -> dict:
    """Return closed terminal trades for one IST calendar date."""
    try:
        from datetime import date as date_type
        target_date = date_type.fromisoformat(trading_date).isoformat()
    except (TypeError, ValueError):
        raise ValueError("Date must be in YYYY-MM-DD format")

    with get_engine().connect() as connection:
        rows = connection.execute(text("""
            SELECT execution_mode, payload
            FROM trade_records
            WHERE status = 'CLOSED'
        """)).mappings().all()

    trades = []
    for row in rows:
        payload = row["payload"]
        try:
            trade = json.loads(payload) if isinstance(payload, str) else payload
        except (TypeError, ValueError):
            continue
        if not isinstance(trade, dict):
            continue
        closed_at = _parse_timestamp(trade.get("closed_at"))
        if closed_at is None or closed_at.date().isoformat() != target_date:
            continue
        mode = str(row["execution_mode"] or trade.get("execution_mode") or "").upper()
        if mode not in {"PAPER", "LIVE"}:
            continue
        pnl = _number(trade.get("gross_realized_pnl"))
        if pnl is None and mode == "PAPER":
            pnl = _paper_realized_pnl(trade)
        trades.append({
            "trade_id": trade.get("trade_id") or trade.get("id"),
            "execution_mode": mode,
            "instrument_symbol": trade.get("instrument_symbol") or "—",
            "direction": str(trade.get("direction") or "—").upper(),
            "quantity": trade.get("quantity"),
            "entry_price": trade.get("average_entry_price") or trade.get("entry_price"),
            "exit_price": trade.get("average_exit_price") or trade.get("exit_price"),
            "gross_realized_pnl": round(pnl, 2) if pnl is not None else None,
            "strategy": trade.get("strategy") or trade.get("source") or "—",
            "closed_at": trade.get("closed_at"),
            "exit_reason": trade.get("exit_reason") or "—",
        })
    trades.sort(key=lambda item: str(item.get("closed_at") or ""), reverse=True)
    return {"date": target_date, "trades": trades}
