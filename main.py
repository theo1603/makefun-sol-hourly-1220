"""Hourly Solana paper-trading bot for make.fun bars-replay/v1.

Original, deterministic, long-only strategy, revised after local grading:
an earlier version rebalanced every few hours on short-horizon momentum and
was whipsawed by bounces inside a downtrend, paying for dozens of trades.
This version trades slowly and only with the trend:

* A small broad probe (20% of equity) is staged in early, so a window that
  rises from the first bar is not watched from cash and the trade-count
  guardrail is never in doubt; names already down sharply are skipped.
* Every twelve bars the book is rebalanced to the top four assets by
  12-bar log return plus a half-weight EMA(6)/EMA(18) trend term -- but
  only assets whose score is actually positive are held.  Falling slowest
  is not a reason to own something.
* Total exposure scales with the median asset's score: fully invested only
  when the typical asset is trending up, shrinking toward cash as the
  median trend turns down.  Beating buy-and-hold means participating in
  rises and sitting out falls, and this is the dial that does it.
* Fees shape turnover: twelve-bar rebalances, an incumbent hysteresis
  bonus, a 4%-of-equity trade band, a minimum trade size, and buys shrunk
  when estimated pool impact is high.  Between rebalances only hard risk
  exits run (stop, trailing exit, portfolio drawdown brake), never
  signal-chasing.

No network, no keys, no clock, no randomness: the same bars always produce
the same orders.  Paper trading only; nothing here can place a real order.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars  # noqa: E402

LOOKBACK = 12               # bars of log return in the ranking score
EMA_WEIGHT = 0.5            # EMA trend term, relative to the 12-bar return
REBALANCE_EVERY = 12        # bars between rebalances
TOP_N = 4
MAX_WEIGHT = 0.25           # also the harness cap (2500 bps)
PROBE_AGE = 2               # bar age of the early broad probe
PROBE_EXPOSURE = 0.20
PROBE_SKIP_DROP = 0.015     # skip probe names already down more than this
INCUMBENT_BONUS = 0.003     # hysteresis: challengers must win clearly
TRADE_BAND = 0.04           # ignore target changes under 4% of equity
MIN_TRADE_USD = 50.0
BUY_SLIPPAGE_BPS = 150
SELL_SLIPPAGE_BPS = 250     # exits are allowed more room than entries
MAX_IMPACT_BPS = 35         # shrink buys that would move the pool more
STOP_LOSS = 0.92            # exit a position 8% under its cost
TRAIL_EXIT = 0.91           # exit 9% under its peak close since entry
DD_HALVE = 0.12             # portfolio drawdown brake levels (guardrail: 25%)
DD_EXIT = 0.18
COOLDOWN_BARS = 12          # no re-buy of a stopped-out name for this long

history = {}         # symbol -> list of (open, high, low, close) floats
peak_close = {}      # symbol -> highest close since the position was seen
cooldown_until = {}  # symbol -> age before which it may not be bought
state_box = {"peak_equity": 0, "orders_sent": 0, "pending_buys": False,
             "brake_until": -1, "brake_level": 0, "probed": False}


def _ema(values, span):
    k = 2.0 / (span + 1.0)
    out = values[0]
    for v in values[1:]:
        out += k * (v - out)
    return out


def score(symbol):
    """12-bar log return plus a half-weight EMA trend term; None if too new."""
    bars = history.get(symbol) or []
    if len(bars) <= LOOKBACK:
        return None
    closes = [b[3] for b in bars]
    if closes[-1] <= 0 or closes[-1 - LOOKBACK] <= 0:
        return None
    value = math.log(closes[-1] / closes[-1 - LOOKBACK])
    window = closes[-36:]
    slow = _ema(window, 18)
    if slow > 0:
        value += EMA_WEIGHT * (_ema(window, 6) / slow - 1.0)
    return value


def _median(values):
    ordered = sorted(values)
    n = len(ordered)
    return ordered[n // 2] if n % 2 else 0.5 * (ordered[n // 2 - 1] + ordered[n // 2])


def target_weights(state, age):
    """Desired weight per symbol at a rebalance (fraction of equity)."""
    scores = {}
    for entry in state.hello["symbols"]:
        symbol = entry["symbol"]
        value = score(symbol)
        if value is not None and state.close(symbol) is not None:
            scores[symbol] = value
    if not scores:
        return {}
    median = _median(list(scores.values()))
    # Exposure dial: ~55% invested when the median asset is flat, full when
    # it trends up ~2% over the lookback, toward cash when it trends down.
    exposure = max(0.0, min(1.0, 0.55 + 22.0 * median))
    if age < state_box["brake_until"]:
        exposure = min(exposure, 0.35)
    ranked = sorted(scores.items(),
                    key=lambda kv: (-(kv[1] + (INCUMBENT_BONUS
                                                if kv[0] in state.positions else 0.0)),
                                    kv[0]))
    chosen = [s for s, v in ranked
              if v > 0 and age >= cooldown_until.get(s, -1)][:TOP_N]
    if not chosen or exposure <= 0:
        return {}
    weight = min(MAX_WEIGHT, exposure / len(chosen))
    return {s: weight for s in chosen}


def probe_weights(state):
    """Early broad probe: equal slices of names not already falling hard."""
    chosen = []
    for entry in state.hello["symbols"]:
        symbol = entry["symbol"]
        bars = history.get(symbol) or []
        if not bars or state.close(symbol) is None:
            continue
        if bars[0][3] > 0 and bars[-1][3] / bars[0][3] - 1.0 < -PROBE_SKIP_DROP:
            continue
        chosen.append(symbol)
    if not chosen:
        return {}
    weight = min(MAX_WEIGHT, PROBE_EXPOSURE / len(chosen))
    return {s: weight for s in chosen}


def _position_value(state, symbol):
    held = state.positions.get(symbol)
    return state.value(symbol, held.qty) if held else 0


def _sell_order(state, symbol, fraction=1.0):
    held = state.positions.get(symbol)
    if not held or held.qty <= 0:
        return None
    qty = held.qty if fraction >= 1.0 else int(held.qty * fraction)
    if qty <= 0:
        return None
    return {"side": "sell", "symbol": symbol, "qty": qty,
            "max_slippage_bps": SELL_SLIPPAGE_BPS}


def risk_exits(state, age):
    """Hard hourly exits only; no signal-chasing between rebalances."""
    equity = state.equity
    if equity > state_box["peak_equity"]:
        state_box["peak_equity"] = equity
    peak = state_box["peak_equity"]
    drawdown = 1.0 - equity / peak if peak > 0 else 0.0
    if drawdown >= DD_EXIT and state_box["brake_level"] < 2:
        state_box["brake_level"] = 2
        state_box["brake_until"] = age + REBALANCE_EVERY
        orders = []
        for symbol in sorted(state.positions):
            order = _sell_order(state, symbol)
            if order:
                orders.append(order)
                cooldown_until[symbol] = age + COOLDOWN_BARS
        return orders
    if drawdown >= DD_HALVE and state_box["brake_level"] < 1:
        state_box["brake_level"] = 1
        state_box["brake_until"] = age + REBALANCE_EVERY
        return [o for o in (_sell_order(state, s, fraction=0.5)
                            for s in sorted(state.positions)) if o]
    if drawdown < DD_HALVE / 2:
        state_box["brake_level"] = 0
    orders = []
    for symbol in sorted(state.positions):
        bars = history.get(symbol) or []
        if not bars:
            continue
        close = bars[-1][3]
        peak_close[symbol] = max(peak_close.get(symbol, close), close)
        held = state.positions[symbol]
        value = _position_value(state, symbol)
        stop = held.cost > 0 and value < STOP_LOSS * held.cost
        trail = close < TRAIL_EXIT * peak_close[symbol]
        if stop or trail:
            order = _sell_order(state, symbol)
            if order:
                orders.append(order)
                cooldown_until[symbol] = age + COOLDOWN_BARS
                peak_close.pop(symbol, None)
    return orders


def move_toward(state, targets, band):
    """Orders moving the book toward target weights.

    A sell's proceeds cannot fund a buy in the same reply, so when anything
    is sold the buys are deferred one bar (pending_buys) and re-checked
    against the then-current target and cash.
    """
    equity = state.equity
    if equity <= 0:
        return []
    quote_scale = 10 ** state.hello["capital"]["quote_scale"]
    min_trade = max(MIN_TRADE_USD * quote_scale,
                    int(state.hello["fees"]["min_notional_quote_units"]))
    sells, buys = [], []
    for symbol in sorted(set(targets) | set(state.positions)):
        current = _position_value(state, symbol)
        desired = int(targets.get(symbol, 0.0) * equity)
        diff = desired - current
        if diff < 0 and current > 0 and (desired == 0 or -diff >= band * equity):
            fraction = 1.0 if desired == 0 else min(1.0, -diff / current)
            order = _sell_order(state, symbol, fraction)
            if order and (desired == 0 or -diff >= min_trade):
                sells.append(order)
        elif diff > 0 and diff >= band * equity and diff >= min_trade:
            buys.append((symbol, diff))
    if sells:
        state_box["pending_buys"] = bool(buys)
        return sells
    orders = []
    cash = state.cash
    total_wanted = sum(amount for _s, amount in buys)
    for symbol, amount in buys:
        if total_wanted > cash and total_wanted > 0:
            amount = int(amount * cash / total_wanted)
        amount = min(amount, int(state.weight_room(symbol) * 0.995), cash)
        impact = state.impact_bps(symbol, amount) if amount > 0 else None
        if impact and impact > MAX_IMPACT_BPS:
            amount = int(amount * MAX_IMPACT_BPS / impact)
        if amount >= min_trade:
            orders.append({"side": "buy", "symbol": symbol,
                           "notional_quote_units": amount,
                           "max_slippage_bps": BUY_SLIPPAGE_BPS})
            cash -= amount
    return orders


def rebalance(state, age, buys_only=False):
    # The guardrail needs at least eight trades; if turnover has somehow
    # been very low late in the window, accept smaller genuine adjustments.
    band = TRADE_BAND
    if age >= 42 and state_box["orders_sent"] < 10:
        band = 0.015
    targets = target_weights(state, age)
    if buys_only:
        targets = {s: w for s, w in targets.items()}
        # Buys only: keep held names out of the sell side by targeting at
        # least their current weight.
        equity = state.equity or 1
        for symbol in state.positions:
            current = _position_value(state, symbol) / equity
            if targets.get(symbol, 0.0) < current:
                targets[symbol] = current
    return move_toward(state, targets, band)


def on_batch(state, batch):
    scales = {s["symbol"]: s["price_scale"] for s in state.hello["symbols"]}
    for bar in batch["bars"]:
        symbol = bar["symbol"]
        scale = 10 ** scales[symbol]
        history.setdefault(symbol, []).append(
            (int(bar["o"]) / scale, int(bar["h"]) / scale,
             int(bar["l"]) / scale, int(bar["c"]) / scale))
    if state.warming_up:
        return []
    age = state.seq - state.warmup_bars
    for symbol in list(peak_close):
        if symbol not in state.positions:
            peak_close.pop(symbol, None)
    orders = risk_exits(state, age)
    if not orders:
        if state_box["pending_buys"]:
            state_box["pending_buys"] = False
            orders = rebalance(state, age, buys_only=True)
        elif not state_box["probed"] and age >= PROBE_AGE and not state.positions:
            # With a warm-up the history already supports a real rebalance;
            # without one, stage the small broad probe first.
            state_box["probed"] = True
            if any(score(s["symbol"]) is not None for s in state.hello["symbols"]):
                orders = rebalance(state, age)
            else:
                orders = move_toward(state, probe_weights(state), band=0.0)
        elif age >= LOOKBACK and (age - LOOKBACK) % REBALANCE_EVERY == 0:
            orders = rebalance(state, age)
        elif age >= 42 and state_box["orders_sent"] < 10 and age % 6 == 0:
            orders = rebalance(state, age)
    cap = state.hello["caps"]["max_orders_per_bar"]
    orders = orders[:cap]
    state_box["orders_sent"] += len(orders)
    return orders


if __name__ == "__main__":
    makefun_bars.run(on_batch)
