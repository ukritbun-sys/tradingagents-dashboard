#!/usr/bin/env python3
"""
Fetch TradingAgents signals for one or more tickers and log them locally.

IMPORTANT: This script ONLY calls TradingAgentsGraph.propagate(), which runs
the multi-agent analysis and returns a rating (Buy / Overweight / Hold /
Underweight / Sell) plus the reasoning behind it. Nothing here — and nothing
in TradingAgents itself — sends an order to a broker or exchange. This is
read-only research output that gets written to a local SQLite file, which
dashboard.py then displays.

Usage:
    python fetch_signals.py --tickers NVDA,AAPL,TSLA
    python fetch_signals.py --tickers NVDA --date 2026-07-08
    python fetch_signals.py --tickers NVDA --db signals.db
    python fetch_signals.py --tickers NVDA --team "Momentum Desk"
    python fetch_signals.py --tickers NVDA --llm-provider kimi --deep-model kimi-k2.5 --quick-model kimi-k2.5

Prereqs:
    - You've already run `pip install .` inside your TradingAgents clone
      (or otherwise have the `tradingagents` package importable).
    - You've set at least one LLM provider key (e.g. OPENAI_API_KEY) as
      an environment variable or in a .env file loaded before this runs.
"""
import argparse
import sys
from datetime import date, datetime

from db import fetch_team_def, find_open_signal_at_entry, init_db, save_signal
from extraction import (
    extract_float_fuzzy,
    extract_text,
    extract_trader_action,
    proposes_position,
    validate_levels,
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
except ImportError:
    sys.exit(
        "Could not import `tradingagents`. Activate the environment where you "
        "ran `pip install .` inside your TradingAgents clone, then try again."
    )


def parse_args():
    p = argparse.ArgumentParser(
        description="Fetch TradingAgents signals and log them locally (no orders placed)."
    )
    p.add_argument(
        "--tickers", required=True,
        help="Comma-separated tickers, e.g. NVDA,AAPL,TSLA",
    )
    p.add_argument(
        "--date", default=str(date.today()),
        help="Trade date YYYY-MM-DD (default: today)",
    )
    p.add_argument("--db", default="signals.db", help="Path to the local SQLite file")
    p.add_argument(
        "--no-translate", action="store_true",
        help="Skip the Simplified Chinese translation pass (saves one extra LLM call per ticker).",
    )
    p.add_argument(
        "--team", default=None,
        help="Run as a named team (must already exist — build one in the dashboard's "
        "AI Trader tab, or via db.save_team_def). Uses that team's analyst subset and "
        "tags every signal with the team name. Omit to run the full default roster untagged.",
    )
    p.add_argument(
        "--llm-provider", default=None,
        help="Override tradingagents.default_config.DEFAULT_CONFIG's llm_provider for this "
        "run only (e.g. 'kimi'). Needs that provider's API key set — see "
        "tradingagents/llm_clients/api_key_env.py for which env var. Usually given together "
        "with --deep-model/--quick-model, since a model ID only makes sense for its own "
        "provider. Omit all three to use the default config unchanged.",
    )
    p.add_argument("--deep-model", default=None, help="Override deep_think_llm for this run only.")
    p.add_argument("--quick-model", default=None, help="Override quick_think_llm for this run only.")
    return p.parse_args()


def main():
    args = parse_args()
    tickers = [t.strip().upper() for t in args.tickers.split(",") if t.strip()]

    init_db(args.db)

    config = DEFAULT_CONFIG.copy()
    if args.llm_provider:
        config["llm_provider"] = args.llm_provider
    if args.deep_model:
        config["deep_think_llm"] = args.deep_model
    if args.quick_model:
        config["quick_think_llm"] = args.quick_model

    graph_kwargs = {}
    if args.team:
        team = fetch_team_def(args.db, args.team)
        if team is None:
            sys.exit(
                f"No team named '{args.team}'. Build it first in the dashboard's "
                "AI Trader tab, then try again."
            )
        graph_kwargs["selected_analysts"] = team["analysts"]
    ta = TradingAgentsGraph(debug=False, config=config, **graph_kwargs)

    team_suffix = f" as team '{args.team}'" if args.team else ""
    for ticker in tickers:
        print(f"Analyzing {ticker} for {args.date}{team_suffix} ...")
        try:
            final_state, rating = ta.propagate(ticker, args.date)
        except Exception as exc:
            print(f"  FAILED: {exc}")
            continue

        final_decision = final_state.get("final_trade_decision", "")
        trader_plan = final_state.get("trader_investment_plan", "")
        combined_text = f"{trader_plan}\n\n{final_decision}"

        trader_action = extract_trader_action(trader_plan)

        if proposes_position(trader_plan):
            # Prefer the Trader/Portfolio Manager's own structured fields —
            # already validated for presence and entry/stop-loss direction by
            # TradingAgents' completeness-check retry (see
            # tradingagents/agents/trader/trader.py and
            # .../managers/portfolio_manager.py) — over regex, which exists
            # only to cover the cases where structured output wasn't
            # available at all (e.g. a provider's free-text fallback, such as
            # Kimi's thinking-mode/tool_choice conflict) and there's nothing
            # else to read.
            entry_price = final_state.get("trader_entry_price")
            stop_loss = final_state.get("trader_stop_loss")
            price_target = final_state.get("pm_price_target")

            if stop_loss is None:
                stop_loss = extract_float_fuzzy("Stop Loss", trader_plan, combined_text)
            if entry_price is None:
                entry_price = extract_float_fuzzy("Entry Price", trader_plan, combined_text, anchor=stop_loss)
            if price_target is None:
                price_target = extract_float_fuzzy("Price Target", final_decision, combined_text, anchor=stop_loss)

            # Models routinely emit long-side geometry on bearish ratings. Drop any
            # level that contradicts the signal's direction rather than storing a
            # trade that can never settle correctly. See validate_levels(). This
            # runs regardless of source (structured or regex) as a last line of
            # defense — cheap insurance, not a sign the structured path is untrusted.
            entry_price, stop_loss, price_target, reasons = validate_levels(
                rating, entry_price, stop_loss, price_target
            )
            for reason in reasons:
                print(f"  ! {reason}")
        else:
            # The Trader declined to open a position. Any numbers in the prose
            # belong to someone else's argument — scraping them fabricates a
            # trade no agent recommended.
            entry_price = stop_loss = price_target = None
            print(f"  · Trader action is {trader_action}; no position proposed, no levels recorded")

        if entry_price is None and stop_loss is None and price_target is None:
            # No entry/stop/target means the dashboard's activity feed has
            # nothing to show for this signal (no activity-meta line) — not a
            # real trade candidate, so don't log it at all.
            print(f"  · No levels for {ticker}; not logging (nothing to display)")
            continue

        if entry_price is not None:
            existing = find_open_signal_at_entry(
                args.db, ticker, entry_price, trader_action,
                team_name=args.team, llm_provider=config["llm_provider"],
            )
            if existing is not None:
                # Whether that earlier signal has already been entered or is
                # still awaiting entry, a fresh signal proposing the exact
                # same level is the same trade idea, not a new one — logging
                # it again would double up exposure/PNL for one real position.
                print(
                    f"  · Same entry price ({entry_price}) and direction ({trader_action}) as "
                    f"an already-open signal from {existing['trade_date']} "
                    f"(run {existing['run_timestamp']}) — not opening another pending order "
                    "for the same level."
                )
                continue

        zh = {}
        if not args.no_translate:
            print("  Translating to Simplified Chinese...")
            zh = translate_to_chinese(ta.quick_thinking_llm, {
                "final_decision": final_decision,
                "trader_plan": trader_plan,
                "market_report": final_state.get("market_report", ""),
                "sentiment_report": final_state.get("sentiment_report", ""),
                "news_report": final_state.get("news_report", ""),
                "fundamentals_report": final_state.get("fundamentals_report", ""),
            })
            if not zh:
                print("  ! Translation failed or unavailable; saving English only")

        save_signal(
            args.db,
            run_timestamp=datetime.now().isoformat(timespec="seconds"),
            ticker=ticker,
            trade_date=args.date,
            rating=rating,
            final_decision=final_decision,
            market_report=final_state.get("market_report", ""),
            sentiment_report=final_state.get("sentiment_report", ""),
            news_report=final_state.get("news_report", ""),
            fundamentals_report=final_state.get("fundamentals_report", ""),
            llm_provider=config["llm_provider"],
            deep_model=config["deep_think_llm"],
            quick_model=config["quick_think_llm"],
            trader_plan=trader_plan,
            trader_action=trader_action,
            entry_price=entry_price,
            stop_loss=stop_loss,
            price_target=price_target,
            time_horizon=final_state.get("pm_time_horizon") or extract_text("Time Horizon", final_decision),
            final_decision_zh=zh.get("final_decision"),
            trader_plan_zh=zh.get("trader_plan"),
            market_report_zh=zh.get("market_report"),
            sentiment_report_zh=zh.get("sentiment_report"),
            news_report_zh=zh.get("news_report"),
            fundamentals_report_zh=zh.get("fundamentals_report"),
            team_name=args.team,
        )
        print(f"  -> {rating}")

    print(f"\nDone. Signals saved to {args.db}")
    print("Run `python dashboard.py` and open http://127.0.0.1:5050 to view them.")


if __name__ == "__main__":
    main()
