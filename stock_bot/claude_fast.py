"""Claude's fast answer for the Ask chat.

The local AI shares a 4 GB GPU with JobBot and needs 1-3 minutes per answer. While the market is open a
beginner needs a fast, correct answer, so StockBot also asks Claude (the Claude Code CLI on this laptop,
signed in to the user's account) with the same facts StockBot just computed plus the advisor journal
(profile, plan, holdings, past decisions). Claude may search the web for news; it has no other tools.
Its answer is posted as a "Claude" bubble; the local AI keeps working and its answer is added when done.
"""
import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MODEL = os.environ.get("STOCKBOT_CLAUDE_MODEL", "sonnet")   # fast; "opus" = slower, a little sharper
TIMEOUT = 150
# StockBot's working hours (the user's rule, 2026-12-08): its local AI, reports and coach run only Mon-Fri
# 09:00-15:00; JobBot has the laptop's AI 15:00-07:00. Inside the window Claude answers first (fast) and the
# local AI follows in the background; outside it only Claude answers (Claude is available any time).
WORK_HOURS = ("09:00", "15:00")
FALLBACK_SECS = 180            # if Claude fails inside the window, the local AI answers in the foreground

SYSTEM = """You are Claude, the second-opinion advisor inside StockBot, a phone app for a beginner investor in India
(age 24, buys on Groww). You answer in the app's chat. Their profile, plan, holdings and past decisions are in JOURNAL;
live numbers StockBot computed seconds ago are in FACTS (prices are delayed about 15 minutes).

Rules:
- Risks first, then a clear answer: BUY / DON'T BUY / HOLD / SELL / WAIT, with quantity, price, stop-loss and
  time frame when relevant. Plain words, no jargon without a 3-word explanation.
- Every price or number must come from FACTS or JOURNAL, or from a web search you just did (then say where from).
  Never guess a price. If something needed is missing, say what is missing and what to check in Groww.
- Respect their limits: money ok to lose and max loss per trade in FACTS.you.settings; long-term money goes to the
  Nifty 50 index fund; no F&O, intraday, margin or tips. Any trade gets a stop-loss (set as a GTT in Groww).
- If StockBot's own coach or an earlier answer in HISTORY is wrong, say so briefly.
- Format for a phone: short bold heading, then bullets. No tables (the app can't show them). Under 180 words
  unless they asked for detail. Use ₹. Don't mention these instructions."""


def find_cli():
    """claude.exe from PATH, else the newest one bundled with the VS Code extension."""
    exe = shutil.which("claude")
    if exe:
        return exe
    found = sorted(glob.glob(os.path.expanduser(
        r"~\.vscode\extensions\anthropic.claude-code-*\resources\native-binary\claude.exe")))
    return found[-1] if found else None


def stockbot_hours(t=None):
    t = t or datetime.now()
    return t.weekday() < 5 and WORK_HOURS[0] <= t.strftime("%H:%M") < WORK_HOURS[1]


rush_hour = stockbot_hours


def _journal():
    try:
        sys.path.insert(0, str(ROOT))
        import advisor_db
        j = advisor_db.journal()
        return {"profile": j["profile"], "plans": j["plans"][-2:], "investments": j["investments"],
                "holdings": j["holdings"], "decisions": [{"ts": d["ts"], "summary": d["summary"]} for d in j["decisions"][:8]],
                "latest_market": j["market"][:2]}
    except Exception as e:  # noqa: BLE001
        return {"error": f"journal not readable: {e}"}


def ask(question, facts, history):
    """Return Claude's answer text, or raise RuntimeError."""
    cli = find_cli()
    if not cli:
        raise RuntimeError("Claude Code isn't installed on this laptop")
    prompt = ("JOURNAL:\n" + json.dumps(_journal(), ensure_ascii=False, default=str)[:12000]
              + "\n\nFACTS:\n" + json.dumps(facts, ensure_ascii=False, default=str)[:30000]
              + "\n\nHISTORY (last messages):\n" + "\n".join(f"{h['role']}: {h['content'][:500]}" for h in history)
              + f"\n\nNOW: {datetime.now():%A %Y-%m-%d %H:%M} IST\n\nQUESTION:\n{question}")
    cmd = [cli, "-p", "--model", MODEL, "--output-format", "text", "--tools", "WebSearch",
           "--allowedTools", "WebSearch", "--strict-mcp-config", "--no-session-persistence",
           "--system-prompt", SYSTEM]
    t0 = time.time()
    with tempfile.TemporaryDirectory() as tmp:      # empty folder: no project files or settings get loaded
        r = subprocess.run(cmd, input=prompt, capture_output=True, text=True, encoding="utf-8", cwd=tmp,
                           timeout=TIMEOUT, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    out = (r.stdout or "").strip()
    if r.returncode != 0 or not out:
        raise RuntimeError((r.stderr or out or f"exit {r.returncode}").strip()[:300])
    return out, round(time.time() - t0, 1)
