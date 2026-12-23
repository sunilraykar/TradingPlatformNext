"""Persist daily gross realised Kite P&L for the calendar heatmap.

Kite's positions API exposes today's realised P&L, not historical daily P&L.
This service captures the day book while the market is open and stores one
account/day aggregate. Historical dates before capture began remain unavailable
unless imported from a broker back-office report in a future enhancement.
"""
import asyncio
import logging
from datetime import datetime, time
from zoneinfo import ZoneInfo

from sqlalchemy import text

from app.db.session import get_engine
from app.providers.kite.client import KiteProviderError
from app.providers.kite.registry import get_kite_provider

logger = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")



def _merge_daily_rows(snapshot_rows: list[dict], terminal_rows: list[dict]) -> list[dict]:
    """Merge Kite daily snapshots with terminal tradebook history.

    Terminal tradebook values take precedence for dates represented there;
    otherwise retain the captured Kite positions snapshot.
    """
    merged: dict[str, dict] = {}

    def date_key(row: dict) -> str:
        value = row.get("trade_date", row.get("date"))
        return value.isoformat() if hasattr(value, "isoformat") else str(value)

    for row in snapshot_rows:
        key = date_key(row)
        merged[key] = {
            "date": key,
            "gross_realized_pnl": float(row.get("gross_realized_pnl") or 0),
            "realized_instruments": int(row.get("realized_instruments") or 0),
            "captured_at": row.get("captured_at").isoformat()
                if hasattr(row.get("captured_at"), "isoformat") else row.get("captured_at"),
            "source": "KITE_POSITIONS",
        }

    for row in terminal_rows:
        key = date_key(row)
        # The live Kite positions snapshot is authoritative for a date it
        # captured. Terminal history fills dates absent from that snapshot.
        if key in merged:
            continue
        merged[key] = {
            "date": key,
            "gross_realized_pnl": float(row.get("gross_realized_pnl") or 0),
            "realized_instruments": int(row.get("realized_instruments") or 0),
            "captured_at": row.get("captured_at").isoformat()
                if hasattr(row.get("captured_at"), "isoformat") else row.get("captured_at"),
            "source": "KITE_TERMINAL_TRADEBOOK",
        }

    return [merged[key] for key in sorted(merged)]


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
    return str(value) if value else None


def get_pnl_calendar(year: int, account_id: str | None = None) -> dict:
    ensure_pnl_calendar_schema()
    account_id = account_id or latest_account_id()
    if not account_id:
        return {
            "year": year,
            "broker": "ZERODHA KITE",
            "basis": "GROSS_REALISED",
            "daily": [],
            "message": "Daily P&L capture will begin after Kite is connected.",
        }

    with get_engine().connect() as connection:
        rows = connection.execute(text("""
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

    with get_engine().connect() as connection:
        terminal_rows = connection.execute(text("""
            SELECT
                DATE(JSON_UNQUOTE(JSON_EXTRACT(payload, '$.closed_at'))) AS trade_date,
                SUM(CAST(JSON_UNQUOTE(JSON_EXTRACT(payload, '$.gross_realized_pnl')) AS DECIMAL(18, 2))) AS gross_realized_pnl,
                COUNT(DISTINCT instrument_symbol) AS realized_instruments,
                MAX(updated_at) AS captured_at
            FROM trade_records
            WHERE status = 'CLOSED'
              AND JSON_EXTRACT(payload, '$.closed_at') IS NOT NULL
              AND JSON_EXTRACT(payload, '$.gross_realized_pnl') IS NOT NULL
              AND YEAR(DATE(JSON_UNQUOTE(JSON_EXTRACT(payload, '$.closed_at')))) = :year
            GROUP BY DATE(JSON_UNQUOTE(JSON_EXTRACT(payload, '$.closed_at')))
            ORDER BY trade_date
        """), {"year": year}).mappings().all()

    daily = _merge_daily_rows(rows, terminal_rows)
    return {
        "year": year,
        "broker": "ZERODHA KITE",
        "basis": "GROSS_REALISED",
        "daily": daily,
        "message": None if daily else "No captured daily P&L is available for this year yet.",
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
