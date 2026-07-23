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

If the Trader declines to open a position (no entry price, stop-loss, or
price target — just a Hold with no proposed levels), that run isn't logged
at all: with nothing to show in the dashboard's activity feed, it isn't a
signal worth keeping.

If a run proposes the same entry price and direction as a signal that's
already open (whether it's still awaiting entry or already live) for the
same ticker, team, and LLM, it's skipped too — a fresh pending order at a
level you already have exposure to isn't a new trade idea, and logging it
again would double-count that exposure in the PNL stats. Different
teams/LLMs are tracked independently, so the same level from a different
desk isn't treated as a duplicate.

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

### Running fetch_signals.py etc. from the dashboard itself

The Signals tab has a **Run New Analysis** box (tickers + team), the Agent
Optimization tab has a **Run Optimization Now** button, and the
Reconciliation tab has a **Check for Conflicts Now** button — these start
the real script (`fetch_signals.py` / `run_optimization.py` /
`run_reconcile.py` / a `check_outcomes.py` button too) as a background
process, the same as running it from the terminal, and show live status + a
log tail while it runs. One job at a time: if someone else already started
one, you'll see it running and your buttons are disabled until it finishes —
this also means it costs LLM API tokens each time someone clicks it, same as
running the script by hand.

### Letting others on your network view (and run) it

By default the dashboard only listens on `127.0.0.1` (this machine). To let
other devices on your LAN open it too:

```bash
python dashboard.py --host 0.0.0.0
```

Then share `http://<this-machine's-LAN-IP>:5050` (find the IP with
`ipconfig getifaddr en0` on macOS Wi-Fi, or `ifconfig` in general). There's
no login — anyone who can reach that address can also click the run buttons
above and trigger a real (token-spending) analysis run, so only do this on
a network you trust (e.g. home/office Wi-Fi, not a public one).

### Comparing two LLMs

Every signal and every Optimization Agent review records which `llm_provider`
/ `deep_model` / `quick_model` actually produced it. Both the Signals tab and
the Agent Optimization tab have a **Filter by LLM** dropdown, populated from
whatever's actually in `signals.db` — pick one to see just that provider's
results, or leave it on "All LLMs".

To get a second LLM's data in there to compare, use the LLM provider / deep
model / quick model fields next to **Fetch New Signals** and **Run
Optimization Now** (or pass the same three flags on the command line —
`fetch_signals.py --llm-provider kimi --deep-model <model-id>
--quick-model <model-id>`, and the same on `run_optimization.py` so its
review is scoped to that provider's own runs rather than blended with the
default one). Leave all three blank to keep using
`tradingagents.default_config.DEFAULT_CONFIG` unchanged, same as before this
existed.

This needs that provider's API key set as an environment variable — see
`tradingagents/llm_clients/api_key_env.py` in the TradingAgents repo for
which one (e.g. Kimi/Moonshot is `MOONSHOT_API_KEY`). Add it as its own line
in this folder's `.env` file yourself; it can sit right alongside your
existing key(s) with no conflict, since each provider only ever reads its
own variable.

## 5. The AI Trader tab (optional)

A second top-level view, advisory-only like everything else here, backed by
the same `signals.db` file. It has two sub-tabs:

### Teams

TradingAgents' pipeline breaks into 7 stages: **Stage 1 (Analysts)** is the
only one you actually choose from — any subset of Market / Sentiment / News /
Fundamentals Analyst. Stages 2-7 (Bull/Bear Researcher, Research Manager,
Trader, Risk Debate, Portfolio Manager, and the Optimization Agent that
reviews all of it) are structurally fixed and the same for every team — see
`tradingagents/graph/setup.py` in the TradingAgents repo if you want the
details.

Build a team right from the dashboard (name + which analysts), then point
runs at it:

```bash
python fetch_signals.py --tickers NVDA,AAPL --team "Momentum Desk"
python run_optimization.py --team "Momentum Desk"
```

Each team gets its own real performance numbers (from its own `--team`-tagged
signals) and its own Optimization Agent review (scoped to just its resolved
decisions via `TeamOptimizer`'s `allowed_keys`, not the whole system). Runs
made without `--team` show up under an implicit **Default Team** so old
history stays visible. `run_optimization.py --team` still needs some resolved
decisions for that team first — run `fetch_signals.py --team` a few times and
let a later run resolve their outcomes, or every role reports "insufficient
data." Nothing here changes the pipeline itself: a "retire" recommendation
for an analyst is something *you* apply via that team's config; "replace" for
a structural role means editing that agent's prompt yourself in TradingAgents.

Each team's detail view also shows an **Order Activity** feed — its own
signals as an activity-style list (rating, one-line summary, entry/stop/
target, expandable to the full 4-report reasoning) rather than a plain table.

### Report

A portfolio-level overview (aggregated across every team) plus every
individual signal in the same Order Activity style as above.

### Assets in Focus

The Ticker Finder Agent's news-driven shortlist, now living inside the Teams
sub-tab (so it reads as "what the desk is watching"), with a **Refresh Live
Prices** button:

```bash
python run_screening.py
python run_screening.py --industries "AI infrastructure,GLP-1 drugs" --risk high
```

This is a research shortlist only — nothing here auto-analyzes a ticker.
Pick one and run `fetch_signals.py --tickers TICKER` yourself, same as any
other ticker.

## 6. Agent Optimization tab

A third top-level view: the full history of Optimization Agent reviews
(every `run_optimization.py` run ever logged, newest first — not just the
latest one shown in the Teams tab), meant to be read weekly alongside the
`run_optimization.sh` schedule below. Filter by team (or "Default Team" for
untagged runs) with the dropdown; click a row to expand its per-agent grades
and recommendations, same cards as the Teams tab.

## 7. Reconciliation tab

A fourth top-level view with two groupings, toggled at the top:

- **By run** — the full history of `run_reconcile.py` runs, newest first.
  Each run shows how many same-ticker cross-desk conflicts it found; click a
  row to expand each conflict's resolution — which side (bullish or bearish)
  it kept, whether that came from an LLM verdict or the deterministic
  win-rate fallback, the reasoning, and which signal id(s) were kept vs.
  cancelled.
- **By asset** — the same decisions regrouped per ticker, as a scorecard for
  *whether the agent was right*. Each decision shows the position it **kept**
  (still holding) side by side with the position(s) it **closed**, each with
  their entry and current status, plus two verdicts:
  - **Price since decision** — the ticker's price when the decision was made
    vs. the latest daily close. If it moved in the kept direction it reads
    `✓ right so far`; against it, `✗ wrong so far`; barely at all, `too
    early`. This updates every day as `check_outcomes.py` backfills new
    closes, so a fresh decision honestly starts at "too early" and earns a
    verdict over time.
  - **Settled outcome** — once the kept position actually hits its
    stop/target, its real win/loss (ground truth, blank until it resolves).

  This is where you'd catch the agent keeping a loser and closing a winner:
  the closed side shows its own `Win`/`Loss`/`Cancelled` status right next to
  the kept side's verdict.

See "Cross-desk conflict resolution" below for what this agent actually does
and why it exists.

## 8. Sentinel tab

The Position Sentinel — an advisory intraday monitor (ported from the
TradingAgentWorkflow project). Pre-market, the full multi-agent pipeline
re-evaluates every ticker; but once the market's open, an open position only
has its stop-loss watching it. The Sentinel fills that gap: while the US
market is open it scans every open and pending position and, when price
action turns material, raises a timestamped advisory alert —

- **near stop** — price has retraced most of the way from entry toward the
  stop (≥70% → `warning`, ≥90% → `critical`).
- **near target** — price is ≥80% of the way from entry to the target
  (`info`) — consider taking partial profit or trailing the stop.
- **going stale** — a pending entry still hasn't filled and is within a few
  days of expiring (`info`).

It's **advisory only** — it never moves a position; it tells you what it sees
and when, and you decide. Each alert shows the message, the live price and the
position's PNL, and a **Dismiss** button; dismissing it also frees its slot so
a later scan can raise it again if the condition recurs. The nav tab carries a
red badge with the active-alert count so you notice new ones from any tab.

Deterministic price-action only (no LLM, no news), so it's cheap to run every
hour — see `run_sentinel.py` and the schedule in "Automating it". Click **Scan
Now** on the tab to run one immediately (that works any time; the scheduled
runs only act during US market hours).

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

Four scheduled jobs, using macOS's built-in `launchd` (more reliable than
`cron` on modern macOS, which often blocks cron's background permissions):

- **`run_fetch.sh`** — the pre-market run: the full multi-agent analysis for
  your watchlist, `check_outcomes.py`, and `run_reconcile.py`, one after
  another, once a day (costs LLM tokens each time). All three run in the
  same pass so a fresh signal can add a position, get its price checked,
  *and* get any resulting cross-desk conflict resolved before the market
  opens — not spread across separate, disconnected schedules.
- **`run_check_outcomes.sh`** — just checks prices against existing levels,
  no LLM calls, cheap to run every few hours during the trading day.
- **`run_sentinel.sh`** — the Position Sentinel (see "Position Sentinel"
  below): an advisory intraday monitor. No LLM, so it's cheap to run hourly.
  Unlike the others it's *not* timezone-sensitive to set up — `run_sentinel.py`
  itself only acts during US market hours (computed in ET, DST-correct) and
  no-ops otherwise, so the `.plist` just fires every hour around the clock.
- **`run_optimization.sh`** — runs the Optimization Agent's team review
  once a week (costs LLM tokens each time; needs enough resolved history
  from `run_fetch.sh` to grade anything meaningfully).

**⚠️ Scheduling is in *your Mac's local timezone*, not US Eastern.**
`launchd`'s `Hour`/`Minute` are wall-clock time on your machine — if your
Mac isn't set to US Eastern, "8:00 AM" is very likely NOT pre-market for
NYSE/NASDAQ (4:00–9:30 AM ET). Convert first:

| Your local zone | 4:00 AM ET (pre-market opens) | 9:30 AM ET (market opens) |
|---|---|---|
| Eastern Time (ET) | 4:00 AM | 9:30 AM |
| Pacific Time (PT) | 1:00 AM | 6:30 AM |
| UTC | 8:00 AM (EDT) / 9:00 AM (EST) | 1:30 PM (EDT) / 2:30 PM (EST) |
| Hong Kong / Singapore / China (UTC+8) | 4:00 PM (EDT) / 5:00 PM (EST) | 9:30 PM (EDT) / 10:30 PM (EST) |
| Bangkok / Jakarta (UTC+7) | 3:00 PM (EDT) / 4:00 PM (EST) | 8:30 PM (EDT) / 9:30 PM (EST) |

EDT (UTC-4) runs mid-March to early November, EST (UTC-5) the rest of the
year — `launchd` can't shift with it automatically, so the shipped default
(**5:00 PM** in a UTC+8 zone) is picked to fall inside the pre-market window
under *either* offset, with a comfortable buffer before the open for a
multi-ticker, multi-hour run to actually finish. If you're not in UTC+8,
work out your own local 4:00–9:30 AM ET equivalent from the table (or your
OS's timezone converter) and set `Hour`/`Minute` in
`com.tradingagents.fetch.plist` accordingly — earlier in the window gives a
fresh run more time to complete before the open; later gives it more
overnight news to react to, at the risk of not finishing in time.

**1. Edit the paths and watchlist**

Open `run_fetch.sh`, `run_check_outcomes.sh`, `run_sentinel.sh`, and
`run_optimization.sh` and check `PROJECT_DIR` and `VENV_DIR` match your actual
folders (run `pwd` inside each folder to confirm — they're pre-filled assuming
`/Users/admin/Documents/...`, adjust if yours differ). Edit `WATCHLIST` in
`run_fetch.sh` to your tickers, and confirm `com.tradingagents.fetch.plist`'s
`Hour`/`Minute` matches actual pre-market in your timezone per the table
above. (No timezone edit needed for the Sentinel — it self-gates on ET.)

**2. Make them executable and install the schedules**

```bash
chmod +x run_fetch.sh run_check_outcomes.sh run_sentinel.sh run_optimization.sh
cp com.tradingagents.fetch.plist ~/Library/LaunchAgents/
cp com.tradingagents.checkoutcomes.plist ~/Library/LaunchAgents/
cp com.tradingagents.sentinel.plist ~/Library/LaunchAgents/
cp com.tradingagents.optimize.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.tradingagents.fetch.plist
launchctl load ~/Library/LaunchAgents/com.tradingagents.checkoutcomes.plist
launchctl load ~/Library/LaunchAgents/com.tradingagents.sentinel.plist
launchctl load ~/Library/LaunchAgents/com.tradingagents.optimize.plist
```

By default: `run_fetch.sh` runs weekdays at 5:00 PM (see the timezone note
above before trusting this — edit `Hour`/`Minute` in the `.plist` for your
own zone), `run_check_outcomes.sh` runs every 4 hours (`StartInterval` is in
seconds — `14400` = 4 hours), `run_sentinel.sh` fires every hour
(`StartInterval` `3600`) but only acts during US market hours, and
`run_optimization.sh` runs weekly on Mondays at 8:00 AM (`Weekday` is 1–7,
Monday–Sunday — edit `Hour`/`Minute`/`Weekday` in the `.plist` for a
different day/time; this one isn't pre-market-sensitive, it just needs
`run_fetch.sh` to have built up some resolved history first).

**3. Test immediately without waiting for the schedule**

```bash
launchctl start com.tradingagents.fetch
launchctl start com.tradingagents.checkoutcomes
launchctl start com.tradingagents.sentinel
launchctl start com.tradingagents.optimize
```

Check the log files it creates (`fetch.log`, `check_outcomes.log`,
`sentinel.log`, `optimize.log`, and the `.error.log` versions) in this folder
to confirm they ran. `fetch.log` now covers all three steps (fetch, check
outcomes, reconcile) since they run together — look further down the file for
the reconcile step's own output. `sentinel.log` will say "US market is
closed — skipping scan" outside trading hours, which is expected.

**4. To turn any of them off**

```bash
launchctl unload ~/Library/LaunchAgents/com.tradingagents.fetch.plist
launchctl unload ~/Library/LaunchAgents/com.tradingagents.checkoutcomes.plist
launchctl unload ~/Library/LaunchAgents/com.tradingagents.sentinel.plist
launchctl unload ~/Library/LaunchAgents/com.tradingagents.optimize.plist
```

If you'd already set up a separate `com.tradingagents.reconcile.plist` from
an earlier version of this README, unload and delete it — reconciliation
now runs as the last step of `run_fetch.sh` instead, so a standalone
schedule for it would just be redundant (and, at its old default of 9:00 AM
local, was likely never running in real pre-market hours anyway):

```bash
launchctl unload ~/Library/LaunchAgents/com.tradingagents.reconcile.plist
rm ~/Library/LaunchAgents/com.tradingagents.reconcile.plist
```

Note: your Mac needs to be on (not asleep) at the scheduled time — launchd
runs missed jobs shortly after wake, but won't wake the Mac itself.

## Cross-desk conflict resolution

Each desk (an `--llm-provider`/`--deep-model`/`--quick-model` combo,
optionally tagged with `--team`) runs its own full analysis per ticker,
independently of every other desk — that's the point, it's how you compare
LLMs. But it means two desks can end up holding open or pending positions on
opposite sides of the same ticker at once, which isn't a valid net exposure.
`run_reconcile.py` reviews every open and still-pending signal across every
desk, and for each ticker where that happens, **autonomously** decides which
side to keep — there is no confirmation step. It runs automatically as the
last step of every `run_fetch.sh` pre-market pass (see "Automating it"
above), right after that day's new signals land and outcomes are checked —
so a fresh signal is added, priced, and reconciled against the rest of the
book in one session. Run it by itself any time too, e.g. after a manual
`fetch_signals.py` run outside the schedule:

```bash
python run_reconcile.py
```

It tries an LLM call first (weighing each side's stated thesis and
risk/reward levels), and falls back to a deterministic rule — the side with
the better historical win rate, or more resolved trades, or the earlier
entry — if that call fails or the provider doesn't support structured
output, so it always reaches a decision. The losing side's signal(s) are
force-closed at the live price, settled according to whether real capital
was actually on the line:

- **Still pending** (never entered — no capital was ever deployed): retired
  with `outcome='cancelled'`, no price. Neutral, same as `expired`.
- **Already entered** (a real, live position): forcing it closed early means
  it never got the chance to hit its own stop/target, so it's settled like
  any other real exit instead of being discarded from the stats as if
  nothing had happened — `outcome='win'` if it's currently profitable
  relative to entry, `'loss'` if not, at the live price. This is what "kept"
  vs. "closed" really costs or earns you: a forced exit still counts, for
  better or worse.

Like `win`/`loss`/`expired`, all of these are permanent — never reopened or
re-evaluated on a later run. Results are logged to the **Reconciliation**
tab either way, including the reasoning behind each decision; a forced win
or loss also shows up in **Order History** and counts toward the **Win
Rate** card same as a normal settlement.

## Closing a position manually

Sometimes a signal's stop or target is just too far away to wait for — you'd
rather take the current gain/loss now than let it ride. Every row in
**Active Positions** has a button for exactly this, no LLM call involved:

- **Close Now** (already-entered positions) — force-settles it at a fresh
  live price, same rule as the Position Reconciler's forced exits above:
  `win` if currently profitable relative to entry, `loss` if not.
- **Cancel Order** (still-pending signals — never entered, no capital
  deployed) — retires it as `cancelled`, neutral, doesn't touch your win
  rate.

Click asks for confirmation first — like every other outcome, this is
**permanent**: a manually closed signal is never reopened or re-checked
against its stop/target later. Nothing here places a real order either; it
only settles the row in `signals.db`, same as `check_outcomes.py` and
`run_reconcile.py` already do automatically.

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
