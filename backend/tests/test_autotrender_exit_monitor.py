from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.services.autotrender_exit_monitor import (
    _evaluate_trade,
    _intraday_rows,
)

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 11, 23, 10, 20, tzinfo=IST)


def trade(direction="BUY", snapshot=None):
    return {
        "trade_id": "test-trade",
        "strategy": f"AutoTrender {direction} {'CE' if direction == 'BUY' else 'PE'}",
        "entry_signal_snapshot": {"signal_direction": direction, **(snapshot or {})},
    }


def row(minute, *, call="60", put="40", pcr="1.5", vwap="BUY", option="BUY"):
    return {
        "time": f"10:{minute:02d}",
        "timestamp": f"2026-11-23T10:{minute:02d}:00+05:30",
        "call": call,
        "put": put,
        "pcr": {"value": pcr},
        "vWapSignal": {"value": vwap},
        "optionSignal": {"type": option},
    }


def apply(tr, source_row, settings=None, now=None):
    evaluation_time = now or (datetime.fromisoformat(source_row["timestamp"]) + timedelta(seconds=10))
    updates, reason = _evaluate_trade(tr, source_row, evaluation_time, settings)
    if updates:
        tr.update(updates)
    return reason


def test_buy_dominance_three_consecutive_adverse_movements_trigger_exit():
    tr = trade("BUY")
    assert apply(tr, row(0, call="40", put="60")) is None
    assert apply(tr, row(3, call="45", put="55")) is None
    assert apply(tr, row(6, call="50", put="50")) is None
    assert apply(tr, row(9, call="55", put="45")) == "AUTOTRENDER_DOMINANCE_DETERIORATION_3_READINGS"


def test_sell_dominance_three_consecutive_adverse_movements_trigger_exit():
    tr = trade("SELL")
    assert apply(tr, row(0, call="60", put="40", vwap="SELL", option="SELL")) is None
    assert apply(tr, row(3, call="55", put="45", vwap="SELL", option="SELL")) is None
    assert apply(tr, row(6, call="50", put="50", vwap="SELL", option="SELL")) is None
    assert apply(tr, row(9, call="45", put="55", vwap="SELL", option="SELL")) == "AUTOTRENDER_DOMINANCE_DETERIORATION_3_READINGS"


def test_entry_snapshot_is_used_as_initial_baseline():
    tr = trade("BUY", {"signed_strength_difference": -30, "pcr": 2.0})
    assert apply(tr, row(0, call="45", put="55", pcr="1.8")) is None
    state = tr["autotrend_exit_monitor"]
    assert state["counters"]["call_put_strength_diff"] == 1
    assert state["counters"]["pcr"] == 1


def test_small_favourable_dominance_movement_within_tolerance_does_not_reset():
    tr = trade("BUY")
    settings = {
        "dominance_readings": 3,
        "pcr_readings": 3,
        "max_reading_age_seconds": 300,
        "favourable_tolerance": 0.5,
    }
    apply(tr, row(0, call="40", put="60"), settings)
    apply(tr, row(3, call="45", put="55"), settings)
    apply(tr, row(6, call="44.9", put="55.1"), settings)
    assert tr["autotrend_exit_monitor"]["counters"]["call_put_strength_diff"] == 1


def test_meaningful_favourable_dominance_movement_resets_counter():
    tr = trade("BUY")
    apply(tr, row(0, call="40", put="60"))
    apply(tr, row(3, call="45", put="55"))
    apply(tr, row(6, call="35", put="65"))
    assert tr["autotrend_exit_monitor"]["counters"]["call_put_strength_diff"] == 0


def test_configured_four_readings_requires_four_adverse_movements():
    tr = trade("BUY")
    settings = {
        "dominance_readings": 4,
        "pcr_readings": 3,
        "max_reading_age_seconds": 300,
        "favourable_tolerance": 0.5,
    }
    assert apply(tr, row(0, call="40", put="60"), settings) is None
    assert apply(tr, row(3, call="45", put="55"), settings) is None
    assert apply(tr, row(6, call="50", put="50"), settings) is None
    assert apply(tr, row(9, call="55", put="45"), settings) is None
    assert apply(tr, row(12, call="60", put="40"), settings) == "AUTOTRENDER_DOMINANCE_DETERIORATION_4_READINGS"


def test_buy_pcr_deterioration_requires_three_consecutive_declines():
    tr = trade("BUY")
    assert apply(tr, row(0, pcr="1.5")) is None
    assert apply(tr, row(3, pcr="1.4")) is None
    assert apply(tr, row(6, pcr="1.3")) is None
    assert apply(tr, row(9, pcr="1.2")) == "AUTOTRENDER_PCR_DETERIORATION_3_READINGS"


def test_sell_pcr_deterioration_requires_three_consecutive_increases():
    tr = trade("SELL")
    assert apply(tr, row(0, pcr="1.0", vwap="SELL", option="SELL")) is None
    assert apply(tr, row(3, pcr="1.1", vwap="SELL", option="SELL")) is None
    assert apply(tr, row(6, pcr="1.2", vwap="SELL", option="SELL")) is None
    assert apply(tr, row(9, pcr="1.3", vwap="SELL", option="SELL")) == "AUTOTRENDER_PCR_DETERIORATION_3_READINGS"


def test_duplicate_timestamp_is_ignored():
    tr = trade("BUY")
    apply(tr, row(0, call="40", put="60"))
    apply(tr, row(3, call="45", put="55"))
    before = tr["autotrend_exit_monitor"]
    duplicate = row(3, call="50", put="50")
    updates, reason = _evaluate_trade(
        tr, duplicate, datetime.fromisoformat(duplicate["timestamp"]) + timedelta(seconds=10)
    )
    assert updates == {}
    assert reason is None
    assert tr["autotrend_exit_monitor"] == before


def test_missing_call_put_does_not_increment_or_replace_baseline():
    tr = trade("BUY")
    apply(tr, row(0, call="40", put="60"))
    apply(tr, row(3, call="45", put="55"))
    apply(tr, row(6, call=None, put=None))
    assert tr["autotrend_exit_monitor"]["counters"]["call_put_strength_diff"] == 1
    assert abs(tr["autotrend_exit_monitor"]["last_valid_reading"]["call_put_strength_diff"] + 10) < 1e-9
    apply(tr, row(9, call="50", put="50"))
    assert tr["autotrend_exit_monitor"]["counters"]["call_put_strength_diff"] == 2


def test_reading_history_records_each_processed_timestamp():
    tr = trade("BUY")
    apply(tr, row(0, call="40", put="60"))
    apply(tr, row(3, call="45", put="55"))
    history = tr["autotrend_exit_monitor"]["reading_history"]
    assert [item["timestamp"] for item in history] == [
        "2026-11-23T10:00:00+05:30",
        "2026-11-23T10:03:00+05:30",
    ]
    assert history[-1]["dominance_counter"] == 1


def test_intraday_rows_returns_all_timestamped_rows_in_chronological_order():
    payload = {
        "data": {
            "intraday": [
                row(6),
                row(0),
                row(3),
                row(3, call="99", put="1"),
            ]
        }
    }
    rows = _intraday_rows(payload)
    assert [item["timestamp"] for item in rows] == [
        "2026-11-23T10:00:00+05:30",
        "2026-11-23T10:03:00+05:30",
        "2026-11-23T10:06:00+05:30",
    ]
    assert rows[1]["call"] == "99"


def test_stale_readings_are_rejected_using_configured_age():
    tr = trade("BUY")
    settings = {
        "dominance_readings": 3,
        "pcr_readings": 3,
        "max_reading_age_seconds": 60,
        "favourable_tolerance": 0.5,
    }
    stale_now = datetime.fromisoformat(row(0)["timestamp"]) + timedelta(seconds=61)
    assert apply(tr, row(0), settings, now=stale_now) is None
    assert "autotrend_exit_monitor" not in tr


def test_vwap_and_option_signal_changes_do_not_trigger_exits():
    cases = [
        ("BUY", "BUY", "SELL"),
        ("BUY", "SELL", "BUY"),
        ("BUY", "SELL", "SELL"),
        ("SELL", "SELL", "BUY"),
        ("SELL", "BUY", "SELL"),
        ("SELL", "BUY", "BUY"),
    ]
    for direction, vwap, option in cases:
        tr = trade(direction)
        assert apply(tr, row(0, vwap=vwap, option=option)) is None


def test_price_vwap_is_not_an_exit_input():
    tr = trade("BUY")
    source = row(0)
    source["price"] = {"value": "100"}
    source["vWap"] = {"value": "200"}
    assert apply(tr, source) is None
