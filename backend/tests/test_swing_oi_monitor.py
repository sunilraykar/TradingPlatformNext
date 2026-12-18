from app.services.swing_oi_monitor import (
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
    assert state["stop_loss"] == 109


def test_bearish_initial_target_uses_next_lower_strike_when_spot_below_atm():
    state = _initial_state(_rows(), 109, False)
    assert state["target_strike"] == 100
    assert state["target"] == 99
    assert state["stop_loss"] == 111


def test_final_concentration_is_outermost_local_peak_in_trade_direction():
    assert _final_concentration(_rows(), 110, True) == 130
    assert _final_concentration(_rows(), 130, False) == 130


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
