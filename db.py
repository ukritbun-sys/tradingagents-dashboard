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

CREATE TABLE IF NOT EXISTS agent_grades (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    run_timestamp           TEXT NOT NULL,
    generated_at            TEXT,
    sample_size_total       INTEGER,
    overall_notes           TEXT,
    insufficient_data_roles TEXT,
    agent_name              TEXT,
    grade                   TEXT,
    sample_size             INTEGER,
    recommendation          TEXT,
    strengths               TEXT,
    weaknesses              TEXT,
    feedback_for_user       TEXT,
    proposed_replacement    TEXT
);

CREATE TABLE IF NOT EXISTS screened_tickers (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    run_timestamp    TEXT NOT NULL,
    curr_date        TEXT,
    risk_profile     TEXT,
    ticker           TEXT NOT NULL,
    company_name     TEXT,
    industry         TEXT,
    catalyst_summary TEXT,
    news_confidence  TEXT,
    market_cap       REAL,
    beta             REAL,
    risk_fit         INTEGER
);

-- A team is just a name plus which of the 4 pluggable analysts it runs
-- (stages 2-7 of the pipeline — researchers, manager, trader, risk debate,
-- portfolio manager, Optimization Agent — are structurally fixed and the
-- same for every team; see tradingagents/graph/setup.py).
CREATE TABLE IF NOT EXISTS teams (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL UNIQUE,
    analysts    TEXT NOT NULL,
    created_at  TEXT NOT NULL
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
    # Simplified Chinese translations (see translate.py). Populated only when
    # a run's translation pass succeeds; NULL on older rows and on any row
    # where translation failed — the dashboard falls back to the English
    # column in that case, it never blocks on a missing translation.
    "final_decision_zh": "TEXT",
    "market_report_zh": "TEXT",
    "sentiment_report_zh": "TEXT",
    "news_report_zh": "TEXT",
    "fundamentals_report_zh": "TEXT",
    "trader_plan_zh": "TEXT",
    # Which team (see the teams table) produced this signal. NULL for runs
    # made without --team — shown in the dashboard as an implicit "Default
    # Team" so older/untagged history stays visible rather than orphaned.
    "team_name": "TEXT",
}

# Same append-only-migration approach as NEW_COLUMNS, for the two tables
# added after agent_grades/screened_tickers already had rows logged.
AGENT_GRADES_NEW_COLUMNS = {
    "overall_notes_zh": "TEXT",
    "strengths_zh": "TEXT",
    "weaknesses_zh": "TEXT",
    "feedback_for_user_zh": "TEXT",
    "proposed_replacement_zh": "TEXT",
    # Which team this Optimization Agent review is scoped to (NULL = the
    # system-wide/legacy review across every resolved decision).
    "team_name": "TEXT",
}

SCREENED_TICKERS_NEW_COLUMNS = {
    "industry_zh": "TEXT",
    "catalyst_summary_zh": "TEXT",
}


def init_db(db_path: str) -> None:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.executescript(SCHEMA)
        for table, columns in (
            ("signals", NEW_COLUMNS),
            ("agent_grades", AGENT_GRADES_NEW_COLUMNS),
            ("screened_tickers", SCREENED_TICKERS_NEW_COLUMNS),
        ):
            for col, coltype in columns.items():
                try:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {coltype}")
                except sqlite3.OperationalError:
                    pass  # column already exists
        conn.commit()


def fetch_signal_keys_for_team(db_path: str, team_name: str) -> set[tuple[str, str]]:
    """Return the (ticker, trade_date) pairs of every signal tagged with
    ``team_name`` — used to scope an Optimization Agent review to one team's
    own runs (see tradingagents.optimization.TeamOptimizer's allowed_keys)."""
    with closing(sqlite3.connect(db_path)) as conn:
        rows = conn.execute(
            "SELECT ticker, trade_date FROM signals WHERE team_name = ?",
            (team_name,),
        ).fetchall()
        return {(r[0], r[1]) for r in rows}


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


_GRADE_FIELDS = (
    "agent_name", "grade", "sample_size", "recommendation",
    "strengths", "weaknesses", "feedback_for_user", "proposed_replacement",
    "strengths_zh", "weaknesses_zh", "feedback_for_user_zh", "proposed_replacement_zh",
)


def save_team_review(
    db_path: str,
    run_timestamp: str,
    generated_at: str,
    sample_size_total: int,
    overall_notes: str,
    insufficient_data_roles: str,
    grades: list[dict],
    overall_notes_zh: str | None = None,
    team_name: str | None = None,
) -> None:
    """Log one Optimization Agent review. One row per graded agent; if nothing
    was gradeable this run, a single header-only row (agent_name/grade NULL)
    is still written so the run and its overall_notes stay visible.

    ``overall_notes_zh`` and each grade dict's ``*_zh`` keys are the
    Simplified Chinese translation (see translate.py) — optional, and NULL
    when translation wasn't run or failed for that field. ``team_name`` scopes
    this review to one dashboard team; None is the system-wide/legacy review.
    """
    header = (
        run_timestamp, generated_at, sample_size_total, overall_notes,
        insufficient_data_roles, overall_notes_zh, team_name,
    )
    with closing(sqlite3.connect(db_path)) as conn:
        if not grades:
            conn.execute(
                "INSERT INTO agent_grades "
                "(run_timestamp, generated_at, sample_size_total, overall_notes, "
                "insufficient_data_roles, overall_notes_zh, team_name) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                header,
            )
        else:
            for g in grades:
                conn.execute(
                    "INSERT INTO agent_grades "
                    "(run_timestamp, generated_at, sample_size_total, overall_notes, "
                    "insufficient_data_roles, overall_notes_zh, team_name, agent_name, grade, sample_size, "
                    "recommendation, strengths, weaknesses, feedback_for_user, proposed_replacement, "
                    "strengths_zh, weaknesses_zh, feedback_for_user_zh, proposed_replacement_zh) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    header + tuple(g.get(f) for f in _GRADE_FIELDS),
                )
        conn.commit()


def fetch_latest_team_review(db_path: str, team_name: str | None = None) -> dict | None:
    """Return the most recent Optimization Agent review for ``team_name``
    (or the system-wide/legacy review when None), or None if none logged yet.
    """
    team_clause = "team_name IS NULL" if team_name is None else "team_name = ?"
    team_params = () if team_name is None else (team_name,)

    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        latest = conn.execute(
            f"SELECT run_timestamp FROM agent_grades WHERE {team_clause} "
            "ORDER BY run_timestamp DESC LIMIT 1",
            team_params,
        ).fetchone()
        if latest is None:
            return None
        rows = [dict(r) for r in conn.execute(
            f"SELECT * FROM agent_grades WHERE run_timestamp = ? AND {team_clause} ORDER BY id",
            (latest["run_timestamp"], *team_params),
        ).fetchall()]

    header = rows[0]
    grades = [
        {f: r[f] for f in _GRADE_FIELDS}
        for r in rows if r["agent_name"] is not None
    ]
    roles = header["insufficient_data_roles"]
    return {
        "team_name": header["team_name"],
        "run_timestamp": header["run_timestamp"],
        "generated_at": header["generated_at"],
        "sample_size_total": header["sample_size_total"],
        "overall_notes": header["overall_notes"],
        "overall_notes_zh": header["overall_notes_zh"],
        "insufficient_data_roles": roles.split(",") if roles else [],
        "grades": grades,
    }


_TICKER_FIELDS = (
    "ticker", "company_name", "industry", "catalyst_summary",
    "news_confidence", "market_cap", "beta", "risk_fit",
    "industry_zh", "catalyst_summary_zh",
)


def save_screened_tickers(
    db_path: str,
    run_timestamp: str,
    curr_date: str,
    risk_profile: str,
    tickers: list[dict],
) -> None:
    """Log one Ticker Finder shortlist run. One row per screened ticker."""
    with closing(sqlite3.connect(db_path)) as conn:
        for t in tickers:
            conn.execute(
                "INSERT INTO screened_tickers "
                "(run_timestamp, curr_date, risk_profile, ticker, company_name, industry, "
                "catalyst_summary, news_confidence, market_cap, beta, risk_fit, "
                "industry_zh, catalyst_summary_zh) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (run_timestamp, curr_date, risk_profile) + tuple(t.get(f) for f in _TICKER_FIELDS),
            )
        conn.commit()


def fetch_latest_screened_tickers(db_path: str) -> list[dict]:
    """Return the most recent Ticker Finder shortlist, or [] if none logged yet."""
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        latest = conn.execute(
            "SELECT run_timestamp FROM screened_tickers ORDER BY run_timestamp DESC LIMIT 1"
        ).fetchone()
        if latest is None:
            return []
        rows = conn.execute(
            "SELECT * FROM screened_tickers WHERE run_timestamp = ? ORDER BY id",
            (latest["run_timestamp"],),
        ).fetchall()
        return [dict(r) for r in rows]


def save_team_def(db_path: str, name: str, analysts: list[str]) -> None:
    """Create or update a team definition — its name and which of the 4
    pluggable analysts it runs. Stages 2-7 (researchers through the
    Optimization Agent) are the same fixed pipeline for every team, so
    there's nothing to store for them."""
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(
            "INSERT INTO teams (name, analysts, created_at) VALUES (?, ?, datetime('now')) "
            "ON CONFLICT(name) DO UPDATE SET analysts = excluded.analysts",
            (name, ",".join(analysts)),
        )
        conn.commit()


def _row_to_team(row: dict) -> dict:
    row = dict(row)
    row["analysts"] = row["analysts"].split(",") if row["analysts"] else []
    return row


def fetch_team_defs(db_path: str) -> list[dict]:
    """Return every team definition, oldest first."""
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute("SELECT * FROM teams ORDER BY created_at ASC").fetchall()
        return [_row_to_team(r) for r in rows]


def fetch_team_def(db_path: str, name: str) -> dict | None:
    """Return one team definition by name, or None if it doesn't exist."""
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM teams WHERE name = ?", (name,)).fetchone()
        return _row_to_team(row) if row else None
