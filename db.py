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

-- Historical daily closing prices, backfilled by check_outcomes.py from the
-- same yfinance history it already fetches to settle open signals (see that
-- script's docstring). This is what lets the dashboard reconstruct a real
-- day-by-day portfolio PNL line — what a still-open position's unrealized
-- PNL actually was on a past day — instead of only ever showing today's
-- live mark-to-market. One row per ticker per trading day; re-fetching just
-- overwrites with the same value, so this table is safe to rebuild anytime.
CREATE TABLE IF NOT EXISTS daily_prices (
    ticker     TEXT NOT NULL,
    price_date TEXT NOT NULL,
    close      REAL NOT NULL,
    PRIMARY KEY (ticker, price_date)
);

-- One advisory alert from the Position Sentinel (see sentinel.py) — a
-- timestamped recommendation about an open/pending position (approaching its
-- stop/target, or a pending entry going stale). Advisory only: the Sentinel
-- never changes a position. Deduped by (signal_id, kind) while un-dismissed,
-- so a repeated market-hours scan doesn't spam the same alert.
CREATE TABLE IF NOT EXISTS sentinel_alerts (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at    TEXT NOT NULL,
    ticker        TEXT NOT NULL,
    signal_id     INTEGER NOT NULL,
    team_name     TEXT,
    llm_provider  TEXT,
    kind          TEXT NOT NULL,      -- near_stop | near_target | near_expiry
    severity      TEXT NOT NULL,      -- info | warning | critical
    message       TEXT NOT NULL,
    message_zh    TEXT,
    current_price REAL,
    pnl_pct       REAL,
    dismissed     INTEGER NOT NULL DEFAULT 0,
    dismissed_at  TEXT
);

-- One row per same-ticker cross-desk conflict resolved by run_reconcile.py's
-- Position Reconciler (see tradingagents.reconciliation). If a run finds no
-- conflicts, a single header-only row (ticker NULL) is still written so the
-- run itself stays visible, same convention as agent_grades.
CREATE TABLE IF NOT EXISTS reconciliations (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    run_timestamp        TEXT NOT NULL,
    generated_at         TEXT,
    conflicts_found      INTEGER,
    notes                TEXT,
    ticker               TEXT,
    winning_side         TEXT,
    method               TEXT,
    reasoning            TEXT,
    kept_signal_ids      TEXT,
    cancelled_signal_ids TEXT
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
    # NULL until settled, then 'win', 'loss', 'expired', or 'cancelled' — never
    # flips back. 'cancelled' means the Position Reconciler (run_reconcile.py)
    # closed this signal out to resolve a cross-desk directional conflict on
    # the same ticker, not a market outcome.
    "outcome": "TEXT",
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
    # Which LLM actually produced this review (both the grading itself and,
    # via allowed_keys, which underlying signals it was scoped to) — lets
    # the dashboard filter/compare reviews across LLMs the same way signals
    # already can. NULL on reviews logged before this existed.
    "llm_provider": "TEXT",
    "deep_model": "TEXT",
    "quick_model": "TEXT",
}

SCREENED_TICKERS_NEW_COLUMNS = {
    "industry_zh": "TEXT",
    "catalyst_summary_zh": "TEXT",
}

RECONCILIATIONS_NEW_COLUMNS = {
    "notes_zh": "TEXT",
    "reasoning_zh": "TEXT",
    # The ticker's live price at the moment the reconciliation ran — the
    # anchor for judging, after the fact, whether keeping this side was
    # right: compare it to a later price and see if the market moved in the
    # kept direction. NULL on runs logged before this existed.
    "decision_price": "REAL",
}


def init_db(db_path: str) -> None:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.executescript(SCHEMA)
        for table, columns in (
            ("signals", NEW_COLUMNS),
            ("agent_grades", AGENT_GRADES_NEW_COLUMNS),
            ("screened_tickers", SCREENED_TICKERS_NEW_COLUMNS),
            ("reconciliations", RECONCILIATIONS_NEW_COLUMNS),
        ):
            for col, coltype in columns.items():
                try:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {coltype}")
                except sqlite3.OperationalError:
                    pass  # column already exists
        conn.commit()


def fetch_signal_keys(
    db_path: str, team_name: str | None = None, llm_provider: str | None = None
) -> set[tuple[str, str]]:
    """Return the (ticker, trade_date) pairs of every signal matching the
    given filters (both optional, AND'd together when both given) — used to
    scope an Optimization Agent review to one team's runs and/or one LLM's
    runs (see tradingagents.optimization.TeamOptimizer's allowed_keys).
    """
    clauses, params = [], []
    if team_name is not None:
        clauses.append("team_name = ?")
        params.append(team_name)
    if llm_provider is not None:
        clauses.append("llm_provider = ?")
        params.append(llm_provider)
    where = " AND ".join(clauses) if clauses else "1=1"

    with closing(sqlite3.connect(db_path)) as conn:
        rows = conn.execute(
            f"SELECT ticker, trade_date FROM signals WHERE {where}", params,
        ).fetchall()
        return {(r[0], r[1]) for r in rows}


def find_open_signal_at_entry(
    db_path: str,
    ticker: str,
    entry_price: float,
    trader_action: str,
    team_name: str | None = None,
    llm_provider: str | None = None,
    tolerance: float = 0.01,
) -> dict | None:
    """Return the most recent still-open (unsettled) signal for this ticker
    with a matching entry_price and direction, scoped to the same team and
    LLM — or None if there isn't one.

    "Still open" means outcome IS NULL, whether or not it's been entered yet:
    a fresh pending order at a price where a position is already live is just
    as redundant as one duplicating another still-unfilled order. Scoped by
    team_name/llm_provider (both NULL-safe) because each team+LLM combination
    is treated as an independent desk with its own book — one desk revisiting
    a level isn't a duplicate of another desk doing the same, and each needs
    its own complete history for fair grading (see TeamOptimizer). Used by
    fetch_signals.py to avoid opening a second "pending order" for what's
    really the same trade idea the system already has exposure to.
    """
    clauses = ["ticker = ?"]
    params: list = [ticker]
    if team_name is None:
        clauses.append("team_name IS NULL")
    else:
        clauses.append("team_name = ?")
        params.append(team_name)
    if llm_provider is None:
        clauses.append("llm_provider IS NULL")
    else:
        clauses.append("llm_provider = ?")
        params.append(llm_provider)
    clauses += [
        "trader_action = ?", "outcome IS NULL", "entry_price IS NOT NULL",
        "ABS(entry_price - ?) < ?",
    ]
    params += [trader_action, entry_price, tolerance]

    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            f"SELECT * FROM signals WHERE {' AND '.join(clauses)} "
            "ORDER BY run_timestamp DESC LIMIT 1",
            params,
        ).fetchone()
        return dict(row) if row else None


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


def fetch_signal_by_id(db_path: str, signal_id: int) -> dict | None:
    """One signal by id, or None if it doesn't exist — used by the
    dashboard's manual "Close Now" action to look up what it's about to
    close before touching it.
    """
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM signals WHERE id = ?", (signal_id,)).fetchone()
        return dict(row) if row else None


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
    llm_provider: str | None = None,
    deep_model: str | None = None,
    quick_model: str | None = None,
) -> None:
    """Log one Optimization Agent review. One row per graded agent; if nothing
    was gradeable this run, a single header-only row (agent_name/grade NULL)
    is still written so the run and its overall_notes stay visible.

    ``overall_notes_zh`` and each grade dict's ``*_zh`` keys are the
    Simplified Chinese translation (see translate.py) — optional, and NULL
    when translation wasn't run or failed for that field. ``team_name`` scopes
    this review to one dashboard team; None is the system-wide/legacy review.
    ``llm_provider``/``deep_model``/``quick_model`` record which LLM actually
    produced this review, for the dashboard's LLM comparison filter.
    """
    header = (
        run_timestamp, generated_at, sample_size_total, overall_notes,
        insufficient_data_roles, overall_notes_zh, team_name,
        llm_provider, deep_model, quick_model,
    )
    with closing(sqlite3.connect(db_path)) as conn:
        if not grades:
            conn.execute(
                "INSERT INTO agent_grades "
                "(run_timestamp, generated_at, sample_size_total, overall_notes, "
                "insufficient_data_roles, overall_notes_zh, team_name, "
                "llm_provider, deep_model, quick_model) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                header,
            )
        else:
            for g in grades:
                conn.execute(
                    "INSERT INTO agent_grades "
                    "(run_timestamp, generated_at, sample_size_total, overall_notes, "
                    "insufficient_data_roles, overall_notes_zh, team_name, "
                    "llm_provider, deep_model, quick_model, "
                    "agent_name, grade, sample_size, "
                    "recommendation, strengths, weaknesses, feedback_for_user, proposed_replacement, "
                    "strengths_zh, weaknesses_zh, feedback_for_user_zh, proposed_replacement_zh) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    header + tuple(g.get(f) for f in _GRADE_FIELDS),
                )
        conn.commit()


def _row_to_review(rows: list[dict]) -> dict:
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
        "llm_provider": header["llm_provider"],
        "deep_model": header["deep_model"],
        "quick_model": header["quick_model"],
        "grades": grades,
    }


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

    return _row_to_review(rows)


def fetch_team_review_history(
    db_path: str, team_name: str | None = None, limit: int | None = None
) -> list[dict]:
    """Every past Optimization Agent review, one entry per run, newest first —
    the weekly log behind the dashboard's Agent Optimization tab.

    ``team_name=None`` returns every review regardless of scope, each tagged
    with its own ``team_name`` so the caller can tell them apart. Pass a
    team's name, or the sentinel ``"__default__"`` for the untagged/
    system-wide scope, to see just that team's history.
    """
    if team_name is None:
        where, params = "1=1", ()
    elif team_name == "__default__":
        where, params = "team_name IS NULL", ()
    else:
        where, params = "team_name = ?", (team_name,)

    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        runs = conn.execute(
            f"SELECT DISTINCT run_timestamp, team_name FROM agent_grades WHERE {where} "
            "ORDER BY run_timestamp DESC",
            params,
        ).fetchall()
        if limit:
            runs = runs[:limit]

        reviews = []
        for run in runs:
            run_clause = "team_name IS NULL" if run["team_name"] is None else "team_name = ?"
            run_params = (
                (run["run_timestamp"],) if run["team_name"] is None
                else (run["run_timestamp"], run["team_name"])
            )
            rows = [dict(r) for r in conn.execute(
                f"SELECT * FROM agent_grades WHERE run_timestamp = ? AND {run_clause} ORDER BY id",
                run_params,
            ).fetchall()]
            reviews.append(_row_to_review(rows))
        return reviews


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


def save_daily_prices(db_path: str, ticker: str, prices: dict[str, float]) -> None:
    """Upsert a ticker's daily closes (date string -> close). Safe to call
    repeatedly with overlapping ranges — re-fetched days just overwrite with
    the same value (or a corrected one, if Yahoo's own history was revised).
    """
    if not prices:
        return
    with closing(sqlite3.connect(db_path)) as conn:
        conn.executemany(
            "INSERT INTO daily_prices (ticker, price_date, close) VALUES (?, ?, ?) "
            "ON CONFLICT(ticker, price_date) DO UPDATE SET close = excluded.close",
            [(ticker, d, c) for d, c in prices.items()],
        )
        conn.commit()


def fetch_all_daily_prices(db_path: str) -> dict[str, dict[str, float]]:
    """Every stored daily close, as {ticker: {date: close}} — small enough
    (one float per ticker per trading day) to hand the dashboard in one
    shot rather than paginating or filtering server-side.
    """
    with closing(sqlite3.connect(db_path)) as conn:
        rows = conn.execute("SELECT ticker, price_date, close FROM daily_prices").fetchall()
    out: dict[str, dict[str, float]] = {}
    for ticker, price_date, close in rows:
        out.setdefault(ticker, {})[price_date] = close
    return out


def fetch_open_and_pending_signals(db_path: str) -> list[dict]:
    """Every currently open or still-pending (awaiting-entry) signal, across
    every desk — the input to run_reconcile.py's Position Reconciler. Same
    "trackable" filter check_outcomes.py's own open_rows query uses
    (unsettled, a real directional rating, at least one level to trade
    against), just without any team/llm scoping — the whole book at once.
    """
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT * FROM signals WHERE outcome IS NULL AND rating != 'Hold' "
            "AND (stop_loss IS NOT NULL OR price_target IS NOT NULL)"
        ).fetchall()
        return [dict(r) for r in rows]


def fetch_win_rates_by_provider(db_path: str) -> dict[str, tuple[int, int]]:
    """{llm_provider: (wins, losses)} across every resolved (win/loss) signal
    that desk has ever logged — the deterministic tiebreaker data the
    Position Reconciler falls back to when its LLM call fails. Self-contained
    (reads signals directly rather than the optional agent_grades table, so
    it works even if run_optimization.py has never been run).
    """
    with closing(sqlite3.connect(db_path)) as conn:
        rows = conn.execute(
            "SELECT llm_provider, outcome, COUNT(*) FROM signals "
            "WHERE outcome IN ('win', 'loss') GROUP BY llm_provider, outcome"
        ).fetchall()
    out: dict[str, tuple[int, int]] = {}
    for provider, outcome, count in rows:
        wins, losses = out.get(provider, (0, 0))
        if outcome == "win":
            wins = count
        else:
            losses = count
        out[provider] = (wins, losses)
    return out


def close_signal(db_path: str, signal_id: int, outcome: str, settled_price: float | None = None) -> None:
    """Force-close a signal outside the normal stop/target settlement path —
    used by run_reconcile.py to resolve a cross-desk conflict. Same one-way/
    never-re-checked convention as every other outcome. ``outcome`` is one of:

    - ``'cancelled'``: the losing side of a conflict that was never entered
      (no capital was ever deployed) — neutral, same as 'expired'.
      ``settled_price`` should be None; nothing to mark-to-market.
    - ``'win'`` / ``'loss'``: the losing side of a conflict that was ALREADY
      entered (a real position). Forcing it closed early means it never got
      the chance to hit its own stop/target, so it's settled like any other
      real exit instead — profitable relative to entry -> win, unprofitable
      -> loss — rather than being discarded from the win rate as if no
      capital had ever been at risk. ``settled_price`` should be the live
      price at the moment of closing, so realized PNL reflects the actual
      mark-to-market exit.
    """
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(
            "UPDATE signals SET outcome=?, settled_at=datetime('now'), "
            "settled_price=? WHERE id=?",
            (outcome, settled_price, signal_id),
        )
        conn.commit()


_RECONCILIATION_FIELDS = (
    "ticker", "winning_side", "method", "reasoning", "reasoning_zh",
    "kept_signal_ids", "cancelled_signal_ids", "decision_price",
)


def save_reconciliation_run(
    db_path: str,
    run_timestamp: str,
    generated_at: str,
    conflicts_found: int,
    notes: str,
    resolutions: list[dict],
    notes_zh: str | None = None,
) -> None:
    """Log one Position Reconciler run. One row per resolved conflict; if
    none were found, a single header-only row (ticker NULL) is still written
    so the run stays visible, same convention as save_team_review. Each
    resolution dict's ``kept_signal_ids``/``cancelled_signal_ids`` are stored
    comma-separated (they're lists of signal ids). ``notes_zh`` and each
    resolution dict's ``reasoning_zh`` are the Simplified Chinese translation
    (see translate.py) — optional, and NULL when translation wasn't run or
    failed for that field, same convention as save_team_review.
    """
    header = (run_timestamp, generated_at, conflicts_found, notes, notes_zh)
    with closing(sqlite3.connect(db_path)) as conn:
        if not resolutions:
            conn.execute(
                "INSERT INTO reconciliations "
                "(run_timestamp, generated_at, conflicts_found, notes, notes_zh) "
                "VALUES (?, ?, ?, ?, ?)",
                header,
            )
        else:
            for r in resolutions:
                values = tuple(
                    ",".join(str(i) for i in r[f]) if f.endswith("_ids") else r.get(f)
                    for f in _RECONCILIATION_FIELDS
                )
                conn.execute(
                    "INSERT INTO reconciliations "
                    "(run_timestamp, generated_at, conflicts_found, notes, notes_zh, "
                    "ticker, winning_side, method, reasoning, reasoning_zh, "
                    "kept_signal_ids, cancelled_signal_ids, decision_price) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    header + values,
                )
        conn.commit()


def _row_to_resolution(row: dict) -> dict:
    def _ids(s):
        return [int(x) for x in s.split(",")] if s else []

    return {
        "ticker": row["ticker"],
        "winning_side": row["winning_side"],
        "method": row["method"],
        "reasoning": row["reasoning"],
        "reasoning_zh": row["reasoning_zh"],
        "kept_signal_ids": _ids(row["kept_signal_ids"]),
        "cancelled_signal_ids": _ids(row["cancelled_signal_ids"]),
        "decision_price": row["decision_price"],
    }


def _rows_to_reconciliation_run(rows: list[dict]) -> dict:
    header = rows[0]
    return {
        "run_timestamp": header["run_timestamp"],
        "generated_at": header["generated_at"],
        "conflicts_found": header["conflicts_found"],
        "notes": header["notes"],
        "notes_zh": header["notes_zh"],
        "resolutions": [_row_to_resolution(r) for r in rows if r["ticker"] is not None],
    }


def fetch_latest_reconciliation_run(db_path: str) -> dict | None:
    """Return the most recent Position Reconciler run, or None if
    run_reconcile.py has never been run.
    """
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        latest = conn.execute(
            "SELECT run_timestamp FROM reconciliations ORDER BY run_timestamp DESC LIMIT 1"
        ).fetchone()
        if latest is None:
            return None
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM reconciliations WHERE run_timestamp = ? ORDER BY id",
            (latest["run_timestamp"],),
        ).fetchall()]
    return _rows_to_reconciliation_run(rows)


def fetch_reconciliation_history(db_path: str, limit: int | None = None) -> list[dict]:
    """Every past Position Reconciler run, one entry per run, newest first."""
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        run_timestamps = [r[0] for r in conn.execute(
            "SELECT DISTINCT run_timestamp FROM reconciliations ORDER BY run_timestamp DESC"
        ).fetchall()]
        if limit:
            run_timestamps = run_timestamps[:limit]

        runs = []
        for ts in run_timestamps:
            rows = [dict(r) for r in conn.execute(
                "SELECT * FROM reconciliations WHERE run_timestamp = ? ORDER BY id", (ts,),
            ).fetchall()]
            runs.append(_rows_to_reconciliation_run(rows))
        return runs


def has_active_sentinel_alert(db_path: str, signal_id: int, kind: str) -> bool:
    """Whether an un-dismissed alert of this (signal, kind) already exists —
    the dedup guard so a repeated market-hours scan doesn't re-raise the same
    warning every tick.
    """
    with closing(sqlite3.connect(db_path)) as conn:
        n = conn.execute(
            "SELECT COUNT(*) FROM sentinel_alerts WHERE signal_id = ? AND kind = ? "
            "AND dismissed = 0",
            (signal_id, kind),
        ).fetchone()[0]
        return n > 0


def save_sentinel_alert(
    db_path: str,
    ticker: str,
    signal_id: int,
    kind: str,
    severity: str,
    message: str,
    message_zh: str | None = None,
    team_name: str | None = None,
    llm_provider: str | None = None,
    current_price: float | None = None,
    pnl_pct: float | None = None,
) -> None:
    """Record one Position Sentinel alert (see sentinel.py). created_at is set
    to now so the dashboard can show when the recommendation was made.
    """
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(
            "INSERT INTO sentinel_alerts "
            "(created_at, ticker, signal_id, team_name, llm_provider, kind, "
            "severity, message, message_zh, current_price, pnl_pct) "
            "VALUES (datetime('now'), ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (ticker, signal_id, team_name, llm_provider, kind, severity,
             message, message_zh, current_price, pnl_pct),
        )
        conn.commit()


def fetch_sentinel_alerts(db_path: str, recent_dismissed: int = 10) -> dict:
    """Active (un-dismissed) alerts newest first, plus a short tail of the most
    recently dismissed ones for reference — the payload behind the Sentinel tab.
    """
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        active = [dict(r) for r in conn.execute(
            "SELECT * FROM sentinel_alerts WHERE dismissed = 0 ORDER BY created_at DESC, id DESC"
        ).fetchall()]
        dismissed = [dict(r) for r in conn.execute(
            "SELECT * FROM sentinel_alerts WHERE dismissed = 1 "
            "ORDER BY dismissed_at DESC, id DESC LIMIT ?",
            (recent_dismissed,),
        ).fetchall()]
    return {"active": active, "recent_dismissed": dismissed}


def dismiss_sentinel_alert(db_path: str, alert_id: int) -> dict | None:
    """Mark one alert dismissed (the user has seen/acted on it). Idempotent;
    returns the updated row, or None if it doesn't exist.
    """
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT * FROM sentinel_alerts WHERE id = ?", (alert_id,)).fetchone()
        if row is None:
            return None
        if not row["dismissed"]:
            conn.execute(
                "UPDATE sentinel_alerts SET dismissed = 1, dismissed_at = datetime('now') WHERE id = ?",
                (alert_id,),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM sentinel_alerts WHERE id = ?", (alert_id,)).fetchone()
        return dict(row)
