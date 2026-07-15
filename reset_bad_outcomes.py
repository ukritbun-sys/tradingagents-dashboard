#!/usr/bin/env python3
"""
Clear win/loss outcomes that were recorded against levels that turned out to
be invalid, so they can be re-evaluated (or left unsettled) under the current
validation rules.

Why this is needed: check_outcomes.py deliberately never re-checks a settled
signal — a real position closes once, and a win rate that flickers depending
on when you look is worthless. That guarantee is correct, but it means a
settlement recorded from bad data is permanent unless explicitly cleared.

Three signals were settled as "Loss" on 2026-07-09/10 from entry-less bearish
stops that sat below the market — long-side geometry on a short. They stopped
out on day one without anything happening. This resets any outcome that the
current rules would not produce.

Safe to re-run. It only clears outcomes; it never invents them.

Usage:
    python reset_bad_outcomes.py            # show what would change
    python reset_bad_outcomes.py --apply    # actually clear them
"""
import argparse
import sqlite3
from contextlib import closing

from db import init_db

BULLISH = {"Buy", "Overweight"}


def main(db_path: str = "signals.db", apply: bool = False) -> None:
    init_db(db_path)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """SELECT id, ticker, rating, entry_price, stop_loss, price_target,
                      outcome, settled_price, settled_at
               FROM signals
               WHERE outcome IS NOT NULL"""
        ).fetchall()

        if not rows:
            print("No settled signals to review.")
            return

        to_clear = []
        for row in rows:
            bullish = row["rating"] in BULLISH
            # An entry-less bearish signal could only have settled against a
            # stop that was never a valid short level (a short's stop sits
            # above market). Those settlements are artifacts.
            if row["entry_price"] is None and not bullish:
                to_clear.append(row)

        if not to_clear:
            print(f"Reviewed {len(rows)} settled signal(s). None need clearing.")
            return

        print(f"Reviewed {len(rows)} settled signal(s). {len(to_clear)} settled from invalid levels:\n")
        for row in to_clear:
            print(f"  {row['ticker']} (id {row['id']}): {row['rating']}, "
                  f"entry=None stop={row['stop_loss']} -> outcome={row['outcome']} "
                  f"@ {row['settled_price']} on {row['settled_at']}")

        if not apply:
            print("\nDry run. Re-run with --apply to clear these outcomes.")
            return

        for row in to_clear:
            conn.execute(
                """UPDATE signals
                   SET outcome=NULL, settled_price=NULL, settled_at=NULL,
                       entered_at=NULL, entered_price=NULL
                   WHERE id=?""",
                (row["id"],),
            )
        conn.commit()
        print(f"\nCleared {len(to_clear)} outcome(s). Re-run check_outcomes.py to re-evaluate.")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="Clear outcomes settled from invalid levels.")
    p.add_argument("--db", default="signals.db")
    p.add_argument("--apply", action="store_true", help="Actually clear (default is dry run)")
    args = p.parse_args()
    main(args.db, args.apply)
