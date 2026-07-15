"""
Local SQLite storage for TradingAgents signals.

This is a pure research log: ticker, date, rating, and the full reasoning
text behind each decision — plus, when the agents provide them, the
optional entry price / stop-loss / price target levels. It never stores
order/execution data, because none is ever created — fetch_signals.py
only calls `propagate()`.
"""
import sqlite3
from contextlib import closing

SCHEMA = """
CREATE TABLE IF NOT EXISTS signals (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    run_timestamp   TEXT NOT NULL,
    ticker          TEXT NOT NULL,
    trade_date      TEXT NOT NULL,
    rating          TEXT NOT NULL,
    final_decision  TEXT,
    market_report   TEXT,
    sentiment_report TEXT,
    news_report     TEXT,
    fundamentals_report TEXT,
    llm_provider    TEXT,
    deep_model      TEXT,
    quick_model     TEXT
);
"""

# Columns added after the initial release. Each is added with its own
# ALTER TABLE so existing signals.db files upgrade in place instead of
# needing to be deleted and recreated.
NEW_COLUMNS = {
    "trader_plan": "TEXT",
    "entry_price": "REAL",
    "stop_loss": "REAL",
    "price_target": "REAL",
    "time_horizon": "TEXT",
    "outcome": "TEXT",        # NULL until settled, then 'win' or 'loss' — never flips back
    "settled_price": "REAL",
    "settled_at": "TEXT",
    "entered_at": "TEXT",     # date the price first reached entry_price; NULL = not yet entered
    "entered_price": "REAL",  # actual price on the day entry was reached (for the record)
    # The Trader's own action (Buy/Hold/Sell), which is NOT always the same as
    # the Portfolio Manager's five-tier rating. A Trader that says Hold has
    # proposed no position, so it should carry no entry/stop/target — even if
    # the PM rates the name Overweight. Storing both lets us tell them apart.
    "trader_action": "TEXT",
}


def init_db(db_path: str) -> None:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(SCHEMA)
        for col, coltype in NEW_COLUMNS.items():
            try:
                conn.execute(f"ALTER TABLE signals ADD COLUMN {col} {coltype}")
            except sqlite3.OperationalError:
                pass  # column already exists
        conn.commit()


def save_signal(db_path: str, **fields) -> None:
    cols = ", ".join(fields.keys())
    placeholders = ", ".join("?" for _ in fields)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(
            f"INSERT INTO signals ({cols}) VALUES ({placeholders})",
            tuple(fields.values()),
        )
        conn.commit()


def fetch_all(db_path: str) -> list[dict]:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT * FROM signals ORDER BY run_timestamp DESC"
        ).fetchall()
        return [dict(r) for r in rows]
