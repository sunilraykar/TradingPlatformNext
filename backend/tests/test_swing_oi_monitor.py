from app.services.swing_oi_monitor import (
    _chain_spot_matches_quote,
    _close_for_oi_stop_if_breached,
    _final_concentration,
    _initial_state,
    _strictly_crossed,
)


def _rows():
    return [
        {"strike": 100, "callOI": 10, "putOI": 40, "calReversal": 101, "putReversal": 99},
        {"strike": 110, "callOI": 80, "putOI": 30, "calReversal": 111, "putReversal": 109},
        {"strike": 120, "callOI": 25, "putOI": 90, "calReversal": 121, "putReversal": 119},
        {"strike": 130, "callOI": 100, "putOI": 20, "calReversal": 131, "putReversal": 129},
        {"strike": 140, "callOI": 15, "putOI": 70, "calReversal": 141, "putReversal": 139},
    ]


def test_bullish_initial_target_uses_next_strike_when_spot_already_above_atm():
    state = _initial_state(_rows(), 111, True)
    assert state["target_strike"] == 120
    assert state["target"] == 121
    assert state["stop_loss"] == 99


def test_bearish_initial_target_uses_next_lower_strike_when_spot_below_atm():
    state = _initial_state(_rows(), 109, False)
    assert state["target_strike"] == 100
    assert state["target"] == 99
    assert state["stop_loss"] == 121


def test_final_concentration_is_outermost_local_peak_in_trade_direction():
    assert _final_concentration(_rows(), 110, True) == 130
    assert _final_concentration(_rows(), 130, False) == 100


def test_strict_crossing_does_not_trigger_on_touch():
    assert not _strictly_crossed(True, 100, 110, 110)
    assert _strictly_crossed(True, 110, 111, 110)
    assert not _strictly_crossed(False, 120, 110, 110)
    assert _strictly_crossed(False, 110, 109, 110)


def test_crossing_requires_previous_spot_on_or_before_checkpoint():
    assert _strictly_crossed(True, 109, 111, 110)
    assert not _strictly_crossed(True, 111, 112, 110)
    assert _strictly_crossed(False, 111, 109, 110)
    assert not _strictly_crossed(False, 109, 108, 110)



def test_initial_state_rejects_bullish_stop_on_wrong_side_of_spot():
    rows = _rows()
    rows[0]["putReversal"] = 112
    assert _initial_state(rows, 111, True) is None


def test_initial_state_rejects_bearish_stop_on_wrong_side_of_spot():
    rows = _rows()
    rows[2]["calReversal"] = 108
    assert _initial_state(rows, 109, False) is None


def test_chain_spot_must_match_recent_kite_spot_within_tolerance():
    assert _chain_spot_matches_quote(100.5, 100)
    assert not _chain_spot_matches_quote(101, 100)
    assert not _chain_spot_matches_quote(0, 100)


def test_oi_stop_exit_uses_traded_instrument_ltp(monkeypatch):
    calls = []
    monkeypatch.setattr(
        "app.services.swing_oi_monitor.trade_terminal.get_trade",
        lambda trade_id: {"trade_id": trade_id, "last_price": 95.5},
    )
    monkeypatch.setattr(
        "app.services.swing_oi_monitor.trade_terminal.update_trade",
        lambda trade_id, updates, event_type: calls.append((trade_id, updates, event_type)),
    )
    trade = {"trade_id": "test-buy", "direction": "BUY"}
    assert _close_for_oi_stop_if_breached(trade, 89, 90)
    assert calls[0][1]["exit_price"] == 95.5
    assert calls[0][1]["exit_method"] == "OI_SPOT_STOP_LOSS"


def test_oi_stop_exit_does_not_close_without_contract_ltp(monkeypatch):
    calls = []
    monkeypatch.setattr(
        "app.services.swing_oi_monitor.trade_terminal.get_trade",
        lambda trade_id: {"trade_id": trade_id, "last_price": None},
    )
    monkeypatch.setattr(
        "app.services.swing_oi_monitor.trade_terminal.update_trade",
        lambda *args, **kwargs: calls.append(args),
    )
    trade = {"trade_id": "test-buy", "direction": "BUY"}
    assert not _close_for_oi_stop_if_breached(trade, 89, 90)
    assert calls == []
