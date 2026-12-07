"""Fail-closed AutoTrender signal evaluation for automatic PAPER entries.

Strength difference is an absolute qualification filter. Trade direction comes
from matching VWAP Signal and Option Signal values; PCR independently confirms
that direction.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any


def _number(value: Any) -> float | None:
    if isinstance(value, dict):
        for key in ("value", "price", "ltp", "close", "current", "amount", "number"):
            if value.get(key) not in (None, "") and not isinstance(value.get(key), (dict, list)):
                value = value[key]
                break
        else:
            return None
    if value in (None, "") or isinstance(value, bool):
        return None
    try:
        result = float(str(value).replace(",", "").replace("%", "").strip())
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _signal(value: Any) -> str:
    if isinstance(value, dict):
        for key in ("type", "value", "signal", "label", "status", "name", "text"):
            candidate = value.get(key)
            if candidate not in (None, "") and not isinstance(candidate, (dict, list)):
                value = candidate
                break
        else:
            return ""
    return str(value or "").strip().upper()


@dataclass(frozen=True)
class Evaluation:
    eligible: bool
    direction: str | None
    reason: str
    strength_difference: float | None = None
    vwap_difference_percent: float | None = None
    entry_signal_snapshot: dict[str, Any] | None = None


def evaluate_signal(
    row: dict[str, Any],
    *,
    call_put_strength_diff: float = 10.0,
    call_pcr: float = 1.0,
    put_pcr: float = 1.0,
    vwap_price_difference_buffer: float = 0.1,
) -> Evaluation:
    """Evaluate absolute strength qualification and directional confirmation filters."""
    call = _number(row.get("call", row.get("callStrength", row.get("call_strength"))))
    put = _number(row.get("put", row.get("putStrength", row.get("put_strength"))))
    price = _number(row.get("price", row.get("close", row.get("ltp"))))
    vwap = _number(row.get("vWap", row.get("vwap")))
    vwap_signal = _signal(row.get("vWapSignal", row.get("vwapSignal", row.get("VWAP Signal"))))
    option_signal = _signal(row.get("optionSignal", row.get("Option Signal")))

    if call is None or put is None or abs(call) + abs(put) == 0:
        return Evaluation(False, None, "INVALID_STRENGTH")
    if price is None or vwap is None or price <= 0 or vwap <= 0:
        return Evaluation(False, None, "INVALID_PRICE_OR_VWAP")

    # AutoTrender strength components may be negative. Normalize each raw
    # component first, then calculate percentages from the positive magnitudes.
    call = abs(call)
    put = abs(put)
    total = call + put
    call_pct = call / total * 100
    put_pct = put / total * 100
    signed_strength_difference = call_pct - put_pct
    strength_difference = abs(signed_strength_difference)
    strength_threshold = abs(call_put_strength_diff)
    vwap_difference = abs((price - vwap) / price * 100)

    # Return the calculated metrics even when a later confirmation check fails.
    if vwap_signal not in {"BUY", "SELL"} or option_signal not in {"BUY", "SELL"}:
        return Evaluation(False, None, "INVALID_OR_MISSING_SIGNAL", strength_difference, vwap_difference)
    if vwap_signal != option_signal:
        return Evaluation(False, None, "SIGNALS_DISAGREE", strength_difference, vwap_difference)

    # The configured strength rule is strictly greater than the threshold.
    if strength_difference <= strength_threshold or math.isclose(strength_difference, strength_threshold, rel_tol=1e-12, abs_tol=1e-12):
        return Evaluation(False, None, "STRENGTH_DIFFERENCE_NOT_ABOVE_THRESHOLD", strength_difference, vwap_difference)
    if vwap_difference > abs(vwap_price_difference_buffer):
        return Evaluation(False, None, "VWAP_GAP_ABOVE_THRESHOLD", strength_difference, vwap_difference)

    # Direction is determined only by the two matching signal fields.
    direction = vwap_signal
    pcr = _number(row.get("pcr", row.get("PCR")))
    if pcr is None:
        return Evaluation(False, None, "INVALID_OR_MISSING_PCR", strength_difference, vwap_difference)
    if direction == "BUY" and pcr <= call_pcr:
        return Evaluation(False, None, "PCR_DIRECTION_CONDITION_FAILED", strength_difference, vwap_difference)
    if direction == "SELL" and pcr >= put_pcr:
        return Evaluation(False, None, "PCR_DIRECTION_CONDITION_FAILED", strength_difference, vwap_difference)

    price_vwap_difference = price - vwap
    entry_signal_snapshot = {
        "call_strength": call,
        "put_strength": put,
        "call_strength_percentage": call_pct,
        "put_strength_percentage": put_pct,
        "strength_difference": strength_difference,
        "signed_strength_difference": signed_strength_difference,
        "strength_difference_threshold": strength_threshold,
        "market_price": price,
        "vwap_price": vwap,
        "price_vwap_difference": price_vwap_difference,
        "price_vwap_difference_percent": (price_vwap_difference / price) * 100,
        "vwap_difference_percent": vwap_difference,
        "vwap_price_difference_buffer": abs(vwap_price_difference_buffer),
        "vwap_signal": vwap_signal,
        "option_signal": option_signal,
        "directional_signals_match": vwap_signal == option_signal,
        "pcr": pcr,
        "call_pcr_threshold": call_pcr,
        "put_pcr_threshold": put_pcr,
        "signal_direction": direction,
    }
    return Evaluation(True, direction, "ELIGIBLE", strength_difference, vwap_difference, entry_signal_snapshot)
