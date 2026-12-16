# StockBot

StockBot is a stock research app for Indian shares. It runs on your laptop and you use it from your phone. A machine learning model ranks about 110 large companies, and the app shows how that model did on data it had never seen.

- **Find:** enter an amount and a number of days. Get stocks, share counts, stop-losses and a bad, typical and good outcome.
- **Ask:** chat about a stock. The app collects real numbers first, then an AI model writes the answer from them.
- **Today, Picks, Stock:** market mood, daily ideas and a full report on any NSE stock.
- **Plan, Portfolio:** goals, SIP amounts, your holdings and a record of past picks.

StockBot never places orders. It is a research tool, not investment advice.

## Tech used

| Part | Built with |
|---|---|
| Server | Python, FastAPI, Uvicorn |
| Prediction model | scikit-learn (`HistGradientBoostingRegressor`), pandas, NumPy |
| Local AI model | Ollama with `qwen3:4b-instruct` |
| Optional second AI | Claude, through the Claude Code command line tool |
| Prices | Yahoo Finance (`yfinance`), about 15 minutes late |
| Reading attachments | RapidOCR, pypdf, python-docx, openpyxl |
| Storage | SQLite (`data/stockbot.db`) |
| Phone app | HTML, CSS and JavaScript, installable (PWA) |

## How the prediction model works

The code is in `quant.py`.

1. **Data:** 10 years of daily prices for about 110 large companies, plus the Nifty index and India VIX.
2. **Features:** 21 patterns for each stock, such as returns over 1 week to 1 year, RSI, MACD, volatility, volume and distance from averages. Each becomes a rank against the other stocks that day. Four market features are added.
3. **Target:** how much a stock beats the average stock over the next few days.
4. **Test:** the model trains only on the past and is tested on the months after it. This repeats 8 times across about 5 years, with a gap so future data cannot leak in.
5. **Result:** the "chance of profit" is how often stocks with a similar rank made money in that test. When the model did not beat the Nifty, the app says so.

The test uses companies that are large today, which makes past results look a little better than they were.

## How it talks to the local AI model

[Ollama](https://ollama.com) runs the model on your laptop and listens on `http://127.0.0.1:11434`. StockBot calls it over HTTP, so this part needs no API key.

```mermaid
sequenceDiagram
  participant P as Phone
  participant S as StockBot
  participant O as Ollama
  P->>S: POST /api/chat (question, files)
  S->>S: Read files, find stock names
  S->>S: Collect prices, scores, model rank, holdings
  S->>O: POST /api/chat (rules + facts + question)
  O-->>S: Answer, a few words at a time
  S->>S: Check every price against the facts
  P->>S: GET /api/chat
  S-->>P: Steps, answer, "What I checked"
```

- **Request:** `chat.py` sends the model name, the rules, the last messages, the facts as JSON and the question, with `"stream": true`.
- **Settings:** a context of 6,144 tokens, temperature 0.3 and at most 2,048 tokens per answer.
- **Fact check:** small models sometimes invent prices. Each rupee amount in a price line is compared with the facts. A wrong draft is rewritten once, and if it still fails the answer carries a warning.
- **Find's "Explain" button** calls `POST /api/generate` with a second model, `stockbot-ai`. It is the same base model with the instructions from `Modelfile`.

### Which AI answers

| When | Who answers |
|---|---|
| Monday to Friday, 9:00 to 15:00 | Claude first, if it is installed. The local model adds its answer after it. Without Claude, the local model answers. |
| Any other time, or a message starting with `@claude` | Claude only |

To use the local model without Claude all day on weekdays, change `WORK_HOURS` in `claude_fast.py` to `("00:00", "24:00")`. For weekends too, remove the weekday check in `stockbot_hours()` in the same file.

## Set up on a laptop

These steps are for Windows. You need Python 3.10 or newer and [Ollama](https://ollama.com/download). A graphics card with 4 GB of memory makes answers faster.

```powershell
git clone -b email-hr-referrals-inbox https://github.com/abhishekbhadoriya421/AI-Projects.git
cd AI-Projects\stock_bot
pip install -r requirements.txt

ollama pull qwen3:4b-instruct
ollama create stockbot-ai -f Modelfile

python server.py
```

Then double-click `show_login.bat` for your login link. On the laptop, open `http://localhost:8300/#login=<key>`, using the key at the end of that link.

The first report and the first Find take several minutes, because StockBot downloads the prices and trains the model. Later runs are faster.

**Optional:**

- **Claude:** install [Claude Code](https://claude.com/claude-code) and sign in. StockBot finds it by itself.
- **Start with Windows:** `powershell -ExecutionPolicy Bypass -File install_autostart.ps1`. Add `-Remove` to undo it.

## Open it on a phone

1. Install [Tailscale](https://tailscale.com) on the laptop and the phone, and sign in with the same account.
2. Run this once on the laptop. It survives restarts:

   ```powershell
   tailscale serve --bg --https=8600 8300
   ```

3. Double-click `show_login.bat` and scan the QR code with the phone.
4. In Chrome, open menu ⋮ → **Install app**.

The laptop must be on and StockBot must be running.

## Automatic work

On weekdays, India time, StockBot makes a report at 9:00, refreshes it every 30 minutes while the market is open, and makes the last one at 14:50. The coach, which turns the report into a to-do list, runs at 9:10, 11:00, 13:00 and 14:45.

## Privacy

- The server listens only on `127.0.0.1`. The phone reaches it through Tailscale, and each request needs the access key.
- The key is encrypted with your Windows account in `data/token.txt`. Git ignores the `data/` folder.
- Questions answered by the local model stay on the laptop. When Claude answers, the question, the facts and your saved holdings go to Anthropic.

## Files

```text
server.py        API, login, schedule (port 8300)
quant.py         features, training, testing, Find
chat.py          Ask: collects facts, calls Ollama, checks the answer
claude_fast.py   Claude answers and working hours
analysis.py      indicators, scores, daily report
coach.py         to-do list
planner.py       allocation, goals, charges
portfolio.py     holdings and Groww statement import
store.py         SQLite tables
universe.py      list of stocks
advisor_*.py     investment journal and scheduled reviews by Claude
security.py      encrypted key, device checks, lockout
Modelfile        instructions for stockbot-ai
web/             phone app
```
