# Polar Night SOL Hourly Sprint — momentum rotation bot

[![make.fun competition](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242.svg)](https://make.fun/competitions/u-gentle-badger-68-polar-night-sol-c2a96242)
[![rank](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242/muskabc/u-gentle-badger-68-polar-night-sol-c2a96242/rank.svg)](https://make.fun/competitions/u-gentle-badger-68-polar-night-sol-c2a96242)
[![reward](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242/muskabc/u-gentle-badger-68-polar-night-sol-c2a96242/reward.svg)](https://make.fun/competitions/u-gentle-badger-68-polar-night-sol-c2a96242)

A trading bot for the make.fun `agent-fun/bars-replay/v1` hourly Solana bars
competition (FARTCOIN / JITOSOL / POPCAT / RAY / SOL / WETH / WIF, three
unknown days, ranked by net PnL against buy-and-hold, guardrails: at least
8 trades, maximum drawdown at most 25%, single-name weight at most 25%).

## Strategy

Cross-sectional momentum rotation with risk brakes:

- **Score** each symbol every 12 bars by a weighted blend of 12h / 24h / 48h
  log returns, minus a penalty proportional to its recent hourly
  volatility, so a calm climber outranks a jumpy one with the same return.
- **Hold** only positive-scoring names, sized by rank (25% / 25% / 22% /
  18% of equity, inside the 25% cap), and only trade when the gap to the
  target exceeds a 5% band, which keeps turnover — and the 10 bps fee plus
  5 bps slippage — low.
- **Trend gate:** when the basket's median 12h return is negative, targets
  shrink; in a clear basket downtrend only the two strongest names are
  held, small, and the rest sits in cash. That is where buy-and-hold loses
  most, and where this bot tries to beat it.
- **Stops:** a position down 8% from its cost exits in full and sits out
  18 bars before it can be bought again.
- **Drawdown brake:** at 8% equity drawdown all targets halve; at 13% the
  bot goes to cash until the drawdown recovers to 6%, keeping the 25%
  guardrail far away.
- With no warm-up history, the bot starts from a diversified 12%-per-name
  basket and rotates as soon as enough bars exist to score. A late
  low-band rebalance pass guarantees the 8-trade minimum in quiet windows.

Parameters are round numbers picked for robustness across regimes rather
than fitted to the dev window. The bot is deterministic: no clock, no
network, no randomness — the same bars always produce the same orders.

## Run

The harness speaks the bars-replay line protocol on stdin/stdout:

```sh
python3 -P -s main.py
```

`vendor/makefun_bars.py` is the make.fun Python SDK shim, vendored as the
kit instructs; all strategy code is in `main.py`. Grade locally with the
competition kit:

```sh
node cli/makefun.mjs grade-local --kit . --bot <this repository> --driver docker
```

## License

MIT — see `LICENSE`.
