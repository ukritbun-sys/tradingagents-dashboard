#!/usr/bin/env python3
"""
Export signals and their full agent reports to CSV — one row per signal, one
column per agent.

Every report the pipeline produced is already stored per signal; the dashboard
just hides them behind a click. This pulls them out for reading, diffing, or
feeding somewhere else.

A caveat worth knowing before you open the result in a spreadsheet: these
reports are long, often several thousand characters each, and six of them ride
on every row. Excel silently truncates any cell past 32,767 characters and
Numbers gives up sooner. The CSV is valid either way — Python, pandas, and a
text editor will read it fine — but for spreadsheet viewing use --summary,
which truncates each report to a readable excerpt.

Only signals with an entry_price are exported by default. A signal without one
cannot be entry-gated, so it does not describe a position. Use --all to
override.

Usage:
    python export_reports.py
    python export_reports.py --summary
    python export_reports.py --all --out everything.csv
"""
import argparse
import csv
import sqlite3
import sys
from contextlib import closing

from db import init_db

REPORT_COLUMNS = [
    ("final_decision", "Final Decision"),
    ("trader_plan", "Trader Plan"),
    ("market_report", "Market Analyst"),
    ("sentiment_report", "Sentiment Analyst"),
    ("news_report", "News Analyst"),
    ("fundamentals_report", "Fundamentals Analyst"),
]

META_COLUMNS = [
    ("run_timestamp", "Run Time"),
    ("ticker", "Ticker"),
    ("trade_date", "Trade Date"),
    ("rating", "Rating"),
    ("entry_price", "Entry"),
    ("stop_loss", "Stop"),
    ("price_target", "Target"),
    ("time_horizon", "Horizon"),
    ("outcome", "Outcome"),
    ("settled_price", "Settled Price"),
    ("settled_at", "Settled At"),
    ("llm_provider", "Provider"),
    ("deep_model", "Deep Model"),
]

# Excel's hard cell limit. Staying under it keeps --summary output openable.
SUMMARY_CHARS = 1500


def _clean(text: str | None, summary: bool) -> str:
    """Normalise a report for CSV. Truncates on a word boundary in summary mode."""
    if not text:
        return ""
    text = text.strip()
    if not summary or len(text) <= SUMMARY_CHARS:
        return text
    cut = text[:SUMMARY_CHARS].rsplit(" ", 1)[0]
    return f"{cut}… [{len(text):,} chars total — re-run without --summary for full text]"


def main(db_path: str, out_path: str, summary: bool, include_all: bool) -> None:
    init_db(db_path)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        where = "" if include_all else "WHERE entry_price IS NOT NULL"
        rows = conn.execute(
            f"SELECT * FROM signals {where} ORDER BY run_timestamp DESC"
        ).fetchall()

    if not rows:
        which = "signals" if include_all else "signals with an entry price"
        print(f"No {which} to export.", file=sys.stderr)
        print("Run fetch_signals.py first, or pass --all to include entry-less signals.")
        return

    headers = [label for _, label in META_COLUMNS] + [label for _, label in REPORT_COLUMNS]

    with open(out_path, "w", newline="", encoding="utf-8-sig") as fh:
        # utf-8-sig: Excel misreads plain UTF-8 CSVs, mangling any non-ASCII
        # character the analysts used (— and … show up constantly).
        writer = csv.writer(fh, quoting=csv.QUOTE_ALL)
        writer.writerow(headers)
        for row in rows:
            meta = [row[key] if row[key] is not None else "" for key, _ in META_COLUMNS]
            reports = [_clean(row[key], summary) for key, _ in REPORT_COLUMNS]
            writer.writerow(meta + reports)

    longest = max(
        (len(row[key] or "") for row in rows for key, _ in REPORT_COLUMNS),
        default=0,
    )
    print(f"Exported {len(rows)} signal(s) to {out_path}")
    if summary:
        print(f"Reports truncated to {SUMMARY_CHARS:,} chars for spreadsheet viewing.")
    elif longest > 32767:
        print(
            f"\nNote: the longest report is {longest:,} characters. Excel truncates "
            f"cells past 32,767.\nThe file is intact — pandas and text editors read it "
            f"fine — but for spreadsheet\nviewing re-run with --summary."
        )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="Export signals and agent reports to CSV.")
    p.add_argument("--db", default="signals.db")
    p.add_argument("--out", default="signal_reports.csv")
    p.add_argument("--summary", action="store_true",
                   help=f"Truncate each report to {SUMMARY_CHARS} chars so Excel can open it")
    p.add_argument("--all", action="store_true",
                   help="Include signals with no entry price (hidden in the dashboard)")
    args = p.parse_args()
    main(args.db, args.out, args.summary, args.all)
