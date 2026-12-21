from app.services import active_trade_monitor


def test_status_field_is_selected_by_swing_side():
    assert active_trade_monitor._status_field("BULLISH") == "S_OI_Status"
    assert active_trade_monitor._status_field("BEARISH") == "R_OI_Status"


def test_status_transition_requires_previous_strong_or_wtt_state():
    assert active_trade_monitor._status_transition("STRONG", "WTB")
    assert active_trade_monitor._status_transition("WTT", "WTB")
    assert active_trade_monitor._status_transition("STRONG/WTT", "WTB")
    assert not active_trade_monitor._status_transition(None, "WTB")
    assert not active_trade_monitor._status_transition("WTB", "WTB")
    assert not active_trade_monitor._status_transition("STRONG", "WTT")


def test_target_direction_is_side_specific():
    assert active_trade_monitor._target_reached("BULLISH", 110, 110)
    assert active_trade_monitor._target_reached("BEARISH", 90, 90)
    assert not active_trade_monitor._target_reached("BULLISH", 109.99, 110)
    assert not active_trade_monitor._target_reached("BEARISH", 90.01, 90)


def test_extract_snapshot_uses_latest_rs_status_record():
    payload = {
        "FetchTime": "2026-12-21 10:00:00",
        "Price_S": "123.45",
        "RS_Status": [
            {"S_OI_Status": "WTT"},
            {"S_OI_Status": "STRONG"},
        ],
        "symbolMarketDirection": {
            "marketDirection": "Bullish",
            "reversalModel": {"supportTarget": 130},
        },
    }
    result = active_trade_monitor._extract_snapshot(payload, "ABC", "BULLISH")
    assert result["status"] == "STRONG"
    assert result["price"] == 123.45
    assert result["fetch_time"] == "2026-12-21 10:00:00"


def test_extract_snapshot_accepts_wrapped_data_response():
    payload = {
        "data": {
            "FetchTime": "2026-12-21 10:00:00",
            "Price_S": 123,
            "RS_Status": [{"R_OI_Status": "WTB"}],
        }
    }
    result = active_trade_monitor._extract_snapshot(payload, "ABC", "BEARISH")
    assert result["status"] == "WTB"
