"""Backend-owned APIPLATFORM Swing polling, evaluation and in-memory cache."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import threading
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


def _resolve_option_contracts(bullish: list[dict[str, Any]], bearish: list[dict[str, Any]]) -> dict[str, Any]:
    candidates: dict[str, tuple[str, float, str]] = {}
    for side, rows, option_type in (("bullish", bullish, "CE"), ("bearish", bearish, "PE")):
        for row in rows:
            symbol = str(row.get("symbol") or "").strip().upper()
            spot = _number(row.get("Price-S"))
            if symbol and spot is not None and spot > 0:
                candidates[symbol + ":" + option_type] = (symbol, spot, option_type)
    if not candidates:
        return {}
    results: dict[str, Any] = {}
    today = datetime.now(IST).date()
    with get_engine().connect() as connection:
        for key, (underlying, spot, option_type) in candidates.items():
            exchange = "BFO" if underlying in {"SENSEX", "BANKEX"} else "NFO"
            row = connection.execute(text("""
                SELECT instrument_token, exchange, tradingsymbol, name, instrument_type,
                       expiry, strike, lot_size, tick_size
                FROM instruments
                WHERE source = 'KITE' AND is_active = TRUE
                  AND exchange = :exchange AND name = :underlying
                  AND instrument_type = :option_type
                  AND expiry >= :today AND strike IS NOT NULL
                ORDER BY expiry ASC, ABS(strike - :spot) ASC, strike ASC,
                         instrument_version DESC
                LIMIT 1
            """), {
                "exchange": exchange, "underlying": underlying, "option_type": option_type,
                "today": today, "spot": spot,
            }).mappings().first()
            if not row:
                results[key] = None
                continue
            contract = dict(row)
            contract["instrument_token"] = int(contract["instrument_token"])
            contract["strike"] = float(contract["strike"])
            contract["lot_size"] = int(contract["lot_size"] or 1)
            contract["expiry"] = contract["expiry"].strftime("%d-%m-%Y") if hasattr(contract["expiry"], "strftime") else str(contract["expiry"])
            results[key] = contract
    return results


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
        contracts = _resolve_option_contracts(bullish, bearish)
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
