"""Investment journal kept by Claude (the advisor) next to StockBot.

data/advisor.db holds everything needed to make later calls: the user's profile, the monthly plan,
every decision, every real investment, market snapshots, check-in notes, and Claude's verdict on
each StockBot answer / coach card. `sync` copies new StockBot chat messages and coach cards in, so
each check-in starts by reading what StockBot said since last time.

Usage:
  python advisor_db.py sync                       # pull new StockBot chat + coach cards, print them
  python advisor_db.py add <table> '<json>'       # insert a row (keys = column names)
  python advisor_db.py set <key> <value>          # profile key/value
  python advisor_db.py show [table] [n]           # print recent rows (default: summary of all)
  python advisor_db.py review <id> <verdict> <reason>   # verdict: agree | caution | disagree
  python advisor_db.py post "<text>" | -          # write a Claude message into StockBot's chat (- = stdin)
"""
import json
import sqlite3
import sys
import time
from pathlib import Path

DATA = Path(__file__).resolve().parent / "data"
DB = DATA / "advisor.db"
STOCKBOT_DB = DATA / "stockbot.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS profile (k TEXT PRIMARY KEY, v TEXT, updated TEXT);
CREATE TABLE IF NOT EXISTS plan (
  id INTEGER PRIMARY KEY, created TEXT, month TEXT, amount REAL,
  allocation TEXT, status TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS decisions (
  id INTEGER PRIMARY KEY, ts TEXT, summary TEXT, details TEXT);
CREATE TABLE IF NOT EXISTS investments (
  id INTEGER PRIMARY KEY, date TEXT, instrument TEXT, kind TEXT, amount REAL, qty REAL,
  price REAL, stop REAL, target REAL, sell_by TEXT, status TEXT DEFAULT 'open',
  exit_date TEXT, exit_price REAL, pnl REAL, note TEXT);
CREATE TABLE IF NOT EXISTS market (
  id INTEGER PRIMARY KEY, ts TEXT, nifty REAL, nifty_chg REAL, sensex REAL, vix REAL,
  mood TEXT, drivers TEXT, source TEXT);
CREATE TABLE IF NOT EXISTS checkins (
  id INTEGER PRIMARY KEY, ts TEXT, kind TEXT, summary TEXT, todo TEXT);
CREATE TABLE IF NOT EXISTS stockbot_log (
  id INTEGER PRIMARY KEY, ts TEXT, source TEXT, source_id INTEGER, said TEXT,
  verdict TEXT, reason TEXT, outcome TEXT);
CREATE TABLE IF NOT EXISTS sb_holdings (
  id INTEGER, sym TEXT, qty REAL, avg REAL, bought TEXT, stop REAL, target REAL, sell_by TEXT,
  kind TEXT, note TEXT, synced TEXT);
CREATE TABLE IF NOT EXISTS sb_trades (
  id INTEGER PRIMARY KEY, sym TEXT, qty REAL, buy REAL, sell REAL, bought TEXT, sold TEXT,
  pnl REAL, reason TEXT);
"""


def now():
    return time.strftime("%Y-%m-%d %H:%M")


def conn():
    DATA.mkdir(exist_ok=True)
    c = sqlite3.connect(DB, timeout=15)
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA)
    return c


def add(table, row):
    c = conn()
    cols = [r[1] for r in c.execute(f"PRAGMA table_info({table})")]
    if not cols:
        raise SystemExit(f"no table {table}")
    row = {k: v for k, v in row.items() if k in cols}
    tcol = next((t for t in ("ts", "created") if t in cols and t not in row), None)
    if tcol:
        row[tcol] = now()
    for k, v in row.items():
        if isinstance(v, (dict, list)):
            row[k] = json.dumps(v, ensure_ascii=False)
    q = f"INSERT INTO {table} ({','.join(row)}) VALUES ({','.join('?' * len(row))})"
    cur = c.execute(q, list(row.values()))
    c.commit()
    return cur.lastrowid


def sync():
    """Copy into the journal everything StockBot recorded since last time: chat messages and coach
    cards (returned, for review), daily market reports, the current holdings and closed trades."""
    c = conn()
    if not STOCKBOT_DB.exists():
        return []
    sb = sqlite3.connect(f"file:{STOCKBOT_DB}?mode=ro", uri=True, timeout=15)
    new = []
    for source, sql in (
        ("chat", "SELECT id, created, role || ': ' || text FROM chat"),
        ("coach", "SELECT id, created, body FROM coach"),
    ):
        # compare by time, not id: clearing StockBot's chat restarts its ids at 1
        last = c.execute("SELECT COALESCE(MAX(ts), '') FROM stockbot_log WHERE source=?", (source,)).fetchone()[0]
        for sid, created, said in sb.execute(sql + " ORDER BY id"):
            ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(created)))
            if ts <= last:
                continue
            c.execute("INSERT INTO stockbot_log (ts, source, source_id, said) VALUES (?,?,?,?)",
                      (ts, source, sid, said))
            new.append((source, sid, ts, said))
    _sync_market(c, sb)
    c.execute("DELETE FROM sb_holdings")   # holdings are a snapshot of what is open right now
    for r in sb.execute("SELECT id, sym, qty, avg, bought, stop, target, sell_by, kind, note FROM holdings"):
        c.execute("INSERT INTO sb_holdings VALUES (?,?,?,?,?,?,?,?,?,?,?)", (*r, now()))
    for r in sb.execute("SELECT id, sym, qty, buy, sell, bought, sold, pnl, reason FROM trades"):
        c.execute("INSERT OR REPLACE INTO sb_trades VALUES (?,?,?,?,?,?,?,?,?)", r)
    c.commit()
    return new


def _sync_market(c, sb):
    """One market-diary row per StockBot report (Nifty, Sensex, VIX, mood and its reasons)."""
    last = c.execute("SELECT COALESCE(MAX(ts), '') FROM market WHERE source LIKE 'stockbot%'").fetchone()[0]
    for rid, created, body in sb.execute("SELECT id, created, body FROM reports ORDER BY id"):
        ts = time.strftime("%Y-%m-%d %H:%M", time.localtime(float(created)))
        if ts <= last:
            continue
        try:
            b = json.loads(body)
        except ValueError:
            continue
        ix = {i.get("sym"): i for i in b.get("indices", [])}
        g = b.get("regime", {})
        c.execute("INSERT INTO market (ts, nifty, nifty_chg, sensex, vix, mood, drivers, source) VALUES (?,?,?,?,?,?,?,?)",
                  (ts, ix.get("^NSEI", {}).get("price"), ix.get("^NSEI", {}).get("chg1d"),
                   ix.get("^BSESN", {}).get("price"), ix.get("^INDIAVIX", {}).get("price"),
                   f"{g.get('label', '')} ({g.get('mood', '')})", "; ".join(g.get("notes", [])),
                   f"stockbot report #{rid}"))


def _rows(c, sql, args=()):
    return [dict(r) for r in c.execute(sql, args)]


def journal():
    """Everything the app's Journal tab shows (syncs first so it is current)."""
    try:
        sync()
    except sqlite3.Error:
        pass   # a busy database must not break the page; show what is stored
    c = conn()
    plans = _rows(c, "SELECT * FROM plan ORDER BY month")
    for p in plans:
        try:
            p["allocation"] = json.loads(p["allocation"] or "{}")
        except ValueError:
            p["allocation"] = {}
    reviews = _rows(c, "SELECT id, ts, source, said, verdict, reason, outcome FROM stockbot_log "
                       "WHERE verdict IS NOT NULL ORDER BY ts DESC LIMIT 30")
    for r in reviews:
        if r["source"] == "coach":   # turn the card JSON into its action titles
            try:
                r["said"] = " · ".join(a.get("title", "") for a in json.loads(r["said"]).get("actions", []))
            except ValueError:
                pass
    counts = {v: n for v, n in c.execute(
        "SELECT verdict, COUNT(*) FROM stockbot_log WHERE verdict IS NOT NULL GROUP BY verdict")}
    note = c.execute("SELECT ts, said FROM stockbot_log WHERE source='chat' AND said LIKE 'claude: %' "
                     "ORDER BY ts DESC LIMIT 1").fetchone()
    return {
        "profile": {r["k"]: r["v"] for r in c.execute("SELECT k, v FROM profile")},
        "plans": plans,
        "investments": _rows(c, "SELECT * FROM investments ORDER BY date DESC"),
        "holdings": _rows(c, "SELECT * FROM sb_holdings ORDER BY bought DESC"),
        "trades": _rows(c, "SELECT * FROM sb_trades ORDER BY sold DESC LIMIT 30"),
        "decisions": _rows(c, "SELECT * FROM decisions ORDER BY ts DESC LIMIT 30"),
        "reviews": reviews,
        "verdicts": counts,
        "market": _rows(c, "SELECT * FROM market ORDER BY ts DESC LIMIT 20"),
        "checkins": _rows(c, "SELECT * FROM checkins ORDER BY ts DESC LIMIT 10"),
        "latest_note": {"ts": note["ts"], "text": note["said"][len("claude: "):]} if note else None,
    }


def show(table=None, n=10):
    c = conn()
    tables = [table] if table else [r[0] for r in c.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    for t in tables:
        rows = c.execute(f"SELECT * FROM {t} ORDER BY rowid DESC LIMIT ?", (n,)).fetchall()
        print(f"== {t} ({len(rows)} shown)")
        for r in reversed(rows):
            print("  ", json.dumps(dict(r), ensure_ascii=False)[:600])


def main(argv):
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stdin.reconfigure(encoding="utf-8")   # Windows defaults to cp1252, which garbles ₹
    cmd =argv[1] if len(argv) > 1 else "show"
    if cmd == "sync":
        for source, sid, ts, said in sync():
            print(f"[{source} #{sid} {ts}] {said[:1500]}")
    elif cmd == "add":
        print("id", add(argv[2], json.loads(argv[3])))
    elif cmd == "set":
        c = conn()
        c.execute("INSERT OR REPLACE INTO profile VALUES (?,?,?)", (argv[2], argv[3], now()))
        c.commit()
    elif cmd == "review":
        c = conn()
        c.execute("UPDATE stockbot_log SET verdict=?, reason=? WHERE id=?", (argv[3], argv[4], int(argv[2])))
        c.commit()
    elif cmd == "post":   # put Claude's message into StockBot's chat (shows on the phone as "Claude")
        text = sys.stdin.read() if argv[2] == "-" else argv[2]
        sb = sqlite3.connect(STOCKBOT_DB)
        cur = sb.execute("INSERT INTO chat (created, role, text, meta) VALUES (?, 'claude', ?, ?)",
                         (time.time(), text.strip(), json.dumps({"by": "claude"})))
        sb.commit()
        print("posted chat id", cur.lastrowid)
    elif cmd == "show":
        show(argv[2] if len(argv) > 2 else None, int(argv[3]) if len(argv) > 3 else 10)
    else:
        print(__doc__)


if __name__ == "__main__":
    main(sys.argv)
