#!/bin/bash
# Runs the Optimization Agent's weekly team performance review.
# Edit PROJECT_DIR / VENV_DIR if your paths differ (run `pwd` in each folder to check).

PROJECT_DIR="/Users/admin/Documents/tradingagents-dashboard"
VENV_DIR="/Users/admin/Documents/TradingAgents/.venv"

cd "$PROJECT_DIR" || exit 1
source "$VENV_DIR/bin/activate"

echo "=== $(date) : reviewing team performance ==="
python run_optimization.py
