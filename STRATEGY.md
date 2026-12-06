# Strategy

## The problem in one line

The score is the final BTC multiplied by one minus the worst drawdown
of the equity curve. Finishing at 1.05 BTC after a 10% drawdown scores
0.945, which loses to finishing at 1.01 with a 0.5% drawdown. Gains and
drawdown count the same, so this bot trades rarely, asks several
independent readings to agree before it buys, and leaves a position
that has stopped working instead of hoping it recovers.

Only long positions exist, and the three traded assets (ETH, SOL, RAY)
are quoted in BTC. When alts fall against BTC there is nothing to buy;
the right move is to sit in BTC, and the entry rules below do that.

## Why a second version

The first version of this bot compared an 8-candle exponential average
with a 48-candle one and bought when the spread passed 1.05%. On the
practice window it scored 1.023354. Looking at where it left money on
the table, two things stood out. It entered the window's third-day
rally late, because a 48-candle average needs 12 hours before its
first signal and the spread bar was high. And its single losing trade
came from RAY spiking on its own in the second segment while ETH and
SOL went nowhere; a lone move in the thinnest asset is exactly the
kind of signal that fades.

This version attacks both. The slow average is 32 candles, the
averages are bias-corrected so they are readable after 36 candles,
and the spread bar is 0.9%. In exchange for entering earlier, a buy
now has to pass a stack of confirmations that the first version did
not ask for, and position size grows in tranches as a trade proves
itself instead of being committed up front.

## Decision rules

For each asset the bot keeps bias-corrected exponential averages over
8, 32 and 48 candles, the spread between the first two, returns over
16 and 40 candles, a volatility estimate (an exponential average of
absolute one-candle returns), and its position state. On each candle
line it settles the pending order first, updates the readings, then
decides.

A buy requires every one of these at the same candle:

- the spread is above 0.9% and higher than it was four candles ago;
- the 16-candle return is above 1.2%;
- the 40-candle return is above -0.2%, which keeps the bot out of
  bounces inside a longer fall;
- the close is above the 48-candle trend average, and that average
  is higher than eight candles ago;
- at least two of the three assets show a positive spread right now,
  so the move has company.

Sizing starts at 42% of total holdings divided by a volatility scale
(the asset's volatility over a 0.22% reference, clamped between 0.75
and 1.6), so RAY is bought smaller than ETH. One asset may hold at
most 50% of holdings, and all positions plus pending buys at most
95%. A second tranche of 20% is added only when the close makes a
new high for the trade and the spread has strengthened by a further
0.4% since entry, at most twice, with four candles between tranches.

A position sells in full when any exit fires:

- the spread falls below -0.25%;
- the close drops a volatility-scaled trailing distance under the
  highest close since entry: eight times the typical candle move,
  clamped between 2.5% and 4.5%. The peak starts at the fill
  candle's higher of open and close, so a drop inside the first
  candle counts against the stop;
- the close falls 3.5% under the fill price;
- 32 candles pass without the close getting 0.2% above the fill
  price. A trend trade that has gone nowhere for eight hours is
  treated as wrong, not early.

After an exit, the asset waits 16 candles and must also see its
spread fall back under 0.2% before it can be bought again. That
re-arm rule means a failed signal has to reset before it can spend
money a second time.

Two guards sit around the rules. An entry with no filled trade ranks
below every entry that traded, so if nothing has filled by step 236
the bot buys 20% of the asset with the strongest spread and guards it
with a 0.8% trailing stop. And no fresh entries start after step
282, where five remaining candles cannot earn back the round-trip
fee. Holding a position into the closing sale costs the same fee as
selling, so late positions are simply left alone.

## Ledger mirror

The bot does not estimate its balance. It runs the same integer
ledger as the replay: pBTC amounts, value floored as
floor(qty * price / 10^12), the fee floored as floor(x * 9970 /
10000), a buy spending floor(holdings * pct / 100) with holdings
marked at the latest closes as of that line, a 100% sell closing the
position, and orders filling at the next step's opens in decision
order, with an order dropped when its asset skips a step.

One detail needs care. The replay fills every pending order at the
start of a step, before the first line, so when the bot answers the
ETH line its holdings already reflect SOL and RAY fills at opens it
has not seen yet. The bot bounds that unseen movement: holdings at
most 1% of pending notional higher, sell proceeds at most 2% lower.
It shrinks the buy percent until the spend clears the replay's
balance check under the worst bound. A buy the replay refused while
the bot had booked it would corrupt every later decision; a slightly
smaller buy costs almost nothing. On the practice window the replay
refuses zero orders from this bot.

## Parameters

| parameter | value | meaning |
|---|---|---|
| fast / slow / trend averages | 8 / 32 / 48 candles | 2 h, 8 h, 12 h readings |
| warm-up | 36 candles | bias-corrected averages are usable |
| entry spread | 0.9%, and rising | must clear 0.6% round-trip fees |
| momentum gates | 16-candle above 1.2%, 40-candle above -0.2% | strength now, no bear bounce |
| breadth | 2 of 3 assets positive | no lone-spike entries |
| first tranche | 42% before volatility scaling | per-asset cap 50%, total cap 95% |
| scale-in | +20% on a new high with a stronger spread | at most twice |
| exits | spread -0.25%, trailing 2.5-4.5%, hard stop 3.5%, 32-candle clock | |
| re-entry | 16-candle cooldown plus spread reset under 0.2% | |

## How the parameters were picked

The practice window has three regimes: two flat, choppy days and a
third day where ETH, SOL and RAY rose 9-12% against BTC. Tuning on
the full window alone would mostly reward catching day three, so
candidates were scored on many windows at once: the full window,
three cold-start segments of 96 steps, two halves, a mirrored window
(prices inverted, so the rally becomes a BTC-led selloff), the
reversed window, and block-bootstrap windows that resample 6-hour,
12-hour and 24-hour blocks with the three assets kept in sync.

Ideas that were tested and dropped along the way: an equity-level
stop that liquidates everything after a 1.8% fall from peak equity
(it exited mid-rally and missed the rebound), a profit lock that
tightens the trailing stop after a 3% gain (it sold normal dips and
paid fees to re-enter), pullback entries near the fast average (they
missed vertical moves), breakout entries above the 24-candle high
(no better than the spread signal), and partial exits on the
trailing stop (no measurable change). What survived was the
confirmation stack, the breadth gate, the 40-candle bear-bounce
filter, the re-arm rule, the time stop, and tranche sizing.

The chosen values sit on a plateau rather than a spike. Moving the
entry spread between 0.75% and 1.05%, the slow average between 28
and 40 candles, the base size between 26% and 38%, or the warm-up
between 30 and 44 candles keeps the practice score between 1.026
and 1.037 and the mirrored score at 0.9965 or better.

## Results on the practice window

| entry | score (BTC) | final BTC | worst drawdown | trades |
|---|---|---|---|---|
| this bot | 1.031257 | 1.047546 | 1.55% | 5 |
| first version | 1.023354 | 1.038055 | 1.42% | 5 |
| hold baseline | 1.000000 | 1.000000 | 0.00% | 0 |
| momentum baseline | 0.620892 | 0.787967 | 21.20% | 440 |

The bot enters the rally a few steps earlier than the first version,
holds larger positions in it through the scale-in tranches, and
finishes with more BTC at a similar drawdown. Cold-start segments
score 1.000000 (flat, no trades), 1.000000 (the breadth and
bear-bounce gates keep it out of the second segment's RAY spike),
and 1.032178 (the rally). The mirrored window scores 0.9965: the
only trade is the fallback, which is the point of the 40-candle
filter. Bootstrap windows: median 1.0105, 10th percentile 0.9784,
62% above 1.0 on 6-hour blocks; medians between 0.987 and 1.001 on
other block sizes and seeds, in line with the first version's
resampled behaviour while keeping the better rally capture.

## What can go wrong

- A fast, deep selloff inside one or two candles marks equity down
  before any exit can fill. Exits fill at the next open, so the loss
  is bounded by position size times the drop to that open, not by
  the trailing stop alone.
- A window of violent sideways swings can still whipsaw the spread
  across the entry bar. The confirmation stack, the re-arm rule and
  the time stop keep this to a few small losses, which is what the
  bootstrap 10th percentile shows.
- The first 36 candles (nine hours) produce no signals. A trend that
  starts and ends inside that span is missed. The fallback still
  guarantees one filled trade.
- The final window is recorded after entries close. Nothing here is
  fitted to its prices; the parameters come from regime consistency
  across the practice window and resampled variants of it.
