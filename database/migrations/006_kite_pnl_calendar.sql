-- Daily gross realised Kite P&L snapshots for the P&L calendar.
-- One row per Kite account and trading date; values are refreshed during the session.
CREATE TABLE IF NOT EXISTS kite_daily_realized_pnl (
    account_id VARCHAR(64) NOT NULL,
    trade_date DATE NOT NULL,
    gross_realized_pnl DECIMAL(18, 2) NOT NULL DEFAULT 0,
    realized_instruments INT UNSIGNED NOT NULL DEFAULT 0,
    captured_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
        ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (account_id, trade_date),
    KEY ix_kite_daily_pnl_date (trade_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
