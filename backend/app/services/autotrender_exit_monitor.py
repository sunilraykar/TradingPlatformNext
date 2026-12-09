"""Automatic exit monitor for open AutoTrender option trades.

The monitor reads the authenticated AutoTrender intraday feed directly. It does
not depend on frontend persistence or the Historical Data view. Each source row
is evaluated once per trade.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import re
from datetime import datetime, time
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import text

from app.db.session import get_engine
from app.services import autotrender_kite_execution, autotrender_paper_trade_worker, trade_terminal

logger = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")
POLL_SECONDS = 60  # The source feed itself updates approximately every three minutes.
DEFAULT_DOMINANCE_READINGS = 3
DEFAULT_PCR_READINGS = 3
DEFAULT_MAX_READING_AGE_SECONDS = 300
DEFAULT_FAVOURABLE_TOLERANCE = 0.5
MARKET_OPEN = time(9, 30)
MARKET_CLOSE = time(15, 30)
_TERMINAL = {"CLOSED", "CANCELLED", "REJECTED", "EXPIRED"}


def _number(value: Any) -> float | None:
    if isinstance(value, dict):
        value = value.get("value", value.get("type"))
    if value in (None, "") or isinstance(value, bool):
        return None
    try:
        result = float(str(value).replace(",", "").replace("%", "").strip())
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def _entry_direction(trade: dict[str, Any]) -> str | None:
    snapshot = trade.get("entry_signal_snapshot")
    if isinstance(snapshot, dict):
        value = str(snapshot.get("signal_direction") or "").strip().upper()
        if value in {"BUY", "SELL"}:
            return value
    strategy = str(trade.get("strategy") or "")
    match = re.search(r"\b(BUY|SELL)\b", strategy, re.IGNORECASE)
    if match:
        return match.group(1).upper()
    option_type = str(trade.get("instrument_symbol") or "").upper()
    if re.search(r"\d+CE$", option_type):
        return "BUY"
    if re.search(r"\d+PE$", option_type):
        return "SELL"
    return None


def _market_window(now: datetime) -> bool:
    local = now.astimezone(IST)
    return local.weekday() < 5 and MARKET_OPEN <= local.time().replace(tzinfo=None) < MARKET_CLOSE


def _row_value(row: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in row and row[key] not in (None, ""):
            return row[key]
    return None


def _exit_settings() -> dict[str, Any]:
    """Read persisted AutoTrender exit settings with safe defaults."""
    keys = (
        "autoTrenderExitDominanceReadings",
        "autoTrenderExitPcrReadings",
        "autoTrenderExitMaxReadingAgeSeconds",
        "autoTrenderExitFavourableTolerance",
    )
    defaults: dict[str, Any] = {
        "autoTrenderExitDominanceReadings": DEFAULT_DOMINANCE_READINGS,
        "autoTrenderExitPcrReadings": DEFAULT_PCR_READINGS,
        "autoTrenderExitMaxReadingAgeSeconds": DEFAULT_MAX_READING_AGE_SECONDS,
        "autoTrenderExitFavourableTolerance": DEFAULT_FAVOURABLE_TOLERANCE,
    }
    with get_engine().connect() as connection:
        rows = connection.execute(
            text(
                "SELECT setting_key, setting_value FROM app_settings WHERE setting_key IN ("
                + ",".join(f":key{i}" for i in range(len(keys))) + ")"
            ),
            {f"key{i}": "ui." + key for i, key in enumerate(keys)},
        ).mappings().all()
    for row in rows:
        value = row["setting_value"]
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except (TypeError, ValueError):
                pass
        defaults[str(row["setting_key"])[3:]] = value

    def bounded_int(key: str, fallback: int, minimum: int, maximum: int) -> int:
        try:
            value = int(float(defaults[key]))
        except (TypeError, ValueError, OverflowError):
            value = fallback
        return max(minimum, min(maximum, value))

    try:
        tolerance = float(defaults["autoTrenderExitFavourableTolerance"])
    except (TypeError, ValueError, OverflowError):
        tolerance = DEFAULT_FAVOURABLE_TOLERANCE
    if not math.isfinite(tolerance):
        tolerance = DEFAULT_FAVOURABLE_TOLERANCE
    return {
        "dominance_readings": bounded_int("autoTrenderExitDominanceReadings", DEFAULT_DOMINANCE_READINGS, 1, 20),
        "pcr_readings": bounded_int("autoTrenderExitPcrReadings", DEFAULT_PCR_READINGS, 1, 20),
        "max_reading_age_seconds": bounded_int("autoTrenderExitMaxReadingAgeSeconds", DEFAULT_MAX_READING_AGE_SECONDS, 1, 3600),
        "favourable_tolerance": max(0.0, min(20.0, tolerance)),
    }


def _intraday_rows(payload: Any) -> list[dict[str, Any]]:
    """Extract every timestamped source row from supported AutoTrender envelopes."""
    found: dict[str, dict[str, Any]] = {}

    def visit(value: Any) -> None:
        if isinstance(value, list):
            for item in value:
                visit(item)
            return
        if not isinstance(value, dict):
            return
        if any(key in value for key in ("call", "Call", "callStrength", "call_strength")):
            timestamp = autotrender_paper_trade_worker.parse_signal_timestamp(value)
            if timestamp is not None:
                found[timestamp.isoformat()] = value
        for key in ("data", "intraday", "records", "rows", "items", "result", "trend", "summary", "strength"):
            nested = value.get(key)
            if isinstance(nested, (dict, list)):
                visit(nested)

    visit(payload)
    return [row for _, row in sorted(
        found.items(),
        key=lambda item: autotrender_paper_trade_worker.parse_signal_timestamp(item[1]) or datetime.min.replace(tzinfo=IST),
    )]


def _entry_baseline(trade: dict[str, Any]) -> dict[str, float]:
    """Use the entry signal snapshot as the first comparison baseline."""
    snapshot = trade.get("entry_signal_snapshot")
    if not isinstance(snapshot, dict):
        return {}
    baseline: dict[str, float] = {}
    strength = _number(snapshot.get("signed_strength_difference"))
    if strength is None:
        call_pct = _number(snapshot.get("call_strength_percentage"))
        put_pct = _number(snapshot.get("put_strength_percentage"))
        if call_pct is not None and put_pct is not None:
            strength = call_pct - put_pct
    pcr = _number(snapshot.get("pcr"))
    if strength is not None:
        baseline["call_put_strength_diff"] = strength
    if pcr is not None:
        baseline["pcr"] = pcr
    return baseline


def _reading(row: dict[str, Any], now: datetime, max_age_seconds: int = DEFAULT_MAX_READING_AGE_SECONDS) -> dict[str, Any] | None:
    timestamp = autotrender_paper_trade_worker.parse_signal_timestamp(row)
    if timestamp is None:
        return None
    age = (now.astimezone(IST) - timestamp).total_seconds()
    if age < 0 or age > max_age_seconds:
        return None

    call = _number(_row_value(row, "call", "Call", "callStrength", "call_strength"))
    put = _number(_row_value(row, "put", "Put", "putStrength", "put_strength"))
    pcr = _number(_row_value(row, "pcr", "PCR", "Pcr"))
    if call is None or put is None or call + put <= 0:
        call_put_strength_diff = None
    else:
        call_pct = call / (call + put) * 100
        put_pct = put / (call + put) * 100
        call_put_strength_diff = call_pct - put_pct
    return {
        "timestamp": timestamp.isoformat(),
        "call_put_strength_diff": call_put_strength_diff,
        "pcr": pcr,
    }


def _evaluate_trade(
    trade: dict[str, Any],
    row: dict[str, Any],
    now: datetime,
    settings: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], str | None]:
    config = settings or {
        "dominance_readings": DEFAULT_DOMINANCE_READINGS,
        "pcr_readings": DEFAULT_PCR_READINGS,
        "max_reading_age_seconds": DEFAULT_MAX_READING_AGE_SECONDS,
        "favourable_tolerance": DEFAULT_FAVOURABLE_TOLERANCE,
    }
    direction = _entry_direction(trade)
    if direction not in {"BUY", "SELL"}:
        return {}, None
    reading = _reading(row, now, int(config["max_reading_age_seconds"]))
    if reading is None:
        return {}, None

    old = trade.get("autotrend_exit_monitor")
    state = dict(old) if isinstance(old, dict) else {}
    if state.get("last_source_timestamp") == reading["timestamp"]:
        return {}, None

    previous = dict(state.get("last_valid_reading") or {})
    counters = dict(state.get("counters") or {})
    if state.get("dominance_metric") != "call_put_strength_diff":
        previous = _entry_baseline(trade)
        counters = {"call_put_strength_diff": 0, "pcr": 0}
    counters["call_put_strength_diff"] = int(counters.get("call_put_strength_diff") or 0)
    counters["pcr"] = int(counters.get("pcr") or 0)

    previous_strength_diff = _number(previous.get("call_put_strength_diff"))
    current_strength_diff = reading["call_put_strength_diff"]
    dominance_adverse = False
    if current_strength_diff is not None:
        if previous_strength_diff is not None:
            delta = current_strength_diff - previous_strength_diff
            dominance_adverse = delta > 0 if direction == "BUY" else delta < 0
            if dominance_adverse:
                counters["call_put_strength_diff"] += 1
            elif abs(delta) > float(config["favourable_tolerance"]):
                counters["call_put_strength_diff"] = 0
        previous["call_put_strength_diff"] = current_strength_diff

    previous_pcr = _number(previous.get("pcr"))
    current_pcr = reading["pcr"]
    pcr_adverse = False
    if current_pcr is not None:
        if previous_pcr is not None:
            pcr_adverse = current_pcr < previous_pcr if direction == "BUY" else current_pcr > previous_pcr
            if pcr_adverse:
                counters["pcr"] += 1
            elif current_pcr != previous_pcr:
                counters["pcr"] = 0
        previous["pcr"] = current_pcr

    history = list(state.get("reading_history") or [])
    history.append({
        **reading,
        "dominance_adverse": dominance_adverse,
        "pcr_adverse": pcr_adverse,
        "dominance_counter": counters["call_put_strength_diff"],
        "pcr_counter": counters["pcr"],
    })
    history = history[-50:]
    state = {
        "dominance_metric": "call_put_strength_diff",
        "last_source_timestamp": reading["timestamp"],
        "last_valid_reading": previous,
        "last_reading": reading,
        "counters": counters,
        "reading_history": history,
        "settings_snapshot": {
            "dominance_readings": int(config["dominance_readings"]),
            "pcr_readings": int(config["pcr_readings"]),
            "max_reading_age_seconds": int(config["max_reading_age_seconds"]),
            "favourable_tolerance": float(config["favourable_tolerance"]),
        },
        "updated_at": now.astimezone(IST).isoformat(),
    }

    reason = None
    if counters["call_put_strength_diff"] >= int(config["dominance_readings"]):
        reason = f"AUTOTRENDER_DOMINANCE_DETERIORATION_{int(config['dominance_readings'])}_READINGS"
    elif counters["pcr"] >= int(config["pcr_readings"]):
        reason = f"AUTOTRENDER_PCR_DETERIORATION_{int(config['pcr_readings'])}_READINGS"
    return {"autotrend_exit_monitor": state}, reason


def run_cycle(now: datetime | None = None) -> dict[str, Any]:
    current = now or datetime.now(IST)
    if current.tzinfo is None:
        current = current.replace(tzinfo=IST)
    current = current.astimezone(IST)
    if not _market_window(current):
        return {"state": "outside_market_window", "checked": 0, "exits": 0}

    trades = [
        trade for trade in trade_terminal.list_trades(source="AUTOTRENDER")
        if str(trade.get("status") or "OPEN").upper() not in _TERMINAL
        and str(trade.get("execution_mode") or "").upper() in {"PAPER", "LIVE"}
    ]
    if not trades:
        return {"state": "idle", "checked": 0, "exits": 0}

    by_underlying: dict[str, list[dict[str, Any]]] = {}
    for trade in trades:
        underlying = str(trade.get("underlying") or "").strip().upper()
        if underlying in autotrender_paper_trade_worker.INDEX_CATEGORIES:
            by_underlying.setdefault(underlying, []).append(trade)

    exit_settings = _exit_settings()
    checked = exits = 0
    outcomes: dict[str, Any] = {}
    for underlying, index_trades in by_underlying.items():
        try:
            payload = autotrender_paper_trade_worker._fetch_intraday(underlying)
            rows = _intraday_rows(payload)
            if not rows:
                outcomes[underlying] = {"state": "skipped", "reason": "no_timestamped_intraday_rows"}
                continue
            for trade in index_trades:
                latest = trade_terminal.get_trade(str(trade["trade_id"]))
                if not latest or str(latest.get("status") or "OPEN").upper() in _TERMINAL:
                    continue
                working = dict(latest)
                trigger_reason = None
                trade_processed = False
                for row in rows:
                    updates, reason = _evaluate_trade(working, row, current, exit_settings)
                    if not updates:
                        continue
                    checked += 1
                    trade_processed = True
                    working.update(updates)
                    if reason:
                        trigger_reason = reason
                        break
                if not trade_processed or not isinstance(working.get("autotrend_exit_monitor"), dict):
                    continue
                monitor_updates = {"autotrend_exit_monitor": working["autotrend_exit_monitor"]}
                trade_id = str(latest["trade_id"])
                if trigger_reason:
                    risk_updates = {
                        **monitor_updates,
                        "autotrend_exit_trigger": trigger_reason,
                        "autotrend_exit_triggered_at": current.isoformat(),
                    }
                    if str(latest.get("execution_mode") or "").upper() == "LIVE":
                        result = autotrender_kite_execution.submit_exit(latest, trigger_reason, risk_updates)
                        outcomes[trade_id] = {
                            "state": "kite_exit_requested",
                            "reason": trigger_reason,
                            "order_status": result.get("status"),
                        }
                    else:
                        trade_terminal.update_trade(trade_id, {
                            **risk_updates,
                            "status": "CLOSED",
                            "exit_reason": trigger_reason,
                            "exit_method": "PAPER_MARKET_SIMULATION",
                            "auto_exit_at": current.isoformat(),
                        }, event_type="AUTOTRENDER_EXIT_MONITOR")
                        outcomes[trade_id] = {"state": "paper_closed", "reason": trigger_reason}
                    exits += 1
                else:
                    event_type = "BROKER_RISK_STATE" if str(latest.get("execution_mode") or "").upper() == "LIVE" else "AUTOTRENDER_EXIT_MONITOR"
                    trade_terminal.update_trade(trade_id, monitor_updates, event_type=event_type)
        except Exception as exc:
            logger.exception("AutoTrender exit monitor failed for underlying=%s", underlying)
            outcomes[underlying] = {"state": "error", "reason": type(exc).__name__}
    return {
        "state": "running",
        "checked": checked,
        "exits": exits,
        "outcomes": outcomes,
        "exit_settings": exit_settings,
    }


async def run_scheduler() -> None:
    logger.info("AutoTrender exit monitor started; polling every %s seconds; feed rows are evaluated chronologically", POLL_SECONDS)
    while True:
        try:
            await asyncio.to_thread(run_cycle)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("AutoTrender exit monitor cycle failed")
        await asyncio.sleep(POLL_SECONDS)
