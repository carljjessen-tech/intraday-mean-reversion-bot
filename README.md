# Intraday Mean Reversion Scanner & Systematic Trading Journal

A lightweight quantitative trading toolkit built in Python for backtesting, scanning, and logging discretionary/semi-systematic intraday mean reversion trades on major equity indices (**DAX 40**, **S&P 500**, and **US Tech 100 / QQQ**).

## Strategy Overview

The signal engine identifies short-term statistical dislocations using a rolling Z-score relative to a 20-period simple moving average:

$$Z_t = \frac{P_t - \mu_{20}}{\sigma_{20}}$$

- **Entry Signal:** Triggers on 15-minute bars when $|Z_t| \ge 1.5$ (oversold long when $Z_t \le -1.5$, overbought short when $Z_t \ge +1.5$).
- **Dynamic Risk Management:** Stop-Loss and Take-Profit levels are scaled dynamically using a 14-period Average True Range ($1.5 \times \text{ATR}_{14}$), establishing a baseline 1:1 Risk/Reward structure while adapting to changing volatility regimes.
- **Execution & Conviction Layer:** Rather than blind auto-execution, signals are pushed to Telegram so each trade can be evaluated against market context, executed manually, and logged with entry/exit rationale and post-trade reflections.

## Project Structure

- `mean_reversion_strategy.py` — Interactive backtesting notebook (75/25 In-Sample vs. Out-of-Sample split) comparing 1-bar reversal against Z-score filtered mean reversion after spread costs.
- `live_scanner.py` — Live 15-minute market scanner integrated with a two-way Telegram bot and CSV trade journal. Automatically pauses new signal alerts while a position is open to avoid overtrading.
- `analyze_journal.py` — Performance analytics script calculating Win Rate, R-multiple expectancy, per-asset breakdown, and cumulative equity curves from `trading_journal.csv`.
- `trading_journal.csv` — Trade log storing entry/exit prices, model state at entry ($Z$-score, ATR), P&L in points and R-multiples, and qualitative execution notes.

## Telegram Bot Commands

Once `live_scanner.py` is running, the bot responds to:

- `/status` — Check scanner health, current Z-scores, ATR, and open positions (including live unrealized P&L).
- `/scan` — Force an immediate market scan and return updated metrics.
- `/open <asset> <buy/sell> <entry> [sl] [tp] [note]` — Log a new trade (auto-populates model Z-score, ATR, and default $1.5 \times \text{ATR}$ levels if omitted) and pause automated alerts.
- `/close <exit_price> [note]` — Close the open trade, calculate P&L in points and R-multiples, and re-enable alerts.
- `/note [trade_id] <reflection>` — Append a timestamped post-trade reflection to the latest or specified trade.
- `/stats` — Display overall and per-asset performance statistics (Win Rate, total R, expectancy).
- `/journal` — View the 5 most recent logged trades.

## Setup & Usage

1. **Install dependencies:**
   ```bash
   pip install -r requirements.txt
   ```

2. **Configure Telegram credentials:**
   Copy `.env.example` to `.env` and add your bot token (from `@BotFather`) and chat ID:
   ```bash
   cp .env.example .env
   ```

3. **Run the live scanner:**
   ```bash
   python3 live_scanner.py
   ```
   *(On macOS, run `caffeinate -i python3 live_scanner.py` to prevent idle sleep while scanning.)*

4. **Analyze logged trades:**
   ```bash
   python3 analyze_journal.py
   ```
