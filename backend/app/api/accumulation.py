"""Swing Holdings Accumulation API."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.services import swing_accumulation

router = APIRouter(prefix="/accumulation", tags=["Swing Holdings Accumulation"])


class GlobalSettings(BaseModel):
    enabled: bool | None = None
    liveArmed: bool | None = None
    paused: bool | None = None
    maxDailyInvestment: float | None = Field(default=None, ge=0)
    maxDailyQuantity: int | None = Field(default=None, ge=0)
    confirmation_text: str | None = None


class SymbolSettings(BaseModel):
    enabled: bool = False
    mode: str = "AMOUNT"
    value: float = Field(gt=0)


@router.get("/dashboard")
def dashboard() -> dict[str, Any]:
    try:
        return swing_accumulation.get_dashboard()
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Unable to load accumulation data") from exc


@router.put("/settings")
def update_settings(payload: GlobalSettings) -> dict[str, Any]:
    values = payload.model_dump(exclude_none=True)
    if values.get("liveArmed") is True:
        if values.get("enabled") is not True:
            raise HTTPException(status_code=422, detail="Enable accumulation before arming live execution")
        if values.pop("confirmation_text", None) != "ENABLE LIVE ACCUMULATION":
            raise HTTPException(status_code=422, detail="Live execution confirmation phrase is incorrect")
    else:
        values.pop("confirmation_text", None)
    swing_accumulation.save_settings(values)
    return {"saved": True, "settings": values}


@router.put("/symbols/{symbol}")
def update_symbol_settings(symbol: str, payload: SymbolSettings) -> dict[str, Any]:
    try:
        swing_accumulation.save_symbol_settings(symbol, payload.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"saved": True, "symbol": symbol.strip().upper(), "settings": payload.model_dump()}

@router.delete("/symbols/{symbol}")
def delete_symbol_settings(symbol: str) -> dict[str, Any]:
    key = symbol.strip().upper()
    if not key or len(key) > 32:
        raise HTTPException(status_code=422, detail="A valid symbol is required")
    swing_accumulation.delete_symbol_settings(key)
    return {"deleted": True, "symbol": key}
