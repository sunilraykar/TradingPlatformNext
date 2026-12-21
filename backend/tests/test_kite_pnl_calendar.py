from datetime import date, datetime

from app.services.kite_pnl_calendar import _merge_daily_rows


def test_merge_uses_terminal_history_for_missing_snapshot_dates():
    snapshot_rows = [
        {
            "trade_date": date(2026, 12, 21),
            "gross_realized_pnl": 0,
            "realized_instruments": 0,
            "captured_at": datetime(2026, 12, 21, 10, 0),
        }
    ]
    terminal_rows = [
        {
            "trade_date": date(2026, 12, 18),
            "gross_realized_pnl": 1250.5,
            "realized_instruments": 2,
            "captured_at": datetime(2026, 12, 18, 10, 30),
        },
        {
            "trade_date": date(2026, 12, 21),
            "gross_realized_pnl": 999,
            "realized_instruments": 1,
            "captured_at": datetime(2026, 12, 21, 10, 31),
        },
    ]

    result = _merge_daily_rows(snapshot_rows, terminal_rows)

    assert [row["date"] for row in result] == ["2026-12-18", "2026-12-21"]
    assert result[0]["gross_realized_pnl"] == 1250.5
    assert result[0]["source"] == "KITE_TERMINAL_TRADEBOOK"
    assert result[1]["gross_realized_pnl"] == 0
    assert result[1]["source"] == "KITE_POSITIONS"


def test_merge_returns_empty_when_no_sources_have_records():
    assert _merge_daily_rows([], []) == []
