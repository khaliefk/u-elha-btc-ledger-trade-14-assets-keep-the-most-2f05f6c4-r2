#!/usr/bin/env python3
"""Offline replay of the btc-ledger/v1 market, for checking the bot in
main.py against the kit's practice window without the sandbox.

The engine here follows the kit's rules line by line, in exact integer
arithmetic:

  - total holdings at a decision are the BTC balance plus every open
    position marked at its latest close, with closes updated line by
    line inside a step;
  - a buy of N percent spends floor(holdings * N / 100), is refused when
    that spend beats the BTC balance left after buys still waiting, and
    fills at the next step's open for floor(after-fee spend * 1e12 /
    open) units, with a zero quantity refused;
  - a sell of N percent offers floor(floor(holdings * N / 100) * 1e12 /
    latest close) units, or the whole position when that is as much or
    more, fills at the next open, and credits the after-fee value;
  - an order whose asset has no candle at the next step lapses, and so
    does one decided on the last step;
  - at the end, every remaining position is sold at its latest close
    with the same 0.3% fee;
  - the equity curve is 1 BTC, then holdings at each step's closes,
    then the final BTC, and the score is the final BTC times the worst
    ratio of equity to its running peak, floored once.

Prices in the kit dataset are quoted in USDC per series; the replay
divides each asset candle by the BTC candle of the same step, exactly
as the harness does, before handing lines to a bot.

Run: python3 backtest.py [--kit <kit dir>] [--segments 3]
It prints the hold baseline, the kit's momentum baseline, and this
repo's bot, on the full window and on cold-start segments.
"""

import argparse
import gzip
import json
import os

PBTC = 10 ** 12
START = PBTC
STEP_MS = 15 * 60_000
UNIVERSE = ("ETH", "SOL", "RAY")


def value(qty, price):
    return qty * price // PBTC


def after_fee(x):
    return x * 9970 // 10000


def quoted_in_btc(asset, candle, btc_candle):
    open_ = candle["o"] * PBTC // btc_candle["o"]
    close = candle["c"] * PBTC // btc_candle["c"]
    return {
        "asset": asset,
        "t": candle["t"],
        "o": open_,
        "h": max(open_, close, candle["h"] * PBTC // btc_candle["l"]),
        "l": min(open_, close, candle["l"] * PBTC // btc_candle["h"]),
        "c": close,
    }


def load_steps(kit_dir):
    with open(os.path.join(kit_dir, "dataset", "manifest.json")) as fh:
        manifest = json.load(fh)
    start_ms = manifest["window"]["start_ms"]
    steps_n = manifest["window"]["steps"]

    def series(name):
        path = os.path.join(kit_dir, "dataset", "candles", name + ".ndjson.gz")
        rows = {}
        with gzip.open(path, "rt") as fh:
            for line in fh:
                d = json.loads(line)
                rows[d["t"]] = {
                    k: (d[k] if k == "t" else int(d[k]))
                    for k in ("t", "o", "h", "l", "c")
                }
        return rows

    btc = series("BTC")
    assets = {a: series(a) for a in UNIVERSE}
    steps = []
    for k in range(steps_n):
        t = start_ms + (k + 1) * STEP_MS
        step = []
        btc_candle = btc.get(t)
        if btc_candle is not None:
            for a in UNIVERSE:
                candle = assets[a].get(t)
                if candle is not None:
                    step.append(quoted_in_btc(a, candle, btc_candle))
        steps.append(step)
    return steps


def parse_decision(line):
    try:
        x = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(x, dict):
        return None
    keys = ",".join(sorted(x.keys()))
    if x.get("action") == "hold":
        return {"action": "hold"} if keys == "action" else None
    if x.get("action") not in ("buy", "sell") or keys != "action,pct":
        return None
    pct = x["pct"]
    if isinstance(pct, bool) or not isinstance(pct, (int, float)):
        return None
    if int(pct) != pct or pct < 20 or pct > 100:
        return None
    return {"action": x["action"], "pct": int(pct)}


class Engine:
    """Balances, fills, refusals and the equity curve for one run."""

    def __init__(self, steps):
        self.steps = steps
        self.btc = START
        self.qty = {a: 0 for a in UNIVERSE}
        self.latest = {}
        self.curve = [START]
        self.trades = 0
        self.refused = {}
        self.fees = 0
        self.pending = []

    def equity(self):
        total = self.btc
        for a, q in self.qty.items():
            if q > 0:
                total += value(q, self.latest[a])
        return total

    def _refuse(self, reason):
        self.refused[reason] = self.refused.get(reason, 0) + 1

    def _fill_pending(self, step):
        opens = {cd["asset"]: cd["o"] for cd in step}
        for order in self.pending:
            open_ = opens.get(order["asset"])
            if open_ is None:
                self._refuse("no_candle")
                continue
            if order["side"] == "buy":
                qty = after_fee(order["amount"]) * PBTC // open_
                if qty == 0:
                    self._refuse("zero_qty")
                    continue
                self.btc -= order["amount"]
                self.qty[order["asset"]] += qty
                self.fees += order["amount"] - after_fee(order["amount"])
            else:
                gross = value(order["amount"], open_)
                self.btc += after_fee(gross)
                self.qty[order["asset"]] -= order["amount"]
                self.fees += gross - after_fee(gross)
            self.trades += 1
        self.pending = []

    def _decide_one(self, cd, line, is_last):
        decision = parse_decision(line)
        if decision is None:
            return self._refuse("malformed")
        if decision["action"] == "hold":
            return
        if is_last:
            return self._refuse("after_end")
        want = self.equity() * decision["pct"] // 100
        if decision["action"] == "buy":
            waiting = sum(o["amount"] for o in self.pending if o["side"] == "buy")
            if want > self.btc - waiting:
                return self._refuse("insufficient_btc")
            self.pending.append(
                {"asset": cd["asset"], "side": "buy", "amount": want})
            return
        selling = sum(o["amount"] for o in self.pending
                      if o["side"] == "sell" and o["asset"] == cd["asset"])
        left = self.qty[cd["asset"]] - selling
        if left <= 0:
            return self._refuse("no_position")
        qty = want * PBTC // cd["c"]
        if qty == 0:
            return self._refuse("zero_qty")
        self.pending.append(
            {"asset": cd["asset"], "side": "sell",
             "amount": left if qty >= left else qty})

    def run(self, decide):
        last = len(self.steps) - 1
        for k, step in enumerate(self.steps):
            self._fill_pending(step)
            for cd in step:
                self.latest[cd["asset"]] = cd["c"]
                self._decide_one(cd, decide(k, cd), k == last)
            self.curve.append(self.equity())
        for _ in self.pending:
            self._refuse("after_end")
        self.pending = []
        for a in UNIVERSE:
            qty = self.qty[a]
            if qty == 0:
                continue
            gross = value(qty, self.latest[a])
            self.btc += after_fee(gross)
            self.fees += gross - after_fee(gross)
            self.qty[a] = 0
        self.curve.append(self.btc)
        return self


def score_of(curve, trades):
    peak = curve[0]
    num, den = 1, 1
    for equity in curve:
        if equity > peak:
            peak = equity
        if equity * den < num * peak:
            num, den = equity, peak
    final = curve[-1]
    return {
        "score": final * num // den,
        "final": final,
        "drawdown_ppm": (den - num) * 1_000_000 // den,
        "trades": trades,
    }


def run_decider(steps, decide):
    engine = Engine(steps).run(decide)
    out = score_of(engine.curve, engine.trades)
    out["refused"] = engine.refused
    out["fees"] = engine.fees
    return out


def hold_decider(_k, _cd):
    return '{"action":"hold"}'


def momentum_decider():
    """The kit's momentum baseline: buy 20% after an up candle, sell all
    after a down candle."""
    views = {}

    def decide(_k, cd):
        view = views.setdefault(cd["asset"], [False, None])
        pending = view[1]
        if pending is not None and cd["t"] == pending[1] + STEP_MS:
            view[0] = pending[0] == "buy"
        view[1] = None
        if cd["c"] > cd["o"] and not view[0]:
            view[1] = ("buy", cd["t"])
            return '{"action":"buy","pct":20}'
        if cd["c"] < cd["o"] and view[0]:
            view[1] = ("sell", cd["t"])
            return '{"action":"sell","pct":100}'
        return '{"action":"hold"}'

    return decide


def bot_decider():
    import main as bot_main

    bot = bot_main.Bot()

    def decide(_k, cd):
        return json.dumps(bot.decide(cd), separators=(",", ":"))

    return decide


def fmt(result):
    text = (
        f"score={result['score']} ({result['score'] / PBTC:.6f} BTC)  "
        f"final={result['final'] / PBTC:.6f} BTC  "
        f"dd={result['drawdown_ppm'] / 10000:.4f}%  "
        f"trades={result['trades']}  fees={result['fees'] / PBTC:.6f} BTC"
    )
    if result["refused"]:
        text += f"  refused={result['refused']}"
    return text


def segments_of(steps, n):
    size = len(steps) // n
    return [
        steps[i * size:(i + 1) * size if i < n - 1 else len(steps)]
        for i in range(n)
    ]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--kit", default=os.environ.get("KIT_DIR", ""))
    parser.add_argument("--segments", type=int, default=3)
    args = parser.parse_args()
    kit = args.kit or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..",
        "u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4-kit",
        "u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4-kit",
    )
    steps = load_steps(kit)
    lines = sum(len(s) for s in steps)
    print(f"practice window: {len(steps)} steps, {lines} candle lines")

    factories = [("hold", lambda: hold_decider), ("momentum", momentum_decider)]
    if os.path.exists(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                   "main.py")):
        factories.append(("bot (main.py)", bot_decider))

    for name, factory in factories:
        print(f"\n{name}: {fmt(run_decider(steps, factory()))}")
        for i, segment in enumerate(segments_of(steps, args.segments)):
            print(f"  segment {i + 1}/{args.segments} "
                  f"({len(segment)} steps, cold start): "
                  f"{fmt(run_decider(segment, factory()))}")


if __name__ == "__main__":
    main()
