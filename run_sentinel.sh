#!/bin/bash
# Runs the Position Sentinel — an advisory market-hours position monitor.
# run_sentinel.py only acts during US market hours (it no-ops when the market
# is closed), so this is safe to fire hourly around the clock. Edit paths if
# yours differ.

PROJECT_DIR="/Users/admin/Documents/tradingagents-dashboard"
VENV_DIR="/Users/admin/Documents/TradingAgents/.venv"

cd "$PROJECT_DIR" || exit 1
source "$VENV_DIR/bin/activate"

echo "=== $(date) : sentinel scan ==="
python run_sentinel.py
