#!/usr/bin/env python3
"""
Local dashboard for TradingAgents signals.

Reads signals.db (written by fetch_signals.py) and serves a single-page
dashboard at http://127.0.0.1:5050. Read-only: this process never talks
to a broker, and neither does anything upstream of it.

Usage:
    python dashboard.py
    python dashboard.py --db signals.db --port 5050
"""
import argparse

from flask import Flask, jsonify, request, render_template

from db import (
    fetch_all,
    fetch_latest_screened_tickers,
    fetch_latest_team_review,
    fetch_team_def,
    fetch_team_defs,
    init_db,
    save_team_def,
)

app = Flask(__name__)
# The only template is a single-page dashboard edited fairly often during
# development; auto-reload avoids a full process restart to see a change.
app.config["TEMPLATES_AUTO_RELOAD"] = True
DB_PATH = "signals.db"

RATING_SCORE = {
    "Buy": 2, "Overweight": 1, "Hold": 0, "Underweight": -1, "Sell": -2,
}

# The 4 pluggable analysts (stage 1 of the pipeline). Stages 2-7 — researchers,
# research manager, trader, risk debate, portfolio manager, Optimization
# Agent — are structurally fixed, the same for every team, and not stored
# here (see tradingagents/graph/setup.py).
VALID_ANALYSTS = {"market", "social", "news", "fundamentals"}


@app.route("/")
def index():
    return render_template("dashboard.html")


@app.route("/api/signals")
def api_signals():
    rows = fetch_all(DB_PATH)
    for r in rows:
        r["score"] = RATING_SCORE.get(r["rating"], 0)
    return jsonify(rows)


@app.route("/api/team")
def api_team():
    """Latest Optimization Agent review, logged by run_optimization.py.

    ?team=NAME scopes this to one dashboard team's own review (see
    run_optimization.py --team); omit for the system-wide review across
    every resolved decision. Returns null (not an error) until
    run_optimization.py has been run for that scope — this route never
    triggers an LLM call itself.
    """
    return jsonify(fetch_latest_team_review(DB_PATH, team_name=request.args.get("team") or None))


@app.route("/api/teams", methods=["GET", "POST"])
def api_teams():
    """Team definitions: a name plus which of the 4 pluggable analysts it
    runs. GET lists every team. POST creates or updates one from a JSON body
    {"name": str, "analysts": [str, ...]}.

    This is the only route that writes anything — it stores team metadata
    only (which analysts a team runs), the same kind of config choice
    fetch_signals.py's --team flag already makes from the command line.
    Nothing here calls an LLM or places any order.
    """
    if request.method == "GET":
        return jsonify(fetch_team_defs(DB_PATH))

    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    analysts = data.get("analysts")

    if not name:
        return jsonify({"error": "Team name is required."}), 400
    if len(name) > 60:
        return jsonify({"error": "Team name is too long (max 60 characters)."}), 400
    if not isinstance(analysts, list) or not analysts:
        return jsonify({"error": "Select at least one analyst."}), 400
    if not set(analysts).issubset(VALID_ANALYSTS):
        return jsonify({"error": f"Unknown analyst(s); choose from {sorted(VALID_ANALYSTS)}."}), 400

    save_team_def(DB_PATH, name, analysts)
    return jsonify(fetch_team_def(DB_PATH, name)), 201


@app.route("/api/assets")
def api_assets():
    """Latest Ticker Finder shortlist, logged by run_screening.py.

    Returns [] (not an error) until run_screening.py has been run at least
    once — this route never triggers an LLM call itself.
    """
    return jsonify(fetch_latest_screened_tickers(DB_PATH))


@app.route("/api/live_prices")
def api_live_prices():
    """Fetch current prices for the given tickers (comma-separated ?tickers=).

    Called on-demand from a button in the UI rather than on every auto-poll,
    so it doesn't hammer Yahoo Finance in the background.
    """
    import yfinance as yf

    tickers = [t.strip().upper() for t in request.args.get("tickers", "").split(",") if t.strip()]
    prices = {}
    for t in tickers:
        try:
            prices[t] = float(yf.Ticker(t).fast_info["lastPrice"])
        except Exception:
            prices[t] = None
    return jsonify(prices)


def main():
    global DB_PATH
    p = argparse.ArgumentParser(description="Serve the local TradingAgents signal dashboard.")
    p.add_argument("--db", default="signals.db")
    p.add_argument("--port", type=int, default=5050)
    args = p.parse_args()

    DB_PATH = args.db
    init_db(DB_PATH)  # safe to call even if it already exists

    print(f"Serving signals from {DB_PATH}")
    print(f"Open http://127.0.0.1:{args.port} in your browser")
    app.run(host="127.0.0.1", port=args.port, debug=False)


if __name__ == "__main__":
    main()
