# Strategy — BTC Ledger bot

## The scoring reality

Score = final BTC × (1 − worst drawdown). A 5% drawdown costs exactly as much
as losing 5% of final BTC, and the drawdown is measured against the *peak*
equity, so one deep dip early can tax the whole run even if the price later
recovers. The strategy is therefore drawdown-first: trade small, enter only
after a dip that is already bouncing, and exit fast — on a small profit, on a
small loss, on a pullback from the peak, or on time.

## What the bot does, per asset (ETH, SOL, RAY — independent state each)

**Warm-up.** No trade until 12 closes of that asset have been seen (3 hours).
Early candles have no context for "dip" or "high", so they are hold-only.

**Entry — dip-buy with bounce confirmation, 20% only.**

- Dip: the close is at least **1.2% below the highest close of the last
  12 candles**.
- Bounce: the candle closed up (**close > open**). A dip without a bounce is
  a falling knife; the bot waits for the first green candle.
- Size: **buy 20%** of total holdings — the minimum the rules allow. With at
  most **2 positions open at once**, at most ~40% of holdings is ever exposed
  to the three assets, so even a sharp move against both positions can only
  drag total equity a few percent.
- Cooldown: no re-buy of an asset within 4 steps (1 hour) of selling it, to
  avoid whipsawing in and out of the same move.
- Late-window guard: no new buys after step 275 of 288 — a fill that late has
  almost no candles left to earn back the 0.3% fee before forced liquidation.

**Exit — sell 100% of the position, whichever comes first.**

- Take profit: **+1.5%** vs the fill price (the open of the candle after the
  buy decision). A 1.5% gross gain covers the 0.6% round-trip fee and banks
  ~0.9% net.
- Hard stop: **−1.5%** vs the fill price. Losses are cut at the same size as
  wins are taken, so no single position can drag the equity curve deep.
- Trailing exit: once the position is **+1.0%** up, a **−0.8%** pullback from
  its highest close since entry sells it. Winners are not allowed to round-trip
  back to breakeven or worse.
- Time stop: after **24 steps (6 hours)**, exit if the position is not at
  least **+0.5%** up. After **48 steps (12 hours)**, exit regardless. Capital
  tied up in a flat position is capital exposed to a drawdown for nothing.

**Fallback — guaranteeing the minimum bar.** An entry needs at least one
filled trade of its own or it cannot win a prize. If no trade has filled by
step 180, the dip threshold relaxes to **0.5%** (bounce still required), so
the bot still enters on the next modest dip-and-bounce instead of finishing
with zero trades.

## What the bot does NOT do

- No momentum chasing: the baseline buys an up candle and sells a down candle;
  in 15-minute crypto-vs-BTC data that whipsaws and pays the 0.3% fee both
  ways. This bot buys *down* moves (after a bounce) and sells *up* moves.
- No all-in, no leverage, no averaging down: one 20% entry per asset, never
  added to while held.
- No prediction of direction beyond the next few candles: every exit is
  mechanical and close to the entry, so the bot is out before a trend against
  it can become a deep drawdown.

## Determinism and protocol

- Python standard library only, no imports beyond `json` and `sys`.
- No randomness, no clock, no network, no files: every decision is a pure
  function of the candle lines seen so far, so the two grading runs agree.
- All price comparisons use exact integer arithmetic on the pBTC strings
  (basis points via `(a − b) × 10000 // b`); no float ever touches a price.
- Position tracking mirrors the replay: an order fills at the open of the
  asset's next candle, so a pending order is settled only when the next line
  for that asset closes exactly 15 minutes later — that line's open is the
  fill/entry price. A later line means the order never filled and nothing
  changed. Malformed lines (bad JSON, non-integer prices, non-positive
  prices/timestamps, high/low not bracketing open/close) answer `hold`.
- One JSON object out per line in, flushed immediately; reads stdin to EOF,
  then exits; writes nothing to stderr.
