"""The analysis engine: market data -> indicators -> scores -> the daily report.

Data: Yahoo Finance (free, NSE prices are ~15 min delayed during market hours).
Everything here is rules + statistics, fully explainable: every score lists the reasons behind it.
Not investment advice: StockBot is a research assistant, you decide and you place the orders on Groww.
"""
import math
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import yfinance as yf

import store
import universe as U

IST = timezone(timedelta(hours=5, minutes=30))
RF = 0.06                       # risk-free rate (Indian T-bills ~6%)
FUND_MAX_AGE = 3 * 86400        # fundamentals change quarterly: refresh every 3 days
yf.set_tz_cache_location(str(Path(__file__).parent / "data" / "yfcache"))

_yf_lock = threading.Lock()     # yfinance's own caches don't like many threads downloading at once


def now_ist():
    return datetime.now(IST)


def market_open(t=None):
    t = t or now_ist()
    return t.weekday() < 5 and (9, 15) <= (t.hour, t.minute) <= (15, 30)


def f(v, nd=2):
    """JSON-safe rounded float (None for NaN/inf)."""
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    if math.isnan(v) or math.isinf(v):
        return None
    return round(v, nd)


# ---------------- data ----------------
def adjust_jumps(df, limit=0.35):
    """Demergers and other corporate actions that Yahoo doesn't adjust show up as fake one-day crashes
    (e.g. -40% or more). Splice them out: scale the prices before the jump so the series is continuous."""
    c = df["Close"]
    lr = np.log(c / c.shift())
    jumps = lr[lr.abs() > limit]
    if jumps.empty or c.name and str(c.name).startswith("^"):
        return df
    df = df.copy()
    for d, v in jumps.items():
        k = float(np.exp(v))
        mask = df.index < d
        for col in ("Open", "High", "Low", "Close"):
            df.loc[mask, col] = df.loc[mask, col] * k
    return df


def download(symbols, period="5y"):
    """{yahoo symbol: DataFrame(Open, High, Low, Close, Volume)} for every symbol that has data."""
    out = {}
    symbols = list(dict.fromkeys(symbols))
    for attempt in range(2):
        todo = [s for s in symbols if s not in out]
        if not todo:
            break
        with _yf_lock:
            try:
                d = yf.download(todo, period=period, progress=False, auto_adjust=True, threads=True,
                                group_by="ticker")
            except Exception:  # noqa: BLE001
                traceback.print_exc()
                continue
        for s in todo:
            try:
                df = d[s] if isinstance(d.columns, pd.MultiIndex) else d
                df = df.dropna(subset=["Close"])
                if len(df) >= 5:
                    out[s] = df if s.startswith("^") or "=" in s else adjust_jumps(df)
            except KeyError:
                pass
    return out


def fundamentals(sym, force=False):
    """Key ratios from Yahoo (cached 3 days). Missing values stay None."""
    if not force:
        hit = store.get_fund(sym, FUND_MAX_AGE)
        if hit is not None:
            return hit
    keys = ["longName", "sector", "industry", "marketCap", "trailingPE", "forwardPE", "priceToBook",
            "returnOnEquity", "debtToEquity", "profitMargins", "revenueGrowth", "earningsGrowth",
            "dividendYield", "targetMeanPrice", "recommendationKey", "numberOfAnalystOpinions",
            "bookValue", "trailingEps", "currentRatio", "longBusinessSummary"]
    info = {}
    for attempt in range(2):
        try:
            info = yf.Ticker(sym).info or {}
            break
        except Exception:  # noqa: BLE001
            time.sleep(1.5)
    body = {k: info.get(k) for k in keys}
    if body.get("longBusinessSummary"):
        body["longBusinessSummary"] = body["longBusinessSummary"][:600]
    if any(body.get(k) is not None for k in ("trailingPE", "marketCap", "longName")):
        store.put_fund(sym, body)
    return body


def fundamentals_many(syms, force=False):
    with ThreadPoolExecutor(6) as ex:
        return dict(zip(syms, ex.map(lambda s: fundamentals(s, force), syms)))


# ---------------- indicators ----------------
def _rsi(c, n=14):
    d = c.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    rs = up / dn.replace(0, np.nan)
    return 100 - 100 / (1 + rs)


def _atr(df, n=14):
    h, l, c = df["High"], df["Low"], df["Close"]
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()


def _ret(c, n):
    return c.iloc[-1] / c.iloc[-1 - n] - 1 if len(c) > n else None


def _cagr(c, years):
    n = int(252 * years)
    if len(c) < n * 0.95:
        return None
    n = min(n, len(c) - 1)
    return (c.iloc[-1] / c.iloc[-1 - n]) ** (252 / n) - 1


def indicators(df, bench=None):
    """Everything StockBot knows about one price history. bench: the Nifty Close series (for beta)."""
    c, v = df["Close"], df["Volume"].fillna(0)
    last = float(c.iloc[-1])
    sma = lambda n: float(c.rolling(n).mean().iloc[-1]) if len(c) >= n else None  # noqa: E731
    ema12, ema26 = c.ewm(span=12, adjust=False).mean(), c.ewm(span=26, adjust=False).mean()
    macd = ema12 - ema26
    sig = macd.ewm(span=9, adjust=False).mean()
    hist = macd - sig
    rsi = _rsi(c)
    atr = _atr(df)
    lr = np.log(c).diff().dropna()
    r1y = lr.iloc[-252:]
    vol = float(r1y.std() * math.sqrt(252)) if len(r1y) > 20 else None
    downside = float(r1y[r1y < 0].std() * math.sqrt(252)) if (r1y < 0).sum() > 10 else None
    c3 = c.iloc[-756:]
    dd = float((c3 / c3.cummax() - 1).min())
    hi52, lo52 = float(c.iloc[-252:].max()), float(c.iloc[-252:].min())
    m = c.resample("ME").last().pct_change().dropna().iloc[-36:]
    beta = None
    if bench is not None:
        j = pd.concat([c.pct_change(), bench.pct_change()], axis=1, join="inner").dropna().iloc[-252:]
        if len(j) > 60 and j.iloc[:, 1].var() > 0:
            beta = float(j.iloc[:, 0].cov(j.iloc[:, 1]) / j.iloc[:, 1].var())
    avgvol = float(v.iloc[-21:-1].mean()) if len(v) > 21 else 0
    ret1y = _ret(c, 252)
    bb_mid, bb_sd = c.rolling(20).mean(), c.rolling(20).std()
    bbp = (c - (bb_mid - 2 * bb_sd)) / (4 * bb_sd)
    return {
        "price": f(last), "prev": f(c.iloc[-2]) if len(c) > 1 else None,
        "date": c.index[-1].strftime("%Y-%m-%d"),
        "chg1d": f(_ret(c, 1), 4), "chg1w": f(_ret(c, 5), 4), "chg1m": f(_ret(c, 21), 4),
        "chg3m": f(_ret(c, 63), 4), "chg6m": f(_ret(c, 126), 4), "chg1y": f(ret1y, 4),
        "cagr3y": f(_cagr(c, 3), 4), "cagr5y": f(_cagr(c, 5), 4),
        "sma20": f(sma(20)), "sma50": f(sma(50)), "sma200": f(sma(200)),
        "rsi": f(rsi.iloc[-1], 1), "macd": f(macd.iloc[-1], 3), "macd_sig": f(sig.iloc[-1], 3),
        "macd_hist": f(hist.iloc[-1], 3), "macd_hist_prev": f(hist.iloc[-2], 3) if len(hist) > 1 else None,
        "atr": f(atr.iloc[-1]), "atr_pct": f(atr.iloc[-1] / last, 4), "bb_pct": f(bbp.iloc[-1], 3),
        "hi52": f(hi52), "lo52": f(lo52), "from_hi": f(last / hi52 - 1, 4), "from_lo": f(last / lo52 - 1, 4),
        "vol_ratio": f(v.iloc[-1] / avgvol, 2) if avgvol else None,
        "avg_value_cr": f(avgvol * last / 1e7, 1),
        "swing_low": f(df["Low"].iloc[-10:].min()), "swing_high": f(df["High"].iloc[-20:].max()),
        "vol": f(vol, 4), "downside": f(downside, 4), "max_dd": f(dd, 4),
        "sharpe": f((ret1y - RF) / vol, 2) if (ret1y is not None and vol) else None,
        "var95": f(-np.percentile(lr.iloc[-252:], 5), 4) if len(lr) > 60 else None,
        "beta": f(beta, 2), "pos_months": f((m > 0).mean(), 2) if len(m) else None,
        "spark": [f(x) for x in c.iloc[-60:].tolist()],
    }


# ---------------- risk ----------------
def risk_level(ind):
    vol, beta, dd = ind.get("vol") or 0.3, ind.get("beta") or 1, ind.get("max_dd") or -0.3
    pts = 0 if vol < 0.22 else 1 if vol < 0.30 else 2 if vol < 0.42 else 3
    pts += (beta > 1.3) + (dd < -0.5)
    pts = min(pts, 3)
    label = ["Low", "Medium", "High", "Very high"][pts]
    max_alloc = [10, 7, 5, 3][pts]       # max % of your portfolio in this one stock
    return {"level": label, "rank": pts, "max_alloc_pct": max_alloc}


# ---------------- short-term (swing: days to ~6 weeks) ----------------
def short_score(ind, nifty_1m=0.0):
    p, why = 50.0, []
    c, s20, s50, s200, rsi = ind["price"], ind["sma20"], ind["sma50"], ind["sma200"], ind["rsi"] or 50

    def add(pts, text):
        nonlocal p
        p += pts
        why.append(("+" if pts >= 0 else "") + f"{pts:g}  {text}")

    if s20:
        add(6, "price above 20-day average") if c > s20 else add(-6, "price below 20-day average")
    if s20 and s50:
        add(6, "20-day avg above 50-day (short trend up)") if s20 > s50 else add(-6, "20-day avg below 50-day")
    if s200:
        add(8, "above 200-day average (long trend up)") if c > s200 else add(-10, "below 200-day average (long trend down)")
    rel = (ind["chg1m"] or 0) - (nifty_1m or 0)
    pts = max(-12, min(12, round(rel * 150)))
    if pts:
        add(pts, f"1-month return {'beat' if rel > 0 else 'lagged'} Nifty by {abs(rel) * 100:.1f}%")
    h, hp = ind["macd_hist"], ind["macd_hist_prev"]
    if h is not None:
        add(5, "MACD positive (momentum up)") if h > 0 else add(-5, "MACD negative (momentum down)")
        if hp is not None and h > hp:
            add(4, "momentum improving")
    if 50 <= rsi <= 68:
        add(8, f"RSI {rsi:.0f}: healthy strength")
    elif 68 < rsi <= 75:
        add(2, f"RSI {rsi:.0f}: strong but getting stretched")
    elif rsi > 75:
        add(-10, f"RSI {rsi:.0f}: overbought, pullback likely")
    elif rsi < 35:
        add(3, f"RSI {rsi:.0f}: oversold in an uptrend (bounce possible)") if (s200 and c > s200) else \
            add(-8, f"RSI {rsi:.0f}: weak and falling")
    elif rsi < 50:
        add(-2, f"RSI {rsi:.0f}: below 50")
    vr = ind["vol_ratio"] or 1
    if vr > 1.5 and (ind["chg1d"] or 0) > 0:
        add(5, f"buying volume {vr:.1f}x normal")
    elif vr > 1.5 and (ind["chg1d"] or 0) < 0:
        add(-5, f"selling volume {vr:.1f}x normal")
    if (ind["from_hi"] or -1) > -0.03:
        add(5, "near 52-week high (breakout zone)")
    if (ind["atr_pct"] or 0) > 0.04:
        add(-6, f"very volatile (moves ~{ind['atr_pct'] * 100:.1f}% a day)")
    score = max(0, min(100, round(50 + 0.65 * (p - 50))))   # compress: raw points can pass 100

    setup = "Momentum"
    if (ind["from_hi"] or -1) > -0.03 and vr > 1.3:
        setup = "Breakout"
    elif s200 and c > s200 and 35 <= rsi <= 48:
        setup = "Pullback in uptrend"
    elif rsi < 32:
        setup = "Oversold bounce"
    elif s200 and c < s200:
        setup = "Downtrend"
    signal = ("Strong buy setup" if score >= 72 else "Buy on dips" if score >= 62 else
              "Wait / hold" if score >= 45 else "Weak" if score >= 35 else "Avoid")
    return {"score": score, "signal": signal, "setup": setup, "why": why}


def trade_plan(ind):
    """Entry / stop-loss / targets for a swing trade, from volatility (ATR) and the recent swing low."""
    c, atr = ind["price"], ind["atr"] or ind["price"] * 0.02
    stop = c - 2 * atr
    sl = ind.get("swing_low")
    if sl and c - 3 * atr < sl < c - atr:
        stop = sl * 0.995
    r = c - stop
    return {"entry": f(c), "buy_zone": [f(max(stop + r * 0.5, (ind["sma20"] or c) if (ind["sma20"] or 0) < c else c * 0.99)), f(c)],
            "stop": f(stop), "target1": f(c + 2 * r), "target2": f(c + 3 * r),
            "risk_pct": f(r / c, 4), "reward_pct": f(2 * r / c, 4), "hold": "2 to 6 weeks",
            "rule": "Sell if it closes below the stop-loss. Book half at target 1, trail the stop to entry for the rest."}


# ---------------- long-term (3+ years) ----------------
LONG_METRICS = {   # metric: (higher is better?, source)
    "roe": True, "margin": True, "low_debt": True, "eps_growth": True, "rev_growth": True,
    "cagr5y": True, "cheap": True, "low_vol": True, "low_dd": True, "pos_months": True, "chg1y": True,
}


def long_raw(ind, fund, sector_pe):
    """The raw numbers the long-term score ranks (None = unknown)."""
    pe = fund.get("trailingPE")
    med = sector_pe or None
    de = fund.get("debtToEquity")
    return {
        "roe": fund.get("returnOnEquity"), "margin": fund.get("profitMargins"),
        "low_debt": -de if de is not None else None,
        "eps_growth": fund.get("earningsGrowth"), "rev_growth": fund.get("revenueGrowth"),
        "cagr5y": ind.get("cagr5y") if ind.get("cagr5y") is not None else ind.get("cagr3y"),
        "cheap": -(pe / med) if (pe and pe > 0 and med) else (-3 if (pe is not None and pe <= 0) else None),
        "low_vol": -ind["vol"] if ind.get("vol") else None,
        "low_dd": ind.get("max_dd"), "pos_months": ind.get("pos_months"), "chg1y": ind.get("chg1y"),
    }


def _pct(value, dist):
    if value is None or not dist:
        return 0.5
    return (sum(d < value for d in dist) + 0.5 * sum(d == value for d in dist)) / len(dist)


def long_score(raw, dists, ind, fund):
    """0-100. Quality 30%, growth 20%, valuation 20%, stability 20%, trend 10% (percentiles vs ~100 large caps)."""
    P = {k: _pct(raw.get(k), dists.get(k, [])) for k in LONG_METRICS}
    quality = (P["roe"] + P["margin"] + P["low_debt"]) / 3
    growth = (P["eps_growth"] + P["rev_growth"] + P["cagr5y"]) / 3
    value = P["cheap"]
    stable = (P["low_vol"] + P["low_dd"] + P["pos_months"]) / 3
    trend = (1.0 if (ind.get("sma200") and ind["price"] > ind["sma200"]) else 0.3) * 0.5 + P["chg1y"] * 0.5
    score = round(100 * (0.3 * quality + 0.2 * growth + 0.2 * value + 0.2 * stable + 0.1 * trend))
    why = []
    roe, pe, de = fund.get("returnOnEquity"), fund.get("trailingPE"), fund.get("debtToEquity")
    if roe is not None:
        why.append(f"{'+' if roe >= 0.15 else '-'}  ROE {roe * 100:.0f}% ({'strong' if roe >= 0.15 else 'average' if roe >= 0.10 else 'weak'} return on capital)")
    if pe:
        why.append(f"{'+' if value >= 0.5 else '-'}  P/E {pe:.0f} ({'cheaper' if value >= 0.5 else 'pricier'} than its sector)")
    if de is not None:
        why.append(f"{'+' if de < 100 else '-'}  debt/equity {de / 100:.2f}")
    if raw.get("cagr5y") is not None:
        why.append(f"{'+' if raw['cagr5y'] > 0.12 else '-'}  {raw['cagr5y'] * 100:.0f}% a year over the last {'5' if ind.get('cagr5y') is not None else '3'} years")
    if fund.get("earningsGrowth") is not None:
        why.append(f"{'+' if fund['earningsGrowth'] > 0.1 else '-'}  profit growth {fund['earningsGrowth'] * 100:.0f}% (last year)")
    why.append(f"{'+' if stable >= 0.5 else '-'}  stability {'better' if stable >= 0.5 else 'worse'} than most large caps (worst fall {(ind.get('max_dd') or 0) * 100:.0f}%)")
    view = ("Accumulate (SIP / buy on dips)" if score >= 68 else "Good, buy on dips" if score >= 58 else
            "Hold, don't add" if score >= 45 else "Avoid for long term")
    return {"score": max(0, min(100, score)), "view": view, "why": why,
            "parts": {"quality": round(quality * 100), "growth": round(growth * 100), "value": round(value * 100),
                      "stability": round(stable * 100), "trend": round(trend * 100)}}


def projection(ind, years_list=(0.25, 1, 3, 5)):
    """Statistical price range (10th / 50th / 90th percentile), NOT a prediction. Drift is a blend of the
    stock's own history (capped) and the long-run market return; spread is the stock's own volatility."""
    c, vol = ind["price"], ind.get("vol") or 0.3
    own = ind.get("cagr5y") if ind.get("cagr5y") is not None else (ind.get("cagr3y") or 0.11)
    mu = 0.5 * max(-0.05, min(own, 0.20)) + 0.5 * 0.11
    out = []
    for T in years_list:
        m = (math.log(1 + mu) - vol ** 2 / 2) * T
        s = vol * math.sqrt(T)
        out.append({"years": T, "low": f(c * math.exp(m - 1.2816 * s)), "mid": f(c * math.exp(m + vol ** 2 / 2 * T)),
                    "high": f(c * math.exp(m + 1.2816 * s))})
    return {"expected_return": f(mu, 4), "ranges": out}


def past_growth(df, amount=10000):
    c = df["Close"]
    out = []
    for label, n in (("1 year", 252), ("3 years", 756), ("5 years", 1250)):
        if len(c) >= n * 0.95:
            n = min(n, len(c) - 1)
            out.append({"period": label, "value": f(amount * c.iloc[-1] / c.iloc[-1 - n], 0)})
    return out


def groww_link(name):
    """Groww stock pages are /stocks/<company-name-slug>; best guess from the official name."""
    import re
    if not name:
        return "https://groww.in/stocks"
    s = name.lower().replace("limited", "ltd").replace("&", "and")
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    return f"https://groww.in/stocks/{s}"


# ---------------- market overview ----------------
def _row(sym, name, df):
    ind = indicators(df)
    return {"sym": sym, "name": name, "price": ind["price"], "chg1d": ind["chg1d"], "chg1w": ind["chg1w"],
            "chg1m": ind["chg1m"], "chg3m": ind["chg3m"], "chg1y": ind["chg1y"], "spark": ind["spark"],
            "above50": bool(ind["sma50"] and ind["price"] > ind["sma50"]),
            "above200": bool(ind["sma200"] and ind["price"] > ind["sma200"]), "rsi": ind["rsi"]}


def regime(nifty, vix, breadth50, breadth200):
    pts, notes = 0, []
    if nifty["above50"]:
        pts += 1; notes.append("Nifty is above its 50-day average")
    else:
        pts -= 1; notes.append("Nifty is below its 50-day average")
    if nifty["above200"]:
        pts += 1; notes.append("and above its 200-day average (long-term uptrend)")
    else:
        pts -= 2; notes.append("and below its 200-day average (long-term downtrend)")
    if breadth50 >= 0.6:
        pts += 1; notes.append(f"{breadth50 * 100:.0f}% of large caps are in short-term uptrends (broad rally)")
    elif breadth50 < 0.4:
        pts -= 1; notes.append(f"only {breadth50 * 100:.0f}% of large caps are in short-term uptrends (weak breadth)")
    v = vix or 15
    if v < 13:
        pts += 1; notes.append(f"India VIX {v:.1f}: calm market (complacency risk)")
    elif v > 25:
        pts -= 2; notes.append(f"India VIX {v:.1f}: fear, big swings expected")
    elif v > 18:
        pts -= 1; notes.append(f"India VIX {v:.1f}: nervous market")
    else:
        notes.append(f"India VIX {v:.1f}: normal volatility")
    if (nifty["chg1m"] or 0) > 0.02:
        pts += 1
    elif (nifty["chg1m"] or 0) < -0.03:
        pts -= 1
    if pts >= 3:
        label, mood, advice = "Strong uptrend", "bullish", (
            "Good time to stay fully invested. Keep SIPs running; for short-term trades follow the "
            "breakout and momentum setups, but trail your stop-losses: strong markets can turn fast.")
    elif pts >= 1:
        label, mood, advice = "Uptrend", "positive", (
            "Healthy market. Invest lump sums in 2-3 parts over a few weeks, keep SIPs, and buy quality "
            "stocks on dips to their 20/50-day averages.")
    elif pts >= -1:
        label, mood, advice = "Sideways / mixed", "neutral", (
            "No clear direction. Prefer SIPs and staggered buying over lump sums. Trade smaller (half "
            "your usual size) and only the strongest setups.")
    elif pts >= -3:
        label, mood, advice = "Weak / correction", "cautious", (
            "Market is correcting. Don't stop SIPs (you buy cheaper now), but deploy lump sums slowly "
            "over 3-6 months. Avoid new short-term trades unless the setup is very strong; protect profits.")
    else:
        label, mood, advice = "Downtrend", "risk-off", (
            "Downtrend and fear. Keep SIPs for long-term goals, park new lump sums in a liquid fund/LIQUIDBEES "
            "and move them in monthly. Avoid trading; cash is a position.")
    return {"label": label, "mood": mood, "points": pts, "advice": advice, "notes": notes}


_job = {"running": False, "step": "", "error": "", "started": 0.0, "finished": 0.0}


def job_status():
    return dict(_job)


def build_report(force_fund=False):
    """The full daily analysis (about 30-90 s). Saved to the database; the app reads the latest one."""
    if _job["running"]:
        return None
    _job.update(running=True, step="Downloading prices", error="", started=time.time())
    try:
        stock_y = [U.yahoo(s) for s, _, _ in U.STOCKS]
        etf_y = [U.yahoo(s) for s, _, _ in U.ETFS]
        idx = [s for s, _ in U.INDICES + U.SECTOR_INDICES + U.GLOBAL]
        data = download(stock_y + etf_y + idx)
        if U.NIFTY not in data:
            raise RuntimeError("Could not download Nifty data from Yahoo Finance (internet down?)")
        bench = data[U.NIFTY]["Close"]

        _job["step"] = "Reading company fundamentals"
        have = [s for s in stock_y if s in data]
        funds = fundamentals_many(have, force_fund)

        _job["step"] = "Scoring stocks"
        nifty_row = _row(U.NIFTY, "Nifty 50", data[U.NIFTY])
        inds = {s: indicators(data[s], bench) for s in have}
        # sector median P/E
        sec_pe = {}
        for s in have:
            pe = funds[s].get("trailingPE")
            if pe and 0 < pe < 300:
                sec_pe.setdefault(U.SECTOR_OF[U.nse(s)], []).append(pe)
        sec_pe = {k: float(np.median(v)) for k, v in sec_pe.items()}
        raws = {s: long_raw(inds[s], funds[s], sec_pe.get(U.SECTOR_OF[U.nse(s)])) for s in have}
        dists = {k: sorted(r[k] for r in raws.values() if r.get(k) is not None) for k in LONG_METRICS}

        stocks = []
        for s in have:
            sym = U.nse(s)
            ind, fund = inds[s], funds[s]
            st = short_score(ind, nifty_row["chg1m"])
            lt = long_score(raws[s], dists, ind, fund)
            rk = risk_level(ind)
            stocks.append({
                "sym": sym, "name": U.NAME_OF.get(sym, sym), "sector": U.SECTOR_OF[sym],
                "price": ind["price"], "chg1d": ind["chg1d"], "chg1w": ind["chg1w"], "chg1m": ind["chg1m"],
                "chg1y": ind["chg1y"], "cagr5y": ind["cagr5y"], "rsi": ind["rsi"], "spark": ind["spark"][-30:],
                "from_hi": ind["from_hi"], "vol": ind["vol"], "beta": ind["beta"], "max_dd": ind["max_dd"],
                "pe": f(fund.get("trailingPE"), 1), "roe": f(fund.get("returnOnEquity"), 3),
                "mcap_cr": f((fund.get("marketCap") or 0) / 1e7, 0),
                "short": st, "long": lt, "risk": rk, "plan": trade_plan(ind),
                "above50": bool(ind["sma50"] and ind["price"] > ind["sma50"]),
                "above200": bool(ind["sma200"] and ind["price"] > ind["sma200"]),
                "breakout": bool((ind["from_hi"] or -1) > -0.01),
            })

        _job["step"] = "Market overview"
        indices = [_row(s, n, data[s]) for s, n in U.INDICES if s in data]
        sectors = [_row(s, n, data[s]) for s, n in U.SECTOR_INDICES if s in data]
        for r in sectors:
            r["momentum"] = f(0.2 * (r["chg1w"] or 0) + 0.5 * (r["chg1m"] or 0) + 0.3 * (r["chg3m"] or 0), 4)
        sectors.sort(key=lambda r: r["momentum"] or 0, reverse=True)
        glob = [_row(s, n, data[s]) for s, n in U.GLOBAL if s in data]
        etfs = []
        for s, n, kind in U.ETFS:
            y = U.yahoo(s)
            if y in data:
                ind = indicators(data[y], bench)
                etfs.append({"sym": s, "name": n, "kind": kind, "price": ind["price"], "chg1d": ind["chg1d"],
                             "chg1m": ind["chg1m"], "chg1y": ind["chg1y"], "cagr3y": ind["cagr3y"],
                             "cagr5y": ind["cagr5y"], "vol": ind["vol"], "max_dd": ind["max_dd"],
                             "above200": bool(ind["sma200"] and ind["price"] > ind["sma200"]),
                             "rsi": ind["rsi"], "spark": ind["spark"][-30:]})
        vix = next((r["price"] for r in indices if r["sym"] == U.VIX), None)
        n = len(stocks) or 1
        b50 = sum(s["above50"] for s in stocks) / n
        b200 = sum(s["above200"] for s in stocks) / n
        adv = sum((s["chg1d"] or 0) > 0 for s in stocks)
        dec = sum((s["chg1d"] or 0) < 0 for s in stocks)
        reg = regime(nifty_row, vix, b50, b200)

        _job["step"] = "Picking ideas"
        rep = {
            "created": now_ist().strftime("%Y-%m-%d %H:%M"), "data_date": data[U.NIFTY].index[-1].strftime("%Y-%m-%d"),
            "market_open": market_open(), "regime": reg, "indices": indices, "sectors": sectors, "global": glob,
            "etfs": etfs, "breadth": {"above50": f(b50, 3), "above200": f(b200, 3), "adv": adv, "dec": dec,
                                      "highs": sum(s["breakout"] for s in stocks), "total": len(stocks)},
            "gainers": [_mini(s) for s in sorted(stocks, key=lambda s: s["chg1d"] or 0, reverse=True)[:6]],
            "losers": [_mini(s) for s in sorted(stocks, key=lambda s: s["chg1d"] or 0)[:6]],
            "stocks": stocks, "dists": dists, "sector_pe": sec_pe,
        }
        rep["short_picks"] = pick_short(stocks, reg)
        rep["long_picks"] = pick_long(stocks)
        rep["avoid"] = [_mini(s) | {"why": s["short"]["why"][:3]} for s in
                        sorted(stocks, key=lambda s: s["short"]["score"] + s["long"]["score"])[:6]]
        rep["brief"] = brief(rep)
        store.save_report(rep)
        day = now_ist().strftime("%Y-%m-%d")
        store.save_picks(day, "short", [{"sym": p["sym"], "price": p["price"], "stop": p["plan"]["stop"],
                                         "target": p["plan"]["target1"], "score": p["short"]["score"]} for p in rep["short_picks"]])
        store.save_picks(day, "long", [{"sym": p["sym"], "price": p["price"], "score": p["long"]["score"]}
                                       for p in rep["long_picks"]])
        _job["step"] = "Done"
        return rep
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        _job["error"] = str(e)
        return None
    finally:
        _job.update(running=False, finished=time.time())


def _mini(s):
    return {k: s[k] for k in ("sym", "name", "sector", "price", "chg1d", "chg1m", "spark")} | \
        {"short_score": s["short"]["score"], "long_score": s["long"]["score"], "risk": s["risk"]["level"]}


def _diversify(cands, n, per_sector=2):
    out, seen = [], {}
    for s in cands:
        if seen.get(s["sector"], 0) >= per_sector:
            continue
        seen[s["sector"]] = seen.get(s["sector"], 0) + 1
        out.append(s)
        if len(out) == n:
            break
    return out


def pick_short(stocks, reg):
    bar = 62 if reg["points"] >= 1 else 68 if reg["points"] >= -1 else 75
    c = [s for s in stocks if s["short"]["score"] >= bar and s["risk"]["rank"] <= 2
         and s["short"]["setup"] != "Downtrend"]
    c.sort(key=lambda s: (s["short"]["score"], -(s["plan"]["risk_pct"] or 1)), reverse=True)
    return _diversify(c, 8)


def pick_long(stocks):
    c = [s for s in stocks if s["long"]["score"] >= 55 and s["risk"]["rank"] <= 2]
    c.sort(key=lambda s: s["long"]["score"], reverse=True)
    return _diversify(c, 10)


def brief(rep):
    reg, b = rep["regime"], rep["breadth"]
    nifty = next((r for r in rep["indices"] if r["sym"] == U.NIFTY), None)
    lines = []
    if nifty:
        lines.append(f"Nifty {nifty['price']:,.0f} ({(nifty['chg1d'] or 0) * 100:+.2f}% today, "
                     f"{(nifty['chg1m'] or 0) * 100:+.1f}% this month). Market: {reg['label']}.")
    lines.append(f"{b['adv']} of {b['total']} large caps rose, {b['dec']} fell; {b['highs']} are at 52-week highs.")
    if rep["sectors"]:
        lead = ", ".join(s["name"] for s in rep["sectors"][:3])
        lag = ", ".join(s["name"] for s in rep["sectors"][-2:])
        lines.append(f"Leading sectors: {lead}. Lagging: {lag}.")
    us = next((g for g in rep["global"] if g["sym"] == "^GSPC"), None)
    oil = next((g for g in rep["global"] if g["sym"] == "BZ=F"), None)
    if us:
        lines.append(f"Global cues: US S&P 500 {(us['chg1d'] or 0) * 100:+.1f}%"
                     + (f", Brent crude {(oil['chg1d'] or 0) * 100:+.1f}% (${oil['price']:.0f})" if oil else "") + ".")
    if rep["short_picks"]:
        lines.append("Best short-term setups: " + ", ".join(p["sym"] for p in rep["short_picks"][:4]) + ".")
    else:
        lines.append("No short-term setup passes today's bar: sitting out is a valid trade.")
    if rep["long_picks"]:
        lines.append("Top long-term quality: " + ", ".join(p["sym"] for p in rep["long_picks"][:4]) + ".")
    lines.append(reg["advice"])
    return lines


# ---------------- one stock in depth ----------------
def analyse_stock(symbol, rep=None):
    ysym = U.yahoo(symbol)
    data = download([ysym, U.NIFTY])
    if ysym not in data:
        raise ValueError(f"No price data for {symbol}. Use the NSE symbol (e.g. TCS, HDFCBANK) "
                         "or add .BO for a BSE-only stock.")
    df = data[ysym]
    bench = data[U.NIFTY]["Close"] if U.NIFTY in data else None
    ind = indicators(df, bench)
    fund = fundamentals(ysym)
    sym = U.nse(ysym)
    sector = U.SECTOR_OF.get(sym) or fund.get("sector") or "Other"
    rep = rep or store.latest_report() or {}
    dists = rep.get("dists") or {}
    nifty_1m = next((r["chg1m"] for r in rep.get("indices", []) if r["sym"] == U.NIFTY), 0)
    raw = long_raw(ind, fund, (rep.get("sector_pe") or {}).get(sector))
    st, lt, rk = short_score(ind, nifty_1m), long_score(raw, dists, ind, fund), risk_level(ind)
    c = df["Close"]
    weekly = c.resample("W").last().dropna()
    s50, s200 = c.rolling(50).mean(), c.rolling(200).mean()
    last1y = c.iloc[-250:]
    name = fund.get("longName") or U.NAME_OF.get(sym, sym)

    # one combined verdict
    if lt["score"] >= 60 and st["score"] >= 60:
        verdict = "Buy: good business and a good entry now"
    elif lt["score"] >= 60 and st["score"] < 45:
        verdict = "Good long-term stock, but wait: price trend is weak. Buy in small parts (SIP style) or wait for it to turn up."
    elif lt["score"] >= 60:
        verdict = "Good long-term stock. Buy on dips toward the 50-day average."
    elif st["score"] >= 65:
        verdict = "Trade only: strong price setup but average business. Use the stop-loss strictly."
    elif lt["score"] < 45 and st["score"] < 45:
        verdict = "Avoid for now: weak business scores and weak price trend."
    else:
        verdict = "Hold if you own it; no strong reason to buy now."
    etf = next((e for e in U.ETFS if e[0] == sym), None)
    if etf:
        kind = etf[2]
        trend_up = bool(ind.get("sma200") and ind["price"] > ind["sma200"])
        if kind.startswith("Index"):
            verdict = ("Index ETF: a good core holding. Buy every month (SIP style) and hold 5+ years"
                       + ("." if trend_up else "; the trend is down now, which makes monthly buying cheaper."))
        elif kind == "Cash":
            verdict = "Parking place for cash you'll invest soon or may need: very low risk, ~liquid fund returns."
        else:
            verdict = (f"{kind} ETF: hedge, keep it at 5-15% of your portfolio"
                       + (" (trend up)." if trend_up else " (trend down now: add slowly)."))
        lt["view"] = "ETF: no company fundamentals; scored on returns, stability and trend only"

    return {
        "sym": sym, "name": name, "sector": sector, "industry": fund.get("industry"), "ind": ind, "fund": fund,
        "short": st, "long": lt, "risk": rk, "plan": trade_plan(ind), "verdict": verdict,
        "projection": projection(ind), "past": past_growth(df), "groww": groww_link(name),
        "analyst": {"target": f(fund.get("targetMeanPrice")), "view": fund.get("recommendationKey"),
                    "count": fund.get("numberOfAnalystOpinions"),
                    "upside": f(fund["targetMeanPrice"] / ind["price"] - 1, 4) if fund.get("targetMeanPrice") else None},
        "chart": {"d": [d.strftime("%Y-%m-%d") for d in last1y.index], "c": [f(x) for x in last1y],
                  "s50": [f(x) for x in s50.iloc[-250:]], "s200": [f(x) for x in s200.iloc[-250:]],
                  "w": [f(x) for x in weekly.iloc[-260:]], "wd": [d.strftime("%Y-%m-%d") for d in weekly.index[-260:]]},
        "in_universe": sym in U.SECTOR_OF, "updated": now_ist().strftime("%Y-%m-%d %H:%M"),
    }


def quotes(syms):
    """Latest price + day change for a few symbols (portfolio, watchlist, track record)."""
    rep = store.latest_report() or {}
    known = {s["sym"]: s for s in rep.get("stocks", [])} | {e["sym"]: e for e in rep.get("etfs", [])}
    fresh = time.time() - _job["finished"] < 1800 and not market_open()
    out, need = {}, []
    for s in syms:
        if s in known and fresh:
            out[s] = {"price": known[s]["price"], "chg1d": known[s]["chg1d"]}
        else:
            need.append(s)
    if need:
        data = download([U.yahoo(s) for s in need], period="1y")
        for s in need:
            df = data.get(U.yahoo(s))
            if df is not None:
                c = df["Close"]
                out[s] = {"price": f(c.iloc[-1]), "chg1d": f(c.iloc[-1] / c.iloc[-2] - 1, 4) if len(c) > 1 else None,
                          "hist": c}
            elif s in known:
                out[s] = {"price": known[s]["price"], "chg1d": known[s]["chg1d"]}
    return out
