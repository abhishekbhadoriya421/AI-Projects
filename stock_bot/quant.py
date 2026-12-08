"""The prediction engine behind "Find": machine-learning models trained on 10 years of daily prices of
~110 Indian large caps, plus an honest test of how accurate they were on data they never saw.

How it works
1. Features ("patterns") for every stock on every day, using only data up to that day: returns over
   1 week to 1 year, strength vs Nifty, distance to the 20/50/200-day averages, RSI, MACD, volatility,
   volume surges, distance to the 52-week high/low, and the market's own state (Nifty trend, VIX, breadth).
   Stock patterns are turned into ranks among all stocks that day (0 = weakest, 1 = strongest), so the
   model learns "strong vs the others" rather than levels that drift between bull and bear years.
2. Target: how much the stock beats the average large cap over the next H trading days (H = your days).
   The market's own up/down move is mostly unpredictable noise; removing it lets the model learn what
   separates winners from losers. (Tested 2014-2026: rank correlation 0.041 vs 0.026 for raw returns at
   21 days, 0.059 vs 0.046 at 62 days.)
3. A gradient-boosting model predicts that excess return. The "chance of profit" shown in the app is NOT the model's
   own opinion: it is how often stocks with a similar model rank really made money in the test (calibrated).
4. Walk-forward test: the models are trained only on the past and tested on the following months,
   eight times over the last ~5 years (with a gap so no future information leaks in). That test is
   where every accuracy number in the app comes from.
5. For today's picks the models are retrained on all data, then applied to today's patterns.

Limits, said plainly: the test uses today's large caps (companies that did well enough to be large
today), which flatters the results a little. Past accuracy is not a promise; markets change.
"""
import math
import pickle
import threading
import time
import traceback
from pathlib import Path

import numpy as np
import pandas as pd

import analysis as A
import planner
import universe as U

MODELS = Path(__file__).parent / "data" / "models"
MODELS.mkdir(parents=True, exist_ok=True)
MODEL_VERSION = 5
HISTORY = "10y"          # training history (more years = more bull/bear cycles to learn from)
TEST_DAYS = 1250         # walk-forward test span (~5 years), in TEST_BLOCKS retrains
TEST_BLOCKS = 8
STOP_ATR = 3.0           # stop-loss distance in ATRs: 3x beat 2x in the 2014-2026 test (fewer whipsaws, same tail)

STOCK_FEATURES = ["r5", "r10", "r21", "r63", "r126", "r252", "rs21", "rs63", "d20", "d50", "d200", "s50_200",
                  "rsi", "macd", "vol21", "vol63", "atr", "vr5", "vr20", "hi252", "lo252"]
MARKET_FEATURES = ["n_r21", "n_d200", "vix", "breadth"]
FEATURES = ["R_" + f for f in STOCK_FEATURES] + MARKET_FEATURES
RAW = STOCK_FEATURES + MARKET_FEATURES


def trading_days(calendar_days):
    return int(max(3, min(252, round(calendar_days * 252 / 365))))


# ---------------- features ----------------
def _stock_features(df, nifty_c):
    c, h, l, v = df["Close"], df["High"], df["Low"], df["Volume"].fillna(0)
    out = pd.DataFrame(index=c.index)
    for n in (5, 10, 21, 63, 126, 252):
        out[f"r{n}"] = c / c.shift(n) - 1
    nf = nifty_c.reindex(c.index).ffill()
    out["rs21"] = out["r21"] - (nf / nf.shift(21) - 1)
    out["rs63"] = out["r63"] - (nf / nf.shift(63) - 1)
    s20, s50, s200 = c.rolling(20).mean(), c.rolling(50).mean(), c.rolling(200).mean()
    out["d20"], out["d50"], out["d200"] = c / s20 - 1, c / s50 - 1, c / s200 - 1
    out["s50_200"] = s50 / s200 - 1
    d = c.diff()
    up = d.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    out["rsi"] = 100 - 100 / (1 + up / dn.replace(0, np.nan))
    macd = c.ewm(span=12, adjust=False).mean() - c.ewm(span=26, adjust=False).mean()
    out["macd"] = (macd - macd.ewm(span=9, adjust=False).mean()) / c
    lr = np.log(c).diff()
    out["vol21"] = lr.rolling(21).std() * math.sqrt(252)
    out["vol63"] = lr.rolling(63).std() * math.sqrt(252)
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    out["atr"] = tr.ewm(alpha=1 / 14, adjust=False).mean() / c
    av = v.rolling(50).mean().replace(0, np.nan)
    out["vr5"] = np.log((v.rolling(5).mean() / av).clip(0.05, 20))
    out["vr20"] = np.log((v.rolling(20).mean() / av).clip(0.05, 20))
    out["hi252"] = c / c.rolling(252, min_periods=120).max() - 1
    out["lo252"] = c / c.rolling(252, min_periods=120).min() - 1
    out["close"] = c
    return out


def build_panel(data):
    """One long table: (date, sym) -> features + close. data = {yahoo symbol: OHLCV DataFrame}."""
    nifty = data[U.NIFTY]["Close"]
    vix = data[U.VIX]["Close"] if U.VIX in data else None
    frames = []
    for s, _, _ in U.STOCKS:
        y = U.yahoo(s)
        if y in data and len(data[y]) > 300:
            f = _stock_features(data[y], nifty)
            f["sym"] = s
            frames.append(f)
    p = pd.concat(frames)
    p.index.name = "date"
    p = p.reset_index()
    # cross-sectional: rank of momentum among all stocks that day, and market breadth
    for f in STOCK_FEATURES:
        p["R_" + f] = p.groupby("date")[f].rank(pct=True)
    p["breadth"] = p.groupby("date")["d50"].transform(lambda x: (x > 0).mean())
    n = pd.DataFrame({"n_r21": nifty / nifty.shift(21) - 1, "n_d200": nifty / nifty.rolling(200).mean() - 1})
    if vix is not None:
        n["vix"] = vix.reindex(n.index).ffill()
    else:
        n["vix"] = 15.0
    n.index.name = "date"
    p = p.merge(n.reset_index(), on="date", how="left")
    return p.sort_values(["date", "sym"]).reset_index(drop=True), nifty


def add_target(p, nifty, H):
    p = p.copy()
    p["fwd"] = p.groupby("sym")["close"].shift(-H) / p["close"] - 1
    nf = (nifty.shift(-H) / nifty - 1).rename("n_fwd")
    nf.index.name = "date"
    p = p.merge(nf.reset_index(), on="date", how="left")
    p["xs"] = p["fwd"] - p.groupby("date")["fwd"].transform("mean")   # excess over the average stock that day
    return p


# ---------------- models ----------------
def _fit(train):
    from sklearn.ensemble import HistGradientBoostingRegressor
    reg = HistGradientBoostingRegressor(max_iter=200, learning_rate=0.04, max_leaf_nodes=15, min_samples_leaf=400,
                                        l2_regularization=2.0, random_state=1)
    reg.fit(train[FEATURES].astype("float32"), train["xs"].clip(-0.6, 0.6))
    return reg


BUCKETS = [(0.95, 1.01, "top 5%"), (0.85, 0.95, "top 5-15%"), (0.6, 0.85, "upper middle"), (0.0, 0.6, "lower 60%")]


def _picks_per_date(test, k):
    """Each test date: buy the k stocks with the highest predicted return, equal weight."""
    rows = []
    for d, g in test.groupby("date"):
        top = g.nlargest(k, "pred")
        rows.append({"date": d, "ret": float(top["fwd"].mean()), "nifty": float(g["n_fwd"].iloc[0]),
                     "all": float(g["fwd"].mean()), "hit": float((top["fwd"] > 0).mean())})
    return pd.DataFrame(rows)


def walk_forward(p, H, progress=lambda s: None):
    """Out-of-sample test over the last ~5 years in TEST_BLOCKS blocks. Returns metrics for k = 1, 2, 3, 5 picks."""
    dates = np.array(sorted(p["date"].unique()))
    labeled = p.dropna(subset=["fwd"] + FEATURES)
    ldates = np.array(sorted(labeled["date"].unique()))
    if len(ldates) < 600:
        raise RuntimeError("Not enough history to test the model")
    test_span = min(TEST_DAYS, len(ldates) - 500)
    starts = np.linspace(len(ldates) - test_span, len(ldates), TEST_BLOCKS + 1).astype(int)
    oos = []
    for i in range(TEST_BLOCKS):
        progress(f"Testing on past data ({i + 1}/{TEST_BLOCKS})")
        t0, t1 = ldates[starts[i]], ldates[min(starts[i + 1], len(ldates) - 1)]
        cut = ldates[max(0, starts[i] - H - 1)]          # purge: training labels must end before the test starts
        train = labeled[labeled["date"] <= cut]
        test = labeled[(labeled["date"] >= t0) & (labeled["date"] < t1)].copy()
        progress(f"  trained on {len(train):,} past rows (up to {pd.Timestamp(cut).date()}), testing "
                 f"{pd.Timestamp(t0).date()} → {pd.Timestamp(t1).date()} ({len(test):,} rows it has never seen)")
        reg = _fit(train)
        test["pred"] = reg.predict(test[FEATURES].astype("float32"))
        top = test[test.groupby("date")["pred"].rank(ascending=False) <= 3]
        progress(f"  result: its top-3 picks returned {top['fwd'].mean() * 100:+.2f}% on average vs "
                 f"{test['fwd'].mean() * 100:+.2f}% for all stocks, made money {(top['fwd'] > 0).mean() * 100:.0f}% of the time")
        oos.append(test)
    oos = pd.concat(oos)
    oos["pct"] = oos.groupby("date")["pred"].rank(pct=True)
    oos["prob"] = oos["pred"] > 0
    res = {"H": H, "test_from": str(pd.Timestamp(oos["date"].min()).date()),
           "test_to": str(pd.Timestamp(oos["date"].max()).date()), "rows": int(len(oos))}
    # "up/down right" = did the stocks it rated above average really beat the average?
    res["direction_acc"] = round(float((oos["prob"] == (oos["xs"] > 0)).mean()), 3)
    res["base_up_rate"] = round(float((oos["fwd"] > 0).mean()), 3)
    ic = oos.groupby("date")[["pred", "fwd"]].apply(lambda g: g["pred"].corr(g["fwd"], method="spearman"))
    res["ic"] = round(float(ic.mean()), 3)
    res["ic_t"] = round(float(ic.mean() / ic.std() * math.sqrt(len(ic) / max(H, 1))), 1)   # >2 = unlikely to be luck
    res["years"] = round(len(ic) / 252, 1)
    # calibration: what really happened to stocks in each model-rank bucket
    res["buckets"] = []
    for lo, hi, name in BUCKETS:
        g = oos[(oos["pct"] >= lo) & (oos["pct"] < hi)]
        res["buckets"].append({"name": name, "lo": lo, "hi": hi, "n": int(len(g)),
                               "mean": round(float(g["fwd"].mean()), 4), "median": round(float(g["fwd"].median()), 4),
                               "win": round(float((g["fwd"] > 0).mean()), 3),
                               "p10": round(float(g["fwd"].quantile(0.1)), 4), "p90": round(float(g["fwd"].quantile(0.9)), 4)})
    step = max(1, H // 4)                                  # sample test dates (overlapping windows, said in the app)
    sample_dates = sorted(oos["date"].unique())[::step]
    sub = oos[oos["date"].isin(sample_dates)]
    for k in (1, 2, 3, 5):
        t = _picks_per_date(sub, k)
        r = t["ret"]
        res[f"k{k}"] = {
            "n": int(len(t)), "mean": round(float(r.mean()), 4), "median": round(float(r.median()), 4),
            "p10": round(float(r.quantile(0.1)), 4), "p25": round(float(r.quantile(0.25)), 4),
            "p75": round(float(r.quantile(0.75)), 4), "p90": round(float(r.quantile(0.9)), 4),
            "win": round(float((r > 0).mean()), 3), "beat_nifty": round(float((r > t["nifty"]).mean()), 3),
            "hit": round(float(t["hit"].mean()), 3), "worst": round(float(r.min()), 4), "best": round(float(r.max()), 4),
            "nifty_mean": round(float(t["nifty"].mean()), 4), "nifty_win": round(float((t["nifty"] > 0).mean()), 3),
            "random_mean": round(float(t["all"].mean()), 4),
        }
    return res


_cache = {}
_lock = threading.Lock()
_job = {"running": False, "step": "", "error": "", "finished": 0.0, "id": 0, "log": []}


def logger(job):
    """progress(msg) for a job dict: sets the current step and appends a timestamped line to its live log."""
    def progress(msg):
        job["log"].append({"t": A.now_ist().strftime("%H:%M:%S"), "m": msg})
        del job["log"][:-400]
        if not msg.startswith("  "):
            job["step"] = msg
        print(f"[{job['log'][-1]['t']}] {msg}", flush=True)
    return progress
_data = {"t": 0.0, "panel": None, "nifty": None, "raw": None}
_hist = {"day": "", "raw": None}


def job_status(after=0):
    d = {k: v for k, v in _job.items() if k != "log"}
    d["log"], d["log_n"] = _job["log"][after:], len(_job["log"])
    return d


_data_lock = threading.Lock()


def get_data(max_age=240, progress=lambda s: None):
    """Fresh prices (re-downloaded if older than 4 minutes) and the feature table."""
    with _data_lock:
        if _data["panel"] is None or time.time() - _data["t"] > max_age:
            syms = [U.yahoo(s) for s, _, _ in U.STOCKS] + [U.yahoo(s) for s, _, _ in U.ETFS] + [U.NIFTY, U.VIX]
            t = time.time()
            today = A.now_ist().strftime("%Y-%m-%d")
            if _hist["day"] != today or _hist["raw"] is None:
                progress(f"Downloading {HISTORY} of daily prices for {len(syms)} stocks, ETFs and indices (Yahoo Finance, once a day)")
                raw = A.download(syms, period=HISTORY)
                if U.NIFTY not in raw:
                    raise RuntimeError("Could not download prices (internet down?)")
                _hist.update(day=today, raw=raw)
            else:
                progress("Downloading the latest prices (last month) and joining them to today's long history")
                fresh = A.download(syms, period="1mo")
                raw = {}
                for s, h in _hist["raw"].items():
                    f = fresh.get(s)
                    if f is None or f.empty:
                        raw[s] = h
                        continue
                    j = pd.concat([h[h.index < f.index.min()], f])
                    raw[s] = j if s.startswith("^") or "=" in s else A.adjust_jumps(j)
            progress(f"  got {len(raw)} price histories in {time.time() - t:.0f}s")
            progress("Reading the patterns of every stock on every day (trend, momentum, RSI, volume, volatility…)")
            panel, nifty = build_panel(raw)
            progress(f"  {len(panel):,} stock-days × {len(FEATURES)} patterns ready")
            _data.update(t=time.time(), panel=panel, nifty=nifty, raw=raw)
        else:
            progress(f"Using prices downloaded {time.time() - _data['t']:.0f}s ago")
        return _data["panel"], _data["nifty"], _data["raw"]


def model_for(H, progress=lambda s: None):
    """Trained models + their test results for horizon H. Retrained once a day (after new closes)."""
    today = A.now_ist().strftime("%Y-%m-%d")
    hit = _cache.get(H)
    f = MODELS / f"h{H}.pkl"
    if hit is None and f.exists():
        try:
            hit = pickle.loads(f.read_bytes())
        except Exception:  # noqa: BLE001
            hit = None
    if hit and hit.get("day") == today and hit.get("v") == MODEL_VERSION:
        _cache[H] = hit
        progress(f"Model for {H} trading days already trained today ({hit['trained']}): skipping training")
        return hit
    with _lock:
        if _cache.get(H, {}).get("day") == today:
            return _cache[H]
        progress(f"Training a new model for {H} trading days (first time today: about 2-4 minutes)")
        panel, nifty, _ = get_data(progress=progress)
        p = add_target(panel, nifty, H)
        progress(f"Honest test: train only on the past, check on the next months, {TEST_BLOCKS} times over the last ~5 years")
        test = walk_forward(p, H, progress)
        progress(f"Training the final model on all {HISTORY} of history")
        reg = _fit(p.dropna(subset=["fwd"] + FEATURES))
        hit = {"day": today, "v": MODEL_VERSION, "H": H, "reg": reg, "test": test,
               "trained": A.now_ist().strftime("%Y-%m-%d %H:%M")}
        f.write_bytes(pickle.dumps(hit))
        _cache[H] = hit
        progress("  model saved")
        return hit


# ---------------- explain a pick in words ----------------
def patterns(r):
    out = []
    if r["r21"] > 0.05:
        out.append(f"up {r['r21'] * 100:.0f}% in the last month")
    elif r["r21"] < -0.05:
        out.append(f"down {abs(r['r21']) * 100:.0f}% in the last month (possible rebound)")
    if r["rs63"] > 0.05:
        out.append(f"beat Nifty by {r['rs63'] * 100:.0f}% over 3 months")
    if r["d50"] > 0 and r["d200"] > 0:
        out.append("above its 50 and 200-day averages (uptrend)")
    elif r["d200"] < 0:
        out.append("below its 200-day average (long trend down)")
    if r["hi252"] > -0.03:
        out.append("at a 52-week high (breakout)")
    elif r["hi252"] < -0.25:
        out.append(f"{abs(r['hi252']) * 100:.0f}% below its 52-week high")
    if r["vr5"] > 0.4:
        out.append("trading volume rising sharply")
    if r["rsi"] > 72:
        out.append(f"RSI {r['rsi']:.0f}: overbought, may pause")
    elif r["rsi"] < 32:
        out.append(f"RSI {r['rsi']:.0f}: oversold")
    if r["macd"] > 0:
        out.append("momentum turning up (MACD)")
    return out[:5]


# ---------------- Find: the best stocks for an amount and a number of days ----------------
RISK_VOL = {"safe": 0.28, "balanced": 0.40, "aggressive": 0.80}


def find(amount, days, risk="balanced", progress=lambda s: None):
    H = trading_days(days)
    progress(f"Find: ₹{amount:,.0f} for {days} days ({H} trading days), risk: {risk}")
    panel, nifty, raw = get_data(progress=progress)
    m = model_for(H, progress)
    progress(f"Scoring {panel['sym'].nunique()} stocks on today's patterns")
    last = panel[panel["date"] == panel["date"].max()].dropna(subset=FEATURES + RAW).copy()
    X = last[FEATURES].astype("float32")
    last["pred"] = m["reg"].predict(X)
    last["pct"] = last["pred"].rank(pct=True)
    last = last.sort_values("pred", ascending=False)
    t = m["test"]

    def bucket(pc):
        return next((b for b in t["buckets"] if b["lo"] <= pc < b["hi"]), t["buckets"][-1])

    ranked = []
    for _, r in last.iterrows():
        sl = float(r["close"] * (1 - min(0.15, max(0.04, STOP_ATR * r["atr"] * math.sqrt(max(H, 1) / 5) / 1.5))))
        ranked.append({"sym": r["sym"], "name": U.NAME_OF.get(r["sym"], r["sym"]), "sector": U.SECTOR_OF.get(r["sym"], ""),
                       "price": round(float(r["close"]), 2), "pred": round(float(r["pred"]), 4),
                       "prob": bucket(r["pct"])["win"], "tested_avg": bucket(r["pct"])["mean"],
                       "bucket": bucket(r["pct"])["name"], "vol": round(float(r["vol63"]), 3),
                       "r21": round(float(r["r21"]), 4), "rsi": round(float(r["rsi"]), 1),
                       "stop": round(sl, 2), "patterns": patterns(r),
                       "spark": [round(float(x), 2) for x in raw[U.yahoo(r["sym"])]["Close"].iloc[-60:]]})

    progress("  top 5 by the model: " + ", ".join(f"{s['sym']} {s['pred'] * 100:+.1f}%" for s in ranked[:5]))
    maxvol = RISK_VOL.get(risk, 0.40)
    # pred = expected return ABOVE the average large cap; tested_avg = what such ranks really returned in the test
    ok = [s for s in ranked if s["pred"] > 0 and s["tested_avg"] > 0 and s["prob"] >= 0.5 and s["vol"] <= maxvol and s["price"] <= amount]
    k = 1 if amount < 6000 else 2 if amount < 20000 else 3 if amount < 60000 else 5
    # prefer stocks cheap enough that most of the money gets used (whole shares only)
    fits = [s for s in ok if s["price"] <= amount / k * 0.6]
    if len(fits) >= k:
        ok = fits
    chosen, used_sectors = [], set()
    for s in ok:
        if s["sector"] in used_sectors:
            continue
        chosen.append(s)
        used_sectors.add(s["sector"])
        if len(chosen) == k:
            break
    progress(f"Filtering: expected gain > 0, volatility ≤ {maxvol * 100:.0f}%/yr, price ≤ ₹{amount:,.0f}, one per sector "
             f"→ {len(ok)} stocks qualify, choosing {len(chosen)}")
    k = max(1, len(chosen))
    # whole shares, equal split, then top up with leftovers
    budget = amount / k
    for s in chosen:
        s["qty"] = int(budget // s["price"])
    left = amount - sum(s["qty"] * s["price"] for s in chosen)
    for s in sorted(chosen, key=lambda s: -s["pred"]):
        extra = int(left // s["price"])
        if extra:
            s["qty"] += extra
            left -= extra * s["price"]
    chosen = [s for s in chosen if s["qty"] > 0]
    invested = sum(s["qty"] * s["price"] for s in chosen)
    cost = 0.0
    for s in chosen:
        ch = planner.charges(s["price"], s["price"] * (1 + max(s["tested_avg"], 0)), s["qty"])
        s["charges"] = ch["total"]
        s["target"] = round(s["price"] * (1 + s["tested_avg"]), 2)
        s["amount"] = round(s["qty"] * s["price"], 2)
        cost += ch["total"]

    bt = t.get(f"k{min([1, 2, 3, 5], key=lambda x: abs(x - max(1, len(chosen))))}")
    outcome = None
    if chosen and bt:
        def money(r):
            return round(invested * (1 + r) - cost + left)
        outcome = {"invested": round(invested), "cash_left": round(left), "charges": round(cost),
                   "bad": money(bt["p10"]), "typical": money(bt["median"]), "good": money(bt["p90"]),
                   "average": money(bt["mean"]), "worst": money(bt["worst"]),
                   "win": bt["win"], "beat_nifty": bt["beat_nifty"], "model_view": money(
                       sum(s["tested_avg"] * s["qty"] * s["price"] for s in chosen) / invested if invested else 0)}
    fd = round(amount * (1 + 0.065 * days / 365))
    nifty_typ = round(amount * (1 + (bt or {}).get("nifty_mean", 0))) if bt else None
    # an edge must beat both the Nifty and simply holding all of these stocks equally (which removes the
    # "today's winners" advantage of the test), and make money more often than not
    edge = bool(bt and bt["mean"] > max(bt["nifty_mean"], bt["random_mean"]) + 0.002 and bt["win"] >= 0.55)

    verdict = []
    if not chosen:
        verdict.append("No stock passes the filters today for this amount, time and risk. Best option now: "
                       "keep the money in a liquid fund / FD, or buy NIFTYBEES.")
    elif not edge:
        verdict.append(f"Honest result: at {days} days the model did NOT clearly beat simply buying the Nifty in testing. "
                       "Consider NIFTYBEES instead, or use these picks with small money only.")
    else:
        verdict.append(f"In testing on {t['test_from'][:4]}-{t['test_to'][:4]} (data the model never saw), these kinds of picks beat the Nifty {bt['beat_nifty'] * 100:.0f}% "
                       f"of the time and made money {bt['win'] * 100:.0f}% of the time over {days} days.")
    if outcome and chosen and outcome["typical"] - fd < amount * 0.01:
        verdict.append(f"Note: the typical result (Rs {outcome['typical']:,}) is about the same as a fixed deposit "
                       f"(Rs {fd:,}), but with real risk of losing money (bad case Rs {outcome['bad']:,}).")
    if days <= 10:
        verdict.append("Very short periods are mostly noise: even good stocks often fall in a week.")
    if cost > amount * 0.01 and chosen:
        verdict.append(f"Charges (~Rs {cost:.0f}) eat {cost / amount * 100:.1f}% of this amount: with small money, fewer stocks is better.")
    verdict.append("Place the stop-loss on Groww right after buying (GTT / stop-loss order). Sell on day "
                   f"{days} or earlier if the stop-loss hits.")

    progress("Result: " + (", ".join(f"buy {s['qty']} × {s['sym']} @ ₹{s['price']:,.2f} (stop-loss ₹{s['stop']:,.2f})" for s in chosen)
                           or "no stock qualifies today"))
    return {"amount": amount, "days": days, "H": H, "risk": risk, "picks": chosen, "outcome": outcome,
            "fd": fd, "nifty_typical": nifty_typ, "edge": edge, "verdict": verdict, "test": t,
            "ranked": ranked[:25], "model_trained": m["trained"], "data_date": str(pd.Timestamp(panel["date"].max()).date()),
            "time": A.now_ist().strftime("%H:%M:%S"), "market_open": A.market_open()}


_last = {}


def run_find(amount, days, risk):
    if _job["running"]:
        return False
    _job.update(running=True, step="Starting", error="", id=_job["id"] + 1, log=[])

    def work():
        try:
            prev = _last.get("result")
            res = find(amount, days, risk, progress=logger(_job))
            if prev and prev.get("days") == days:
                old = {s["sym"]: i for i, s in enumerate(prev["ranked"])}
                for i, s in enumerate(res["ranked"]):
                    s["move"] = (old[s["sym"]] - i) if s["sym"] in old else None
            _last["result"] = res
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            _job["error"] = str(e)
            logger(_job)(f"ERROR: {e}")
        finally:
            if not _job["error"]:
                logger(_job)("Done ✓")
            _job.update(running=False, step="Done", finished=time.time())

    threading.Thread(target=work, daemon=True).start()
    return True


def last_result():
    return _last.get("result")


def warm(horizons=(5, 14, 30, 90)):
    """Pre-train the common horizons after the daily analysis, so Find answers fast."""
    for d in horizons:
        try:
            model_for(trading_days(d))
        except Exception:  # noqa: BLE001
            traceback.print_exc()
