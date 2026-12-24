"""Read-only API for APIPLATFORM market-regime analysis."""
from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, HTTPException, Query

from app.services.market_regime_worker import get_latest

router = APIRouter(prefix="/apiplatform/market-regime", tags=["APIPLATFORM Market Regime"])


@router.get("/latest")
def market_regime_latest(
    symbol: str | None = Query(default=None, min_length=2, max_length=30),
) -> dict[str, Any]:
    """Return the latest persisted consolidation/regime result."""
    key = symbol.strip().upper() if symbol else None
    if key and not re.fullmatch(r"[A-Z0-9&_-]{2,30}", key):
        raise HTTPException(status_code=422, detail="Invalid market-regime symbol.")
    return get_latest(key)
