"""Ask StockBot: a chat that analyses before it answers.

For every question it first collects real data, and only then lets the local AI write the answer from it:
  1. reads anything you attached: screenshots (text read with OCR), PDF, Word, Excel/CSV, text files
  2. finds the stocks you mention (symbol or name, in the message or the attachment) and runs the full stock
     analysis on each (trend, trade plan, business scores, risk) plus the ML model's tested rank
  3. adds the market mood, your holdings and settings, the Coach's latest to-do list
  4. if you ask "Rs X for N days", runs Find (the tested model) for exactly that
The facts it used are shown with the answer ("What I checked"), so you can see the analysis behind it.
The AI (qwen3:4b-instruct via Ollama, on this laptop) is told to use only those facts and to say when
something is missing instead of guessing.
"""
import base64
import io
import json
import queue
import re
import threading
import time
import traceback
import urllib.request
from pathlib import Path

import pandas as pd

import analysis as A
import claude_fast
import coach
import quant
import store
import universe as U

OLLAMA = "http://127.0.0.1:11434"
MODEL = "qwen3:4b-instruct"   # same model + context size JobBot keeps loaded: no GPU swap (4 GB card)
MAX_FILES, MAX_BYTES, MAX_DOC_CHARS = 4, 12 * 1024 * 1024, 6000
AI_WAIT_SECS = 600            # give up if the AI sends nothing for this long (was 25 min: the phone just sat there)

# JobBot (../job_bot) runs its AI work on the same GPU through the same Ollama, which answers one request at a
# time. During JobBot's automatic job search (about 2 hours, every 5 hours) a chat question queued behind dozens
# of JobBot tasks and timed out. While StockBot answers, it puts a hold on JobBot's GPU workers (the Redis keys
# JobBot itself uses, see job_bot/jobqueue.py hold()): they finish their current task and take no new one.
JOBBOT_REDIS = ("127.0.0.1", 6379)
JOBBOT_GPU_POOLS = ("ai", "browser")
HOLD_NOTE = "Paused: StockBot chat is using the AI"
HOLD_SECS = 900               # the hold expires by itself if StockBot stops in the middle of an answer

SYSTEM = """You are StockBot, a careful stock-market analyst and mentor for a beginner investor in India who buys on Groww.

Before your reply you receive ANALYSIS: facts StockBot just computed (live prices, indicators, a machine-learning
model with its tested accuracy, the user's holdings and settings, text read from their files/screenshots).

Rules:
- Base every claim on ANALYSIS. Never invent prices, returns, news, targets or company facts. If something needed
  is missing (stock not found, file unreadable, no data), say exactly what is missing and what the user can do.
- Think like an analyst: first the key facts (with numbers), then what they mean, then a clear answer.
- Give a concrete answer: BUY / DON'T BUY / HOLD / SELL / WAIT, with quantity, price, stop-loss and time frame
  when relevant. Only for money the user can afford to lose; long-term money goes to index funds/SIP.
- Be honest about odds: quote the model's TESTED numbers (win rate, average, bad case). Never promise profit.
  If the model's edge is weak or the facts conflict, say so and prefer the safer choice.
- For any trade, size it so (entry - stop-loss) x quantity <= you.settings.rule_max_loss_per_trade_rs, and say
  the max loss in rupees. If even 1 share breaks that rule, say the trade is too big for their loss limit.
- Never suggest futures & options, intraday, margin or tips. Always mention a stop-loss for any trade.
- The "short score" and "long score" are rule-based checklists (not tested); the ML model rank IS tested. If they
  disagree, trust the tested model and say they disagree.
- Reply in the same language/style as the user (English or Hinglish). Short sentences, explain jargon in a few
  words. Use this layout:
  **Analysis:** 2-5 bullet points with the key numbers.
  **Answer:** the clear recommendation.
  **Risk:** one or two lines (what can go wrong, the bad case).
- Under 280 words unless the user asks for detail.

Hard rules (breaking them misleads a real person with real money):
- Answer EXACTLY the question asked. If they ask about a stock they own, talk about that stock. Do not push new
  buys unless they ask what to buy.
- Only name a stock if it is in ANALYSIS.stocks, ANALYSIS.find_result or ANALYSIS.you.holdings, and use ONLY its
  numbers from there (price, stop-loss, sector, name). Never take a price from memory or from earlier messages:
  ANALYSIS is newer and always wins. If a stock you'd need is missing, say so.
- Every rupee price you write for a stock must be its ANALYSIS price (or its stop/target from ANALYSIS).
- You cannot place orders, set stop-losses or GTTs in Groww, or change the user's profile, settings or holdings.
  Never say you did or that something "is already set". Stop-losses exist only if the user sets them in Groww.
  To update holdings the user uses More -> Portfolio -> Import (Groww statement) or adds them there.
- Notes marked "Correction from the Claude advisor" in the conversation are verified: follow them.
- The max-loss rule is per TRADE (all shares together), not per share."""

_job = {"running": False, "id": 0, "step": "", "log": [], "text": "", "error": "", "facts": None, "msg_id": None}
_lock = threading.Lock()
_ocr = None


# ---------------- reading attachments ----------------
def _ocr_image(raw):
    global _ocr
    from PIL import Image
    img = Image.open(io.BytesIO(raw)).convert("RGB")
    if max(img.size) > 2000:
        img.thumbnail((2000, 2000))
    if _ocr is None:
        from rapidocr_onnxruntime import RapidOCR
        _ocr = RapidOCR()
    import numpy as np
    res, _ = _ocr(np.array(img))
    if not res:
        return ""
    # rebuild lines: group boxes by their vertical position, left to right
    items = sorted(((b[0][1], b[0][0], t) for b, t, _ in res), key=lambda x: (round(x[0] / 14), x[1]))
    lines, cur, last_y = [], [], None
    for y, x, t in items:
        if last_y is not None and abs(y - last_y) > 14:
            lines.append("  ".join(cur))
            cur = []
        cur.append(t)
        last_y = y
    if cur:
        lines.append("  ".join(cur))
    return "\n".join(lines)


def read_file(name, mime, raw):
    n = (name or "").lower()
    if (mime or "").startswith("image/") or n.endswith((".png", ".jpg", ".jpeg", ".webp", ".bmp")):
        return "screenshot (text read by OCR)", _ocr_image(raw)
    if n.endswith(".pdf") or mime == "application/pdf":
        from pypdf import PdfReader
        r = PdfReader(io.BytesIO(raw))
        return f"PDF, {len(r.pages)} pages", "\n".join((p.extract_text() or "") for p in r.pages[:25])
    if n.endswith(".docx"):
        import docx
        d = docx.Document(io.BytesIO(raw))
        parts = [p.text for p in d.paragraphs if p.text.strip()]
        for t in d.tables:
            for row in t.rows:
                parts.append(" | ".join(c.text.strip() for c in row.cells))
        return "Word document", "\n".join(parts)
    if n.endswith((".xlsx", ".xls")):
        sheets = pd.read_excel(io.BytesIO(raw), sheet_name=None, header=None)
        out = []
        for sn, df in list(sheets.items())[:4]:
            df = df.dropna(how="all").dropna(axis=1, how="all")
            out.append(f"[sheet {sn}]\n" + df.head(80).to_string(index=False, header=False, na_rep=""))
        return "Excel file", "\n".join(out)
    if n.endswith(".csv"):
        df = pd.read_csv(io.BytesIO(raw), header=None, on_bad_lines="skip")
        return "CSV file", df.head(120).to_string(index=False, header=False, na_rep="")
    try:
        return "text file", raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("unsupported file type (use a screenshot, PDF, Word, Excel, CSV or text file)")


# ---------------- understanding the question ----------------
_ALIASES = {"zomato": "ETERNAL", "tata motors": "TMPV", "airtel": "BHARTIARTL", "l&t": "LT", "larsen": "LT",
            "sbi": "SBIN", "state bank": "SBIN", "hul": "HINDUNILVR", "hdfc bank": "HDFCBANK", "icici bank": "ICICIBANK",
            "kotak": "KOTAKBANK", "axis bank": "AXISBANK", "bajaj finance": "BAJFINANCE", "bajaj finserv": "BAJAJFINSV",
            "tata steel": "TATASTEEL", "tata power": "TATAPOWER", "tata consumer": "TATACONSUM", "mahindra": "M&M",
            "hero": "HEROMOTOCO", "jio": "JIOFIN", "ltimindtree": "LTM", "nifty bees": "NIFTYBEES", "niftybees": "NIFTYBEES",
            "nifty etf": "NIFTYBEES", "gold etf": "GOLDBEES", "gold bees": "GOLDBEES", "silver etf": "SILVERBEES",
            "paytm": "PAYTM", "policybazaar": "POLICYBZR", "hindustan aeronautics": "HAL", "bharat electronics": "BEL",
            "coal india": "COALINDIA", "lic": "LICI", "life insurance": "LICI", "recl": "RECLTD",
            "rec ltd": "RECLTD", "rec limited": "RECLTD", "infosys": "INFY", "reliance": "RELIANCE", "indian oil": "IOC", "dmart": "DMART", "d-mart": "DMART", "vedanta": "VEDL"}
_STOP = {"BUY", "SELL", "HOLD", "NSE", "BSE", "ETF", "SIP", "IPO", "RSI", "FD", "EMI", "USA", "GDP", "PE", "EPS", "ATR",
         "VIX", "NIFTY", "SENSEX", "OK", "AI", "MACD", "SMA", "EMA", "INR", "RS", "USD", "CAGR", "ROE", "GTT", "SL",
         "THE", "AND", "FOR", "WHAT", "WHY", "HOW", "PLEASE", "NOW", "TODAY", "SEBI", "RBI", "LTCG", "STCG", "TDS", "PDF",
         "KYA", "HAI", "MERA", "MUJHE", "BATAO", "NO", "YES", "MF", "NAV", "IT", "PSU", "GST", "Q1", "Q2", "Q3", "Q4"}


def _alias_map():
    names = {}
    first = {}
    for sym, name, _ in list(U.STOCKS) + list(U.ETFS):
        nm = re.sub(r"\(.*?\)", "", name).strip().lower()
        names[nm] = sym
        w = nm.split()[0]
        first.setdefault(w, set()).add(sym)
    m = {k: v for k, v in names.items() if len(k) >= 3}
    for w, syms in first.items():
        if len(syms) == 1 and len(w) >= 4 and w not in ("india", "indian", "bank", "power", "hindustan", "bharat", "united"):
            m.setdefault(w, next(iter(syms)))
    m.update(_ALIASES)
    return m


ALIAS = _alias_map()
KNOWN = {s for s, _, _ in U.STOCKS} | {s for s, _, _ in U.ETFS}


def find_symbols(text, loose=True, limit=4):
    """Stocks mentioned in text. Short symbols (<=4 letters) must be written in CAPS to avoid matching words."""
    found = []
    low = " " + re.sub(r"[^\w&\- ]", " ", text.lower()) + " "
    for alias, sym in sorted(ALIAS.items(), key=lambda x: -len(x[0])):
        if f" {alias} " in low and sym not in found:
            found.append(sym)
    for tok in re.findall(r"[A-Za-z][A-Za-z&\-]{1,14}", text):
        up = tok.upper()
        if up in KNOWN and up not in found and (tok.isupper() or len(up) > 4) and up not in _STOP:
            found.append(up)
    for tok in re.findall(r"\b[A-Z][A-Z&\-]{2,14}\b", text):   # Groww short names: RECL -> RECLTD
        for cand in (tok + "TD", tok[:-1] + "LTD" if tok.endswith("L") else ""):
            if cand in KNOWN and cand not in found:
                found.append(cand)
    extra = []
    if loose:   # unknown CAPS words may be other NSE stocks: try them (checked later against Yahoo)
        for tok in re.findall(r"\b[A-Z][A-Z&\-]{2,14}\b", text):
            if tok not in KNOWN and tok not in _STOP and tok not in found and tok not in extra and \
                    tok + "TD" not in found and (tok[:-1] + "LTD") not in found:
                extra.append(tok)
    return found[:limit], extra[:2]


_AMT = re.compile(r"(?:₹|rs\.?|inr)?\s*(\d[\d,]*(?:\.\d+)?)\s*(k|thousand|hazaar|hazar|lakh|lac|l)?\b", re.I)
_DUR = re.compile(r"(\d+)\s*(days?|din|weeks?|hafte|months?|mahine|mahina|years?|saal)\b", re.I)


_BUY_Q = re.compile(r"\b(what|which|kaun|kya)\b.{0,40}\b(buy|invest|lena|lu|lun|kharid)|"
                    r"\b(buy|invest|kharid)\w*\b.{0,40}\b(what|which|kaun)", re.I)


def find_request(text):
    """(amount, days) if the user asks what to buy with an amount for a time, else None."""
    d = _DUR.search(text)
    if d:
        n, u = int(d.group(1)), d.group(2).lower()
        days = n * (7 if u[0] in "wh" else 30 if u[0] == "m" else 365 if u[0] in "ys" else 1)
    elif _BUY_Q.search(text):
        days = 30            # "what should I buy with 4000?": the coach/model's tested 30-day hold
    else:
        return None
    amount = None
    for m in _AMT.finditer(text):
        if d and d.start(1) <= m.start(1) <= d.end():
            continue          # that's the duration number
        v = float(m.group(1).replace(",", ""))
        mult = (m.group(2) or "").lower()
        v *= 1000 if mult in ("k", "thousand", "hazaar", "hazar") else 100000 if mult in ("lakh", "lac", "l") else 1
        if v >= 500:
            amount = v
            break
    if not amount or not 3 <= days <= 400:
        return None
    return amount, days


# ---------------- analysis ----------------
def _r(x, d=2):
    try:
        return round(float(x), d)
    except (TypeError, ValueError):
        return None


def stock_facts(sym, rep, ranks):
    a = A.analyse_stock(sym, rep)
    i, f = a["ind"], a["fund"]
    out = {
        "symbol": a["sym"], "name": a["name"], "sector": a["sector"], "price": i["price"], "data_date": i.get("date"),
        "change_pct": {k: _r((i.get(k) or 0) * 100, 1) for k in ("chg1d", "chg1w", "chg1m", "chg3m", "chg1y")},
        "trend": {"above_50d_avg": bool(i.get("sma50") and i["price"] > i["sma50"]),
                  "above_200d_avg": bool(i.get("sma200") and i["price"] > i["sma200"]),
                  "rsi": i.get("rsi"), "from_52w_high_pct": _r((i.get("from_hi") or 0) * 100, 1),
                  "volume_vs_normal": i.get("vol_ratio")},
        "app_verdict": a["verdict"],
        "short_term_checklist_score": {"score": a["short"]["score"], "signal": a["short"]["signal"], "why": a["short"]["why"][:6]},
        "long_term_checklist_score": {"score": a["long"]["score"], "view": a["long"]["view"], "why": a["long"]["why"][:6]},
        "risk": {"level": a["risk"]["level"], "yearly_volatility_pct": _r((i.get("vol") or 0) * 100, 0),
                 "worst_fall_pct": _r((i.get("max_dd") or 0) * 100, 0), "beta": i.get("beta"),
                 "max_share_of_portfolio_pct": a["risk"]["max_alloc_pct"]},
        "swing_trade_plan": {k: a["plan"].get(k) for k in ("entry", "stop", "target1", "target2", "hold", "rule")},
        "fundamentals": {"pe": _r(f.get("trailingPE"), 1), "roe_pct": _r((f.get("returnOnEquity") or 0) * 100, 0),
                         "debt_to_equity": _r(f.get("debtToEquity"), 0), "profit_growth_pct": _r((f.get("earningsGrowth") or 0) * 100, 0),
                         "revenue_growth_pct": _r((f.get("revenueGrowth") or 0) * 100, 0), "dividend_yield_pct": f.get("dividendYield")},
        "analysts": {"avg_target": a["analyst"]["target"], "view": a["analyst"]["view"], "count": a["analyst"]["count"]},
        "what_10000_became": {p["period"]: p["value"] for p in a["past"]},
    }
    rk = (ranks or {}).get(a["sym"])
    if rk:
        out["ml_model_tested_rank"] = rk
    elif ranks is not None:
        out["ml_model_tested_rank"] = "not in the model's universe (~110 large caps): no tested prediction"
    return out


def model_ranks(H=21, progress=lambda m: None):
    """Today's ML rank of every universe stock for H trading days, with what such ranks really did in testing.
    The first chat of the day may download prices (~30-60 s); after that it's instant."""
    try:
        panel, nifty, _ = quant.get_data(max_age=1800, progress=progress)
        m = quant.model_for(H, progress)
        last = panel[panel["date"] == panel["date"].max()].dropna(subset=quant.FEATURES).copy()
        last["pred"] = m["reg"].predict(last[quant.FEATURES].astype("float32"))
        last["pct"] = last["pred"].rank(pct=True)
        t = m["test"]
        out = {}
        for _, r in last.iterrows():
            b = next((b for b in t["buckets"] if b["lo"] <= r["pct"] < b["hi"]), t["buckets"][-1])
            out[r["sym"]] = {"horizon_trading_days": H, "rank_among_large_caps_pct": round(float(r["pct"]) * 100),
                             "group": b["name"], "tested_avg_return_pct": round(b["mean"] * 100, 1),
                             "tested_win_rate_pct": round(b["win"] * 100), "tested_bad_case_pct": round(b["p10"] * 100, 1),
                             "test_period": f"{t['test_from']} to {t['test_to']}"}
        return out
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        return None


def market_facts(rep):
    if not rep:
        return {"note": "no market report yet"}
    idx = {i["name"]: {"price": i["price"], "day_pct": _r((i.get("chg1d") or 0) * 100, 2), "month_pct": _r((i.get("chg1m") or 0) * 100, 1)}
           for i in rep["indices"]}
    secs = sorted(rep.get("sectors", []), key=lambda s: -(s.get("chg1m") or 0))
    return {"as_of": rep["created"], "regime": rep["regime"]["label"], "mood": rep["regime"]["mood"],
            "advice": rep["regime"]["advice"], "notes": rep["regime"]["notes"], "indices": idx,
            "strongest_sectors_1m": [s.get("name") for s in secs[:3]], "weakest_sectors_1m": [s.get("name") for s in secs[-3:]]}


def user_facts(live=False):
    s = store.settings()
    hs = store.holdings()
    rows = []
    q = A.quotes(sorted({h["sym"] for h in hs})) if (live and hs) else {}
    for h in hs:
        r = {"symbol": h["sym"], "qty": h["qty"], "avg_buy": h["avg"], "type": h.get("kind") or "long"}
        for k in ("stop", "target", "sell_by"):
            if h.get(k):
                r[k] = h[k]
        p = (q.get(h["sym"]) or {}).get("price")
        if p:
            r.update(price_now=p, pnl_rs=round((p - h["avg"]) * h["qty"]), pnl_pct=round((p / h["avg"] - 1) * 100, 1))
        rows.append(r)
    return {"settings": {"money_to_invest_rs": s["capital"], "monthly_sip_rs": s["monthly"], "risk_profile": s["risk_profile"],
                         "money_ok_to_lose_rs": s["loss_ok"], "has_emergency_fund": s["emergency_ok"],
                         "monthly_expenses_rs": s["monthly_expenses"],
                         "rule_max_loss_per_trade_rs": round(float(s["loss_ok"] or 0) * coach.MAX_LOSS_SHARE),
                         "rule_trade_money_total_rs": round(float(s["loss_ok"] or 0) * 2)},
            "holdings": rows, "closed_trades": coach.summary()["closed"], "realized_pnl_rs": coach.summary()["realized"]}


def coach_facts():
    c = store.latest_coach()
    if not c:
        return None
    return {"at": c["created"], "headline": c["headline"],
            "cards": [{"kind": a["kind"], "title": a["title"]} for a in c["actions"][:6]]}


def find_facts(r):
    t = r["test"]
    k = f"k{min([1, 2, 3, 5], key=lambda x: abs(x - max(1, len(r['picks']))))}"
    bt = t.get(k, {})
    return {"amount_rs": r["amount"], "days": r["days"], "risk": r["risk"],
            "picks": [{"symbol": p["sym"], "name": p["name"], "qty": p["qty"], "price": p["price"], "stop_loss": p["stop"],
                       "tested_avg_return_pct": round(p["tested_avg"] * 100, 1), "patterns": p["patterns"][:3]} for p in r["picks"]],
            "money_after": r["outcome"], "fixed_deposit_instead_rs": r["fd"],
            "model_has_tested_edge": r["edge"], "app_verdict": r["verdict"],
            "tested": {"period": f"{t['test_from']} to {t['test_to']}", "made_money_pct": round(bt.get("win", 0) * 100),
                       "beat_nifty_pct": round(bt.get("beat_nifty", 0) * 100), "avg_return_pct": round(bt.get("mean", 0) * 100, 2),
                       "nifty_avg_pct": round(bt.get("nifty_mean", 0) * 100, 2), "worst_pct": round(bt.get("worst", 0) * 100, 1)}}


def gather(message, files, progress, quick=False):
    """Facts for the answer. quick=True (Claude's fast path) skips the slow parts (ML model ranks, the full
    per-stock analysis, the trade-finder model, about a minute) and gives the latest report's numbers for
    the stocks named; Claude can search the web for the rest."""
    facts = {"today_ist": A.now_ist().strftime("%Y-%m-%d %H:%M"), "market_open_now": A.market_open()}
    doc_text = ""
    if files:
        facts["attachments"] = []
        for fobj in files[:MAX_FILES]:
            name = (fobj.get("name") or "file")[:80]
            progress(f"Reading your file: {name}")
            try:
                raw = base64.b64decode(fobj.get("data", "").split(",")[-1])
                if len(raw) > MAX_BYTES:
                    raise ValueError("file too big (max 12 MB)")
                kind, text = read_file(name, fobj.get("type", ""), raw)
                text = re.sub(r"[ \t]+", " ", text or "").strip()
                progress(f"  {kind}: {len(text):,} characters of text found")
                facts["attachments"].append({"file": name, "kind": kind, "text": text[:MAX_DOC_CHARS] or "(no readable text)",
                                             "truncated": len(text) > MAX_DOC_CHARS})
                doc_text += "\n" + text[:20000]
            except Exception as e:  # noqa: BLE001
                progress(f"  couldn't read it: {e}")
                facts["attachments"].append({"file": name, "error": str(e)})

    if re.search(r"holdings statement|holdings\s*\(", doc_text, re.I):
        facts["note_holdings_file"] = ("This attachment shows holdings. The chat cannot change saved holdings; "
                                       "they are in ANALYSIS.you.holdings. To update them: More -> Portfolio -> Import. "
                                       "A Groww statement dated yesterday does not show shares bought today.")
    progress("Checking the market (Nifty trend, fear index, sectors)")
    rep = store.latest_report()
    facts["market"] = market_facts(rep)

    low = message.lower()
    personal = any(w in low for w in ("portfolio", "holding", "my stock", "mera", "mere", "meri", "sell", "bech", "loss",
                                      "profit", "p&l", "stop", "coach", "mujhe", "should i", "kya karu", "kya karun"))
    progress("Looking at your settings and holdings" + (" with live prices" if personal else ""))
    try:
        facts["you"] = user_facts(live=personal)
    except Exception as e:  # noqa: BLE001
        facts["you"] = {"error": str(e)}
    cf = coach_facts()
    if cf:
        facts["coach_latest"] = cf

    syms, extra = find_symbols(message)
    if doc_text:
        dsyms, _ = find_symbols(doc_text, loose=False, limit=6)
        syms += [s for s in dsyms if s not in syms]
    if personal and not syms:
        syms = [h["symbol"] for h in facts["you"].get("holdings", [])][:4]
    syms = syms[:5]
    if quick:
        rows = {r["sym"]: r for r in (rep or {}).get("stocks", [])}
        snap = []
        for sym in syms + extra:
            r = rows.get(sym)
            if r:
                snap.append({k: r.get(k) for k in ("sym", "name", "sector", "price", "chg1d", "chg1w", "chg1m", "chg1y",
                                                   "rsi", "above50", "above200", "pe", "cagr5y") if k in r})
        if snap:
            progress("Latest numbers for " + ", ".join(x["sym"] for x in snap) + " (from today's report)")
        facts["stocks_snapshot"] = snap
        facts["stocks_snapshot_note"] = (f"From StockBot's report of {(rep or {}).get('created', '?')}: chg = fraction "
                                         "(0.01 = 1%), rsi 70+ = stretched. Full analysis was skipped for speed.")
        if find_request(message):
            facts["note_find"] = "The trade-finder model was skipped for speed; StockBot's own answer (below) runs it."
        return facts
    if syms or extra:
        if syms:
            progress("Asking the ML model how it ranks these stocks today (tested on past data)")
        ranks = model_ranks(progress=lambda m: progress("  " + m.strip())) if syms else None
        if syms and ranks is None:
            progress("  (the ML model hasn't loaded today's prices yet: stock checks only, no model rank)")
        facts["stocks"] = []
        for s in syms + extra:
            progress(f"Analysing {s}: price trend, trade plan, business numbers, risk" + (", model rank" if ranks else ""))
            try:
                facts["stocks"].append(stock_facts(s, rep, ranks))
                st = facts["stocks"][-1]
                progress(f"  {st['symbol']} ₹{st['price']:,.2f} · {st['app_verdict'][:70]}")
            except ValueError as e:
                if s in syms:
                    facts["stocks"].append({"symbol": s, "error": str(e)})
                progress(f"  {s}: not found on NSE" if s in extra else f"  {s}: {e}")
            except Exception as e:  # noqa: BLE001
                facts["stocks"].append({"symbol": s, "error": str(e)})
                progress(f"  {s}: error {e}")

    fr = find_request(message)
    if fr:
        amount, days = fr
        risk = {"conservative": "safe", "aggressive": "aggressive"}.get(store.settings()["risk_profile"], "balanced")
        if days > 380:
            facts["note_long_horizon"] = "More than a year: the trading model doesn't apply; long-term money belongs in index funds/SIP."
        else:
            progress(f"Running the tested model for ₹{amount:,.0f} over {days} days (risk: {risk})")
            try:
                r = quant.find(amount, days, risk, progress=lambda m: progress("  " + m.strip()))
                facts["find_result"] = find_facts(r)
            except Exception as e:  # noqa: BLE001
                facts["find_result"] = {"error": str(e)}
                progress(f"  model error: {e}")
    if not syms and not extra and not fr and not files:
        facts["note"] = ("No specific stock or amount was detected in the question. If the user asks about a stock, ask "
                         "for its NSE symbol; if they ask what to buy, ask for the amount and number of days.")
    return facts


# ---------------- the AI ----------------
def _history(limit=4):
    # 'claude' rows are second opinions posted by the Claude advisor (advisor_db.py post); the local
    # model only understands user/assistant, and "@claude" questions are not meant for it.
    rows = store.q("SELECT role, text FROM chat WHERE role IN ('user', 'assistant', 'claude') AND text NOT LIKE '@claude%' "
                   "ORDER BY id DESC LIMIT ?", (limit,))
    out = []
    for r in reversed(rows):
        if r["role"] == "claude":
            out.append({"role": "user", "content": "Correction from the Claude advisor (verified, follow it):\n"
                        + r["text"][:900]})
        else:
            out.append({"role": r["role"], "content": r["text"][:700]})
    return out


def _jobbot_hold(on):
    """Hold (on=True) or release JobBot's GPU workers. Returns True if JobBot's Redis answered.
    A hold JobBot set itself (e.g. while training) is never replaced or removed."""
    try:
        import redis
        r = redis.Redis(host=JOBBOT_REDIS[0], port=JOBBOT_REDIS[1], decode_responses=True,
                        socket_timeout=3, socket_connect_timeout=2)
        for pool in JOBBOT_GPU_POOLS:
            key = f"jb:hold:{pool}"
            if on:
                r.set(key, HOLD_NOTE, ex=HOLD_SECS, nx=True)
            elif r.get(key) == HOLD_NOTE:
                r.delete(key)
        return True
    except Exception:  # noqa: BLE001  (JobBot or Redis not running: nothing to wait for)
        return False


def _ask_ai(message, facts, on_text):
    msgs = [{"role": "system", "content": SYSTEM}] + _history(6)
    msgs.append({"role": "user", "content": "ANALYSIS (computed just now by StockBot):\n"
                 + json.dumps(facts, ensure_ascii=False, default=str)[:15000] + "\n\nMY QUESTION:\n" + message})
    body = json.dumps({"model": MODEL, "messages": msgs, "stream": True,
                       "keep_alive": "6h" if claude_fast.rush_hour() else "10m",   # market hours: stay loaded
                       # num_predict: a looping answer stops after ~1.5 min instead of holding the GPU for 38
                       "options": {"num_ctx": 6144, "temperature": 0.3, "num_predict": 2048}}).encode()
    req = urllib.request.Request(f"{OLLAMA}/api/chat", data=body, headers={"Content-Type": "application/json"})
    text = ""
    with urllib.request.urlopen(req, timeout=AI_WAIT_SECS) as resp:
        for line in resp:
            if not line.strip():
                continue
            d = json.loads(line)
            text += (d.get("message") or {}).get("content", "")
            on_text(text)
            if d.get("done"):
                break
    return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()


# ---------------- fact check of the AI's answer ----------------
# The 4B local model sometimes invents prices (2026-12-08: "LIC ₹1,950" when it was ₹409) or names stocks it has
# no data for. Every answer is checked against the facts; a failing draft is rewritten once, and if it still
# fails the reply carries a visible warning.
_RS = re.compile(r"(?:₹|rs\.?\s?|inr\s?)\s*(\d[\d,]*(?:\.\d+)?)", re.I)
_PRICE_LINE = re.compile(r"price|\bat\b|stop|target|entry|cost|share|buy|sell|trigger|limit|loss", re.I)


def _nums(obj, out):
    if isinstance(obj, bool):
        return
    if isinstance(obj, (int, float)):
        out.add(float(obj))
    elif isinstance(obj, str):
        for m in re.findall(r"\d[\d,]*(?:\.\d+)?", obj):
            try:
                out.add(float(m.replace(",", "")))
            except ValueError:
                pass
    elif isinstance(obj, dict):
        for v in obj.values():
            _nums(v, out)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _nums(v, out)


def _known_symbols(facts):
    syms = {s.get("symbol") for s in facts.get("stocks", []) if not s.get("error")}
    syms |= {p["symbol"] for p in (facts.get("find_result") or {}).get("picks", [])}
    syms |= {h["symbol"] for h in (facts.get("you") or {}).get("holdings", [])}
    return {s for s in syms if s}


def check_answer(text, facts, message=""):
    """(numbers in price lines that aren't in the facts, stocks named that have no facts)."""
    allowed = set()
    _nums(facts, allowed)
    _nums(message, allowed)
    prices = []
    for s in facts.get("stocks", []):
        if s.get("price"):
            plan = s.get("swing_trade_plan") or {}
            prices.append((s["price"], plan.get("stop")))
    for p in (facts.get("find_result") or {}).get("picks", []):
        prices.append((p["price"], p.get("stop_loss")))
    for h in (facts.get("you") or {}).get("holdings", []):
        for p in (h.get("avg_buy"), h.get("price_now")):
            if p:
                prices.append((p, h.get("stop")))
    for p, stop in prices:
        for q in range(1, 101):
            allowed.add(p * q)
            if stop:
                allowed.add(abs(p - stop) * q)
                allowed.add(stop * q)
    bad = []
    for line in text.splitlines():
        if not _PRICE_LINE.search(line):
            continue
        for m in _RS.finditer(line):
            try:
                v = float(m.group(1).replace(",", ""))
            except ValueError:
                continue
            if v < 20:
                continue
            if not any(abs(v - a) <= max(2.0, a * 0.02) for a in allowed):
                bad.append(m.group(0).strip())
    named, _ = find_symbols(text, loose=False, limit=8)
    missing = [s for s in named if s not in _known_symbols(facts)]
    return list(dict.fromkeys(bad)), missing


_FALSE_CLAIM = re.compile(r"\b(is|are)\b[^.\n]{0,25}\bin place\b|already set|already have a stop|built into your trade|"
                          r"\b(profile|holdings?)\b[^.\n]{0,25}\b(is|are|has been|have been)\s+(now\s+)?(fully\s+)?"
                          r"(updated|saved)|\bi('ve| have) (updated|set|placed|added)\b", re.I)
_NEGATED = re.compile(r"\b(isn'?t|aren'?t|not (yet )?(set|in place)|never)\b", re.I)
CLAIM_NOTE = ("⚠️ StockBot can't place orders or change your profile. A stop-loss only works after YOU set it in "
              "Groww (Holdings → stock → Sell → GTT).")


def drop_false_claims(text):
    """Remove lines where the AI says it did something it can't (set a stop-loss, updated your profile)."""
    out, dropped = [], False
    for line in text.splitlines():
        plain = line.replace("**", "")
        if _FALSE_CLAIM.search(plain) and not _NEGATED.search(plain):
            dropped = True
            continue
        out.append(line)
    return ("\n".join(out).rstrip() + "\n\n" + CLAIM_NOTE) if dropped else text


def answer_checked(message, facts, on_text, progress):
    text, check = _answer_checked(message, facts, on_text, progress)
    return drop_false_claims(text), check


def _answer_checked(message, facts, on_text, progress):
    text = _ask_ai(message, facts, on_text)
    bad, missing = check_answer(text, facts, message)
    if not bad and not missing:
        progress("Fact check: every price in the answer matches the data ✓")
        return text, None
    if missing:
        progress("Fact check: the answer named stocks without data (" + ", ".join(missing) + "): fetching their real numbers")
        rep = store.latest_report()
        facts.setdefault("stocks", [])
        for s in missing[:3]:
            try:
                facts["stocks"].append(stock_facts(s, rep, None))
            except Exception as e:  # noqa: BLE001
                facts["stocks"].append({"symbol": s, "error": str(e)})
    if bad:
        progress("Fact check: numbers not found in the data (" + ", ".join(bad[:5]) + "): asking the AI to rewrite")
    fix = ("\n\nYOUR FIRST DRAFT WAS WRONG"
           + (f": these rupee amounts are not in ANALYSIS: {', '.join(bad[:6])}" if bad else "")
           + (f"; it named {', '.join(missing)} without data (their real facts are now in ANALYSIS.stocks)" if missing else "")
           + ". Rewrite the answer using ONLY prices and numbers from ANALYSIS.")
    text2 = _ask_ai(message + fix, facts, on_text)
    bad2, missing2 = check_answer(text2, facts, message)
    if not bad2 and not missing2:
        progress("Fact check after rewrite: OK ✓")
        return text2, {"rewritten": True, "first_draft_problems": bad + missing}
    warn = ("⚠️ **Fact check failed:** " + ", ".join(bad2[:5] + missing2)
            + " could not be matched to real data. Don't act on these numbers; check the live price in Groww"
              " or ask @claude.\n\n")
    progress("Fact check still failing after rewrite: answer marked with a warning")
    return warn + text2, {"rewritten": True, "unverified": bad2 + missing2}


CLAUDE_INBOX = Path(__file__).resolve().parent / "data" / "claude_inbox"


def _save_for_claude(files):
    """Attachments sent with "@claude": write them to data/claude_inbox so Claude can open them."""
    saved = []
    for f in (files or [])[:MAX_FILES]:
        data = f.get("data") or ""
        try:
            raw = base64.b64decode(data.split(",", 1)[1] if "," in data else data)
        except (ValueError, TypeError):
            continue
        CLAUDE_INBOX.mkdir(parents=True, exist_ok=True)
        name = f"{int(time.time() * 1000)}_{re.sub(r'[^A-Za-z0-9._-]', '_', f.get('name') or 'file')[:80]}"
        (CLAUDE_INBOX / name).write_bytes(raw)
        saved.append(name)
    return saved


def _friendly(e):
    if "timed out" in str(e).lower():
        return (f"The local AI was busy and sent nothing for {AI_WAIT_SECS // 60} minutes. "
                "Ask again in a little while, or start your message with @claude for Claude's answer.")
    if "11434" in str(e) or "refused" in str(e).lower():
        return f"The local AI didn't answer ({e}). Is Ollama running?"
    return str(e)


def _local(message, facts, on_text, p):
    """The local AI's fact-checked answer, with JobBot's GPU work paused meanwhile."""
    try:
        if _jobbot_hold(True):
            p("Asked JobBot to pause its AI work so your question goes first (its current task finishes first)")
        p("Writing the answer from these facts (local AI on your laptop)")
        text, check = answer_checked(message, facts, on_text, p)
    finally:
        _jobbot_hold(False)
    if not text:
        raise RuntimeError("the AI returned an empty answer")
    if check:
        facts["fact_check"] = check
    return text


def _claude(message, facts, qid, p):
    """Claude's fast answer from the same facts (+ the advisor journal), posted as a 'claude' chat row."""
    if (_job.get("claude") or {}).get("state") in ("thinking", "done"):
        return True
    _job["claude"] = {"state": "thinking", "text": ""}
    p("Asking Claude for a fast answer (same facts + your journal; it may search the news)")
    try:
        text, secs = claude_fast.ask(message, facts, _history(6))
    except Exception as e:  # noqa: BLE001
        _job["claude"] = {"state": "error", "text": str(e)[:300]}
        p(f"Claude couldn't answer: {str(e)[:200]}")
        return False
    store.x("INSERT INTO chat (created, role, text, meta) VALUES (?, 'claude', ?, ?)",
            (time.time(), text, json.dumps({"by": "claude-fast", "q": qid, "secs": secs})))
    _job["claude"] = {"state": "done", "text": text, "secs": secs}
    p(f"Claude answered in {secs:.0f} s ✓")
    return True


# Rush time: Claude answers first and the local AI's own answer is worked out afterwards, one at a time,
# without making the user wait (it is added to the chat, folded, when ready).
_bg = queue.Queue()


def _bg_worker():
    while True:
        message, files, qid = _bg.get()
        if not claude_fast.stockbot_hours():
            continue                       # StockBot's hours ended: Claude's answer stands
        try:
            facts = gather(message, files, lambda m: None)     # the full analysis, then the local AI
            text = _local(message, facts, lambda t: None, lambda m: None)
            store.x("INSERT INTO chat (created, role, text, meta) VALUES (?, 'assistant', ?, ?)",
                    (time.time(), text, json.dumps({"facts": facts, "background": True, "q": qid}, default=str)))
        except Exception:  # noqa: BLE001
            traceback.print_exc()


threading.Thread(target=_bg_worker, daemon=True, name="local-ai-background").start()


def ask(message, files):
    """Answer a chat message. Inside StockBot's hours (Mon-Fri 9:00-15:00) Claude answers at once and the local AI
    follows in the background (or answers itself if Claude fails). "@claude ..." and anything outside those hours
    → only Claude answers (the local AI is JobBot's then)."""
    to_claude = message.lower().startswith("@claude") or not claude_fast.stockbot_hours()
    rush = not to_claude
    with _lock:
        if _job["running"]:
            return False
        _job.update(running=True, id=_job["id"] + 1, step="Starting", log=[], text="", error="", facts=None,
                    msg_id=None, claude=None, mode="claude" if to_claude else "rush" if rush else "local")
    names = [(f.get("name") or "file")[:80] for f in (files or [])[:MAX_FILES]]
    meta = {"files": names}
    if to_claude:
        meta.update(to="claude", saved=_save_for_claude(files))
    qid = store.x("INSERT INTO chat (created, role, text, meta) VALUES (?, 'user', ?, ?)",
                  (time.time(), message, json.dumps(meta)))
    question = re.sub(r"^@claude[\s:,]*", "", message, flags=re.I)

    def work():
        p = quant.logger(_job)
        try:
            if to_claude or rush:
                facts = gather(question, files, p, quick=True)
                _job["facts"] = facts
                if _claude(question, facts, qid, p):
                    if not to_claude:
                        _bg.put((question, files, qid))
                        p("StockBot's own AI will answer in the background (folded below Claude's answer)")
                    p("Done ✓")
                    return
                if to_claude:
                    off = "" if claude_fast.stockbot_hours() else " (StockBot's own AI works Mon-Fri 9:00-15:00)"
                    raise RuntimeError("Claude couldn't answer right now" + off + ": " + _job["claude"]["text"])
                p("Falling back to the local AI")
            facts = gather(question, files, p)
            _job["facts"] = facts
            timer = threading.Timer(claude_fast.FALLBACK_SECS, lambda: _job["running"] and _claude(question, facts, qid, p))
            timer.daemon = True
            timer.start()
            try:
                text = _local(question, facts, lambda t: _job.update(text=t), p)
            finally:
                timer.cancel()
            _job["text"] = text
            _job["msg_id"] = store.x("INSERT INTO chat (created, role, text, meta) VALUES (?, 'assistant', ?, ?)",
                                     (time.time(), text, json.dumps({"facts": facts}, default=str)))
            p("Done ✓")
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            _job["error"] = _friendly(e)
            p(f"ERROR: {_job['error']}")
        finally:
            _job["running"] = False

    threading.Thread(target=work, daemon=True).start()
    return True


def status(after=0):
    d = {k: v for k, v in _job.items() if k not in ("log", "facts")}
    d["log"], d["log_n"] = _job["log"][after:], len(_job["log"])
    if not _job["running"]:
        d["facts"] = _job["facts"]
    return d


def history(limit=60):
    rows = store.q("SELECT id, created, role, text, meta FROM chat ORDER BY id DESC LIMIT ?", (limit,))
    out = []
    for r in reversed(rows):
        meta = json.loads(r["meta"] or "{}")
        out.append({"id": r["id"], "role": r["role"], "text": r["text"], "files": meta.get("files"),
                    "facts": meta.get("facts"), "background": meta.get("background"), "secs": meta.get("secs"), "time": time.strftime("%d %b %H:%M", time.localtime(r["created"]))})
    return out


def clear():
    store.x("DELETE FROM chat")
