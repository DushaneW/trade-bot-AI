# Risk layer

The rules in `quorum/risk.py` and the engine's breakers run after every analyst, model and trader, and none of
them can override them. This page lists what can go wrong, which rule covers it, and the test that proves it.

## Failure modes

Probability is a rough guide for an always-on bot on one exchange; impact is on the traders' capital.

| Failure | Likelihood | Impact | Covered by | Test |
| --- | --- | --- | --- | --- |
| Market crash or flash spike | high, yearly | large | stop losses, backup stop on the exchange, shock lockout, tail-loss budget | `test_hard_limits.py`, `test_engine.py` |
| All markets fall together | high in panics | large | correlation limit, stress term with every correlation at 1 | `test_tail_loss_is_at_least_the_correlation_one_stress` |
| Fat-tailed moves a Gaussian misses | certain | medium | expected shortfall from historical simulation, not VaR | `test_tail_loss_sees_fat_tails_that_a_gaussian_would_miss` |
| Volatility jumps while sizes stay | high | medium | volatility targeting (0.25x to 1.25x) | `test_volatility_targeting` |
| A losing run | certain | medium | daily, weekly and drawdown limits, form and Kelly sizing | `test_risk.py`, `test_hard_limits.py` |
| Bug places orders in a loop | low | large | more than 30 orders a minute trips the kill switch | `test_a_burst_of_orders_trips_the_kill_switch` |
| Exchange or network down | medium | medium | 5 failed orders in five minutes trip the kill switch; stale-price warning | `test_repeated_order_failures_trip_the_kill_switch` |
| Connection drops after an order is sent | low | large (double position) | client order ids, lookup before any resend | `test_execution.py` |
| Books disagree with the exchange | low | large | reconciliation every five minutes pauses that market | `test_books_claiming_more_than_the_exchange_holds_pause_that_market` |
| Partial fill | medium | small | books record the filled quantity, not the requested one | `test_execution.py`, connector code |
| Computer asleep with open positions | high | large | stop orders resting on the exchange | `test_engine.py` |
| Leverage on forex | low | large | gross exposure capped at equity | `test_total_exposure_cannot_exceed_equity` |
| Strategy fitted to noise | high | large | backtest audit, walk-forward with embargo, deflated Sharpe, Kelly from the lower bound | `test_backtest.py`, `test_stats.py` |

## Rules

| Rule | Where | Value |
| --- | --- | --- |
| No new entries in a shock regime | `RiskManager.review` | see [market-state.md](market-state.md) |
| Size × median σ / current σ | `vol_scale` | clipped to 0.25..1.25 |
| max(ES 97.5%, correlation-1 stress of 3σ) over 60 bars ≤ daily loss limit | `tail_loss`, `tail_room` | ES from 500 bars of joint returns, scaled by √60 |
| Daily / weekly loss, drawdown | `RiskManager.check_bot` | per risk profile |
| Gross exposure ≤ equity | `RiskManager.review` | `max_gross_pct` = 1.0 |
| Orders per minute | `Engine._circuit_breaker` | 30 |
| Failed orders per five minutes | `Engine._circuit_breaker` | 5 |
| Books vs exchange | `Engine.reconcile` | 2% tolerance for fees taken in the coin |

The √60 scaling assumes independent bars and understates a crash that trends for an hour; the stress term is
there for that case.

## After a trip

The kill switch stops new orders. Exits and the stops resting on the exchange keep working. The Chair says what
tripped it, Telegram and Discord get a message, and the top bar shows *Resume trading*. Nothing restarts by itself.
