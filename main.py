#!/usr/bin/env python3
"""Breadth-scaled momentum rotation for agent-fun/bars-replay/v1.

Paper trading only. Stdlib only, deterministic, no network/clock/randomness.
Reads NDJSON (hello, batch..., done) on stdin; writes one reply per batch.
"""
import json
import math
import sys

# Strategy constants (fractions of equity unless noted).
SEED_WEIGHTS = {"SOL": 0.22, "WETH": 0.22, "JITOSOL": 0.20, "RAY": 0.16}
DEFENSIVE = ("SOL", "WETH", "JITOSOL")
MAX_WEIGHT = 0.24          # buffer under the 25% harness cap
REBALANCE_EVERY = 6        # bars between momentum rotations
TOP_N = 5
TURNOVER_FRAC = 0.030      # ignore drifts below 3% of equity (fee control)
MIN_TRADE_FRAC = 0.010     # and below 1% of equity in absolute terms
CASH_DEPLOY_FRAC = 0.15    # top up toward target when cash piles up
SLIPPAGE_BPS = 150


class Bot:
    def __init__(self):
        self.symbols = []          # ordered symbol names from hello
        self.price_scale = {}
        self.qty_scale = {}
        self.quote_scale = 6
        self.warmup_bars = 0
        self.max_orders = 16
        self.min_notional = 1_000_000
        self.closes = {}           # symbol -> list of float closes (raw units)
        self.last_close = {}
        self.batch_index = 0       # batches seen so far (incl. warm-up)
        self.tradable_index = 0    # tradable batches seen so far
        self.target = dict(SEED_WEIGHTS)
        self.orders_sent = 0

    # ---- hello -----------------------------------------------------------
    def on_hello(self, msg):
        for entry in msg.get("symbols", []):
            sym = entry.get("symbol")
            if isinstance(sym, str) and sym not in self.price_scale:
                self.symbols.append(sym)
                self.price_scale[sym] = int(entry.get("price_scale", 0))
                self.qty_scale[sym] = int(entry.get("qty_scale", 0))
                self.closes[sym] = []
        capital = msg.get("capital") or {}
        self.quote_scale = int(capital.get("quote_scale", 6))
        caps = msg.get("caps") or {}
        self.max_orders = int(caps.get("max_orders_per_bar", 16))
        fees = msg.get("fees") or {}
        self.min_notional = int(fees.get("min_notional_quote_units", 1_000_000))
        self.warmup_bars = int(msg.get("warmup_bars", 0) or 0)

    # ---- signal helpers --------------------------------------------------
    def _ret(self, sym, lookback):
        series = self.closes.get(sym) or []
        if len(series) <= lookback or series[-1 - lookback] <= 0:
            return None
        return series[-1] / series[-1 - lookback] - 1.0

    def _vol(self, sym, lookback=24):
        series = (self.closes.get(sym) or [])[-(lookback + 1):]
        rets = [math.log(series[i] / series[i - 1])
                for i in range(1, len(series))
                if series[i] > 0 and series[i - 1] > 0]
        if len(rets) < 3:
            return 0.01
        mean = sum(rets) / len(rets)
        var = sum((r - mean) ** 2 for r in rets) / len(rets)
        return max(math.sqrt(var), 0.0015)

    def compute_target(self):
        """Momentum ranking, breadth-scaled exposure, inverse-vol weights."""
        scored = []
        up = 0
        counted = 0
        for sym in self.symbols:
            r6 = self._ret(sym, 6)
            r12 = self._ret(sym, 12)
            r24 = self._ret(sym, 24)
            if r6 is None:
                continue
            counted += 1
            if r6 > 0:
                up += 1
            momentum = 0.55 * r6 + 0.30 * (r12 if r12 is not None else r6) \
                + 0.15 * (r24 if r24 is not None else r6)
            vol = self._vol(sym)
            scored.append((momentum / (vol + 0.004), momentum, vol, sym))
        if not scored:
            return dict(SEED_WEIGHTS)
        breadth = up / counted if counted else 0.0
        if breadth >= 0.70:
            exposure = 0.95
        elif breadth >= 0.50:
            exposure = 0.86
        elif breadth >= 0.35:
            exposure = 0.66
        else:
            exposure = 0.45
        scored.sort(key=lambda row: (-row[0], row[3]))
        picks = [row for row in scored if row[1] > 0][:TOP_N]
        if not picks:
            picks = [row for row in scored if row[3] in DEFENSIVE][:3] \
                or scored[:3]
            exposure = min(exposure, 0.45)
        # Inverse-volatility weights, capped, excess redistributed.
        weights = {row[3]: 1.0 / row[2] for row in picks}
        total = sum(weights.values())
        weights = {s: exposure * w / total for s, w in weights.items()}
        for _ in range(len(weights)):
            over = {s: w - MAX_WEIGHT for s, w in weights.items()
                    if w > MAX_WEIGHT}
            if not over:
                break
            room = {s: MAX_WEIGHT - w for s, w in weights.items()
                    if w < MAX_WEIGHT}
            excess = sum(over.values())
            for s in over:
                weights[s] = MAX_WEIGHT
            room_total = sum(room.values())
            if room_total <= 0:
                break
            for s, r in room.items():
                weights[s] += excess * r / room_total
        return {s: min(w, MAX_WEIGHT) for s, w in weights.items() if w > 0.005}

    # ---- order construction ---------------------------------------------
    def position_values(self, account):
        """symbol -> (qty_units int, value in quote units float)."""
        out = {}
        for pos in account.get("positions", []):
            sym = pos.get("symbol")
            try:
                qty = int(pos.get("qty", "0"))
            except (TypeError, ValueError):
                continue
            price = self.last_close.get(sym)
            if qty <= 0 or not price:
                continue
            value = qty / (10 ** self.qty_scale.get(sym, 0)) \
                * price / (10 ** self.price_scale.get(sym, 0)) \
                * (10 ** self.quote_scale)
            out[sym] = (qty, value)
        return out

    def build_orders(self, seq, account, threshold_frac):
        cash = int(account.get("cash_quote_units", "0"))
        equity = int(account.get("equity_quote_units", "0")) or cash
        if equity <= 0:
            return []
        held = self.position_values(account)
        min_trade = max(self.min_notional, MIN_TRADE_FRAC * equity)
        threshold = max(min_trade, threshold_frac * equity)
        sells, buys = [], []
        for sym in sorted(set(self.target) | set(held)):
            want = self.target.get(sym, 0.0) * equity
            qty, value = held.get(sym, (0, 0.0))
            drift = want - value
            if drift < -threshold and qty > 0 and value > 0:
                frac = min(1.0, -drift / value)
                sell_qty = int(qty * frac)
                if sell_qty > 0 and value * frac >= self.min_notional:
                    sells.append((sym, sell_qty))
            elif drift > threshold:
                room = MAX_WEIGHT * equity - value
                notional = int(min(drift, room))
                if notional >= min_trade:
                    buys.append((sym, notional))
        orders = []
        for sym, qty in sells:
            orders.append({"side": "sell", "symbol": sym, "qty": str(qty),
                           "max_slippage_bps": SLIPPAGE_BPS})
        # Buys are bounded by cash on hand only: sell proceeds from this
        # same reply never fund them. Scale down proportionally if needed.
        total_buy = sum(n for _, n in buys)
        budget = int(cash * 0.995)
        if total_buy > budget and total_buy > 0:
            buys = [(s, int(n * budget / total_buy)) for s, n in buys]
            buys = [(s, n) for s, n in buys if n >= self.min_notional]
        for sym, notional in buys:
            orders.append({"side": "buy", "symbol": sym,
                           "notional_quote_units": str(notional),
                           "max_slippage_bps": SLIPPAGE_BPS})
        orders = orders[: self.max_orders]
        for i, order in enumerate(orders):
            order["client_id"] = "r%d-%d-%s" % (seq, i, order["symbol"])
            # Keep a stable, schema-friendly key order in the output line.
            orders[i] = {"side": order["side"],
                         "client_id": order["client_id"],
                         "symbol": order["symbol"],
                         **{k: v for k, v in order.items()
                            if k not in ("side", "client_id", "symbol")}}
        self.orders_sent += len(orders)
        return orders

    # ---- batch -----------------------------------------------------------
    def on_batch(self, msg):
        seq = msg.get("seq", 0)
        for bar in msg.get("bars", []):
            sym = bar.get("symbol")
            try:
                close = float(bar.get("c", "0"))
            except (TypeError, ValueError):
                continue
            if sym and close > 0:
                if sym not in self.closes:
                    self.closes[sym] = []
                    if sym not in self.symbols:
                        self.symbols.append(sym)
                self.closes[sym].append(close)
                self.last_close[sym] = close
        self.batch_index += 1
        if self.batch_index <= self.warmup_bars:
            return []  # warm-up: observe only
        account = msg.get("account") or {}
        first = self.tradable_index == 0
        self.tradable_index += 1
        try:
            if first:
                # Cold start: seed immediately unless warm-up history already
                # gives a usable momentum read.
                if any(len(v) > 6 for v in self.closes.values()):
                    self.target = self.compute_target()
                return self.build_orders(seq, account, 0.0)
            if (self.tradable_index - 1) % REBALANCE_EVERY == 0:
                self.target = self.compute_target()
                return self.build_orders(seq, account, TURNOVER_FRAC)
            # Between rotations, deploy idle cash toward the standing target
            # (e.g. after rotation sells settled on a previous bar).
            cash = int(account.get("cash_quote_units", "0"))
            equity = int(account.get("equity_quote_units", "0")) or cash
            target_exposure = sum(self.target.values())
            if equity > 0 and cash > CASH_DEPLOY_FRAC * equity \
                    and cash / equity > 1.0 - target_exposure + 0.15:
                return self.build_orders(seq, account, TURNOVER_FRAC)
            # Late-window guard: make sure the minimum trade count is met.
            if self.tradable_index >= 60 and self.orders_sent < 10 \
                    and self.tradable_index % 3 == 0:
                self.target = self.compute_target()
                return self.build_orders(seq, account, 0.0025)
        except Exception as exc:  # never crash on a batch
            print("batch error: %r" % (exc,), file=sys.stderr)
        return []


def main():
    bot = Bot()
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue  # malformed lines are ignored
        if not isinstance(msg, dict):
            continue
        kind = msg.get("type")
        if kind == "hello":
            try:
                bot.on_hello(msg)
            except Exception as exc:
                print("hello error: %r" % (exc,), file=sys.stderr)
        elif kind == "batch":
            seq = msg.get("seq", 0)
            try:
                orders = bot.on_batch(msg)
            except Exception as exc:
                print("batch error: %r" % (exc,), file=sys.stderr)
                orders = []
            out.write(json.dumps({"type": "reply", "seq": seq,
                                  "orders": orders},
                                 separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
