"""Backend-owned APIPLATFORM Swing polling, evaluation and in-memory cache."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import threading
import time
import uuid
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import text

from app.db.session import get_engine
from app.providers.apiplatform.auth import APIPLATFORMAuthError
from app.providers.apiplatform.client import APIPLATFORMClientError
from app.providers.apiplatform.registry import get_apiplatform_client

logger = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")
_cache_lock = threading.RLock()
_cache: dict[str, Any] = {
    "bullish": [],
    "bearish": [],
    "counts": {"bullish": 0, "bearish": 0},
    "option_contracts": {},
    "fetched_at": None,
    "updated_at": None,
    "last_attempt_at": None,
    "last_error": None,
    "stale": True,
    "processing_interval_seconds": 5,
    "evaluation_counts": {"bullish": 0, "bearish": 0, "incomplete_data": 0},
}



def ensure_schema() -> None:
    """Create durable Swing trigger episode state."""
    with get_engine().begin() as connection:
        connection.execute(text("""
            CREATE TABLE IF NOT EXISTS swing_trigger_episodes (
                symbol VARCHAR(64) NOT NULL,
                side VARCHAR(16) NOT NULL,
                episode_id CHAR(36) NOT NULL,
                is_active BOOLEAN NOT NULL DEFAULT TRUE,
                updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
                    ON UPDATE CURRENT_TIMESTAMP(6),
                PRIMARY KEY (symbol, side),
                UNIQUE KEY uq_swing_trigger_episode_id (episode_id)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """))


def _triggered(row: dict[str, Any], side: str) -> bool:
    boundary_raw = row.get("S_OI_Reversal" if side == "bullish" else "R_OI_Reversal")
    boundary = _number(boundary_raw)
    cmp_value = _number(row.get("Price-S"))
    boundary_signal = str(boundary_raw or "").strip().upper()
    immediate = boundary_signal == ("BREAK DOWN" if side == "bullish" else "BREAK OUT")
    crossed = cmp_value is not None and boundary is not None and (
        cmp_value <= boundary if side == "bullish" else cmp_value >= boundary
    )
    return bool(cmp_value is not None and (immediate or crossed))


def sync_trigger_episodes(snapshot: dict[str, Any]) -> dict[tuple[str, str], str]:
    """Persist active/reset states and return stable IDs for current trigger episodes."""
    current: dict[tuple[str, str], str] = {}
    for side in ("bullish", "bearish"):
        for row in snapshot.get(side) or []:
            symbol = str(row.get("symbol") or "").strip().upper()
            if symbol and _triggered(row, side):
                current[(symbol, side)] = ""
    with get_engine().begin() as connection:
        active_rows = connection.execute(text("""
            SELECT symbol, side FROM swing_trigger_episodes WHERE is_active=TRUE FOR UPDATE
        """)).mappings().all()
        for old in active_rows:
            key = (str(old["symbol"]).upper(), str(old["side"]).lower())
            if key not in current:
                connection.execute(text("""
                    UPDATE swing_trigger_episodes SET is_active=FALSE
                    WHERE symbol=:symbol AND side=:side
                """), {"symbol": old["symbol"], "side": old["side"]})
        for (symbol, side) in current:
            existing = connection.execute(text("""
                SELECT episode_id, is_active FROM swing_trigger_episodes
                WHERE symbol=:symbol AND side=:side FOR UPDATE
            """), {"symbol": symbol, "side": side}).first()
            if existing and bool(existing[1]):
                episode_id = str(existing[0])
            else:
                episode_id = str(uuid.uuid4())
                if existing:
                    connection.execute(text("""
                        UPDATE swing_trigger_episodes SET episode_id=:episode_id, is_active=TRUE
                        WHERE symbol=:symbol AND side=:side
                    """), {"episode_id": episode_id, "symbol": symbol, "side": side})
                else:
                    connection.execute(text("""
                        INSERT INTO swing_trigger_episodes (symbol, side, episode_id, is_active)
                        VALUES (:symbol, :side, :episode_id, TRUE)
                    """), {"symbol": symbol, "side": side, "episode_id": episode_id})
            current[(symbol, side)] = episode_id
    return current

def _star(value: Any) -> int | None:
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return None


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    raw = str(value).strip().replace(",", "").replace("%", "")
    if not raw or raw.lower() in {"null", "none", "nan", "—", "-"}:
        return None
    try:
        result = float(raw)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _filtered_records(records: Any, *, side: str) -> list[dict[str, Any]]:
    if not isinstance(records, list):
        return []
    status_field = "S_OI_Status" if side == "bullish" else "R_OI_Status"
    star_field = "S_OI_BullishStarRating" if side == "bullish" else "R_OI_BearishStarRating"
    allowed_status = {"STRONG", "WTT"} if side == "bullish" else {"STRONG", "WTB"}
    selected: dict[str, dict[str, Any]] = {}
    for item in records:
        if not isinstance(item, dict):
            continue
        symbol = str(item.get("symbol") or "").strip().upper()
        status = str(item.get(status_field) or "").strip().upper()
        if not symbol or status not in allowed_status or _star(item.get(star_field)) not in {0, 1}:
            continue
        selected[symbol] = {**item, "symbol": symbol}
    return list(selected.values())


def _read_refresh_seconds() -> int:
    try:
        with get_engine().connect() as connection:
            value = connection.execute(
                text("SELECT setting_value FROM app_settings WHERE setting_key = 'ui.swingRefreshSeconds' LIMIT 1")
            ).scalar_one_or_none()
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except (TypeError, ValueError):
                pass
        seconds = int(float(value)) if value is not None else 5
        return min(300, max(1, seconds))
    except Exception:
        logger.exception("Unable to read Swing refresh interval; using 5 seconds")
        return 5


def _resolve_option_contracts(
    bullish: list[dict[str, Any]],
    bearish: list[dict[str, Any]],
    settings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve each side's configured option type, strike offset and expiry."""
    settings = settings or {}
    candidates: dict[str, tuple[str, float, str, str]] = {}
    for side, rows in (("Bullish", bullish), ("Bearish", bearish)):
        prefix = "swing" + side
        strategy = str(settings.get(prefix + "OptionStrategy") or ("BUY_CE" if side == "Bullish" else "BUY_PE")).upper()
        if strategy not in {"BUY_CE", "BUY_PE", "SELL_CE", "SELL_PE"}:
            continue
        option_type = strategy.rsplit("_", 1)[1]
        for row in rows:
            symbol = str(row.get("symbol") or "").strip().upper()
            spot = _number(row.get("Price-S"))
            if symbol and spot is not None and spot > 0:
                candidates[f"{symbol}:{side.lower()}"] = (symbol, spot, option_type, prefix)
    if not candidates:
        return {}
    results: dict[str, Any] = {}
    today = datetime.now(IST).date()
    with get_engine().connect() as connection:
        for key, (underlying, spot, option_type, prefix) in candidates.items():
            exchange = "BFO" if underlying in {"SENSEX", "BANKEX"} else "NFO"
            expiry_mode = str(settings.get(prefix + "Expiry") or "NEAREST").upper()
            if expiry_mode == "SPECIFIC":
                expiry_text = str(settings.get(prefix + "SpecificExpiry") or "").strip()
                try:
                    expiry_date = datetime.strptime(expiry_text, "%Y-%m-%d").date()
                except ValueError:
                    results[key] = None
                    continue
                if expiry_date < today:
                    results[key] = None
                    continue
                expiry_filter = "AND expiry = :expiry"
                expiry_params = {"expiry": expiry_date}
            else:
                expiry_filter = ""
                expiry_params = {}
            expiries = connection.execute(text(f"""
                SELECT DISTINCT expiry FROM instruments
                WHERE source = 'KITE' AND is_active = TRUE
                  AND exchange = :exchange AND name = :underlying
                  AND instrument_type = :option_type
                  AND expiry >= :today {expiry_filter}
                ORDER BY expiry ASC
            """), {
                "exchange": exchange, "underlying": underlying, "option_type": option_type,
                "today": today, **expiry_params,
            }).scalars().all()
            if not expiries:
                results[key] = None
                continue
            expiry_index = 1 if expiry_mode == "NEXT" else 0
            if expiry_index >= len(expiries):
                results[key] = None
                continue
            selected_expiry = expiries[expiry_index]
            strikes = connection.execute(text("""
                SELECT DISTINCT strike FROM instruments
                WHERE source = 'KITE' AND is_active = TRUE
                  AND exchange = :exchange AND name = :underlying
                  AND instrument_type = :option_type AND expiry = :expiry
                  AND strike IS NOT NULL
                ORDER BY strike ASC
            """), {
                "exchange": exchange, "underlying": underlying,
                "option_type": option_type, "expiry": selected_expiry,
            }).scalars().all()
            strike_values = [float(value) for value in strikes]
            if not strike_values:
                results[key] = None
                continue
            atm_index = min(range(len(strike_values)), key=lambda i: (abs(strike_values[i] - spot), strike_values[i]))
            strike_mode = str(settings.get(prefix + "StrikeSelection") or "ATM").upper()
            offsets = {"ATM": 0, "ITM1": 1, "ITM2": 2, "OTM1": -1, "OTM2": -2}
            if strike_mode not in offsets:
                results[key] = None
                continue
            # For calls, lower strikes are ITM; for puts, higher strikes are ITM.
            direction = -1 if option_type == "CE" else 1
            strike_offset = offsets[strike_mode] * direction
            selected_index = atm_index + strike_offset
            if selected_index < 0 or selected_index >= len(strike_values):
                results[key] = None
                continue
            selected_strike = strike_values[selected_index]
            contract = connection.execute(text("""
                SELECT instrument_token, exchange, tradingsymbol, name, instrument_type,
                       expiry, strike, lot_size, tick_size
                FROM instruments
                WHERE source = 'KITE' AND is_active = TRUE
                  AND exchange = :exchange AND name = :underlying
                  AND instrument_type = :option_type AND expiry = :expiry AND strike = :strike
                ORDER BY instrument_version DESC LIMIT 1
            """), {
                "exchange": exchange, "underlying": underlying, "option_type": option_type,
                "expiry": selected_expiry, "strike": selected_strike,
            }).mappings().first()
            if not contract:
                results[key] = None
                continue
            resolved = dict(contract)
            resolved["instrument_token"] = int(resolved["instrument_token"])
            resolved["strike"] = float(resolved["strike"])
            resolved["lot_size"] = int(resolved["lot_size"] or 1)
            resolved["expiry"] = resolved["expiry"].strftime("%Y-%m-%d") if hasattr(resolved["expiry"], "strftime") else str(resolved["expiry"])
            results[key] = resolved
    return results

def _resolve_cash_contract(symbol: str) -> dict[str, Any] | None:
    """Resolve an NSE cash-equity instrument from the active Kite master."""
    with get_engine().connect() as connection:
        row = connection.execute(text("""
            SELECT instrument_token, exchange, tradingsymbol, name, instrument_type,
                   lot_size, tick_size
            FROM instruments
            WHERE source = 'KITE' AND is_active = TRUE
              AND exchange = 'NSE' AND tradingsymbol = :symbol
              AND instrument_type = 'EQ'
            ORDER BY instrument_version DESC
            LIMIT 1
        """), {"symbol": symbol}).mappings().first()
    if not row:
        return None
    contract = dict(row)
    contract["instrument_token"] = int(contract["instrument_token"])
    contract["lot_size"] = 1
    return contract



def _resolve_future_contract(symbol: str, settings: dict[str, Any], prefix: str) -> dict[str, Any] | None:
    """Resolve the configured nearest/next/specific NSE or BSE future."""
    underlying = symbol.strip().upper()
    exchange = "BFO" if underlying in {"SENSEX", "BANKEX"} else "NFO"
    expiry_mode = str(settings.get(prefix + "Expiry") or "NEAREST").upper()
    today = datetime.now(IST).date()
    params: dict[str, Any] = {"exchange": exchange, "underlying": underlying, "today": today}
    expiry_filter = ""
    if expiry_mode == "SPECIFIC":
        try:
            params["expiry"] = datetime.strptime(str(settings.get(prefix + "SpecificExpiry") or "").strip(), "%Y-%m-%d").date()
        except ValueError:
            return None
        if params["expiry"] < today:
            return None
        expiry_filter = "AND expiry = :expiry"
    elif expiry_mode not in {"NEAREST", "NEXT"}:
        return None
    with get_engine().connect() as connection:
        expiries = connection.execute(text(f"""
            SELECT DISTINCT expiry FROM instruments
            WHERE source = 'KITE' AND is_active = TRUE
              AND exchange = :exchange AND name = :underlying
              AND instrument_type = 'FUT' AND expiry >= :today {expiry_filter}
            ORDER BY expiry ASC
        """), params).scalars().all()
        expiry_index = 1 if expiry_mode == "NEXT" else 0
        if expiry_index >= len(expiries):
            return None
        contract = connection.execute(text("""
            SELECT instrument_token, exchange, tradingsymbol, name, instrument_type,
                   expiry, lot_size, tick_size
            FROM instruments
            WHERE source = 'KITE' AND is_active = TRUE
              AND exchange = :exchange AND name = :underlying
              AND instrument_type = 'FUT' AND expiry = :expiry
            ORDER BY instrument_version DESC LIMIT 1
        """), {"exchange": exchange, "underlying": underlying, "expiry": expiries[expiry_index]}).mappings().first()
    if not contract:
        return None
    resolved = dict(contract)
    resolved["instrument_token"] = int(resolved["instrument_token"])
    resolved["lot_size"] = max(1, int(resolved.get("lot_size") or 1))
    resolved["expiry"] = resolved["expiry"].strftime("%Y-%m-%d") if hasattr(resolved["expiry"], "strftime") else str(resolved["expiry"])
    return resolved


def _evaluate_records(rows: list[dict[str, Any]], *, side: str) -> tuple[list[dict[str, Any]], int]:
    """Validate required prices while preserving provider breakout/breakdown states."""
    incomplete = 0
    evaluated = []
    boundary_field = "S_OI_Reversal" if side == "bullish" else "R_OI_Reversal"
    target_field = "R_OI_Reversal" if side == "bullish" else "S_OI_Reversal"
    expected_condition = "BREAK DOWN" if side == "bullish" else "BREAK OUT"
    condition_code = "BREAK_DOWN" if side == "bullish" else "BREAK_OUT"

    for row in rows:
        cmp_value = _number(row.get("Price-S"))
        boundary_raw = row.get(boundary_field)
        boundary_value = _number(boundary_raw)
        target_value = _number(row.get(target_field))
        boundary_text = str(boundary_raw or "").strip().upper()
        market_condition = condition_code if boundary_text == expected_condition else None
        boundary_valid = boundary_value is not None or market_condition is not None
        ready = cmp_value is not None and cmp_value > 0 and target_value is not None and boundary_valid

        if not ready:
            incomplete += 1
        if not ready:
            reason = "CMP, target or support/resistance data is missing/invalid"
        elif market_condition == "BREAK_DOWN":
            reason = "CMP is already below support (provider reports Break Down)"
        elif market_condition == "BREAK_OUT":
            reason = "CMP is already above resistance (provider reports Break Out)"
        else:
            reason = "Required CMP and reversal levels are available"

        evaluated.append({
            **row,
            "evaluation": {
                "status": "READY_FOR_STRATEGY" if ready else "INCOMPLETE_DATA",
                "market_condition": market_condition,
                "reason": reason,
                "strategy_evaluated": False,
                "order_eligible": False,
            },
        })
    return evaluated, incomplete


def refresh_swing_cache() -> None:
    attempted_at = datetime.now(IST).isoformat()
    with _cache_lock:
        _cache["last_attempt_at"] = attempted_at
    response = get_apiplatform_client().get("/reports/idaddy-swing-live")
    payload = response.json()
    if not isinstance(payload, dict):
        raise TypeError("APIPLATFORM Swing endpoint returned an unexpected payload.")
    bullish = _filtered_records(payload.get("bullish"), side="bullish")
    bearish = _filtered_records(payload.get("bearish"), side="bearish")
    bullish, bullish_incomplete = _evaluate_records(bullish, side="bullish")
    bearish, bearish_incomplete = _evaluate_records(bearish, side="bearish")
    try:
        settings = _read_swing_settings()
        contracts = _resolve_option_contracts(bullish, bearish, settings)
    except Exception:
        logger.exception("Unable to resolve Swing option contracts; retaining records without new contracts")
        with _cache_lock:
            contracts = dict(_cache.get("option_contracts") or {})
    updated_at = datetime.now(IST).isoformat()
    interval = _read_refresh_seconds()
    snapshot = {
        "bullish": bullish,
        "bearish": bearish,
        "counts": {"bullish": len(bullish), "bearish": len(bearish)},
        "option_contracts": contracts,
        "fetched_at": payload.get("FetchTime") or payload.get("fetchTime") or updated_at,
        "updated_at": updated_at,
        "last_attempt_at": attempted_at,
        "last_error": None,
        "stale": False,
        "processing_interval_seconds": interval,
        "evaluation_counts": {
            "bullish": sum(1 for row in bullish if row["evaluation"]["status"] == "READY_FOR_STRATEGY"),
            "bearish": sum(1 for row in bearish if row["evaluation"]["status"] == "READY_FOR_STRATEGY"),
            "incomplete_data": bullish_incomplete + bearish_incomplete,
        },
    }
    with _cache_lock:
        _cache.update(snapshot)


def get_swing_snapshot() -> dict[str, Any]:
    with _cache_lock:
        return json.loads(json.dumps(_cache, default=str))


def _record_refresh_error(exc: Exception) -> None:
    with _cache_lock:
        _cache["last_attempt_at"] = datetime.now(IST).isoformat()
        _cache["last_error"] = str(exc)
        _cache["stale"] = True


async def run_swing_trade_worker() -> None:
    """Refresh and evaluate Swing records, waiting after each completed cycle."""
    while True:
        try:
            await asyncio.to_thread(refresh_swing_cache)
            snapshot = get_swing_snapshot()
            await asyncio.to_thread(_execute_paper_entries, snapshot)
        except (APIPLATFORMClientError, APIPLATFORMAuthError) as exc:
            logger.warning("APIPLATFORM Swing worker refresh failed: %s", exc)
            _record_refresh_error(exc)
        except Exception as exc:
            logger.exception("Unexpected Swing worker cycle failure")
            _record_refresh_error(exc)
        interval = _read_refresh_seconds()
        with _cache_lock:
            _cache["processing_interval_seconds"] = interval
        await asyncio.sleep(interval)


def _read_swing_settings() -> dict[str, Any]:
    """Load the persisted Swing controls from the shared application settings."""
    with get_engine().connect() as connection:
        rows = connection.execute(text(
            "SELECT setting_key, setting_value FROM app_settings WHERE setting_key LIKE 'ui.swing%' OR setting_key = 'ui.targetStopLossStrategy'"
        )).mappings().all()
    settings: dict[str, Any] = {}
    for row in rows:
        value = row["setting_value"]
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except (TypeError, ValueError):
                pass
        settings[str(row["setting_key"])[3:]] = value
    return settings


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _time_allowed(settings: dict[str, Any]) -> bool:
    now = datetime.now(IST).strftime("%H:%M")
    start = str(settings.get("swingEntryStartTime") or "09:30")
    end = str(settings.get("swingEntryEndTime") or "15:00")
    return bool(len(start) == 5 and len(end) == 5 and start <= now < end)


def _risk_price(entry: float, amount: Any, unit: Any, *, is_target: bool) -> float:
    distance = _number(amount)
    if distance is None or distance <= 0:
        raise ValueError("Swing stop-loss and target distances must be greater than zero")
    if str(unit or "PERCENTAGE").upper() in {"PERCENTAGE", "PERCENT", "%"}:
        distance = entry * distance / 100.0
    return round(entry + distance if is_target else max(0.01, entry - distance), 4)


def _set_execution_decision(symbol: str, side: str, status: str, reason: str, trade_id: Any = None) -> None:
    """Publish the latest per-symbol execution decision for the Swing UI."""
    with _cache_lock:
        rows = _cache.get(side) or []
        for row in rows:
            if str(row.get("symbol") or "").upper() == str(symbol or "").upper():
                row["execution"] = {
                    "status": status,
                    "reason": reason,
                    "updated_at": datetime.now(IST).isoformat(),
                    **({"trade_id": trade_id} if trade_id is not None else {}),
                }


def _execute_paper_entries(snapshot: dict[str, Any]) -> None:
    """Create idempotent PAPER Swing trades from confirmed reversal triggers."""
    from app.services.live_quotes import live_quotes
    from app.services import live_market_data, trade_terminal

    settings = _read_swing_settings()
    if not _as_bool(settings.get("swingAutoTradingEnabled", False)):
        for side in ("bullish", "bearish"):
            for row in snapshot.get(side) or []:
                _set_execution_decision(row.get("symbol"), side, "SKIPPED", "Swing Auto Trading is disabled in settings.")
        return
    if str(settings.get("swingExecutionMode") or "PAPER").upper() != "PAPER":
        for side in ("bullish", "bearish"):
            for row in snapshot.get(side) or []:
                _set_execution_decision(row.get("symbol"), side, "SKIPPED", "Execution is fail-closed: Swing currently supports PAPER mode only.")
        return
    if snapshot.get("stale") or not snapshot.get("updated_at"):
        for side in ("bullish", "bearish"):
            for row in snapshot.get(side) or []:
                _set_execution_decision(row.get("symbol"), side, "SKIPPED", "Swing market-data snapshot is stale or unavailable.")
        return
    try:
        updated_at = datetime.fromisoformat(str(snapshot["updated_at"]))
        if updated_at.tzinfo is None:
            updated_at = updated_at.replace(tzinfo=IST)
        if (datetime.now(IST) - updated_at.astimezone(IST)).total_seconds() > 30:
            for side in ("bullish", "bearish"):
                for row in snapshot.get(side) or []:
                    _set_execution_decision(row.get("symbol"), side, "SKIPPED", "Swing snapshot is older than the 30-second execution freshness limit.")
            return
    except (TypeError, ValueError):
        for side in ("bullish", "bearish"):
            for row in snapshot.get(side) or []:
                _set_execution_decision(row.get("symbol"), side, "SKIPPED", "Swing snapshot timestamp is invalid.")
        return
    episode_ids = sync_trigger_episodes(snapshot)

    if not _time_allowed(settings):
        for side in ("bullish", "bearish"):
            for row in snapshot.get(side) or []:
                _set_execution_decision(row.get("symbol"), side, "SKIPPED", "Outside the configured Swing entry window.")
        return

    all_trades = trade_terminal.list_trades(source="SWING")
    active = [trade for trade in all_trades if str(trade.get("status") or "OPEN").upper() == "OPEN"]
    max_open = max(1, int(_number(settings.get("swingMaxConcurrentTrades")) or 5))
    if len(active) >= max_open:
        for side in ("bullish", "bearish"):
            for row in snapshot.get(side) or []:
                _set_execution_decision(row.get("symbol"), side, "SKIPPED", f"Maximum concurrent open trades ({max_open}) has been reached.")
        return

    today = datetime.now(IST).date()
    daily_trades = [trade for trade in all_trades if str(trade.get("created_at") or "").startswith(today.isoformat())]
    max_per_symbol = max(1, int(_number(settings.get("swingMaxTradesPerSymbol")) or 1))
    total_daily_loss = 0.0
    for trade in all_trades:
        if not str(trade.get("created_at") or "").startswith(today.isoformat()):
            continue
        if str(trade.get("status") or "OPEN").upper() == "OPEN":
            entry = float(trade.get("entry_price") or 0)
            last = float(trade.get("last_price") or entry)
            quantity = int(trade.get("quantity") or 0)
            price_change = last - entry
            if str(trade.get("direction") or "BUY").upper() == "SELL":
                price_change = -price_change
            total_daily_loss += price_change * quantity
        else:
            total_daily_loss += float(trade.get("gross_realized_pnl") or 0)
    daily_loss_limit = abs(_number(settings.get("swingMaxDailyLoss")) or 5000)
    if total_daily_loss <= -daily_loss_limit:
        for side in ("bullish", "bearish"):
            for row in snapshot.get(side) or []:
                _set_execution_decision(row.get("symbol"), side, "SKIPPED", f"Daily loss limit of ₹{daily_loss_limit:,.0f} has been reached.")
        return

    for side, rows in (("bullish", snapshot.get("bullish") or []),
                       ("bearish", snapshot.get("bearish") or [])):
        prefix = "swing" + side.title()
        instrument = str(settings.get(prefix + "Instrument") or "OPTIONS").upper()
        if instrument not in {"CASH", "FUTURES", "OPTIONS"}:
            for row in rows:
                _set_execution_decision(row.get("symbol"), side, "SKIPPED", f"{instrument} execution is not yet supported by the current Swing worker.")
            continue

        product = str(settings.get(prefix + "Product") or ("CNC" if instrument == "CASH" else "MIS")).upper()
        order_type = str(settings.get(prefix + "OrderType") or "MARKET").upper()
        allowed_products = {"CNC", "MIS"} if instrument == "CASH" else {"MIS", "NRML"}
        if product not in allowed_products or order_type not in {"MARKET", "LIMIT"}:
            for row in rows:
                _set_execution_decision(row.get("symbol"), side, "SKIPPED", f"Unsupported {instrument} product/order type combination: {product}/{order_type}.")
            continue
        option_strategy = None
        if instrument == "OPTIONS":
            option_strategy = str(settings.get(prefix + "OptionStrategy") or ("BUY_CE" if side == "bullish" else "BUY_PE")).upper()
            if option_strategy not in {"BUY_CE", "BUY_PE", "SELL_CE", "SELL_PE"}:
                for row in rows:
                    _set_execution_decision(row.get("symbol"), side, "SKIPPED", f"Invalid option strategy configured: {option_strategy}.")
                continue
            direction = "BUY" if option_strategy.startswith("BUY_") else "SELL"
        else:
            # Swing side defines the cash-equity direction; option strategy is irrelevant.
            direction = "BUY" if side == "bullish" else "SELL"
        configured_trailing_strategy = str(settings.get("targetStopLossStrategy") or "M-FT-TSL").upper()
        supported_trailing_strategies = {"L-FT-FSL", "M-FT-TSL", "M-TTTS", "H-PT-TSL"}
        if configured_trailing_strategy not in supported_trailing_strategies:
            for row in rows:
                _set_execution_decision(row.get("symbol"), side, "SKIPPED", f"Unsupported trailing strategy: {configured_trailing_strategy}.")
            logger.warning("Unsupported Swing trailing strategy %s; skipping entries", configured_trailing_strategy)
            continue
        strategy = configured_trailing_strategy if _as_bool(settings.get("swingTrailingEnabled", True)) else "L-FT-FSL"

        for row in rows:
            symbol = str(row.get("symbol") or "").upper()
            cmp_value = _number(row.get("Price-S"))
            boundary_raw = row.get("S_OI_Reversal" if side == "bullish" else "R_OI_Reversal")
            boundary = _number(boundary_raw)
            target_level = _number(row.get("R_OI_Reversal" if side == "bullish" else "S_OI_Reversal"))
            boundary_signal = str(boundary_raw or "").strip().upper()
            immediate_signal = (
                boundary_signal == "BREAK DOWN" if side == "bullish"
                else boundary_signal == "BREAK OUT"
            )
            price_trigger = cmp_value is not None and boundary is not None and (
                cmp_value <= boundary if side == "bullish" else cmp_value >= boundary
            )
            triggered = cmp_value is not None and (immediate_signal or price_trigger)
            if not triggered or not symbol:
                _set_execution_decision(symbol, side, "SKIPPED", "No entry trigger: CMP has not crossed the configured reversal level and no immediate provider breakout/breakdown signal is present.")
                continue
            if sum(1 for trade in daily_trades if str(trade.get("underlying") or "").upper() == symbol) >= max_per_symbol:
                _set_execution_decision(symbol, side, "SKIPPED", f"Maximum {max_per_symbol} trade(s) per symbol for today has been reached.")
                continue
            if instrument == "CASH":
                contract = _resolve_cash_contract(symbol)
                if not isinstance(contract, dict):
                    _set_execution_decision(symbol, side, "SKIPPED", "NSE cash-equity instrument was not found in the active Kite instrument master.")
                    continue
            elif instrument == "FUTURES":
                contract = _resolve_future_contract(symbol, settings, prefix)
                if not isinstance(contract, dict):
                    _set_execution_decision(symbol, side, "SKIPPED", "No matching futures contract was found for the configured expiry in the active Kite instrument master.")
                    continue
            else:
                contract = (snapshot.get("option_contracts") or {}).get(symbol + ":" + side)
                if not isinstance(contract, dict):
                    _set_execution_decision(symbol, side, "SKIPPED", "No matching option contract was resolved for the configured expiry/strike.")
                    continue
            token = int(contract.get("instrument_token") or 0)
            if token <= 0:
                _set_execution_decision(symbol, side, "SKIPPED", f"Resolved {instrument.lower()} contract has no valid Kite instrument token.")
                continue
            # Kite subscriptions are asynchronous. Wait briefly for a tick that
            # arrived after this subscription instead of dropping the signal on
            # the first cache read (which commonly happens before the first tick).
            subscription_started = datetime.now(IST)
            live_market_data.subscribe([token], mode="quote")
            quote = None
            quote_deadline = time.monotonic() + 2.5
            while time.monotonic() < quote_deadline:
                candidate = live_quotes.get(token)
                if candidate:
                    try:
                        candidate_received = datetime.fromisoformat(
                            str(candidate.get("received_at") or "").replace("Z", "+00:00")
                        )
                        if candidate_received.tzinfo is None:
                            candidate_received = candidate_received.replace(tzinfo=IST)
                        candidate_received = candidate_received.astimezone(IST)
                        age_seconds = (datetime.now(IST) - candidate_received).total_seconds()
                        if candidate_received >= subscription_started and 0 <= age_seconds <= 15:
                            quote = candidate
                            break
                    except (TypeError, ValueError):
                        pass
                time.sleep(0.1)
            if not quote:
                reason = "No fresh Kite quote received after subscription (within 2.5 seconds)."
                _set_execution_decision(symbol, side, "SKIPPED", reason)
                logger.info("Swing PAPER entry skipped for %s (%s): %s", symbol, side, reason)
                continue
            try:
                received = datetime.fromisoformat(str(quote.get("received_at") or "").replace("Z", "+00:00"))
                if received.tzinfo is None:
                    received = received.replace(tzinfo=IST)
                if (datetime.now(IST) - received.astimezone(IST)).total_seconds() > 15:
                    _set_execution_decision(symbol, side, "SKIPPED", "Kite quote is older than the 15-second freshness limit.")
                    continue
                option_ltp = float(quote.get("last_price") or 0)
            except (TypeError, ValueError):
                _set_execution_decision(symbol, side, "SKIPPED", "Kite quote timestamp or LTP is invalid.")
                continue
            if option_ltp <= 0:
                _set_execution_decision(symbol, side, "SKIPPED", f"Kite {instrument.lower()} LTP is missing or non-positive.")
                continue

            lot_size = 1 if instrument == "CASH" else max(1, int(contract.get("lot_size") or 1))
            quantity_mode = str(settings.get(prefix + "QuantityMode") or "FIXED").upper()
            if quantity_mode == "CAPITAL":
                allocation = _number(settings.get(prefix + "Capital"))
                if allocation is None or allocation <= 0:
                    _set_execution_decision(symbol, side, "SKIPPED", "Capital-based quantity requires a positive side-specific capital allocation.")
                    continue
                contracts = int(allocation // (option_ltp if instrument == "CASH" else option_ltp * lot_size))
                quantity = contracts if instrument == "CASH" else contracts * lot_size
            else:
                configured_quantity = int(_number(settings.get(prefix + "Quantity")) or 1)
                quantity = configured_quantity if instrument == "CASH" else configured_quantity * lot_size
            if quantity <= 0:
                _set_execution_decision(symbol, side, "SKIPPED", "Calculated quantity is zero for the configured quantity mode.")
                continue
            if len(active) >= max_open:
                _set_execution_decision(symbol, side, "SKIPPED", f"Maximum concurrent open trades ({max_open}) has been reached.")
                return
            oi_managed = instrument in {"CASH", "FUTURES"}
            if oi_managed:
                # Underlying spot/OI levels are managed by the dedicated mode worker.
                # Do not compare them with the traded contract's LTP.
                stop = None
                target = None
            else:
                stop = _risk_price(option_ltp, settings.get("swingStopLoss", 10),
                                   settings.get("swingStopLossUnit", "PERCENTAGE"), is_target=(direction == "SELL"))
                target = _risk_price(option_ltp, settings.get("swingTarget", 15),
                                     settings.get("swingTargetUnit", "PERCENTAGE"), is_target=(direction == "BUY"))
            episode_id = episode_ids.get((symbol, side))
            if not episode_id:
                _set_execution_decision(symbol, side, "SKIPPED", "Trigger episode state is unavailable; refusing duplicate-prone entry.")
                continue
            idempotency = "SWING:" + episode_id
            signal_snapshot = {
                "trigger_episode_id": episode_id,
                "side": side.upper(), "underlying_cmp": cmp_value, "trigger_level": boundary,
                "opposite_level": target_level, "provider_status": row.get("S_OI_Status" if side == "bullish" else "R_OI_Status"),
                "star_rating": row.get("S_OI_BullishStarRating" if side == "bullish" else "R_OI_BearishStarRating"),
                "trigger": (
                    "PROVIDER BREAK DOWN - IMMEDIATE BULLISH ENTRY" if side == "bullish" and immediate_signal
                    else "PROVIDER BREAK OUT - IMMEDIATE BEARISH ENTRY" if side == "bearish" and immediate_signal
                    else "CMP <= SUPPORT" if side == "bullish" else "CMP >= RESISTANCE"
                ),
                "instrument": instrument, "configured_option_strategy": option_strategy,
                "configured_product": product, "configured_order_type": order_type,
                "configured_strike_selection": settings.get(prefix + "StrikeSelection") if instrument == "OPTIONS" else None,
                "configured_expiry": settings.get(prefix + "Expiry") if instrument in {"OPTIONS", "FUTURES"} else None,
                "contract_expiry": contract.get("expiry"), "contract_lot_size": lot_size,
                "triggered_at": datetime.now(IST).isoformat(), "entry_quote_price": option_ltp,
                "quote_received_at": quote.get("received_at"),
            }
            try:
                trade = trade_terminal.create_trade({
                    "idempotency_key": idempotency, "execution_mode": "PAPER", "source": "SWING",
                    "strategy": "Swing " + side.title() + " " + instrument.title(), "underlying": symbol,
                    "instrument_symbol": contract.get("tradingsymbol"), "exchange": contract.get("exchange"),
                    "instrument_token": token, "instrument_type": contract.get("instrument_type"),
                    "direction": direction, "quantity": quantity,
                    "product": product, "order_type": order_type,
                    "entry_price": option_ltp, "target": target, "stop_loss": stop,
                    "risk_management_mode": "OI_SPOT" if oi_managed else "CONTRACT_LTP",
                    "trailing_strategy": strategy, "entry_signal_snapshot": signal_snapshot,
                    "target_stop_loss_settings": {
                        "trailingDistance": settings.get("swingTrailingDistance", 10),
                        "trailingDistanceType": settings.get("swingTrailingUnit", "PERCENTAGE"),
                        "trailingTarget": settings.get("swingTarget", 15),
                        "trailingTargetType": settings.get("swingTargetUnit", "PERCENTAGE"),
                    },
                    "notes": f"Automatic Swing {side} {instrument} {direction} entry. Trigger: {signal_snapshot['trigger']}.",
                })
                active.append(trade)
                daily_trades.append(trade)
                _set_execution_decision(symbol, side, "ACCEPTED", f"PAPER {instrument} trade created: {contract.get('tradingsymbol')} · {direction} {quantity} · {product} · entry ₹{option_ltp:.2f}.", trade.get("trade_id") or trade.get("id"))
                logger.info("Swing PAPER trade created: %s %s x%s", symbol, contract.get("tradingsymbol"), quantity)
            except Exception as exc:
                _set_execution_decision(symbol, side, "SKIPPED", f"PAPER trade creation failed: {exc}")
                logger.exception("Swing PAPER entry failed for %s (%s)", symbol, side)


