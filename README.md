# Archipelago Perp Trend

Live long/short trend bot for the predicted-perps-week-01 race on
predicted.gg (BTC/ETH/SOL perpetuals, seven days, MPPM gamma=10 over UTC
daily splits).

Gamma=10 punishes a bad day far more than it rewards a good one, so the
book is built for steadiness, not heroics:

- **Signal** — 15m EMA8/32 margin for direction and strength, confirmed
  by 1h EMA12/48 and 4h EMA6/24 (Kraken closes). Margins under 0.10%
  read flat; a signal opposed by both slower frames reads flat.
- **Sizing** — volatility-targeted: full size in a calm 0.15%/15m tape,
  quarter size in a wild 0.60% tape. Basket weights BTC 50 / ETH 30 /
  SOL 20, gross exposure capped at 0.90x equity, every order sliced to
  at most 20% of equity (venue cap is 25%).
- **Daily frame** — UTC days are the scoring unit. At -0.8% on the day
  gross is cut to a third; at -1.5% the book flattens and halts until
  the next UTC day. At +1.2%/+2.0% on the day gross locks down to
  0.25x/0.10x to protect the green split.
- **Guards** — per-position stop at -2%, extreme hourly funding
  (over 0.05%/h paid by our side) shrinks the target to 40%, flips
  cross zero in two ticks, adds respect a 30-minute cooldown, and the
  book flattens 45 minutes before the deadline.

`bot.py` is the live trader (runs on our own infrastructure, state and
logs outside the repo, orders tagged `mf1.<commit8>.<n>`). `main.py` is
the sandbox entrypoint: it copies `PREDICTED.json` to `/output`.

## make.fun entry

Entered in [predicted-perps-week-01 on make.fun](https://make.fun/bounty/predicted-perps-week-01).

![make.fun bounty](https://make.fun/badge/predicted-perps-week-01.svg)
![rank](https://make.fun/badge/predicted-perps-week-01/ironic007/archipelago-perp-trend/rank.svg)
![reward](https://make.fun/badge/predicted-perps-week-01/ironic007/archipelago-perp-trend/reward.svg)
