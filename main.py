"""Polar Night SOL Hourly Sprint bot (agent-fun/bars-replay/v1).

Strategy: cross-sectional momentum rotation with a volatility penalty, a
broad-market trend gate, per-position stops and an equity drawdown brake.

The final window is three unknown days of hourly bars, ranked by net PnL
against a buy-and-hold baseline, with guardrails of at least 8 trades and
at most 25% maximum drawdown.  The design therefore aims to (a) stay
invested while the basket trends up, concentrated in the strongest names
under the 25% single-name cap, (b) step aside into cash when the basket
trends down, which is where buy-and-hold loses most, and (c) never let one
position or one bad stretch dominate the result.  Parameters are round
numbers chosen for robustness across regimes, not fitted to the dev window.

Deterministic: no clock, no network, no randomness; only the bars and the
account state the harness sends.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars  # noqa: E402

# --- parameters (fractions of equity unless noted) -------------------------
REBALANCE_EVERY = 12          # bars between scheduled rebalances
LOOKBACKS = ((12, 0.40), (24, 0.35), (48, 0.25))  # hours, score weight
VOL_PENALTY = 0.15           # score -= VOL_PENALTY * hourly vol * sqrt(24)
TOP_WEIGHTS = (0.25, 0.25, 0.22, 0.18)  # target weights by rank (cap 0.25)
MIN_SCORE = -0.01              # a name must score above this to be held
TRADE_BAND = 0.05            # ignore target gaps smaller than this
STOP_LOSS = 0.08             # exit a position down this much from its cost
STOP_COOLDOWN = 18           # bars a stopped name stays out
DD_BRAKE_1 = 0.08            # drawdown: halve all targets
DD_BRAKE_2 = 0.13            # drawdown: go to cash until it recovers to 6%
DD_RECOVER = 0.06
MAX_SLIPPAGE_BPS = 600
MIN_TRADE_FRAC = 0.008       # smallest order, fraction of equity


class Strategy:
    def __init__(self):
        self.closes = {}        # symbol -> [close, ...] in arrival order
        self.seen_t = {}        # symbol -> last bar time recorded
        self.cooldown_until = {}  # symbol -> tradable seq when it may return
        self.peak_equity = 0
        self.cash_mode = False
        self.orders_sent = 0

    # -- history ------------------------------------------------------------
    def record(self, state, batch):
        for bar in batch.get("bars", []):
            sym = bar["symbol"]
            if self.seen_t.get(sym) == bar["t"]:
                continue
            self.seen_t[sym] = bar["t"]
            self.closes.setdefault(sym, []).append(int(bar["c"]))

    # -- scoring ------------------------------------------------------------
    def score(self, sym):
        """Momentum score, or None while history is too short to judge."""
        hist = self.closes.get(sym, [])
        if len(hist) < 13:
            return None
        total = 0.0
        used = 0.0
        for hours, weight in LOOKBACKS:
            if len(hist) > hours:
                total += weight * math.log(hist[-1] / hist[-1 - hours])
                used += weight
        if used == 0:
            return None
        total /= used
        rets = [math.log(hist[i] / hist[i - 1]) for i in range(max(1, len(hist) - 24), len(hist))]
        if len(rets) >= 4:
            mean = sum(rets) / len(rets)
            vol = math.sqrt(sum((r - mean) ** 2 for r in rets) / len(rets))
            total -= VOL_PENALTY * vol * math.sqrt(24)
        return total

    def market_trend(self, symbols):
        """Median 12h log return across the basket (broad trend gate)."""
        vals = []
        for sym in symbols:
            hist = self.closes.get(sym, [])
            if len(hist) > 12:
                vals.append(math.log(hist[-1] / hist[-13]))
            elif len(hist) > 6:
                vals.append(math.log(hist[-1] / hist[-7]))
        if not vals:
            return None
        vals.sort()
        return vals[len(vals) // 2]

    # -- targets ------------------------------------------------------------
    def targets(self, state, symbols, tseq):
        scores = {}
        for sym in symbols:
            if tseq < self.cooldown_until.get(sym, -1):
                continue
            s = self.score(sym)
            if s is not None:
                scores[sym] = s
        if not scores:
            # No history yet (no warm-up): hold a diversified starter basket
            # so an up-trending window is not missed while history builds.
            return {sym: 0.12 for sym in symbols}
        trend = self.market_trend(symbols)
        ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
        out = {}
        for rank, (sym, s) in enumerate(ranked[: len(TOP_WEIGHTS)]):
            if s <= MIN_SCORE:
                continue
            w = TOP_WEIGHTS[rank]
            # In a clearly falling basket only the two strongest names,
            # small; in a mildly negative one, trim everything.
            if trend is not None and trend < -0.025:
                if rank > 1:
                    continue
                w = min(w, 0.12)
            elif trend is not None and trend < 0:
                w *= 0.7
            out[sym] = w
        return out

    # -- main decision ------------------------------------------------------
    def on_batch(self, state, batch):
        self.record(state, batch)
        if state.warming_up:
            return []
        tseq = state.seq - state.warmup_bars
        symbols = sorted(state.symbols.keys())
        equity = state.equity
        if equity <= 0:
            return []
        self.peak_equity = max(self.peak_equity, equity)
        drawdown = 1.0 - equity / self.peak_equity if self.peak_equity else 0.0
        if drawdown >= DD_BRAKE_2:
            self.cash_mode = True
        elif drawdown <= DD_RECOVER:
            self.cash_mode = False

        orders = []
        min_trade = max(1, int(equity * MIN_TRADE_FRAC))

        # 1) Stops first: a position down STOP_LOSS from cost exits in full,
        #    whatever the schedule says, and sits out the cooldown.
        stopped = set()
        for sym in symbols:
            held = state.positions.get(sym)
            if not held or held.qty <= 0 or held.cost <= 0:
                continue
            value = state.value(sym, held.qty)
            if value <= held.cost * (1.0 - STOP_LOSS):
                orders.append({"side": "sell", "symbol": sym, "qty": held.qty,
                               "max_slippage_bps": MAX_SLIPPAGE_BPS})
                self.cooldown_until[sym] = tseq + STOP_COOLDOWN
                stopped.add(sym)

        # 2) Scheduled rebalances (plus a late guarantee pass so the
        #    8-trade guardrail is met even in a quiet window).
        guarantee = tseq in (48, 60) and self.orders_sent + len(orders) < 10
        if tseq % REBALANCE_EVERY != 0 and not guarantee:
            self.orders_sent += len(orders)
            return orders
        if tseq >= 69:  # last bars: harness flattens; do not churn
            self.orders_sent += len(orders)
            return orders

        if self.cash_mode:
            target = {}
        else:
            target = self.targets(state, symbols, tseq)
            if drawdown >= DD_BRAKE_1:
                target = {s: w * 0.5 for s, w in target.items()}
        band = 0.015 if guarantee else TRADE_BAND

        sells, buys = [], []
        for sym in symbols:
            if sym in stopped:
                continue
            held = state.positions.get(sym)
            held_value = state.value(sym, held.qty) if held and held.qty > 0 else 0
            want = int(equity * target.get(sym, 0.0))
            gap = want - held_value
            if gap < -max(min_trade, int(equity * band)) and held and held.qty > 0:
                # Sell the excess fraction of the position (all of it when
                # the target is zero).
                if want <= 0:
                    qty = held.qty
                else:
                    qty = held.qty * (-gap) // max(held_value, 1)
                if qty > 0:
                    sells.append({"side": "sell", "symbol": sym, "qty": qty,
                                  "max_slippage_bps": MAX_SLIPPAGE_BPS})
            elif gap > max(min_trade, int(equity * band)):
                buys.append((sym, gap))

        # Buys are funded only by cash already on hand (sell proceeds from
        # this same reply do not fund buys), scaled down proportionally if
        # the shopping list exceeds the cash available.
        cash = state.cash
        total_buy = sum(g for _, g in buys)
        if total_buy > cash and total_buy > 0:
            scale = cash / total_buy
            buys = [(s, int(g * scale)) for s, g in buys]
        for sym, gap in buys:
            room = state.weight_room(sym)
            spend = min(gap, room, cash)
            if spend >= min_trade:
                orders.append({"side": "buy", "symbol": sym,
                               "notional_quote_units": spend,
                               "max_slippage_bps": MAX_SLIPPAGE_BPS})
                cash -= spend
        orders = [o for o in orders if o["side"] == "sell"] + sells + \
                 [o for o in orders if o["side"] == "buy"]
        orders = orders[:16]
        self.orders_sent += len(orders)
        return orders


_strategy = Strategy()


def on_batch(state, batch):
    return _strategy.on_batch(state, batch)


if __name__ == "__main__":
    makefun_bars.run(on_batch)
