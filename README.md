# BTC Ledger trend bot, second version

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![make.fun · u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![rank](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/khaliefk/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4-r2/rank.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/leaderboard)
[![reward](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/khaliefk/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4-r2/reward.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)

A long-only trend-following bot for the make.fun
[BTC Ledger bounty](https://make.fun/c/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4).
It starts with 1 BTC of paper money, trades ETH, SOL and RAY against
BTC on 15-minute candles, pays 0.3% per fill, and is scored on final
BTC times one minus its worst drawdown. Nothing trades for real.

This is the second version of the bot. The first one waited for an
8-candle average to rise 1.05% above a 48-candle average, entered
the practice window's rally late, and lost a little on a RAY spike
that no other asset confirmed. This version reads a faster 32-candle
average with bias correction, so signals are usable after 36 candles
instead of 48, and it buys only when a stack of readings agree: the
spread above 0.9% and still rising, a 16-candle return above 1.2%,
a 40-candle return that rules out bear-market bounces, a rising
48-candle trend average under the price, and at least two of the
three assets trending up at once.

Position size starts at 42% of holdings scaled down by volatility,
so RAY is bought smaller than ETH, and grows by 20% tranches only
when a trade makes a new high with a stronger spread. A position
closes when the spread turns negative, when the close falls a
volatility-scaled trailing distance under its peak, when it drops
3.5% under the fill price, or when 32 candles pass without progress.
After an exit, the asset's spread must reset under 0.2% before it
can be bought again. If no trade has filled by step 236 of 288, the
bot buys 20% of the strongest asset with a tight stop, because an
entry with no filled trade ranks below every entry that traded. The
full reasoning and test results are in [STRATEGY.md](STRATEGY.md).

The bot mirrors the harness ledger in exact integer arithmetic
(fills at the next candle's open, 30 bps fee, percent of total
holdings, the same refusal cases), so its balance view matches the
replay. Buy sizes respect a conservative bound for fills at opens
it has not seen yet, which keeps the replay from refusing a buy the
bot has booked.

## Run it

Python 3.13, standard library only, no network:

```sh
python3 -P -s main.py
```

It reads one JSON candle per line on stdin and writes one JSON
decision per line on stdout, flushed, until stdin closes. A line it
cannot read gets `{"action":"hold"}`.

Backtest on the kit's practice window (288 steps, 2026-12-01 to
2026-12-04):

```sh
python3 backtest.py
```

`backtest.py` replays the harness engine and prints this bot next
to the kit's hold and momentum baselines, for the full window and
for three cold-start segments. Its numbers match `grade-local` to
the pBTC.

## Practice window results

| entry | score (BTC) | final BTC | worst drawdown | trades | fees (BTC) |
|---|---|---|---|---|---|
| this bot | 1.031257 | 1.047546 | 1.55% | 5 | 0.006985 |
| first version | 1.023354 | 1.038055 | 1.42% | 5 | 0.006395 |
| hold baseline | 1.000000 | 1.000000 | 0.00% | 0 | 0 |
| momentum baseline | 0.620892 | 0.787967 | 21.20% | 440 | 0.232408 |

Score is final BTC times one minus the worst drawdown. The hold
baseline scores 1.0 but ranks below every entry that traded. The
momentum baseline buys every up candle and sells every down candle;
440 trades cost it 0.23 BTC in fees. This bot traded five times,
entered the third-day rally earlier than the first version, sized
into it through scale-in tranches, and finished with more BTC at a
similar drawdown.

Cold-start segment scores (96 steps each): 1.000000, 1.000000,
1.032178. The gates keep the bot out of the first two segments
entirely, including the second segment's lone RAY spike that cost
the first version money. The final window is recorded after entries
close, so these numbers only show the bot behaves as designed; they
are not a promise about the final score.

## Files

- `main.py`: the bot. The grader runs `python3 -P -s /bot/main.py`.
- `backtest.py`: local replica of the harness engine and scorer.
- `STRATEGY.md`: how the bot decides, and how the parameters were picked.
- `LICENSE`: MIT.
