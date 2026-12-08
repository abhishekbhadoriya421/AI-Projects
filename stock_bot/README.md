# StockBot: daily Indian stock market analysis on your phone

Runs on the laptop (like JobBot); the phone is the screen. Nothing is on the internet: only your
Tailscale devices can reach it, and every request needs your access key (stored encrypted with
your Windows account in `data/token.txt`).

**Phone address:** `https://abhisek.taila8570e.ts.net:8600`

## Set up (once)
1. `pip install -r requirements.txt`
2. Double-click `start_server.bat` (or it starts hidden at login: `install_autostart.ps1`).
3. Double-click `show_login.bat`, scan the QR code with the phone (Tailscale on), Chrome ⋮ → **Install app**.
4. Tailscale serve (already done): `tailscale serve --bg --https=8600 8300`

## What it does
- **Find (⚡):** type an amount and number of days → the stocks to buy (with share count, stop-loss), what
  the money may become (bad / typical / good, after charges) vs an FD and the Nifty, and an honest accuracy
  test. A gradient-boosting model (`quant.py`) trained on 10 years of ~110 large caps, tested walk-forward on the
  last ~5 years it never saw (8 retrains). Since v5 it ranks stocks against each other (cross-sectional ranks,
  target = return above the average stock) and uses a 3×ATR stop: in a 2014-2026 test that raised the rank
  correlation from 0.026 to 0.041 (21 days) and beat the 2×ATR stop. Live tracker re-scans every 5 min in market hours. "Explain" gives plain words
  instantly, and the local Ollama model **stockbot-ai** (`Modelfile`, based on qwen3:4b-instruct) writes its own.
  Measured edge is small (30 days: top picks +1.4% avg vs Nifty +0.3%, profitable ~55-60% of periods; 90 days: no
  edge). The app says so on every result.
- **Ask (💬):** chat in English/Hinglish. Before answering it runs the analysis: stocks you mention (full stock
  report + the ML model's tested rank), market mood, your holdings, the Coach's cards, and Find if you ask
  "₹X for N days". Attach screenshots (OCR via rapidocr), PDF, Word, Excel/CSV. "What I checked" shows the facts.
  Answers come from the local qwen3:4b-instruct (same model/context as JobBot, so no GPU swap). `chat.py`.
- **Today:** market regime (Nifty trend + breadth + India VIX), what to do now, indices, sector
  momentum, global cues (US, Asia, crude, gold, USD/INR), gainers/losers, your money split.
- **Picks:** short-term swing setups (buy / stop-loss / 2 targets / 2-6 weeks), long-term quality
  picks (3-5+ yrs), ETFs, all ~110 large caps sortable, stocks to avoid.
- **Stock:** any NSE symbol: verdict, chart, trade plan, how many shares for your money, long-term
  score with reasons, fundamentals, risk (volatility, beta, worst fall, VaR), price range at
  3 months/1/3/5 years, what Rs 10,000 became, Open in Groww.
- **Plan:** your allocation with exact ETFs/stocks and quantities, what it can become (Monte Carlo:
  bad/typical/good, after tax, after inflation), SIP needed for a goal, trade-size and Groww charges calculators.
- **Portfolio:** holdings (typed or imported from Groww's holdings statement), P&L, portfolio risk,
  concentration warnings, a suggestion per stock; watchlist; track record of every past pick; guide.

Schedule (weekdays, IST): 08:50 pre-market, every 30 min while the market is open, 15:50 after close.
Data: Yahoo Finance (free, NSE ~15 min delayed). StockBot never logs in to Groww and never places orders.

Files: `analysis.py` (indicators, scores, report), `planner.py` (allocation, projections, tax,
charges), `portfolio.py` (holdings, Groww import), `store.py` (SQLite `data/stockbot.db`),
`universe.py` (stock list), `server.py` (API + schedule, port 8300), `web/` (the app).

Not investment advice: a research tool built from past prices and reported numbers.
