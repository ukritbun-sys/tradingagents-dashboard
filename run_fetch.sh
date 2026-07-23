#!/bin/bash
# The pre-market run: analyzes your watchlist, checks for settled outcomes,
# then resolves any cross-desk conflicts the new signals created or revealed
# — all in one pre-market pass, so the book is coherent by market open.
# Edit WATCHLIST to change which tickers get analyzed automatically.
# Edit PROJECT_DIR / VENV_DIR if your paths differ (run `pwd` in each folder to check).
# See com.tradingagents.fetch.plist for the schedule — timed for actual US
# pre-market hours (4:00-9:30am ET), not just "8am" in your own timezone;
# see README.md's "Automating it" section for the conversion.

WATCHLIST="NVDA,CRWV,MU,SNDK,IREN,PLTR,SPCX"
PROJECT_DIR="/Users/admin/Documents/tradingagents-dashboard"
VENV_DIR="/Users/admin/Documents/TradingAgents/.venv"

cd "$PROJECT_DIR" || exit 1
source "$VENV_DIR/bin/activate"

echo "=== $(date) : fetching signals for $WATCHLIST ==="
python fetch_signals.py --tickers "$WATCHLIST"

echo "=== $(date) : checking outcomes ==="
python check_outcomes.py

echo "=== $(date) : checking for cross-desk conflicts ==="
python run_reconcile.py
