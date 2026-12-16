"""Cached live IDaddy Swing data produced by the backend worker."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from app.services.swing_trade_worker import get_swing_snapshot

router = APIRouter(prefix="/apiplatform/swing", tags=["APIPLATFORM Swing"])


@router.get("/live")
def idaddy_swing_live() -> dict[str, Any]:
    """Return the latest backend-cached bullish/bearish Swing snapshot."""
    return get_swing_snapshot()
