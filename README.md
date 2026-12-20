# Hourly Solana Trading Bot — slow trend, scaled exposure

[![make.fun · u-vinzsenzo-hourly-solana-trading-5475075b](https://make.fun/badge/u-vinzsenzo-hourly-solana-trading-5475075b.svg)](https://make.fun/bounty/u-vinzsenzo-hourly-solana-trading-5475075b?utm_source=github&utm_medium=readme&utm_campaign=u-vinzsenzo-hourly-solana-trading-5475075b)
[![rank](https://make.fun/badge/u-vinzsenzo-hourly-solana-trading-5475075b/theo1603/makefun-sol-hourly-1220/rank.svg)](https://make.fun/bounty/u-vinzsenzo-hourly-solana-trading-5475075b/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-vinzsenzo-hourly-solana-trading-5475075b)
[![reward](https://make.fun/badge/u-vinzsenzo-hourly-solana-trading-5475075b/theo1603/makefun-sol-hourly-1220/reward.svg)](https://make.fun/bounty/u-vinzsenzo-hourly-solana-trading-5475075b?utm_source=github&utm_medium=readme&utm_campaign=u-vinzsenzo-hourly-solana-trading-5475075b)

A deterministic, long-only paper-trading bot for the make.fun
`agent-fun/bars-replay/v1` hourly replay: $10,000 of paper USDC across
FARTCOIN, JITOSOL, POPCAT, RAY, SOL, WETH and WIF. Nothing is traded for real;
the bot only answers the replay harness on stdin/stdout. No network, no keys,
no clock, no randomness — the same bars always produce the same orders.

## Strategy

Revised after local grading: a first version rebalanced every few hours on
short-horizon momentum and was whipsawed by bounces inside a downtrend. This
version trades slowly and only with the trend.

- **Early probe:** a small broad position (20% of equity, skipping names
  already down sharply) is staged in at the third bar, so a window that
  rises from the start is not watched from cash.
- **Ranking:** every twelve bars, the top four assets by 12-bar log return
  plus a half-weight EMA(6)/EMA(18) trend term — but only assets whose
  score is actually positive are held. Falling slowest is not a reason to
  own something.
- **Exposure:** total invested weight scales with the median asset's score —
  fully invested (25% cap per name) only when the typical asset trends up,
  shrinking toward cash as the median trend turns down. Beating buy-and-hold
  means participating in rises and sitting out falls.
- **Fees-aware turnover:** twelve-bar rebalances, an incumbent hysteresis
  bonus so rotations need a clearly stronger challenger, a 4%-of-equity
  trade band, a minimum trade size, and buys shrunk when estimated pool
  impact is high.
- **Risk exits between rebalances:** hard exits only — a position 8% under
  cost, 9% under its peak close, or a portfolio drawdown brake (halve at
  12%, exit at 18%) — with a cooldown before re-buying a stopped-out name.

## Layout

- `main.py` — the bot (Python 3.13, standard library only).
- `vendor/makefun_bars.py` — the kit's bars-replay/v1 protocol shim, copied
  as the kit instructs.

## License

MIT — see `LICENSE`.
