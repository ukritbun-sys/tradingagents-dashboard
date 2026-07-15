#!/bin/bash
# Runs TradingAgents for your watchlist, then checks for settled outcomes.
# Edit WATCHLIST to change which tickers get analyzed automatically.
# Edit PROJECT_DIR / VENV_DIR if your paths differ (run `pwd` in each folder to check).

WATCHLIST="NVDA,CRWV,MU,SNDK,IREN,PLTR"
PROJECT_DIR="/Users/admin/Documents/tradingagents-dashboard"
VENV_DIR="/Users/admin/Documents/TradingAgents/.venv"

cd "$PROJECT_DIR" || exit 1
source "$VENV_DIR/bin/activate"

echo "=== $(date) : fetching signals for $WATCHLIST ==="
python fetch_signals.py --tickers "$WATCHLIST"

echo "=== $(date) : checking outcomes ==="
python check_outcomes.py
