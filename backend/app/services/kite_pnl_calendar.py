"""Persist daily gross realised Kite P&L for the calendar heatmap.

The live daily value comes from Kite's day positions. Historical values are
recovered from the TradingPlatform's durable Kite tradebook exit events when
those events were recorded. Kite's live tradebook endpoint is day-scoped, so
it cannot independently recreate older days after the broker's day book rolls
over.
"""
import asyncio
import logging
from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.db.session import get_engine
from app.providers.kite.client import KiteProviderError
from app.providers.kite.registry import get_kite_provider

logger = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")


def ensure_pnl_calendar_schema() -> None:
    with get_engine().begin() as connection:
        connection.execute(text("""
            CREATE TABLE IF NOT EXISTS kite_daily_realized_pnl (
                account_id VARCHAR(64) NOT NULL,
                trade_date DATE NOT NULL,
                gross_realized_pnl DECIMAL(18, 2) NOT NULL DEFAULT 0,
                realized_instruments INT UNSIGNED NOT NULL DEFAULT 0,
                captured_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
                    ON UPDATE CURRENT_TIMESTAMP(6),
                PRIMARY KEY (account_id, trade_date),
                KEY ix_kite_daily_pnl_date (trade_date)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci
        """))


def capture_today_pnl() -> str | None:
    """Capture today's realised P&L from Kite day positions; return account ID."""
    try:
        provider = get_kite_provider()
        profile = provider.profile()
        positions = provider.positions()
    except (ValueError, KiteProviderError):
        return None

    account_id = str(profile.get("user_id") or "").strip()
    if not account_id:
        return None

    day_positions = positions.get("day", []) if isinstance(positions, dict) else []
    if not isinstance(day_positions, list):
        day_positions = []

    gross_realized = 0.0
    realized_instruments = 0
    for position in day_positions:
        if not isinstance(position, dict):
            continue
        raw = position.get("realised", position.get("realized", 0))
        try:
            value = float(raw or 0)
        except (TypeError, ValueError):
            value = 0.0
        gross_realized += value
        if value != 0:
            realized_instruments += 1

    trade_date = datetime.now(IST).date()
    ensure_pnl_calendar_schema()
    with get_engine().begin() as connection:
        connection.execute(text("""
            INSERT INTO kite_daily_realized_pnl
                (account_id, trade_date, gross_realized_pnl, realized_instruments)
            VALUES
                (:account_id, :trade_date, :gross_realized_pnl, :realized_instruments)
            ON DUPLICATE KEY UPDATE
                gross_realized_pnl = VALUES(gross_realized_pnl),
                realized_instruments = VALUES(realized_instruments),
                captured_at = CURRENT_TIMESTAMP(6)
        """), {
            "account_id": account_id,
            "trade_date": trade_date,
            "gross_realized_pnl": round(gross_realized, 2),
            "realized_instruments": realized_instruments,
        })
    return account_id


def latest_account_id() -> str | None:
    ensure_pnl_calendar_schema()
    with get_engine().connect() as connection:
        value = connection.execute(text("""
            SELECT account_id
            FROM kite_daily_realized_pnl
            ORDER BY captured_at DESC
            LIMIT 1
        """)).scalar_one_or_none()
    if value:
        return str(value)

    # The terminal may have durable Kite fill events even when the daily
    # snapshot table has not yet received its first row.
    try:
        with get_engine().connect() as connection:
            value = connection.execute(text("""
                SELECT account_id
                FROM notification_events
                WHERE source = 'KITE_TRADE_BOOK'
                  AND account_id IS NOT NULL
                ORDER BY occurred_at DESC
                LIMIT 1
            """)).scalar_one_or_none()
    except SQLAlchemyError:
        logger.debug("No persisted Kite tradebook account could be resolved", exc_info=True)
        return None
    return str(value) if value else None


def _terminal_tradebook_history(account_id: str, year: int) -> list[dict]:
    """Aggregate previously persisted terminal exit events by IST trade date."""
    start_utc = datetime(year, 1, 1, tzinfo=IST).astimezone(UTC).replace(tzinfo=None)
    end_utc = datetime(year + 1, 1, 1, tzinfo=IST).astimezone(UTC).replace(tzinfo=None)
    try:
        with get_engine().connect() as connection:
            rows = connection.execute(text("""
                SELECT
                    DATE(DATE_ADD(occurred_at, INTERVAL 330 MINUTE)) AS trade_date,
                    ROUND(SUM(
                        CAST(JSON_UNQUOTE(JSON_EXTRACT(payload, '$.realized_pnl')) AS DECIMAL(18, 2))
                    ), 2) AS gross_realized_pnl,
                    COUNT(DISTINCT CASE
                        WHEN CAST(JSON_UNQUOTE(JSON_EXTRACT(payload, '$.realized_pnl')) AS DECIMAL(18, 2)) <> 0
                        THEN JSON_UNQUOTE(JSON_EXTRACT(payload, '$.symbol'))
                    END) AS realized_instruments,
                    MAX(created_at) AS captured_at
                FROM notification_events
                WHERE account_id = :account_id
                  AND source = 'KITE_TRADE_BOOK'
                  AND event_type = 'LIVE_TRADE_EXIT'
                  AND occurred_at >= :start_utc
                  AND occurred_at < :end_utc
                  AND JSON_TYPE(JSON_EXTRACT(payload, '$.realized_pnl'))
                      IN ('INTEGER', 'DOUBLE', 'DECIMAL')
                GROUP BY DATE(DATE_ADD(occurred_at, INTERVAL 330 MINUTE))
                ORDER BY trade_date
            """), {
                "account_id": account_id,
                "start_utc": start_utc,
                "end_utc": end_utc,
            }).mappings().all()
    except SQLAlchemyError:
        # Keep the calendar available if the optional notification event store
        # is absent in a local/dev-safe database.
        logger.exception("Unable to read persisted Kite tradebook history")
        return []
    return [dict(row) for row in rows]


def _date_text(value) -> str:
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def _merge_daily_rows(snapshot_rows, terminal_rows) -> list[dict]:
    """Prefer direct Kite day-position snapshots; fill gaps from terminal events."""
    daily: dict[str, dict] = {}
    for row in snapshot_rows:
        day = _date_text(row["trade_date"])
        daily[day] = {
            "date": day,
            "gross_realized_pnl": float(row["gross_realized_pnl"] or 0),
            "realized_instruments": int(row["realized_instruments"] or 0),
            "captured_at": row["captured_at"].isoformat() if row["captured_at"] else None,
            "source": "KITE_POSITIONS",
        }

    for row in terminal_rows:
        day = _date_text(row["trade_date"])
        if day in daily:
            continue
        captured_at = row["captured_at"]
        daily[day] = {
            "date": day,
            "gross_realized_pnl": float(row["gross_realized_pnl"] or 0),
            "realized_instruments": int(row["realized_instruments"] or 0),
            "captured_at": captured_at.isoformat() if captured_at else None,
            "source": "KITE_TERMINAL_TRADEBOOK",
        }
    return [daily[day] for day in sorted(daily)]


def get_pnl_calendar(year: int, account_id: str | None = None) -> dict:
    ensure_pnl_calendar_schema()
    account_id = account_id or latest_account_id()
    if not account_id:
        return {
            "year": year,
            "broker": "ZERODHA KITE",
            "basis": "GROSS_REALISED",
            "daily": [],
            "message": "No persisted Kite account history is available yet.",
        }

    with get_engine().connect() as connection:
        snapshot_rows = connection.execute(text("""
            SELECT trade_date, gross_realized_pnl, realized_instruments, captured_at
            FROM kite_daily_realized_pnl
            WHERE account_id = :account_id
              AND trade_date >= :start_date
              AND trade_date < :end_date
            ORDER BY trade_date
        """), {
            "account_id": account_id,
            "start_date": f"{year}-01-01",
            "end_date": f"{year + 1}-01-01",
        }).mappings().all()

    terminal_rows = _terminal_tradebook_history(account_id, year)
    daily = _merge_daily_rows(snapshot_rows, terminal_rows)
    return {
        "year": year,
        "broker": "ZERODHA KITE",
        "basis": "GROSS_REALISED",
        "daily": daily,
        "message": None if daily else (
            "No daily Kite P&L snapshots or persisted terminal exit events are available for this year."
        ),
    }


async def run_pnl_calendar_scheduler() -> None:
    """Capture day-position realised P&L periodically during the NSE session."""
    ensure_pnl_calendar_schema()
    while True:
        now = datetime.now(IST)
        if now.weekday() < 5 and time(9, 0) <= now.time().replace(tzinfo=None) <= time(16, 0):
            try:
                capture_today_pnl()
            except Exception:
                logger.exception("Unable to capture today's Kite realised P&L")
        await asyncio.sleep(60)
