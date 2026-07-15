#!/bin/bash
# Just checks open signals against live prices — no LLM calls, so it's cheap
# to run more often than the full fetch. Edit paths if yours differ.

PROJECT_DIR="/Users/admin/Documents/tradingagents-dashboard"
VENV_DIR="/Users/admin/Documents/TradingAgents/.venv"

cd "$PROJECT_DIR" || exit 1
source "$VENV_DIR/bin/activate"

echo "=== $(date) : checking outcomes ==="
python check_outcomes.py
