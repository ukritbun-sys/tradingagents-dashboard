#!/usr/bin/env python3
"""
Re-parse entry/stop-loss/price-target/time-horizon out of signals you've
ALREADY fetched, using the current extraction logic in extraction.py.

Why this exists: fetch_signals.py only extracts these fields at fetch time.
If extraction.py gets smarter later (e.g. the fuzzy prose fallback added
after the strict-only version), old signals wouldn't benefit — unless you
re-run the full (costly) LLM analysis again. This script avoids that: the
full reasoning text is already sitting in signals.db, so it just re-reads
it locally. No API calls, no cost, runs in under a second.

Usage:
    python backfill_levels.py
    python backfill_levels.py --db signals.db
"""
import argparse
import sqlite3
from contextlib import closing

from db import init_db
from extraction import (
    extract_float_fuzzy,
    extract_text,
    extract_trader_action,
    proposes_position,
    validate_levels,
)


def main(db_path: str = "signals.db") -> None:
    init_db(db_path)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """SELECT id, ticker, rating, trader_plan, final_decision,
                      entry_price AS old_entry, stop_loss AS old_stop, price_target AS old_target,
                      entered_at, outcome
               FROM signals"""
        ).fetchall()

        if not rows:
            print("No signals in the database yet.")
            return

        found = 0
        reset = 0
        for row in rows:
            trader_plan = row["trader_plan"] or ""
            final_decision = row["final_decision"] or ""
            combined = f"{trader_plan}\n\n{final_decision}"

            # Recoverable from the stored trader_plan for every signal, including
            # ones saved before this column existed.
            action = extract_trader_action(trader_plan)

            if proposes_position(trader_plan):
                stop = extract_float_fuzzy("Stop Loss", trader_plan, combined)
                entry = extract_float_fuzzy("Entry Price", trader_plan, combined, anchor=stop)
                target = extract_float_fuzzy("Price Target", final_decision, combined, anchor=stop)
                horizon = extract_text("Time Horizon", final_decision)

                entry, stop, target, reasons = validate_levels(row["rating"], entry, stop, target)
                for reason in reasons:
                    print(f"  ! {row['ticker']} (id {row['id']}): {reason}")
            else:
                entry = stop = target = None
                horizon = extract_text("Time Horizon", final_decision)
                print(f"  · {row['ticker']} (id {row['id']}): Trader action is {action}; "
                      f"clearing levels (no position was proposed)")

            levels_changed = (
                entry != row["old_entry"] or stop != row["old_stop"] or target != row["old_target"]
            )
            already_evaluated = row["entered_at"] is not None or row["outcome"] is not None

            if levels_changed and already_evaluated:
                # The old entered_at/outcome were computed against levels that no
                # longer apply — clear them so check_outcomes.py evaluates fresh
                # against the corrected levels, rather than leaving a stale
                # win/loss on the books.
                conn.execute(
                    """UPDATE signals
                       SET entry_price=?, stop_loss=?, price_target=?, time_horizon=?,
                           trader_action=?,
                           entered_at=NULL, entered_price=NULL,
                           outcome=NULL, settled_price=NULL, settled_at=NULL
                       WHERE id=?""",
                    (entry, stop, target, horizon, action, row["id"]),
                )
                reset += 1
                print(f"  {row['ticker']} (id {row['id']}): levels changed, reset stale entry/outcome state")
            else:
                conn.execute(
                    """UPDATE signals
                       SET entry_price=?, stop_loss=?, price_target=?, time_horizon=?,
                           trader_action=?
                       WHERE id=?""",
                    (entry, stop, target, horizon, action, row["id"]),
                )

            if entry is not None or stop is not None or target is not None:
                found += 1
                print(f"  {row['ticker']} (id {row['id']}): entry={entry} stop={stop} target={target}")

        conn.commit()
        print(f"\nRe-parsed {len(rows)} signal(s). Found at least one level for {found} of them."
              + (f" Reset stale evaluation state for {reset}." if reset else ""))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="Re-parse entry/stop/target on existing signals (no LLM calls).")
    p.add_argument("--db", default="signals.db")
    args = p.parse_args()
    main(args.db)
