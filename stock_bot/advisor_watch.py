"""Blocks until StockBot has something for Claude to look at, prints it, and exits.

Claude runs this in the background; the exit wakes Claude, who reviews and posts into the chat
(advisor_db.py post), then starts the watcher again. Events (one per line):
  ANSWER #id       StockBot's local AI answered a question in the foreground: review it
  SLOW #id         a question got neither a local nor a Claude answer within SLOW_SECS: step in
  COACH #id        the coach published a card whose actions changed
"@claude" questions and market-hours questions are answered by the server itself (claude_fast.py, Claude Code
CLI), so this session only reviews and fills gaps.
State lives in data/watch_state.json so nothing is missed or repeated between runs.
"""
import json
import sqlite3
import sys
import time
from pathlib import Path

DATA = Path(__file__).resolve().parent / "data"
STATE = DATA / "watch_state.json"
DB = DATA / "stockbot.db"
SLOW_SECS = 240
POLL = 5


def coach_sig(body):
    try:
        return " | ".join(a.get("title", "") for a in json.loads(body).get("actions", []))
    except ValueError:
        return body[:200]


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    db = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=10)
    if STATE.exists():
        st = json.loads(STATE.read_text())
    else:   # first run: start from now, don't replay history
        last_coach = db.execute("SELECT id, body FROM coach ORDER BY id DESC LIMIT 1").fetchone()
        st = {"chat": db.execute("SELECT COALESCE(MAX(id), 0) FROM chat").fetchone()[0],
              "coach": last_coach[0] if last_coach else 0,
              "coach_sig": coach_sig(last_coach[1]) if last_coach else "", "pending": {}}
        STATE.write_text(json.dumps(st))
    while True:
        events = []
        top = db.execute("SELECT COALESCE(MAX(id), 0) FROM chat").fetchone()[0]
        if top < st["chat"]:                    # rows deleted or chat cleared: carry on from what is there now
            st["chat"], st["pending"] = top, {}
        for cid, created, role, text, meta in db.execute(
                "SELECT id, created, role, text, meta FROM chat WHERE id > ? ORDER BY id", (st["chat"],)):
            st["chat"] = cid
            meta = json.loads(meta or "{}")
            if role == "user":
                st["pending"][str(cid)] = created
            elif role == "claude" and meta.get("by") == "claude-fast":
                st["pending"] = {}                      # the server's Claude already answered
            elif role == "assistant" and not meta.get("background"):
                st["pending"] = {}
                events.append(f"ANSWER #{cid}")
        for qid, created in list(st["pending"].items()):
            if time.time() - created > SLOW_SECS:
                del st["pending"][qid]
                events.append(f"SLOW #{qid}: no StockBot answer after {SLOW_SECS // 60} min")
        for kid, body in db.execute("SELECT id, body FROM coach WHERE id > ? ORDER BY id", (st["coach"],)):
            st["coach"] = kid
            sig = coach_sig(body)
            if sig != st["coach_sig"]:
                st["coach_sig"] = sig
                events.append(f"COACH #{kid}: {sig[:300]}")
        if events:
            STATE.write_text(json.dumps(st))
            print("\n".join(events), flush=True)
            return
        time.sleep(POLL)


if __name__ == "__main__":
    main()
