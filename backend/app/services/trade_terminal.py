"""Canonical trade lifecycle, cache, and durable persistence.

Quote/P&L-only updates stay in memory. Lifecycle changes are written immediately.
The database remains authoritative after process restart.
"""
from __future__ import annotations

import asyncio
import json
import logging
import threading
import uuid
from datetime import UTC, date, datetime, time
from decimal import Decimal
from functools import wraps
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.db.session import get_engine
from app.services import live_market_data
from app.services.live_quotes import live_quotes
from app.services.notification_events import enqueue_notification, notifications_enabled
from app.services.trade_terminal_stream import publish

logger = logging.getLogger(__name__)


class _NotificationDisabled(Exception):
    """Internal sentinel used to skip optional Telegram outbox writes."""
_lock = threading.RLock()
_lifecycle_lock = threading.RLock()
_cache: dict[str, dict[str, Any]] = {}
_dirty: set[str] = set()
_persistence_error: str | None = None
_TERMINAL = {"CLOSED", "CANCELLED", "REJECTED", "EXPIRED"}


def _serialized_lifecycle(function):
    @wraps(function)
    def wrapper(*args, **kwargs):
        with _lifecycle_lock:
            return function(*args, **kwargs)
    return wrapper


def _json_default(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    raise TypeError(f"Unsupported JSON value: {type(value).__name__}")


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _dump(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), default=_json_default)


def _format_notification_time(value: Any) -> str:
    if not value:
        return "N/A"
    try:
        parsed = datetime.fromisoformat(str(value))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.astimezone(ZoneInfo("Asia/Kolkata")).strftime("%d %b %Y, %I:%M:%S %p IST")
    except (TypeError, ValueError):
        return str(value)


def _is_active(trade: dict[str, Any]) -> bool:
    return str(trade.get("status", "OPEN")).upper() not in _TERMINAL


def _naive_datetime(value: str) -> datetime:
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    parsed = datetime.fromisoformat(normalized)
    return parsed.astimezone(UTC).replace(tzinfo=None) if parsed.tzinfo is not None else parsed


_LEGACY_TRADE_FIELDS = {"realized_pnl", "unrealized_pnl", "open_quantity", "closed_quantity", "original_quantity"}

_CACHE_ONLY_FIELDS = {
    "last_price", "ltp", "price", "unrealized_pnl", "realized_pnl",
    "open_quantity", "closed_quantity", "original_quantity", "last_market_data_at",
    "quote_state", "quote_received_at", "quote_timestamp", "last_quote_at", "received_at",
    "market_quote", "cached_quote", "quote", "quote_data", "instrument_token",
    "subscription_state", "subscription_mode", "subscribed",
}


def _persistent_trade_payload(trade: dict[str, Any]) -> dict[str, Any]:
    payload = {key: value for key, value in trade.items() if key not in _CACHE_ONLY_FIELDS and key not in _LEGACY_TRADE_FIELDS}
    if str(trade.get("source") or "MANUAL").strip().upper() not in {"AUTOTRENDER", "SWING"}:
        payload.pop("entry_signal_snapshot", None)
    return payload


def _db_row(trade: dict[str, Any]) -> dict[str, Any]:
    persistent_payload = _persistent_trade_payload(trade)
    return {
        "trade_id": trade["trade_id"],
        "idempotency_key": trade.get("idempotency_key"),
        "execution_mode": trade["execution_mode"],
        "source": trade.get("source") or "MANUAL",
        "strategy": trade.get("strategy"),
        "underlying": trade.get("underlying"),
        "instrument_symbol": trade.get("instrument_symbol"),
        "status": trade.get("status", "OPEN"),
        "version": int(trade.get("version", 1)),
        "payload": _dump({**persistent_payload, "persistence_state": "PERSISTED"}),
        "created_at": _naive_datetime(trade["created_at"]),
        "updated_at": _naive_datetime(trade["updated_at"]),
    }


def hydrate_cache() -> dict[str, Any]:
    """Restore persisted trades into cache. Safe to call repeatedly."""
    global _persistence_error
    try:
        with get_engine().connect() as conn:
            rows = conn.execute(text(
                "SELECT payload FROM trade_records ORDER BY updated_at DESC"
            )).mappings().all()
        restored = {}
        for row in rows:
            payload = row["payload"]
            trade = json.loads(payload) if isinstance(payload, str) else payload
            if isinstance(trade, dict) and trade.get("trade_id"):
                restored[str(trade["trade_id"])] = {key: value for key, value in trade.items() if key not in _LEGACY_TRADE_FIELDS}
        with _lock:
            _cache.clear()
            _cache.update(restored)
            _dirty.clear()
            _persistence_error = None
        return {"restored": len(restored), "open": sum(_is_active(t) for t in restored.values())}
    except (SQLAlchemyError, ValueError, TypeError) as exc:
        _persistence_error = str(exc)
        logger.exception("Trade cache hydration failed")
        return {"restored": 0, "open": 0, "persistence_degraded": True, "error": str(exc)}


def status() -> dict[str, Any]:
    with _lock:
        return {
            "cached_trades": len(_cache),
            "open_trades": sum(_is_active(t) for t in _cache.values()),
            "dirty_trades": len(_dirty),
            "persistence_degraded": bool(_persistence_error or _dirty),
            "persistence_error": _persistence_error,
        }


def list_trades(*, mode: str | None = None, status_filter: str | None = None,
                source: str | None = None, underlying: str | None = None) -> list[dict[str, Any]]:
    with _lock:
        rows = [
            {key: value for key, value in trade.items() if key not in _LEGACY_TRADE_FIELDS}
            for trade in _cache.values()
            if not bool(trade.get("hidden_from_terminal"))
        ]
    if mode:
        rows = [t for t in rows if t.get("execution_mode") == mode.upper()]
    if status_filter:
        rows = [t for t in rows if t.get("status", "OPEN").upper() == status_filter.upper()]
    if source:
        rows = [t for t in rows if str(t.get("source", "")).lower() == source.lower()]
    if underlying:
        rows = [t for t in rows if str(t.get("underlying", "")).lower() == underlying.lower()]
    return sorted(rows, key=lambda t: str(t.get("updated_at", "")), reverse=True)


def get_trade(trade_id: str) -> dict[str, Any] | None:
    with _lock:
        trade = _cache.get(trade_id)
        return {key: value for key, value in trade.items() if key not in _LEGACY_TRADE_FIELDS} if trade else None


def _persist(trade: dict[str, Any], event_type: str, event_payload: dict[str, Any]) -> None:
    global _persistence_error
    row = _db_row(trade)
    event_id = str(uuid.uuid4())
    event_version = int(trade["version"])
    try:
        with get_engine().begin() as conn:
            existing_by_id = conn.execute(text("""
                SELECT idempotency_key FROM trade_records
                WHERE trade_id = :trade_id FOR UPDATE
            """), {"trade_id": row["trade_id"]}).first()
            if existing_by_id:
                stored_key = existing_by_id[0]
                if stored_key and row["idempotency_key"] and stored_key != row["idempotency_key"]:
                    raise RuntimeError("Trade ID is already associated with a different idempotency key")
                conn.execute(text("""
                    UPDATE trade_records SET
                        idempotency_key=COALESCE(idempotency_key, :idempotency_key),
                        execution_mode=:execution_mode, source=:source, strategy=:strategy,
                        underlying=:underlying, instrument_symbol=:instrument_symbol,
                        status=:status, version=:version, is_dirty=FALSE,
                        payload=CAST(:payload AS JSON), updated_at=:updated_at,
                        persisted_at=CURRENT_TIMESTAMP(6)
                    WHERE trade_id=:trade_id
                """), row)
            else:
                owner = conn.execute(text("""
                    SELECT trade_id FROM trade_records
                    WHERE idempotency_key = :idempotency_key FOR UPDATE
                """), {"idempotency_key": row["idempotency_key"]}).first() if row["idempotency_key"] else None
                if owner and str(owner[0]) != str(row["trade_id"]):
                    raise RuntimeError(
                        f"Idempotency key is already owned by trade {owner[0]}"
                    )
                conn.execute(text("""
                    INSERT INTO trade_records
                      (trade_id, idempotency_key, execution_mode, source, strategy, underlying, instrument_symbol,
                       status, version, is_dirty, payload, created_at, updated_at, persisted_at)
                    VALUES
                      (:trade_id, :idempotency_key, :execution_mode, :source, :strategy, :underlying, :instrument_symbol,
                       :status, :version, FALSE, CAST(:payload AS JSON), :created_at, :updated_at, CURRENT_TIMESTAMP(6))
                """), row)
            conn.execute(text("""
                INSERT INTO trade_lifecycle_events
                  (event_id, trade_id, event_type, event_version, event_at, payload)
                VALUES (:event_id, :trade_id, :event_type, :event_version, :event_at, CAST(:payload AS JSON))
                ON DUPLICATE KEY UPDATE event_id=event_id
            """), {
                "event_id": event_id, "trade_id": trade["trade_id"],
                "event_type": event_type, "event_version": event_version,
                "event_at": _naive_datetime(trade["updated_at"]),
                "payload": _dump(event_payload),
            })

            # Queue PAPER lifecycle messages in the same transaction as the
            # trade snapshot. A savepoint isolates notification-table failures
            # so Telegram infrastructure can never roll back a trade update.
            paper_mode = str(trade.get("execution_mode") or "").upper() == "PAPER"
            notification_kind = (
                "PAPER_TRADE_ENTERED" if paper_mode and event_type == "TRADE_CREATED"
                else "PAPER_TRADE_CLOSED" if paper_mode and event_payload.get("notification_final_exit")
                else None
            )
            if notification_kind:
                try:
                    with conn.begin_nested():
                        if not notifications_enabled(conn):
                            raise _NotificationDisabled()
                        event_setting = "ui.telegramPaperTradeEntryEnabled" if notification_kind == "PAPER_TRADE_ENTERED" else "ui.telegramPaperTradeExitEnabled"
                        event_setting_row = conn.execute(text(
                            "SELECT setting_value FROM app_settings WHERE setting_key = :key"
                        ), {"key": event_setting}).first()
                        if event_setting_row:
                            setting_value = event_setting_row[0]
                            if isinstance(setting_value, str):
                                try:
                                    setting_value = json.loads(setting_value)
                                except (TypeError, ValueError):
                                    setting_value = setting_value.strip().lower() in {"1", "true", "yes", "on"}
                            if not bool(setting_value):
                                raise _NotificationDisabled()
                        if notification_kind == "PAPER_TRADE_ENTERED":
                            fields = (
                                "trade_id", "underlying", "instrument_symbol", "strategy",
                                "direction", "quantity", "entry_price", "target", "stop_loss",
                                "source", "created_at",
                            )
                            label = "PAPER TRADE ENTRY"
                            dedupe = "paper-entry:" + str(trade["trade_id"])
                        else:
                            fields = (
                                "trade_id", "underlying", "instrument_symbol", "strategy",
                                "direction", "quantity", "entry_price", "exit_price",
                                "average_exit_price", "exit_reason", "exit_method",
                                "gross_realized_pnl", "net_realized_pnl", "realized_pnl",
                                "closed_at", "source",
                            )
                            label = "PAPER TRADE EXIT"
                            dedupe = "paper-exit:" + str(trade["trade_id"])
                        details = {
                            key: trade.get(key) for key in fields
                            if trade.get(key) is not None
                        }
                        symbol = trade.get("instrument_symbol") or trade.get("underlying") or "Unknown"
                        side = str(trade.get("direction") or "").upper()
                        quantity = trade.get("quantity")
                        is_entry = notification_kind == "PAPER_TRADE_ENTERED"
                        price = trade.get("entry_price") if is_entry else trade.get("average_exit_price", trade.get("exit_price"))
                        telegram_text = f"{'🟢' if is_entry else '🔴'} {label}\n"
                        telegram_text += f"Symbol: {symbol}\n"
                        if side:
                            telegram_text += f"Direction: {side}\n"
                        if quantity is not None:
                            telegram_text += f"Quantity: {quantity}\n"
                        if price is not None:
                            telegram_text += f"{'Entry' if is_entry else 'Exit'} Price: ₹{float(price):,.2f}\n"
                        if is_entry:
                            if trade.get("target") is not None:
                                telegram_text += f"Target: ₹{float(trade['target']):,.2f}\n"
                            if trade.get("stop_loss") is not None:
                                telegram_text += f"Stop Loss: ₹{float(trade['stop_loss']):,.2f}\n"
                        else:
                            pnl = trade.get("net_realized_pnl", trade.get("gross_realized_pnl"))
                            if pnl is not None:
                                pnl_label = "Net Realized P&L" if trade.get("net_realized_pnl") is not None else "Gross Realized P&L"
                                telegram_text += f"{pnl_label}: ₹{float(pnl):+,.2f}\n"
                            else:
                                telegram_text += "P&L: N/A (entry or exit price unavailable)\n"
                            if trade.get("exit_reason") or trade.get("exit_method"):
                                telegram_text += f"Exit Reason: {trade.get('exit_reason') or trade.get('exit_method')}\n"
                        telegram_text += f"Time: {_format_notification_time(trade.get('created_at') if is_entry else trade.get('closed_at'))}"
                        enqueue_notification(
                            event_type=notification_kind,
                            category="PAPER_TRADE",
                            source=str(trade.get("source") or "TRADE_TERMINAL"),
                            entity_type="TRADE",
                            entity_id=str(trade["trade_id"]),
                            payload={**details, "telegram_text": telegram_text},
                            deduplication_key=dedupe,
                            occurred_at=trade.get("closed_at") or trade.get("created_at") or trade.get("updated_at"),
                            connection=conn,
                        )
                except _NotificationDisabled:
                    pass
                except Exception:
                    logger.exception(
                        "Could not enqueue Telegram notification for PAPER trade %s",
                        trade.get("trade_id"),
                    )
        with _lock:
            _dirty.discard(trade["trade_id"])
            _persistence_error = None
    except (SQLAlchemyError, RuntimeError) as exc:
        with _lock:
            _dirty.add(trade["trade_id"])
            _persistence_error = str(exc)
        logger.exception("Trade %s lifecycle persistence failed", trade["trade_id"])
        raise RuntimeError("Trade updated in cache but database persistence failed; retry is required") from exc


@_serialized_lifecycle
def create_trade(payload: dict[str, Any]) -> dict[str, Any]:
    mode = str(payload.get("execution_mode", "PAPER")).upper()
    if mode not in {"PAPER", "LIVE"}:
        raise ValueError("execution_mode must be PAPER or LIVE")
    if mode == "LIVE":
        if not payload.get("broker_order_id") or str(payload.get("broker_status") or "").upper() not in {"COMPLETE", "CANCELLED"}:
            raise ValueError("LIVE trades can only be created from a confirmed Kite entry fill")
        if int(payload.get("entry_filled_quantity") or 0) != int(payload.get("quantity") or 0):
            raise ValueError("LIVE trade quantity must match the confirmed Kite fill quantity")
    symbol = str(payload.get("instrument_symbol") or "").strip()
    if not symbol:
        raise ValueError("instrument_symbol is required")
    quantity = int(payload.get("quantity") or 0)
    if quantity <= 0:
        raise ValueError("quantity must be greater than zero")
    idempotency_key = str(payload.get("idempotency_key") or uuid.uuid4())

    # Snapshot the complete target/stop-loss configuration at entry. Later Settings
    # edits affect new trades only; an open trade keeps its risk-management rules.
    try:
        setting_keys = (
            "targetStopLossStrategy", "defaultTargetPercent", "defaultTargetType",
            "initialStopLossDistance", "initialStopLossType",
            "trailingDistance", "trailingDistanceType", "trailingTarget", "trailingTargetType",
        )
        with get_engine().connect() as conn:
            rows = conn.execute(
                text("SELECT setting_key, setting_value FROM app_settings WHERE setting_key IN "
                     "(:k0, :k1, :k2, :k3, :k4, :k5, :k6, :k7, :k8)"),
                {f"k{i}": "ui." + key for i, key in enumerate(setting_keys)},
            ).mappings().all()
        config: dict[str, Any] = {
            "targetStopLossStrategy": "M-FT-TSL",
            "defaultTargetPercent": 15,
            "defaultTargetType": "PERCENTAGE",
            "initialStopLossDistance": 10,
            "initialStopLossType": "PERCENTAGE",
            "trailingDistance": 10,
            "trailingDistanceType": "POINTS",
            "trailingTarget": 10,
            "trailingTargetType": "POINTS",
        }
        for row in rows:
            value = row["setting_value"]
            if isinstance(value, str):
                try:
                    value = json.loads(value)
                except (TypeError, ValueError):
                    pass
            config[str(row["setting_key"])[3:]] = value
        strategy = str(payload.get("trailing_strategy") or config["targetStopLossStrategy"])
        if strategy not in {"L-FT-FSL", "M-FT-TSL", "M-TTTS", "H-PT-TSL"}:
            raise ValueError("Unsupported Target & Stop Loss Strategy in Settings")
        supplied_risk = payload.get("target_stop_loss_settings") if isinstance(payload.get("target_stop_loss_settings"), dict) else {}
        for risk_key in ("trailingDistance", "trailingDistanceType", "trailingTarget", "trailingTargetType"):
            if risk_key in supplied_risk:
                config[risk_key] = supplied_risk[risk_key]
        payload = {
            **payload,
            "trailing_strategy": strategy,
            "target_stop_loss_settings": {
                **config,
                "targetStopLossStrategy": strategy,
            },
            "trailing_active": False,
            "target_trail_count": int(payload.get("target_trail_count") or 0),
            "stop_loss_trail_count": int(payload.get("stop_loss_trail_count") or 0),
            "favorable_price": payload.get("entry_price"),
        }
        try:
            entry_value = float(payload.get("entry_price") or 0)
            if str(payload.get("risk_management_mode") or "").upper() == "OI_SPOT":
                # OI target/SL are underlying spot levels and are initialized by
                # the mode-specific monitor. Keep generic contract risk fields empty.
                payload["target"] = None
                payload["stop_loss"] = None
            elif entry_value > 0:
                target_value = float(payload.get("target") or 0)
                target_amount = float(config.get("defaultTargetPercent", 10))
                target_unit = str(config.get("defaultTargetType") or "PERCENTAGE").upper()
                if target_value <= 0:
                    target_value = entry_value + (entry_value * target_amount / 100 if target_unit in {"PERCENTAGE", "PERCENT", "%"} else target_amount)
                    payload["target"] = round(target_value, 4)
                stop_value = float(payload.get("stop_loss") or 0)
                initial_distance = _distance_value(
                    config.get("initialStopLossDistance", 10),
                    config.get("initialStopLossType", "PERCENTAGE"),
                    entry_value,
                )
                # M-TTTS intentionally delays its automatic protective stop until
                # the first target. Other strategies receive an initial SL at entry.
                if strategy != "M-TTTS" and stop_value <= 0 and initial_distance > 0:
                    direction = str(payload.get("direction") or "BUY").upper()
                    initial_stop = entry_value - initial_distance if direction == "BUY" else entry_value + initial_distance
                    payload["stop_loss"] = round(max(0.0, initial_stop), 4)
                # M-TTTS delays its automatically generated trailing stop until
                # the first target, but an explicitly supplied stop-loss is an
                # active hard stop from entry and must never be discarded.
                elif strategy == "M-TTTS" and stop_value <= 0:
                    payload["stop_loss"] = None
        except (TypeError, ValueError, OverflowError):
            raise ValueError("Entry price and target/stop settings must be valid numbers")
    except SQLAlchemyError:
        logger.exception("Unable to read target/stop-loss settings; refusing to create trade without a strategy snapshot")
        raise RuntimeError("Unable to read Target & Stop Loss Strategy from Settings; trade was not created")
    requested_source = str(payload.get("source") or "MANUAL").strip().upper()
    with _lock:
        for existing in _cache.values():
            if (
                existing.get("idempotency_key") == idempotency_key
                and (_is_active(existing) or (requested_source == "SWING" and idempotency_key.startswith("SWING:")))
            ):
                return dict(existing)
    now = _now()
    source = str(payload.get("source") or "MANUAL").strip().upper()
    # Preserve provider-specific entry context for both automated strategies.
    if source not in {"AUTOTRENDER", "SWING"}:
        payload = {key: value for key, value in payload.items() if key != "entry_signal_snapshot"}

    trade = {
        **payload,
        "trade_id": str(uuid.uuid4()),
        "idempotency_key": idempotency_key,
        "execution_mode": mode,
        "source": source,
        "strategy": payload.get("strategy"),
        "instrument_symbol": symbol,
        "quantity": quantity,
        "status": "OPEN",
        "created_at": now,
        "updated_at": now,
        "version": 1,
        "persistence_state": "PENDING",
    }
    with _lock:
        _cache[trade["trade_id"]] = trade
        _dirty.add(trade["trade_id"])
    try:
        _persist(trade, "TRADE_CREATED", {"execution_mode": mode, "source": trade["source"], "quantity": quantity})
    except RuntimeError:
        trade["persistence_state"] = "DEGRADED"
        raise
    trade["persistence_state"] = "PERSISTED"
    with _lock:
        _cache[trade["trade_id"]] = trade
    # Resolve and subscribe immediately after acceptance. The quote path remains cache-only.
    try:
        exchange = str(trade.get("exchange") or "NFO").strip().upper()
        # AutoTrender already resolves the exact contract from the Kite instrument
        # master. Prefer that token so entry subscription does not depend on a
        # second symbol lookup; retain lookup fallback for manual entries.
        token = int(trade.get("instrument_token") or 0)
        if token <= 0:
            with get_engine().connect() as conn:
                row = conn.execute(text(
                    "SELECT instrument_token FROM instruments WHERE source = 'KITE' AND exchange = :exchange "
                    "AND tradingsymbol = :symbol AND is_active = TRUE ORDER BY instrument_version DESC LIMIT 1"
                ), {"exchange": exchange, "symbol": symbol}).first()
            token = int(row[0]) if row else 0
        if token > 0:
            # Preserve the last known price while registering the resolved token.
            # A process-local cached tick can hydrate this trade immediately.
            with _lock:
                current = _cache.get(trade["trade_id"])
                if current:
                    current["instrument_token"] = token
                    current["quote_state"] = "WAITING_FOR_FIRST_QUOTE"
            trade["instrument_token"] = token
            trade["quote_state"] = "WAITING_FOR_FIRST_QUOTE"
            cached_quote = live_quotes.get(token)
            if cached_quote and cached_quote.get("last_price") is not None:
                apply_quote_to_open_trades(cached_quote)
            live_market_data.subscribe([token], mode="quote")
            # Re-check after subscription to close the race with a newly arriving tick.
            cached_quote = live_quotes.get(token)
            if cached_quote and cached_quote.get("last_price") is not None:
                apply_quote_to_open_trades(cached_quote)
        else:
            trade["quote_state"] = "INSTRUMENT_NOT_RESOLVED"
            with _lock:
                if trade["trade_id"] in _cache:
                    _cache[trade["trade_id"]]["quote_state"] = "INSTRUMENT_NOT_RESOLVED"
    except Exception:
        logger.exception("Trade %s saved but immediate market-data subscription failed", trade["trade_id"])
        trade["quote_state"] = "SUBSCRIPTION_PENDING"
        with _lock:
            if trade["trade_id"] in _cache:
                _cache[trade["trade_id"]]["quote_state"] = "SUBSCRIPTION_PENDING"
    publish({"type": "trade_upsert", "trade": dict(_cache.get(trade["trade_id"], trade))})
    return dict(_cache.get(trade["trade_id"], trade))


def subscribe_open_trades() -> dict[str, int]:
    """Resolve and subscribe every active trade after startup/session restoration."""
    subscribed = 0
    unresolved = 0
    with _lock:
        trades = [dict(t) for t in _cache.values() if _is_active(t)]
    for trade in trades:
        try:
            token = int(trade.get("instrument_token") or 0)
            if token <= 0:
                with get_engine().connect() as conn:
                    row = conn.execute(text(
                        "SELECT instrument_token FROM instruments WHERE source = 'KITE' AND exchange = :exchange "
                        "AND tradingsymbol = :symbol AND is_active = TRUE ORDER BY instrument_version DESC LIMIT 1"
                    ), {"exchange": str(trade.get("exchange") or "NFO").upper(),
                        "symbol": trade.get("instrument_symbol")}).first()
                token = int(row[0]) if row else 0
            if token <= 0:
                unresolved += 1
                continue
            # Register the token before subscribing, but do not erase a valid quote
            # already attached to this restored trade. Cached ticks are authoritative
            # for the current process and should be shown immediately on reconnect.
            with _lock:
                current = _cache.get(trade["trade_id"])
                if current:
                    current["instrument_token"] = token
                    current["quote_state"] = "WAITING_FOR_FIRST_QUOTE"
            cached_quote = live_quotes.get(token)
            if cached_quote and cached_quote.get("last_price") is not None:
                apply_quote_to_open_trades(cached_quote)
            live_market_data.subscribe([token], mode="quote")
            # A tick can arrive between the cache check and subscription setup.
            # Re-read after subscribing to close that race without database writes.
            cached_quote = live_quotes.get(token)
            if cached_quote and cached_quote.get("last_price") is not None:
                apply_quote_to_open_trades(cached_quote)
            subscribed += 1
        except Exception:
            logger.exception("Could not restore subscription for trade %s", trade.get("trade_id"))
            unresolved += 1
    return {"subscribed": subscribed, "unresolved": unresolved}


def refresh_open_trade_quotes_from_cache() -> int:
    """Reconcile active trade rows with every quote already present in the Kite cache.

    This is intentionally safe to call before REST snapshots and WebSocket snapshots:
    a cached tick can arrive before a trade's subscription is restored, or before the
    client snapshot is sent.
    """
    refreshed = 0
    for quote in live_quotes.snapshot().values():
        refreshed += apply_quote_to_open_trades(quote)
    return refreshed


def _distance_value(value: Any, unit: Any, reference: float) -> float:
    try:
        amount = float(value)
    except (TypeError, ValueError):
        amount = 0.0
    if str(unit or "POINTS").upper() in {"PERCENTAGE", "PERCENT", "%"}:
        return max(0.0, reference * amount / 100.0)
    return max(0.0, amount)


def _manage_paper_trade_risk(trade: dict[str, Any], price: float, timestamp: str) -> None:
    """Apply the trade's entry-time target/stop strategy to a fresh PAPER quote."""
    execution_mode = str(trade.get("execution_mode") or "PAPER").upper()
    if execution_mode not in {"PAPER", "LIVE"}:
        return
    # CASH/FUTURES Swing trades are managed against underlying spot by their
    # dedicated OI workers. Never apply contract-LTP target/SL logic to them.
    if str(trade.get("risk_management_mode") or "").upper() == "OI_SPOT":
        return
    try:
        entry = float(trade.get("average_entry_price") or trade.get("entry_price") or 0)
        quantity = int(trade.get("open_quantity", trade.get("quantity", 0)) or 0)
        direction = str(trade.get("direction") or "BUY").upper()
        if entry <= 0 or quantity <= 0 or direction not in {"BUY", "SELL"}:
            return
        config = trade.get("target_stop_loss_settings") or {}
        configured_strategy = trade.get("trailing_strategy") or config.get("targetStopLossStrategy")
        if not configured_strategy:
            return
        strategy = str(configured_strategy)
        if strategy not in {"L-FT-FSL", "M-FT-TSL", "M-TTTS", "H-PT-TSL"}:
            logger.error("Trade %s has unsupported target/stop strategy %s; risk manager skipped", trade.get("trade_id"), strategy)
            return
        target = float(trade.get("target") or trade.get("target_price") or 0)
        stop = float(trade.get("stop_loss") or 0)
        favorable = float(trade.get("favorable_price") or entry)
        trailing_active = bool(trade.get("trailing_active"))
        is_buy = direction == "BUY"
        favorable_now = price > favorable if is_buy else price < favorable
        if favorable_now:
            favorable = price

        distance = _distance_value(config.get("trailingDistance", 5), config.get("trailingDistanceType", "POINTS"), favorable)
        target_step = _distance_value(config.get("trailingTarget", 10), config.get("trailingTargetType", "POINTS"), target or entry)
        updates: dict[str, Any] = {}
        stop_breached = False
        target_breached = bool(target > 0 and (price >= target if is_buy else price <= target))

        if strategy == "L-FT-FSL":
            stop_breached = bool(stop > 0 and (price <= stop if is_buy else price >= stop))
            if target_breached:
                updates.update({"status": "CLOSED", "exit_price": price, "average_exit_price": price,
                                "exit_method": "TARGET", "exit_reason": "Target reached", "auto_exit": True, "auto_exit_at": timestamp,
                                "auto_exit_reason": "TARGET_BREACHED"})
            elif stop_breached:
                updates.update({"status": "CLOSED", "exit_price": price, "average_exit_price": price,
                                "exit_method": "STOP_LOSS", "exit_reason": "Stop loss breached", "auto_exit": True, "auto_exit_at": timestamp,
                                "auto_exit_reason": "STOP_LOSS_BREACHED"})
        elif strategy == "M-FT-TSL":
            if distance > 0:
                candidate = favorable - distance if is_buy else favorable + distance
                if stop <= 0 or (candidate > stop if is_buy else candidate < stop):
                    rounded_stop = round(candidate, 4)
                    if rounded_stop != round(stop, 4):
                        updates["stop_loss_trail_count"] = int(trade.get("stop_loss_trail_count") or 0) + 1
                    stop = candidate
                    updates["stop_loss"] = rounded_stop
            stop_breached = bool(stop > 0 and (price <= stop if is_buy else price >= stop))
            if target_breached:
                updates.update({"status": "CLOSED", "exit_price": price, "average_exit_price": price,
                                "exit_method": "TARGET", "exit_reason": "Target reached", "auto_exit": True, "auto_exit_at": timestamp,
                                "auto_exit_reason": "TARGET_BREACHED"})
            elif stop_breached:
                updates.update({"status": "CLOSED", "exit_price": price, "average_exit_price": price,
                                "exit_method": "TRAILING_STOP", "exit_reason": "Trailing stop breached", "auto_exit": True, "auto_exit_at": timestamp,
                                "auto_exit_reason": "TRAILING_STOP_BREACHED"})
        elif strategy == "M-TTTS":
            # Synchronized Target-Triggered Trailing Stop:
            # every target advancement produces exactly one corresponding SL trail.
            # The first target activates trailing; it does not close the trade.
            if target_breached:
                trailing_active = True

            if trailing_active and target_step > 0 and target > 0:
                target_advances = 0
                # Process every target level crossed by this quote so price gaps do
                # not lose milestones or desynchronize the two trail counters.
                while (price >= target if is_buy else price <= target):
                    target = target + target_step if is_buy else target - target_step
                    target_advances += 1

                if target_advances:
                    updates["target"] = round(target, 4)
                    updates["target_trail_count"] = int(trade.get("target_trail_count") or 0) + target_advances

                    # Trail the stop behind the previous target milestone. If that
                    # calculation crosses entry, reduce the trailing distance by
                    # five price points for this milestone, then enforce entry as
                    # the hard floor (BUY) / ceiling (SELL).
                    previous_target = target - target_step if is_buy else target + target_step
                    candidate = previous_target - distance if is_buy else previous_target + distance
                    if (candidate < entry if is_buy else candidate > entry):
                        adjusted_distance = max(0.0, distance - 5.0)
                        candidate = (
                            previous_target - adjusted_distance
                            if is_buy else previous_target + adjusted_distance
                        )
                    candidate = max(entry, candidate) if is_buy else min(entry, candidate)
                    rounded_stop = round(candidate, 4)
                    improves_stop = stop <= 0 or (rounded_stop > round(stop, 4) if is_buy else rounded_stop < round(stop, 4))
                    if improves_stop:
                        stop = candidate
                        updates["stop_loss"] = rounded_stop

                    # In M-TTTS, the counters describe paired target/SL milestones.
                    updates["stop_loss_trail_count"] = int(trade.get("stop_loss_trail_count") or 0) + target_advances

            updates["trailing_active"] = trailing_active
            # A manually populated SL is a hard stop even before the first
            # target activates M-TTTS trailing. Once trailing activates, the
            # same field represents the strategy-managed trailing stop.
            stop_breached = bool(stop > 0 and (price <= stop if is_buy else price >= stop))
            if stop_breached:
                is_trailing_exit = trailing_active
                updates.update({"status": "CLOSED", "exit_price": price, "average_exit_price": price,
                                "exit_method": "TRAILING_STOP" if is_trailing_exit else "STOP_LOSS",
                                "exit_reason": "Target-triggered trailing stop breached" if is_trailing_exit else "Manually configured stop loss breached",
                                "auto_exit": True, "auto_exit_at": timestamp,
                                "auto_exit_reason": "TARGET_TRIGGERED_TRAILING_STOP_BREACHED" if is_trailing_exit else "MANUAL_STOP_LOSS_BREACHED"})
        elif strategy == "H-PT-TSL":
            if distance > 0:
                candidate = favorable - distance if is_buy else favorable + distance
                if stop <= 0 or (candidate > stop if is_buy else candidate < stop):
                    rounded_stop = round(candidate, 4)
                    if rounded_stop != round(stop, 4):
                        updates["stop_loss_trail_count"] = int(trade.get("stop_loss_trail_count") or 0) + 1
                    stop = candidate
                    updates["stop_loss"] = rounded_stop
            if target_breached and target_step > 0:
                target = target + target_step if is_buy else target - target_step
                updates["target"] = round(target, 4)
                updates["target_trail_count"] = int(trade.get("target_trail_count") or 0) + 1
                updates["trailing_active"] = True
            stop_breached = bool(stop > 0 and (price <= stop if is_buy else price >= stop))
            if stop_breached:
                updates.update({"status": "CLOSED", "exit_price": price, "average_exit_price": price,
                                "exit_method": "TRAILING_STOP", "exit_reason": "Progressive trailing stop breached", "auto_exit": True, "auto_exit_at": timestamp,
                                "auto_exit_reason": "PROGRESSIVE_TRAILING_STOP_BREACHED"})

        if favorable != float(trade.get("favorable_price") or entry):
            updates["favorable_price"] = favorable
        if updates:
            if execution_mode == "LIVE":
                if str(updates.get("status") or "").upper() == "CLOSED":
                    # A live risk trigger is only an instruction to submit a broker
                    # exit. The canonical trade remains OPEN until Kite confirms fills.
                    from app.services.autotrender_kite_execution import submit_exit
                    submit_exit(trade, str(updates.get("auto_exit_reason") or updates.get("exit_reason") or "RISK_EXIT"), updates)
                else:
                    update_trade(str(trade["trade_id"]), updates, event_type="BROKER_RISK_STATE")
            else:
                update_trade(str(trade["trade_id"]), updates, event_type="TARGET_STOP_STRATEGY")
    except (TypeError, ValueError, OverflowError):
        logger.exception("Could not evaluate target/stop strategy for trade %s", trade.get("trade_id"))


def apply_quote_to_open_trades(quote: dict[str, Any]) -> int:
    """Update matching open trades in memory and push changed rows; never touches MySQL."""
    token = quote.get("instrument_token")
    price = quote.get("last_price")
    if token is None or price is None:
        return 0
    try:
        price = float(price)
        token = int(token)
    except (TypeError, ValueError):
        return 0
    if price < 0:
        return 0
    timestamp = quote.get("received_at") or _now()
    changed = []
    with _lock:
        for trade_id, current in _cache.items():
            if int(current.get("instrument_token") or 0) != token or not _is_active(current):
                continue
            updated = {key: value for key, value in current.items() if key not in _LEGACY_TRADE_FIELDS}
            updated["last_price"] = price
            updated["last_market_data_at"] = timestamp
            updated["quote_state"] = "LIVE"
            _cache[trade_id] = updated
            changed.append(updated)
    for trade in changed:
        publish({"type": "trade_quote", "trade_id": trade["trade_id"], "trade": trade})
        # Both modes use the same entry-time risk strategy. PAPER closes are
        # simulated; AutoTrender LIVE closes are routed to Kite and await fills.
        if (
            str(trade.get("execution_mode") or "PAPER").upper() == "LIVE"
            and str(trade.get("source") or "").upper().replace("_", "") != "AUTOTRENDER"
        ):
            continue
        try:
            current = get_trade(str(trade["trade_id"]))
            if current and _is_active(current):
                _manage_paper_trade_risk(current, price, timestamp)
        except (KeyError, RuntimeError, ValueError):
            logger.exception("Target/stop strategy evaluation failed for trade %s", trade.get("trade_id"))
    return len(changed)


@_serialized_lifecycle
def update_trade(
    trade_id: str,
    changes: dict[str, Any],
    *,
    event_type: str = "TRADE_UPDATED",
    expected_quote: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not changes:
        raise ValueError("At least one trade field is required")
    if "trade_id" in changes or "created_at" in changes or "version" in changes:
        raise ValueError("Trade identity, creation timestamp, and version cannot be changed")
    if "execution_mode" in changes and str(changes["execution_mode"]).upper() == "LIVE":
        raise ValueError("Execution mode cannot be changed to LIVE through a manual update")
    with _lock:
        current = _cache.get(trade_id)
        if not current:
            raise KeyError(trade_id)
        if expected_quote is not None:
            # Validate the quote and lifecycle state under the same lock used to
            # apply the close, preventing a websocket update racing the final check.
            for field, expected in expected_quote.items():
                if current.get(field) != expected:
                    raise ValueError("Trade quote or lifecycle state changed before update")
        if (
            str(current.get("execution_mode") or "").upper() == "PAPER"
            and str(changes.get("status") or "").upper() == "CLOSED"
            and str(changes.get("exit_method") or "").upper() == "PAPER_MARKET_SIMULATION"
        ):
            # PAPER market close always records the most recently cached LTP.
            # Quote age is deliberately not checked: paper trades are simulations.
            quote_price = current.get("last_price")
            try:
                quote_price = float(quote_price)
            except (TypeError, ValueError):
                quote_price = 0.0
            if not Decimal(str(quote_price)).is_finite() or quote_price <= 0:
                raise ValueError("Paper market close requires a valid last traded price")
            changes = dict(changes)
            changes["exit_price"] = quote_price
            changes["average_exit_price"] = quote_price
        if current.get("execution_mode") == "LIVE" and not event_type.startswith("BROKER_"):
            raise ValueError("Live trade lifecycle is controlled by broker reconciliation; manual updates are blocked.")
        updated = dict(current)
        # Quantity is the single source of truth for display and all P&L calculations.
        # Do not persist duplicate quantity or realized/unrealized P&L fields.
        changes = {
            key: value for key, value in changes.items()
            if key not in _LEGACY_TRADE_FIELDS
        }
        updated = {
            key: value for key, value in current.items()
            if key not in _LEGACY_TRADE_FIELDS
        }
        updated.update(changes)
        # Paper-trade exits are simulated at the recorded exit price. Persist gross
        # realized P&L so the durable outbox can include it in the close message.
        if (
            str(current.get("execution_mode") or "").upper() == "PAPER"
            and str(updated.get("status") or "").upper() in {"CLOSED", "CANCELLED", "REJECTED", "EXPIRED"}
            and str(current.get("status") or "OPEN").upper() not in {"CLOSED", "CANCELLED", "REJECTED", "EXPIRED"}
            and updated.get("gross_realized_pnl") is None
        ):
            entry = updated.get("average_entry_price", updated.get("entry_price"))
            exit_value = updated.get("average_exit_price", updated.get("exit_price"))
            quantity = updated.get("quantity")
            if entry is not None and exit_value is not None and quantity is not None:
                try:
                    entry_value = Decimal(str(entry))
                    exit_price_value = Decimal(str(exit_value))
                    trade_quantity = Decimal(str(quantity))
                    if entry_value.is_finite() and exit_price_value.is_finite() and trade_quantity.is_finite() and trade_quantity > 0:
                        difference = exit_price_value - entry_value
                        if str(updated.get("direction") or "BUY").upper() == "SELL":
                            difference = -difference
                        updated["gross_realized_pnl"] = float(difference * trade_quantity)
                except (ArithmeticError, TypeError, ValueError):
                    logger.exception("Could not calculate gross realized P&L for paper trade %s", trade_id)
        # Freeze the end timestamp on the first transition to a terminal state.
        # Open-trade duration remains derived from created_at and the current time.
        terminal_statuses = {"CLOSED", "CANCELLED", "REJECTED", "EXPIRED"}
        was_terminal = str(current.get("status") or "OPEN").upper() in terminal_statuses
        is_terminal = str(updated.get("status") or "OPEN").upper() in terminal_statuses
        if is_terminal and not was_terminal and not updated.get("closed_at"):
            updated["closed_at"] = updated.get("auto_exit_at") or _now()
        # Paper trades are simulations: allow manual closure even when legacy
        # records lack entry metadata. Missing entry data may limit P&L reporting,
        # but must not prevent the user from closing the trade.
        updated["version"] = int(current.get("version", 1)) + 1
        updated["updated_at"] = _now()
        updated["persistence_state"] = "PENDING"
        _cache[trade_id] = updated
        _dirty.add(trade_id)
    lifecycle_payload = {"changed_fields": sorted(changes), "changes": changes}
    if (
        str(current.get("execution_mode") or "").upper() == "PAPER"
        and not was_terminal and is_terminal
    ):
        lifecycle_payload["notification_final_exit"] = True
    try:
        _persist(updated, event_type, lifecycle_payload)
    except RuntimeError:
        updated["persistence_state"] = "DEGRADED"
        with _lock:
            _cache[trade_id] = updated
        raise
    updated["persistence_state"] = "PERSISTED"
    with _lock:
        _cache[trade_id] = updated
        token = int(updated.get("instrument_token") or 0)
        still_used = token > 0 and any(
            other_id != trade_id and int(other.get("instrument_token") or 0) == token and _is_active(other)
            for other_id, other in _cache.items()
        )
    if token > 0 and not _is_active(updated) and not still_used:
        try:
            live_market_data.unsubscribe([token])
        except Exception:
            logger.exception("Could not release quote subscription for closed trade %s", trade_id)
    publish({"type": "trade_upsert", "trade": dict(updated), "terminal": status()})
    return dict(updated)


def update_market_state(trade_id: str, *, last_price: float | None = None,
                        last_market_data_at: str | None = None) -> dict[str, Any]:
    """Ephemeral quote/P&L update; intentionally does not touch the database."""
    with _lock:
        current = _cache.get(trade_id)
        if not current:
            raise KeyError(trade_id)
        updated = {key: value for key, value in current.items() if key not in _LEGACY_TRADE_FIELDS}
        if last_price is not None:
            updated["last_price"] = last_price
        updated["last_market_data_at"] = last_market_data_at or _now()
        updated["updated_at"] = _now()
        _cache[trade_id] = updated
        return dict(updated)


@_serialized_lifecycle
def retry_dirty() -> dict[str, Any]:
    with _lock:
        trades = [dict(_cache[trade_id]) for trade_id in list(_dirty) if trade_id in _cache]
    persisted, failed = 0, []
    for trade in trades:
        try:
            _persist(trade, "PERSISTENCE_RETRY", {"version": trade["version"]})
            persisted += 1
        except RuntimeError as exc:
            failed.append({"trade_id": trade["trade_id"], "error": str(exc)})
    return {"persisted": persisted, "failed": failed}


@_serialized_lifecycle
def end_of_day_flush() -> dict[str, Any]:
    with _lock:
        trades = [dict(t) for t in _cache.values()]
    persisted, failed = 0, []
    for trade in trades:
        try:
            _persist(trade, "END_OF_DAY_SNAPSHOT_" + datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat(), {"status": trade.get("status"), "version": trade.get("version")})
            persisted += 1
        except RuntimeError as exc:
            failed.append({"trade_id": trade["trade_id"], "error": str(exc)})
    return {"persisted": persisted, "failed": failed, "date": datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat()}


async def run_maintenance_scheduler() -> None:
    """Retry dirty writes periodically and flush a daily terminal snapshot after 15:30 IST."""
    timezone_ist = ZoneInfo("Asia/Kolkata")
    last_eod_date: str | None = None
    while True:
        try:
            retry_dirty()
            now = datetime.now(timezone_ist)
            if now.time() >= time(15, 30) and last_eod_date != now.date().isoformat():
                result = end_of_day_flush()
                logger.info("Trade terminal EOD flush: %s", result)
                last_eod_date = now.date().isoformat()
        except Exception:
            logger.exception("Trade terminal maintenance cycle failed")
        await asyncio.sleep(60)


@_serialized_lifecycle
def reconcile_live_positions(position_rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Import broker net positions as canonical LIVE records; never place or modify orders."""
    normalized: dict[str, dict[str, Any]] = {}
    for row in position_rows:
        quantity = int(row.get("quantity") or row.get("net_quantity") or 0)
        exchange = str(row.get("exchange") or "").strip().upper()
        symbol = str(row.get("tradingsymbol") or row.get("trading_symbol") or "").strip()
        product = str(row.get("product") or "").strip().upper()
        if not symbol or not exchange or quantity == 0:
            continue
        key = f"{exchange}:{symbol}:{product}"
        trade_id = str(uuid.uuid5(uuid.NAMESPACE_URL, "trading-platform-next:kite-position:" + key))
        normalized[key] = {
            "trade_id": trade_id, "broker_position_key": key,
            "execution_mode": "LIVE", "source": "KITE_POSITION",
            "strategy": "Broker Position Reconciliation",
            "underlying": row.get("name") or row.get("underlying") or symbol,
            "instrument_symbol": symbol, "exchange": exchange, "product": product,
            "direction": "BUY" if quantity > 0 else "SELL",
            "quantity": abs(quantity),
            "average_entry_price": row.get("average_price"),
            "last_price": row.get("last_price"), "broker_pnl": row.get("pnl"),
            "status": "OPEN",
        }

    with _lock:
        existing = {
            str(t.get("broker_position_key")): dict(t)
            for t in _cache.values()
            if t.get("execution_mode") == "LIVE" and t.get("source") == "KITE_POSITION"
            and t.get("broker_position_key")
        }
    created = updated = closed = 0
    for key, incoming in normalized.items():
        old = existing.get(key)
        if old is None:
            now = _now()
            trade = {
                **{key: value for key, value in incoming.items() if key not in _LEGACY_TRADE_FIELDS},
                "created_at": now, "updated_at": now,
                "version": 1, "persistence_state": "PENDING",
            }
            with _lock:
                _cache[trade["trade_id"]] = trade
                _dirty.add(trade["trade_id"])
            _persist(trade, "BROKER_POSITION_DISCOVERED", {"broker_position_key": key, "quantity": trade["quantity"]})
            trade["persistence_state"] = "PERSISTED"
            with _lock:
                _cache[trade["trade_id"]] = trade
            created += 1
            continue

        material = any(old.get(field) != incoming.get(field) for field in ("quantity", "status", "direction", "average_entry_price"))
        # Quote/P&L fields are refreshed in cache but are not durable per-poll writes.
        with _lock:
            current = dict(_cache[old["trade_id"]])
            current["last_price"] = incoming.get("last_price")
            current["broker_pnl"] = incoming.get("broker_pnl")
            current["last_market_data_at"] = _now()
            if material:
                current.update({k: incoming[k] for k in ("quantity", "status", "direction", "average_entry_price")})
                current["version"] = int(current.get("version", 1)) + 1
                current["updated_at"] = _now()
                current["persistence_state"] = "PENDING"
                _dirty.add(current["trade_id"])
            _cache[current["trade_id"]] = current
        if material:
            _persist(current, "BROKER_POSITION_CHANGED", {"broker_position_key": key, "quantity": current["quantity"], "status": current["status"]})
            current["persistence_state"] = "PERSISTED"
            with _lock:
                _cache[current["trade_id"]] = current
            updated += 1

    live_keys = set(normalized)
    for key, old in existing.items():
        if key in live_keys or not _is_active(old):
            continue
        current = update_trade(old["trade_id"], {
            "status": "CLOSED",
            "exit_reason": old.get("exit_reason") or "Broker position flattened during reconciliation",
        }, event_type="BROKER_POSITION_FLATTENED")
        current["persistence_state"] = "PERSISTED"
        closed += 1
    # Newly reconciled broker positions are added after startup, so the
    # startup subscription pass cannot see them. Resolve their Kite instrument
    # tokens and register WebSocket subscriptions immediately after every sync.
    subscription = subscribe_open_trades()
    return {
        "created": created,
        "updated": updated,
        "closed": closed,
        "active_positions": len(normalized),
        "subscriptions": subscription,
    }
