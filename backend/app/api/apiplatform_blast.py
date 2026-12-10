"""Today's nearest-entry IDaddy Blast records from APIPLATFORM."""

from __future__ import annotations

import asyncio
import logging
import threading
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException

from app.providers.apiplatform.auth import APIPLATFORMAuthError
from app.providers.apiplatform.client import APIPLATFORMClientError
from app.providers.apiplatform.registry import get_apiplatform_client

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/apiplatform/blast", tags=["APIPLATFORM Blast"])
IST = ZoneInfo("Asia/Kolkata")
NEAREST_ENTRY_THRESHOLD_PERCENT = 0.02
BLAST_REFRESH_INTERVAL_SECONDS = 5
_cache_lock = threading.Lock()
_blast_cache: dict[str, Any] = {
    "fetch_date": None,
    "records": [],
    "count": 0,
    "updated_at": None,
    "last_error": None,
}


def _number(value: Any) -> float | None:
    """Parse provider numbers while treating null-like strings as missing."""
    if value is None or isinstance(value, bool):
        return None
    raw = str(value).strip().replace(",", "")
    if not raw or raw.lower() in {"null", "none", "nan", "—", "-"}:
        return None
    try:
        parsed = float(raw)
    except (TypeError, ValueError):
        return None
    return parsed if parsed == parsed and abs(parsed) != float("inf") else None


def _is_near_entry(cmp_value: Any, entry_value: Any) -> bool:
    cmp_price = _number(cmp_value)
    entry_price = _number(entry_value)
    if cmp_price is None or entry_price is None or cmp_price <= 0:
        return False
    distance_percent = abs(cmp_price - entry_price) / cmp_price * 100
    return distance_percent < NEAREST_ENTRY_THRESHOLD_PERCENT


def _filtered_records(payload: Any) -> list[dict[str, Any]]:
    if not isinstance(payload, list):
        return []
    # Keep provider order. A record qualifies when CMP is within 0.02% of
    # either C1 or P1; the OR condition includes a matching record only once.
    return [
        item for item in payload
        if isinstance(item, dict) and (
            _is_near_entry(item.get("priceS"), item.get("callEntry1"))
            or _is_near_entry(item.get("priceS"), item.get("putEntry1"))
        )
    ]


def refresh_idaddy_blast_cache() -> None:
    """Fetch and filter today's report, updating the shared backend cache."""
    fetch_date = datetime.now(IST).date().isoformat()
    response = get_apiplatform_client().get(
        "/reports/idaddy-blast",
        params={"fetchDate": fetch_date},
    )
    payload = response.json()
    if not isinstance(payload, list):
        raise ValueError("APIPLATFORM IDaddy Blast endpoint returned an unexpected payload.")

    records = _filtered_records(payload)
    snapshot = {
        "fetch_date": fetch_date,
        "records": records,
        "count": len(records),
        "updated_at": datetime.now(IST).isoformat(),
        "last_error": None,
    }
    with _cache_lock:
        _blast_cache.update(snapshot)


async def run_idaddy_blast_refresh_scheduler() -> None:
    """Refresh the APIPLATFORM report every five seconds independently of UI traffic."""
    while True:
        cycle_started = asyncio.get_running_loop().time()
        try:
            await asyncio.to_thread(refresh_idaddy_blast_cache)
        except (APIPLATFORMClientError, APIPLATFORMAuthError) as exc:
            logger.warning("APIPLATFORM IDaddy Blast refresh failed: %s", exc)
            with _cache_lock:
                _blast_cache["last_error"] = str(exc)
        except Exception as exc:
            logger.exception("Unexpected APIPLATFORM IDaddy Blast refresh failure")
            with _cache_lock:
                _blast_cache["last_error"] = str(exc)
        elapsed = asyncio.get_running_loop().time() - cycle_started
        await asyncio.sleep(max(0, BLAST_REFRESH_INTERVAL_SECONDS - elapsed))


@router.get("/today")
def idaddy_blast_today() -> dict[str, Any]:
    """Return the latest backend-cached nearest-entry records."""
    with _cache_lock:
        return dict(_blast_cache)
