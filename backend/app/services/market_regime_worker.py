"""APIPLATFORM option-chain market-regime and consolidation detector.

This worker deliberately uses the existing shared APIPLATFORM client. It does not
create a second login/session and does not place or manage trades.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
from datetime import date, datetime, time, timedelta
from statistics import median
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import text

from app.db.session import get_engine
from app.providers.apiplatform.registry import get_apiplatform_client

logger = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")
POLL_SECONDS = 60
LOOKBACK_MINUTES = 15
MIN_SAMPLES = 5
SYMBOLS = ("NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "SENSEX", "BANKEX")
MYSQL_LOCK_NAME = "trading_platform_apiplatform_market_regime"


def _num(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(str(value).replace(",", "").replace("%", "").strip())
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def ensure_schema() -> None:
    """Create the append-only intraday snapshot table if it does not exist."""
    with get_engine().begin() as connection:
        connection.execute(text("""
            CREATE TABLE IF NOT EXISTS market_regime_snapshots (
                id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
                symbol VARCHAR(30) NOT NULL,
                expiry DATE NOT NULL,
                observed_at DATETIME(3) NOT NULL,
                spot_price DECIMAL(18,6) NOT NULL,
                support_strike DECIMAL(18,6) NULL,
                resistance_strike DECIMAL(18,6) NULL,
                support_oi BIGINT NULL,
                resistance_oi BIGINT NULL,
                put_oi_total BIGINT NOT NULL DEFAULT 0,
                call_oi_total BIGINT NOT NULL DEFAULT 0,
                window_strikes INT NOT NULL DEFAULT 11,
                analysis JSON NOT NULL,
                KEY idx_market_regime_symbol_time (symbol, observed_at),
                KEY idx_market_regime_observed_at (observed_at)
            ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """))


def _resolve_option_metadata(symbol: str) -> tuple[str, int, date] | None:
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
    expiry_date = row["expiry"]
    expiry_text = expiry_date.strftime("%d-%m-%Y") if hasattr(expiry_date, "strftime") else str(expiry_date)
    if not isinstance(expiry_date, date):
        expiry_date = date.fromisoformat(str(expiry_date)[:10])
    return expiry_text, max(1, int(row["lot_size"] or 1)), expiry_date


def _field(row: dict[str, Any], *names: str) -> float | None:
    for name in names:
        value = _num(row.get(name))
        if value is not None:
            return value
    return None


def _chain_metrics(payload: dict[str, Any]) -> dict[str, Any] | None:
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    spot = _num(data.get("Price_S"))
    rows = data.get("OptionChain")
    if spot is None or spot <= 0 or not isinstance(rows, list):
        return None

    clean: list[dict[str, float]] = []
    for raw in rows:
        if not isinstance(raw, dict):
            continue
        strike = _field(raw, "strike", "Strike", "STRIKE")
        call_oi = _field(raw, "callOI", "CallOI", "call_oi", "CE_OI", "ce_oi")
        put_oi = _field(raw, "putOI", "PutOI", "put_oi", "PE_OI", "pe_oi")
        if strike is None:
            continue
        clean.append({
            "strike": strike,
            "call_oi": max(0.0, call_oi or 0.0),
            "put_oi": max(0.0, put_oi or 0.0),
        })
    if not clean:
        return None
    clean.sort(key=lambda item: item["strike"])
    below = [item for item in clean if item["strike"] <= spot]
    above = [item for item in clean if item["strike"] >= spot]
    support_pool = below or clean
    resistance_pool = above or clean
    support = max(support_pool, key=lambda item: item["put_oi"])
    resistance = max(resistance_pool, key=lambda item: item["call_oi"])
    # Compare a symmetric, bounded ATM window; distant strikes should not
    # dominate the balance calculation.
    atm_index = min(range(len(clean)), key=lambda i: abs(clean[i]["strike"] - spot))
    window = clean[max(0, atm_index - 5): min(len(clean), atm_index + 6)]
    call_total = sum(item["call_oi"] for item in window)
    put_total = sum(item["put_oi"] for item in window)
    return {
        "spot_price": spot,
        "support_strike": support["strike"],
        "resistance_strike": resistance["strike"],
        "support_oi": int(support["put_oi"]),
        "resistance_oi": int(resistance["call_oi"]),
        "put_oi_total": int(put_total),
        "call_oi_total": int(call_total),
        "chain_rows": len(clean),
        "window_strikes": len(window),
        "atm_strike": clean[atm_index]["strike"],
    }


def _analyze_history(history: list[dict[str, Any]]) -> dict[str, Any]:
    """Score consolidation using price compression and persistent OI walls.

    A result is withheld until at least five observations span ten minutes.
    No unverified change-in-OI or IV fields are assumed.
    """
    if not history:
        return {"regime": "INSUFFICIENT_DATA", "score": None, "confidence": "LOW",
                "reason": "No APIPLATFORM option-chain snapshots are available."}
    rows = sorted(history, key=lambda item: item["observed_at"])
    first_time = rows[0]["observed_at"]
    last_time = rows[-1]["observed_at"]
    if isinstance(first_time, str):
        first_time = datetime.fromisoformat(first_time)
    if isinstance(last_time, str):
        last_time = datetime.fromisoformat(last_time)
    coverage = max(0.0, (last_time - first_time).total_seconds() / 60)
    if len(rows) < MIN_SAMPLES or coverage < 10:
        return {
            "regime": "INSUFFICIENT_DATA", "score": None, "confidence": "LOW",
            "sample_count": len(rows), "coverage_minutes": round(coverage, 1),
            "reason": "Waiting for at least five snapshots spanning ten minutes.",
        }

    spots = [_num(item.get("spot_price")) for item in rows]
    spots = [value for value in spots if value is not None and value > 0]
    if len(spots) < MIN_SAMPLES:
        return {"regime": "INSUFFICIENT_DATA", "score": None, "confidence": "LOW",
                "reason": "Not enough valid underlying prices."}
    range_pct = (max(spots) - min(spots)) / median(spots) * 100
    net_move_pct = (spots[-1] - spots[0]) / spots[0] * 100

    support_levels = [_num(item.get("support_strike")) for item in rows]
    resistance_levels = [_num(item.get("resistance_strike")) for item in rows]
    support_levels = [v for v in support_levels if v is not None]
    resistance_levels = [v for v in resistance_levels if v is not None]
    support_stability = max(support_levels.count(v) for v in set(support_levels)) / len(support_levels)
    resistance_stability = max(resistance_levels.count(v) for v in set(resistance_levels)) / len(resistance_levels)
    wall_stability = (support_stability + resistance_stability) / 2

    latest = rows[-1]
    call_total = _num(latest.get("call_oi_total")) or 0
    put_total = _num(latest.get("put_oi_total")) or 0
    oi_ratio = put_total / call_total if call_total > 0 else None

    range_score = 40 if range_pct <= 0.20 else 32 if range_pct <= 0.35 else 20 if range_pct <= 0.55 else 0
    stability_score = round(25 * wall_stability)
    balance_score = 15 if oi_ratio is not None and 0.70 <= oi_ratio <= 1.43 else (
        8 if oi_ratio is not None and 0.50 <= oi_ratio <= 2.00 else 0
    )
    support_oi = _num(latest.get("support_oi")) or 0
    resistance_oi = _num(latest.get("resistance_oi")) or 0
    window_strikes = max(1.0, _num(latest.get("window_strikes")) or 11.0)
    # Compare each dominant wall with average OI per strike in the same ATM window.
    support_strength = support_oi / max(1.0, put_total / window_strikes)
    resistance_strength = resistance_oi / max(1.0, call_total / window_strikes)
    strength_score = (10 if support_strength >= 1.25 else 0) + (10 if resistance_strength >= 1.25 else 0)
    score = min(100, range_score + stability_score + balance_score + strength_score)

    support = _num(latest.get("support_strike"))
    resistance = _num(latest.get("resistance_strike"))
    to_support_pct = ((spots[-1] - support) / spots[-1] * 100) if support and spots[-1] else None
    to_resistance_pct = ((resistance - spots[-1]) / spots[-1] * 100) if resistance and spots[-1] else None

    regime = "CONSOLIDATING" if score >= 65 else (
        "DIRECTIONAL_UP" if net_move_pct >= 0.35 else
        "DIRECTIONAL_DOWN" if net_move_pct <= -0.35 else "MIXED"
    )
    breakout_risk = "LOW"
    breakout_side = None
    if to_resistance_pct is not None and 0 <= to_resistance_pct <= 0.25:
        breakout_side = "UPSIDE"
        if resistance_strength < 1.0 or range_pct > 0.35:
            breakout_risk = "HIGH"
        else:
            breakout_risk = "ELEVATED"
    elif to_support_pct is not None and 0 <= to_support_pct <= 0.25:
        breakout_side = "DOWNSIDE"
        if support_strength < 1.0 or range_pct > 0.35:
            breakout_risk = "HIGH"
        else:
            breakout_risk = "ELEVATED"

    return {
        "regime": regime,
        "score": score,
        "confidence": "MEDIUM" if len(rows) >= 10 and coverage >= 14 else "LOW",
        "sample_count": len(rows),
        "coverage_minutes": round(coverage, 1),
        "spot_range_percent": round(range_pct, 4),
        "net_move_percent": round(net_move_pct, 4),
        "oi_balance_ratio_put_call": round(oi_ratio, 3) if oi_ratio is not None else None,
        "support_stability": round(support_stability, 3),
        "resistance_stability": round(resistance_stability, 3),
        "support_strength": round(support_strength, 3),
        "resistance_strength": round(resistance_strength, 3),
        "support": support,
        "resistance": resistance,
        "distance_to_support_percent": round(to_support_pct, 3) if to_support_pct is not None else None,
        "distance_to_resistance_percent": round(to_resistance_pct, 3) if to_resistance_pct is not None else None,
        "breakout_risk": breakout_risk,
        "breakout_side": breakout_side,
        "reason": (
            "Price compression and persistent option-chain OI walls support a range-bound regime."
            if regime == "CONSOLIDATING" else
            "Underlying price movement is directional; option-chain evidence does not confirm consolidation."
            if regime.startswith("DIRECTIONAL") else
            "Current option-chain evidence is mixed; wait for more confirmation."
        ),
        "method": "APIPLATFORM_PRICE_OI_WALLS_V1",
    }


def capture_symbol(symbol: str) -> dict[str, Any]:
    metadata = _resolve_option_metadata(symbol)
    if not metadata:
        return {"symbol": symbol, "saved": False, "reason": "No active Kite expiry/lot-size mapping."}
    expiry_text, lot_size, expiry_date = metadata
    payload = get_apiplatform_client().fetch_option_chain(symbol, expiry_text, lot_size)
    metrics = _chain_metrics(payload)
    if not metrics:
        return {"symbol": symbol, "saved": False, "reason": "APIPLATFORM response has no valid Price_S/OptionChain."}

    observed = datetime.now(IST)
    observed_db = observed.replace(tzinfo=None)
    with get_engine().connect() as connection:
        connection.execute(text("""
            INSERT INTO market_regime_snapshots
                (symbol, expiry, observed_at, spot_price, support_strike, resistance_strike,
                 support_oi, resistance_oi, put_oi_total, call_oi_total, window_strikes, analysis)
            VALUES
                (:symbol, :expiry, :observed_at, :spot_price, :support_strike, :resistance_strike,
                 :support_oi, :resistance_oi, :put_oi_total, :call_oi_total, :window_strikes, '{}')
        """), {"symbol": symbol, "expiry": expiry_date, "observed_at": observed_db, **metrics})
        connection.commit()
        history_rows = connection.execute(text("""
            SELECT observed_at, spot_price, support_strike, resistance_strike,
                   support_oi, resistance_oi, put_oi_total, call_oi_total, window_strikes
            FROM market_regime_snapshots
            WHERE symbol = :symbol AND observed_at >= :cutoff
            ORDER BY observed_at ASC
        """), {"symbol": symbol, "cutoff": observed_db - timedelta(minutes=LOOKBACK_MINUTES)}).mappings().all()
        history = [dict(row) for row in history_rows]

    analysis = _analyze_history(history)
    analysis.update({
        "symbol": symbol,
        "expiry": expiry_text,
        "spot_price": metrics["spot_price"],
        "observed_at": observed.isoformat(),
        "support_oi": metrics["support_oi"],
        "resistance_oi": metrics["resistance_oi"],
        "window_strikes": metrics["window_strikes"],
        "chain_rows": metrics["chain_rows"],
    })
    with get_engine().begin() as connection:
        connection.execute(text("""
            UPDATE market_regime_snapshots
            SET analysis = :analysis
            WHERE symbol = :symbol AND observed_at = :observed_at
        """), {"analysis": json.dumps(analysis), "symbol": symbol, "observed_at": observed_db})
        # Retain two weeks of intraday observations.
        connection.execute(text("""
            DELETE FROM market_regime_snapshots
            WHERE symbol = :symbol AND observed_at < :cutoff
        """), {"symbol": symbol, "cutoff": observed_db - timedelta(days=14)})
    return {"symbol": symbol, "saved": True, **analysis}


def get_latest(symbol: str | None = None) -> dict[str, Any]:
    with get_engine().connect() as connection:
        if symbol:
            rows = connection.execute(text("""
                SELECT analysis FROM market_regime_snapshots
                WHERE symbol = :symbol ORDER BY observed_at DESC LIMIT 1
            """), {"symbol": symbol.upper()}).mappings().all()
        else:
            rows = connection.execute(text("""
                SELECT s.analysis
                FROM market_regime_snapshots s
                INNER JOIN (
                    SELECT symbol, MAX(observed_at) AS latest_at
                    FROM market_regime_snapshots GROUP BY symbol
                ) latest ON latest.symbol = s.symbol AND latest.latest_at = s.observed_at
                ORDER BY s.symbol
            """)).mappings().all()
    results = []
    for row in rows:
        try:
            value = row["analysis"]
            results.append(json.loads(value) if isinstance(value, str) else value)
        except (TypeError, ValueError):
            continue
    return {"results": results, "count": len(results), "source": "APIPLATFORM"}


def _market_open(now: datetime) -> bool:
    local = now.astimezone(IST)
    return local.weekday() < 5 and time(9, 15) <= local.time() <= time(15, 30)


async def run_scheduler() -> None:
    """Poll supported index option chains during NSE/BSE regular market hours."""
    ensure_schema()
    logger.info("APIPLATFORM market-regime worker started; polling every %ss", POLL_SECONDS)
    while True:
        try:
            now = datetime.now(IST)
            if _market_open(now):
                for symbol in SYMBOLS:
                    try:
                        result = await asyncio.to_thread(capture_symbol, symbol)
                        logger.info("Market-regime snapshot: %s", result)
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        logger.exception("Market-regime capture failed for %s", symbol)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Market-regime worker cycle failed")
        await asyncio.sleep(POLL_SECONDS)
