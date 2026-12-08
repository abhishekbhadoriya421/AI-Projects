"""StockBot's own small database (SQLite, data/stockbot.db): reports, fundamentals cache, your holdings,
watchlist, settings and the history of every pick (so the app can show how past picks really did)."""
import json
import sqlite3
import threading
import time
from pathlib import Path

DB = Path(__file__).parent / "data" / "stockbot.db"
_lock = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS reports (id INTEGER PRIMARY KEY, created REAL, body TEXT);
CREATE TABLE IF NOT EXISTS fundamentals (sym TEXT PRIMARY KEY, ts REAL, body TEXT);
CREATE TABLE IF NOT EXISTS picks (day TEXT, horizon TEXT, sym TEXT, price REAL, stop REAL, target REAL,
    score REAL, PRIMARY KEY (day, horizon, sym));
CREATE TABLE IF NOT EXISTS holdings (id INTEGER PRIMARY KEY, sym TEXT, qty REAL, avg REAL, bought TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS watchlist (sym TEXT PRIMARY KEY, added REAL);
CREATE TABLE IF NOT EXISTS settings (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS coach (id INTEGER PRIMARY KEY, created REAL, body TEXT);
CREATE TABLE IF NOT EXISTS trades (id INTEGER PRIMARY KEY, sym TEXT, qty REAL, buy REAL, sell REAL,
    bought TEXT, sold TEXT, pnl REAL, reason TEXT);
CREATE TABLE IF NOT EXISTS chat (id INTEGER PRIMARY KEY, created REAL, role TEXT, text TEXT, meta TEXT);
"""
MIGRATIONS = ["ALTER TABLE holdings ADD COLUMN stop REAL", "ALTER TABLE holdings ADD COLUMN target REAL",
              "ALTER TABLE holdings ADD COLUMN sell_by TEXT", "ALTER TABLE holdings ADD COLUMN kind TEXT"]

DEFAULTS = {
    "risk_profile": "moderate",   # conservative | moderate | aggressive
    "capital": 100000,            # money you could invest now (Rs)
    "monthly": 10000,             # monthly SIP you can afford (Rs)
    "years": 5,                   # your usual horizon
    "risk_per_trade": 1.0,        # % of trading capital you accept to lose on one trade
    "trading_share": 10,          # max % of your money used for short-term trading
    # Coach (beginner mode)
    "setup_done": False,
    "monthly_expenses": 0,        # Rs per month
    "emergency_ok": False,        # has 6 months of expenses saved outside the market
    "loss_ok": 0,                 # money you could lose without pain (the only money used for trades)
}


def conn():
    DB.parent.mkdir(exist_ok=True)
    c = sqlite3.connect(DB, timeout=30, check_same_thread=False)
    c.row_factory = sqlite3.Row
    return c


def init():
    with _lock, conn() as c:
        c.executescript(SCHEMA)
        for m in MIGRATIONS:
            try:
                c.execute(m)
            except sqlite3.OperationalError:
                pass


def q(sql, args=()):
    with _lock, conn() as c:
        return [dict(r) for r in c.execute(sql, args).fetchall()]


def x(sql, args=()):
    with _lock, conn() as c:
        cur = c.execute(sql, args)
        return cur.lastrowid


# ---------------- reports ----------------
def save_report(rep):
    x("INSERT INTO reports (created, body) VALUES (?, ?)", (time.time(), json.dumps(rep, default=float)))
    x("DELETE FROM reports WHERE id NOT IN (SELECT id FROM reports ORDER BY id DESC LIMIT 60)")


def latest_report():
    r = q("SELECT body FROM reports ORDER BY id DESC LIMIT 1")
    return json.loads(r[0]["body"]) if r else None


# ---------------- fundamentals cache ----------------
def get_fund(sym, max_age):
    r = q("SELECT ts, body FROM fundamentals WHERE sym=?", (sym,))
    if r and time.time() - r[0]["ts"] < max_age:
        return json.loads(r[0]["body"])
    return None


def put_fund(sym, body):
    x("INSERT OR REPLACE INTO fundamentals (sym, ts, body) VALUES (?, ?, ?)", (sym, time.time(), json.dumps(body)))


# ---------------- picks history ----------------
def save_picks(day, horizon, picks):
    for p in picks:
        x("INSERT OR IGNORE INTO picks VALUES (?, ?, ?, ?, ?, ?, ?)",
          (day, horizon, p["sym"], p["price"], p.get("stop"), p.get("target"), p.get("score")))


def all_picks(days=120):
    return q("SELECT * FROM picks WHERE day >= date('now', ?) ORDER BY day DESC", (f"-{days} days",))


# ---------------- holdings / watchlist ----------------
def holdings():
    return q("SELECT * FROM holdings ORDER BY sym")


def add_holding(sym, qty, avg, bought="", note="", stop=None, target=None, sell_by=None, kind="long"):
    return x("INSERT INTO holdings (sym, qty, avg, bought, note, stop, target, sell_by, kind) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
             (sym, qty, avg, bought, note, stop, target, sell_by, kind))


def get_holding(hid):
    r = q("SELECT * FROM holdings WHERE id=?", (hid,))
    return r[0] if r else None


def update_holding(hid, **kw):
    for k, v in kw.items():
        if k in ("qty", "stop", "target", "sell_by"):
            x(f"UPDATE holdings SET {k}=? WHERE id=?", (v, hid))


# ---------------- trade journal + coach ----------------
def add_trade(sym, qty, buy, sell, bought, sold, reason=""):
    x("INSERT INTO trades (sym, qty, buy, sell, bought, sold, pnl, reason) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
      (sym, qty, buy, sell, bought, sold, round((sell - buy) * qty, 2), reason))


def trades():
    return q("SELECT * FROM trades ORDER BY id DESC")


def save_coach(body):
    x("INSERT INTO coach (created, body) VALUES (?, ?)", (time.time(), json.dumps(body, default=float)))
    x("DELETE FROM coach WHERE id NOT IN (SELECT id FROM coach ORDER BY id DESC LIMIT 100)")


def latest_coach():
    r = q("SELECT body FROM coach ORDER BY id DESC LIMIT 1")
    return json.loads(r[0]["body"]) if r else None


def del_holding(hid):
    x("DELETE FROM holdings WHERE id=?", (hid,))


def clear_holdings():
    x("DELETE FROM holdings")


def watchlist():
    return [r["sym"] for r in q("SELECT sym FROM watchlist ORDER BY added")]


def watch(sym, on=True):
    if on:
        x("INSERT OR IGNORE INTO watchlist VALUES (?, ?)", (sym, time.time()))
    else:
        x("DELETE FROM watchlist WHERE sym=?", (sym,))


# ---------------- settings ----------------
def settings():
    s = dict(DEFAULTS)
    for r in q("SELECT k, v FROM settings"):
        s[r["k"]] = json.loads(r["v"])
    return s


def set_settings(**kw):
    for k, v in kw.items():
        if k in DEFAULTS:
            x("INSERT OR REPLACE INTO settings VALUES (?, ?)", (k, json.dumps(v)))
