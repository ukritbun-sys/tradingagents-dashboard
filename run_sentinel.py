#!/usr/bin/env python3
"""
Run the Position Sentinel — an advisory market-hours monitor.

Scans every open and pending position against its current price and records a
timestamped recommendation whenever price action turns material: approaching
its stop, approaching its target, or a pending entry going stale (see
sentinel.py). Advisory only — it never moves a position. Deterministic
price-action, no LLM, so it's cheap to run hourly.

By default it only acts during US market hours (the pipeline's pre-market run
already covers the rest); pass --force to scan anyway, e.g. for a manual
"Scan Now" from the dashboard or for testing after hours.

Usage:
    python run_sentinel.py
    python run_sentinel.py --db signals.db
    python run_sentinel.py --force        # scan even when the market is closed
"""
import argparse
import sys

from db import init_db
from sentinel import is_market_open, scan

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass


def _live_price(ticker: str) -> float | None:
    import yfinance as yf

    try:
        return float(yf.Ticker(ticker).fast_info["lastPrice"])
    except Exception:
        return None


def main():
    p = argparse.ArgumentParser(description="Run the Position Sentinel market-hours monitor.")
    p.add_argument("--db", default="signals.db", help="Path to the local SQLite file")
    p.add_argument(
        "--force", action="store_true",
        help="Scan even when the US market is closed (default: skip, since prices are stale).",
    )
    args = p.parse_args()
    init_db(args.db)

    if not args.force and not is_market_open():
        print("US market is closed — skipping scan (use --force to scan anyway).")
        return

    print("Scanning open and pending positions for material price action...")
    result = scan(args.db, _live_price)
    print(
        f"  Checked {result['checked']} live position(s); "
        f"raised {result['created']} new alert(s)."
    )
    print(f"\nSaved to {args.db}")
    print("Run `python dashboard.py` and open the Sentinel tab to view them.")


if __name__ == "__main__":
    main()
