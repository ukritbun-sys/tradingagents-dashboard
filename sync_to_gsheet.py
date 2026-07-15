#!/usr/bin/env python3
"""
OPTIONAL. Only needed if you want a copy of your signals in Google Sheets
in addition to (or instead of) the local dashboard.

Setup (one-time):
    1. pip install gspread google-auth
    2. Google Cloud Console -> create a project -> enable "Google Sheets API"
       -> create a Service Account -> create a JSON key -> save as
       service_account.json next to this script.
    3. Create a Google Sheet, and share it (Editor access) with the
       service account's email address (looks like xxx@xxx.iam.gserviceaccount.com,
       found inside service_account.json).
    4. Copy the sheet's ID from its URL:
       https://docs.google.com/spreadsheets/d/<THIS_PART>/edit

Usage:
    python sync_to_gsheet.py --sheet-id <YOUR_SHEET_ID>
"""
import argparse

import gspread
from google.oauth2.service_account import Credentials

from db import fetch_all

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
HEADER = [
    "run_timestamp", "ticker", "trade_date", "rating",
    "llm_provider", "deep_model", "quick_model",
]


def main():
    p = argparse.ArgumentParser(description="Sync signals.db to a Google Sheet.")
    p.add_argument("--sheet-id", required=True)
    p.add_argument("--db", default="signals.db")
    p.add_argument("--creds", default="service_account.json")
    args = p.parse_args()

    creds = Credentials.from_service_account_file(args.creds, scopes=SCOPES)
    gc = gspread.authorize(creds)
    sheet = gc.open_by_key(args.sheet_id).sheet1

    rows = fetch_all(args.db)
    sheet.clear()
    sheet.append_row(HEADER)
    for r in rows:
        sheet.append_row([r.get(k, "") for k in HEADER])

    print(f"Synced {len(rows)} signals to https://docs.google.com/spreadsheets/d/{args.sheet_id}")


if __name__ == "__main__":
    main()
