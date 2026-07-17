#!/usr/bin/env python3
"""
Run the Ticker Finder Agent and log a news-driven shortlist locally.

IMPORTANT: This only calls TickerFinder.find(), which scans recent news for
the given (or configured default) industries/themes, validates each
candidate's ticker against real market data, and filters by risk profile. It
never feeds a ticker into the main analysis pipeline automatically — this is
a research shortlist for you to review, written to the same local SQLite file
dashboard.py displays. Run fetch_signals.py yourself on whichever ticker you
pick.

Usage:
    python run_screening.py
    python run_screening.py --industries "AI infrastructure,GLP-1 drugs"
    python run_screening.py --risk high --top 5
    python run_screening.py --db signals.db

Prereqs:
    - You've already run `pip install .` inside your TradingAgents clone
      (or otherwise have the `tradingagents` package importable).
    - You've set at least one LLM provider key (e.g. OPENAI_API_KEY) as
      an environment variable or in a .env file loaded before this runs.
"""
import argparse
import sys
from datetime import date, datetime

from db import init_db, save_screened_tickers
from translate import translate_to_chinese

try:
    from dotenv import load_dotenv
    load_dotenv()  # reads .env in the current directory, if present
except ImportError:
    pass

try:
    from tradingagents.default_config import DEFAULT_CONFIG
    from tradingagents.graph.trading_graph import TradingAgentsGraph
    from tradingagents.screening import TickerFinder
except ImportError:
    sys.exit(
        "Could not import `tradingagents`. Activate the environment where you "
        "ran `pip install .` inside your TradingAgents clone, then try again."
    )


def parse_args():
    p = argparse.ArgumentParser(
        description="Run the Ticker Finder Agent and log the shortlist locally."
    )
    p.add_argument(
        "--industries", default=None,
        help="Comma-separated industries/themes to scan, e.g. "
        "'AI infrastructure,GLP-1 drugs'. Defaults to configured themes.",
    )
    p.add_argument("--risk", default="mid", help="Risk profile: low | mid | high.")
    p.add_argument("--top", type=int, default=None, help="Max tickers in the shortlist.")
    p.add_argument("--date", default=str(date.today()), help="Current date, YYYY-MM-DD")
    p.add_argument("--db", default="signals.db", help="Path to the local SQLite file")
    p.add_argument(
        "--no-translate", action="store_true",
        help="Skip the Simplified Chinese translation pass (saves one extra LLM call).",
    )
    return p.parse_args()


def main():
    args = parse_args()
    init_db(args.db)

    config = DEFAULT_CONFIG.copy()
    if args.risk not in config["ticker_finder_risk_bands"]:
        sys.exit(
            f"Unknown risk profile '{args.risk}'. Choose one of: "
            f"{', '.join(config['ticker_finder_risk_bands'])}"
        )

    industries = (
        [s.strip() for s in args.industries.split(",") if s.strip()]
        if args.industries else None
    )

    ta = TradingAgentsGraph(debug=False, config=config)

    print(f"Scanning news for a {args.risk}-risk shortlist...")
    shortlist = [s.model_dump() for s in TickerFinder(ta.quick_thinking_llm).find(
        config, args.date, industries=industries, risk_profile=args.risk, top_n=args.top,
    )]

    zh = {}
    if not args.no_translate and shortlist:
        print("Translating to Simplified Chinese...")
        # One batched call for the whole shortlist rather than one call per
        # ticker — much cheaper.
        flat = {}
        for i, s in enumerate(shortlist):
            flat[f"t{i}_industry"] = s.get("industry") or ""
            flat[f"t{i}_catalyst_summary"] = s.get("catalyst_summary") or ""
        zh = translate_to_chinese(ta.quick_thinking_llm, flat)
        if not zh:
            print("  ! Translation failed or unavailable; saving English only")

    for i, s in enumerate(shortlist):
        s["industry_zh"] = zh.get(f"t{i}_industry")
        s["catalyst_summary_zh"] = zh.get(f"t{i}_catalyst_summary")

    save_screened_tickers(
        args.db,
        run_timestamp=datetime.now().isoformat(timespec="seconds"),
        curr_date=args.date,
        risk_profile=args.risk,
        tickers=shortlist,
    )

    if shortlist:
        for s in shortlist:
            print(f"  {s['ticker']} ({s['company_name']}) — {s['news_confidence']} confidence")
    else:
        print("  No candidates matched the news scan and risk filter.")

    print(f"\nSaved to {args.db}")
    print("Run `python dashboard.py` and open the Asset tab to view it.")


if __name__ == "__main__":
    main()
