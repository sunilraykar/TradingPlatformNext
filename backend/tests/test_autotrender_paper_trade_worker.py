from datetime import datetime
from zoneinfo import ZoneInfo

import app.services.autotrender_paper_trade_worker as worker
from app.services.autotrender_paper_trade_worker import (
    _entry_window,
    _max_signal_age_seconds,
    _poll_interval_seconds,
    _quote_timestamp_is_fresh,
    enabled_indices,
    latest_intraday_row,
    signal_freshness,
)

IST = ZoneInfo("Asia/Kolkata")


def test_latest_intraday_row_accepts_data_array_and_returns_last_row():
    payload = {"data": [{"call": 60, "put": 40}, {"call": 80, "put": 20}]}
    assert latest_intraday_row(payload) == {"call": 80, "put": 20}


def test_latest_intraday_row_accepts_wrapped_single_row():
    payload = {"data": {"trend": {"call": 80, "put": 20}}}
    assert latest_intraday_row(payload) == {"call": 80, "put": 20}


def test_enabled_indices_normalizes_saved_dashboard_map():
    assert enabled_indices({
        "Nifty": True,
        "BankNifty": False,
        "FinNifty": True,
        "Sensex": False,
    }) == ["NIFTY", "FINNIFTY"]


def test_enabled_indices_accepts_list_and_defaults_when_unset():
    assert enabled_indices(["nifty", "SENSEX", "not-an-index"]) == ["NIFTY", "SENSEX"]
    assert enabled_indices(None) == ["NIFTY", "BANKNIFTY", "FINNIFTY", "SENSEX"]


def test_entry_window_includes_start_and_end_boundaries():
    settings = {"autoTrenderEntryStartTime": "10:00", "autoTrenderEntryEndTime": "15:25"}
    assert _entry_window(datetime(2026, 10, 26, 10, 0, tzinfo=IST), settings) == (True, "inside_entry_window")
    assert _entry_window(datetime(2026, 10, 26, 15, 24, 59, tzinfo=IST), settings) == (True, "inside_entry_window")
    assert _entry_window(datetime(2026, 10, 26, 15, 25, tzinfo=IST), settings) == (False, "outside_entry_window")


def test_entry_window_rejects_outside_hours_and_weekends():
    settings = {"autoTrenderEntryStartTime": "10:00", "autoTrenderEntryEndTime": "14:00"}
    assert _entry_window(datetime(2026, 10, 26, 9, 59, tzinfo=IST), settings) == (False, "outside_entry_window")
    assert _entry_window(datetime(2026, 10, 25, 11, 0, tzinfo=IST), settings) == (False, "weekend")


def test_worker_interval_uses_configured_seconds_and_safe_bounds():
    assert _poll_interval_seconds(15) == 15
    assert _poll_interval_seconds("2.9") == 2
    assert _poll_interval_seconds(0) == 1
    assert _poll_interval_seconds(99999) == 3600
    assert _poll_interval_seconds("invalid") == 5


def test_signal_freshness_rejects_missing_stale_and_future_timestamps():
    now = datetime(2026, 10, 26, 10, 0, tzinfo=IST)
    assert signal_freshness({"call": 80}, now, 300)[:2] == (False, "signal_timestamp_missing_or_invalid")
    assert signal_freshness({"timestamp": "2026-10-26T09:54:59+05:30"}, now, 300)[:2] == (False, "stale_signal")
    assert signal_freshness({"timestamp": "2026-10-26T10:01:00+05:30"}, now, 300)[:2] == (False, "signal_timestamp_in_future")
    assert signal_freshness({"timestamp": "2026-10-26T10:00:20+05:30"}, now, 300)[:2] == (False, "signal_timestamp_in_future")


def test_signal_freshness_accepts_recent_timestamp():
    now = datetime(2026, 10, 26, 10, 0, tzinfo=IST)
    fresh, reason, timestamp = signal_freshness({"timestamp": "2026-10-26T09:59:00+05:30"}, now, 300)
    assert fresh is True
    assert reason == "fresh_signal"
    assert timestamp == datetime(2026, 10, 26, 9, 59, tzinfo=IST)


def test_run_cycle_creates_paper_trade_for_fresh_eligible_signal(monkeypatch):
    now = datetime(2026, 10, 26, 10, 1, tzinfo=IST)
    row = {
        "timestamp": now.isoformat(),
        "call": 80, "put": 20, "price": 25000, "vwap": 24990,
        "pcr": 1.2, "vWapSignal": "BUY", "optionSignal": "BUY",
    }
    settings = {
        "autoTrenderDashboardIndices": {"Nifty": True},
        "callPutStrengthDiff": 10, "callPcr": 1, "putPcr": 1,
        "vwapPriceDifferenceBuffer": 0.3,
        "autoTrenderEntryStartTime": "10:00", "autoTrenderEntryEndTime": "15:25",
        "autoTrenderWorkerIntervalSeconds": 5, "autoTrenderMaxSignalAgeSeconds": 300,
        "targetFallbackPercent": 1,
    }
    monkeypatch.setattr(worker, "_read_settings", lambda: settings)
    monkeypatch.setattr(worker, "_fetch_intraday", lambda index: {"data": [row]})
    monkeypatch.setattr(
        worker,
        "_create_paper_trade",
        lambda *args, **kwargs: {"trade_id": "paper-123"},
    )
    worker._LAST_SIGNAL_BY_INDEX.clear()

    result = worker.run_cycle(now)

    assert result["indices"]["NIFTY"]["state"] == "paper_trade_created"
    assert result["indices"]["NIFTY"]["trade_id"] == "paper-123"


def test_run_cycle_allows_signal_without_recognized_timestamp(monkeypatch):
    now = datetime(2026, 10, 26, 10, 1, tzinfo=IST)
    row = {
        "createdOn": now.isoformat(),
        "call": 80, "put": 20, "price": 25000, "vwap": 24990,
        "pcr": 1.2, "vWapSignal": "BUY", "optionSignal": "BUY",
    }
    settings = {
        "autoTrenderDashboardIndices": {"Nifty": True},
        "callPutStrengthDiff": 10, "callPcr": 1, "putPcr": 1,
        "vwapPriceDifferenceBuffer": 0.3,
        "autoTrenderEntryStartTime": "10:00", "autoTrenderEntryEndTime": "15:25",
        "autoTrenderWorkerIntervalSeconds": 5, "autoTrenderMaxSignalAgeSeconds": 300,
        "targetFallbackPercent": 1,
    }
    monkeypatch.setattr(worker, "_read_settings", lambda: settings)
    monkeypatch.setattr(worker, "_fetch_intraday", lambda index: {"data": [row]})
    created = []
    monkeypatch.setattr(
        worker,
        "_create_paper_trade",
        lambda *args, **kwargs: created.append((args, kwargs)) or {"trade_id": "paper-fallback"},
    )
    worker._LAST_SIGNAL_BY_INDEX.clear()

    result = worker.run_cycle(now)

    outcome = result["indices"]["NIFTY"]
    assert outcome["state"] == "paper_trade_created"
    assert outcome["trade_id"] == "paper-fallback"
    assert created[0][0][3] == now.replace(second=0, microsecond=0)


def test_max_signal_age_is_validated_independently_from_poll_interval():
    assert _max_signal_age_seconds(300) == 300
    assert _max_signal_age_seconds("120") == 120
    assert _max_signal_age_seconds(0) == 1
    assert _max_signal_age_seconds(99999) == 3600
    assert _max_signal_age_seconds("invalid") == 300


def test_live_quote_timestamp_must_be_present_recent_and_not_future():
    now = datetime(2026, 10, 26, 10, 0, tzinfo=IST)
    assert _quote_timestamp_is_fresh("2026-10-26T09:59:00+05:30", now)
    assert not _quote_timestamp_is_fresh(None, now)
    assert not _quote_timestamp_is_fresh("not-a-timestamp", now)
    assert not _quote_timestamp_is_fresh("2026-10-26T09:57:59+05:30", now)
    assert not _quote_timestamp_is_fresh("2026-10-26T10:00:01+05:30", now)


def test_spot_price_accepts_nested_and_formatted_values():
    from app.services.autotrender_paper_trade_worker import _spot_price

    assert _spot_price({"price": {"value": "25,100"}}) == 25100
    assert _spot_price({"price": "0", "ltp": "24,900"}) == 24900
    assert _spot_price({"price": -1}) is None



def test_configure_auth_injects_the_application_owned_instance(monkeypatch):
    from unittest.mock import MagicMock

    shared_auth = MagicMock()
    monkeypatch.setattr(worker, "_AUTH", None)

    worker.configure_auth(shared_auth)

    assert worker._AUTH is shared_auth


def test_fetch_intraday_uses_injected_auth_without_constructing_another_instance(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    shared_auth = MagicMock()
    response = SimpleNamespace(
        status_code=200,
        headers={"Content-Type": "application/json"},
        ok=True,
        json=lambda: {"data": [{"call": 70, "put": 30}]},
    )
    shared_auth.get.return_value = response
    monkeypatch.setattr(worker, "_AUTH", None)
    monkeypatch.setattr(worker, "AutoTrenderAuth", MagicMock(side_effect=AssertionError(
        "worker must not construct an independent AutoTrenderAuth"
    )))

    worker.configure_auth(shared_auth)
    result = worker._fetch_intraday("NIFTY")

    assert result == {"data": [{"call": 70, "put": 30}]}
    shared_auth.get.assert_called_once_with(
        "/api/derivatives/intra-day",
        params={"category": "Nifty", "mins": 5},
        timeout=8,
    )


def test_fetch_intraday_fails_closed_when_shared_auth_was_not_injected(monkeypatch):
    from unittest.mock import MagicMock

    monkeypatch.setattr(worker, "_AUTH", None)
    auth_constructor = MagicMock()
    monkeypatch.setattr(worker, "AutoTrenderAuth", auth_constructor)

    try:
        worker._fetch_intraday("NIFTY")
    except RuntimeError as exc:
        assert "shared AutoTrenderAuth instance" in str(exc)
    else:
        raise AssertionError("Expected missing shared auth to fail closed")

    auth_constructor.assert_not_called()
