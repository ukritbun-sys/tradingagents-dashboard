# TradingAgents Signal Desk

A local, read-only dashboard for TradingAgents signals. It never places an
order — `fetch_signals.py` only calls `TradingAgentsGraph.propagate()`,
which returns a rating (Buy / Overweight / Hold / Underweight / Sell) and
the reasoning behind it. That's logged to a local SQLite file, which the
dashboard displays.

```
you run fetch_signals.py  →  signals.db (local file)  →  dashboard.py (localhost:5050)
```

## 1. Set up TradingAgents itself

```bash
git clone https://github.com/TauricResearch/TradingAgents.git
cd TradingAgents
conda create -n tradingagents python=3.12
conda activate tradingagents
pip install .
```

Copy `.env.example` to `.env` inside that folder and add **one** LLM key
(this determines which model does the analysis):

```bash
cp .env.example .env
# then edit .env and set e.g.:
# OPENAI_API_KEY=sk-...
```

Load it before running anything:
```bash
export $(grep -v '^#' .env | xargs)   # macOS/Linux
# or just `pip install python-dotenv` and load it in fetch_signals.py if you prefer
```

## 2. Add this dashboard folder

Copy this `tradingagents-dashboard/` folder anywhere convenient — it doesn't
need to live inside the TradingAgents repo, it just needs to run in the same
Python environment (so `import tradingagents` works).

```bash
cd tradingagents-dashboard
pip install -r requirements.txt
```

## 3. Fetch signals (no orders placed)

```bash
python fetch_signals.py --tickers NVDA,AAPL,TSLA
```

Runs the full multi-agent analysis for each ticker and logs the rating +
reasoning to `signals.db`. Nothing is sent to a broker — this is the same
as calling `propagate()` directly. Run this as often as you like (e.g. once
after market close) to build up history.

## 4. View the dashboard

```bash
python dashboard.py
```

Open **http://127.0.0.1:5050**. It shows:
- A scrolling ticker tape of the latest signals
- Buy/Overweight/Hold/Underweight/Sell counts
- A rating-distribution chart and a per-ticker trend chart
- A full signal log — click any row to expand the agents' reasoning
  (final decision, plus market/sentiment/news/fundamentals reports)

It polls `signals.db` every 30 seconds, so if you leave it open while
`fetch_signals.py` runs elsewhere, it updates on its own.

## Automating it (optional)

To build a daily history automatically, schedule `fetch_signals.py`:

```bash
# crontab -e   (run at 5pm every weekday, after US markets close)
0 17 * * 1-5 cd /path/to/tradingagents-dashboard && /path/to/conda/envs/tradingagents/bin/python fetch_signals.py --tickers NVDA,AAPL,TSLA
```

## Win Rate tracking

Signals can carry an optional entry price, stop-loss, and price target (the
agents fill these in when they judge specific levels are warranted — not
guaranteed on every signal). `check_outcomes.py` checks open signals against
the live price and **permanently** records `win` or `loss` the first time a
level is crossed — it never re-checks a settled signal, so your win rate
won't flicker depending on when you happen to look.

```bash
python check_outcomes.py
```

Run it any time; the dashboard's **Win Rate** card and the **Status** column
reflect whatever's been settled so far. Caveat worth knowing: this only sees
price at the moment it runs — if price briefly touched a level and moved
back before the next check, that touch is missed. Run it reasonably often
(see automation below) to keep the gap small.

## Automating it

Two scheduled jobs, using macOS's built-in `launchd` (more reliable than
`cron` on modern macOS, which often blocks cron's background permissions):

- **`run_fetch.sh`** — runs the full multi-agent analysis for your watchlist
  once a day (costs LLM tokens each time).
- **`run_check_outcomes.sh`** — just checks prices against existing levels,
  no LLM calls, cheap to run every few hours.

**1. Edit the paths and watchlist**

Open `run_fetch.sh` and `run_check_outcomes.sh` and check `PROJECT_DIR` and
`VENV_DIR` match your actual folders (run `pwd` inside each folder to
confirm — they're pre-filled assuming `/Users/admin/Documents/...`, adjust
if yours differ). Edit `WATCHLIST` in `run_fetch.sh` to your tickers.

**2. Make them executable and install the schedules**

```bash
chmod +x run_fetch.sh run_check_outcomes.sh
cp com.tradingagents.fetch.plist ~/Library/LaunchAgents/
cp com.tradingagents.checkoutcomes.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.tradingagents.fetch.plist
launchctl load ~/Library/LaunchAgents/com.tradingagents.checkoutcomes.plist
```

By default: `run_fetch.sh` runs weekdays at 8:00 AM (edit the `Hour`/`Minute`
values in the `.plist` if you want a different time), and
`run_check_outcomes.sh` runs every 4 hours (`StartInterval` is in seconds —
`14400` = 4 hours).

**3. Test immediately without waiting for the schedule**

```bash
launchctl start com.tradingagents.fetch
launchctl start com.tradingagents.checkoutcomes
```

Check the log files it creates (`fetch.log`, `check_outcomes.log`, and the
`.error.log` versions) in this folder to confirm they ran.

**4. To turn either one off**

```bash
launchctl unload ~/Library/LaunchAgents/com.tradingagents.fetch.plist
launchctl unload ~/Library/LaunchAgents/com.tradingagents.checkoutcomes.plist
```

Note: your Mac needs to be on (not asleep) at the scheduled time — launchd
runs missed jobs shortly after wake, but won't wake the Mac itself.

## Optional: also sync to Google Sheets

If you still want a copy in Sheets (e.g. to share with others), see
`sync_to_gsheet.py` — it needs a one-time Google Cloud service-account
setup (steps are in the file's docstring), then:

```bash
pip install gspread google-auth
python sync_to_gsheet.py --sheet-id <your_sheet_id>
```

## If/when you want to actually trade on a signal

This project intentionally stops at the signal. If you later want to act
on one, that's a separate, deliberate step you'd add yourself — e.g. wiring
the `rating` value to a broker API such as Alpaca (which has a paper-trading
mode worth using first). Nothing here does that automatically, on purpose.
