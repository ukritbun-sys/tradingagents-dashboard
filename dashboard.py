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

from db import fetch_all, init_db

app = Flask(__name__)
DB_PATH = "signals.db"

RATING_SCORE = {
    "Buy": 2, "Overweight": 1, "Hold": 0, "Underweight": -1, "Sell": -2,
}


@app.route("/")
def index():
    return render_template("dashboard.html")


@app.route("/api/signals")
def api_signals():
    rows = fetch_all(DB_PATH)
    for r in rows:
        r["score"] = RATING_SCORE.get(r["rating"], 0)
    return jsonify(rows)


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
