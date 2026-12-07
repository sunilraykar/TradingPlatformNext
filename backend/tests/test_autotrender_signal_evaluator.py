import pytest

from app.services.autotrender_signal_evaluator import evaluate_signal


def row(**overrides):
    value = {
        "call": 80,
        "put": 20,
        "price": 1000,
        "vwap": 999,
        "pcr": 1.2,
        "vWapSignal": "BUY",
        "optionSignal": "BUY",
    }
    value.update(overrides)
    return value


def test_bullish_matching_signals_and_pcr_are_eligible():
    result = evaluate_signal(row())
    assert result.eligible is True
    assert result.direction == "BUY"
    assert result.reason == "ELIGIBLE"


def test_bearish_matching_signals_and_pcr_are_eligible():
    result = evaluate_signal(row(call=20, put=80, pcr=0.8, vWapSignal="SELL", optionSignal="SELL"))
    assert result.eligible is True
    assert result.direction == "SELL"


def test_disagreeing_signals_fail_closed():
    result = evaluate_signal(row(optionSignal="SELL"))
    assert not result.eligible
    assert result.reason == "SIGNALS_DISAGREE"


def test_strength_threshold_is_strict():
    # 55/45 yields exactly 10 percentage points; must not pass a threshold of 10.
    result = evaluate_signal(row(call=55, put=45))
    assert not result.eligible
    assert result.reason == "STRENGTH_DIFFERENCE_NOT_ABOVE_THRESHOLD"


def test_vwap_buffer_includes_exact_boundary():
    # With price 1000, VWAP 999, the absolute gap is exactly 0.1%.
    result = evaluate_signal(row(price=1000, vwap=999))
    assert result.eligible
    assert result.direction == "BUY"


def test_pcr_threshold_is_strict():
    result = evaluate_signal(row(pcr=1.0))
    assert not result.eligible
    assert result.reason == "PCR_DIRECTION_CONDITION_FAILED"


def test_missing_or_zero_net_strength_inputs_fail_closed():
    for overrides in (
        {"call": None},
        {"put": None},
        {"call": 0, "put": 0},
        {"price": 0},
        {"vwap": None},
        {"pcr": None},
        {"vWapSignal": "WAIT"},
    ):
        result = evaluate_signal(row(**overrides))
        assert not result.eligible, overrides


def test_negative_strength_components_are_evaluated_by_absolute_magnitude():
    result = evaluate_signal(row(call=80, put=-20))
    assert result.eligible
    assert result.direction == "BUY"
    assert result.strength_difference == pytest.approx(60)
    assert result.entry_signal_snapshot["call_strength"] == 80
    assert result.entry_signal_snapshot["put_strength"] == 20
    assert result.entry_signal_snapshot["call_strength_percentage"] == pytest.approx(80)
    assert result.entry_signal_snapshot["put_strength_percentage"] == pytest.approx(20)
    assert result.entry_signal_snapshot["signed_strength_difference"] == pytest.approx(60)


def test_negative_call_strength_is_also_normalized_to_absolute_magnitude():
    result = evaluate_signal(row(call=-20, put=80, pcr=1.2))
    assert result.eligible
    assert result.strength_difference == pytest.approx(60)
    assert result.entry_signal_snapshot["call_strength"] == 20
    assert result.entry_signal_snapshot["put_strength"] == 80
    assert result.entry_signal_snapshot["call_strength_percentage"] == pytest.approx(20)
    assert result.entry_signal_snapshot["put_strength_percentage"] == pytest.approx(80)
    assert result.entry_signal_snapshot["signed_strength_difference"] == pytest.approx(-60)


def test_nested_autotrend_values_and_formatted_numbers_are_supported():
    result = evaluate_signal(row(
        call={"value": "1,000"},
        put={"value": "200"},
        price={"value": "1,49,640"},
        vwap={"value": "149,000"},
        pcr={"value": "1.4"},
        vWapSignal={"type": "BUY"},
        optionSignal={"type": "BUY"},
    ))
    assert not result.eligible  # price/VWAP gap exceeds the 0.1% threshold
    assert result.reason == "VWAP_GAP_ABOVE_THRESHOLD"



def test_direction_comes_from_matching_signals_not_strength_sign():
    # Put strength is larger, but matching BUY signals determine direction.
    result = evaluate_signal(row(call=20, put=80, pcr=1.5))
    assert result.eligible
    assert result.direction == "BUY"


def test_sell_direction_uses_put_pcr_threshold():
    # Call strength is larger, but matching SELL signals determine direction.
    result = evaluate_signal(row(
        call=80,
        put=20,
        pcr=0.7,
        vWapSignal="SELL",
        optionSignal="SELL",
    ))
    assert result.eligible
    assert result.direction == "SELL"


def test_pcr_confirmation_follows_signal_direction():
    # BUY signals require PCR strictly above Call PCR threshold,
    # regardless of which strength percentage is larger.
    result = evaluate_signal(row(call=20, put=80, pcr=1.0))
    assert not result.eligible
    assert result.reason == "PCR_DIRECTION_CONDITION_FAILED"


def test_vwap_buffer_rejects_values_above_point_one_percent():
    result = evaluate_signal(row(price=1000, vwap=998.99))
    assert not result.eligible
    assert result.reason == "VWAP_GAP_ABOVE_THRESHOLD"


def test_vwap_buffer_uses_price_as_denominator():
    result = evaluate_signal(row(price=1000, vwap=999))
    assert result.eligible
    assert result.direction == "BUY"
