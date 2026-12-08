"""Your holdings: value, profit/loss, risk, concentration and a suggestion per stock.
Holdings are typed in by you or imported from Groww's holdings statement (Excel/CSV): StockBot never
logs in to Groww and never places orders."""
import base64
import csv
import io
import math
import re

import numpy as np
import pandas as pd
import yfinance as yf

import analysis as A
import store
import universe as U


def advice(h, s):
    """One suggestion for a holding, from its scores (s = the stock's row in today's report, or None)."""
    gain = h["gain_pct"]
    if s is None:
        return "No score (not in the daily list): open it in the Stock tab for a full analysis."
    st, lt = s["short"]["score"], s["long"]["score"]
    if gain is not None and gain > 0.5 and (s.get("rsi") or 50) > 72:
        return "Up a lot and overbought: consider booking 25-30% profit, keep the rest."
    if not s["above200"] and st < 40 and lt < 50:
        return "Weak business scores and falling trend: review it; exit if it breaks your stop-loss."
    if not s["above200"] and st < 40:
        return "Good company in a falling trend: hold, don't add until it climbs back above its 200-day average."
    if lt >= 62 and st >= 55:
        return "Strong on both: hold, add on dips."
    if lt >= 60:
        return "Quality stock: hold for the long term."
    if st >= 65:
        return "Price trend strong: hold with a trailing stop-loss."
    return "Hold, nothing urgent."


def analyse():
    rows = store.holdings()
    if not rows:
        return {"holdings": [], "total": {}, "warnings": [], "sectors": []}
    rep = store.latest_report() or {}
    scored = {s["sym"]: s for s in rep.get("stocks", [])}
    syms = sorted({r["sym"] for r in rows})
    qs = A.quotes(syms)
    out, total_inv, total_val, day = [], 0.0, 0.0, 0.0
    for r in rows:
        q = qs.get(r["sym"], {})
        price = q.get("price")
        inv = r["qty"] * r["avg"]
        val = r["qty"] * price if price else inv
        h = {"id": r["id"], "sym": r["sym"], "name": U.NAME_OF.get(r["sym"], r["sym"]), "qty": r["qty"],
             "avg": r["avg"], "price": price, "invested": round(inv, 2), "value": round(val, 2),
             "gain": round(val - inv, 2), "gain_pct": (val / inv - 1) if inv else None,
             "chg1d": q.get("chg1d"), "sector": U.SECTOR_OF.get(r["sym"], "Other"), "bought": r["bought"]}
        s = scored.get(r["sym"])
        h["short_score"] = s["short"]["score"] if s else None
        h["long_score"] = s["long"]["score"] if s else None
        h["risk"] = s["risk"]["level"] if s else None
        h["stop"] = s["plan"]["stop"] if s else None
        h["advice"] = advice(h, s)
        out.append(h)
        total_inv += inv
        total_val += val
        if price and q.get("chg1d") is not None:
            day += val - val / (1 + q["chg1d"])
    for h in out:
        h["weight"] = h["value"] / total_val if total_val else 0
    sectors = {}
    for h in out:
        sectors[h["sector"]] = sectors.get(h["sector"], 0) + h["weight"]
    sectors = sorted(({"sector": k, "weight": round(v, 4)} for k, v in sectors.items()), key=lambda x: -x["weight"])

    # portfolio risk from 1 year of daily returns
    risk = {}
    try:
        hist = {s: qs[s]["hist"] for s in syms if "hist" in qs.get(s, {})}
        if len(hist) < len(syms):
            data = A.download([U.yahoo(s) for s in syms if s not in hist] + [U.NIFTY], period="1y")
            for s in syms:
                if s not in hist and U.yahoo(s) in data:
                    hist[s] = data[U.yahoo(s)]["Close"]
            nifty = data.get(U.NIFTY)
        else:
            nifty = A.download([U.NIFTY], period="1y").get(U.NIFTY)
        w = {s: sum(h["weight"] for h in out if h["sym"] == s) for s in hist}
        rets = pd.DataFrame({s: hist[s].pct_change() for s in hist}).dropna(how="all").fillna(0).iloc[-250:]
        port = (rets * pd.Series(w)).sum(axis=1)
        vol = float(port.std() * math.sqrt(252))
        cum = (1 + port).cumprod()
        risk = {"vol": round(vol, 4), "max_dd": round(float((cum / cum.cummax() - 1).min()), 4),
                "var95_day": round(float(-np.percentile(port, 5)), 4),
                "var95_amt": round(float(-np.percentile(port, 5)) * total_val, 0),
                "ret1y": round(float(cum.iloc[-1] - 1), 4)}
        if nifty is not None:
            n = nifty["Close"].pct_change().reindex(port.index).fillna(0)
            if n.var() > 0:
                risk["beta"] = round(float(port.cov(n) / n.var()), 2)
            risk["nifty1y"] = round(float((1 + n).prod() - 1), 4)
    except Exception:  # noqa: BLE001
        pass

    warnings = []
    for h in out:
        if h["weight"] > 0.2:
            warnings.append(f"{h['sym']} is {h['weight'] * 100:.0f}% of your portfolio: more than 20% in one stock is risky.")
    for s in sectors:
        if s["weight"] > 0.35 and len(out) > 1:
            warnings.append(f"{s['sector']} is {s['weight'] * 100:.0f}% of your portfolio: spread across more sectors.")
    if len(out) < 5:
        warnings.append("Fewer than 5 stocks: consider an index ETF (NIFTYBEES) as the core for diversification.")
    if risk.get("beta", 1) > 1.25:
        warnings.append(f"Portfolio beta {risk['beta']}: it moves more than the market (bigger falls in corrections).")
    if len(out) > 25:
        warnings.append("More than 25 stocks: hard to track; an index fund would do the same job cheaper.")
    total = {"invested": round(total_inv, 2), "value": round(total_val, 2), "gain": round(total_val - total_inv, 2),
             "gain_pct": (total_val / total_inv - 1) if total_inv else 0, "day": round(day, 2), "count": len(out)}
    out.sort(key=lambda h: -h["value"])
    return {"holdings": out, "total": total, "warnings": warnings, "sectors": sectors, "risk": risk}


# ---------------- import from Groww ----------------
NAME_INDEX = None


def _norm(s):
    s = (s or "").lower().replace("limited", "").replace("ltd", "").replace("&", "and")
    return re.sub(r"[^a-z0-9]", "", s)


def resolve(name="", isin="", symbol=""):
    """Turn a Groww row (stock name / ISIN / symbol) into an NSE symbol."""
    global NAME_INDEX
    if symbol:
        return symbol.strip().upper().replace(".NS", "")
    if NAME_INDEX is None:
        NAME_INDEX = {_norm(n): s for s, n, _ in U.STOCKS + U.ETFS}
    key = _norm(name)
    if key in NAME_INDEX:
        return NAME_INDEX[key]
    for k, s in NAME_INDEX.items():
        if k and (k in key or key in k):
            return s
    for query in (isin, name):
        if not query:
            continue
        try:
            res = yf.Search(query, max_results=8).quotes
            for r in res:
                if str(r.get("symbol", "")).endswith(".NS"):
                    return r["symbol"][:-3]
            for r in res:
                if str(r.get("symbol", "")).endswith(".BO"):
                    return r["symbol"]
        except Exception:  # noqa: BLE001
            pass
    return None


def _num(v):
    try:
        return float(str(v).replace(",", "").replace("₹", "").strip())
    except ValueError:
        return None


def parse_import(filename, b64):
    """Rows from a Groww holdings statement (.xlsx) or any CSV with name/ISIN/symbol, quantity, avg price."""
    raw = base64.b64decode(b64)
    if filename.lower().endswith((".xlsx", ".xls")):
        df = pd.read_excel(io.BytesIO(raw), header=None, dtype=str)
        table = df.fillna("").values.tolist()
    else:
        table = list(csv.reader(io.StringIO(raw.decode("utf-8-sig", "replace"))))
    head_i, cols = None, {}
    for i, row in enumerate(table[:40]):
        low = [str(c).strip().lower() for c in row]
        if any("quantity" in c or c in ("qty", "shares") for c in low):
            head_i = i
            for j, c in enumerate(low):
                if "isin" in c:
                    cols["isin"] = j
                elif c in ("symbol", "ticker", "trading symbol", "nse symbol"):
                    cols["symbol"] = j
                elif ("name" in c or c in ("stock", "company", "instrument", "scrip")) and "name" not in cols:
                    cols["name"] = j
                elif ("quantity" in c or c in ("qty", "shares")) and "qty" not in cols:
                    cols["qty"] = j
                elif ("average" in c or "avg" in c or "buy price" in c) and "avg" not in cols:
                    cols["avg"] = j
            break
    if head_i is None or "qty" not in cols or "avg" not in cols:
        raise ValueError("Couldn't find the Quantity and Average price columns. On Groww: Profile → Reports → "
                         "Holdings statement (Excel), then import that file.")
    found, missed = [], []
    for row in table[head_i + 1:]:
        get = lambda k: str(row[cols[k]]).strip() if k in cols and cols[k] < len(row) else ""  # noqa: E731
        qty, avg = _num(get("qty")), _num(get("avg"))
        if not qty or not avg:
            continue
        sym = resolve(get("name"), get("isin"), get("symbol"))
        (found if sym else missed).append({"sym": sym, "name": get("name") or get("symbol"), "qty": qty, "avg": avg})
    return found, missed
