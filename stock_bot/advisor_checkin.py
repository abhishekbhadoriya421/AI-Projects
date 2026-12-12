"""Scheduled advisor check-in that works without VS Code (Windows Task Scheduler runs it on weekdays).

  python advisor_checkin.py morning     # 09:20: market open brief, after StockBot's 09:00 report + 09:10 coach
  python advisor_checkin.py afternoon   # 14:45: before StockBot's hours end at 15:00

It runs Claude Code headless in this folder. Claude may only search the web and run `python -I advisor_db.py ...`
(read the journal, sync StockBot, post into the chat, log rows). Output goes to data/checkin.log.
"""
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import claude_fast  # noqa: E402

COMMON = """You are the user's investing advisor working next to StockBot (this folder). The user is a beginner (24, India,
Groww, ~₹5-10k/month, low loss tolerance: risks first, plain words). They read your messages on their phone inside
StockBot's chat. Tools: web search, and only `python -I advisor_db.py ...` commands:
  sync | show [table] [n] | add <table> '<json>' | review <id> agree|caution|disagree "<reason>" | post - (text on stdin)
Steps:
1. `python -I advisor_db.py sync` then `python -I advisor_db.py show` (profile, plan, investments, decisions, market, checkins).
2. Check every open position in `investments` against its stop-loss and target using the latest StockBot report
   prices (market table / sync output) and a web search if needed. Review new coach cards / StockBot answers from
   the sync output with `review` (StockBot's chat AI often invents prices: check numbers).
3. Web-search how the Indian market is doing today (Nifty/Sensex, main drivers). Note the date: today is {today}.
4. {task}
   Post with:  python -I advisor_db.py post - <<'EOF'  ... EOF
   Format for a phone: bold heading, short bullets, NO tables, under 150 words, ₹, 15-min delayed prices.
5. Log: `add market '{{"nifty":..,"nifty_chg":..,"sensex":..,"vix":..,"mood":"..","drivers":"..","source":"claude {kind} check"}}'`
   and `add checkins '{{"kind":"{kind}","summary":"..","todo":".."}}'`.
Never invent prices. Never suggest F&O, intraday or tips. Don't change StockBot settings or holdings."""

TASKS = {
    "morning": ("☀️ Morning brief (market opened 9:15): market mood + why, each position vs stop/target in rupees, "
                "what to do today (or 'nothing to do'), and anything StockBot's coach got wrong."),
    "afternoon": ("Afternoon check: only if something matters (a stop-loss within ~3%, a big market move, the coach "
                  "changed, an open question) post a SHORT update; otherwise post one line "
                  "'🟢 All calm, nothing to do' with the two prices."),
}


def main(kind):
    cli = claude_fast.find_cli()
    prompt = COMMON.format(today=time.strftime("%A %Y-%m-%d %H:%M"), task=TASKS[kind], kind=kind)
    cmd = [cli, "-p", "--model", "sonnet", "--output-format", "text", "--tools", "Bash,WebSearch",
           "--allowedTools", "Bash(python -I advisor_db.py:*)", "WebSearch",
           "--strict-mcp-config", "--no-session-persistence", "--max-turns", "30"]
    t0 = time.time()
    r = subprocess.run(cmd, input=prompt, capture_output=True, text=True, encoding="utf-8", cwd=ROOT, timeout=900,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    with open(ROOT / "data" / "checkin.log", "a", encoding="utf-8") as f:
        f.write(f"\n==== {time.strftime('%Y-%m-%d %H:%M')} {kind} · exit {r.returncode} · {time.time() - t0:.0f}s\n"
                f"{(r.stdout or '')[-3000:]}\n{(r.stderr or '')[-1500:]}\n")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 and sys.argv[1] in TASKS else "morning")
