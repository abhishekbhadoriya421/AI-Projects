"""How much to invest, where, for how long, and what it may become.

Projections are Monte Carlo simulations (3,000 possible futures) using long-run Indian return and
volatility assumptions per asset class. They show a RANGE (bad / typical / good case), never a promise.
Tax and Groww charge rules are approximations of the rules in force in 2025-26: check before you rely on them.
"""
import math

import numpy as np

# long-run nominal return, yearly volatility (India, rupee terms)
ASSETS = {
    "index":   {"name": "Nifty 50 index fund / NIFTYBEES", "ret": 0.115, "vol": 0.16, "equity": True,
                "how": "SIP in a Nifty 50 index fund (direct plan) on Groww, or buy NIFTYBEES ETF."},
    "midcap":  {"name": "Midcap index / MIDCAPETF", "ret": 0.135, "vol": 0.23, "equity": True,
                "how": "SIP in a Nifty Midcap 150 index fund, or buy MIDCAPETF."},
    "stocks":  {"name": "Long-term stock picks", "ret": 0.13, "vol": 0.24, "equity": True,
                "how": "4-8 stocks from the Long-term picks list, max 2 per sector, bought in parts."},
    "trading": {"name": "Short-term trading", "ret": 0.08, "vol": 0.35, "equity": True,
                "how": "Only the Short-term setups, with a stop-loss on every trade, 1% risk per trade."},
    "gold":    {"name": "Gold ETF (GOLDBEES)", "ret": 0.09, "vol": 0.14, "equity": False,
                "how": "Buy GOLDBEES or a gold fund: protects you when stocks fall."},
    "debt":    {"name": "Liquid / debt fund (LIQUIDBEES)", "ret": 0.065, "vol": 0.015, "equity": False,
                "how": "Emergency money and money needed soon: liquid fund or LIQUIDBEES."},
}
KEYS = list(ASSETS)
# rough correlations between the asset classes above (same order as KEYS)
CORR = np.array([
    [1.00, 0.85, 0.85, 0.70, 0.05, 0.05],
    [0.85, 1.00, 0.80, 0.70, 0.05, 0.05],
    [0.85, 0.80, 1.00, 0.70, 0.05, 0.05],
    [0.70, 0.70, 0.70, 1.00, 0.00, 0.00],
    [0.05, 0.05, 0.05, 0.00, 1.00, 0.10],
    [0.05, 0.05, 0.05, 0.00, 0.10, 1.00],
])

PROFILES = {   # % per asset class
    "conservative": {"index": 35, "midcap": 0, "stocks": 10, "trading": 0, "gold": 15, "debt": 40},
    "moderate":     {"index": 45, "midcap": 10, "stocks": 15, "trading": 5, "gold": 10, "debt": 15},
    "aggressive":   {"index": 35, "midcap": 20, "stocks": 25, "trading": 10, "gold": 5, "debt": 5},
}
INFLATION = 0.06


def allocation(profile="moderate", years=5, mood="neutral", trading_share=None):
    """Percent per asset class, adjusted for how soon you need the money and for today's market."""
    a = dict(PROFILES.get(profile, PROFILES["moderate"]))
    notes = []
    if trading_share is not None and a["trading"] > trading_share:
        a["index"] += a["trading"] - trading_share
        a["trading"] = trading_share
    eq_cap = 100
    if years < 1:
        eq_cap = 0
        notes.append("You need this money within a year: keep it out of stocks (liquid fund / FD).")
    elif years < 3:
        eq_cap = 40
        notes.append("Less than 3 years: stocks can stay down that long, so most of it goes to debt and gold.")
    elif years < 5:
        eq_cap = 65
    eq = sum(a[k] for k in KEYS if ASSETS[k]["equity"])
    if eq > eq_cap:
        scale = eq_cap / eq
        freed = 0
        for k in KEYS:
            if ASSETS[k]["equity"]:
                new = round(a[k] * scale)
                freed += a[k] - new
                a[k] = new
        a["debt"] += round(freed * 0.75)
        a["gold"] += freed - round(freed * 0.75)
    if mood in ("cautious", "risk-off") and a["trading"]:
        a["debt"] += a["trading"]
        notes.append("Market is weak: the trading part waits in a liquid fund until the trend turns up.")
        a["trading"] = 0
    if mood in ("cautious", "risk-off"):
        notes.append("Put lump sums in a liquid fund first and move them into equity monthly over 3-6 months (STP).")
    elif mood == "neutral":
        notes.append("Market is mixed: invest lump sums in 3 parts over 6-8 weeks.")
    else:
        notes.append("Market trend is up: you can invest now, but split big amounts in 2 parts a few weeks apart.")
    notes.append("Before investing: keep 6 months of expenses as an emergency fund and have health + term insurance.")
    return a, notes


def portfolio_stats(alloc):
    w = np.array([alloc.get(k, 0) for k in KEYS], float)
    w = w / w.sum() if w.sum() else w
    r = np.array([ASSETS[k]["ret"] for k in KEYS])
    v = np.array([ASSETS[k]["vol"] for k in KEYS])
    cov = np.outer(v, v) * CORR
    return float(w @ r), float(math.sqrt(w @ cov @ w)), float(sum(w[i] for i, k in enumerate(KEYS) if ASSETS[k]["equity"]))


def simulate(lumpsum, monthly, years, mu, sigma, stepup=0.0, paths=3000, seed=7):
    """Monthly Monte Carlo. Returns per-year invested amount and 10/50/90th percentile values."""
    months = max(1, int(round(years * 12)))
    rng = np.random.default_rng(seed)
    m_mu = math.log(1 + mu) / 12 - sigma ** 2 / 24
    m_sd = sigma / math.sqrt(12)
    val = np.full(paths, float(lumpsum))
    invested, sip = float(lumpsum), float(monthly)
    rows = [{"year": 0, "invested": round(invested), "p10": round(lumpsum), "p50": round(lumpsum), "p90": round(lumpsum)}]
    for m in range(1, months + 1):
        if m > 1 and (m - 1) % 12 == 0:
            sip *= 1 + stepup
        val += sip
        invested += sip
        val *= np.exp(rng.normal(m_mu, m_sd, paths))
        if m % 12 == 0 or m == months:
            p10, p25, p50, p90 = np.percentile(val, [10, 25, 50, 90])
            rows.append({"year": round(m / 12, 2), "invested": round(invested), "p10": round(p10),
                         "p25": round(p25), "p50": round(p50), "p90": round(p90)})
    return rows, float((val < invested).mean())


def equity_tax(gain, years):
    """Indian listed-equity tax (rules from 23 Jul 2024): held > 1 year -> LTCG 12.5% above Rs 1.25 lakh;
    up to 1 year -> STCG 20%. Plus 4% cess. Simplified: as if everything is sold at once."""
    if gain <= 0:
        return 0.0
    if years > 1:
        return max(0.0, gain - 125000) * 0.125 * 1.04
    return gain * 0.20 * 1.04


def plan(lumpsum=0, monthly=0, years=5, profile="moderate", mood="neutral", stepup=0.0, trading_share=None,
         alloc=None):
    years = max(0.25, min(float(years), 40))
    if alloc is None:
        alloc, notes = allocation(profile, years, mood, trading_share)
    else:
        notes = []
    mu, sigma, eq = portfolio_stats(alloc)
    rows, p_loss = simulate(lumpsum, monthly, years, mu, sigma, stepup)
    end = rows[-1]
    gain = end["p50"] - end["invested"]
    debt_gain = gain * (1 - eq)
    tax = equity_tax(gain * eq, years) + max(0, debt_gain) * 0.20   # debt: your slab, assumed 20%
    real = end["p50"] / (1 + INFLATION) ** years
    split = []
    for k in KEYS:
        pct = alloc.get(k, 0)
        if pct:
            split.append({"key": k, "name": ASSETS[k]["name"], "pct": pct, "how": ASSETS[k]["how"],
                          "lumpsum": round(lumpsum * pct / 100), "monthly": round(monthly * pct / 100),
                          "ret": ASSETS[k]["ret"], "vol": ASSETS[k]["vol"]})
    worst_year = mu - 2 * sigma
    return {
        "inputs": {"lumpsum": lumpsum, "monthly": monthly, "years": years, "profile": profile, "stepup": stepup},
        "alloc": split, "notes": notes, "expected_return": round(mu, 4), "volatility": round(sigma, 4),
        "equity_share": round(eq, 3), "rows": rows, "end": end, "p_loss": round(p_loss, 3),
        "after_tax_p50": round(end["p50"] - tax), "tax_est": round(tax), "real_p50": round(real),
        "bad_year": round(worst_year, 3),
        "bad_year_text": f"In a bad year (about 1 in 40) this mix could fall around {abs(worst_year) * 100:.0f}% "
                         f"(Rs {abs(worst_year) * (lumpsum + monthly * 12):,.0f} on the first year's money)."
                         if worst_year < 0 else "This mix is very unlikely to lose money in a year.",
    }


def goal(target, years, profile="moderate", lumpsum=0, mood="neutral"):
    """Monthly SIP needed to reach a target amount (typical case), plus a safer amount (bad-case 75%)."""
    alloc, _ = allocation(profile, years, mood)
    mu, sigma, _ = portfolio_stats(alloc)
    n = max(1, int(years * 12))
    r = (1 + mu) ** (1 / 12) - 1
    fv_lump = lumpsum * (1 + r) ** n
    need = max(0.0, target - fv_lump)
    sip = need * r / (((1 + r) ** n - 1) * (1 + r)) if r > 0 else need / n
    # safer: the SIP that reaches the target in 3 out of 4 simulated futures
    lo, hi = sip, sip * 4 + 1000
    for _ in range(16):
        mid = (lo + hi) / 2
        rows, _ = simulate(lumpsum, mid, years, mu, sigma, paths=1500)
        hi, lo = (mid, lo) if rows[-1]["p25"] >= target else (hi, mid)
    return {"target": target, "years": years, "monthly_typical": round(sip, -2), "monthly_safer": round(hi, -2),
            "expected_return": round(mu, 4), "real_target_today": round(target / (1 + INFLATION) ** years)}


def position_size(capital, risk_pct, entry, stop, max_pos_pct=20):
    """How many shares for a trade so that hitting the stop-loss loses only risk_pct of your capital."""
    if entry <= 0 or stop <= 0 or stop >= entry:
        raise ValueError("Stop-loss must be below the entry price.")
    risk_amt = capital * risk_pct / 100
    per_share = entry - stop
    qty = int(risk_amt // per_share)
    cap_qty = int(capital * max_pos_pct / 100 // entry)
    capped = qty > cap_qty
    qty = min(qty, cap_qty)
    return {"qty": qty, "invest": round(qty * entry, 2), "max_loss": round(qty * per_share, 2),
            "risk_amount": round(risk_amt, 2), "per_share_risk": round(per_share, 2),
            "pct_of_capital": round(qty * entry / capital * 100, 1) if capital else 0,
            "capped": capped, "target_2r": round(entry + 2 * per_share, 2), "target_3r": round(entry + 3 * per_share, 2),
            "note": (f"Capped at {max_pos_pct}% of capital in one stock." if capped else
                     "If the stop-loss hits you lose only the amount you chose.")}


def charges(buy_price, sell_price, qty, intraday=False):
    """Approximate Groww equity charges (2025-26 schedule). Check groww.in/pricing for the latest."""
    bv, sv = buy_price * qty, sell_price * qty
    brok = sum(min(20.0, max(5.0, 0.001 * v)) if v else 0 for v in (bv, sv)) if not intraday else \
        sum(min(20.0, max(5.0, 0.001 * v)) if v else 0 for v in (bv, sv))
    stt = 0.00025 * sv if intraday else 0.001 * (bv + sv)
    stamp = (0.00003 if intraday else 0.00015) * bv
    exch = 0.0000297 * (bv + sv)
    sebi = 0.000001 * (bv + sv)
    gst = 0.18 * (brok + exch + sebi)
    dp = 0 if intraday or not sv else 16.0
    total = brok + stt + stamp + exch + sebi + gst + dp
    gross = sv - bv
    return {"brokerage": round(brok, 2), "stt": round(stt, 2), "stamp": round(stamp, 2),
            "exchange": round(exch + sebi, 2), "gst": round(gst, 2), "dp": dp, "total": round(total, 2),
            "gross": round(gross, 2), "net": round(gross - total, 2),
            "breakeven": round(buy_price + total / qty, 2) if qty else None}
