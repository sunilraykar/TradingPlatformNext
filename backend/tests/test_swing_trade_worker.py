from app.services import swing_trade_worker


def test_bullish_trigger_activates_at_or_below_support():
    assert swing_trade_worker._triggered(
        {"Price-S": 99.5, "S_OI_Reversal": 100}, "bullish"
    )
    assert swing_trade_worker._triggered(
        {"Price-S": 100, "S_OI_Reversal": 100}, "bullish"
    )


def test_bullish_trigger_is_inactive_above_support():
    assert not swing_trade_worker._triggered(
        {"Price-S": 100.1, "S_OI_Reversal": 100}, "bullish"
    )


def test_bearish_trigger_activates_at_or_above_resistance():
    assert swing_trade_worker._triggered(
        {"Price-S": 101, "R_OI_Reversal": 100}, "bearish"
    )
    assert swing_trade_worker._triggered(
        {"Price-S": 100, "R_OI_Reversal": 100}, "bearish"
    )


def test_bearish_trigger_is_inactive_below_resistance():
    assert not swing_trade_worker._triggered(
        {"Price-S": 99.9, "R_OI_Reversal": 100}, "bearish"
    )


def test_provider_breakdown_and_breakout_are_immediate_triggers():
    assert swing_trade_worker._triggered(
        {"Price-S": 101, "S_OI_Reversal": "BREAK DOWN"}, "bullish"
    )
    assert swing_trade_worker._triggered(
        {"Price-S": 99, "R_OI_Reversal": "BREAK OUT"}, "bearish"
    )


def test_missing_cmp_does_not_activate_trigger():
    assert not swing_trade_worker._triggered(
        {"Price-S": None, "S_OI_Reversal": "BREAK DOWN"}, "bullish"
    )
