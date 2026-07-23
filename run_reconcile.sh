#!/bin/bash
# Standalone Position Reconciler run — reviews every open/pending signal
# across all desks for same-ticker conflicts and resolves them autonomously.
# Costs one LLM call per conflict found (falls back to a deterministic
# win-rate tiebreaker if that call fails). Edit paths if yours differ.
#
# NOT on its own schedule: run_fetch.sh already calls run_reconcile.py at
# the end of every pre-market run, right after fresh signals land and
# outcomes are checked — that's the one that matters for market-open
# coherence. This wrapper is here for ad hoc manual runs only (e.g. `bash
# run_reconcile.sh` mid-day after fixing a data issue by hand).

PROJECT_DIR="/Users/admin/Documents/tradingagents-dashboard"
VENV_DIR="/Users/admin/Documents/TradingAgents/.venv"

cd "$PROJECT_DIR" || exit 1
source "$VENV_DIR/bin/activate"

echo "=== $(date) : checking for cross-desk conflicts ==="
python run_reconcile.py
