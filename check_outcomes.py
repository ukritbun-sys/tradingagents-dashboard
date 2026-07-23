#!/usr/bin/env python3
"""
Check open signals against actual historical price action and permanently
record 'win' or 'loss' — but only ever starting from the day price actually
reached the entry level, not from the day the signal was issued.

Why this matters: checking only today's live price against a stop-loss or
target (as an earlier version of this script did) can register a "loss" for
a position that, realistically, was never even entered — e.g. a signal with
entry=182 and stop=170 where the stock never traded anywhere near 182 before
separately drifting to 168 for unrelated reasons. That's not a stopped-out
trade; it's a trade that was never opened. This version uses daily OHLC
history to find the first day price actually crossed the entry level, and
only evaluates stop/target using days from that point forward.

If a signal has no extractable entry_price at all (the agents didn't state
one), there's nothing to gate on — it falls back to evaluating stop/target
from the signal's trade_date directly, same as before.

If price never reaches entry within ENTRY_EXPIRY_DAYS calendar days of
trade_date, the signal is marked 'expired' - a neutral outcome, excluded
from win rate entirely (nothing was lost; no capital was ever deployed).
This is as permanent as a win/loss settlement: an expired signal is never
re-checked, even if price later reaches the entry level.

Design choices carried over from the original version:
- Once settled, a signal is NEVER re-checked or flipped back.
- This only reads prices. It never places an order.

Known simplification: daily OHLC (not intraday) means if both a stop and a
target level were crossed within the same trading day, we can't know which
happened first — this script conservatively records it as a loss in that
case, rather than assuming the better outcome.

Every run also backfills the daily_prices table (see _backfill_price_history)
with the daily closes for every real signal's tracking window — this is what
lets the dashboard's Performance chart reconstruct what a position's
unrealized PNL actually was on a past day, not just today.

Usage:
    python check_outcomes.py
    python check_outcomes.py --db signals.db
"""
import argparse
import sqlite3
from contextlib import closing
from datetime import date, datetime

from db import init_db, save_daily_prices

BULLISH = {"Buy", "Overweight"}
BEARISH = {"Sell", "Underweight"}

# If price hasn't reached entry within this many CALENDAR days of trade_date,
# the trade idea is treated as stale rather than left waiting indefinitely.
# A limit order nobody would leave open for months shouldn't be tracked as
# live either — the reasoning behind it only gets more dated with time.
ENTRY_EXPIRY_DAYS = 7


def _fetch_history(ticker: str, start_date: str):
    """Daily OHLC bars from start_date to today. Returns None on failure."""
    import yfinance as yf

    try:
        hist = yf.Ticker(ticker).history(start=start_date)
        if hist is None or hist.empty:
            return None
        return hist
    except Exception as exc:
        print(f"  Could not fetch history for {ticker}: {exc}")
        return None


def _find_entry_day(hist, entry_price: float):
    """First day the daily [Low, High] range includes entry_price. Returns (date_str, price) or None."""
    for ts, row in hist.iterrows():
        if row["Low"] <= entry_price <= row["High"]:
            return ts.strftime("%Y-%m-%d"), float(entry_price)
    return None


def _find_outcome_day(hist, bullish: bool, stop_loss, price_target):
    """First day (from the given history slice) that crosses stop or target.

    Returns (outcome, date_str, price) or None if neither was hit yet.
    If both are hit on the same day, conservatively records a loss (see
    module docstring — daily bars can't tell us which happened first).
    """
    for ts, row in hist.iterrows():
        hit_stop = stop_loss is not None and (
            row["Low"] <= stop_loss if bullish else row["High"] >= stop_loss
        )
        hit_target = price_target is not None and (
            row["High"] >= price_target if bullish else row["Low"] <= price_target
        )
        if hit_stop:
            return "loss", ts.strftime("%Y-%m-%d"), float(stop_loss)
        if hit_target:
            return "win", ts.strftime("%Y-%m-%d"), float(price_target)
    return None


def _backfill_price_history(db_path: str) -> None:
    """Persist daily closes for every real (trackable) signal's tracking
    window — entered_at (or trade_date, if never entered) through settled_at
    (or today, if still open) — into the daily_prices table.

    This is what lets the dashboard reconstruct what a position's unrealized
    PNL actually was on a past day, not just its live price today. Runs on
    every check_outcomes.py call (not gated on outcome IS NULL like the
    settlement logic above) so it also backfills signals that were already
    settled before this feature existed — their open-period prices were
    never captured, and settlement alone doesn't tell you the path it took
    to get there. Safe and cheap to re-run: one yfinance call per ticker
    (not per signal), and save_daily_prices() upserts.
    """
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """
            SELECT ticker, trade_date, entered_at, settled_at
            FROM signals
            WHERE rating != 'Hold' AND entry_price IS NOT NULL
              AND (stop_loss IS NOT NULL OR price_target IS NOT NULL)
            """
        ).fetchall()

    if not rows:
        return

    today = date.today().isoformat()
    windows: dict[str, list[str]] = {}
    for r in rows:
        start = r["entered_at"] or r["trade_date"]
        end = r["settled_at"] or today
        if r["ticker"] not in windows:
            windows[r["ticker"]] = [start, end]
        else:
            windows[r["ticker"]][0] = min(windows[r["ticker"]][0], start)
            windows[r["ticker"]][1] = max(windows[r["ticker"]][1], end)

    saved_days = 0
    for ticker, (start, _end) in windows.items():
        # _fetch_history always runs through today regardless of the window's
        # own end — a settled trade's tail end is irrelevant, but harmless to
        # over-fetch; the reconstruction logic only ever reads the dates it needs.
        hist = _fetch_history(ticker, start)
        if hist is None:
            continue
        prices = {ts.strftime("%Y-%m-%d"): float(row["Close"]) for ts, row in hist.iterrows()}
        save_daily_prices(db_path, ticker, prices)
        saved_days += len(prices)

    print(f"  Backfilled {saved_days} daily close(s) across {len(windows)} ticker(s) for the portfolio history chart.")


def main(db_path: str = "signals.db") -> None:
    init_db(db_path)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        open_rows = conn.execute(
            """
            SELECT id, ticker, rating, trade_date, entry_price, stop_loss,
                   price_target, entered_at
            FROM signals
            WHERE outcome IS NULL
              AND rating != 'Hold'
              AND (stop_loss IS NOT NULL OR price_target IS NOT NULL)
            """
        ).fetchall()

        if not open_rows:
            print("No open, trackable signals to check.")
            _backfill_price_history(db_path)
            return

        settled = 0
        entered = 0
        expired = 0
        today = date.today()
        for row in open_rows:
            bullish = row["rating"] in BULLISH
            history_start = row["entered_at"] or row["trade_date"]
            hist = _fetch_history(row["ticker"], history_start)
            if hist is None:
                continue

            entered_at = row["entered_at"]

            # A signal with no entry_price is evaluated from trade_date. That is
            # sound for a long (the stop sits below market; price falling through
            # it is a genuine stop-out) but not for a short, whose stop must sit
            # ABOVE market. If a bearish signal arrives with its stop already
            # breached on day one, the level was never a valid short stop — the
            # model emitted long-side geometry. Settling it would record a Loss
            # for a position that never existed. Skip it instead.
            #
            # Observed 2026-07-09/10: CRWV (stop 76.77) and MU (stop 889) both
            # settled as instant Losses this way, with no entry and price already
            # above the stop. Three of three "settled" trades were artifacts.
            if row["entry_price"] is None and not bullish and row["stop_loss"] is not None:
                first_bar = hist.iloc[0]
                if first_bar["High"] >= row["stop_loss"]:
                    print(
                        f"  {row['ticker']} (id {row['id']}): skipping — bearish stop "
                        f"{row['stop_loss']} already breached at trade_date "
                        f"(high {first_bar['High']:.2f}); not a valid short level"
                    )
                    continue

            # Gate on entry first, if this signal has one and hasn't entered yet.
            if row["entry_price"] is not None and entered_at is None:
                found = _find_entry_day(hist, row["entry_price"])
                if found is None:
                    trade_date = datetime.strptime(row["trade_date"], "%Y-%m-%d").date()
                    days_waiting = (today - trade_date).days
                    if days_waiting >= ENTRY_EXPIRY_DAYS:
                        conn.execute(
                            "UPDATE signals SET outcome='expired', settled_at=? WHERE id=?",
                            (today.isoformat(), row["id"]),
                        )
                        expired += 1
                        print(
                            f"  {row['ticker']} (id {row['id']}): expired — {days_waiting} days "
                            f"since trade_date ({row['trade_date']}) without reaching entry "
                            f"{row['entry_price']}"
                        )
                    continue  # either still waiting (not yet expired) or just expired above
                entered_at, entered_price = found
                conn.execute(
                    "UPDATE signals SET entered_at=?, entered_price=? WHERE id=?",
                    (entered_at, entered_price, row["id"]),
                )
                entered += 1
                print(f"  {row['ticker']} (id {row['id']}): entered at {entered_price} on {entered_at}")
                # Re-slice history from the entry day forward for the outcome check below
                hist = hist[hist.index >= entered_at]

            outcome_result = _find_outcome_day(hist, bullish, row["stop_loss"], row["price_target"])
            if outcome_result:
                outcome, settled_at, price = outcome_result
                conn.execute(
                    "UPDATE signals SET outcome=?, settled_price=?, settled_at=? WHERE id=?",
                    (outcome, price, settled_at, row["id"]),
                )
                settled += 1
                print(f"  {row['ticker']} (id {row['id']}): {outcome.upper()} at {price} on {settled_at}")

        conn.commit()
        print(f"\nChecked {len(open_rows)} open signal(s): {entered} newly entered, "
              f"{settled} newly settled, {expired} newly expired.")

    _backfill_price_history(db_path)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="Settle open TradingAgents signals using historical price action.")
    p.add_argument("--db", default="signals.db")
    args = p.parse_args()
    main(args.db)
