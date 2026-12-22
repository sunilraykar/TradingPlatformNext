"""Swing Holdings Accumulation engine.

Only bullish Swing records are inspected. A symbol is looked up in Kite Holdings
only after one of the configured support-breakdown triggers has matched.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import text

from app.db.session import get_engine
from app.providers.kite.client import KiteProviderError
from app.providers.kite.registry import get_kite_provider
from app.services.swing_trade_worker import get_swing_snapshot

logger = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(str(value).replace(",", "").replace("%", "").strip())
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def _bool(value: Any) -> bool:
    return value is True or str(value).strip().lower() in {"1", "true", "yes", "on"}


def _json(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return value
    return value


def ensure_schema() -> None:
    with get_engine().begin() as conn:
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS swing_accumulation_opportunities (
                id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                symbol VARCHAR(32) NOT NULL,
                trigger_type VARCHAR(16) NOT NULL,
                support_price DECIMAL(18,6) NOT NULL,
                current_price DECIMAL(18,6) NULL,
                support_status VARCHAR(40) NULL,
                state VARCHAR(32) NOT NULL,
                holding_quantity INT NOT NULL DEFAULT 0,
                holding_average_price DECIMAL(18,6) NULL,
                sip_mode VARCHAR(16) NULL,
                sip_value DECIMAL(18,6) NULL,
                order_id VARCHAR(64) NULL,
                order_status VARCHAR(32) NULL,
                order_quantity INT NULL,
                order_average_price DECIMAL(18,6) NULL,
                payload JSON NOT NULL,
                first_triggered_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
                confirmed_at DATETIME(6) NULL,
                updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
                    ON UPDATE CURRENT_TIMESTAMP(6),
                UNIQUE KEY uq_swing_accumulation_symbol (symbol),
                INDEX ix_swing_accumulation_state (state, updated_at)
            ) ENGINE=InnoDB
        """))
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS swing_accumulation_order_events (
                id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                opportunity_id BIGINT NOT NULL,
                symbol VARCHAR(32) NOT NULL,
                order_id VARCHAR(64) NULL,
                status VARCHAR(32) NOT NULL,
                quantity INT NOT NULL,
                average_price DECIMAL(18,6) NULL,
                message VARCHAR(1000) NULL,
                payload JSON NULL,
                created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
                INDEX ix_swing_accumulation_order_symbol (symbol, created_at),
                INDEX ix_swing_accumulation_order_id (order_id)
            ) ENGINE=InnoDB
        """))


def _settings() -> dict[str, Any]:
    with get_engine().connect() as conn:
        rows = conn.execute(text("""
            SELECT setting_key, setting_value FROM app_settings
            WHERE setting_key LIKE 'ui.accumulation.%'
        """)).mappings().all()
    result: dict[str, Any] = {}
    for row in rows:
        key = str(row["setting_key"])[len("ui.accumulation."):]
        result[key] = _json(row["setting_value"])
    return result


def save_settings(values: dict[str, Any]) -> None:
    allowed = {"enabled", "liveArmed", "paused", "maxDailyInvestment", "maxDailyQuantity"}
    with get_engine().begin() as conn:
        for key, value in values.items():
            if key not in allowed:
                continue
            conn.execute(text("""
                INSERT INTO app_settings (setting_key, setting_value, description, is_secret)
                VALUES (:key, CAST(:value AS JSON), 'Swing Holdings Accumulation setting', FALSE)
                ON DUPLICATE KEY UPDATE setting_value=VALUES(setting_value),
                    version=version+1, is_secret=FALSE
            """), {"key": "ui.accumulation." + key,
                   "value": json.dumps(value, separators=(",", ":"))})


def save_symbol_settings(symbol: str, values: dict[str, Any]) -> None:
    symbol = symbol.strip().upper()
    if not symbol or len(symbol) > 32:
        raise ValueError("A valid symbol is required")
    enabled = _bool(values.get("enabled", False))
    mode = str(values.get("mode") or "AMOUNT").upper()
    amount = _number(values.get("value"))
    if mode not in {"AMOUNT", "QUANTITY"}:
        raise ValueError("SIP mode must be AMOUNT or QUANTITY")
    if amount is None or amount <= 0:
        raise ValueError("SIP value must be greater than zero")
    payload = {"enabled": enabled, "mode": mode, "value": amount}
    with get_engine().begin() as conn:
        conn.execute(text("""
            INSERT INTO app_settings (setting_key, setting_value, description, is_secret)
            VALUES (:key, CAST(:value AS JSON), 'Per-symbol accumulation SIP configuration', FALSE)
            ON DUPLICATE KEY UPDATE setting_value=VALUES(setting_value),
                version=version+1, is_secret=FALSE
        """), {"key": "ui.accumulation.symbol." + symbol,
               "value": json.dumps(payload, separators=(",", ":"))})



def delete_symbol_settings(symbol: str) -> None:
    key = symbol.strip().upper()
    if not key or len(key) > 32:
        raise ValueError("A valid symbol is required")
    with get_engine().begin() as conn:
        conn.execute(
            text("DELETE FROM app_settings WHERE setting_key=:key"),
            {"key": "ui.accumulation.symbol." + key},
        )


def _symbol_settings(settings: dict[str, Any], symbol: str) -> dict[str, Any]:
    return settings.get("symbol." + symbol, {}) if isinstance(settings.get("symbol." + symbol), dict) else {}


def _support(row: dict[str, Any]) -> float | None:
    # S_OI_Reversal is the support/reversal field in the existing Swing feed.
    candidates = [row.get("S_OI_Reversal"), row.get("S_OI_Support"),
                  row.get("S_OI_Level"), row.get("Support"), row.get("support")]
    for value in candidates:
        parsed = _number(value)
        if parsed is not None and parsed > 0:
            return parsed
    return None


def _trigger(row: dict[str, Any]) -> tuple[str, float, float] | None:
    symbol = str(row.get("symbol") or "").strip().upper()
    cmp_value = _number(row.get("Price-S"))
    support = _support(row)
    if not symbol or cmp_value is None or cmp_value <= 0 or support is None:
        return None
    status = str(row.get("S_OI_Reversal") or row.get("RS_Support_Status") or "").strip().upper()
    if status in {"BREAKDOWN", "BREAK DOWN", "BREAK_DOWN"}:
        return ("TRIGGER_A", support, cmp_value)
    if cmp_value <= support:
        return ("TRIGGER_B", support, cmp_value)
    return None


def _get_opportunity(symbol: str) -> dict[str, Any] | None:
    with get_engine().connect() as conn:
        row = conn.execute(text("""
            SELECT * FROM swing_accumulation_opportunities WHERE symbol=:symbol
        """), {"symbol": symbol}).mappings().first()
    return dict(row) if row else None


def _upsert_trigger(row: dict[str, Any], trigger: tuple[str, float, float]) -> dict[str, Any]:
    symbol = str(row["symbol"]).upper()
    trigger_type, support, cmp_value = trigger
    with get_engine().begin() as conn:
        conn.execute(text("""
            INSERT INTO swing_accumulation_opportunities
              (symbol, trigger_type, support_price, current_price, support_status,
               state, payload)
            VALUES (:symbol, :trigger, :support, :cmp, :support_status,
                    'HOLDING_CHECK', CAST(:payload AS JSON))
            ON DUPLICATE KEY UPDATE
              current_price=VALUES(current_price),
              support_status=VALUES(support_status),
              payload=VALUES(payload),
              updated_at=CURRENT_TIMESTAMP(6)
        """), {
            "symbol": symbol, "trigger": trigger_type, "support": support,
            "cmp": cmp_value,
            "support_status": str(row.get("S_OI_Reversal") or row.get("RS_Support_Status") or ""),
            "payload": json.dumps(row, separators=(",", ":"), default=str),
        })
    return _get_opportunity(symbol) or {}


def _holding_for_symbol(provider, symbol: str) -> dict[str, Any] | None:
    # This function is called only after a bullish record passes Trigger A or B.
    holdings = provider.holdings()
    for holding in holdings or []:
        held_symbol = str(holding.get("tradingsymbol") or holding.get("trading_symbol") or "").strip().upper()
        if held_symbol == symbol and int(holding.get("quantity") or 0) > 0:
            return holding
    return None


def _update_opportunity(symbol: str, **fields: Any) -> None:
    if not fields:
        return
    allowed = {"state", "holding_quantity", "holding_average_price", "sip_mode",
               "sip_value", "current_price", "confirmed_at", "order_id",
               "order_status", "order_quantity", "order_average_price"}
    fields = {key: value for key, value in fields.items() if key in allowed}
    assignments = ", ".join(f"{key}=:{key}" for key in fields)
    fields["symbol"] = symbol
    with get_engine().begin() as conn:
        conn.execute(text(f"""
            UPDATE swing_accumulation_opportunities SET {assignments},
                updated_at=CURRENT_TIMESTAMP(6) WHERE symbol=:symbol
        """), fields)


def _event(opportunity_id: int, symbol: str, status: str, quantity: int,
           order_id: str | None = None, average: float | None = None,
           message: str | None = None, payload: dict[str, Any] | None = None) -> None:
    with get_engine().begin() as conn:
        conn.execute(text("""
            INSERT INTO swing_accumulation_order_events
              (opportunity_id, symbol, order_id, status, quantity, average_price, message, payload)
            VALUES (:opportunity_id, :symbol, :order_id, :status, :quantity,
                    :average, :message, CAST(:payload AS JSON))
        """), {"opportunity_id": opportunity_id, "symbol": symbol, "order_id": order_id,
               "status": status, "quantity": quantity, "average": average,
               "message": (message or "")[:1000],
               "payload": json.dumps(payload or {}, separators=(",", ":"), default=str)})


def _execute(opportunity: dict[str, Any], holding: dict[str, Any],
             sip: dict[str, Any], settings: dict[str, Any]) -> None:
    symbol = str(opportunity["symbol"])
    if not _bool(settings.get("enabled")) or not _bool(settings.get("liveArmed")) or _bool(settings.get("paused")):
        return
    if not _bool(sip.get("enabled")):
        _update_opportunity(symbol, state="CONFIRMED")
        return
    max_daily_investment = _number(settings.get("maxDailyInvestment"))
    max_daily_quantity = _number(settings.get("maxDailyQuantity"))
    if not max_daily_investment or max_daily_investment <= 0 or not max_daily_quantity or max_daily_quantity <= 0:
        _update_opportunity(symbol, state="VALIDATION_FAILED")
        return
    provider = get_kite_provider()
    quantity = 0
    if str(sip.get("mode") or "").upper() == "QUANTITY":
        quantity = int(_number(sip.get("value")) or 0)
    else:
        amount = _number(sip.get("value"))
        quote = provider.quotes(["NSE:" + symbol]).get("NSE:" + symbol, {})
        price = _number(quote.get("last_price"))
        if not price or price <= 0:
            _update_opportunity(symbol, state="VALIDATION_FAILED")
            return
        quantity = int((amount or 0) // price)
    if quantity <= 0:
        _update_opportunity(symbol, state="VALIDATION_FAILED")
        return
    # CNC is delivery-only. Available equity cash must cover the complete order.
    margins = provider.margins("equity")
    available = _number(((margins.get("equity") or {}).get("available") or {}).get("live_balance"))
    if available is None:
        available = _number((margins.get("available") or {}).get("live_balance"))
    quote = provider.quotes(["NSE:" + symbol]).get("NSE:" + symbol, {})
    price = _number(quote.get("last_price"))
    if not price or price <= 0 or available is None or available < price * quantity:
        _update_opportunity(symbol, state="VALIDATION_FAILED")
        return
    with get_engine().connect() as conn:
        daily = conn.execute(text("""
            SELECT COALESCE(SUM(quantity),0) AS quantity,
                   COALESCE(SUM(COALESCE(average_price,0) * quantity),0) AS investment
            FROM swing_accumulation_order_events
            WHERE DATE(created_at)=CURRENT_DATE()
              AND status IN ('OPEN','PENDING','COMPLETE','PARTIAL')
        """)).mappings().first()
    used_quantity = int((daily or {}).get("quantity") or 0)
    used_investment = float((daily or {}).get("investment") or 0)
    if used_quantity + quantity > int(max_daily_quantity) or used_investment + price * quantity > max_daily_investment:
        _update_opportunity(symbol, state="VALIDATION_FAILED")
        return
    # A second live holding check immediately before order placement prevents
    # acting on a holding that was sold after the original trigger.
    current_holding = _holding_for_symbol(provider, symbol)
    if not current_holding:
        _update_opportunity(symbol, state="HOLDING_NOT_FOUND")
        return
    with get_engine().begin() as conn:
        existing = conn.execute(text("""
            SELECT id FROM swing_accumulation_order_events
            WHERE symbol=:symbol AND status IN ('OPEN','PENDING','SUBMISSION_UNKNOWN')
            ORDER BY id DESC LIMIT 1
        """), {"symbol": symbol}).first()
        if existing:
            conn.execute(text("UPDATE swing_accumulation_opportunities SET state='ORDER_PENDING' WHERE symbol=:symbol"), {"symbol": symbol})
            return
        conn.execute(text("""
            UPDATE swing_accumulation_opportunities SET state='SUBMITTING'
            WHERE symbol=:symbol AND state='CONFIRMED'
        """), {"symbol": symbol})
    tag = "SA" + hashlib.sha256((symbol + str(opportunity["id"])).encode()).hexdigest()[:16]
    try:
        order_id = provider.place_order(
            exchange="NSE", tradingsymbol=symbol, transaction_type="BUY",
            quantity=quantity, product="CNC", order_type="MARKET",
            validity="DAY", tag=tag,
        )
        _update_opportunity(symbol, state="ORDER_SUBMITTED", order_id=str(order_id),
                            order_status="OPEN", order_quantity=quantity)
        _event(int(opportunity["id"]), symbol, "OPEN", quantity, str(order_id),
               average=price, message="Kite accepted CNC BUY order",
               payload={"tag": tag, "price_reference": price})
    except KiteProviderError as exc:
        # Never blindly retry an ambiguous live order submission.
        _update_opportunity(symbol, state="SUBMISSION_UNKNOWN", order_status="SUBMISSION_UNKNOWN")
        _event(int(opportunity["id"]), symbol, "SUBMISSION_UNKNOWN", quantity,
               message=str(exc), payload={"tag": tag})


def process_snapshot(snapshot: dict[str, Any]) -> None:
    if snapshot.get("stale") or not snapshot.get("updated_at"):
        return
    settings = _settings()
    bullish = snapshot.get("bullish")
    if not isinstance(bullish, list):
        return
    provider = None
    for row in bullish:
        if not isinstance(row, dict):
            continue
        symbol = str(row.get("symbol") or "").strip().upper()
        if not symbol:
            continue
        opportunity = _get_opportunity(symbol)
        cmp_value = _number(row.get("Price-S"))

        # Existing opportunities are monitored before new trigger evaluation.
        # A persistent BREAKDOWN status must not reset an in-progress reclaim.
        if opportunity and opportunity.get("state") in {"WAITING_RECLAIM", "CONFIRMED"}:
            support = _number(opportunity.get("support_price"))
            if support is None or cmp_value is None:
                continue
            _update_opportunity(symbol, current_price=cmp_value)
            if opportunity.get("state") == "WAITING_RECLAIM" and cmp_value > support:
                _update_opportunity(symbol, state="CONFIRMED",
                                    confirmed_at=datetime.now(IST).replace(tzinfo=None))
                opportunity = _get_opportunity(symbol) or opportunity
            if cmp_value > support and opportunity.get("state") == "CONFIRMED":
                if opportunity.get("order_id"):
                    continue
                sip = _symbol_settings(settings, symbol)
                if not _bool(sip.get("enabled")):
                    continue
                if provider is None:
                    provider = get_kite_provider()
                holding = _holding_for_symbol(provider, symbol)
                if holding:
                    _execute(opportunity, holding, sip, settings)
                else:
                    _update_opportunity(symbol, state="HOLDING_NOT_FOUND")
            continue

        trigger = _trigger(row)
        if not trigger:
            continue

        # Trigger A / B must match before the Kite Holdings API is touched.
        if provider is None:
            provider = get_kite_provider()
        opportunity = _upsert_trigger(row, trigger)
        holding = _holding_for_symbol(provider, symbol)
        if not holding:
            _update_opportunity(symbol, state="HOLDING_NOT_FOUND")
            continue
        sip = _symbol_settings(settings, symbol)
        _update_opportunity(
            symbol, holding_quantity=int(holding.get("quantity") or 0),
            holding_average_price=_number(holding.get("average_price")),
            sip_mode=sip.get("mode"), sip_value=_number(sip.get("value")),
            state="WAITING_RECLAIM",
        )


def reconcile_orders() -> None:
    with get_engine().connect() as conn:
        rows = conn.execute(text("""
            SELECT id, symbol, order_id, order_quantity FROM swing_accumulation_opportunities
            WHERE order_id IS NOT NULL AND state IN ('ORDER_SUBMITTED','ORDER_PENDING','SUBMISSION_UNKNOWN')
        """)).mappings().all()
    if not rows:
        return
    provider = get_kite_provider()
    orders = provider.orders()
    for row in rows:
        match = next((item for item in orders if str(item.get("order_id")) == str(row["order_id"])), None)
        if not match:
            continue
        status = str(match.get("status") or "UNKNOWN").upper()
        filled = int(match.get("filled_quantity") or 0)
        average = _number(match.get("average_price"))
        state = "COMPLETE" if status == "COMPLETE" else "ORDER_PENDING" if status in {"OPEN", "PENDING", "TRIGGER PENDING"} else "ORDER_REJECTED" if status == "REJECTED" else "ORDER_CANCELLED" if status == "CANCELLED" else "ORDER_PENDING"
        _update_opportunity(str(row["symbol"]), state=state, order_status=status,
                            order_quantity=filled or int(row["order_quantity"] or 0),
                            order_average_price=average)
        with get_engine().begin() as conn:
            conn.execute(text("""
                UPDATE swing_accumulation_order_events
                SET status=:status, quantity=:quantity, average_price=:average
                WHERE order_id=:order_id
            """), {"status": status, "quantity": filled or int(row["order_quantity"] or 0),
                   "average": average, "order_id": str(row["order_id"])})


async def run_scheduler() -> None:
    ensure_schema()
    while True:
        try:
            snapshot = await asyncio.to_thread(get_swing_snapshot)
            await asyncio.to_thread(process_snapshot, snapshot)
            await asyncio.to_thread(reconcile_orders)
        except Exception:
            logger.exception("Swing Holdings Accumulation cycle failed")
        await asyncio.sleep(5)


def get_dashboard() -> dict[str, Any]:
    ensure_schema()
    settings = _settings()
    with get_engine().connect() as conn:
        opportunities = [dict(row) for row in conn.execute(text("""
            SELECT * FROM swing_accumulation_opportunities ORDER BY updated_at DESC
        """)).mappings().all()]
        events = [dict(row) for row in conn.execute(text("""
            SELECT * FROM swing_accumulation_order_events ORDER BY created_at DESC LIMIT 200
        """)).mappings().all()]
    for row in opportunities:
        row["payload"] = _json(row.get("payload"))
    return {"settings": settings, "opportunities": opportunities, "orders": events,
            "updated_at": datetime.now(IST).isoformat()}
