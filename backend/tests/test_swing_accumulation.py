from unittest.mock import Mock

import pytest

from app.services import swing_accumulation


def test_trigger_a_uses_bullish_support_breakdown():
    row = {
        "symbol": "RELIANCE",
        "Price-S": "1,420.50",
        "S_OI_Reversal": "BREAK DOWN",
        "S_OI_Support": "1,425",
    }

    assert swing_accumulation._trigger(row) == ("TRIGGER_A", 1425.0, 1420.5)


def test_trigger_b_requires_cmp_at_or_below_support():
    row = {"symbol": "TCS", "Price-S": "3,500", "S_OI_Reversal": "3,510"}

    assert swing_accumulation._trigger(row) == ("TRIGGER_B", 3510.0, 3500.0)


def test_no_trigger_never_calls_kite_holdings(monkeypatch):
    calls = []
    monkeypatch.setattr(swing_accumulation, "_settings", lambda: {})
    monkeypatch.setattr(swing_accumulation, "_get_opportunity", lambda symbol: None)
    monkeypatch.setattr(swing_accumulation, "_trigger", lambda row: calls.append("trigger") or None)
    monkeypatch.setattr(
        swing_accumulation, "get_kite_provider",
        lambda: calls.append("provider") or Mock(),
    )

    swing_accumulation.process_snapshot({
        "stale": False,
        "updated_at": "2026-12-21T10:00:00+05:30",
        "bullish": [{"symbol": "RELIANCE", "Price-S": 100}],
        "bearish": [{"symbol": "INFY", "Price-S": 200}],
    })

    assert calls == ["trigger"]


def test_holdings_lookup_occurs_only_after_bullish_trigger(monkeypatch):
    calls = []
    provider = Mock()
    monkeypatch.setattr(swing_accumulation, "_settings", lambda: {})
    monkeypatch.setattr(swing_accumulation, "_get_opportunity", lambda symbol: None)

    def trigger(row):
        calls.append("trigger:" + row["symbol"])
        return ("TRIGGER_B", 100.0, 99.0)

    monkeypatch.setattr(swing_accumulation, "_trigger", trigger)
    monkeypatch.setattr(
        swing_accumulation, "get_kite_provider",
        lambda: calls.append("provider") or provider,
    )
    monkeypatch.setattr(
        swing_accumulation, "_upsert_trigger",
        lambda row, value: calls.append("opportunity") or {"id": 1, "symbol": row["symbol"]},
    )
    monkeypatch.setattr(
        swing_accumulation, "_holding_for_symbol",
        lambda active_provider, symbol: calls.append("holdings:" + symbol) or None,
    )
    monkeypatch.setattr(swing_accumulation, "_update_opportunity", lambda *args, **kwargs: None)

    swing_accumulation.process_snapshot({
        "stale": False,
        "updated_at": "2026-12-21T10:00:00+05:30",
        "bullish": [{"symbol": "RELIANCE", "Price-S": 99}],
        "bearish": [{"symbol": "INFY", "Price-S": 99}],
    })

    assert calls == ["trigger:RELIANCE", "provider", "opportunity", "holdings:RELIANCE"]
