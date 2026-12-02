"""Configurable AutoTrender worker for fresh PAPER and REAL option entries.

PAPER trades use the canonical simulator. REAL entries are submitted to Kite
through the durable order-intent and broker-reconciliation service.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time as monotonic_time
from datetime import UTC, datetime, time
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.db.session import get_engine
from app.providers.autotrender.auth import AutoTrenderAuth
from app.providers.kite.client import KiteProviderError
from app.providers.kite.registry import get_kite_provider
from app.services import trade_terminal
from app.services.autotrender_signal_evaluator import Evaluation, evaluate_signal
from app.services.notification_events import record_autotrender_signal
from app.services.option_contract_selector import select_atm_contract

logger = logging.getLogger(__name__)
IST = ZoneInfo("Asia/Kolkata")
DEFAULT_POLL_SECONDS = 5
MIN_POLL_SECONDS = 1
MAX_POLL_SECONDS = 3600
DEFAULT_MAX_SIGNAL_AGE_SECONDS = 300
MAX_FUTURE_CLOCK_SKEW_SECONDS = 30
SIGNAL_TIMESTAMP_FIELDS = ("timestamp", "time", "datetime", "dateTime", "created_at", "createdAt", "updated_at", "updatedAt", "candle_time", "candleTime", "ts")
DEFAULT_INDICES = ("NIFTY", "BANKNIFTY", "FINNIFTY", "SENSEX")
INDEX_CATEGORIES = {
    "NIFTY": "Nifty",
    "BANKNIFTY": "BankNifty",
    "FINNIFTY": "FinNifty",
    "MIDCPNIFTY": "MidcpNifty",
    "SENSEX": "Sensex",
    "BANKEX": "Bankex",
}
_INDEX_SETTING_NAMES = {
    "NIFTY": ("NIFTY", "Nifty"),
    "BANKNIFTY": ("BANKNIFTY", "BankNifty"),
    "FINNIFTY": ("FINNIFTY", "FinNifty"),
    "MIDCPNIFTY": ("MIDCPNIFTY", "MidcpNifty"),
    "SENSEX": ("SENSEX", "Sensex"),
    "BANKEX": ("BANKEX", "Bankex"),
}
_AUTH: AutoTrenderAuth | None = None
_LAST_CYCLE: dict[str, Any] = {"state": "not_started", "last_cycle_at": None, "indices": {}, "poll_interval_seconds": DEFAULT_POLL_SECONDS}
_LAST_SIGNAL_BY_INDEX: dict[str, str] = {}
# Per-index circuit breaker: upstream outages must not be hammered every cycle.
_UPSTREAM_FAILURES: dict[str, int] = {}
_UPSTREAM_RETRY_AT: dict[str, float] = {}
_UPSTREAM_COOLDOWN_SECONDS = (60, 120, 300)

_ENTRY_CONDITION_LOG_TABLE_READY = False


def configure_auth(auth: AutoTrenderAuth) -> None:
    """Inject the FastAPI-owned AutoTrender auth instance into the worker.

    The worker must never construct its own auth provider: API routes, caches,
    snapshots, and background jobs all share the same cookie/session lifecycle.
    """
    global _AUTH
    if auth is None:
        raise ValueError("autotrender_shared_auth_required")
    if _AUTH is not None and _AUTH is not auth:
        logger.warning(
            "Replacing AutoTrender worker auth reference; old_instance_id=%s new_instance_id=%s",
            getattr(_AUTH, "_instance_id", "unknown"),
            getattr(auth, "_instance_id", "unknown"),
        )
    _AUTH = auth
    logger.info(
        "AutoTrender worker configured with shared auth instance_id=%s",
        getattr(auth, "_instance_id", "unknown"),
    )


def _log_entry_condition(
    *,
    index: str | None,
    state: str,
    reason: str,
    signal_timestamp: str | None = None,
    direction: str | None = None,
    signal_row: dict[str, Any] | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    """Persist every failed/skipped automatic-entry decision in MySQL.

    Logging is deliberately best-effort: a logging failure must never stop the
    signal worker from evaluating other indices or creating an otherwise valid trade.
    """
    global _ENTRY_CONDITION_LOG_TABLE_READY
    try:
        engine = get_engine()
        with engine.begin() as connection:
            if not _ENTRY_CONDITION_LOG_TABLE_READY:
                connection.execute(text("""
                    CREATE TABLE IF NOT EXISTS trade_entry_condition_logs (
                        id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
                        occurred_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
                        source VARCHAR(40) NOT NULL DEFAULT 'AUTOTRENDER',
                        underlying VARCHAR(40) NULL,
                        state VARCHAR(40) NOT NULL,
                        reason VARCHAR(255) NOT NULL,
                        signal_timestamp VARCHAR(80) NULL,
                        direction VARCHAR(20) NULL,
                        signal_data LONGTEXT NULL,
                        details LONGTEXT NULL,
                        INDEX idx_entry_condition_occurred_at (occurred_at),
                        INDEX idx_entry_condition_underlying_time (underlying, occurred_at),
                        INDEX idx_entry_condition_reason (reason)
                    ) ENGINE=InnoDB
                """))
                _ENTRY_CONDITION_LOG_TABLE_READY = True
            connection.execute(text("""
                INSERT INTO trade_entry_condition_logs
                    (source, underlying, state, reason, signal_timestamp, direction, signal_data, details)
                VALUES
                    ('AUTOTRENDER', :underlying, :state, :reason, :signal_timestamp,
                     :direction, :signal_data, :details)
            """), {
                "underlying": index,
                "state": str(state)[:40],
                "reason": str(reason)[:255],
                "signal_timestamp": signal_timestamp,
                "direction": direction,
                "signal_data": json.dumps(signal_row, default=str, separators=(",", ":")) if signal_row is not None else None,
                "details": json.dumps(details, default=str, separators=(",", ":")) if details is not None else None,
            })
    except Exception:
        logger.exception("Could not persist failed entry condition index=%s state=%s reason=%s", index, state, reason)




def _decode(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return value
    return value


def _read_settings() -> dict[str, Any]:
    """Read the existing UI settings; retain documented defaults for unset keys."""
    keys = (
        "autoTrenderDashboardIndices",
        "callPutStrengthDiff",
        "callPcr",
        "putPcr",
        "vwapPriceDifferenceBuffer",
        "autoTrenderEntryStartTime",
        "autoTrenderEntryEndTime",
        "autoTrenderWorkerIntervalSeconds",
        "autoTrenderMaxSignalAgeSeconds",
        "targetFallbackPercent",
        "executionMode",
    )
    defaults: dict[str, Any] = {
        "autoTrenderDashboardIndices": {
            "Nifty": True,
            "BankNifty": True,
            "FinNifty": True,
            "Sensex": True,
        },
        "callPutStrengthDiff": 10.0,
        "callPcr": 1.0,
        "putPcr": 1.0,
        "vwapPriceDifferenceBuffer": 0.1,
        "autoTrenderEntryStartTime": "10:00",
        "autoTrenderEntryEndTime": "15:25",
        "autoTrenderMaxSignalAgeSeconds": DEFAULT_MAX_SIGNAL_AGE_SECONDS,
        "targetFallbackPercent": 1.0,
        "executionMode": "PAPER",
        "autoTrenderWorkerIntervalSeconds": DEFAULT_POLL_SECONDS,
    }
    try:
        with get_engine().connect() as connection:
            rows = connection.execute(
                text(
                    "SELECT setting_key, setting_value FROM app_settings "
                    "WHERE setting_key IN (" + ",".join(f":key{i}" for i in range(len(keys))) + ")"
                ),
                {f"key{i}": "ui." + key for i, key in enumerate(keys)},
            ).mappings().all()
    except SQLAlchemyError:
        logger.exception("AutoTrender worker cannot read app settings; skipping this cycle")
        raise

    settings = dict(defaults)
    for row in rows:
        key = str(row["setting_key"])[3:]
        settings[key] = _decode(row["setting_value"])
    return settings


def _poll_interval_seconds(value: Any) -> int:
    """Normalize the saved worker interval to a safe 1-second–1-hour range."""
    try:
        interval = int(float(value))
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_POLL_SECONDS
    return max(MIN_POLL_SECONDS, min(MAX_POLL_SECONDS, interval))


def _max_signal_age_seconds(value: Any) -> int:
    """Validate signal age separately from the worker polling interval."""
    try:
        age = int(float(value))
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_MAX_SIGNAL_AGE_SECONDS
    return max(1, min(3600, age))


def enabled_indices(value: Any) -> list[str]:
    """Normalize the saved AutoTrender dashboard index map/list."""
    if isinstance(value, dict):
        enabled = []
        for index, aliases in _INDEX_SETTING_NAMES.items():
            if any(alias in value and value[alias] is True for alias in aliases):
                enabled.append(index)
        return enabled
    if isinstance(value, (list, tuple, set)):
        allowed = set(INDEX_CATEGORIES)
        return list(dict.fromkeys(str(item).strip().upper() for item in value if str(item).strip().upper() in allowed))
    return list(DEFAULT_INDICES)


def latest_intraday_row(payload: Any) -> dict[str, Any] | None:
    """Select the chronologically latest row from supported AutoTrender envelopes."""
    if isinstance(payload, list):
        rows = [item for item in payload if isinstance(item, dict)]
        if not rows:
            return None
        # Do not assume provider rows are sorted. Prefer the newest parseable
        # source timestamp/time; preserve last-row fallback only if none parse.
        ranked = [(parse_signal_timestamp(row), i, row) for i, row in enumerate(rows)]
        parseable = [item for item in ranked if item[0] is not None]
        return max(parseable, key=lambda item: (item[0], item[1]))[2] if parseable else rows[-1]
    if not isinstance(payload, dict):
        return None

    # Recurse through known response envelopes. If multiple arrays are present,
    # choose the newest row across them rather than the first matching container.
    candidates: list[dict[str, Any]] = []
    row_fields = ("call", "callStrength", "call_strength")
    if any(field in payload for field in row_fields):
        candidates.append(payload)
    for key in ("data", "intraday", "records", "rows", "items", "result", "trend", "summary", "strength"):
        value = payload.get(key)
        if isinstance(value, (list, dict)):
            row = latest_intraday_row(value)
            if row is not None:
                candidates.append(row)
    if not candidates:
        return None
    ranked = [(parse_signal_timestamp(row), i, row) for i, row in enumerate(candidates)]
    parseable = [item for item in ranked if item[0] is not None]
    return max(parseable, key=lambda item: (item[0], item[1]))[2] if parseable else candidates[-1]

def parse_signal_timestamp(row: dict[str, Any]) -> datetime | None:
    """Parse a source timestamp; missing/unknown timestamp formats fail closed."""
    raw: Any = next((row.get(key) for key in SIGNAL_TIMESTAMP_FIELDS if row.get(key) not in (None, "")), None)
    if raw is None:
        return None
    parsed: datetime | None = None
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        try:
            epoch = float(raw)
            if epoch > 10_000_000_000:
                epoch /= 1000
            parsed = datetime.fromtimestamp(epoch, tz=UTC)
        except (ValueError, OverflowError, OSError):
            return None
    elif isinstance(raw, str):
        candidate = raw.strip()
        try:
            parsed = datetime.fromisoformat(candidate)
        except ValueError:
            # Provider intraday rows may expose only a local time such as "13:30".
            # Anchor time-only values to today's date in IST for freshness checks.
            try:
                parsed_time = time.fromisoformat(candidate)
                parsed = datetime.combine(datetime.now(IST).date(), parsed_time, tzinfo=IST)
            except ValueError:
                for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
                    try:
                        parsed = datetime.strptime(candidate, fmt)
                        break
                    except ValueError:
                        continue
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=IST)
    return parsed.astimezone(IST)


def signal_freshness(row: dict[str, Any], now: datetime, max_age_seconds: int) -> tuple[bool, str, datetime | None]:
    """Reject missing, malformed, future-dated, or over-age signal snapshots."""
    timestamp = parse_signal_timestamp(row)
    if timestamp is None:
        return False, "signal_timestamp_missing_or_invalid", None
    age = (now.astimezone(IST) - timestamp).total_seconds()
    if age < 0:
        return False, "signal_timestamp_in_future", timestamp
    if age > max_age_seconds:
        return False, "stale_signal", timestamp
    return True, "fresh_signal", timestamp


def _entry_window(now: datetime, settings: dict[str, Any]) -> tuple[bool, str]:
    if now.weekday() >= 5:
        return False, "weekend"
    try:
        start = time.fromisoformat(str(settings["autoTrenderEntryStartTime"]))
        end = time.fromisoformat(str(settings["autoTrenderEntryEndTime"]))
    except (KeyError, TypeError, ValueError):
        return False, "invalid_entry_window_settings"
    if end <= start:
        return False, "invalid_entry_window_settings"
    current = now.timetz().replace(tzinfo=None)
    if current < start or current >= end:
        return False, "outside_entry_window"
    return True, "inside_entry_window"


def _fetch_intraday(index: str) -> dict[str, Any] | None:
    """Fetch one index snapshot through the FastAPI-owned shared auth instance."""
    if _AUTH is None:
        raise RuntimeError(
            "AutoTrender worker auth is not configured; application startup must inject "
            "the shared AutoTrenderAuth instance before the scheduler starts."
        )
    response = _AUTH.get(
        "/api/derivatives/intra-day",
        params={"category": INDEX_CATEGORIES[index], "mins": 5},
        timeout=8,
    )

    # AutoTrender uses 204 when the current interval has no intraday payload.
    # This is not an outage and must not open the circuit breaker.
    if response.status_code == 204:
        logger.debug("AutoTrender has no new intraday data index=%s status=204", index)
        return None

    content_type = response.headers.get("Content-Type", "").lower()
    if not response.ok:
        excerpt = str(getattr(response, "text", "") or "").replace("\n", " ")[:180]
        logger.warning(
            "AutoTrender intraday request failed index=%s status=%s content_type=%s url=%s body=%r",
            index, response.status_code, content_type,
            getattr(response, "url", ""), excerpt,
        )
        response.raise_for_status()

    if "json" not in content_type:
        excerpt = str(getattr(response, "text", "") or "").replace("\n", " ")[:180]
        logger.warning(
            "AutoTrender intraday unavailable index=%s status=%s content_type=%s url=%s body=%r",
            index, response.status_code, content_type,
            getattr(response, "url", ""), excerpt,
        )
        raise ValueError("AutoTrender returned a non-JSON intraday response")
    payload = response.json()
    if not isinstance(payload, dict):
        raise TypeError("AutoTrender returned an unexpected intraday response")
    return payload


def _spot_price(row: dict[str, Any]) -> float | None:
    for key in ("price", "close", "ltp", "spot", "spotPrice", "indexPrice", "lastPrice"):
        value = row.get(key)
        if isinstance(value, dict):
            value = next(
                (value[field] for field in ("value", "price", "ltp", "close", "current", "number")
                 if value.get(field) not in (None, "")),
                None,
            )
        try:
            parsed = float(str(value).replace(",", "").strip())
        except (TypeError, ValueError):
            continue
        if parsed > 0:
            return parsed
    return None


def _quote_timestamp_is_fresh(value: Any, now: datetime | None = None) -> bool:
    """Require an explicit quote timestamp no older than 120 seconds and not in the future."""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return False
    if not isinstance(value, datetime):
        return False
    if value.tzinfo is None:
        value = value.replace(tzinfo=IST)
    current = now or datetime.now(IST)
    if current.tzinfo is None:
        current = current.replace(tzinfo=IST)
    age = (current.astimezone(IST) - value.astimezone(IST)).total_seconds()
    return 0 <= age <= 120


def _create_paper_trade_under_lock(index: str, direction: str, row: dict[str, Any], signal_timestamp: datetime, target_fallback_percent: float, execution_mode: str = "PAPER", entry_signal_snapshot: dict[str, Any] | None = None) -> dict[str, Any]:
    """Create a trade using the configured Trading Mode and canonical contract selector."""
    normalized_index = str(index or "").strip().upper()
    normalized_direction = str(direction or "").strip().upper()
    if normalized_direction not in {"BUY", "SELL"}:
        raise ValueError("invalid_option_signal_direction")

    # Resolve the authoritative expiry on every entry attempt. A recently saved
    # UI selection may still be reused for its strike only when its expiry agrees
    # with the current canonical resolver (prevents stale expiry-day contracts).
    canonical_selection = select_atm_contract(normalized_index, normalized_direction)
    selected = None
    with get_engine().connect() as connection:
        saved = connection.execute(
            text("SELECT setting_value FROM app_settings WHERE setting_key = :key LIMIT 1"),
            {"key": "autotrender.selected_contract." + normalized_index},
        ).scalar()
    if isinstance(saved, str):
        try:
            saved = json.loads(saved)
        except (TypeError, ValueError):
            saved = None
    if isinstance(saved, dict):
        saved_signal = str(saved.get("signal") or "").strip().upper()
        saved_index = str(saved.get("index") or "").strip().upper()
        saved_type = str(saved.get("option_type") or "").strip().upper()
        expected_type = "CE" if normalized_direction == "BUY" else "PE"
        selection_is_fresh = False
        try:
            selected_at = datetime.fromisoformat(str(saved.get("selected_at") or ""))
            if selected_at.tzinfo is None:
                selected_at = selected_at.replace(tzinfo=IST)
            age_seconds = (datetime.now(IST) - selected_at.astimezone(IST)).total_seconds()
            selection_is_fresh = 0 <= age_seconds <= 300
        except (TypeError, ValueError):
            pass
        try:
            selection_expiry_is_valid = datetime.fromisoformat(str(saved.get("expiry"))).date() >= datetime.now(IST).date()
        except (TypeError, ValueError):
            selection_expiry_is_valid = False
        if (
            saved.get("status") == "SELECTED"
            and saved_index == normalized_index
            and saved_signal == normalized_direction
            and saved_type == expected_type
            and str(saved.get("tradingsymbol") or "").upper().startswith(normalized_index)
            and saved.get("instrument_token")
            and selection_expiry_is_valid
            and str(saved.get("expiry")) == str(canonical_selection.get("expiry"))
            and selection_is_fresh
        ):
            selected = saved
    if selected is None:
        selected = canonical_selection
    if selected.get("status") != "SELECTED":
        raise ValueError("autotrender_contract_not_selected")

    instrument_token = int(selected["instrument_token"])
    tradingsymbol = str(selected["tradingsymbol"])
    exchange = str(selected["exchange"])
    option_type = str(selected["option_type"]).upper()
    spot = float(selected["spot_price"])
    expiry = str(selected["expiry"])
    strike = float(selected["strike"])

    expected_option_type = "CE" if normalized_direction == "BUY" else "PE"
    if option_type != expected_option_type:
        raise ValueError("selected_contract_option_type_mismatch")
    if not tradingsymbol.startswith(normalized_index) or not instrument_token:
        raise ValueError("selected_contract_underlying_mismatch")

    quote = get_kite_provider().quote(instrument_token)
    try:
        premium = float(quote.get("last_price"))
    except (TypeError, ValueError):
        premium = 0
    if premium <= 0:
        raise ValueError("missing_positive_live_option_premium")

    quantity = int(selected.get("lot_size") or 0)
    if quantity <= 0:
        raise ValueError("invalid_option_lot_size")
    target = round(premium * (1 + max(0.01, target_fallback_percent) / 100), 2)
    mode_setting = str(execution_mode or "PAPER").strip().upper()
    mode = {"PAPER": "PAPER", "REAL": "LIVE", "LIVE": "LIVE"}.get(mode_setting)
    if mode is None:
        raise ValueError("invalid_execution_mode_setting")
    idempotency_key = "AUTOTRENDER:" + normalized_index + ":" + signal_timestamp.isoformat()
    active = [trade for trade in trade_terminal.list_trades(mode=mode, underlying=normalized_index)
              if str(trade.get("status", "OPEN")).upper() not in {"CLOSED", "CANCELLED", "REJECTED", "EXPIRED"}
              and str(trade.get("source", "")).upper().replace("_", "") == "AUTOTRENDER"]
    if active:
        raise ValueError("active_autotrender_trade_exists_for_underlying")
    trade_payload = {
        "idempotency_key": idempotency_key, "execution_mode": mode, "source": "AUTOTRENDER",
        "strategy": "AutoTrender " + normalized_direction + " " + option_type, "underlying": normalized_index,
        "instrument_symbol": tradingsymbol, "exchange": exchange,
        "instrument_token": instrument_token,
        "direction": "BUY", "quantity": quantity, "entry_price": premium, "target": target,
        "entry_signal_snapshot": entry_signal_snapshot,
        "notes": "AutoTrender signal=" + normalized_direction + "; signal_timestamp=" + signal_timestamp.isoformat()
            + "; spot=" + str(spot) + "; option=" + option_type + "; expiry=" + expiry
            + "; strike=" + str(strike) + "; contract_selector=shared_ui_selector",
    }
    if mode == "LIVE":
        from app.services.autotrender_kite_execution import submit_entry
        return submit_entry(trade_payload)
    return trade_terminal.create_trade(trade_payload)

def _create_paper_trade(index: str, direction: str, row: dict[str, Any], signal_timestamp: datetime, target_fallback_percent: float, execution_mode: str = "PAPER", entry_signal_snapshot: dict[str, Any] | None = None) -> dict[str, Any]:
    """Serialize active-trade check + creation across worker processes using a MySQL lock."""
    lock_name = "autotrend-paper:" + index
    with get_engine().connect() as connection:
        acquired = connection.execute(text("SELECT GET_LOCK(:name, 0)"), {"name": lock_name}).scalar()
        if acquired != 1:
            raise ValueError("paper_entry_lock_unavailable")
        try:
            return _create_paper_trade_under_lock(
                index, direction, row, signal_timestamp, target_fallback_percent, execution_mode,
                entry_signal_snapshot,
            )
        finally:
            connection.execute(text("SELECT RELEASE_LOCK(:name)"), {"name": lock_name})


def create_manual_paper_trade(index: str, direction: str, signal_timestamp: datetime) -> dict[str, Any]:
    """Create an explicit AutoTrender entry using the saved PAPER/REAL execution mode."""
    settings = _read_settings()
    normalized_index = str(index or "").strip().upper()
    if normalized_index not in INDEX_CATEGORIES:
        raise ValueError("unsupported_autotrender_index")
    if signal_timestamp.tzinfo is None:
        signal_timestamp = signal_timestamp.replace(tzinfo=IST)
    return _create_paper_trade(
        normalized_index,
        direction,
        {},
        signal_timestamp.astimezone(IST),
        float(settings.get("targetFallbackPercent", 1.0)),
        str(settings.get("executionMode", "PAPER")),
    )


def run_cycle(now: datetime | None = None) -> dict[str, Any]:
    """Evaluate each enabled index and create a paper trade for each fresh eligible signal."""
    global _LAST_CYCLE
    current = now or datetime.now(IST)
    if current.tzinfo is None:
        current = current.replace(tzinfo=IST)
    current = current.astimezone(IST)
    try:
        settings = _read_settings()
    except SQLAlchemyError:
        result = {
            "state": "degraded",
            "last_cycle_at": current.isoformat(),
            "reason": "settings_unavailable",
            "indices": {},
            "poll_interval_seconds": DEFAULT_POLL_SECONDS,
        }
        _LAST_CYCLE = result
        _log_entry_condition(index=None, state="cycle_error", reason="settings_unavailable",
                             details={"error": "SQLAlchemyError"})
        return result

    poll_interval_seconds = _poll_interval_seconds(settings.get("autoTrenderWorkerIntervalSeconds"))
    allowed, window_reason = _entry_window(current, settings)
    if not allowed:
        result = {
            "state": "waiting",
            "last_cycle_at": current.isoformat(),
            "reason": window_reason,
            "indices": {},
            "poll_interval_seconds": poll_interval_seconds,
        }
        _LAST_CYCLE = result
        _log_entry_condition(index=None, state="entry_blocked", reason=window_reason,
                             details={"current_time": current.isoformat()})
        return result

    outcomes: dict[str, Any] = {};
    for index in enabled_indices(settings.get("autoTrenderDashboardIndices")):
        if index not in INDEX_CATEGORIES:
            continue
        try:
            retry_at = _UPSTREAM_RETRY_AT.get(index, 0.0)
            now_monotonic = monotonic_time.monotonic()
            if now_monotonic < retry_at:
                outcomes[index] = {
                    "state": "upstream_cooldown",
                    "reason": "upstream_temporarily_unavailable",
                    "retry_in_seconds": max(1, int(retry_at - now_monotonic)),
                }
                continue

            try:
                payload = _fetch_intraday(index)
            except Exception:
                failures = _UPSTREAM_FAILURES.get(index, 0) + 1
                _UPSTREAM_FAILURES[index] = failures
                cooldown = _UPSTREAM_COOLDOWN_SECONDS[min(failures - 1, len(_UPSTREAM_COOLDOWN_SECONDS) - 1)]
                _UPSTREAM_RETRY_AT[index] = monotonic_time.monotonic() + cooldown
                logger.warning(
                    "AutoTrender upstream circuit opened index=%s failures=%s retry_in=%ss",
                    index, failures, cooldown,
                )
                raise
            else:
                _UPSTREAM_FAILURES.pop(index, None)
                _UPSTREAM_RETRY_AT.pop(index, None)

            if payload is None:
                outcomes[index] = {"state": "no_data", "reason": "upstream_no_content"}
                continue

            row = latest_intraday_row(payload)
            if row is None:
                outcomes[index] = {"state": "skipped", "reason": "no_intraday_row"}
                _log_entry_condition(index=index, state="skipped", reason="no_intraday_row")
                continue
            # Signal timestamp age/missing/format checks must not reject a signal.
            # Preserve a parseable source timestamp for deduplication; otherwise use
            # the current minute as a stable fallback for this polling cycle.
            signal_timestamp = (
                parse_signal_timestamp(row)
                or current.replace(second=0, microsecond=0)
            )
            signal_id = signal_timestamp.isoformat()
            if _LAST_SIGNAL_BY_INDEX.get(index) == signal_id:
                outcomes[index] = {"state": "skipped", "reason": "duplicate_signal"}
                _log_entry_condition(index=index, state="skipped", reason="duplicate_signal",
                                     signal_timestamp=signal_id, signal_row=row)
                continue
            evaluation: Evaluation = evaluate_signal(
                row,
                call_put_strength_diff=float(settings["callPutStrengthDiff"]),
                call_pcr=float(settings["callPcr"]),
                put_pcr=float(settings["putPcr"]),
                vwap_price_difference_buffer=float(settings["vwapPriceDifferenceBuffer"]),
            )
            state = "rejected"
            reason = evaluation.reason
            trade_id = None
            entry_exception_type = None
            if evaluation.eligible:
                try:
                    record_autotrender_signal(
                        index=index,
                        direction=evaluation.direction or "",
                        signal_timestamp=signal_id,
                        signal_row=row,
                        metrics={
                            "strength_difference": evaluation.strength_difference,
                            "vwap_difference_percent": evaluation.vwap_difference_percent,
                        },
                    )
                except Exception:
                    # Signal delivery is best-effort and must never block paper entry.
                    logger.exception("Could not queue AutoTrender Telegram signal index=%s", index)
            if evaluation.eligible:
                try:
                    entry_signal_snapshot = dict(evaluation.entry_signal_snapshot or {})
                    entry_signal_snapshot.update({
                        "signal_timestamp": signal_id,
                        "signal_evaluated_at": current.isoformat(),
                        "signal_direction": evaluation.direction,
                    })
                    trade = _create_paper_trade(index, evaluation.direction or "", row, signal_timestamp,
                                                float(settings.get("targetFallbackPercent", 1.0)),
                                                str(settings.get("executionMode", "PAPER")),
                                                entry_signal_snapshot=entry_signal_snapshot)
                    _LAST_SIGNAL_BY_INDEX[index] = signal_id
                    if str(settings.get("executionMode", "PAPER")).strip().upper() in {"REAL", "LIVE"}:
                        state = "kite_order_submitted"
                        reason = "kite_order_" + str(trade.get("status") or "PENDING").lower()
                    else:
                        state = "paper_trade_created"
                        reason = "paper_trade_created"
                    trade_id = trade.get("trade_id")
                except Exception as exc:
                    entry_exception_type = type(exc).__name__
                    state = "entry_blocked"
                    reason = (str(getattr(exc, "detail", "")) or str(exc) or type(exc).__name__)
                    logger.exception(
                        "AutoTrender entry blocked index=%s execution_mode=%s exception_type=%s exception_message=%s",
                        index, settings.get("executionMode", "PAPER"), type(exc).__name__, reason,
                    )
            outcomes[index] = {
                "state": state,
                "signal_timestamp": signal_id,
                "direction": evaluation.direction,
                "reason": reason,
                "trade_id": trade_id,
                "strength_difference": evaluation.strength_difference,
                "vwap_difference_percent": evaluation.vwap_difference_percent,
            }
            if state != "paper_trade_created":
                _log_entry_condition(
                    index=index, state=state, reason=reason, signal_timestamp=signal_id,
                    direction=evaluation.direction, signal_row=row,
                    details={
                        "eligible": evaluation.eligible,
                        "strength_difference": evaluation.strength_difference,
                        "vwap_difference_percent": evaluation.vwap_difference_percent,
                        "execution_mode": str(settings.get("executionMode", "PAPER")),
                        "failure_context": "contract_selection_quote_trade_creation",
                        "exception_type": entry_exception_type,
                        "exception_message": reason,
                    },
                )
            logger.info(
                "AutoTrender evaluation index=%s eligible=%s direction=%s reason=%s trade_id=%s",
                index, evaluation.eligible, evaluation.direction, reason, trade_id,
            )
        except Exception as exc:  # isolate a failed index so other indices still evaluate
            # Preserve broker/provider rejection details instead of hiding them
            # behind the exception class name. logger.exception includes traceback.
            logger.exception(
                "AutoTrender entry failed index=%s execution_mode=%s",
                index, settings.get("executionMode", "PAPER"),
            )
            reason = (str(getattr(exc, "detail", "")) or str(exc) or type(exc).__name__)
            error_details = {
                "exception_type": type(exc).__name__,
                "exception_message": reason,
                "execution_mode": str(settings.get("executionMode", "PAPER")),
            }
            outcomes[index] = {"state": "error", "reason": reason, "details": error_details}
            _log_entry_condition(index=index, state="error", reason=reason, details=error_details)

    result = {
        "state": "running",
        "last_cycle_at": current.isoformat(),
        "reason": "evaluation_complete",
        "indices": outcomes,
        "poll_interval_seconds": poll_interval_seconds,
    }
    _LAST_CYCLE = result
    return result


def status() -> dict[str, Any]:
    """Return the latest process-local worker status for diagnostics."""
    return dict(_LAST_CYCLE)


async def run_scheduler() -> None:
    """Run AutoTrender evaluation cycles at the interval saved in AutoTrender settings."""
    logger.info("AutoTrender signal worker started")
    while True:
        try:
            result = await asyncio.to_thread(run_cycle)
            interval = _poll_interval_seconds(result.get("poll_interval_seconds", DEFAULT_POLL_SECONDS))
            logger.debug("AutoTrender worker cycle completed; next cycle in %s seconds", interval)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("AutoTrender worker cycle failed unexpectedly")
            interval = DEFAULT_POLL_SECONDS
        await asyncio.sleep(interval)
