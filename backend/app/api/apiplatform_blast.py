"""Today's nearest-entry IDaddy Blast records from APIPLATFORM."""

from __future__ import annotations

import logging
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


@router.get("/today")
def idaddy_blast_today() -> dict[str, Any]:
    """Fetch only today's IDaddy Blast report and return nearest-entry records."""
    fetch_date = datetime.now(IST).date().isoformat()
    try:
        response = get_apiplatform_client().get(
            "/reports/idaddy-blast",
            params={"fetchDate": fetch_date},
        )
        payload = response.json()
    except (APIPLATFORMClientError, APIPLATFORMAuthError) as exc:
        logger.warning("APIPLATFORM IDaddy Blast request failed: %s", exc)
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=502,
            detail="APIPLATFORM IDaddy Blast endpoint returned invalid JSON.",
        ) from exc
    except Exception as exc:
        logger.exception("Unexpected APIPLATFORM IDaddy Blast request failure")
        raise HTTPException(
            status_code=502,
            detail="Unable to fetch APIPLATFORM IDaddy Blast data.",
        ) from exc

    if not isinstance(payload, list):
        raise HTTPException(
            status_code=502,
            detail="APIPLATFORM IDaddy Blast endpoint returned an unexpected payload.",
        )

    records = _filtered_records(payload)
    return {
        "fetch_date": fetch_date,
        "records": records,
        "count": len(records),
    }
