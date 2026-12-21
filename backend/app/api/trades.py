import asyncio
import json
import logging
from datetime import datetime, time
from typing import Any, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Query, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.auth.security import get_websocket_user
from app.core.config import get_settings
from app.db.session import get_engine
from app.providers.kite.client import KiteOrderRejectedError, KiteProviderError
from app.providers.kite.registry import get_kite_provider
from app.services import live_market_data, trade_terminal, trade_terminal_stream
from app.services.live_quotes import live_quotes

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/trades", tags=["trade terminal"])


@router.get("/pnl/calendar")
def get_terminal_pnl_calendar(year: int = Query(ge=2000, le=2100)) -> dict[str, Any]:
    """Aggregate realised P&L exclusively from canonical Trading Terminal records."""
    from app.services.terminal_pnl_calendar import get_terminal_pnl_calendar

    return get_terminal_pnl_calendar(year)


@router.get("/pnl/calendar/{trading_date}/trades")
def get_terminal_pnl_calendar_trades(trading_date: str) -> dict[str, Any]:
    """Return the Trading Terminal records closed on the selected IST date."""
    from app.services.terminal_pnl_calendar import get_terminal_pnl_calendar_trades

    try:
        return get_terminal_pnl_calendar_trades(trading_date)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc



def ensure_live_exit_schema() -> None:
    """Create the durable one-exit-attempt guard for manually closed LIVE trades."""
    with get_engine().begin() as connection:
        connection.execute(text("""
            CREATE TABLE IF NOT EXISTS trade_live_exit_requests (
                trade_id VARCHAR(64) NOT NULL PRIMARY KEY,
                status VARCHAR(24) NOT NULL,
                broker_order_id VARCHAR(64) NULL,
                last_error VARCHAR(1000) NULL,
                created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
                updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
                    ON UPDATE CURRENT_TIMESTAMP(6),
                KEY ix_trade_live_exit_status (status, updated_at)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """))


def _claim_live_exit(trade_id: str) -> None:
    """Atomically claim the only permitted LIVE exit submission for a trade."""
    with get_engine().begin() as connection:
        result = connection.execute(text("""
            INSERT IGNORE INTO trade_live_exit_requests (trade_id, status)
            VALUES (:trade_id, 'SUBMITTING')
        """), {"trade_id": trade_id})
        if result.rowcount == 1:
            return
        existing = connection.execute(text("""
            SELECT status, broker_order_id
            FROM trade_live_exit_requests
            WHERE trade_id = :trade_id
        """), {"trade_id": trade_id}).mappings().first()
    if existing:
        order_ref = f" Broker order ID: {existing['broker_order_id']}." if existing.get("broker_order_id") else ""
        raise HTTPException(
            status_code=409,
            detail=f"A LIVE exit attempt is already recorded ({existing['status']}). Check Kite Orders before taking any further action.{order_ref}",
        )
    raise HTTPException(status_code=503, detail="Could not safely claim the LIVE exit request. No order was submitted.")


def _save_live_exit_result(
    trade_id: str,
    status: str,
    *,
    order_id: str | None = None,
    error: str | None = None,
) -> None:
    with get_engine().begin() as connection:
        connection.execute(text("""
            UPDATE trade_live_exit_requests
            SET status = :status,
                broker_order_id = COALESCE(:order_id, broker_order_id),
                last_error = :error,
                updated_at = CURRENT_TIMESTAMP(6)
            WHERE trade_id = :trade_id
        """), {
            "trade_id": trade_id,
            "status": status,
            "order_id": order_id,
            "error": error[:1000] if error else None,
        })


def _release_rejected_live_exit(trade_id: str) -> None:
    """Allow a deliberate retry only when Kite definitively rejected the order."""
    with get_engine().begin() as connection:
        connection.execute(text("""
            DELETE FROM trade_live_exit_requests
            WHERE trade_id = :trade_id AND status = 'SUBMITTING'
        """), {"trade_id": trade_id})


class TradeCreate(BaseModel):
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=100)
    execution_mode: Literal["PAPER", "LIVE"] = "PAPER"
    source: str = Field(default="MANUAL", min_length=1, max_length=80)
    strategy: str | None = Field(default=None, max_length=120)
    underlying: str | None = Field(default=None, max_length=80)
    instrument_symbol: str = Field(min_length=1, max_length=120)
    exchange: str | None = Field(default=None, max_length=30)
    direction: Literal["BUY", "SELL"]
    quantity: int = Field(gt=0, le=1000000)
    entry_price: float | None = Field(default=None, ge=0)
    stop_loss: float | None = Field(default=None, ge=0)
    target: float | None = Field(default=None, ge=0)
    notes: str | None = Field(default=None, max_length=2000)
    signal_timestamp: str | None = Field(default=None, max_length=80)


class AutoTrenderManualEntry(BaseModel):
    index: str = Field(min_length=2, max_length=20)
    signal: Literal["BUY", "SELL"]
    signal_timestamp: str = Field(min_length=10, max_length=80)


class TradeUpdate(BaseModel):
    status: str | None = Field(default=None, min_length=2, max_length=40)
    quantity: int | None = Field(default=None, gt=0, le=1000000)
    open_quantity: int | None = Field(default=None, ge=0, le=1000000)
    entry_price: float | None = Field(default=None, ge=0)
    average_entry_price: float | None = Field(default=None, ge=0)
    exit_price: float | None = Field(default=None, ge=0)
    average_exit_price: float | None = Field(default=None, ge=0)
    stop_loss: float | None = Field(default=None, ge=0)
    target: float | None = Field(default=None, ge=0)
    realized_pnl: float | None = None
    unrealized_pnl: float | None = None
    notes: str | None = Field(default=None, max_length=2000)
    exit_reason: str | None = Field(default=None, max_length=120)
    exit_method: str | None = Field(default=None, max_length=80)


@router.get("")
def list_terminal_trades(
    mode: str | None = Query(default=None, pattern="^(PAPER|LIVE)$"),
    status: str | None = None,
    source: str | None = None,
    underlying: str | None = None,
) -> dict[str, Any]:
    # Recover the in-memory trade cache if startup hydration was unavailable.
    terminal_state = trade_terminal.status()
    if terminal_state.get("cached_trades", 0) == 0:
        trade_terminal.hydrate_cache()
    trade_terminal.refresh_open_trade_quotes_from_cache()
    return {"trades": trade_terminal.list_trades(mode=mode, status_filter=status, source=source, underlying=underlying),
            "terminal": trade_terminal.status()}


@router.get("/instruments")
def search_trade_instruments(
    q: str = Query(default="", max_length=80),
    exchange: str | None = Query(default=None, max_length=10),
    instrument_type: str | None = Query(default=None, max_length=20),
    limit: int = Query(default=100, ge=1, le=200),
) -> dict[str, Any]:
    """Search the active Kite instrument master for the paper-trade symbol picker."""
    from sqlalchemy import text

    from app.db.session import get_engine

    search = q.strip().upper()
    if len(search) < 2:
        return {"instruments": [], "message": "Enter at least two characters to search."}
    clauses = ["source = 'KITE'", "is_active = TRUE", "(UPPER(tradingsymbol) LIKE :query OR UPPER(name) LIKE :query)"]
    params: dict[str, Any] = {"query": f"%{search}%", "limit": limit}
    if exchange:
        clauses.append("exchange = :exchange")
        params["exchange"] = exchange.upper()
    if instrument_type:
        clauses.append("instrument_type = :instrument_type")
        params["instrument_type"] = instrument_type.upper()
    sql = text(f"""
        SELECT instrument_token, exchange, tradingsymbol, name, instrument_type, segment,
               expiry, strike, lot_size
        FROM instruments
        WHERE {' AND '.join(clauses)}
        ORDER BY CASE WHEN UPPER(tradingsymbol) = :exact THEN 0
                      WHEN UPPER(tradingsymbol) LIKE :prefix THEN 1 ELSE 2 END,
                 exchange, tradingsymbol, expiry, strike
        LIMIT :limit
    """)
    params["exact"] = search
    params["prefix"] = f"{search}%"
    with get_engine().connect() as connection:
        rows = connection.execute(sql, params).mappings().all()
    return {"instruments": [
        {**dict(row), "instrument_token": int(row["instrument_token"]),
         "expiry": row["expiry"].isoformat() if row["expiry"] else None}
        for row in rows
    ]}


@router.get("/status")
def terminal_status() -> dict[str, Any]:
    return trade_terminal.status()


def _enforce_autotrender_entry_window(source: str, signal_timestamp: str | None) -> None:
    """Fail closed on AutoTrender entries outside the window or with stale signals."""
    normalized_source = source.upper().replace("-", "").replace("_", "")
    if "AUTOTRENDER" not in normalized_source:
        return

    try:
        with get_engine().connect() as connection:
            rows = connection.execute(
                text(
                    "SELECT setting_key, setting_value FROM app_settings "
                    "WHERE setting_key IN (:start_key, :end_key, :age_key)"
                ),
                {
                    "start_key": "ui.autoTrenderEntryStartTime",
                    "end_key": "ui.autoTrenderEntryEndTime",
                    "age_key": "ui.autoTrenderMaxSignalAgeSeconds",
                },
            ).mappings().all()
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Unable to read AutoTrender entry settings") from exc

    settings: dict[str, Any] = {
        "autoTrenderEntryStartTime": "10:00",
        "autoTrenderEntryEndTime": "15:25",
        "autoTrenderMaxSignalAgeSeconds": 300,
    }
    for row in rows:
        value = row["setting_value"]
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except (TypeError, ValueError):
                pass
        settings[str(row["setting_key"])[3:]] = value

    start_value = settings["autoTrenderEntryStartTime"]
    end_value = settings["autoTrenderEntryEndTime"]
    try:
        if not isinstance(start_value, str) or not isinstance(end_value, str):
            raise TypeError("Entry times must be strings")
        start = time.fromisoformat(start_value)
        end = time.fromisoformat(end_value)
        if (
            len(start_value) != 5 or len(end_value) != 5
            or start.strftime("%H:%M") != start_value
            or end.strftime("%H:%M") != end_value
            or end <= start
        ):
            raise ValueError("Invalid entry window")
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=503,
            detail="AutoTrender entry-window settings are invalid; correct them in Settings",
        ) from exc

    now = datetime.now(ZoneInfo("Asia/Kolkata"))
    if now.weekday() >= 5:
        raise HTTPException(status_code=422, detail="New AutoTrender entries are blocked on weekends")
    current_time = now.time().replace(tzinfo=None)
    if current_time < start or current_time >= end:
        raise HTTPException(
            status_code=422,
            detail=f"New AutoTrender entries are allowed from {start_value} IST (inclusive) until {end_value} IST (exclusive)",
        )

    if not signal_timestamp:
        raise HTTPException(status_code=422, detail="AutoTrender entries require a source signal timestamp")
    try:
        parsed_signal_time = datetime.fromisoformat(signal_timestamp.strip())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="AutoTrender signal timestamp is invalid") from exc
    if parsed_signal_time.tzinfo is None:
        parsed_signal_time = parsed_signal_time.replace(tzinfo=ZoneInfo("Asia/Kolkata"))
    age_seconds = (now - parsed_signal_time.astimezone(ZoneInfo("Asia/Kolkata"))).total_seconds()
    if age_seconds < 0:
        raise HTTPException(status_code=422, detail="AutoTrender signal timestamp is in the future")
    try:
        max_age_seconds = int(float(settings["autoTrenderMaxSignalAgeSeconds"]))
    except (TypeError, ValueError, OverflowError) as exc:
        raise HTTPException(status_code=503, detail="AutoTrender maximum signal age setting is invalid") from exc
    if max_age_seconds < 1 or max_age_seconds > 3600:
        raise HTTPException(status_code=503, detail="AutoTrender maximum signal age must be between 1 and 3600 seconds")
    if age_seconds > max_age_seconds:
        raise HTTPException(status_code=422, detail="AutoTrender signal is stale; a fresh signal is required")


@router.get("/autotrender/orders")
def list_autotrender_kite_orders(limit: int = Query(default=50, ge=1, le=200)) -> dict[str, Any]:
    """Return durable AutoTrender Kite order intents and broker reconciliation state."""
    from app.services import autotrender_kite_execution

    autotrender_kite_execution.ensure_schema()
    with get_engine().connect() as connection:
        rows = connection.execute(text("""
            SELECT idempotency_key, role, underlying, trade_id, broker_order_id,
                   status, exchange, tradingsymbol, transaction_type, quantity,
                   filled_quantity, average_price, last_error, created_at, updated_at
            FROM autotrender_kite_orders
            ORDER BY created_at DESC
            LIMIT :limit
        """), {"limit": limit}).mappings().all()
    return {"orders": [
        {**dict(row),
         "average_price": float(row["average_price"]) if row["average_price"] is not None else None,
         "created_at": row["created_at"].isoformat() if row["created_at"] else None,
         "updated_at": row["updated_at"].isoformat() if row["updated_at"] else None}
        for row in rows
    ]}


@router.post("/autotrender/manual-entry")
def create_manual_autotrender_trade(payload: AutoTrenderManualEntry) -> dict[str, Any]:
    """Manually enter the currently selected AutoTrender option into the canonical terminal."""
    _enforce_autotrender_entry_window("AUTOTRENDER_MANUAL", payload.signal_timestamp)
    try:
        from app.services.autotrender_paper_trade_worker import create_manual_paper_trade
        timestamp = datetime.fromisoformat(payload.signal_timestamp.strip())
        trade = create_manual_paper_trade(payload.index, payload.signal, timestamp)
        if str(trade.get("execution_mode") or "").upper() == "LIVE" or trade.get("role") == "ENTRY":
            return {"order": trade, "message": "Manual AutoTrender Kite entry order submitted; trade appears after confirmed fill"}
        return {"trade": trade, "message": "Manual AutoTrender PAPER trade created"}
    except KiteOrderRejectedError as exc:
        # A definite Kite validation rejection is a client-visible 4xx, not a
        # server outage. Preserve the broker's actionable rejection message.
        status_code = exc.code if 400 <= exc.code < 500 else 400
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("")
def create_terminal_trade(payload: TradeCreate) -> dict[str, Any]:
    _enforce_autotrender_entry_window(payload.source, payload.signal_timestamp)
    try:
        return {"trade": trade_terminal.create_trade(payload.model_dump(exclude={"signal_timestamp"}))}
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.patch("/{trade_id}")
def patch_terminal_trade(trade_id: str, payload: TradeUpdate) -> dict[str, Any]:
    changes = payload.model_dump(exclude_unset=True, exclude_none=True)
    try:
        return {"trade": trade_terminal.update_trade(trade_id, changes, event_type="TRADE_LIFECYCLE_CHANGED")}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Trade not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.patch("/{trade_id}/levels")
def patch_live_trade_levels(trade_id: str, payload: TradeUpdate) -> dict[str, Any]:
    changes = payload.model_dump(exclude_unset=True, exclude_none=True)
    if set(changes) - {"stop_loss", "target"} or not changes:
        raise HTTPException(status_code=422, detail="Only Stop Loss and Target may be edited on LIVE positions")
    trade = next((item for item in trade_terminal.list_trades() if item.get("trade_id") == trade_id), None)
    if not trade or trade.get("execution_mode") != "LIVE" or str(trade.get("status", "OPEN")).upper() in {"CLOSED","CANCELLED","REJECTED","EXPIRED"}:
        raise HTTPException(status_code=404, detail="Active LIVE position not found")
    try:
        updated = trade_terminal.update_trade(trade_id, changes, event_type="BROKER_TRADE_LEVELS_UPDATED")
        return {"trade": updated, "note": "Levels saved to the terminal record; these are not broker-native stop/target orders."}
    except (KeyError, ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/{trade_id}/close-live")
def close_live_trade(trade_id: str) -> dict[str, Any]:
    trade = next((item for item in trade_terminal.list_trades() if item.get("trade_id") == trade_id), None)
    if not trade or trade.get("execution_mode") != "LIVE" or str(trade.get("status", "OPEN")).upper() in {"CLOSED","CANCELLED","REJECTED","EXPIRED"}:
        raise HTTPException(status_code=404, detail="Active LIVE position not found")

    try:
        provider = get_kite_provider()
    except (ValueError, KiteProviderError) as exc:
        raise HTTPException(status_code=503, detail="Kite session is not available; no exit order was submitted.") from exc

    # The unique trade_id claim is durable across refreshes, retries, and backend
    # workers. Never release an ambiguous attempt: Kite may have accepted it even
    # if the network failed before the response reached this application.
    _claim_live_exit(trade_id)
    try:
        tx = "SELL" if str(trade.get("direction", "BUY")).upper() == "BUY" else "BUY"
        order_id = provider.place_order(
            exchange=str(trade.get("exchange") or "NFO"),
            tradingsymbol=str(trade["instrument_symbol"]),
            transaction_type=tx,
            quantity=int(trade["quantity"]),
            product=str(trade.get("product") or "NRML"),
            order_type="MARKET",
            validity="DAY",
        )
    except KiteOrderRejectedError as exc:
        # Kite explicitly rejected the request, so no broker order was created.
        # Release the claim to permit a deliberate user-initiated retry.
        _release_rejected_live_exit(trade_id)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except KiteProviderError as exc:
        _save_live_exit_result(trade_id, "UNKNOWN", error=str(exc))
        raise HTTPException(
            status_code=502,
            detail="Kite submission outcome is uncertain. The exit is locked to prevent a duplicate order; check Kite Orders before contacting support.",
        ) from exc

    # Persist the broker order ID before attempting reconciliation. If the
    # reconciliation call fails, a retry still cannot submit a second exit.
    _save_live_exit_result(trade_id, "SUBMITTED", order_id=str(order_id))
    try:
        reconciliation = reconcile_live_terminal_positions()["reconciliation"]
    except Exception:  # noqa: BLE001
        logger.exception("LIVE exit %s submitted for trade %s; reconciliation is pending", order_id, trade_id)
        reconciliation = {"status": "pending", "message": "Broker exit submitted; reconciliation will update the trade state."}
    return {
        "broker_order_id": order_id,
        "reconciliation": reconciliation,
        "message": "Market exit submitted to Kite; position state remains broker-reconciled.",
    }


@router.post("/retry-persistence")
def retry_terminal_persistence() -> dict[str, Any]:
    return trade_terminal.retry_dirty()


@router.post("/end-of-day-flush")
def flush_terminal_end_of_day() -> dict[str, Any]:
    return trade_terminal.end_of_day_flush()


@router.post("/reconcile-live")
def reconcile_live_terminal_positions() -> dict[str, Any]:
    """Read Kite net positions and upsert them into the canonical trade terminal."""
    try:
        positions = get_kite_provider().positions()
    except KiteProviderError as exc:
        raise HTTPException(status_code=502, detail="Unable to reconcile live positions from Kite") from exc
    net = positions.get("net", []) if isinstance(positions, dict) else []
    try:
        result = trade_terminal.reconcile_live_positions(net)
        return {"reconciliation": result, "terminal": trade_terminal.status()}
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc



@router.websocket("/stream")
async def trade_terminal_stream_socket(websocket: WebSocket) -> None:
    """Push trade lifecycle and quote updates to an authenticated application session."""
    settings = get_settings()
    if settings.app_env.lower() != "test":
        allowed_origins = {
            item.strip().rstrip("/")
            for item in settings.cors_allowed_origins.split(",")
            if item.strip()
        }
        if settings.app_public_url:
            allowed_origins.add(settings.app_public_url.rstrip("/"))
        origin = websocket.headers.get("origin")
        if origin and origin.rstrip("/") not in allowed_origins:
            logger.warning(
                "Trade terminal WebSocket rejected: reason=origin_not_allowed origin=%r allowed_origins=%s",
                origin,
                sorted(allowed_origins),
            )
            await websocket.close(code=4403, reason="WebSocket origin is not allowed")
            return

        session_cookie = websocket.cookies.get(settings.session_cookie_name)
        if not session_cookie:
            logger.warning(
                "Trade terminal WebSocket rejected: reason=session_cookie_missing origin=%r cookie_names=%s",
                origin,
                sorted(websocket.cookies.keys()),
            )
            await websocket.close(code=4401, reason="Application login required")
            return

        user = get_websocket_user(websocket.cookies)
        if not user:
            logger.warning(
                "Trade terminal WebSocket rejected: reason=session_invalid origin=%r session_cookie_present=true",
                origin,
            )
            await websocket.close(code=4401, reason="Application login required")
            return
        logger.info(
            "Trade terminal WebSocket authenticated: origin=%r user_id=%s",
            origin,
            user.get("user_id", "unknown"),
        )
    await trade_terminal_stream.connect(websocket)
    try:
        # Reconcile cached ticks before taking the snapshot, so stale trade rows cannot
        # overwrite newer quote updates when a client connects or reconnects.
        trade_terminal.refresh_open_trade_quotes_from_cache()
        await websocket.send_json({
            "type": "snapshot",
            "trades": trade_terminal.list_trades(),
            "terminal": trade_terminal.status(),
        })
        while True:
            # Revalidate periodically so revocation, disablement, and expiry take effect
            # for already-open browser sockets as well as new HTTP requests.
            try:
                await asyncio.wait_for(websocket.receive_text(), timeout=60)
            except TimeoutError:
                if get_settings().app_env.lower() != "test" and not get_websocket_user(websocket.cookies):
                    await websocket.close(code=4401, reason="Application session expired or revoked")
                    return
    except WebSocketDisconnect:
        trade_terminal_stream.disconnect(websocket)
    except Exception:  # noqa: BLE001 - disconnect on any socket/send failure
        trade_terminal_stream.disconnect(websocket)


@router.post("/subscribe-open-market-data")
def subscribe_open_terminal_market_data() -> dict[str, Any]:
    """Re-resolve and register Kite WebSocket subscriptions for all active terminal trades."""
    try:
        result = trade_terminal.subscribe_open_trades()
        market = live_market_data.status()
        diagnostics = terminal_market_data_status()
        return {
            "result": result,
            "websocket": market,
            "active_count": diagnostics["active_count"],
            "active_terminal_trades": diagnostics["active_terminal_trades"],
        }
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Unable to register active trade subscriptions") from exc


@router.get("/market-data-status")
def terminal_market_data_status() -> dict[str, Any]:
    """Diagnose live subscriptions for active Terminal trades; no database writes."""
    market = live_market_data.status()
    subscribed = set(market.get("subscribed_tokens", []))
    quotes = live_quotes.snapshot()
    rows = []
    for trade in trade_terminal.list_trades():
        if str(trade.get("status", "OPEN")).upper() in {"CLOSED", "CANCELLED", "REJECTED", "EXPIRED"}:
            continue
        token_value = trade.get("instrument_token")
        token = int(token_value) if token_value else None
        quote = quotes.get(token) if token else None
        rows.append({
            "trade_id": trade.get("trade_id"),
            "symbol": trade.get("instrument_symbol"),
            "exchange": trade.get("exchange") or "NFO",
            "status": trade.get("status", "OPEN"),
            "instrument_token": token,
            "subscription_registered": token in subscribed if token else False,
            "subscription_mode": next(
                (item.get("mode") for item in market.get("subscriptions", [])
                 if token and item.get("instrument_token") == token), None
            ),
            "quote_available": bool(quote),
            "last_price": quote.get("last_price") if quote else None,
            "quote_received_at": quote.get("received_at") if quote else None,
            "diagnostic": (
                "INSTRUMENT_NOT_RESOLVED" if not token else
                "SUBSCRIBED_WAITING_FOR_QUOTE" if token in subscribed and not quote else
                "LIVE_QUOTE_AVAILABLE" if quote else
                "TOKEN_NOT_REGISTERED"
            ),
        })
    return {"websocket": market, "active_terminal_trades": rows, "active_count": len(rows)}
