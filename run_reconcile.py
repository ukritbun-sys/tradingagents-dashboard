#!/usr/bin/env python3
"""
Run the Position Reconciler and resolve cross-desk conflicts locally.

Each desk (an --llm-provider/--deep-model/--quick-model combo, optionally
tagged with a --team) runs the full pipeline independently per ticker — by
design, so comparing how different LLMs call the same ticker is possible.
But it means two desks can end up holding open or pending positions on
opposite sides of the same ticker at once, which isn't a valid net exposure.
This script reviews every open and still-pending signal across every desk,
finds those same-ticker conflicts, and AUTONOMOUSLY decides which side to
keep — no confirmation step. The losing side's signal(s) are force-closed
(see db.py's close_signal): a signal that was still pending (never entered,
no capital deployed) is retired as outcome='cancelled' — neutral, same as
'expired'. A signal that was ALREADY entered (a real position) is settled as
a real exit instead — 'win' if it's currently profitable relative to entry,
'loss' if not — at the live price, rather than being discarded from the win
rate as if no capital had ever been at risk.

Meant to run pre-market, after the day's fetch_signals.py runs for every
desk have landed and before the market opens — see README.md's Automating
section for the suggested schedule.

Usage:
    python run_reconcile.py
    python run_reconcile.py --db signals.db
    python run_reconcile.py --llm-provider kimi --deep-model kimi-k3 --quick-model kimi-k3

Prereqs:
    - You've already run `pip install .` inside your TradingAgents clone
      (or otherwise have the `tradingagents` package importable).
    - You've set at least one LLM provider key (e.g. OPENAI_API_KEY) as
      an environment variable or in a .env file loaded before this runs.
"""
import sys
from datetime import datetime

import argparse

from db import (
    close_signal,
    fetch_open_and_pending_signals,
    fetch_win_rates_by_provider,
    init_db,
    save_reconciliation_run,
)
from translate import translate_to_chinese

try:
    from dotenv import load_dotenv
    load_dotenv()  # reads .env in the current directory, if present
except ImportError:
    pass

try:
    from tradingagents.default_config import DEFAULT_CONFIG
    from tradingagents.graph.trading_graph import TradingAgentsGraph
    from tradingagents.reconciliation import BEARISH_RATINGS, BULLISH_RATINGS, PositionReconciler
except ImportError:
    sys.exit(
        "Could not import `tradingagents`. Activate the environment where you "
        "ran `pip install .` inside your TradingAgents clone, then try again."
    )


def parse_args():
    p = argparse.ArgumentParser(
        description="Run the Position Reconciler and resolve cross-desk conflicts locally."
    )
    p.add_argument("--db", default="signals.db", help="Path to the local SQLite file")
    p.add_argument(
        "--llm-provider", default=None,
        help="Override tradingagents.default_config.DEFAULT_CONFIG's llm_provider for the "
        "arbitration call itself. This does NOT scope which signals are reviewed — every "
        "desk's open/pending signals are always considered. Needs that provider's API key "
        "set — see tradingagents/llm_clients/api_key_env.py. Omit to use the default.",
    )
    p.add_argument("--deep-model", default=None, help="Override deep_think_llm for this run only.")
    p.add_argument("--quick-model", default=None, help="Override quick_think_llm for this run only.")
    p.add_argument(
        "--no-translate", action="store_true",
        help="Skip the Simplified Chinese translation pass (saves one extra LLM call).",
    )
    return p.parse_args()


def _live_price(ticker: str, cache: dict) -> float | None:
    """Best-effort current price, cached per ticker for this run. Only
    needed for an already-entered losing-side signal, to force-settle it as
    a win or loss — a pending signal (never entered) never had a real price
    to record.
    """
    if ticker not in cache:
        import yfinance as yf

        try:
            cache[ticker] = float(yf.Ticker(ticker).fast_info["lastPrice"])
        except Exception:
            cache[ticker] = None
    return cache[ticker]


def main():
    args = parse_args()
    init_db(args.db)

    config = DEFAULT_CONFIG.copy()
    if args.llm_provider:
        config["llm_provider"] = args.llm_provider
    if args.deep_model:
        config["deep_think_llm"] = args.deep_model
    if args.quick_model:
        config["quick_think_llm"] = args.quick_model
    ta = TradingAgentsGraph(debug=False, config=config)

    print("Reviewing open and pending positions across every desk...")
    rows = fetch_open_and_pending_signals(args.db)
    win_rates = fetch_win_rates_by_provider(args.db)
    report = PositionReconciler(ta.quick_thinking_llm).reconcile(rows, win_rates)

    rows_by_id = {r["id"]: r for r in rows}
    price_cache: dict = {}
    for resolution in report.resolutions:
        for signal_id in resolution.cancelled_signal_ids:
            row = rows_by_id[signal_id]
            if not row["entered_at"]:
                # Never entered — no capital was ever deployed, so this is
                # neutral, same as 'expired'.
                close_signal(args.db, signal_id, outcome="cancelled", settled_price=None)
                continue

            # Already entered — a real position, forced closed early rather
            # than left to hit its own stop/target. Settle it like any other
            # real exit: profitable relative to entry -> win, unprofitable
            # -> loss.
            price = _live_price(row["ticker"], price_cache)
            if price is None:
                # No live price to judge profitability by — fall back to the
                # neutral outcome rather than guessing a win/loss.
                close_signal(args.db, signal_id, outcome="cancelled", settled_price=None)
                continue
            bullish = row["rating"] in BULLISH_RATINGS
            won = price > row["entry_price"] if bullish else price < row["entry_price"]
            close_signal(args.db, signal_id, outcome="win" if won else "loss", settled_price=price)

    zh = {}
    if not args.no_translate:
        print("Translating to Simplified Chinese...")
        # One batched call for the whole report (notes + every resolution's
        # reasoning) rather than one call per conflict — much cheaper.
        flat = {"notes": report.notes}
        for i, r in enumerate(report.resolutions):
            flat[f"r{i}_reasoning"] = r.reasoning
        zh = translate_to_chinese(ta.quick_thinking_llm, flat)
        if not zh:
            print("  ! Translation failed or unavailable; saving English only")

    resolutions = [r.model_dump() for r in report.resolutions]
    for i, r in enumerate(resolutions):
        r["reasoning_zh"] = zh.get(f"r{i}_reasoning")
        # The ticker's price at the moment of this decision — the anchor the
        # dashboard's by-asset view compares against later to judge whether
        # keeping this side turned out right. Cached, so it reuses any price
        # already fetched for a forced-close above rather than re-hitting yfinance.
        r["decision_price"] = _live_price(r["ticker"], price_cache)

    save_reconciliation_run(
        args.db,
        run_timestamp=datetime.now().isoformat(timespec="seconds"),
        generated_at=report.generated_at,
        conflicts_found=report.conflicts_found,
        notes=report.notes,
        resolutions=resolutions,
        notes_zh=zh.get("notes"),
    )

    if report.resolutions:
        for r in report.resolutions:
            print(
                f"  {r.ticker}: kept {r.winning_side} ({r.method}) — closed signal "
                f"id(s) {', '.join(str(i) for i in r.cancelled_signal_ids)} "
                "(win/loss if already entered, cancelled if still pending)"
            )
            print(f"    {r.reasoning}")
    else:
        print(f"  {report.notes}")

    print(f"\nSaved to {args.db}")
    print("Run `python dashboard.py` and open the AI Trader tab to view it.")


if __name__ == "__main__":
    main()
