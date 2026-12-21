from app.services import trade_terminal


def _mock_empty_strategy_settings(monkeypatch):
    class Result:
        def mappings(self):
            return self
        def all(self):
            return []

    class Connection:
        def execute(self, *args, **kwargs):
            return Result()
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    class Engine:
        def connect(self):
            return Connection()

    monkeypatch.setattr(trade_terminal, "get_engine", lambda: Engine())


def setup_function():
    trade_terminal._cache.clear()
    trade_terminal._dirty.clear()
    trade_terminal._persistence_error = None


def test_database_payload_excludes_live_quote_and_subscription_cache_fields():
    trade = {
        "trade_id": "trade-cache-only",
        "execution_mode": "PAPER",
        "instrument_symbol": "NIFTY26OCT25000CE",
        "status": "OPEN",
        "version": 1,
        "created_at": "2026-10-24T09:00:00+00:00",
        "updated_at": "2026-10-24T09:00:00+00:00",
        "last_price": 105.0,
        "unrealized_pnl": 250.0,
        "last_market_data_at": "2026-10-24T09:00:01+00:00",
        "quote_state": "LIVE",
        "subscription_mode": "quote",
        "subscribed": True,
    }

    row = trade_terminal._db_row(trade)
    payload = row["payload"]

    assert '"last_price"' not in payload
    assert '"unrealized_pnl"' not in payload
    assert '"last_market_data_at"' not in payload
    assert '"quote_state"' not in payload
    assert '"subscription_mode"' not in payload
    assert '"subscribed"' not in payload
    assert '"instrument_symbol"' in payload


def test_market_updates_do_not_persist(monkeypatch):
    trade_terminal._cache["trade-1"] = {
        "trade_id": "trade-1", "execution_mode": "PAPER", "status": "OPEN",
        "version": 1, "updated_at": "2026-01-01T00:00:00+00:00",
    }
    calls = []
    monkeypatch.setattr(trade_terminal, "_persist", lambda *args, **kwargs: calls.append(args))
    result = trade_terminal.update_market_state("trade-1", last_price=101.5)
    assert result["last_price"] == 101.5
    assert "unrealized_pnl" not in result
    assert calls == []


def test_quote_updates_matching_open_trade_in_memory_and_publishes(monkeypatch):
    trade_terminal._cache["trade-quote"] = {
        "trade_id": "trade-quote", "execution_mode": "PAPER", "status": "OPEN",
        "instrument_token": 123, "direction": "BUY", "quantity": 10,
        "entry_price": 100,
    }
    persisted = []
    published = []
    monkeypatch.setattr(trade_terminal, "_persist", lambda *args, **kwargs: persisted.append(args))
    monkeypatch.setattr(trade_terminal, "publish", lambda event: published.append(event))

    count = trade_terminal.apply_quote_to_open_trades({
        "instrument_token": 123, "last_price": 105, "received_at": "2026-10-24T09:00:00+00:00",
    })

    trade = trade_terminal.get_trade("trade-quote")
    assert count == 1
    assert trade["last_price"] == 105
    assert "unrealized_pnl" not in trade
    assert trade["quote_state"] == "LIVE"
    assert persisted == []
    assert published[-1]["type"] == "trade_quote"


def test_create_trade_is_paper_only_and_persists(monkeypatch):
    _mock_empty_strategy_settings(monkeypatch)
    calls = []
    monkeypatch.setattr(trade_terminal, "_persist", lambda trade, event, payload: calls.append((trade.copy(), event, payload)))
    trade = trade_terminal.create_trade({
        "execution_mode": "PAPER", "source": "MANUAL", "instrument_symbol": "NIFTY26OCT25000CE",
        "direction": "BUY", "quantity": 50,
    })
    assert trade["trade_id"]
    assert trade["execution_mode"] == "PAPER"
    assert trade["status"] == "OPEN"
    assert len(calls) == 1
    assert calls[0][1] == "TRADE_CREATED"


def test_live_creation_is_blocked(monkeypatch):
    monkeypatch.setattr(trade_terminal, "_persist", lambda *args, **kwargs: None)
    try:
        trade_terminal.create_trade({
            "execution_mode": "LIVE", "instrument_symbol": "NIFTY26OCT25000CE",
            "direction": "BUY", "quantity": 50,
        })
        assert False, "Live creation must be blocked"
    except ValueError as exc:
        assert "confirmed Kite entry fill" in str(exc)


def test_lifecycle_update_increments_version_and_persists(monkeypatch):
    calls = []
    monkeypatch.setattr(trade_terminal, "_persist", lambda trade, event, payload: calls.append((trade.copy(), event, payload)))
    trade_terminal._cache["trade-1"] = {
        "trade_id": "trade-1", "execution_mode": "PAPER", "status": "OPEN",
        "direction": "BUY", "quantity": 10, "open_quantity": 10, "entry_price": 100,
        "version": 2, "updated_at": "2026-01-01T00:00:00+00:00",
    }
    updated = trade_terminal.update_trade("trade-1", {
        "status": "CLOSED", "exit_price": 112, "average_exit_price": 112,
        "closed_quantity": 10, "open_quantity": 0, "realized_pnl": 999,
    }, event_type="TRADE_LIFECYCLE_CHANGED")
    assert updated["version"] == 3
    assert updated["status"] == "CLOSED"
    assert updated["quantity"] == 10
    assert "closed_quantity" not in updated
    assert "realized_pnl" not in updated
    assert calls[0][1] == "TRADE_LIFECYCLE_CHANGED"


def test_backend_calculates_realized_pnl_for_closed_sell(monkeypatch):
    monkeypatch.setattr(trade_terminal, "_persist", lambda *args, **kwargs: None)
    trade_terminal._cache["trade-sell-close"] = {
        "trade_id": "trade-sell-close", "execution_mode": "PAPER", "status": "OPEN",
        "direction": "SELL", "quantity": 25, "open_quantity": 25, "entry_price": 200,
        "version": 1, "updated_at": "2026-01-01T00:00:00+00:00",
    }
    updated = trade_terminal.update_trade("trade-sell-close", {
        "status": "CLOSED", "exit_price": 180, "average_exit_price": 180,
        "closed_quantity": 25, "open_quantity": 0, "realized_pnl": -500,
    })
    assert updated["quantity"] == 25
    assert "realized_pnl" not in updated
    assert "closed_quantity" not in updated


def test_paper_trade_can_be_closed_when_legacy_prices_are_missing(monkeypatch):
    monkeypatch.setattr(trade_terminal, "_persist", lambda *args, **kwargs: None)
    trade_terminal._cache["trade-invalid-close"] = {
        "trade_id": "trade-invalid-close", "execution_mode": "PAPER", "status": "OPEN",
        "direction": "BUY", "quantity": 10, "version": 1,
        "updated_at": "2026-01-01T00:00:00+00:00",
    }
    closed = trade_terminal.update_trade("trade-invalid-close", {"status": "CLOSED"})
    assert closed["status"] == "CLOSED"
    assert closed.get("gross_realized_pnl") is None


def test_dirty_trade_retries(monkeypatch):
    trade_terminal._cache["trade-1"] = {
        "trade_id": "trade-1", "execution_mode": "PAPER", "status": "OPEN",
        "version": 1, "updated_at": "2026-01-01T00:00:00+00:00",
    }
    trade_terminal._dirty.add("trade-1")
    calls = []
    monkeypatch.setattr(trade_terminal, "_persist", lambda trade, event, payload: calls.append(trade["trade_id"]))
    result = trade_terminal.retry_dirty()
    assert result["persisted"] == 1
    assert calls == ["trade-1"]


def test_live_position_reconciliation_is_idempotent(monkeypatch):
    calls = []
    monkeypatch.setattr(trade_terminal, "_persist", lambda trade, event, payload: calls.append((trade["trade_id"], event)))
    position = {
        "exchange": "NFO", "tradingsymbol": "NIFTY26OCT25000CE",
        "product": "MIS", "quantity": 50, "average_price": 100, "last_price": 105,
        "pnl": 250,
    }
    first = trade_terminal.reconcile_live_positions([position])
    second = trade_terminal.reconcile_live_positions([position])
    assert first["created"] == 1
    assert second["created"] == 0
    assert len([t for t in trade_terminal._cache.values() if t.get("source") == "KITE_POSITION"]) == 1
    assert len(calls) == 1
    trade = next(t for t in trade_terminal._cache.values() if t.get("source") == "KITE_POSITION")
    assert trade["execution_mode"] == "LIVE"
    assert trade["broker_pnl"] == 250


def test_flattened_live_position_is_durably_closed(monkeypatch):
    calls = []
    monkeypatch.setattr(trade_terminal, "_persist", lambda trade, event, payload: calls.append((trade.copy(), event)))
    position = {"exchange": "NFO", "tradingsymbol": "NIFTY26OCT25000CE", "product": "MIS", "quantity": 50}
    trade_terminal.reconcile_live_positions([position])
    result = trade_terminal.reconcile_live_positions([])
    trade = next(t for t in trade_terminal._cache.values() if t.get("source") == "KITE_POSITION")
    assert result["closed"] == 1
    assert trade["status"] == "CLOSED"
    assert trade["quantity"] == 50
    assert "open_quantity" not in trade
    assert calls[-1][1] == "BROKER_POSITION_FLATTENED"


def test_create_trade_is_idempotent_for_same_request_key(monkeypatch):
    _mock_empty_strategy_settings(monkeypatch)
    calls = []
    monkeypatch.setattr(trade_terminal, "_persist", lambda trade, event, payload: calls.append(event))
    payload = {
        "idempotency_key": "manual-trade-request-001",
        "execution_mode": "PAPER", "source": "MANUAL",
        "instrument_symbol": "NIFTY26OCT25000CE", "direction": "BUY", "quantity": 50,
    }
    first = trade_terminal.create_trade(payload)
    second = trade_terminal.create_trade(payload)
    assert first["trade_id"] == second["trade_id"]
    assert len([t for t in trade_terminal._cache.values() if t.get("idempotency_key") == payload["idempotency_key"]]) == 1
    assert calls == ["TRADE_CREATED"]

def test_restore_open_trade_preserves_and_applies_existing_cached_quote(monkeypatch):
    """Restoring subscriptions must not wipe a valid LTP already in memory."""
    import app.services.trade_terminal as terminal
    from app.services.live_quotes import live_quotes

    live_quotes.clear()
    terminal._cache.clear()
    terminal._dirty.clear()
    terminal._cache["trade-cached-ltp"] = {
        "trade_id": "trade-cached-ltp",
        "execution_mode": "PAPER",
        "status": "OPEN",
        "instrument_symbol": "INFY",
        "exchange": "NSE",
        "instrument_token": 408065,
        "last_price": 1153.80,
        "direction": "BUY",
        "quantity": 1,
        "entry_price": 1100,
        "unrealized_pnl": 53.80,
    }
    live_quotes.update(408065, {"last_price": 1153.80})

    class Result:
        def first(self):
            return (408065,)

    class Connection:
        def execute(self, *args, **kwargs):
            return Result()
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    class Engine:
        def connect(self):
            return Connection()

    monkeypatch.setattr(terminal, "get_engine", lambda: Engine())
    monkeypatch.setattr(terminal.live_market_data, "subscribe", lambda *args, **kwargs: {"state": "connected"})
    monkeypatch.setattr(terminal, "publish", lambda event: None)

    result = terminal.subscribe_open_trades()
    restored = terminal.get_trade("trade-cached-ltp")

    assert result == {"subscribed": 1, "unresolved": 0}
    assert restored["instrument_token"] == 408065
    assert restored["last_price"] == 1153.80
    assert restored["quote_state"] == "LIVE"
    assert "unrealized_pnl" not in restored

    monkeypatch.undo()
    live_quotes.clear()
    terminal._cache.clear()
    terminal._dirty.clear()


def test_paper_market_close_uses_last_price_even_when_quote_is_stale(monkeypatch):
    from datetime import UTC, datetime, timedelta

    monkeypatch.setattr(trade_terminal, "_persist", lambda *args, **kwargs: None)
    monkeypatch.setattr(trade_terminal, "publish", lambda event: None)
    trade_terminal._cache["stale-close"] = {
        "trade_id": "stale-close",
        "execution_mode": "PAPER",
        "status": "OPEN",
        "direction": "BUY",
        "quantity": 10,
        "open_quantity": 10,
        "entry_price": 100.0,
        "average_entry_price": 100.0,
        "last_price": 105.0,
        "last_market_data_at": (datetime.now(UTC) - timedelta(minutes=2)).isoformat(),
    }

    closed = trade_terminal.update_trade("stale-close", {
        "status": "CLOSED",
        "exit_price": 100.0,
        "average_exit_price": 100.0,
        "closed_quantity": 10,
        "open_quantity": 0,
        "exit_method": "PAPER_MARKET_SIMULATION",
    })

    assert closed["exit_price"] == 105.0
    assert closed["average_exit_price"] == 105.0
    assert closed["gross_realized_pnl"] == 50.0


def test_paper_market_close_uses_fresh_backend_quote_for_realized_pnl(monkeypatch):
    from datetime import UTC, datetime

    persisted = []
    monkeypatch.setattr(trade_terminal, "_persist", lambda trade, event, payload: persisted.append((trade.copy(), event)))
    monkeypatch.setattr(trade_terminal, "publish", lambda event: None)
    trade_terminal._cache["fresh-close"] = {
        "trade_id": "fresh-close",
        "execution_mode": "PAPER",
        "status": "OPEN",
        "direction": "BUY",
        "quantity": 10,
        "open_quantity": 10,
        "entry_price": 100.0,
        "average_entry_price": 100.0,
        "last_price": 112.5,
        "last_market_data_at": datetime.now(UTC).isoformat(),
    }

    closed = trade_terminal.update_trade("fresh-close", {
        "status": "CLOSED",
        "exit_price": 100.0,
        "average_exit_price": 100.0,
        "closed_quantity": 10,
        "open_quantity": 0,
        "exit_method": "PAPER_MARKET_SIMULATION",
    })

    assert closed["exit_price"] == 112.5
    assert closed["average_exit_price"] == 112.5
    assert closed["quantity"] == 10
    assert "closed_quantity" not in closed
    assert "realized_pnl" not in closed
    assert persisted and persisted[-1][1] == "TRADE_UPDATED"



def test_m_ttts_moves_stop_only_with_target_and_keeps_trail_counts_synchronized(monkeypatch):
    updates = []
    monkeypatch.setattr(
        trade_terminal,
        "update_trade",
        lambda trade_id, values, event_type=None: updates.append(dict(values)),
    )
    trade = {
        "trade_id": "m-ttts-sync",
        "execution_mode": "PAPER",
        "status": "OPEN",
        "direction": "BUY",
        "quantity": 1,
        "open_quantity": 1,
        "entry_price": 100.0,
        "average_entry_price": 100.0,
        "target": 110.0,
        "stop_loss": None,
        "favorable_price": 100.0,
        "trailing_active": False,
        "target_trail_count": 0,
        "stop_loss_trail_count": 0,
        "trailing_strategy": "M-TTTS",
        "target_stop_loss_settings": {
            "trailingDistance": 5,
            "trailingDistanceType": "POINTS",
            "trailingTarget": 10,
            "trailingTargetType": "POINTS",
        },
    }

    # First target is reached: target advances once and SL is established once.
    trade["favorable_price"] = 110.0
    trade["last_price"] = 110.0
    trade_terminal._manage_paper_trade_risk(trade, 110.0, "2026-10-30T10:00:00")
    first = updates[-1]
    assert first["target"] == 120.0
    assert first["stop_loss"] == 105.0
    assert first["target_trail_count"] == 1
    assert first["stop_loss_trail_count"] == 1

    # Price improves but does not reach the next target: SL and both counters stay put.
    trade.update({
        "target": first["target"],
        "stop_loss": first["stop_loss"],
        "target_trail_count": first["target_trail_count"],
        "stop_loss_trail_count": first["stop_loss_trail_count"],
        "trailing_active": True,
        "favorable_price": 110.0,
    })
    before = len(updates)
    trade_terminal._manage_paper_trade_risk(trade, 115.0, "2026-10-30T10:01:00")
    assert len(updates) == before + 1
    assert "stop_loss" not in updates[-1]
    assert "target_trail_count" not in updates[-1]
    assert "stop_loss_trail_count" not in updates[-1]

    # A quote gap crossing two target levels produces two paired trail events.
    trade.update({
        "target": 120.0,
        "stop_loss": 105.0,
        "target_trail_count": 1,
        "stop_loss_trail_count": 1,
        "trailing_active": True,
        "favorable_price": 115.0,
    })
    trade_terminal._manage_paper_trade_risk(trade, 135.0, "2026-10-30T10:02:00")
    last = updates[-1]
    assert last["target"] == 140.0
    assert last["stop_loss"] == 125.0
    assert last["target_trail_count"] == 3
    assert last["stop_loss_trail_count"] == 3


def test_m_ttts_reduces_trailing_distance_by_five_when_buy_sl_would_cross_entry(monkeypatch):
    updates = []
    monkeypatch.setattr(
        trade_terminal,
        "update_trade",
        lambda trade_id, values, event_type=None: updates.append(dict(values)),
    )
    trade = {
        "trade_id": "m-ttts-buy-entry-floor",
        "execution_mode": "PAPER",
        "status": "OPEN",
        "direction": "BUY",
        "quantity": 1,
        "entry_price": 43.0,
        "average_entry_price": 43.0,
        "target": 46.6,
        "stop_loss": None,
        "favorable_price": 43.0,
        "trailing_active": False,
        "target_trail_count": 0,
        "stop_loss_trail_count": 0,
        "trailing_strategy": "M-TTTS",
        "target_stop_loss_settings": {
            "trailingDistance": 5,
            "trailingDistanceType": "POINTS",
            "trailingTarget": 10,
            "trailingTargetType": "POINTS",
        },
    }

    trade_terminal._manage_paper_trade_risk(trade, 46.6, "2026-11-23T10:00:00")

    assert updates[-1]["target"] == 56.6
    # Original SL would be 41.6; reducing distance from 5 to 0 puts it at
    # the previous target milestone, safely above the BUY entry.
    assert updates[-1]["stop_loss"] == 46.6
    assert updates[-1]["target_trail_count"] == 1
    assert updates[-1]["stop_loss_trail_count"] == 1


def test_m_ttts_reduces_trailing_distance_by_five_when_sell_sl_would_cross_entry(monkeypatch):
    updates = []
    monkeypatch.setattr(
        trade_terminal,
        "update_trade",
        lambda trade_id, values, event_type=None: updates.append(dict(values)),
    )
    trade = {
        "trade_id": "m-ttts-sell-entry-ceiling",
        "execution_mode": "PAPER",
        "status": "OPEN",
        "direction": "SELL",
        "quantity": 1,
        "entry_price": 43.0,
        "average_entry_price": 43.0,
        "target": 39.0,
        "stop_loss": None,
        "favorable_price": 43.0,
        "trailing_active": False,
        "target_trail_count": 0,
        "stop_loss_trail_count": 0,
        "trailing_strategy": "M-TTTS",
        "target_stop_loss_settings": {
            "trailingDistance": 5,
            "trailingDistanceType": "POINTS",
            "trailingTarget": 10,
            "trailingTargetType": "POINTS",
        },
    }

    trade_terminal._manage_paper_trade_risk(trade, 39.0, "2026-11-23T10:00:00")

    assert updates[-1]["target"] == 29.0
    # Original SL would be 44; reducing distance from 5 to 0 puts it at
    # the previous target milestone, safely below the SELL entry.
    assert updates[-1]["stop_loss"] == 39.0
    assert updates[-1]["target_trail_count"] == 1
    assert updates[-1]["stop_loss_trail_count"] == 1


def test_m_ttts_entry_price_is_a_hard_boundary_when_five_point_reduction_is_insufficient(monkeypatch):
    updates = []
    monkeypatch.setattr(
        trade_terminal,
        "update_trade",
        lambda trade_id, values, event_type=None: updates.append(dict(values)),
    )
    trade = {
        "trade_id": "m-ttts-entry-hard-boundary",
        "execution_mode": "PAPER",
        "status": "OPEN",
        "direction": "BUY",
        "quantity": 1,
        "entry_price": 100.0,
        "average_entry_price": 100.0,
        "target": 103.0,
        "stop_loss": None,
        "favorable_price": 100.0,
        "trailing_active": False,
        "target_trail_count": 0,
        "stop_loss_trail_count": 0,
        "trailing_strategy": "M-TTTS",
        "target_stop_loss_settings": {
            "trailingDistance": 20,
            "trailingDistanceType": "POINTS",
            "trailingTarget": 10,
            "trailingTargetType": "POINTS",
        },
    }

    trade_terminal._manage_paper_trade_risk(trade, 103.0, "2026-11-23T10:00:00")

    # 20 - 5 = 15 still crosses entry; the hard BUY floor is entry.
    assert updates[-1]["stop_loss"] == 100.0

def test_m_ttts_preserves_and_executes_manual_stop_before_first_target(monkeypatch):
    updates = []
    monkeypatch.setattr(
        trade_terminal,
        "update_trade",
        lambda trade_id, values, event_type=None: updates.append(dict(values)),
    )
    trade = {
        "trade_id": "m-ttts-manual-sl",
        "execution_mode": "PAPER",
        "status": "OPEN",
        "direction": "BUY",
        "quantity": 65,
        "open_quantity": 65,
        "entry_price": 107.10,
        "average_entry_price": 107.10,
        "target": 128.52,
        "stop_loss": 50.0,
        "favorable_price": 107.10,
        "trailing_active": False,
        "trailing_strategy": "M-TTTS",
        "target_stop_loss_settings": {
            "trailingDistance": 5,
            "trailingDistanceType": "POINTS",
            "trailingTarget": 10,
            "trailingTargetType": "POINTS",
        },
    }

    trade_terminal._manage_paper_trade_risk(
        trade, 32.95, "2026-11-23T10:41:00+05:30"
    )

    assert updates
    assert updates[-1]["status"] == "CLOSED"
    assert updates[-1]["exit_price"] == 32.95
    assert updates[-1]["exit_method"] == "STOP_LOSS"
    assert updates[-1]["auto_exit_reason"] == "MANUAL_STOP_LOSS_BREACHED"


def test_m_ttts_does_not_create_an_initial_stop_when_none_is_supplied(monkeypatch):
    _mock_empty_strategy_settings(monkeypatch)
    monkeypatch.setattr(trade_terminal, "_persist", lambda *args, **kwargs: None)
    trade = trade_terminal.create_trade({
        "execution_mode": "PAPER",
        "source": "MANUAL",
        "instrument_symbol": "NIFTY26NOV25700CE",
        "direction": "BUY",
        "quantity": 65,
        "entry_price": 107.10,
        "target": 128.52,
        "trailing_strategy": "M-TTTS",
    })
    assert trade["stop_loss"] is None


def test_m_ttts_preserves_a_manually_supplied_initial_stop(monkeypatch):
    _mock_empty_strategy_settings(monkeypatch)
    monkeypatch.setattr(trade_terminal, "_persist", lambda *args, **kwargs: None)
    trade = trade_terminal.create_trade({
        "execution_mode": "PAPER",
        "source": "MANUAL",
        "instrument_symbol": "NIFTY26NOV25700CE",
        "direction": "BUY",
        "quantity": 65,
        "entry_price": 107.10,
        "target": 128.52,
        "stop_loss": 50.0,
        "trailing_strategy": "M-TTTS",
    })
    assert trade["stop_loss"] == 50.0


def test_paper_close_calculates_gross_realized_pnl_for_buy_and_sell(monkeypatch):
    monkeypatch.setattr(trade_terminal, "_persist", lambda *args, **kwargs: None)
    for trade_id, direction, expected in (
        ("paper-buy-pnl", "BUY", 125.0),
        ("paper-sell-pnl", "SELL", 125.0),
    ):
        trade_terminal._cache[trade_id] = {
            "trade_id": trade_id, "execution_mode": "PAPER", "status": "OPEN",
            "direction": direction, "quantity": 25, "entry_price": 100.0,
            "version": 1, "updated_at": "2026-01-01T00:00:00+00:00",
        }
        exit_price = 105.0 if direction == "BUY" else 95.0
        closed = trade_terminal.update_trade(trade_id, {
            "status": "CLOSED", "exit_price": exit_price,
            "average_exit_price": exit_price, "exit_reason": "Test close",
        })
        assert closed["gross_realized_pnl"] == expected


def test_idempotency_key_blocks_only_active_trade_and_allows_reentry_after_close(monkeypatch):
    _mock_empty_strategy_settings(monkeypatch)
    monkeypatch.setattr(trade_terminal, "_persist", lambda *args, **kwargs: None)
    monkeypatch.setattr(trade_terminal, "publish", lambda event: None)
    trade_terminal._cache.clear()
    trade_terminal._dirty.clear()

    payload = {
        "idempotency_key": "123456789",
        "execution_mode": "PAPER",
        "source": "SWING",
        "instrument_symbol": "ABCAPITAL",
        "instrument_token": 123456789,
        "direction": "BUY",
        "quantity": 1,
        "entry_price": 100.0,
    }

    first = trade_terminal.create_trade(payload)
    duplicate = trade_terminal.create_trade(payload)
    assert duplicate["trade_id"] == first["trade_id"]
    assert len(trade_terminal._cache) == 1

    closed = trade_terminal.update_trade(first["trade_id"], {
        "status": "CLOSED",
        "exit_price": 105.0,
        "exit_reason": "Test close",
    })
    assert closed["status"] == "CLOSED"

    second = trade_terminal.create_trade(payload)
    assert second["trade_id"] != first["trade_id"]
    assert second["status"] == "OPEN"
    assert trade_terminal.get_trade(first["trade_id"])["status"] == "CLOSED"
    assert len(trade_terminal._cache) == 2

    trade_terminal._cache.clear()
    trade_terminal._dirty.clear()
