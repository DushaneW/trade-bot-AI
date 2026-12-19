# Changelog

What changed for the people running Quorum. Newest first.

## Unreleased

### Changed

- **Real money only.** No simulated market, no testnet and no paper or practice accounts: setup asks for live
  keys, Alpaca and OANDA connect to their live APIs, and IBKR refuses a gateway logged in to a paper account. An
  account saved on the simulator or a testnet by an older version is skipped at start, with its traders.
- The backtest audit's best verdict is *cleared for a small trial* instead of *cleared for testnet*.

### New

- **Twenty more crypto exchanges:** Bybit EU, Gate EU, OKX EEA, OKX US, Coinbase Exchange, WhiteBIT, Bitrue,
  BigONE, Poloniex, XT.com, Upbit, BtcTurk, Bitso, CEX.IO, One Trading, Bit2Me, HollaEx, DigiFinex, Tokocrypto
  and Luno. Setup asks for a passphrase exactly where the exchange needs one.
- **Market intelligence** replaces the Markets page: per market a price chart, its state (volatility, memory,
  drift, jumps), the council's vote and every analyst's latest call, strongest first. A call lights up when the
  analyst changes its mind.
- **Terminal:** live candles in any timeframe the exchange serves, a footprint per bar built from the exchange's
  own trade feed (bid and ask volume at each level, point of control, 3:1 imbalances), volume and delta under
  the chart, the order book as a ladder, and the team's fills, entries and stops drawn on the chart.
- **Charts you can read.** Equity and backtest charts fill under the line, draw themselves in once, mark the
  latest value and show the value and time under the cursor. Prices and figures flash green or red as they move.
- **Market state before any rule.** Each market's volatility, memory (variance ratio), drift (Kalman slope),
  jumps and impact are measured on every candle, decorrelated, and turned into a regime: trend, revert, noise or
  shock. A Wasserstein distance flags a changed return distribution. See docs/market-state.md.
- **Hard limits:** no new entries in a shock, volatility-targeted sizes, a tail-loss budget (expected shortfall
  and a correlation-one stress over the next hour within the daily limit), a weekly loss limit, no leverage, and
  circuit breakers for order loops and failing orders. See docs/risk.md.
- **Edge statistics and Kelly sizing** from each trader's closed trades.
- **Backtest audit** against random entries, nudged parameters and its best trades, with a verdict; square-root
  impact on fills; an embargo between walk-forward stretches.
- **Post-mortem** for losing stretches: data, execution, regime or variance, with the numbers.
- **Execution safety:** client order ids so a dropped connection never doubles an order, reconciliation of the
  books with the exchange every five minutes, slippage recorded on every fill.
- **Interactive Brokers** for stocks, through IB Gateway or TWS.
- **The council learns how to combine its analysts.** Each market has a small learning model that works out how
  the analysts' readings add up, including reading a reliably wrong one backwards. It earns a share of the vote
  (up to 60%) only once its own calls have proven right on that market. The Markets page shows its view and
  share.
- **Fairer scores.** Confident calls and calls on big moves count for more, and old calls fade, so an analyst
  that stops working loses its vote within a couple of hundred calls.
- **Traders size by their own form:** up to 25% bigger on a good run, up to 25% smaller on a bad one, and slower
  after three losses in a row.
- **Nine more exchanges:** Binance US, Bitvavo, Bitfinex, Crypto.com, HTX, Gemini, Phemex, BingX and Bitstamp.
  Setup offers each coin in the currency the exchange trades it against, such as BTC/EUR on Bitvavo.
- Ask the Chair *"What are we holding?"* and it lists every open position with its result and its stop.
- Telegram `/positions` does the same from your phone.
- The daily summary counts the last 24 hours: orders, closed results and fees. *Send the summary now* in Settings
  shows what it looks like.
- When an exchange stops sending prices, the Chair says so and the Accounts page marks the account.
- Each trader's page shows the fees it has paid.
- A backtest's trades download as CSV.
- `quorum --version`, `quorum --data FOLDER`, and the version in Settings with links to release notes and bug
  reports.
- `/api/health` for Docker and uptime monitors. The Docker image uses it for its health check.

### Safer

- Five wrong dashboard passwords from one address make that address wait 15 minutes.

### Fixed

- The log no longer shows the Telegram bot token. If you ever shared a log, get a new token from @BotFather.
- `secret.key`, which decrypts the saved API keys, is readable only by its owner on macOS and Linux.
- The launchers run the installer again when packages are missing or an update needs new ones, instead of
  stopping with `ModuleNotFoundError`.
- Depth reads the order book on KuCoin and HTX, and the terminal shows KuCoin's ladder.
- Notifications reach Discord when Telegram is down, and messages over Telegram's length limit are cut
  instead of lost.
- A mistake in one notification setting no longer unpairs Telegram on the way to the error message.
- The terminal says the exchange did not answer when its reply was garbled, not that the market is unknown.
- Malformed sign-in requests get the usual refusal instead of a server error.
- Market buys failed on exchanges that size a market buy in money rather than coins (Coinbase, Gate, HTX,
  Poloniex, XT.com and others). Quorum now passes the last price so ccxt can work out the amount to spend.
- A closed trade's result now includes the fee paid to open it, not only the fee to close it. Form, Kelly
  sizing and the post-mortem were reading results slightly better than the money.
- Restarting Quorum no longer resets the daily and weekly loss limits to the current equity.
- After the circuit breaker tripped, *Resume trading* or a fresh Start let no order through: the old failures
  tripped it again at once.
- A strategy exit refused by the circuit breaker no longer leaves the position without its exchange stop.
- In the chat, only a message that is a command starts or stops the council. "Go through my positions" used to
  start it.
- Backtests filled trailing stops at the stop-loss price, which could be far below anything the bar traded.
- The backtest audit counted entries and results from the last 200 fills only.
- Alpaca: a market order that did not fill (market closed) was booked as filled and stayed open at Alpaca. It
  is now cancelled, and only what filled is booked. IBKR does the same.
- OANDA fills recorded overnight financing as the trading fee.
- The post-mortem now sees the market regime of short entries.
- The Chair and Telegram describe a short position as a short.
- The login lockout no longer says "try again in 0 minutes".
- The Chair's Claude prompt now mentions each analyst's accuracy per market mood, which it was already given.

### For contributors

- Tests covering indicators, the ledger, risk limits, learning, every analyst and trader, backtests,
  backup stops, the setup chat, notifications, the API, plugins, and that the README matches the code. They run
  on the simulator, without keys or network.
- Continuous integration on Linux, Windows and macOS with Python 3.10 and 3.12, plus a Docker build check.
- Ruff linting, Dependabot, an editorconfig, issue forms and a pull request checklist.
- A contributing guide, a security policy, an architecture overview and a plugin guide.

## 0.2.0 · 25 November 2026

- **Backup stops on the exchange.** Every open position gets a stop order resting on the exchange, just past the
  trader's own stop, so it is protected while your computer is off. Fills are booked the next time Quorum starts.
- **Telegram and Discord.** Messages for buys and sells, stops, pauses, failed orders and a daily summary.
  Telegram also takes `/status`, `/start`, `/stop` and `/stop close` from the one chat you pair.
- **Run it around the clock** with Docker and `docker compose`, behind a password (`QUORUM_PASSWORD`).
- **Four new analysts.** Link finds markets that move together and spots laggards. On crypto, Carry reads futures
  funding, Crowd reads open interest and Depth reads the order book.
- **Correlation-aware limits.** A trader already holding look-alike markets buys less of the next one.
- **Walk-forward backtests** tune a trader on one stretch of history and trade the next, unseen one.
- **Strategy plugins** from the `strategies` folder.
- **CSV export** of every trade, in total or per trader.
- The dashboard works on phones, with the sections in a bar at the bottom.

## 0.1.0 · 25 November 2026

- **Live trading only.** Paper mode is gone; practise on an exchange testnet. Older paper traders come back paused.
- The Chair sets everything up in a chat: market, exchange, key, markets, budget, traders and risk profile.
  Nothing trades until you press Start.
- Risk profiles (Careful, Balanced, Bold) for stop losses, position sizes and loss limits.
- Orders below the exchange minimum are raised to it when the trader can afford it.
- Analysts are trusted per market and per market mood, not just overall. Vector reads a twelve times longer chart
  alongside the one you trade. Entry size follows how strongly the team agrees.
- First public release: nine analysts, five traders, the Chair, backtesting, installers for macOS, Windows and
  Linux.
