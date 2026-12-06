# BTC Ledger bot, second version (agent-fun/btc-ledger/v1).
#
# The bot trades ETH, SOL and RAY against BTC on 15-minute candles. It can
# only go long, every fill pays 0.3%, and the score is the final BTC
# multiplied by one minus the worst drawdown of the equity curve. That
# scoring shape drives every choice below: a gain that arrives with a deep
# dip in the middle is worth less than the same gain reached smoothly, so
# the bot buys strength only when several independent readings agree, sizes
# positions by volatility, adds to a position only after it has already
# moved in its favour, and leaves when the trend, the clock, or a
# volatility-scaled trailing stop says the trade has stopped working.
#
# What changed from the first version, and why:
#
#   - Faster trend pair. The first bot compared an 8-candle average with a
#     48-candle one and waited for a 1.05% spread. It entered the practice
#     window's rally late and captured only part of it. This version pairs
#     the 8-candle average with a 32-candle one, uses bias-corrected
#     averages so the readings are usable after 36 candles instead of 48,
#     and lowers the spread bar to 0.9%. The earlier entry is paid for by
#     the stricter confirmations listed next, not by hope.
#   - Confirmations before any buy. A buy needs all of: the spread above
#     0.9% and still rising versus four candles ago; a 16-candle return
#     above 1.2%; a 40-candle return no worse than -0.2%, which keeps the
#     bot out of bear-market bounces; the close above a rising 48-candle
#     trend average; and breadth, meaning at least two of the three assets
#     show a positive spread at the same time. A lone spike in one thin
#     asset, the trade that hurt the first bot most, fails the breadth
#     test and is skipped.
#   - Bigger, calmer sizing. The first tranche is 42% of holdings before
#     volatility scaling (the scale divides by recent absolute returns, so
#     RAY is bought smaller than ETH). One asset may reach 50% of holdings
#     and all positions together 95%. A second tranche of 20% is added
#     only when the close makes a new high for the trade and the spread
#     has strengthened by another 0.4%, at most twice per position. Size
#     therefore grows into a confirmed move instead of being committed at
#     the first signal.
#   - Exits with a clock and a memory. A position closes when the spread
#     falls below -0.25%, when the close drops a volatility-scaled
#     trailing distance under its peak (eight times the typical candle
#     move, clamped between 2.5% and 4.5%), when it falls 3.5% under the fill
#     price, or when 32 candles pass without the close getting 0.2% above
#     the fill price. After any exit the asset must see its spread fall
#     back under 0.2% before it can be bought again, and 16 candles of
#     cooldown apply on top. That re-arm rule stops the bot from chasing
#     the same failed signal twice.
#
# Two guards carry over from the first version. An entry with no filled
# trade ranks below every entry that traded, so if nothing has filled by
# step 236 the bot buys 20% of the asset with the strongest spread and
# guards it with a tight 0.8% trailing stop. And no fresh entries start
# after step 282, where the round-trip fee cannot be earned back.
#
# The bot keeps an exact integer mirror of the harness ledger: pBTC
# amounts, fills at the next candle's open, the 30 bps fee floored the
# same way, order sizes taken from total holdings at the decision line,
# and the same rejection cases (a skipped candle, an unaffordable buy, a
# sell with nothing behind it). One subtlety matters: the replay fills
# every pending order at the start of a step, so when this bot answers
# the ETH line its holdings already include SOL and RAY fills at opens it
# has not seen. It bounds that unseen movement (the fee plus a small open
# gap) and shrinks a buy until the spend clears the replay's balance
# check under the worst bound. A buy the replay rejected while the bot
# booked it would poison every later decision; a slightly smaller buy
# costs almost nothing.
#
# Protocol: one JSON candle line in, one JSON decision line out, flushed,
# until stdin closes. A line that cannot be read is answered with a hold.
# Standard library only, no files, no clock, no network, deterministic.

import json
import sys

STEP_MS = 15 * 60_000
PBTC = 10 ** 12
START = PBTC
HOLD = {"action": "hold"}
UNIVERSE = ("ETH", "SOL", "RAY")

# Trend readings.
FAST = 8            # fast average span, candles (2 hours)
SLOW = 32           # slow average span, candles (8 hours)
TREND = 48          # trend average span, candles (12 hours)
WARM = 36           # candles required before spread signals count
THETA = 0.009       # entry spread: fast/slow average minus one
MOM_N = 16          # short momentum lookback, candles
MOM_MIN = 0.012     # entry: return over MOM_N above this
LONG_N = 40         # long momentum lookback, candles
LONG_MIN = -0.002   # entry: return over LONG_N above this
SLOPE_N = 8         # trend average must be higher than this many ago
MIN_BREADTH = 2     # assets with a positive spread, including this one

# Sizing.
BASE_PCT = 42       # first tranche before volatility scaling
ADD_PCT = 20        # scale-in tranche
MAX_ADDS = 2
ADD_SPREAD = 0.004  # spread must beat the entry spread by this to add
ADD_GAP = 4         # candles between tranches
MAX_PER = 0.50      # one asset, share of holdings
MAX_EXP = 0.95      # all positions plus pending buys, share of holdings
VOL_REF = 0.0022    # typical mean absolute 15-minute return
VOL_CLAMP = (0.75, 1.6)

# Exits.
EXIT_BAND = 0.0025  # sell when the spread falls below minus this
TRAIL_K = 8.0       # trailing stop: this many typical candle moves
TRAIL_MIN = 0.025
TRAIL_MAX = 0.045
HARD_STOP = 0.035   # sell this far under the fill price
TIME_STOP = 32      # candles allowed to get TIME_GAIN above the fill
TIME_GAIN = 0.002
COOLDOWN = 16       # candles after an exit before re-entry
REARM = 0.002       # spread must fall under this to re-arm an asset

# Guards.
FALLBACK_STEP = 236
FALLBACK_TRAIL = 0.008
LAST_ENTRY = 282


def _value(qty, price):
    return qty * price // PBTC


def _after_fee(x):
    return x * 9970 // 10000


class AssetState:
    __slots__ = (
        "qty", "pending", "peak", "entry_ref", "entry_spread", "entry_at",
        "adds", "last_add_at", "exit_at", "count", "fallback", "armed",
        "raw_f", "raw_s", "raw_t", "vol", "prev_close", "closes",
        "spreads", "trends",
    )

    def __init__(self):
        self.qty = 0
        self.pending = None        # (side, amount, decided_t)
        self.peak = 0              # highest close since entry
        self.entry_ref = 0         # fill open of the first tranche
        self.entry_spread = 0.0
        self.entry_at = -10 ** 9   # candle count at the first fill
        self.adds = 0
        self.last_add_at = -10 ** 9
        self.exit_at = -10 ** 9
        self.count = 0             # candles seen, current one included
        self.fallback = False
        self.armed = True
        self.raw_f = 0.0           # uncorrected exponential sums
        self.raw_s = 0.0
        self.raw_t = 0.0
        self.vol = 0.0             # average of absolute one-candle returns
        self.prev_close = 0
        self.closes = []
        self.spreads = []
        self.trends = []


class Bot:
    """One decision per candle. decide(cd) takes a candle dict with keys
    asset, t, o, h, l, c (integer pBTC prices) and returns a decision
    dict ready to serialise."""

    def __init__(self):
        self.btc = START
        self.assets = {}
        self.latest = {}
        self.filled = 0
        self.step_index = -1
        self._last_t = None

    # -- ledger mirror -------------------------------------------------

    def _state(self, asset):
        st = self.assets.get(asset)
        if st is None:
            st = self.assets[asset] = AssetState()
        return st

    def equity(self):
        total = self.btc
        for asset, st in self.assets.items():
            if st.qty > 0:
                total += _value(st.qty, self.latest[asset])
        return total

    def _settle(self, st, cd):
        """Apply the pending order at this candle, the way the replay does
        at the start of a step: fill at this open when this is the very
        next step, drop the order when the asset skipped a step."""
        pend = st.pending
        if pend is None:
            return
        st.pending = None
        side, amount, decided_t = pend
        if cd["t"] != decided_t + STEP_MS:
            return
        if side == "buy":
            qty = _after_fee(amount) * PBTC // cd["o"]
            if qty == 0:
                return
            self.btc -= amount
            if st.qty == 0:
                st.peak = max(cd["o"], cd["c"])
                st.entry_ref = cd["o"]
                st.entry_at = st.count
            st.qty += qty
            self.filled += 1
        else:
            self.btc += _after_fee(_value(amount, cd["o"]))
            st.qty -= amount
            self.filled += 1
            if st.qty <= 0:
                st.qty = 0
                st.fallback = False
                st.adds = 0

    def _committed(self):
        """Value already committed to the market: open positions at their
        latest closes plus the spends of buys still waiting to fill."""
        held = sum(_value(st.qty, self.latest[a])
                   for a, st in self.assets.items() if st.qty > 0)
        pending = sum(st.pending[1] for st in self.assets.values()
                      if st.pending is not None and st.pending[0] == "buy")
        return held + pending

    # -- indicators ----------------------------------------------------

    def _update(self, st, cd):
        close = float(cd["c"])
        for span, attr in ((FAST, "raw_f"), (SLOW, "raw_s"), (TREND, "raw_t")):
            k = 2.0 / (span + 1)
            setattr(st, attr, getattr(st, attr) * (1.0 - k) + close * k)
        if st.prev_close > 0:
            move = abs(close / st.prev_close - 1.0)
            if st.vol == 0.0:
                st.vol = move
            else:
                st.vol += (2.0 / 33.0) * (move - st.vol)
        st.prev_close = cd["c"]
        st.count += 1
        st.closes.append(cd["c"])
        if len(st.closes) > 64:
            st.closes.pop(0)
        spread = self._spread(st)
        st.spreads.append(spread if spread is not None else 0.0)
        if len(st.spreads) > 8:
            st.spreads.pop(0)
        if spread is not None and spread < REARM:
            st.armed = True
        st.trends.append(self._average(st, "raw_t", TREND))
        if len(st.trends) > 16:
            st.trends.pop(0)

    def _average(self, st, attr, span):
        """Bias-corrected exponential average: the raw sum divided by the
        weight actually accumulated, so early readings are not dragged
        toward zero."""
        k = 2.0 / (span + 1)
        weight = 1.0 - (1.0 - k) ** st.count
        return getattr(st, attr) / weight if weight > 0 else 0.0

    def _spread(self, st):
        if st.count < WARM:
            return None
        slow = self._average(st, "raw_s", SLOW)
        if slow <= 0:
            return None
        return self._average(st, "raw_f", FAST) / slow - 1.0

    def _return_over(self, st, n):
        if len(st.closes) <= n:
            return None
        return st.closes[-1] / st.closes[-1 - n] - 1.0

    def _breadth(self):
        count = 0
        for name in UNIVERSE:
            st = self.assets.get(name)
            if st is None:
                continue
            spread = self._spread(st)
            if spread is not None and spread > 0:
                count += 1
        return count

    def _trail(self, st):
        if st.fallback:
            return FALLBACK_TRAIL
        if st.vol <= 0:
            return TRAIL_MIN
        return min(TRAIL_MAX, max(TRAIL_MIN, TRAIL_K * st.vol))

    # -- decisions -----------------------------------------------------

    def decide(self, cd):
        asset, t = cd["asset"], cd["t"]
        if t != self._last_t:
            self._last_t = t
            self.step_index += 1
        st = self._state(asset)
        self._settle(st, cd)
        self.latest[asset] = cd["c"]
        self._update(st, cd)
        if st.qty > 0 and cd["c"] > st.peak:
            st.peak = cd["c"]
        equity = self.equity()
        if st.qty > 0:
            return self._hold_or_exit(st, cd, equity)
        return self._enter_or_hold(st, cd, equity)

    def _sell_all(self, st, cd, equity):
        # A sell of 100% asks for the whole of holdings in this asset;
        # holdings cover the position, so the replay closes it.
        qty = equity * PBTC // cd["c"] if cd["c"] > 0 else 0
        if qty == 0:
            return HOLD
        st.pending = ("sell", st.qty if qty >= st.qty else qty, cd["t"])
        st.exit_at = st.count
        st.armed = False
        return {"action": "sell", "pct": 100}

    def _hold_or_exit(self, st, cd, equity):
        close = cd["c"]
        stopped = st.peak > 0 and close <= st.peak * (1.0 - self._trail(st))
        hard = st.entry_ref > 0 and close <= st.entry_ref * (1.0 - HARD_STOP)
        spread = self._spread(st)
        faded = spread is not None and spread < -EXIT_BAND
        timed_out = (
            st.count - st.entry_at >= TIME_STOP
            and st.entry_ref > 0
            and close <= st.entry_ref * (1.0 + TIME_GAIN)
        )
        if stopped or hard or faded or timed_out:
            return self._sell_all(st, cd, equity)
        # Scale in only on proof: a new high for the trade, a spread
        # stronger than the one that justified entering, and room under
        # the per-asset cap.
        if (
            not st.fallback
            and st.adds < MAX_ADDS
            and st.count - st.last_add_at >= ADD_GAP
            and self.step_index < LAST_ENTRY
            and spread is not None
            and close >= st.peak
            and spread >= st.entry_spread + ADD_SPREAD
        ):
            held_share = _value(st.qty, close) / equity if equity > 0 else 1.0
            if held_share < MAX_PER:
                return self._buy(st, cd, equity, ADD_PCT, add=True)
        return HOLD

    def _enter_or_hold(self, st, cd, equity):
        if self.step_index >= LAST_ENTRY:
            return HOLD
        if st.count - st.exit_at <= COOLDOWN:
            return HOLD
        if not st.armed:
            return HOLD
        forced = (
            self.filled == 0
            and self.step_index >= FALLBACK_STEP
            and self._strongest(cd["asset"])
        )
        spread = self._spread(st)
        if not forced:
            if spread is None or spread <= THETA:
                return HOLD
            if len(st.spreads) < 5 or st.spreads[-1] <= st.spreads[-5]:
                return HOLD
            mom = self._return_over(st, MOM_N)
            if mom is None or mom <= MOM_MIN:
                return HOLD
            longer = self._return_over(st, LONG_N)
            if longer is None or longer <= LONG_MIN:
                return HOLD
            if cd["c"] <= self._average(st, "raw_t", TREND):
                return HOLD
            if len(st.trends) < SLOPE_N + 1 or st.trends[-1] <= st.trends[-1 - SLOPE_N]:
                return HOLD
            if self._breadth() < MIN_BREADTH:
                return HOLD
        pct = 20 if forced else self._size(st)
        return self._buy(st, cd, equity, pct, forced=forced, spread=spread)

    def _size(self, st):
        if st.vol <= 0:
            return BASE_PCT
        lo, hi = VOL_CLAMP
        scale = min(hi, max(lo, st.vol / VOL_REF))
        return max(20, min(50, round(BASE_PCT / scale)))

    def _buy(self, st, cd, equity, pct, forced=False, add=False, spread=None):
        if equity <= 0 or self._committed() / equity >= MAX_EXP:
            return HOLD
        # Bound the fills this bot cannot see yet (see the header note):
        # pending orders from the last step settle at this step's opens,
        # some of them after this line in the step order. Assume holdings
        # come in 1% of pending notional higher and sell proceeds 2%
        # lower, and shrink the buy until it still clears.
        pend_buy = 0
        pend_sell_val = 0
        waiting = 0
        for name, other in self.assets.items():
            if other.pending is None:
                continue
            side, amount, decided_t = other.pending
            if decided_t == cd["t"]:
                if side == "buy":
                    waiting += amount
            elif side == "buy":
                pend_buy += amount
            else:
                pend_sell_val += _value(amount, self.latest[name])
        equity_hi = equity + (pend_buy + pend_sell_val) * 10 // 1000
        btc_lo = self.btc - pend_buy + pend_sell_val * 980 // 1000
        room = btc_lo - waiting
        if room <= 0:
            return HOLD
        max_pct = room * 100 // equity_hi if equity_hi > 0 else 0
        if pct > max_pct:
            pct = max_pct
        cap_room = int(equity * MAX_EXP) - self._committed()
        if cap_room <= 0:
            return HOLD
        if pct > cap_room * 100 // equity:
            pct = cap_room * 100 // equity
        per_room = int(equity * MAX_PER) - (
            _value(st.qty, self.latest[cd["asset"]]) if st.qty > 0 else 0
        ) - (st.pending[1] if st.pending and st.pending[0] == "buy" else 0)
        if per_room <= 0:
            return HOLD
        if pct > per_room * 100 // equity:
            pct = per_room * 100 // equity
        if pct < 20:
            return HOLD
        spend = equity * pct // 100
        if spend <= 0:
            return HOLD
        st.pending = ("buy", spend, cd["t"])
        if add:
            st.adds += 1
            st.last_add_at = st.count
        else:
            st.fallback = forced
            st.entry_spread = spread if spread is not None else 0.0
            st.last_add_at = st.count
        return {"action": "buy", "pct": pct}

    def _strongest(self, asset):
        """The asset with the best current spread; ties go to the earlier
        asset in ETH, SOL, RAY order so exactly one fallback buy fires."""
        best_asset, best_spread = None, None
        for name in UNIVERSE:
            st = self.assets.get(name)
            if st is None:
                continue
            spread = self._spread(st)
            if spread is not None and (best_spread is None or spread > best_spread):
                best_asset, best_spread = name, spread
        return best_asset == asset


# -- protocol shell ----------------------------------------------------


def parse_candle(line):
    """One harness line as a candle dict, or None when unreadable."""
    try:
        raw = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(raw, dict):
        return None
    asset, t = raw.get("asset"), raw.get("t")
    if not isinstance(asset, str) or type(t) is not int:
        return None
    candle = {"asset": asset, "t": t}
    for key, short in (("open", "o"), ("high", "h"), ("low", "l"), ("close", "c")):
        value = raw.get(key)
        if not (isinstance(value, str) and value.isascii() and value.isdigit()
                and len(value) <= 20):
            return None
        candle[short] = int(value)
    if candle["o"] <= 0 or candle["c"] <= 0:
        return None
    return candle


def main():
    bot = Bot()
    source = sys.stdin.buffer
    out = sys.stdout
    while True:
        raw_line = source.readline()
        if not raw_line:
            return
        line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
        candle = parse_candle(line)
        decision = bot.decide(candle) if candle is not None else HOLD
        out.write(json.dumps(decision, separators=(",", ":")) + "\n")
        out.flush()


if __name__ == "__main__":
    main()
