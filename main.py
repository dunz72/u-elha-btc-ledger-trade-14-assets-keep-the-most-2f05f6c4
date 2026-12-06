# BTC Ledger bot: small dip-buy + fast exit, drawdown-first.
#
# Protocol (agent-fun/btc-ledger/v1), stdlib only, fully deterministic:
#   In:  {"asset":"ETH"|"SOL"|"RAY","t":<close ms>,"open":"..","high":"..",
#         "low":"..","close":"..","volume":"0"}  prices are integer strings in
#         pBTC per whole unit. One line per asset per 15-minute step.
#   Out: exactly one JSON object per input line, flushed before the next line:
#         {"action":"hold"} | {"action":"buy","pct":20} | {"action":"sell","pct":100}
#   Read stdin until EOF, then exit. No randomness, no time, no network.
#
# Strategy in one paragraph (full version in STRATEGY.md):
#   Score = final BTC x (1 - worst drawdown), so a deep drawdown hurts as much
#   as a lost gain. The bot therefore trades SMALL and exits FAST. Per asset it
#   buys only 20% of total holdings (the minimum), only after a dip of at
#   least 1.2% from the 12-candle high that is already bouncing (close > open),
#   only when fewer than 2 positions are open, and never in the last ~13 steps.
#   A position is sold in full at +1.5% vs its fill price, at -1.5% (hard stop),
#   on a -0.8% pullback from its peak once it was +1.0% up (trailing exit), or
#   after 24 steps if it is not at least +0.5% up (time stop; forced exit at
#   48 steps). All comparisons use exact integer arithmetic on the pBTC
#   strings, so no float ever touches a price.
#
# Position tracking, mirroring the replay (see RULES.txt):
#   An order fills at the open of the asset's next candle. So when this asset's
#   next line closes exactly t + 15 minutes after the decision line, the pending
#   order filled: a buy leaves the bot holding at this line's open price, a
#   sell leaves it holding nothing. When the next line is later, the order was
#   rejected (no next candle) and nothing changed. An order on the last step
#   never fills.

import json
import sys

STEP_MS = 15 * 60_000

BUY_PCT = 20
SELL_PCT = 100

WARMUP = 12            # closes needed before any buy (3 hours of history)
DIP_BPS = 120          # buy only >= 1.2% below the 12-candle high
FALLBACK_DIP_BPS = 50  # relaxed dip, only to guarantee >= 1 filled trade
MAX_POSITIONS = 2      # at most 2 of the 3 assets held at once (<= 40% exposed)
COOLDOWN_STEPS = 4     # steps to wait after a sell before re-buying same asset
TAKE_PROFIT_BPS = 150  # +1.5% vs fill price
STOP_LOSS_BPS = 150    # -1.5% vs fill price
TRAIL_ARM_BPS = 100    # trailing exit arms once +1.0% up
TRAIL_DROP_BPS = 80    # ... then exits on a -0.8% pullback from the peak
TIME_STOP_STEPS = 24   # 6h: exit if not at least +0.5% by then
TIME_STOP_BPS = 50
MAX_HOLD_STEPS = 48    # 12h: forced exit whatever the price
NO_BUY_AFTER_STEP = 275  # too late in the 288-step window for a new fill to pay
FALLBACK_AFTER_STEP = 180  # after this, relax the dip so a trade still happens

HOLD = {"action": "hold"}

# Per asset: held, pending (None or (side, t)), closes, entry/peak/entry_step,
# last_sell_step, step index, and whether a buy of ours has ever filled.
views = {}
filled_trades = 0


def _new_view():
    return {
        "held": False,
        "pending": None,
        "closes": [],
        "entry": 0,
        "peak": 0,
        "entry_step": 0,
        "last_sell_step": -100,
        "step": 0,
    }


def _bps_move(numer, denom):
    """(numer - denom) in basis points, integer arithmetic, denom > 0."""
    return (numer - denom) * 10000 // denom


def decide(line):
    """One decision for one candle line. Unreadable lines answer hold."""
    global filled_trades
    try:
        c = json.loads(line)
    except (ValueError, RecursionError):
        return HOLD
    if not isinstance(c, dict):
        return HOLD
    asset, t = c.get("asset"), c.get("t")
    open_, close = c.get("open"), c.get("close")
    if not isinstance(asset, str) or type(t) is not int:
        return HOLD
    if not (isinstance(open_, str) and open_.isascii() and open_.isdigit()
            and isinstance(close, str) and close.isascii() and close.isdigit()):
        return HOLD
    if len(open_) > 20 or len(close) > 20 or asset not in ("ETH", "SOL", "RAY"):
        return HOLD
    o, k = int(open_), int(close)
    if o <= 0 or k <= 0:
        return HOLD
    # Extra validation: a candle close timestamp must be a positive epoch-ms
    # value, and the high/low (when present and well-formed) must bracket the
    # open and close the rules guarantee; anything else answers hold so the
    # bot stays in lockstep instead of trading on a malformed line.
    if t <= 0:
        return HOLD
    for _key in ("high", "low"):
        _v = c.get(_key)
        if isinstance(_v, str) and _v.isascii() and _v.isdigit() and len(_v) <= 20:
            _n = int(_v)
            if _key == "high" and (_n < o or _n < k):
                return HOLD
            if _key == "low" and (_n > o or _n > k):
                return HOLD

    view = views.setdefault(asset, _new_view())
    view["step"] += 1
    step = view["step"]

    # Settle the pending order from the previous line for this asset.
    pending = view["pending"]
    view["pending"] = None
    if pending is not None and t == pending[1] + STEP_MS:
        if pending[0] == "buy":
            view["held"] = True
            view["entry"] = o  # filled at this candle's open
            view["peak"] = o
            view["entry_step"] = step
            filled_trades += 1
        else:
            view["held"] = False
            view["entry"] = 0
            view["peak"] = 0
            view["last_sell_step"] = step
    # If t is later than pending t + STEP_MS the order never filled: held,
    # entry and peak are unchanged, which is exactly the replay's behaviour.

    view["closes"].append(k)
    if len(view["closes"]) > WARMUP:
        view["closes"].pop(0)

    if view["held"]:
        entry = view["entry"]
        if k > view["peak"]:
            view["peak"] = k
        held_steps = step - view["entry_step"]
        move = _bps_move(k, entry)
        peak_move = _bps_move(view["peak"], entry)
        drop_from_peak = _bps_move(view["peak"], k)  # >= 0 when below peak
        if move >= TAKE_PROFIT_BPS:
            view["pending"] = ("sell", t)
            return {"action": "sell", "pct": SELL_PCT}
        if move <= -STOP_LOSS_BPS:
            view["pending"] = ("sell", t)
            return {"action": "sell", "pct": SELL_PCT}
        if peak_move >= TRAIL_ARM_BPS and drop_from_peak >= TRAIL_DROP_BPS:
            view["pending"] = ("sell", t)
            return {"action": "sell", "pct": SELL_PCT}
        if held_steps >= MAX_HOLD_STEPS:
            view["pending"] = ("sell", t)
            return {"action": "sell", "pct": SELL_PCT}
        if held_steps >= TIME_STOP_STEPS and move <= TIME_STOP_BPS:
            view["pending"] = ("sell", t)
            return {"action": "sell", "pct": SELL_PCT}
        return HOLD

    # Not holding: consider a dip-buy.
    if len(view["closes"]) < WARMUP:
        return HOLD
    if step > NO_BUY_AFTER_STEP:
        return HOLD
    if step - view["last_sell_step"] < COOLDOWN_STEPS:
        return HOLD
    # Count a pending buy as an open position too: the three assets are
    # answered in one step, so without this the bot could buy all three in
    # the same step before any of them fills, exceeding the 2-position cap.
    open_positions = sum(
        1 for v in views.values()
        if v["held"] or (v["pending"] is not None and v["pending"][0] == "buy"))
    if open_positions >= MAX_POSITIONS:
        return HOLD
    high = max(view["closes"])
    dip = _bps_move(high, k)  # >= 0 when below the recent high
    bounce = k > o
    dip_needed = DIP_BPS
    if filled_trades == 0 and step >= FALLBACK_AFTER_STEP:
        dip_needed = FALLBACK_DIP_BPS
    if dip >= dip_needed and bounce:
        view["pending"] = ("buy", t)
        return {"action": "buy", "pct": BUY_PCT}
    return HOLD


def main():
    """Answer every stdin line with one decision line on stdout, flushed at
    once, until EOF."""
    src = sys.stdin.buffer
    out = sys.stdout
    while True:
        raw = src.readline()
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        out.write(json.dumps(decide(line), separators=(",", ":")) + "\n")
        out.flush()


main()
