"""StockBot server: runs on the laptop, the phone app talks to it through Tailscale.

Start:  python server.py        (or double-click start_server.bat)
Phone:  https://<laptop>.ts.net:8600  (tailscale serve), log in with the QR code from show_login.bat.

It works only in its hours, Mon-Fri 09:00-15:00 IST (the laptop's AI is JobBot's the rest of the time): a
report at 09:00, every 30 minutes after the open, a last one at 14:50; the coach at 9:10, 11:00, 13:00, 14:45.
Outside those hours the chat is answered by Claude. Nothing here trades: you place orders yourself on Groww.
"""
import json
import secrets
import shutil
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Optional

import pandas as pd
import uvicorn
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

import advisor_db
import analysis as A
import planner
import portfolio
import quant
import coach
import chat
import claude_fast
import security
import store
import universe as U

ROOT = Path(__file__).parent
DATA, WEB = ROOT / "data", ROOT / "web"
DATA.mkdir(exist_ok=True)
TOKEN_FILE = DATA / "token.txt"
PORT, HTTPS_PORT = 8300, 8600

if sys.stdout is None:   # started hidden with pythonw: log to a file
    sys.stdout = sys.stderr = open(DATA / "server.log", "a", encoding="utf-8", buffering=1)
else:
    for _s in (sys.stdout, sys.stderr):
        try:
            _s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def get_token():
    """The access key, stored encrypted with your Windows account (a OneDrive copy is useless elsewhere)."""
    raw = TOKEN_FILE.read_text(encoding="utf-8").strip() if TOKEN_FILE.exists() else ""
    try:
        tok = security.unprotect(raw)
    except security.SecretError:
        tok = ""
    if len(tok) < 16:
        tok = secrets.token_urlsafe(24)
    if not raw or not security.is_protected(raw):
        security.write_atomic(TOKEN_FILE, security.protect(tok))
    return tok


TOKEN = get_token()
LOCKOUT = security.Lockout()
store.init()

app = FastAPI(title="StockBot", docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def guard(request: Request, call_next):
    info = security.client_info(request.headers, request.client.host if request.client else "")
    if not security.allowed(info["net"], {}):
        return JSONResponse({"detail": security.refusal(info["net"])}, status_code=403)
    request.state.client = info
    resp = await call_next(request)
    for k, v in security.HEADERS:
        resp.headers[k.decode()] = v.decode()
    resp.headers["content-security-policy"] = security.CSP
    if request.url.path.startswith("/api/"):
        resp.headers["cache-control"] = "no-store"
    return resp


def auth(request: Request):
    ip = request.state.client["ip"] or "?"
    if LOCKOUT.is_blocked(ip):
        raise HTTPException(429, "Too many wrong access keys. Try again in 15 minutes.")
    tok = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    if not tok or not secrets.compare_digest(tok.encode("utf-8", "replace"), TOKEN.encode()):
        LOCKOUT.failed(ip)
        raise HTTPException(401, "Missing or wrong access key")
    LOCKOUT.succeeded(ip)


api = APIRouter(prefix="/api", dependencies=[Depends(auth)])


def clean_report(rep):
    if not rep:
        return None
    return {k: v for k, v in rep.items() if k not in ("dists", "sector_pe")}


def action_plan(rep, s):
    """'How much, where, for how long' for YOUR money (settings: capital, monthly SIP, risk profile)."""
    mood = rep["regime"]["mood"] if rep else "neutral"
    alloc, notes = planner.allocation(s["risk_profile"], s["years"], mood, s["trading_share"])
    cap, mon = float(s["capital"]), float(s["monthly"])
    etf_for = {"index": "NIFTYBEES", "midcap": "MIDCAPETF", "gold": "GOLDBEES", "debt": "LIQUIDBEES"}
    etf_px = {e["sym"]: e["price"] for e in (rep or {}).get("etfs", [])}
    blocks = []
    for k in planner.KEYS:
        pct = alloc.get(k, 0)
        if not pct:
            continue
        amt, sip = cap * pct / 100, mon * pct / 100
        b = {"key": k, "name": planner.ASSETS[k]["name"], "pct": pct, "amount": round(amt), "monthly": round(sip),
             "how": planner.ASSETS[k]["how"], "items": []}
        if k in etf_for and etf_px.get(etf_for[k]):
            px = etf_px[etf_for[k]]
            b["items"].append({"sym": etf_for[k], "price": px, "qty": int(amt // px),
                               "hold": "3+ years" if k != "debt" else "until needed"})
        if k == "stocks" and rep:
            picks = [p for p in rep["long_picks"] if p["price"] <= amt / 2] or rep["long_picks"]
            n = max(1, min(6, int(amt // 15000) or 1, len(picks)))
            each = amt / n
            for p in picks[:n]:
                b["items"].append({"sym": p["sym"], "price": p["price"], "qty": int(each // p["price"]),
                                   "hold": "3-5 years", "score": p["long"]["score"], "risk": p["risk"]["level"]})
        if k == "trading" and rep:
            risk_amt = amt * s["risk_per_trade"] / 100
            for p in rep["short_picks"][:4]:
                try:
                    ps = planner.position_size(amt, s["risk_per_trade"], p["price"], p["plan"]["stop"], 35)
                except ValueError:
                    continue
                if ps["qty"] < 1:
                    continue
                b["items"].append({"sym": p["sym"], "price": p["price"], "qty": ps["qty"], "hold": p["plan"]["hold"],
                                   "stop": p["plan"]["stop"], "target": p["plan"]["target1"],
                                   "max_loss": ps["max_loss"], "score": p["short"]["score"]})
            b["note"] = f"Risk per trade: Rs {risk_amt:,.0f} ({s['risk_per_trade']}% of the trading money)." + (
                "" if b["items"] else " This amount is too small for today's setups: skip trading or add it to the index fund.")
        blocks.append(b)
    proj = planner.plan(cap, mon, s["years"], s["risk_profile"], mood, 0.0, s["trading_share"], alloc)
    return {"blocks": blocks, "notes": notes, "projection": {k: proj[k] for k in (
        "end", "expected_return", "volatility", "p_loss", "real_p50", "after_tax_p50", "bad_year_text", "rows")},
        "settings": s}


# ---------------- API ----------------
@api.get("/status")
def status():
    rep = store.latest_report()
    return {"ok": True, "job": A.job_status(), "report": rep["created"] if rep else None,
            "market_open": A.market_open(), "now": A.now_ist().strftime("%Y-%m-%d %H:%M"),
            "next": next_run_text()}


@api.get("/report")
def report():
    rep = store.latest_report()
    return {"report": clean_report(rep), "plan": action_plan(rep, store.settings()), "job": A.job_status()}


@api.post("/refresh")
def refresh():
    if A.job_status()["running"]:
        return {"started": False, "detail": "Already running"}
    threading.Thread(target=A.build_report, daemon=True).start()
    return {"started": True}


@api.get("/stock/{sym}")
def stock(sym: str):
    sym = sym.strip().upper()[:25]
    if not sym or not all(ch.isalnum() or ch in "&-._^" for ch in sym):
        raise HTTPException(400, "Bad symbol")
    try:
        res = A.analyse_stock(sym)
    except ValueError as e:
        raise HTTPException(404, str(e))
    res["watching"] = res["sym"] in store.watchlist()
    s = store.settings()
    try:
        res["sizing"] = planner.position_size(float(s["capital"]) * s["trading_share"] / 100 or 1,
                                              s["risk_per_trade"], res["plan"]["entry"], res["plan"]["stop"], 35)
    except ValueError:
        res["sizing"] = None
    res["max_long_amount"] = round(float(s["capital"]) * res["risk"]["max_alloc_pct"] / 100)
    return res


@api.get("/search")
def search(q: str = ""):
    ql = q.strip().lower()
    if not ql:
        return {"results": []}
    res = [{"sym": s, "name": n, "sector": sec} for s, n, sec in U.STOCKS + U.ETFS
           if ql in s.lower() or ql in n.lower()][:12]
    if len(res) < 3 and len(ql) >= 3:
        try:
            import yfinance as yf
            for r in yf.Search(q, max_results=8).quotes:
                sy = str(r.get("symbol", ""))
                short = sy[:-3] if sy.endswith(".NS") else sy
                if sy.endswith((".NS", ".BO")) and short not in {x["sym"] for x in res}                         and not (sy.endswith(".BO") and sy[:-3] in {x["sym"] for x in res}):
                    res.append({"sym": sy[:-3] if sy.endswith(".NS") else sy,
                                "name": r.get("longname") or r.get("shortname") or sy, "sector": r.get("sector") or ""})
        except Exception:  # noqa: BLE001
            pass
    return {"results": res[:15]}


class PlanIn(BaseModel):
    lumpsum: float = 0
    monthly: float = 0
    years: float = 5
    profile: str = "moderate"
    stepup: float = 0


@api.post("/plan")
def plan(p: PlanIn):
    rep = store.latest_report()
    mood = rep["regime"]["mood"] if rep else "neutral"
    return planner.plan(max(0, p.lumpsum), max(0, p.monthly), p.years, p.profile, mood, max(0, min(p.stepup, 0.5)))


class GoalIn(BaseModel):
    target: float
    years: float
    lumpsum: float = 0
    profile: str = "moderate"


@api.post("/goal")
def goal(g: GoalIn):
    rep = store.latest_report()
    return planner.goal(g.target, max(0.5, g.years), g.profile, g.lumpsum, rep["regime"]["mood"] if rep else "neutral")


class SizeIn(BaseModel):
    capital: float
    risk_pct: float = 1
    entry: float
    stop: float


@api.post("/size")
def size(s: SizeIn):
    try:
        return planner.position_size(s.capital, s.risk_pct, s.entry, s.stop)
    except ValueError as e:
        raise HTTPException(400, str(e))


class ChargesIn(BaseModel):
    buy: float
    sell: float
    qty: int
    intraday: bool = False


@api.post("/charges")
def charges(c: ChargesIn):
    if c.qty <= 0:
        raise HTTPException(400, "Quantity must be at least 1")
    return planner.charges(c.buy, c.sell, c.qty, c.intraday)


class HoldingIn(BaseModel):
    sym: str
    qty: float
    avg: float
    bought: str = ""


@api.get("/portfolio")
def get_portfolio():
    return portfolio.analyse()


@api.post("/holdings")
def add_holding(h: HoldingIn):
    sym = h.sym.strip().upper().replace(".NS", "")
    if h.qty <= 0 or h.avg <= 0 or not sym:
        raise HTTPException(400, "Symbol, quantity and average price are needed")
    store.add_holding(sym, h.qty, h.avg, h.bought[:10])
    return {"ok": True}


@api.delete("/holdings/{hid}")
def del_holding(hid: int):
    store.del_holding(hid)
    return {"ok": True}


class ImportIn(BaseModel):
    filename: str
    data: str            # base64 file content
    replace: bool = True


@api.post("/holdings/import")
def import_holdings(i: ImportIn):
    if len(i.data) > 7_000_000:
        raise HTTPException(400, "File too big")
    try:
        found, missed = portfolio.parse_import(i.filename, i.data)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"Couldn't read that file: {e}")
    if not found:
        raise HTTPException(400, "No holdings recognised in that file.")
    if i.replace:
        store.clear_holdings()
    for r in found:
        store.add_holding(r["sym"], r["qty"], r["avg"])
    return {"added": len(found), "missed": missed}


@api.get("/watchlist")
def get_watchlist():
    syms = store.watchlist()
    rep = store.latest_report() or {}
    scored = {s["sym"]: s for s in rep.get("stocks", [])}
    qs = A.quotes(syms) if syms else {}
    out = []
    for s in syms:
        r = scored.get(s)
        out.append({"sym": s, "name": U.NAME_OF.get(s, s), "price": qs.get(s, {}).get("price"),
                    "chg1d": qs.get(s, {}).get("chg1d"),
                    "short": r["short"]["score"] if r else None, "long": r["long"]["score"] if r else None,
                    "signal": r["short"]["signal"] if r else None})
    return {"items": out}


class WatchIn(BaseModel):
    sym: str
    on: bool = True


@api.post("/watchlist")
def set_watch(w: WatchIn):
    store.watch(w.sym.strip().upper(), w.on)
    return {"ok": True}


class SettingsIn(BaseModel):
    risk_profile: Optional[str] = None
    capital: Optional[float] = None
    monthly: Optional[float] = None
    years: Optional[float] = None
    risk_per_trade: Optional[float] = None
    trading_share: Optional[float] = None
    setup_done: Optional[bool] = None
    monthly_expenses: Optional[float] = None
    emergency_ok: Optional[bool] = None
    loss_ok: Optional[float] = None


@api.get("/settings")
def get_settings():
    return store.settings()


@api.post("/settings")
def set_settings(s: SettingsIn):
    kw = {k: v for k, v in s.model_dump().items() if v is not None}
    if "risk_profile" in kw and kw["risk_profile"] not in planner.PROFILES:
        raise HTTPException(400, "risk_profile: conservative, moderate or aggressive")
    if "risk_per_trade" in kw:
        kw["risk_per_trade"] = max(0.25, min(kw["risk_per_trade"], 3))
    if "trading_share" in kw:
        kw["trading_share"] = max(0, min(kw["trading_share"], 30))
    if "years" in kw:
        kw["years"] = max(0.5, min(kw["years"], 40))
    store.set_settings(**kw)
    return store.settings()


@api.get("/track")
def track():
    """How every pick since StockBot started has done, vs the Nifty over the same days."""
    picks = store.all_picks(180)
    if not picks:
        return {"items": [], "summary": {}}
    syms = sorted({p["sym"] for p in picks})
    data = A.download([U.yahoo(s) for s in syms] + [U.NIFTY], period="1y")
    nifty = data.get(U.NIFTY)
    seen, items = set(), []
    for p in picks:     # newest first; one row per (horizon, symbol): its first pick date counts
        key = (p["horizon"], p["sym"])
        df = data.get(U.yahoo(p["sym"]))
        if df is None:
            continue
        c = df["Close"]
        since = c[c.index >= pd.Timestamp(p["day"])]
        if since.empty:
            continue
        ret = float(since.iloc[-1] / p["price"] - 1)
        nret = None
        if nifty is not None:
            n = nifty["Close"][nifty["Close"].index >= pd.Timestamp(p["day"])]
            if len(n):
                nret = float(n.iloc[-1] / n.iloc[0] - 1)
        state = "open"
        if p["horizon"] == "short" and p["stop"] and p["target"]:
            hit_t = since[since >= p["target"]]
            hit_s = since[since <= p["stop"]]
            if len(hit_t) and (not len(hit_s) or hit_t.index[0] < hit_s.index[0]):
                state = "target hit"
                ret = p["target"] / p["price"] - 1
            elif len(hit_s):
                state = "stopped out"
                ret = p["stop"] / p["price"] - 1
        items.append({"day": p["day"], "horizon": p["horizon"], "sym": p["sym"], "price": p["price"],
                      "now": A.f(since.iloc[-1]), "ret": round(ret, 4), "nifty": round(nret, 4) if nret is not None else None,
                      "state": state, "repeat": key in seen})
        seen.add(key)
    first = [i for i in items if not i["repeat"]]
    summ = {}
    for h in ("short", "long"):
        xs = [i for i in first if i["horizon"] == h]
        if xs:
            summ[h] = {"count": len(xs), "avg": round(sum(i["ret"] for i in xs) / len(xs), 4),
                       "win": round(sum(i["ret"] > 0 for i in xs) / len(xs), 3),
                       "beat": round(sum(i["ret"] > (i["nifty"] or 0) for i in xs) / len(xs), 3)}
    return {"items": first[:150], "summary": summ}


class FindIn(BaseModel):
    amount: float
    days: int = 30
    risk: str = "balanced"


@api.post("/find")
def find_start(f: FindIn):
    if f.amount < 100:
        raise HTTPException(400, "Enter at least Rs 100")
    if not 3 <= f.days <= 365:
        raise HTTPException(400, "Days must be between 3 and 365")
    risk = f.risk if f.risk in quant.RISK_VOL else "balanced"
    started = quant.run_find(float(f.amount), int(f.days), risk)
    return {"started": started, "job": quant.job_status()}


@api.get("/find")
def find_get(after: int = 0):
    return {"job": quant.job_status(after), "result": quant.last_result(), "market_open": A.market_open()}


# ---------------- Coach (beginner mentor) ----------------
@api.get("/coach")
def coach_get(after: int = 0):
    return {"coach": store.latest_coach(), "job": coach.job_status(after), "settings": store.settings(),
            "summary": coach.summary(), "next": coach.next_run(), "market_open": A.market_open()}


@api.post("/coach/run")
def coach_run():
    return {"started": coach.run(), "job": coach.job_status()}


class BoughtIn(BaseModel):
    sym: str
    qty: float
    price: float
    stop: Optional[float] = None
    target: Optional[float] = None
    sell_by: Optional[str] = None
    kind: str = "trade"


@api.post("/coach/bought")
def coach_bought(b: BoughtIn):
    if b.qty <= 0 or b.price <= 0:
        raise HTTPException(400, "Quantity and price are needed")
    store.add_holding(b.sym.upper(), b.qty, b.price, A.now_ist().strftime("%Y-%m-%d"), "via Coach",
                      b.stop, b.target, b.sell_by, b.kind if b.kind in ("trade", "long") else "trade")
    return {"ok": True}


class SoldIn(BaseModel):
    holding_id: int
    price: float
    qty: Optional[float] = None
    reason: str = ""


@api.post("/coach/sold")
def coach_sold(sd: SoldIn):
    h = store.get_holding(sd.holding_id)
    if not h:
        raise HTTPException(404, "That holding is not in your list any more")
    qty = min(sd.qty or h["qty"], h["qty"])
    store.add_trade(h["sym"], qty, h["avg"], sd.price, h["bought"] or "", A.now_ist().strftime("%Y-%m-%d"), sd.reason[:40])
    if qty >= h["qty"]:
        store.del_holding(h["id"])
    else:
        store.update_holding(h["id"], qty=h["qty"] - qty)
    return {"ok": True, "pnl": round((sd.price - h["avg"]) * qty, 2)}


class StopIn(BaseModel):
    holding_id: int
    stop: float


@api.post("/coach/stop")
def coach_stop(st: StopIn):
    store.update_holding(st.holding_id, stop=st.stop)
    return {"ok": True}


OLLAMA_MODEL = "stockbot-ai"


def quick_explain(r):
    """Instant plain-words explanation (no AI), shown while the local AI writes its own."""
    o, picks = r["outcome"], r["picks"]
    if not picks:
        return ("No stock passed the checks today for this amount, time and risk. Keep the money in a liquid "
                "fund / FD or buy NIFTYBEES (the whole Nifty 50 in one share) and try Find again tomorrow.")
    lines = []
    for p in picks:
        lines.append(f"Buy {p['qty']} shares of {p['sym']} ({p['name']}) at about Rs {p['price']:,.2f} = Rs {p['amount']:,.0f}. "
                     f"Right after buying, put a stop-loss at Rs {p['stop']:,.2f} on Groww: if the price falls there, "
                     f"Groww sells automatically so a bad trade can't grow into a big loss.")
    lines.append(f"After {r['days']} days your Rs {r['amount']:,.0f} could be about Rs {o['typical']:,} (typical), "
                 f"Rs {o['bad']:,} in a bad case or Rs {o['good']:,} in a good case. In the {r['test']['test_from'][:4]}-{r['test']['test_to'][:4]} test this kind of pick "
                 f"made money {o['win'] * 100:.0f}% of the time. A fixed deposit would give about Rs {r['fd']:,} with no risk.")
    pats = "; ".join(picks[0]["patterns"][:3])
    if pats:
        lines.append(f"Why {picks[0]['sym']}: {pats}. The model found that stocks with this pattern did a little better than average over the next {r['days']} days.")
    lines.append("Main risk: this is a probability, not a promise. About 4-5 times in 10 these picks lose money. "
                 "Only use money you won't need, and never skip the stop-loss.")
    if not r["edge"]:
        lines.append("Honestly: at this number of days the model did not clearly beat the Nifty in testing, so NIFTYBEES is the simpler choice.")
    return "\n\n".join(lines)


def explain_facts(r):
    t = r["test"]
    k = f"k{len(r['picks'])}" if f"k{len(r['picks'])}" in t else "k1"
    return {
        "amount_rs": r["amount"], "days": r["days"], "risk_choice": r["risk"],
        "picks": [{"stock": p["sym"], "name": p["name"], "price": p["price"], "shares": p["qty"],
                   "stop_loss": p["stop"], "model_expected_return_vs_average_stock_pct": round(p["pred"] * 100, 1),
                   "tested_avg_return_pct_for_this_rank": round(p["tested_avg"] * 100, 1),
                   "patterns": p["patterns"]} for p in r["picks"]],
        "money_after_days": r["outcome"], "fd_instead": r["fd"], "nifty_etf_instead_typical": r["nifty_typical"],
        "model_beat_nifty_in_testing": r["edge"],
        "tested_accuracy": {"test_period": f"{t['test_from']} to {t['test_to']}",
                            "picks_made_money_pct": round(t[k]["win"] * 100), "picks_beat_nifty_pct": round(t[k]["beat_nifty"] * 100),
                            "average_return_pct": round(t[k]["mean"] * 100, 2), "nifty_average_pct": round(t[k]["nifty_mean"] * 100, 2),
                            "worst_case_pct": round(t[k]["worst"] * 100, 1)},
        "app_verdict": r["verdict"],
    }


_ai = {"state": "idle", "text": "", "error": "", "for": None}


def _ai_work(r, key):
    import urllib.request
    # The laptop GPU (4 GB) holds one model at a time. If JobBot's base model is already loaded, use it with
    # stockbot-ai's own instructions instead of unloading it (same behaviour, no model swap for JobBot).
    model, extra = OLLAMA_MODEL, {}
    try:
        with urllib.request.urlopen("http://127.0.0.1:11434/api/ps", timeout=5) as resp:
            loaded = [m["name"] for m in json.loads(resp.read()).get("models", [])]
        if loaded and not any(n.startswith(OLLAMA_MODEL) for n in loaded) and BASE_MODEL in loaded:
            model, extra = BASE_MODEL, {"system": stockbot_system(), "options": {"num_ctx": 6144, "temperature": 0.3}}
    except Exception:  # noqa: BLE001
        pass
    body = json.dumps({"model": model, "stream": False, "keep_alive": "5m", **extra,
                       "prompt": "Explain this StockBot result to me: " + json.dumps(explain_facts(r), ensure_ascii=False)}).encode()
    try:
        req = urllib.request.Request("http://127.0.0.1:11434/api/generate", data=body,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=1200) as resp:      # waits behind JobBot's AI jobs if needed
            out = json.loads(resp.read())
        if _ai["for"] == key:
            _ai.update(state="done", text=out.get("response", "").strip())
    except Exception as e:  # noqa: BLE001
        if _ai["for"] == key:
            _ai.update(state="error", error=f"The local AI didn't answer ({e}). JobBot may be busy with it.")


@api.post("/explain")
def explain():
    """Instant plain-words explanation + the local AI (stockbot-ai) writing its own in the background."""
    r = quant.last_result()
    if not r:
        raise HTTPException(400, "Run Find first")
    key = (r["time"], r["amount"], r["days"])
    if _ai["for"] != key or _ai["state"] == "error":
        _ai.update(state="running", text="", error="")
        _ai["for"] = key
        threading.Thread(target=_ai_work, args=(r, key), daemon=True).start()
    return {"quick": quick_explain(r), **{k: _ai[k] for k in ("state", "text", "error")}, "model": OLLAMA_MODEL}


@api.get("/explain")
def explain_status():
    return {**{k: _ai[k] for k in ("state", "text", "error")}, "model": OLLAMA_MODEL}


BASE_MODEL = "qwen3:4b-instruct"


# ---------------- Ask: chat that analyses before answering ----------------
class ChatIn(BaseModel):
    message: str
    files: list[dict] = []


@api.post("/chat")
def chat_ask(c: ChatIn):
    msg = c.message.strip()[:4000]
    if not msg and not c.files:
        raise HTTPException(400, "Type a question or attach a file")
    if len(c.files) > chat.MAX_FILES:
        raise HTTPException(400, f"At most {chat.MAX_FILES} files at a time")
    started = chat.ask(msg or "Please analyse the attached file(s) for me.", c.files)
    if not started:
        raise HTTPException(409, "I'm still answering your previous question")
    return {"job": chat.status()}


@api.get("/chat")
def chat_get(after: int = 0, history: int = 0):
    out = {"job": chat.status(after)}
    if history:
        out["history"] = chat.history()
    return out


@api.delete("/chat")
def chat_clear():
    chat.clear()
    return {"ok": True}


# ---------------- Journal: Claude's investment journal (data/advisor.db) ----------------
@api.get("/journal")
def journal_get():
    return advisor_db.journal()


def stockbot_system():
    txt = (ROOT / "Modelfile").read_text(encoding="utf-8")
    return txt.split('SYSTEM """', 1)[1].rsplit('"""', 1)[0].strip()


app.include_router(api)


# ---------------- web app ----------------
@app.get("/")
def index():
    return FileResponse(WEB / "index.html", headers={"cache-control": "no-cache"})


@app.get("/{path:path}")
def static(path: str):
    p = (WEB / path).resolve()
    if not str(p).startswith(str(WEB.resolve())) or not p.is_file():
        return FileResponse(WEB / "index.html", headers={"cache-control": "no-cache"})
    headers = {"cache-control": "no-cache"}
    if p.name == "sw.js":
        headers["service-worker-allowed"] = "/"
    return FileResponse(p, headers=headers)


# ---------------- schedule ----------------
SLOTS = [(9, 0, "pre-market"), (14, 50, "after close")]   # inside StockBot's hours (claude_fast.WORK_HOURS)
_done = set()


def next_run_text():
    t = A.now_ist()
    if A.market_open(t):
        return "every 30 min while the market is open"
    for h, m, label in SLOTS:
        if t.weekday() < 5 and (t.hour, t.minute) < (h, m):
            return f"{h:02d}:{m:02d} ({label})"
    return "09:00 next trading day"


def scheduler():
    time.sleep(5)
    if claude_fast.stockbot_hours():
        rep = store.latest_report()
        if not rep or time.time() - _report_age(rep) > 6 * 3600:
            print(f"[{A.now_ist():%H:%M}] first analysis (no recent report)")
            A.build_report()
        c = store.latest_coach()
        if not c or not c["created"].startswith(A.now_ist().strftime("%Y-%m-%d")):
            coach.run()
    while True:
        try:
            t = A.now_ist()
            if not claude_fast.stockbot_hours(t.replace(tzinfo=None)):
                time.sleep(30)
                continue
            day = t.strftime("%Y-%m-%d")
            run = None
            if t.weekday() < 5:
                for h, m, label in SLOTS:
                    if (t.hour, t.minute) >= (h, m) and (day, label) not in _done and (t.hour - h) < 2:
                        _done.add((day, label))
                        run = label
                if not run and A.market_open(t) and time.time() - A.job_status()["finished"] > 1800:
                    run = "market hours"
            if t.weekday() < 5:
                for h, m in coach.RUN_TIMES:
                    if (t.hour, t.minute) >= (h, m) and (day, "coach", h) not in _done and t.hour - h < 1:
                        _done.add((day, "coach", h))
                        print(f"[{t:%H:%M}] coach check")
                        coach.run()
            if run and not A.job_status()["running"]:
                print(f"[{t:%H:%M}] analysis: {run}")
                A.build_report(force_fund=(run == "after close" and t.weekday() == 4))
                if run in ("after close", "pre-market"):
                    threading.Thread(target=quant.warm, daemon=True).start()
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        time.sleep(30)


def _report_age(rep):
    try:
        return time.mktime(time.strptime(rep["created"], "%Y-%m-%d %H:%M"))
    except Exception:  # noqa: BLE001
        return 0


# ---------------- startup ----------------
def tailscale_name():
    exe = shutil.which("tailscale") or r"C:\Program Files\Tailscale\tailscale.exe"
    try:
        out = subprocess.run([exe, "status", "--json"], capture_output=True, text=True, timeout=5)
        return json.loads(out.stdout)["Self"]["DNSName"].rstrip(".") or None
    except Exception:  # noqa: BLE001
        return None


def banner(show_key=None):
    if show_key is None:
        show_key = bool(getattr(sys.stdout, "isatty", lambda: False)())
    ts = tailscale_name()
    url = f"https://{ts}:{HTTPS_PORT}" if ts else f"http://localhost:{PORT}"
    print("\n" + "=" * 64)
    print("  StockBot is running")
    print("=" * 64)
    print(f"  Phone (Tailscale): {url}")
    print(f"  This laptop:       http://localhost:{PORT}")
    if show_key:
        login = f"{url}/#login={TOKEN}"
        try:
            import qrcode
            qr = qrcode.QRCode(border=1)
            qr.add_data(login)
            qr.print_ascii(invert=True)
            print("  Scan with your phone camera. Keep this private: it opens your StockBot.")
        except Exception:  # noqa: BLE001
            pass
        print(f"  Login link: {login}")
        if not ts:
            print("  Tailscale not found: install it on laptop + phone to use StockBot away from home.")
    else:
        print("  Login link / QR code: run show_login.bat")
    print("=" * 64 + "\n")


if __name__ == "__main__":
    if "--login" in sys.argv:
        banner(show_key=True)
        sys.exit(0)
    banner()
    threading.Thread(target=scheduler, daemon=True).start()
    # 127.0.0.1 only: reachable from this laptop and through `tailscale serve` (your devices), nothing else
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
