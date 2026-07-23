"""Position Sentinel — an advisory market-hours monitor.

Ported from the TradingAgentWorkflow project's app/sentinel.py, adapted to this
dashboard's Flask + sqlite3 stack (plain signal-row dicts and db.py helpers
instead of SQLAlchemy models).

Pre-market/post-close the full multi-agent pipeline re-evaluates every ticker.
But once the market is open, an open position only has its stop-loss watching
it. The Sentinel fills that gap: on a market-hours scan it looks at each open
or pending position and, when price action turns material, records a
timestamped recommendation — approaching its stop, approaching its target, or a
pending entry going stale. It is advisory only: it never moves a position, it
tells you what it sees and when, and you decide.

Deterministic price-action only (no LLM, no News API), so it's cheap to run
hourly. Alerts are deduped by (signal, kind) while un-dismissed, so a repeated
scan doesn't spam the same one.
"""

from __future__ import annotations

import logging
from datetime import date, datetime
from zoneinfo import ZoneInfo

from db import fetch_open_and_pending_signals, has_active_sentinel_alert, save_sentinel_alert

logger = logging.getLogger(__name__)

# Same 5-tier direction split used across this project (check_outcomes.py,
# reconciliation, dashboard.py).
BULLISH_RATINGS = {"Buy", "Overweight"}

# Kept in sync with check_outcomes.py's own ENTRY_EXPIRY_DAYS — how long a
# pending entry is tracked before it's treated as stale/expired.
ENTRY_EXPIRY_DAYS = 7

# How far along the entry→stop path before we warn / raise it as critical.
_STOP_WARN = 0.70
_STOP_CRITICAL = 0.90
# How far along the entry→target path before we flag taking profit.
_TARGET_INFO = 0.80
# Flag a pending entry when it's within this many days of expiring unfilled.
_EXPIRY_SOON_DAYS = 5

_ET = ZoneInfo("America/New_York")


def is_market_open(now: datetime | None = None) -> bool:
    """Whether the US equity market is currently in its regular session
    (Mon–Fri, 09:30–16:00 America/New_York). Computed in ET via zoneinfo, so
    it's correct across DST regardless of the machine's own timezone. Does not
    account for market holidays — a scan on a holiday just finds no new
    material moves and records nothing.
    """
    now = now.astimezone(_ET) if now else datetime.now(_ET)
    if now.weekday() >= 5:  # Sat/Sun
        return False
    minutes = now.hour * 60 + now.minute
    return 9 * 60 + 30 <= minutes <= 16 * 60


def _pct(x: float) -> str:
    return f"{x * 100:.0f}%"


def evaluate_position(signal: dict, current_price: float | None) -> dict:
    """Reduce a signal row + a current price to the fields the checks need.

    status is one of: 'open' (entered, live), 'awaiting_entry' (has an entry
    level but hasn't filled), or 'inactive' (settled, or no entry level — the
    Sentinel ignores these).
    """
    entry = signal.get("entry_price")
    stop = signal.get("stop_loss")
    target = signal.get("price_target")
    long = signal.get("rating") in BULLISH_RATINGS
    direction = "Buy" if long else "Sell"

    if signal.get("outcome") is not None:
        status = "inactive"
    elif signal.get("entered_at"):
        status = "open"
    elif entry is not None:
        status = "awaiting_entry"
    else:
        status = "inactive"

    pnl_pct = None
    if status == "open" and entry and current_price is not None:
        pnl_pct = ((current_price - entry) if long else (entry - current_price)) / entry

    return {
        "entry": entry, "stop": stop, "target": target,
        "current_price": current_price, "direction": direction,
        "status": status, "pnl_pct": pnl_pct,
    }


def checks(signal: dict, pos: dict) -> list[tuple[str, str, str, str]]:
    """Return (kind, severity, message_en, message_zh) tuples for whatever the
    position currently warrants. Pure function of the evaluated position.
    """
    out: list[tuple[str, str, str, str]] = []
    ticker = signal["ticker"]
    entry, stop, target = pos.get("entry"), pos.get("stop"), pos.get("target")
    current = pos.get("current_price")
    long = pos.get("direction") == "Buy"
    status = pos.get("status")

    if status == "open" and current is not None and entry and stop and target:
        stop_span = (entry - stop) if long else (stop - entry)
        stop_prog = ((entry - current) if long else (current - entry)) / stop_span if stop_span else 0.0
        tgt_span = (target - entry) if long else (entry - target)
        tgt_prog = ((current - entry) if long else (entry - current)) / tgt_span if tgt_span else 0.0

        if stop_prog >= _STOP_CRITICAL:
            out.append((
                "near_stop", "critical",
                f"{ticker} is right at its stop (${stop:g}); price ${current:g} has retraced "
                f"{_pct(stop_prog)} of the way from entry ${entry:g}. The setup has largely "
                "failed — exit or accept the stop unless the thesis still holds strongly.",
                f"{ticker} 已逼近止损价（${stop:g}）；现价 ${current:g} 已从入场价 ${entry:g} 回撤 "
                f"{_pct(stop_prog)}。该形态基本失效 —— 除非逻辑依然强劲，否则应离场或接受止损。",
            ))
        elif stop_prog >= _STOP_WARN:
            out.append((
                "near_stop", "warning",
                f"{ticker} is approaching its stop (${stop:g}); price ${current:g} is "
                f"{_pct(stop_prog)} of the way there from entry ${entry:g}. The position is "
                "under pressure — consider tightening the stop or trimming if the thesis has weakened.",
                f"{ticker} 正接近止损价（${stop:g}）；现价 ${current:g} 已从入场价 ${entry:g} 走完 "
                f"{_pct(stop_prog)} 的距离。持仓承压 —— 若逻辑转弱，可考虑收紧止损或减仓。",
            ))
        elif tgt_prog >= _TARGET_INFO:
            out.append((
                "near_target", "info",
                f"{ticker} is near its target (${target:g}); price ${current:g} is "
                f"{_pct(tgt_prog)} of the way from entry ${entry:g}. Consider taking partial "
                "profit or trailing the stop to lock in the gain.",
                f"{ticker} 已接近目标价（${target:g}）；现价 ${current:g} 已从入场价 ${entry:g} 走完 "
                f"{_pct(tgt_prog)}。可考虑部分止盈或上移止损以锁定收益。",
            ))

    if status == "awaiting_entry" and entry is not None:
        try:
            trade_dt = datetime.strptime(signal["trade_date"], "%Y-%m-%d").date()
            days = (date.today() - trade_dt).days
        except (ValueError, TypeError, KeyError):
            days = 0
        remaining = ENTRY_EXPIRY_DAYS - days
        if 0 <= remaining <= _EXPIRY_SOON_DAYS:
            out.append((
                "near_expiry", "info",
                f"{ticker} still hasn't reached its entry (${entry:g}) after {days} days and "
                f"expires in {remaining}. The setup is going stale — consider re-analyzing it or "
                "removing the order.",
                f"{ticker} 挂单 {days} 天仍未触及入场价（${entry:g}），还有 {remaining} 天到期。"
                "形态正在过时 —— 可考虑重新分析或撤单。",
            ))
    return out


def scan(db_path: str, price_fn) -> dict:
    """Evaluate every open/pending signal against a current price and record
    fresh advisory alerts. Idempotent within a session — an un-dismissed alert
    of the same (signal, kind) is not duplicated. ``price_fn(ticker)`` returns
    a current price (or None); injected so it can be a live yfinance fetch in
    production or a stub in tests. Returns a summary.
    """
    rows = fetch_open_and_pending_signals(db_path)
    price_cache: dict[str, float | None] = {}
    checked = 0
    created = 0
    for s in rows:
        ticker = s["ticker"]
        if ticker not in price_cache:
            price_cache[ticker] = price_fn(ticker)
        pos = evaluate_position(s, price_cache[ticker])
        if pos["status"] not in ("open", "awaiting_entry"):
            continue
        checked += 1
        for kind, severity, message, message_zh in checks(s, pos):
            if has_active_sentinel_alert(db_path, s["id"], kind):
                continue
            save_sentinel_alert(
                db_path, ticker=ticker, signal_id=s["id"], kind=kind, severity=severity,
                message=message, message_zh=message_zh, team_name=s.get("team_name"),
                llm_provider=s.get("llm_provider"), current_price=pos["current_price"],
                pnl_pct=pos["pnl_pct"],
            )
            created += 1

    logger.info("sentinel scan: %d live positions checked, %d new alert(s)", checked, created)
    return {"checked": checked, "created": created, "scanned_at": datetime.utcnow().isoformat()}
