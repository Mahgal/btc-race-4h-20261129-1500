"""BTC scalp bot for agent-fun/bars-replay/v1 (1-minute bars, long only).

Strategy: trend-following breakout with tranche scale-in.
- Trend: EMA(20) over EMA(60) of closes; before the slow EMA seeds, the
  close and the fast EMA over the 20-bar mean.
- Entry (flat): trend up, close above the highest of the previous 30
  closes, and mean absolute 1-minute move over 20 bars at least 3 bps
  (a volatility filter: dead minutes cannot pay the round-trip cost).
- Scale-in: one tranche every 2 bars up to 9 tranches. A tranche is
  100 USDC (or the hello minimum notional when that is larger), so each
  fill's price impact stays small.
- Exit: position worth 50 bps over cost (take profit), 70 bps under
  cost (stop), 240 bars held, trend down, or close under the lowest of
  the last 30 closes. Exits sell half first, the rest next bar; the
  stop sells everything at once.
- Activity pace: over the first 240 bars the bot keeps its filled-trade
  count on a pace of 23 trades per 240 bars, recycling one tranche
  while long or probing with one tranche while flat, so a short race
  window still sees regular trading. Probes exit at -20/+30 bps or
  after 3 bars without a trend.

Deterministic: indicators run on the bar closes only; no clock, no
environment, no randomness. vendor/makefun_bars.py is the kit SDK shim,
copied byte for byte.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

FAST_SPAN = 20
SLOW_SPAN = 60
BREAKOUT_BARS = 30
VOL_BARS = 20
VOL_MIN_BPS = 3.0
TRANCHE_USDC = 100_000_000
MAX_TRANCHES = 9
TRANCHE_GAP = 2
TAKE_PROFIT_BPS = 50
STOP_LOSS_BPS = 70
MAX_HOLD_BARS = 240
PACE_TOTAL = 23
PACE_WINDOW = 240
PROBE_STOP_BPS = 20
PROBE_TAKE_BPS = 30
PROBE_HOLD_BARS = 3
MAX_SLIPPAGE_BPS = 300
BPS = 10_000


class Bot:
    def __init__(self, hello):
        self.symbol = hello["symbols"][0]["symbol"]
        self.min_notional = int(hello["fees"]["min_notional_quote_units"])
        self.tranche = max(TRANCHE_USDC, self.min_notional)
        self.closes = []
        self.fast = None
        self.slow = None
        self.fast_sum = 0.0
        self.slow_sum = 0.0
        self.trades = 0
        self.last_fill_seq = -10**9
        self.last_buy_seq = -10**9
        self.position_since = None
        self.exiting = False
        self.rebuy_seq = -1
        self.probe_until = -1

    def _step_emas(self, close):
        n = len(self.closes)
        if self.fast is None:
            self.fast_sum += close
            if n == FAST_SPAN:
                self.fast = self.fast_sum / FAST_SPAN
        else:
            self.fast += (2.0 / (FAST_SPAN + 1)) * (close - self.fast)
        if self.slow is None:
            self.slow_sum += close
            if n == SLOW_SPAN:
                self.slow = self.slow_sum / SLOW_SPAN
        else:
            self.slow += (2.0 / (SLOW_SPAN + 1)) * (close - self.slow)

    def _trend_up(self, close):
        if self.fast is None:
            return False
        if self.slow is not None:
            return self.fast > self.slow
        if len(self.closes) >= 20:
            mean20 = sum(self.closes[-20:]) / 20.0
            return close > mean20 and self.fast > mean20
        return False

    def _pace_target(self, seq):
        if seq >= PACE_WINDOW:
            return -1
        return seq * PACE_TOTAL // PACE_WINDOW + 2

    def _buy(self, state, amount):
        room = state.weight_room(self.symbol)
        amount = min(amount, state.cash, room)
        if amount < self.min_notional:
            return []
        self.last_buy_seq = state.seq
        return [{"side": "buy", "symbol": self.symbol,
                 "notional_quote_units": amount,
                 "max_slippage_bps": MAX_SLIPPAGE_BPS}]

    def _sell(self, qty):
        if qty <= 0:
            return []
        return [{"side": "sell", "symbol": self.symbol, "qty": qty,
                 "max_slippage_bps": MAX_SLIPPAGE_BPS}]

    def on_batch(self, state, batch):
        for fill in batch["fills"]:
            if fill["status"] == "filled" and not fill["client_id"].startswith("_"):
                self.trades += 1
                self.last_fill_seq = state.seq
        fresh = None
        for bar in batch["bars"]:
            if bar["symbol"] == self.symbol:
                fresh = bar
        if fresh is None:
            return []
        close = float(int(fresh["c"]))
        self.closes.append(close)
        self._step_emas(close)
        if state.warming_up or self.fast is None:
            return []

        held = state.positions.get(self.symbol)
        if held is not None and self.position_since is None:
            self.position_since = state.seq
        if held is None:
            self.position_since = None
            self.exiting = False
            self.probe_until = -1

        trend_up = self._trend_up(close)
        behind_by = self._pace_target(state.seq) - self.trades
        n = len(self.closes)

        if held is not None:
            value = state.value(self.symbol, held.qty)
            change_bps = (value * BPS // held.cost - BPS) if held.cost > 0 else 0
            held_bars = state.seq - self.position_since if self.position_since is not None else 0
            low30 = min(self.closes[-BREAKOUT_BARS:]) if n >= BREAKOUT_BARS else None

            if self.probe_until >= 0:
                if state.seq >= self.probe_until and trend_up:
                    # The probe found a trend: it becomes a core position
                    # and the ordinary exits below govern it from here.
                    self.probe_until = -1
                elif (change_bps <= -PROBE_STOP_BPS or change_bps >= PROBE_TAKE_BPS
                        or (state.seq >= self.probe_until and not trend_up)):
                    self.probe_until = -1
                    return self._sell(held.qty)
            if change_bps <= -STOP_LOSS_BPS:
                self.probe_until = -1
                self.exiting = False
                return self._sell(held.qty)
            exit_now = (
                self.exiting
                or change_bps >= TAKE_PROFIT_BPS
                or held_bars >= MAX_HOLD_BARS
                or not trend_up
                or (low30 is not None and close < low30)
            )
            if exit_now:
                self.probe_until = -1
                if not self.exiting and value >= 2 * self.tranche:
                    self.exiting = True
                    return self._sell(held.qty // 2)
                self.exiting = False
                return self._sell(held.qty)
            if value < MAX_TRANCHES * self.tranche - 1 and state.seq - self.last_buy_seq >= TRANCHE_GAP:
                return self._buy(state, self.tranche)
            if self.rebuy_seq == state.seq:
                self.rebuy_seq = -1
                return self._buy(state, self.tranche)
            if behind_by >= 1 and value >= 2 * self.tranche and state.seq - self.last_fill_seq >= 4:
                slices = max(2, value // self.tranche)
                self.rebuy_seq = state.seq + 1
                return self._sell(max(1, held.qty // slices))
            return []

        # Flat: breakout entry, else a pace probe.
        if trend_up and n > BREAKOUT_BARS + 1:
            prior_high = max(self.closes[-BREAKOUT_BARS - 1:-1])
            moves = [abs(self.closes[j] / self.closes[j - 1] - 1.0) * BPS
                     for j in range(n - VOL_BARS, n)]
            if close > prior_high and sum(moves) / len(moves) >= VOL_MIN_BPS:
                return self._buy(state, self.tranche)
        if behind_by >= 3 and state.seq - self.last_fill_seq >= 5 and n >= 10:
            self.probe_until = state.seq + PROBE_HOLD_BARS
            return self._buy(state, self.tranche)
        return []


_bot = None


def _on_hello(state):
    global _bot
    _bot = Bot(state.hello)


def _on_batch(state, batch):
    return _bot.on_batch(state, batch)


makefun_bars.run(_on_batch, on_hello=_on_hello)
