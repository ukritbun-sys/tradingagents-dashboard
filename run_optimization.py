#!/usr/bin/env python3
"""
Run the Optimization Agent and log a team performance review locally.

IMPORTANT: This only calls TeamOptimizer.review_team(), which reads
TradingAgents' own memory log plus its saved per-run report logs and produces
an advisory scorecard grading each pipeline agent's track record. Nothing
here edits the pipeline, disables an analyst, or changes any prompt — you act
on the recommendations yourself. Read-only research output, written to the
same local SQLite file dashboard.py displays.

Usage:
    python run_optimization.py
    python run_optimization.py --min-samples 3
    python run_optimization.py --db signals.db
    python run_optimization.py --team "Momentum Desk"
    python run_optimization.py --llm-provider kimi --deep-model kimi-k2.5 --quick-model kimi-k2.5

Prereqs:
    - You've already run `pip install .` inside your TradingAgents clone
      (or otherwise have the `tradingagents` package importable).
    - You've set at least one LLM provider key (e.g. OPENAI_API_KEY) as
      an environment variable or in a .env file loaded before this runs.
    - You have some resolved decisions in TradingAgents' memory log (run
      fetch_signals.py a few times first, on the same tickers, and let a
      later run resolve their outcomes) — otherwise every agent role will
      report as "insufficient data".
"""
import argparse
import sys
from datetime import datetime

from db import fetch_signal_keys, fetch_team_def, init_db, save_team_review
from translate import translate_to_chinese

try:
    from dotenv import load_dotenv
    load_dotenv()  # reads .env in the current directory, if present
except ImportError:
    pass

try:
    from tradingagents.default_config import DEFAULT_CONFIG
    from tradingagents.graph.trading_graph import TradingAgentsGraph
    from tradingagents.optimization import TeamOptimizer
except ImportError:
    sys.exit(
        "Could not import `tradingagents`. Activate the environment where you "
        "ran `pip install .` inside your TradingAgents clone, then try again."
    )


def parse_args():
    p = argparse.ArgumentParser(
        description="Run the Optimization Agent and log the team review locally."
    )
    p.add_argument(
        "--min-samples", type=int, default=None,
        help="Override optimization_min_samples (minimum resolved runs per "
        "agent role before it's graded) for this run.",
    )
    p.add_argument("--db", default="signals.db", help="Path to the local SQLite file")
    p.add_argument(
        "--no-translate", action="store_true",
        help="Skip the Simplified Chinese translation pass (saves one extra LLM call).",
    )
    p.add_argument(
        "--team", default=None,
        help="Scope the review to one team's own resolved decisions (must already exist — "
        "build one in the dashboard's AI Trader tab). Omit for the system-wide review "
        "across every resolved decision, regardless of team.",
    )
    p.add_argument(
        "--llm-provider", default=None,
        help="Override tradingagents.default_config.DEFAULT_CONFIG's llm_provider for this "
        "run — used both to do the grading itself and, combined with --team if given, to "
        "scope the review to only signals logged under this same provider (so 'review Kimi's "
        "decisions' doesn't get diluted with another provider's runs). Needs that provider's "
        "API key set — see tradingagents/llm_clients/api_key_env.py. Omit to use the default.",
    )
    p.add_argument("--deep-model", default=None, help="Override deep_think_llm for this run only.")
    p.add_argument("--quick-model", default=None, help="Override quick_think_llm for this run only.")
    return p.parse_args()


def main():
    args = parse_args()
    init_db(args.db)

    if args.team and fetch_team_def(args.db, args.team) is None:
        sys.exit(
            f"No team named '{args.team}'. Build it first in the dashboard's "
            "AI Trader tab, then try again."
        )

    allowed_keys = None
    if args.team or args.llm_provider:
        allowed_keys = fetch_signal_keys(args.db, team_name=args.team, llm_provider=args.llm_provider)
        if not allowed_keys:
            print("No matching signals logged yet — every role will report insufficient "
                  "data. Run fetch_signals.py with the same --team/--llm-provider first.")

    config = DEFAULT_CONFIG.copy()
    if args.llm_provider:
        config["llm_provider"] = args.llm_provider
    if args.deep_model:
        config["deep_think_llm"] = args.deep_model
    if args.quick_model:
        config["quick_think_llm"] = args.quick_model
    ta = TradingAgentsGraph(debug=False, config=config)

    print("Reviewing team performance from resolved decisions...")
    review = TeamOptimizer(ta.quick_thinking_llm).review_team(
        config, min_samples=args.min_samples, allowed_keys=allowed_keys,
    )
    grades = [g.model_dump() for g in review.grades]

    zh = {}
    if not args.no_translate:
        print("Translating to Simplified Chinese...")
        # One batched call for the whole review (overall_notes + every grade's
        # free-text fields) rather than one call per agent — much cheaper.
        flat = {"overall_notes": review.overall_notes}
        for i, g in enumerate(grades):
            flat[f"g{i}_strengths"] = g.get("strengths") or ""
            flat[f"g{i}_weaknesses"] = g.get("weaknesses") or ""
            flat[f"g{i}_feedback_for_user"] = g.get("feedback_for_user") or ""
            flat[f"g{i}_proposed_replacement"] = g.get("proposed_replacement") or ""
        zh = translate_to_chinese(ta.quick_thinking_llm, flat)
        if not zh:
            print("  ! Translation failed or unavailable; saving English only")

    for i, g in enumerate(grades):
        g["strengths_zh"] = zh.get(f"g{i}_strengths")
        g["weaknesses_zh"] = zh.get(f"g{i}_weaknesses")
        g["feedback_for_user_zh"] = zh.get(f"g{i}_feedback_for_user")
        g["proposed_replacement_zh"] = zh.get(f"g{i}_proposed_replacement")

    save_team_review(
        args.db,
        run_timestamp=datetime.now().isoformat(timespec="seconds"),
        generated_at=review.generated_at,
        sample_size_total=review.sample_size_total,
        overall_notes=review.overall_notes,
        insufficient_data_roles=",".join(review.insufficient_data_roles),
        grades=grades,
        overall_notes_zh=zh.get("overall_notes"),
        team_name=args.team,
        llm_provider=config["llm_provider"],
        deep_model=config["deep_think_llm"],
        quick_model=config["quick_think_llm"],
    )

    if review.grades:
        for g in review.grades:
            print(f"  {g.agent_name}: {g.grade} ({g.recommendation})")
    else:
        print(f"  No agents graded this run: {review.overall_notes}")
    if review.insufficient_data_roles:
        print(f"  Not enough data yet for: {', '.join(review.insufficient_data_roles)}")

    print(f"\nSaved to {args.db}")
    print("Run `python dashboard.py` and open the AI Trader tab to view it.")


if __name__ == "__main__":
    main()
