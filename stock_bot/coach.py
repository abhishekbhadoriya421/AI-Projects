"""The Coach: a mentor for someone who knows nothing about the stock market.

Every 2 hours while the market is open (and before it opens) it looks at the market, your stocks and the
model, and writes a short to-do list in plain words: what to buy, what to sell, what to leave alone, or
"nothing to do". It follows safety rules a beginner should never break:

  1. Safety money first: 6 months of expenses stay outside the market.
  2. Most money grows slowly and safely: a monthly SIP in the whole market (NIFTYBEES / Nifty 50 index fund).
  3. Only money you said you can lose is ever used for trades, and one trade may lose at most a quarter of it.
  4. Every trade has a stop-loss (automatic sell if it falls) and a sell-by date, decided BEFORE buying.
  5. No new trades when the model's tested edge is weak. Waiting is a decision. In a falling / nervous market
     trades are allowed but half-size: in the 2014-2026 test, model picks bought in fearful markets did as well
     or better (blocking them cost money), but those tests only contain survivors, so we stay careful.
  6. No futures & options, no borrowing (margin), no tips. Those are how beginners lose money fast.
"""
import threading
import time
import traceback
from datetime import date, timedelta

import analysis as A
import quant
import store
import universe as U

TRADE_DAYS = 30
MAX_LOSS_SHARE = 0.25      # one trade may lose at most 25% of the money you said you can lose
RUN_TIMES = [(8, 55), (9, 30), (11, 30), (13, 30), (15, 25)]   # IST, weekdays: pre-market + every 2 hours

_job = {"running": False, "step": "", "error": "", "finished": 0.0, "id": 0, "log": []}


def job_status(after=0):
    d = {k: v for k, v in _job.items() if k != "log"}
    d["log"], d["log_n"] = _job["log"][after:], len(_job["log"])
    return d


def buy_steps(sym, qty, stop, kind="trade"):
    steps = [f"Open Groww → tap Search → type {sym} → open the stock.",
             f"Tap Buy → choose Delivery (not Intraday) → Quantity {qty} → Market order → confirm with your PIN."]
    if stop:
        steps.append(f"Right after: on the same stock tap ⋮ / More → Stop loss (or GTT) → Sell, Quantity {qty}, "
                     f"trigger price ₹{stop:,.2f}. Now Groww sells automatically if it falls that low.")
    steps.append("Come back here and tap \"I bought it\" so I can watch it for you.")
    return steps


def sell_steps(sym, qty):
    return [f"Open Groww → Stocks → Holdings → {sym}.",
            "If a stop-loss / GTT order is still open for it, cancel it first (Orders tab).",
            f"Tap Sell → Delivery → Quantity {qty} → Market order → confirm.",
            "Come back here and tap \"I sold it\"."]


def decide(progress=lambda s: None):
    s = store.settings()
    now = A.now_ist()
    today = now.date()
    acts = []

    def act(kind, title, text, **kw):
        acts.append({"id": f"{kind}-{len(acts)}-{int(time.time())}", "kind": kind, "title": title, "text": text, **kw})

    progress(f"Coach check started ({now:%d %b %H:%M} IST)")

    # ---- 1. safety money ----
    if not s["emergency_ok"]:
        need = 6 * float(s["monthly_expenses"] or 0)
        act("safety", "First: keep your safety money aside",
            (f"Keep ₹{need:,.0f} (6 months of your expenses) " if need else "Keep 6 months of your expenses ")
            + "in a savings account or fixed deposit, never in stocks. If you lose your job or get sick, this money "
              "saves you from selling stocks at a loss. When it's ready, tick \"I have my safety money\" in Coach settings.")
        progress("  safety money not confirmed yet → no stock trades until it is")

    # ---- 2. the market ----
    progress("Checking the market: Nifty trend, fear index (VIX), how many stocks are rising")
    rep = store.latest_report()
    age = time.time() - (time.mktime(time.strptime(rep["created"], "%Y-%m-%d %H:%M")) if rep else 0)
    if not rep or age > 3 * 3600 or (A.market_open() and age > 1800):
        progress("  market data is old: running a fresh full analysis (~30 s)")
        rep = A.build_report() or rep
    if not rep:
        raise RuntimeError("Couldn't analyse the market (internet down?)")
    reg = rep["regime"]
    vix = next((i["price"] for i in rep["indices"] if i["sym"] == U.VIX), None)
    nifty = next((i for i in rep["indices"] if i["sym"] == U.NIFTY), {})
    market_ok = reg["mood"] in ("bullish", "positive", "neutral") and (vix or 15) < 24
    progress(f"  Nifty {nifty.get('price', 0):,.0f} ({(nifty.get('chg1d') or 0) * 100:+.2f}% today) · {reg['label']} · "
             f"VIX {vix or 0:.1f} → {'OK for new trades' if market_ok else 'NOT safe for new trades'}")

    # ---- 3. your stocks ----
    hs = store.holdings()
    open_trade_money, hold_lines = 0.0, []
    if hs:
        progress(f"Checking your {len(hs)} stock(s) against their stop-loss, target and sell-by date")
        qs = A.quotes(sorted({h["sym"] for h in hs}))
        for h in hs:
            price = (qs.get(h["sym"]) or {}).get("price")
            kind = h.get("kind") or "long"
            if kind == "trade":
                open_trade_money += h["qty"] * h["avg"]
            if not price:
                hold_lines.append(f"{h['sym']}: no price right now")
                continue
            gain = price / h["avg"] - 1
            money = (price - h["avg"]) * h["qty"]
            base = dict(sym=h["sym"], qty=h["qty"], price=price, holding_id=h["id"], avg=h["avg"],
                        steps=sell_steps(h["sym"], int(h["qty"])))
            if h.get("stop") and price <= h["stop"]:
                act("sell", f"SELL {h['sym']} now: stop-loss reached",
                    f"It fell to ₹{price:,.2f} (your stop-loss ₹{h['stop']:,.2f}). Sell it now and accept the small loss "
                    f"(₹{money:,.0f}). This rule is what stops a small loss becoming a big one. If Groww's automatic "
                    f"stop-loss already sold it, just tap \"I sold it\".", reason="stop-loss", **base)
                progress(f"  {h['sym']}: ₹{price:,.2f} ≤ stop ₹{h['stop']:,.2f} → SELL")
            elif h.get("target") and price >= h["target"]:
                act("sell", f"SELL {h['sym']}: target reached, take the profit",
                    f"It is ₹{price:,.2f}, above your target ₹{h['target']:,.2f}. Profit ≈ ₹{money:,.0f} ({gain * 100:+.1f}%). "
                    "Take it: profits that aren't taken often disappear.", reason="target", **base)
                progress(f"  {h['sym']}: ₹{price:,.2f} ≥ target → SELL (profit)")
            elif h.get("sell_by") and today >= date.fromisoformat(h["sell_by"]):
                act("sell", f"SELL {h['sym']}: its time is up",
                    f"This was a {TRADE_DAYS}-day trade and the date ({h['sell_by']}) has come. Now ₹{price:,.2f} "
                    f"({gain * 100:+.1f}%, ₹{money:,.0f}). Sell and free the money for the next idea.", reason="time", **base)
                progress(f"  {h['sym']}: sell-by date reached → SELL")
            elif kind == "trade" and h.get("stop") and gain > 0.06 and h["stop"] < h["avg"]:
                new_stop = round(h["avg"] * 1.005, 2)
                act("adjust", f"Move {h['sym']}'s stop-loss up to ₹{new_stop:,.2f}",
                    f"Your trade is up {gain * 100:.1f}% (₹{money:,.0f}). Raise the stop-loss to just above what you paid: "
                    "from now on this trade can't lose money. On Groww: Orders → your stop-loss/GTT for "
                    f"{h['sym']} → Modify → trigger ₹{new_stop:,.2f}.", holding_id=h["id"], sym=h["sym"], new_stop=new_stop)
                hold_lines.append(f"{h['sym']}: ₹{price:,.2f} ({gain * 100:+.1f}%)")
                progress(f"  {h['sym']}: up {gain * 100:.1f}% → move stop-loss to break-even")
            else:
                note = f"stop ₹{h['stop']:,.0f}" if h.get("stop") else "long-term"
                hold_lines.append(f"{h['sym']}: ₹{price:,.2f} ({gain * 100:+.1f}%, ₹{money:+,.0f}) · {note}"
                                  + (f" · sell by {h['sell_by']}" if h.get("sell_by") else ""))
                progress(f"  {h['sym']}: {gain * 100:+.1f}% → hold")
    if hold_lines:
        act("hold", "Hold these, nothing to do", "\n".join(hold_lines)
            + "\n\nDon't check prices every hour and don't panic on red days: the stop-losses protect you.")

    # ---- 4. monthly SIP (the safe, boring way that works) ----
    monthly = float(s["monthly"] or 0)
    etf = next((e for e in rep.get("etfs", []) if e["sym"] == "NIFTYBEES"), None)
    if monthly > 0 and s["emergency_ok"] and etf and (today.day <= 7 or not any(h["sym"] == "NIFTYBEES" for h in hs)):
        qty = int(monthly // etf["price"])
        act("sip", f"Monthly: invest ₹{monthly:,.0f} in the whole market",
            f"Buy {qty} NIFTYBEES (₹{etf['price']:,.2f} each): one share = a bit of all 50 biggest Indian companies. "
            "Do this every month, in good and bad markets, and don't sell for 5+ years. Historically this has grown "
            "about 10-12% a year on average (with bad years in between). Easier: start a monthly SIP in a Nifty 50 index "
            "fund (direct plan) on Groww and it happens automatically.",
            sym="NIFTYBEES", qty=qty, price=etf["price"], kind_hold="long", steps=buy_steps("NIFTYBEES", qty, None, "long"))
        progress(f"  monthly SIP due: {qty} × NIFTYBEES")

    # ---- 5. a new trade? ----
    loss_ok = float(s["loss_ok"] or 0)
    budget = loss_ok * 2 - open_trade_money          # trade money = 2x what you can lose (stop-losses cap the loss)
    if not s["emergency_ok"]:
        pass
    elif loss_ok <= 0:
        act("wait", "No trading for you right now",
            "You said you can't afford to lose any money. Then don't trade stocks with it: keep it in an FD / liquid fund "
            "and do the monthly SIP. You can change this in Coach settings.")
    elif budget < 300:
        act("wait", "No new trade: your trading money is already working",
            f"₹{open_trade_money:,.0f} is in open trades. I'll tell you when one closes.")
    else:
        progress(f"Asking the model for the best {TRADE_DAYS}-day trade for ₹{budget:,.0f} (safe stocks only)")
        r = quant.find(budget, TRADE_DAYS, "safe", progress)
        if r["picks"] and r["edge"]:
            cap = loss_ok * MAX_LOSS_SHARE * (1 if market_ok else 0.5)
            if not market_ok:
                progress("  market is weak/nervous → half-size trades")
            for p in r["picks"]:
                per = p["price"] - p["stop"]
                qty = min(p["qty"], int(cap / per) if per > 0 else p["qty"])
                if qty < 1:
                    continue
                max_loss = qty * per
                # The model was tested as "buy and hold for 30 days", so that is the plan: hold to the sell-by date,
                # protected by the stop-loss. Only an unusually big early jump is taken as profit.
                # (tested: taking profit at +12% cut returns, so only a really big jump counts)
                target = round(p["price"] * (1 + max(0.20, 3 * per / p["price"])), 2)
                sell_by = (today + timedelta(days=TRADE_DAYS)).isoformat()
                o = r["outcome"] or {}
                act("buy", f"BUY {qty} share{'s' if qty > 1 else ''} of {p['sym']}",
                    f"{p['name']} · about ₹{p['price']:,.2f} each = ₹{qty * p['price']:,.0f}.\n"
                    f"Stop-loss ₹{p['stop']:,.2f} → if wrong, you lose at most about ₹{max_loss:,.0f}.\n"
                    f"Plan: hold until {sell_by}, then sell. If it jumps to ₹{target:,.2f} "
                    f"(+{(target / p['price'] - 1) * 100:.0f}%) earlier, I'll tell you to take the profit.\n"
                    f"Why: {'; '.join(p['patterns'][:3]) or 'best score from the model'}.\n"
                    + ("" if market_ok else f"Market is {reg['label'].lower()}, so this trade is half the usual size.\n")
                    + f"Honest odds: in the {r['test']['test_from'][:4]}-{r['test']['test_to'][:4]} test, picks like this made money {o.get('win', 0) * 100:.0f}% of the time. "
                    "It's a small edge, not a sure thing: that's why the stop-loss is not optional.",
                    sym=p["sym"], qty=qty, price=p["price"], stop=p["stop"], target=target, sell_by=sell_by,
                    max_loss=round(max_loss), kind_hold="trade", steps=buy_steps(p["sym"], qty, p["stop"]))
                progress(f"  → BUY {qty} × {p['sym']} @ ₹{p['price']:,.2f}, stop ₹{p['stop']:,.2f}, max loss ₹{max_loss:,.0f}")
        elif r["picks"]:
            act("wait", "No trade today: the edge is too weak",
                "The model found candidates, but at 30 days its tested record isn't clearly better than just owning the Nifty "
                "today. When the odds aren't on your side, don't play. The SIP is the better move.")
            progress("  model edge too weak → no trade")
        else:
            act("wait", "No good trade today", "No safe stock passes all the checks right now. I'll look again in 2 hours.")
            progress("  nothing qualifies → no trade")

    order = {"sell": 0, "adjust": 1, "safety": 2, "buy": 3, "sip": 4, "wait": 5, "hold": 6}
    acts.sort(key=lambda a: order.get(a["kind"], 9))
    todo = [a for a in acts if a["kind"] in ("sell", "adjust", "buy", "sip", "safety")]
    if any(a["kind"] == "sell" for a in todo):
        head = f"⚠ {len(todo)} thing{'s' if len(todo) > 1 else ''} to do now"
    elif todo:
        head = f"{len(todo)} thing{'s' if len(todo) > 1 else ''} to do"
    else:
        head = "Nothing to do right now ✓"
    body = {"created": now.strftime("%Y-%m-%d %H:%M"), "headline": head, "actions": acts,
            "market": {"label": reg["label"], "mood": reg["mood"], "ok": market_ok, "vix": vix,
                       "nifty": nifty.get("price"), "nifty_chg": nifty.get("chg1d")},
            "next": next_run(now)}
    store.save_coach(body)
    progress(f"Done: {head}")
    return body


def next_run(now=None):
    now = now or A.now_ist()
    for d in range(0, 8):
        day = now + timedelta(days=d)
        if day.weekday() >= 5:
            continue
        for h, m in RUN_TIMES:
            if d > 0 or (h, m) > (now.hour, now.minute):
                return f"{'today' if d == 0 else day.strftime('%a %d %b')} {h:02d}:{m:02d}"
    return "next trading day"


def run():
    if _job["running"]:
        return False
    _job.update(running=True, step="Starting", error="", id=_job["id"] + 1, log=[])

    def work():
        p = quant.logger(_job)
        try:
            decide(p)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            _job["error"] = str(e)
            p(f"ERROR: {e}")
        finally:
            _job.update(running=False, finished=time.time())

    threading.Thread(target=work, daemon=True).start()
    return True


def summary():
    """Money made so far: closed trades + open positions."""
    tr = store.trades()
    realized = sum(t["pnl"] or 0 for t in tr)
    wins = sum((t["pnl"] or 0) > 0 for t in tr)
    return {"realized": round(realized, 2), "closed": len(tr), "wins": wins, "trades": tr[:30]}
