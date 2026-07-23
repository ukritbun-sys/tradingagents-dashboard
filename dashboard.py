#!/usr/bin/env python3
"""
Local dashboard for TradingAgents signals.

Reads signals.db (written by fetch_signals.py) and serves a single-page
dashboard at http://127.0.0.1:5050. This process itself never talks to a
broker, and neither does anything upstream of it — but unlike the rest of
this file, the /api/jobs/* routes below DO launch real LLM-calling scripts
(fetch_signals.py, check_outcomes.py, run_optimization.py) as subprocesses,
on demand, from a button in the UI. Every run is still advisory-only
research output; nothing here places an order.

Usage:
    python dashboard.py
    python dashboard.py --db signals.db --port 5050
    python dashboard.py --host 0.0.0.0   # expose to your LAN, not just this machine
"""
import argparse
import os
import re
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path

from flask import Flask, jsonify, request, render_template

from db import (
    close_signal,
    dismiss_sentinel_alert,
    fetch_all,
    fetch_all_daily_prices,
    fetch_latest_reconciliation_run,
    fetch_latest_screened_tickers,
    fetch_latest_team_review,
    fetch_reconciliation_history,
    fetch_sentinel_alerts,
    fetch_signal_by_id,
    fetch_team_def,
    fetch_team_defs,
    fetch_team_review_history,
    init_db,
    save_team_def,
)

app = Flask(__name__)
# The only template is a single-page dashboard edited fairly often during
# development; auto-reload avoids a full process restart to see a change.
app.config["TEMPLATES_AUTO_RELOAD"] = True
DB_PATH = "signals.db"
BASE_DIR = Path(__file__).resolve().parent
LOG_DIR = BASE_DIR / "run_logs"

RATING_SCORE = {
    "Buy": 2, "Overweight": 1, "Hold": 0, "Underweight": -1, "Sell": -2,
}

# Same direction split used by check_outcomes.py and tradingagents.reconciliation
# — duplicated locally rather than imported so this always-running process
# doesn't need `tradingagents` importable, just the same small constant.
BULLISH_RATINGS = {"Buy", "Overweight"}

# The 4 pluggable analysts (stage 1 of the pipeline). Stages 2-7 — researchers,
# research manager, trader, risk debate, portfolio manager, Optimization
# Agent — are structurally fixed, the same for every team, and not stored
# here (see tradingagents/graph/setup.py).
VALID_ANALYSTS = {"market", "social", "news", "fundamentals"}

TICKER_RE = re.compile(r"^[A-Za-z0-9.\-]{1,10}$")
LLM_PROVIDER_RE = re.compile(r"^[a-z0-9_\-]{1,30}$")
LLM_MODEL_RE = re.compile(r"^[A-Za-z0-9._\-:/]{1,80}$")

# In-memory state for the on-demand job runner (see /api/jobs/*). One job at
# a time, on purpose — concurrent runs would double up LLM/API calls and can
# race on TradingAgents' own memory log. This resets on every dashboard.py
# restart, which is fine: it's just "is something running right now", not a
# durable record (the scripts' own log files under run_logs/ persist that).
JOB_LOCK = threading.Lock()
JOB_STATE = {
    "running": False, "job": None, "started_at": None,
    "finished_at": None, "returncode": None, "log_path": None,
}


def _run_job(name: str, args: list[str]) -> None:
    LOG_DIR.mkdir(exist_ok=True)
    log_path = LOG_DIR / f"{name}-{datetime.now():%Y%m%d-%H%M%S}.log"
    with JOB_LOCK:
        JOB_STATE.update(
            running=True, job=name, started_at=datetime.now().isoformat(timespec="seconds"),
            finished_at=None, returncode=None, log_path=str(log_path),
        )

    def target():
        with open(log_path, "w") as f:
            proc = subprocess.run(
                [sys.executable, *args], cwd=BASE_DIR, stdout=f, stderr=subprocess.STDOUT,
            )
        with JOB_LOCK:
            JOB_STATE.update(
                running=False, returncode=proc.returncode,
                finished_at=datetime.now().isoformat(timespec="seconds"),
            )

    threading.Thread(target=target, daemon=True).start()


@app.route("/")
def index():
    return render_template("dashboard.html")


@app.route("/api/signals")
def api_signals():
    rows = fetch_all(DB_PATH)
    for r in rows:
        r["score"] = RATING_SCORE.get(r["rating"], 0)
    return jsonify(rows)


@app.route("/api/team")
def api_team():
    """Latest Optimization Agent review, logged by run_optimization.py.

    ?team=NAME scopes this to one dashboard team's own review (see
    run_optimization.py --team); omit for the system-wide review across
    every resolved decision. Returns null (not an error) until
    run_optimization.py has been run for that scope — this route never
    triggers an LLM call itself.
    """
    return jsonify(fetch_latest_team_review(DB_PATH, team_name=request.args.get("team") or None))


@app.route("/api/team_history")
def api_team_history():
    """Every past Optimization Agent review, newest first — the weekly log
    behind the Agent Optimization tab. ?team=NAME scopes to one team (or the
    "__default__" sentinel for untagged runs); omit for every team's runs.
    """
    return jsonify(fetch_team_review_history(DB_PATH, team_name=request.args.get("team") or None))


@app.route("/api/teams", methods=["GET", "POST"])
def api_teams():
    """Team definitions: a name plus which of the 4 pluggable analysts it
    runs. GET lists every team. POST creates or updates one from a JSON body
    {"name": str, "analysts": [str, ...]}.

    This is the only route that writes anything — it stores team metadata
    only (which analysts a team runs), the same kind of config choice
    fetch_signals.py's --team flag already makes from the command line.
    Nothing here calls an LLM or places any order.
    """
    if request.method == "GET":
        return jsonify(fetch_team_defs(DB_PATH))

    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    analysts = data.get("analysts")

    if not name:
        return jsonify({"error": "Team name is required."}), 400
    if len(name) > 60:
        return jsonify({"error": "Team name is too long (max 60 characters)."}), 400
    if not isinstance(analysts, list) or not analysts:
        return jsonify({"error": "Select at least one analyst."}), 400
    if not set(analysts).issubset(VALID_ANALYSTS):
        return jsonify({"error": f"Unknown analyst(s); choose from {sorted(VALID_ANALYSTS)}."}), 400

    save_team_def(DB_PATH, name, analysts)
    return jsonify(fetch_team_def(DB_PATH, name)), 201


@app.route("/api/assets")
def api_assets():
    """Latest Ticker Finder shortlist, logged by run_screening.py.

    Returns [] (not an error) until run_screening.py has been run at least
    once — this route never triggers an LLM call itself.
    """
    return jsonify(fetch_latest_screened_tickers(DB_PATH))


@app.route("/api/price_history")
def api_price_history():
    """Every backfilled daily close, as {ticker: {date: close}} — see
    check_outcomes.py's _backfill_price_history. Read-only, no yfinance call
    here; the dashboard uses this to reconstruct each day's unrealized PNL
    for the Performance chart client-side (same computePnl() it already uses
    for today's live price).
    """
    return jsonify(fetch_all_daily_prices(DB_PATH))


@app.route("/api/reconcile")
def api_reconcile():
    """Latest Position Reconciler run, logged by run_reconcile.py — which
    same-ticker cross-desk conflicts it found and how it resolved each one.
    Returns null (not an error) until run_reconcile.py has been run; this
    route never triggers an LLM call or cancels anything itself.
    """
    return jsonify(fetch_latest_reconciliation_run(DB_PATH))


@app.route("/api/reconcile_history")
def api_reconcile_history():
    """Every past Position Reconciler run, newest first."""
    return jsonify(fetch_reconciliation_history(DB_PATH))


@app.route("/api/sentinel")
def api_sentinel():
    """Position Sentinel alerts (see run_sentinel.py / sentinel.py) — active
    (un-dismissed) recommendations plus a short recently-dismissed tail.
    Returns {active: [...], recent_dismissed: [...]}; read-only, no scan is
    triggered here (that's the job runner / launchd).
    """
    return jsonify(fetch_sentinel_alerts(DB_PATH))


@app.route("/api/sentinel/<int:alert_id>/dismiss", methods=["POST"])
def api_sentinel_dismiss(alert_id):
    """Dismiss one Sentinel alert once the user has seen or acted on it. This
    also frees its (signal, kind) slot so a later scan can raise it again if
    the condition recurs.
    """
    alert = dismiss_sentinel_alert(DB_PATH, alert_id)
    if alert is None:
        return jsonify({"error": "Alert not found."}), 404
    return jsonify(alert)


@app.route("/api/jobs/status")
def api_jobs_status():
    """Current/last on-demand job state, plus a tail of its log file so the
    UI can show progress without the caller needing filesystem access.
    """
    with JOB_LOCK:
        state = dict(JOB_STATE)
    log_tail = ""
    if state["log_path"]:
        try:
            with open(state["log_path"]) as f:
                log_tail = "".join(f.readlines()[-40:])
        except OSError:
            pass
    state["log_tail"] = log_tail
    return jsonify(state)


def _llm_args(data: dict) -> tuple[list[str], str | None]:
    """Pull optional llm_provider/deep_model/quick_model overrides out of a
    job-run request body, as extra CLI args for fetch_signals.py /
    run_optimization.py (both accept the same three flags). Returns
    (args, error) — args is [] and error is None when none were given.
    """
    provider = (data.get("llm_provider") or "").strip()
    deep_model = (data.get("deep_model") or "").strip()
    quick_model = (data.get("quick_model") or "").strip()

    if provider and not LLM_PROVIDER_RE.match(provider):
        return [], f"Not a valid LLM provider name: {provider}"
    for label, value in (("deep model", deep_model), ("quick model", quick_model)):
        if value and not LLM_MODEL_RE.match(value):
            return [], f"Not a valid {label} ID: {value}"

    args = []
    if provider:
        args += ["--llm-provider", provider]
    if deep_model:
        args += ["--deep-model", deep_model]
    if quick_model:
        args += ["--quick-model", quick_model]
    return args, None


@app.route("/api/jobs/run", methods=["POST"])
def api_jobs_run():
    """Start fetch_signals.py / check_outcomes.py / run_optimization.py as a
    background subprocess — the same scripts you'd run from the terminal,
    just triggered from the dashboard. One at a time: returns 409 if a job
    is already running rather than queuing or stacking runs.
    """
    with JOB_LOCK:
        if JOB_STATE["running"]:
            return jsonify({"error": f"A job ({JOB_STATE['job']}) is already running."}), 409

    data = request.get_json(silent=True) or {}
    job = data.get("job")
    team = (data.get("team") or "").strip() or None
    if team is not None and fetch_team_def(DB_PATH, team) is None:
        return jsonify({"error": f"No team named '{team}'."}), 400

    llm_args, llm_error = _llm_args(data)
    if llm_error:
        return jsonify({"error": llm_error}), 400

    if job == "fetch":
        tickers = [t.strip().upper() for t in (data.get("tickers") or "").split(",") if t.strip()]
        if not tickers:
            return jsonify({"error": "Enter at least one ticker, e.g. NVDA,AAPL."}), 400
        bad = [t for t in tickers if not TICKER_RE.match(t)]
        if bad:
            return jsonify({"error": f"Not valid ticker symbols: {', '.join(bad)}"}), 400
        args = ["fetch_signals.py", "--tickers", ",".join(tickers), "--db", DB_PATH]
        if team:
            args += ["--team", team]
        args += llm_args
        _run_job("fetch", args)
    elif job == "check_outcomes":
        _run_job("check_outcomes", ["check_outcomes.py", "--db", DB_PATH])
    elif job == "reconcile":
        args = ["run_reconcile.py", "--db", DB_PATH]
        args += llm_args
        _run_job("reconcile", args)
    elif job == "sentinel":
        # --force so a manual "Scan Now" works any time, not only during
        # market hours (the launchd schedule runs it without --force).
        _run_job("sentinel", ["run_sentinel.py", "--db", DB_PATH, "--force"])
    elif job == "optimize":
        args = ["run_optimization.py", "--db", DB_PATH]
        if team:
            args += ["--team", team]
        args += llm_args
        _run_job("optimize", args)
    else:
        return jsonify({"error": f"Unknown job '{job}'."}), 400

    return jsonify({"status": "started", "job": job}), 202


@app.route("/api/live_prices")
def api_live_prices():
    """Fetch current prices for the given tickers (comma-separated ?tickers=).

    Called on-demand from a button in the UI rather than on every auto-poll,
    so it doesn't hammer Yahoo Finance in the background.
    """
    import yfinance as yf

    tickers = [t.strip().upper() for t in request.args.get("tickers", "").split(",") if t.strip()]
    prices = {}
    for t in tickers:
        try:
            prices[t] = float(yf.Ticker(t).fast_info["lastPrice"])
        except Exception:
            prices[t] = None
    return jsonify(prices)


@app.route("/api/signals/<int:signal_id>/close", methods=["POST"])
def api_close_signal(signal_id):
    """Manually close one open or pending signal on demand — the user's own
    override for when they don't want to wait for its stop/target (or a
    scheduled check_outcomes.py/run_reconcile.py run) to settle it.

    Same rule the Position Reconciler uses to force-close the losing side of
    a conflict (see run_reconcile.py): a signal that's still pending (never
    entered, no capital deployed) is retired as outcome='cancelled', no
    price. A signal that's already entered (a real position) is settled
    like any other real exit at a fresh live price — 'win' if currently
    profitable relative to entry, 'loss' if not — rather than vanishing from
    the win rate. Permanent, same one-way convention as every other outcome.
    """
    row = fetch_signal_by_id(DB_PATH, signal_id)
    if row is None:
        return jsonify({"error": "Signal not found."}), 404
    if row["outcome"] is not None:
        return jsonify({"error": "This signal is already settled."}), 400

    if not row["entered_at"]:
        close_signal(DB_PATH, signal_id, outcome="cancelled", settled_price=None)
        return jsonify({"status": "cancelled", "settled_price": None})

    import yfinance as yf

    try:
        price = float(yf.Ticker(row["ticker"]).fast_info["lastPrice"])
    except Exception:
        return jsonify({"error": "Could not fetch a live price right now. Try again shortly."}), 502

    bullish = row["rating"] in BULLISH_RATINGS
    won = price > row["entry_price"] if bullish else price < row["entry_price"]
    outcome = "win" if won else "loss"
    close_signal(DB_PATH, signal_id, outcome=outcome, settled_price=price)
    return jsonify({"status": outcome, "settled_price": price})


def main():
    global DB_PATH
    p = argparse.ArgumentParser(description="Serve the local TradingAgents signal dashboard.")
    p.add_argument("--db", default="signals.db")
    # Default to the PORT env var when set (e.g. a preview/hosting harness that
    # assigns a free port), falling back to 5050 for a plain local run.
    p.add_argument("--port", type=int, default=int(os.environ.get("PORT", 5050)))
    p.add_argument(
        "--host", default="127.0.0.1",
        help="Bind address. Default 127.0.0.1 (this machine only). Use --host 0.0.0.0 "
        "to let other devices on your LAN reach it at your machine's local IP — "
        "anyone who can is also able to trigger a run via the dashboard's job buttons, "
        "so only do this on a network you trust.",
    )
    args = p.parse_args()

    DB_PATH = args.db
    init_db(DB_PATH)  # safe to call even if it already exists

    print(f"Serving signals from {DB_PATH}")
    if args.host == "0.0.0.0":
        print("Bound to 0.0.0.0 — reachable from other devices on your LAN at your machine's IP.")
    print(f"Open http://127.0.0.1:{args.port} in your browser")
    # threaded=True so a background job (which can run for minutes) doesn't
    # block page loads/polling for other users on the same dashboard.
    app.run(host=args.host, port=args.port, debug=False, threaded=True)


if __name__ == "__main__":
    main()
