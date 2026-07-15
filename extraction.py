"""
Shared parsing helpers for pulling entry/stop-loss/price-target levels out
of TradingAgents' agent output — whether it came back as clean structured
markdown or (far more commonly, with some providers) free-flowing prose.

Two-pass strategy per field, mirroring TradingAgents' own rating parser:
1. Look for the strict `**Label**: 123.45` markdown TradingAgents produces
   when structured output succeeds.
2. Fall back to scanning prose for a nearby mention (e.g. "$182 hard stop",
   "stop-loss at 170.50", "take profit near $210"). This is best-effort —
   it can miss unusual phrasing or, rarely, grab an unrelated number
   mentioned nearby. Treat it as "usually right", not "guaranteed right".
"""
import re

_NUM = r"([\d,]*\d(?:\.\d+)?)"


def extract_float_strict(label: str, text: str) -> float | None:
    match = re.search(rf"\*\*{re.escape(label)}\*\*:\s*{_NUM}", text or "")
    if match:
        try:
            return float(match.group(1).replace(",", ""))
        except ValueError:
            pass
    return None


FUZZY_PATTERNS = {
    "Entry Price": [
        rf"entry\s+(?:price|point)?\D{{0,15}}\$?\s*{_NUM}",
        rf"\$?\s*{_NUM}\D{{0,15}}entry\s+(?:price|point)",
    ],
    "Stop Loss": [
        rf"stop[\s\-]?loss\D{{0,15}}\$?\s*{_NUM}",
        rf"\$\s*{_NUM}\D{{0,15}}(?:hard\s+)?stop",
    ],
    "Price Target": [
        rf"price\s+target\D{{0,15}}\$?\s*{_NUM}",
        rf"target\s+(?:price|of)\D{{0,15}}\$?\s*{_NUM}",
        rf"take[\s\-]?profit\D{{0,15}}\$?\s*{_NUM}",
    ],
}


def extract_float_fuzzy(label: str, strict_text: str, fuzzy_text: str, anchor: float | None = None) -> float | None:
    """Extract a price level, with a plausibility check against ``anchor``.

    ``anchor`` should be another already-extracted level for the same signal
    (e.g. stop_loss when extracting entry_price) or a live/reference price.
    Fuzzy prose matching can misfire on numbers that aren't prices at all —
    a risk/reward ratio like "target of 1:3" reads as target=1, a position
    sizing note like "a 1% allocation" can read as a price. A real price
    level for the same signal should be within a sane multiple of the
    anchor; if it isn't, the match is almost certainly noise, not a price,
    so it's discarded (returns None) rather than saved as a wrong number.
    """
    strict = extract_float_strict(label, strict_text)
    if strict is not None:
        return strict  # structured output succeeded — trust it, no plausibility check needed
    for pattern in FUZZY_PATTERNS.get(label, []):
        match = re.search(pattern, fuzzy_text or "", re.IGNORECASE)
        if match:
            try:
                value = float(match.group(1).replace(",", ""))
            except ValueError:
                continue
            if not _is_plausible_price(value, anchor):
                continue  # keep checking other patterns rather than accepting noise
            return value
    return None


def _is_plausible_price(value: float, anchor: float | None) -> bool:
    """Reject values that are almost certainly not a real price level.

    Two checks: an absolute floor (real equity prices for the tickers this
    tool targets are essentially never under $2 — this deliberately won't
    suit penny stocks, a known tradeoff), and, when another level for the
    same signal is available, a sanity band against it (a stop-loss and
    entry/target for one trade idea are never off by an order of magnitude).
    """
    if value < 2:
        return False
    if anchor is not None and anchor > 0:
        ratio = value / anchor
        if not (0.15 <= ratio <= 6.0):
            return False
    return True


def extract_text(label: str, text: str) -> str | None:
    match = re.search(rf"\*\*{re.escape(label)}\*\*:\s*(.+)", text or "")
    return match.group(1).strip() if match else None


def extract_trader_action(trader_plan: str) -> str | None:
    """Read the Trader's own action (Buy / Hold / Sell) from its rendered proposal.

    This is distinct from the Portfolio Manager's five-tier rating. The two can
    disagree: on 2026-07-10 the Trader returned Hold for MU ("a Hold is the
    correct action for now") while the PM rated it Overweight. Only the Trader
    proposes a position, so only the Trader's action determines whether
    entry/stop/target should exist at all.
    """
    match = re.search(r"\*\*Action\*\*:\s*(\w+)", trader_plan or "")
    return match.group(1) if match else None


def proposes_position(trader_plan: str) -> bool:
    """True when the Trader actually proposed opening a position.

    A Hold proposes nothing. Running fuzzy prose extraction against it scrapes
    whatever numbers happen to appear nearby — support bands, trend-channel
    lengths, the PM's own stop — and fabricates a trade no agent recommended.
    Observed on MU: Trader said Hold, extraction produced entry=889 stop=460
    target=1200, and validate_levels passed it because the geometry was legal
    for a long. A position appeared that nobody proposed.

    When the action can't be determined (older signals, free-text fallback),
    assume a position was proposed — that preserves the previous behaviour
    rather than silently dropping levels from signals that legitimately have
    them.
    """
    action = extract_trader_action(trader_plan)
    if action is None:
        return True
    return action.lower() != "hold"


BULLISH_RATINGS = {"Buy", "Overweight"}
BEARISH_RATINGS = {"Sell", "Underweight"}

# A stop further than this fraction of entry is almost certainly a number
# scraped from prose rather than a chosen risk level. Deliberately generous:
# high-ATR names (MU's ATR runs ~$90 on a ~$980 stock) need room.
MAX_STOP_DISTANCE = 0.30


def validate_levels(
    rating: str,
    entry: float | None,
    stop: float | None,
    target: float | None,
) -> tuple[float | None, float | None, float | None, list[str]]:
    """Discard levels that contradict the signal's direction.

    TradingAgents' ``TraderProposal`` schema declares ``entry_price`` and
    ``stop_loss`` as plain floats with no constraint tying them to the
    rating's direction. Models — trained overwhelmingly on long-side trade
    setups — routinely fill them in the long-side shape even when the rating
    is bearish. Observed 2026-07-09 across five DeepSeek Underweight signals:
    PLTR (entry 129, stop 107, target 157) and IREN (entry 41.72, stop 32,
    target 58) both placed the stop *below* entry and the target *above* —
    a bullish structure wearing a bearish label.

    This matters because ``check_outcomes.py`` derives direction from
    ``rating``. Given an inverted bearish signal it watches for price rising
    through a stop that sits below the market, which never triggers, while
    waiting for price to fall to a target that sits above it. The signal can
    never settle correctly, and a win rate computed over such rows is
    meaningless.

    Correct geometry:
        bullish:  stop < entry < target
        bearish:  target < entry < stop

    Rather than silently "fixing" the numbers by swapping them — which would
    invent a trade the model never proposed — an offending level is dropped
    (set to None). A missing level is honest; a wrong one corrupts the
    outcome. The reasons list is returned so callers can log what was
    discarded rather than failing silently.

    Levels are only checked against ``entry``. With no entry there is no
    reference point, so stop and target pass through untouched.
    """
    reasons: list[str] = []

    if rating in BULLISH_RATINGS:
        bullish = True
    elif rating in BEARISH_RATINGS:
        bullish = False
    else:
        return entry, stop, target, reasons  # Hold, or unknown rating: nothing to check

    if entry is None:
        # No entry to anchor against, but stop and target still constrain each
        # other: a bearish trade profits as price falls, so its target sits
        # below its stop; a bullish trade is the reverse. Observed 2026-07-10:
        # DeepSeek returned CRWV Underweight with stop=76.77, target=167.0 —
        # target above stop, i.e. long-side geometry with no entry to expose
        # it. Without this check that signal passes through unvalidated.
        if stop is not None and target is not None:
            if bullish and target <= stop:
                reasons.append(
                    f"discarded price_target={target} (must be > stop_loss={stop} for {rating})"
                )
                target = None
            elif not bullish and target >= stop:
                reasons.append(
                    f"discarded price_target={target} (must be < stop_loss={stop} for {rating})"
                )
                target = None
        return entry, stop, target, reasons

    if stop is not None:
        # bullish stop protects the downside; bearish stop protects the upside
        if bullish and stop >= entry:
            reasons.append(f"discarded stop_loss={stop} (must be < entry={entry} for {rating})")
            stop = None
        elif not bullish and stop <= entry:
            reasons.append(f"discarded stop_loss={stop} (must be > entry={entry} for {rating})")
            stop = None

    # Correct geometry is not the same as a sensible level. A stop 48% below
    # entry passes every directional check while tolerating a drawdown no
    # trader would accept — it is a number, not a risk decision. Observed on
    # MU: entry 889, stop 460, while the reasoning proposed a stop at 850.
    # 30% is generous (it accommodates high-ATR names like MU and IREN) and
    # still catches values that are plainly scraped rather than chosen.
    if stop is not None and entry > 0:
        distance = abs(stop - entry) / entry
        if distance > MAX_STOP_DISTANCE:
            reasons.append(
                f"discarded stop_loss={stop} ({distance:.0%} from entry={entry}, "
                f"beyond the {MAX_STOP_DISTANCE:.0%} plausibility limit)"
            )
            stop = None

    if target is not None:
        # bullish target is above entry; bearish target is below
        if bullish and target <= entry:
            reasons.append(f"discarded price_target={target} (must be > entry={entry} for {rating})")
            target = None
        elif not bullish and target >= entry:
            reasons.append(f"discarded price_target={target} (must be < entry={entry} for {rating})")
            target = None

    # A stop with no target (or a target with no stop) can pass every check
    # above and still not be a real strategy — it has correct geometry and a
    # plausible distance, it's just missing half the plan. Observed 2026-07-14:
    # SNDK Sell, entry=1400, stop=1559 (valid: bearish stop above entry, 11%
    # away), target=None — nothing here is "wrong", so no earlier check fires,
    # and the row reached the dashboard as Awaiting Entry with unbounded
    # downside and no defined exit.
    #
    # This is deliberately NOT a place to invent the missing half (e.g. a
    # default 2% stop, or a target implied by risk/reward). Any level that
    # wasn't in entry/stop/target as extracted from the agents' own output is
    # not something an agent proposed — filling it in would make the dashboard
    # show a "recommendation" no agent reasoned about. Per validate_levels'
    # existing philosophy: a missing level is honest; a fabricated one
    # corrupts the record. So an incomplete pair is treated the same as a
    # contradictory one — dropped, not completed.
    #
    # Both are nulled together (not just the missing one) so a row always has
    # all three levels or none of them — matching the invariant fetch_signals.py
    # already relies on for the "Trader declined to open a position" case.
    if (stop is None) != (target is None):
        if stop is None:
            reasons.append(
                f"discarded price_target={target} (no stop_loss to pair it with — "
                "incomplete strategy, not a tradeable signal)"
            )
        else:
            reasons.append(
                f"discarded stop_loss={stop} (no price_target to pair it with — "
                "incomplete strategy, not a tradeable signal)"
            )
        stop = None
        target = None

    return entry, stop, target, reasons
