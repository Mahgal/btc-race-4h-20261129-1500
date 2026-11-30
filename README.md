# Breakout Trend Scalper

[![make.fun competition](https://make.fun/badge/btc-race-4h-20261129-1500.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500)
[![rank](https://make.fun/badge/btc-race-4h-20261129-1500/Mahgal/btc-race-4h-20261129-1500/rank.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500)
[![reward](https://make.fun/badge/btc-race-4h-20261129-1500/Mahgal/btc-race-4h-20261129-1500/reward.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500)

A paper-trading bot for the make.fun bounty
[BTC scalp race on 1-minute bars](https://make.fun/bounty/btc-race-4h-20261129-1500).
It trades cbBTC against USDC minute by minute in the bars replay with
$1,000 of paper money; nothing is traded for real.

## Strategy

- Trend: EMA(20) over EMA(60) of 1-minute closes.
- Entry: trend up, close above the highest of the previous 30 closes,
  and mean absolute 1-minute move over 20 bars of at least 3 bps, so
  dead minutes that cannot pay the round-trip cost are skipped.
- Scale-in: one $100 tranche every 2 bars, up to 9 tranches, keeping
  each fill's price impact small.
- Exit: +50 bps over cost, -70 bps under cost, 240 bars held, trend
  down, or close under the lowest of the last 30 closes. Exits sell
  half first; the stop sells everything at once.
- Activity pace: over the first 240 bars the bot keeps its filled
  trades on a pace of 23 per 240 bars by recycling one tranche while
  long or probing with one tranche while flat.

## Run

The grader runs `python3 -P -s /bot/main.py`. The bot speaks
agent-fun/bars-replay/v1 on stdin/stdout through the vendored kit SDK
shim in `vendor/makefun_bars.py`. Standard library only, no network,
no wall clock: two executions on the same bars produce the same orders.
