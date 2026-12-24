from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.services.market_regime_worker import _analyze_history, _chain_metrics


def _history():
    start = datetime(2026, 12, 24, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
    return [
        {
            "observed_at": start + timedelta(minutes=3 * index),
            "spot_price": 26000 + (index % 2) * 12,
            "support_strike": 25900,
            "resistance_strike": 26100,
            "support_oi": 120000,
            "resistance_oi": 130000,
            "put_oi_total": 400000,
            "call_oi_total": 420000,
        }
        for index in range(6)
    ]


def test_chain_metrics_uses_apiplatform_price_and_oi_fields():
    result = _chain_metrics({
        "Price_S": 26000,
        "OptionChain": [
            {"strike": 25900, "callOI": 100, "putOI": 900},
            {"strike": 26000, "callOI": 200, "putOI": 250},
            {"strike": 26100, "callOI": 1000, "putOI": 50},
        ],
    })
    assert result["spot_price"] == 26000
    assert result["support_strike"] == 25900
    assert result["resistance_strike"] == 26100


def test_consolidation_score_requires_minimum_history():
    result = _analyze_history(_history()[:3])
    assert result["regime"] == "INSUFFICIENT_DATA"
    assert result["score"] is None


def test_stable_walls_and_compressed_price_range_classify_consolidation():
    result = _analyze_history(_history())
    assert result["regime"] == "CONSOLIDATING"
    assert result["score"] >= 65
    assert result["support"] == 25900
    assert result["resistance"] == 26100


def test_directional_move_does_not_get_consolidation_label():
    history = _history()
    for index, row in enumerate(history):
        row["spot_price"] = 26000 + index * 100
    result = _analyze_history(history)
    assert result["regime"] == "DIRECTIONAL_UP"
