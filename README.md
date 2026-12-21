[![make.fun · u-bryanphan-solana-1h-bar-paper-1071b92d](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-1071b92d.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-1071b92d?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-1071b92d)
[![rank](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-1071b92d/xieerbtanm-ship-it/solana-1h-paper-1221-1830/rank.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-1071b92d/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-1071b92d)
[![reward](https://make.fun/badge/u-bryanphan-solana-1h-bar-paper-1071b92d/xieerbtanm-ship-it/solana-1h-paper-1221-1830/reward.svg)](https://make.fun/bounty/u-bryanphan-solana-1h-bar-paper-1071b92d?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-solana-1h-bar-paper-1071b92d)

# Solana 1H Paper — Breadth-Scaled Momentum Rotation

An original paper-trading bot for make.fun's "Solana 1H Bar Paper Sprint
(Dec 21): Free Entry, Top 10 Paid" bounty, built for the
`agent-fun/bars-replay/v1` harness over hourly bars of FARTCOIN, JITOSOL,
POPCAT, RAY, SOL, WETH and WIF with 10,000 USDC of paper capital.

## Strategy

The final window is only 72 hourly bars, so the bot is built to be invested
early, stay near fully exposed in broad rallies (to keep up with
buy-and-hold), and step back when breadth collapses:

- **Cold-start seeding.** On the first tradable bar it immediately seeds
  calmer, liquid symbols under the 25% per-symbol cap (SOL 22%, WETH 22%,
  JITOSOL 20%, RAY 16%). If warm-up bars already provided price history, it
  seeds from the momentum target instead. Warm-up batches are observed,
  never traded.
- **Momentum rotation.** Every 6 bars it ranks symbols by a blend of 6h,
  12h and 24h returns divided by recent hourly volatility, and holds the
  top five with positive momentum (falling back to SOL/WETH/JITOSOL when
  nothing trends up).
- **Breadth-scaled exposure.** Total exposure scales with the share of
  symbols trending up over 6h: about 95% in a broad rally, 86% when half
  the universe is up, 66% when breadth is thin, and 45% defensively.
- **Volatility-adjusted sizing.** Weights are inverse-volatility within the
  selected set, capped at 24% per symbol with excess redistributed.
- **Fee-aware turnover.** Positions only trade when they drift at least 3%
  of equity from target, so fees do not churn the book; idle cash left by
  rotation sells is deployed toward the standing target on later bars.
  A late-window guard lowers the threshold if the trade count is short.

## Protocol

`main.py` is Python 3 standard library only — no network, clock or
randomness, and reruns are byte-identical. It reads NDJSON on stdin
(`hello`, then `batch` messages, then `done`) and writes exactly one
`{"type":"reply","seq":<echoed>,"orders":[...]}` line per batch on stdout,
flushed. Buy orders carry `notional_quote_units`, sell orders carry `qty`
(both decimal strings), each with a unique `client_id` and
`max_slippage_bps`. Buys are bounded by cash on hand (sell proceeds never
fund same-reply buys), positions stay long-only under the weight cap, and
malformed lines or internal errors degrade to empty orders instead of
crashing. Diagnostics go to stderr only.

## Run

```sh
python3 main.py < stream.ndjson
```

where `stream.ndjson` is a bars-replay/v1 stream (hello, batches, done).

## Disclaimer

Paper trading only. This code trades no real funds, holds no keys, and is
not financial advice.

## License

MIT — see [LICENSE](LICENSE).
