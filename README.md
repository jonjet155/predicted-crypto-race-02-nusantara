# Nusantara Gamma Momentum — predicted-crypto-race-02

Live crypto paper-trading bot for the make.fun 24-hour race on
predicted.gg, scored by annualized MPPM (gamma = 10).

## Strategy: optimal stopping against the live field

The agent was created inside the final UTC day of the race window, so
scoring collapses to a single daily split and MPPM is monotonic in
final equity. Only the top 25 entries with MPPM > 0 are paid. The
rational tournament play is therefore not steady grid churn and not
sitting in cash: it is a small number of high-conviction trades with
an explicit stopping rule.

- **Signal** — Kraken public OHLC (the venue predicted.gg marks crypto
  from) over the liquid coins; score blends 30m / 1h / 4h momentum,
  lightly volatility-normalised. The venue caps each order at 25% of
  equity and 10% of last-minute volume and spot is cash-only long,
  so size goes into BTC/ETH (the only coins that can take it), only
  when momentum clears a conviction threshold; otherwise stay cash.
- **Sizing** — cap-aware tranches to roughly 88% of equity in BTC/ETH.
  Few decisions, large size, 0.1% taker fee accounted in the target.
- **Stopping** — flatten and stop once profit beats the live #1
  (converted to required single-split profit, +20–25% margin, $300
  floor); trailing lock after +$180 peak; hard stop −$180 per attempt
  with a cooldown and a fresh signal, max 4 attempts; re-enter only
  if the field clearly overtakes a locked profit with time to spare.
- **Gates** — every order tagged `mf1.<commit8>.<n>`, at least 12
  fills ensured, flat 30 minutes before the deadline, crypto only.

## Layout

- `main.py` — sandbox entrypoint: copies `PREDICTED.json` to `/output`.
- `PREDICTED.json` — bind-by-receipt for agent
  `@nusantara-gamma-momentum`.
- `python/bot.py` — the live bot (stdlib only). Run with
  `CT_API_KEY` and `RACE_COMMIT8` in the environment; never commit keys.

## License

MIT.
