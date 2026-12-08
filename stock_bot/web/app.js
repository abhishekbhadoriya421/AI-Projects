/* StockBot app: runs on the phone (installed) or any browser. All analysis happens on the laptop. */
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const view = $("#view");

const S = {
  token: localStorage.getItem("sb_token") || "",
  rep: null, plan: null, repAt: 0, status: null,
  picksSeg: localStorage.getItem("sb_picks") || "short",
  meSeg: localStorage.getItem("sb_me") || "portfolio",
  allSort: "short", chartRange: "1y", lastJobEnd: 0,
};
let ACT = {};

const loginKey = (location.hash.match(/^#login=([\w-]{16,})/) || [])[1];
if (loginKey) {
  S.token = loginKey;
  localStorage.setItem("sb_token", loginKey);
  history.replaceState(null, "", location.pathname + "#coach");
}
if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});

// ---------------- helpers ----------------
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const isNum = (x) => typeof x === "number" && isFinite(x);
const inr = (x, d = 0) => isNum(x) ? "₹" + x.toLocaleString("en-IN", { maximumFractionDigits: d, minimumFractionDigits: d }) : "–";
const num = (x, d = 2) => isNum(x) ? x.toLocaleString("en-IN", { maximumFractionDigits: d, minimumFractionDigits: d }) : "–";
const pct = (x, d = 1, sign = true) => isNum(x) ? (sign && x > 0 ? "+" : "") + (x * 100).toFixed(d) + "%" : "–";
const cls = (x) => (isNum(x) ? (x > 0 ? "up" : x < 0 ? "down" : "") : "");
const sc = (s) => (s >= 62 ? "s-hi" : s >= 45 ? "s-mid" : "s-lo");
const riskChip = (r) => `<span class="chip ${r === "Low" ? "g" : r === "Medium" ? "" : r === "High" ? "y" : "r"}">${esc(r)} risk</span>`;
const lakh = (x) => !isNum(x) ? "–" : x >= 1e7 ? "₹" + (x / 1e7).toFixed(2) + " Cr" : x >= 1e5 ? "₹" + (x / 1e5).toFixed(2) + " L" : inr(x);
const spinner = (t = "Loading…") => `<div class="mid"><span class="spinner"></span> <span class="muted">${esc(t)}</span></div>`;
const disclaimer = `<p class="disclaimer">StockBot is a research tool, not a SEBI-registered adviser. Scores come from past prices and
  reported numbers; markets can do anything. Decide yourself, invest only what you can leave alone, always use a stop-loss when trading.</p>`;

function toast(msg, err = false) {
  const t = $("#toast");
  t.textContent = msg;
  t.className = "toast" + (err ? " err" : "");
  clearTimeout(toast.t);
  toast.t = setTimeout(() => t.classList.add("hidden"), err ? 5000 : 2600);
}

async function api(path, opts = {}) {
  const headers = { Authorization: "Bearer " + S.token, ...(opts.headers || {}) };
  if (opts.body) headers["Content-Type"] = "application/json";
  let r;
  try { r = await fetch("/api" + path, { ...opts, headers }); }
  catch { $("#offline").classList.remove("hidden"); throw new Error("Can't reach your laptop"); }
  $("#offline").classList.add("hidden");
  if (r.status === 401) { logout(); throw new Error("Please log in again"); }
  if (!r.ok) {
    let m = r.statusText;
    try { m = (await r.json()).detail || m; } catch {}
    throw new Error(typeof m === "string" ? m : JSON.stringify(m));
  }
  return r.json();
}
const post = (p, b) => api(p, { method: "POST", body: JSON.stringify(b || {}) });
const del = (p) => api(p, { method: "DELETE" });

function logout() {
  localStorage.removeItem("sb_token");
  S.token = "";
  route();
}

document.addEventListener("click", (e) => {
  const go = e.target.closest("[data-go]");
  if (go) { location.hash = go.dataset.go; return; }
  const a = e.target.closest("[data-act]");
  if (a && ACT[a.dataset.act]) { e.preventDefault(); ACT[a.dataset.act](a, e); }
});
document.addEventListener("change", (e) => {
  const a = e.target.closest("[data-change]");
  if (a && ACT[a.dataset.change]) ACT[a.dataset.change](a, e);
});
const val = (id) => $("#" + id)?.value?.trim() ?? "";
const fval = (id) => parseFloat(val(id).replace(/[,₹\s]/g, "")) || 0;

// ---------------- charts (plain SVG) ----------------
function spark(arr, color) {
  const a = (arr || []).filter(isNum);
  if (a.length < 2) return "";
  const mn = Math.min(...a), mx = Math.max(...a), w = 70, h = 26, r = mx - mn || 1;
  const pts = a.map((v, i) => `${(i / (a.length - 1) * w).toFixed(1)},${(h - 2 - (v - mn) / r * (h - 4)).toFixed(1)}`).join(" ");
  const c = color || (a[a.length - 1] >= a[0] ? "var(--up)" : "var(--down)");
  return `<svg class="spark" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none"><polyline fill="none" stroke="${c}" stroke-width="1.6" points="${pts}"/></svg>`;
}

function lineChart(series, opts = {}) {
  const W = 340, H = opts.h || 170, P = { l: 4, r: 46, t: 8, b: 18 };
  const all = series.flatMap((s) => s.data.filter(isNum));
  if (!all.length) return "";
  let mn = Math.min(...all), mx = Math.max(...all);
  const pad = (mx - mn) * 0.06 || 1; mn -= pad; mx += pad;
  const n = Math.max(...series.map((s) => s.data.length));
  const X = (i) => P.l + (i / Math.max(1, n - 1)) * (W - P.l - P.r);
  const Y = (v) => P.t + (1 - (v - mn) / (mx - mn)) * (H - P.t - P.b);
  let g = "";
  for (let k = 0; k <= 3; k++) {
    const v = mn + (mx - mn) * k / 3, y = Y(v);
    g += `<line x1="${P.l}" x2="${W - P.r}" y1="${y}" y2="${y}" stroke="var(--border)" stroke-width=".5"/>
          <text x="${W - P.r + 4}" y="${y + 3}" fill="var(--muted)" font-size="9">${opts.fmt ? opts.fmt(v) : num(v, v > 1000 ? 0 : 1)}</text>`;
  }
  if (opts.area) {
    const [lo, hi] = opts.area;
    const up = hi.data.map((v, i) => `${X(i)},${Y(v)}`).join(" ");
    const dn = lo.data.map((v, i) => `${X(i)},${Y(v)}`).reverse().join(" ");
    g += `<polygon points="${up} ${dn}" fill="${opts.areaColor || "rgba(56,189,248,.15)"}"/>`;
  }
  for (const s of series) {
    let d = "", pen = false;
    s.data.forEach((v, i) => { if (isNum(v)) { d += (pen ? "L" : "M") + X(i).toFixed(1) + "," + Y(v).toFixed(1); pen = true; } else pen = false; });
    g += `<path d="${d}" fill="none" stroke="${s.color}" stroke-width="${s.width || 1.6}" ${s.dash ? `stroke-dasharray="${s.dash}"` : ""}/>`;
  }
  if (opts.labels) g += `<text x="${P.l}" y="${H - 4}" fill="var(--muted)" font-size="9">${esc(opts.labels[0])}</text>
      <text x="${W - P.r}" y="${H - 4}" fill="var(--muted)" font-size="9" text-anchor="end">${esc(opts.labels[1])}</text>`;
  return `<svg class="chart" viewBox="0 0 ${W} ${H}">${g}</svg>`;
}

// ---------------- data ----------------
async function loadReport(force = false) {
  if (!force && S.rep && Date.now() - S.repAt < 120000) return;
  const d = await api("/report");
  S.rep = d.report; S.plan = d.plan; S.repAt = Date.now();
}

async function pollStatus() {
  if (!S.token) return;
  try {
    const st = await api("/status");
    S.status = st;
    const c = $("#conn");
    if (st.job.running) { c.className = "conn busy"; $("#connText").textContent = "Analysing…"; }
    else { c.className = "conn ok"; $("#connText").textContent = st.market_open ? "Market open" : "Market closed"; }
    if (S.lastJobEnd && st.job.finished > S.lastJobEnd && !st.job.running) {
      S.repAt = 0;
      if (st.job.error) toast("Analysis failed: " + st.job.error, true); else toast("New analysis ready");
      const tab = (location.hash.slice(1).split("/")[0]) || "today";
      if (tab === "today" || tab === "picks" || (tab === "plan" && !$("#calcOut")?.innerHTML)) route();
    }
    S.lastJobEnd = st.job.finished || S.lastJobEnd || 1;
  } catch { $("#conn").className = "conn bad"; $("#connText").textContent = "Offline"; }
}
setInterval(pollStatus, 15000);

// ---------------- router ----------------
async function route() {
  ACT = {};
  clearInterval(S.findPoll); clearInterval(S.liveTimer); clearInterval(S.aiPoll); clearInterval(S.askPoll);
  S.routeId = (S.routeId || 0) + 1;
  if (!S.token) return renderLogin();
  const [tab, arg] = (location.hash.slice(1) || "coach").split("/");
  const navTab = ["find", "picks", "plan", "me", "stock", "more"].includes(tab) ? "more" : tab;
  $$("#tabbar a").forEach((a) => a.classList.toggle("on", a.dataset.tab === navTab));
  window.scrollTo(0, 0);
  try {
    if (tab === "find") await renderFind();
    else if (tab === "picks") await renderPicks();
    else if (tab === "stock") await renderStock(arg ? decodeURIComponent(arg) : "");
    else if (tab === "plan") await renderPlan();
    else if (tab === "me") await renderMe();
    else if (tab === "today") await renderToday();
    else if (tab === "ask") await renderAsk();
    else if (tab === "journal") await renderJournal();
    else if (tab === "more") renderMore();
    else await renderCoach();
  } catch (e) {
    view.innerHTML = `<div class="card"><b>Couldn't load</b><p class="muted">${esc(e.message)}</p>
      <button data-act="retry">Try again</button></div>`;
    ACT.retry = () => route();
  }
}
window.addEventListener("hashchange", route);

function renderLogin() {
  $$("#tabbar a").forEach((a) => a.classList.remove("on"));
  view.innerHTML = `<div class="card"><h1>Log in</h1>
    <p class="muted">On the laptop double-click <b>show_login.bat</b> and scan the QR code with this phone's camera,
    or paste the access key here.</p>
    <label>Access key</label><input id="key" autocomplete="off">
    <p></p><button class="primary big" data-act="login">Log in</button></div>`;
  ACT.login = async () => {
    S.token = val("key").replace(/^.*#login=/, "");
    localStorage.setItem("sb_token", S.token);
    try { await api("/status"); location.hash = "#coach"; route(); pollStatus(); } catch (e) { toast(e.message, true); }
  };
}

function needReport() {
  const running = S.status?.job?.running;
  view.innerHTML = `<div class="card mid"><span class="spinner"></span>
    <p style="margin-top:10px"><b>${running ? "Analysing the market…" : "No analysis yet"}</b></p>
    <p class="muted">${running ? esc(S.status.job.step) + " (takes about a minute)" : "Start the first analysis."}</p>
    ${running ? "" : `<button class="primary" data-act="refresh">Analyse now</button>`}</div>`;
  ACT.refresh = refresh;
}
async function refresh() {
  const r = await post("/refresh");
  toast(r.started ? "Analysis started: about a minute" : "Already running");
  await pollStatus();
}

// ---------------- TODAY ----------------
async function renderToday() {
  const rid = S.routeId;
  view.innerHTML = spinner();
  await loadReport(true);
  if (rid !== S.routeId) return;
  if (!S.status) await pollStatus();
  const r = S.rep;
  if (!r) return needReport();
  const g = r.regime, b = r.breadth;
  const run = S.status?.job?.running;
  const ix = r.indices.map((i) => `<div class="idx"><div class="n">${esc(i.name)}</div>
      <div class="p">${num(i.price, i.price > 1000 ? 0 : 2)}</div>
      <div class="row between nowrap"><span class="${i.sym === "^INDIAVIX" ? (i.chg1d > 0 ? "down" : "up") : cls(i.chg1d)} small-t">${pct(i.chg1d, 2)}</span>
      ${spark(i.spark.slice(-30), i.sym === "^INDIAVIX" ? "var(--warn)" : null)}</div></div>`).join("");
  const sectors = r.sectors.map((s) => {
    const m = s.momentum || 0, w = Math.min(50, Math.abs(m) * 400);
    return `<div class="list-row"><div style="width:92px" class="small-t">${esc(s.name)}</div>
      <div class="grow"><div class="bar split"><i style="${m >= 0 ? `left:50%;width:${w}%` : `left:${50 - w}%;width:${w}%;background:var(--down)`}"></i></div></div>
      <div class="num small-t ${cls(s.chg1d)}" style="width:54px;text-align:right">${pct(s.chg1d)}</div>
      <div class="num small-t ${cls(s.chg1m)}" style="width:54px;text-align:right">${pct(s.chg1m)}</div></div>`;
  }).join("");
  const glob = r.global.map((x) => `<div class="kv"><span>${esc(x.name)}</span><b>${num(x.price, x.price > 100 ? 0 : 2)}</b>
      <span class="${cls(x.chg1d)}" style="font-size:.8rem;text-transform:none">${pct(x.chg1d, 2)}</span></div>`).join("");
  const mover = (s) => `<div class="list-row tap" data-go="#stock/${encodeURIComponent(s.sym)}">
      <div class="grow"><div class="sym">${esc(s.sym)}</div><div class="name">${esc(s.name)}</div></div>
      <div class="price"><div>${num(s.price)}</div><div class="small-t ${cls(s.chg1d)}">${pct(s.chg1d, 2)}</div></div></div>`;
  const plan = S.plan;
  const money = plan ? plan.blocks.map((x) => `<div class="list-row"><div class="grow small-t">${esc(x.name)}</div>
      <div class="num small-t muted">${x.pct}%</div><div class="num" style="width:90px;text-align:right">${inr(x.amount)}</div></div>`).join("") : "";
  view.innerHTML = `
    <div class="card regime ${esc(g.mood)}">
      <div class="row between"><div class="lbl">${esc(g.label)}</div>
        <button class="small" data-act="refresh" ${run ? "disabled" : ""}>${run ? '<span class="spinner"></span>' : "↻"} Refresh</button></div>
      <p style="margin-top:6px">${esc(g.advice)}</p>
      <details><summary class="muted">Why</summary><ul class="muted small-t">${g.notes.map((n) => `<li>${esc(n)}</li>`).join("")}</ul></details>
      <div class="muted small-t">Updated ${esc(r.created)} IST · prices of ${esc(r.data_date)}${r.market_open ? " (live, ~15 min delay)" : ""}</div>
    </div>
    <div class="hscroll">${ix}</div>
    <h2>Today's brief</h2>
    <div class="card"><ul>${r.brief.map((l) => `<li>${esc(l)}</li>`).join("")}</ul></div>
    <h2>Your money right now</h2>
    <div class="card tap" data-go="#plan">${money}
      <p class="muted small-t" style="margin-top:8px">For ${inr(plan?.settings?.capital)} now + ${inr(plan?.settings?.monthly)}/month,
      ${esc(plan?.settings?.risk_profile)} profile. Typical value in ${plan?.settings?.years} years:
      <b class="up">${lakh(plan?.projection?.end?.p50)}</b> (bad case ${lakh(plan?.projection?.end?.p10)}). Tap for details →</p></div>
    <h2>Market breadth</h2>
    <div class="card">
      <div class="row between small-t"><span class="up">▲ ${b.adv} rising</span><span class="down">${b.dec} falling ▼</span></div>
      <div class="bar" style="margin:6px 0 10px"><i style="width:${(b.adv / (b.adv + b.dec || 1) * 100).toFixed(0)}%"></i></div>
      <div class="grid3"><div class="kv"><span>Above 50-day</span><b>${pct(b.above50, 0, false)}</b></div>
        <div class="kv"><span>Above 200-day</span><b>${pct(b.above200, 0, false)}</b></div>
        <div class="kv"><span>52-wk highs</span><b>${b.highs}</b></div></div>
      <p class="muted small-t" style="margin-top:8px">Of ${b.total} large caps. Above 60% in uptrends = broad healthy market; below 40% = weak.</p>
    </div>
    <h2>Sectors (momentum)</h2>
    <div class="card"><div class="row between muted small-t"><span>strongest → weakest</span><span>today · 1 month</span></div>${sectors}</div>
    <h2>Global cues</h2>
    <div class="grid2">${glob}</div>
    <div class="movers" style="margin-top:12px">
      <div><h2>Top gainers</h2><div class="card">${r.gainers.map(mover).join("")}</div></div>
      <div><h2>Top losers</h2><div class="card">${r.losers.map(mover).join("")}</div></div>
    </div>
    ${disclaimer}`;
  ACT.refresh = refresh;
}

// ---------------- COACH (beginner mentor) ----------------
const KIND = {
  sell: ["🔴", "SELL", "r"], adjust: ["🟡", "PROTECT", "y"], safety: ["🛡", "SAFETY FIRST", "y"], buy: ["🟢", "BUY", "g"],
  sip: ["📅", "MONTHLY", "g"], wait: ["⏸", "WAIT", ""], hold: ["✋", "HOLD", ""],
};

async function renderCoach() {
  const rid = S.routeId;
  view.innerHTML = spinner("Loading your coach…");
  const [d, jr] = await Promise.all([api("/coach"), api("/journal").catch(() => null)]);
  if (rid !== S.routeId) return;
  const st = d.settings;
  const note = jr?.latest_note;
  if (!st.setup_done) return coachSetup(st);
  const c = d.coach, sm = d.summary;
  const card = (a) => {
    const [ico, lbl, col] = KIND[a.kind] || ["•", a.kind, ""];
    const btn = a.kind === "buy" || a.kind === "sip" ? `<button class="primary" data-act="cBought" data-id="${esc(a.id)}">✅ I bought it</button>`
      : a.kind === "sell" ? `<button class="danger" data-act="cSold" data-id="${esc(a.id)}">✅ I sold it</button>`
      : a.kind === "adjust" ? `<button data-act="cStop" data-id="${esc(a.id)}">✅ I moved the stop-loss</button>`
      : a.kind === "safety" ? `<button data-act="cSafe">✅ I have my safety money</button>` : "";
    return `<div class="card coach-card ${col}"><div class="row nowrap"><span style="font-size:1.6rem">${ico}</span>
      <div class="grow"><span class="chip ${col}">${lbl}</span><div class="ctitle">${esc(a.title)}</div></div></div>
      <div class="ctext">${esc(a.text)}</div>
      ${a.steps ? `<details><summary class="small-t">How to do it on Groww (step by step)</summary><ol class="small-t">${a.steps.map((x) => `<li>${esc(x)}</li>`).join("")}</ol></details>` : ""}
      ${btn ? `<div class="row" style="margin-top:8px">${btn}${a.sym ? `<button class="small" data-go="#stock/${encodeURIComponent(a.sym)}">Details</button>` : ""}</div>` : ""}
      <div id="f-${esc(a.id)}"></div></div>`;
  };
  view.innerHTML = `
    <div class="card regime ${c?.market?.ok ? "positive" : c ? "cautious" : "neutral"}">
      <div class="muted small-t">🧭 Your coach · last check ${esc(c?.created || "never")} · next ${esc(d.next)}</div>
      <div class="lbl" style="font-size:1.35rem;font-weight:800;margin:4px 0">${esc(c?.headline || "First check running…")}</div>
      ${c ? `<div class="small-t">Market: <b>${esc(c.market.label)}</b> · Nifty ${num(c.market.nifty, 0)} <span class="${cls(c.market.nifty_chg)}">${pct(c.market.nifty_chg, 2)}</span>
        · ${c.market.ok ? "OK for new trades" : "not safe for new trades"}</div>` : ""}
      <button class="big" style="margin-top:10px" data-act="cRun" id="cRunBtn">🔄 Check the market now</button>
      <div id="cLive"></div>
    </div>
    ${note ? `<div class="card claude-card tap" data-go="#ask"><div class="row between"><span class="who">🧠 Claude says · second opinion</span>
      <span class="muted small-t">${esc(note.ts.slice(5, 16))}</span></div><div class="note">${md(note.text)}</div>
      <div class="small-t" style="margin-top:6px;color:#4338ca">Open chat to read more or ask me →</div></div>` : ""}
    ${(c?.actions || []).length ? `<h2>What to do now</h2>` : ""}
    ${(c?.actions || []).map(card).join("")}
    <div class="card"><h3 style="margin-top:0">💰 Money made so far (closed trades)</h3>
      <div class="grid3"><div class="kv"><span>Profit / loss</span><b class="${cls(sm.realized)}">${inr(sm.realized)}</b></div>
        <div class="kv"><span>Trades</span><b>${sm.closed}</b></div><div class="kv"><span>Won</span><b>${sm.closed ? sm.wins + "/" + sm.closed : "–"}</b></div></div>
      ${sm.trades.length ? `<table style="margin-top:8px"><tr><th>Stock</th><th>Bought</th><th>Sold</th><th>P/L</th></tr>${sm.trades.slice(0, 10).map((t) => `<tr><td><b>${esc(t.sym)}</b><div class="name">${esc(t.reason)} · ${esc(t.sold)}</div></td>
        <td>${num(t.buy, 1)}</td><td>${num(t.sell, 1)}</td><td class="${cls(t.pnl)}">${inr(t.pnl)}</td></tr>`).join("")}</table>` : `<p class="muted small-t" style="margin-top:6px">Your results appear here after your first trade. Open stocks are in Portfolio.</p>`}</div>
    <div class="card"><h3 style="margin-top:0">📜 The rules I follow for you</h3><ol class="small-t">
      <li>Safety money (6 months of expenses) never goes into stocks.</li>
      <li>Most money grows through a monthly SIP in the whole market (NIFTYBEES / Nifty 50 index fund).</li>
      <li>Trades only use money you said you can lose (${inr(st.loss_ok)}), and one trade can lose at most a quarter of it.</li>
      <li>Every trade gets a stop-loss and a sell-by date before you buy.</li>
      <li>No new trades in falling or fearful markets, or when the model's tested edge is weak.</li>
      <li>Never: futures &amp; options, borrowing (margin), tips from Telegram/YouTube.</li></ol>
      <p class="muted small-t">Nobody can promise "no loss" in stocks: some trades will lose. These rules keep each loss small so the wins can add up.</p>
      <button class="small" data-act="cSetup">⚙ Change my answers</button></div>
    ${disclaimer}`;
  const find = (id) => c.actions.find((a) => a.id === id);
  const form = (id, html) => { $("#f-" + id).innerHTML = html; };
  ACT.cRun = () => coachRun();
  ACT.cSetup = () => coachSetup(st);
  ACT.cSafe = async () => { await post("/settings", { emergency_ok: true }); toast("Great. Checking again…"); coachRun(); };
  ACT.cBought = (el) => {
    const a = find(el.dataset.id);
    form(a.id, `<div class="grid2" style="margin-top:8px"><div><label>Shares you bought</label><input id="bq${a.id}" inputmode="decimal" value="${a.qty}"></div>
      <div><label>Price you paid</label><input id="bp${a.id}" inputmode="decimal" value="${a.price}"></div></div>
      <p></p><button class="primary" data-act="cBoughtSave" data-id="${esc(a.id)}">Save</button>`);
  };
  ACT.cBoughtSave = async (el) => {
    const a = find(el.dataset.id);
    await post("/coach/bought", { sym: a.sym, qty: fval("bq" + a.id), price: fval("bp" + a.id), stop: a.stop || null,
      target: a.target || null, sell_by: a.sell_by || null, kind: a.kind_hold || "trade" });
    toast("Saved. I'll watch it every 2 hours."); renderCoach();
  };
  ACT.cSold = (el) => {
    const a = find(el.dataset.id);
    form(a.id, `<div class="grid2" style="margin-top:8px"><div><label>Price you sold at</label><input id="sp${a.id}" inputmode="decimal" value="${a.price}"></div>
      <div><label>Shares sold</label><input id="sq${a.id}" inputmode="decimal" value="${a.qty}"></div></div>
      <p></p><button class="danger" data-act="cSoldSave" data-id="${esc(a.id)}">Save</button>`);
  };
  ACT.cSoldSave = async (el) => {
    const a = find(el.dataset.id);
    const r = await post("/coach/sold", { holding_id: a.holding_id, price: fval("sp" + a.id), qty: fval("sq" + a.id), reason: a.reason || "" });
    toast(r.pnl >= 0 ? `Profit ${inr(r.pnl)} saved 🎉` : `Loss ${inr(r.pnl)} saved: small losses are part of the plan`); renderCoach();
  };
  ACT.cStop = async (el) => {
    const a = find(el.dataset.id);
    await post("/coach/stop", { holding_id: a.holding_id, stop: a.new_stop }); toast("Stop-loss updated"); renderCoach();
  };
  if (d.job.running || !c) { S.coachLog = []; coachPoll(); }
}

async function coachRun() {
  try {
    await post("/coach/run");
    S.coachLog = [];
    $("#cLive")?.scrollIntoView({ behavior: "smooth", block: "center" });
    coachPoll();
  } catch (e) { toast(e.message, true); }
}

function coachPoll() {
  clearInterval(S.findPoll);
  S.coachLog = S.coachLog || [];
  const btn = $("#cRunBtn");
  if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> Checking the market…'; }
  S.findPoll = setInterval(async () => {
    try {
      const d = await api("/coach?after=" + S.coachLog.length);
      S.coachLog.push(...d.job.log);
      const box = $("#cLive");
      if (box) { box.innerHTML = `<div style="margin-top:10px">${terminal(S.coachLog, d.job.running, "Live: coach checking for you")}</div>`; scrollTerm(); }
      if (!d.job.running) {
        clearInterval(S.findPoll);
        if (d.job.error) toast("Check failed: " + d.job.error, true);
        else { toast("Check done ✓"); setTimeout(() => { if ((location.hash.slice(1) || "coach").startsWith("coach")) renderCoach(); }, 1500); }
      }
    } catch {}
  }, 1200);
}

function coachSetup(st) {
  view.innerHTML = `<h1>🧭 Let's set up your coach</h1>
    <div class="card"><p class="small-t">4 questions. I use the answers to keep your money safe: I'll never suggest risking more than you say.</p>
      <label>1. How much do you spend in a month? (₹)</label><input id="wE" inputmode="numeric" value="${st.monthly_expenses || ""}" placeholder="e.g. 25000">
      <label>2. Do you already have 6 months of expenses saved in a bank / FD (not to be invested)?</label>
      <div class="seg" style="margin:0"><button class="${st.emergency_ok ? "on" : ""}" data-act="wYes">Yes</button><button class="${st.emergency_ok ? "" : "on"}" data-act="wNo">Not yet</button></div>
      <label>3. How much can you invest every month? (₹)</label><input id="wM" inputmode="numeric" value="${st.monthly || ""}" placeholder="e.g. 5000">
      <label>4. Of your savings, how much could you LOSE without it hurting your life? (₹)</label>
      <input id="wL" inputmode="numeric" value="${st.loss_ok || ""}" placeholder="e.g. 5000">
      <p class="muted small-t">Be honest. Only this money is used for short trades. Put 0 if you can't lose anything: then I'll only suggest the safe monthly SIP.</p>
      <p></p><button class="primary big" data-act="wSave">Start my coach</button></div>`;
  let emerg = !!st.emergency_ok;
  ACT.wYes = (el) => { emerg = true; $$("[data-act=wYes],[data-act=wNo]").forEach((b) => b.classList.toggle("on", b === el)); };
  ACT.wNo = (el) => { emerg = false; $$("[data-act=wYes],[data-act=wNo]").forEach((b) => b.classList.toggle("on", b === el)); };
  ACT.wSave = async () => {
    await post("/settings", { monthly_expenses: fval("wE"), emergency_ok: emerg, monthly: fval("wM"), loss_ok: fval("wL"), setup_done: true });
    toast("Saved. Your coach is checking the market…");
    await post("/coach/run");
    renderCoach();
  };
}

// ---------------- FIND (amount + days -> best stocks, live) ----------------
const F = {
  amount: parseFloat(localStorage.getItem("sb_famt")) || 5000,
  days: parseInt(localStorage.getItem("sb_fdays")) || 30,
  risk: localStorage.getItem("sb_frisk") || "balanced",
  live: localStorage.getItem("sb_flive") === "1",
};

async function renderFind() {
  const rid = S.routeId;
  const dayChips = [7, 15, 30, 60, 90, 180].map((d) => `<button class="small ${F.days === d ? "primary" : ""}" data-act="fdays" data-d="${d}">${d} days</button>`).join("");
  view.innerHTML = `
    <h1>⚡ Find the best stocks</h1>
    <div class="card">
      <label>How much do you want to invest? (₹)</label><input id="fAmt" inputmode="numeric" value="${F.amount}">
      <label>For how long?</label><div class="row">${dayChips}</div>
      <label>Or type days</label><input id="fDays" inputmode="numeric" value="${F.days}">
      <label>Risk</label>
      <div class="seg" style="margin:0">${[["safe", "🛡 Safe"], ["balanced", "⚖ Balanced"], ["aggressive", "🚀 Aggressive"]].map(([k, l]) =>
        `<button class="${F.risk === k ? "on" : ""}" data-act="frisk" data-k="${k}">${l}</button>`).join("")}</div>
      <p></p><button class="primary big" data-act="find" id="findBtn">🔍 Find</button>
      <label style="display:flex;align-items:center;gap:8px;margin-top:12px"><input type="checkbox" id="fLive" style="width:auto" ${F.live ? "checked" : ""} data-change="flive">
        Live tracker: scan again every 5 minutes while the market is open</label>
    </div>
    <div id="findOut"></div>`;
  ACT.fdays = (el) => { F.days = parseInt(el.dataset.d); $("#fDays").value = F.days; $$("[data-act=fdays]").forEach((b) => b.classList.toggle("primary", b === el)); };
  ACT.frisk = (el) => { F.risk = el.dataset.k; $$("[data-act=frisk]").forEach((b) => b.classList.toggle("on", b === el)); };
  ACT.flive = (el) => { F.live = el.checked; localStorage.setItem("sb_flive", F.live ? "1" : "0"); setLive(); };
  ACT.find = startFind;
  ACT.explain = explainFind;
  setLive();
  const d = await api("/find");
  if (rid !== S.routeId) return;
  if (d.job.running) { S.findLog = []; showProgress(d.job); pollFind(); }
  else if (d.result) showFind(d.result, d.job);
}

function setLive() {
  clearInterval(S.liveTimer);
  if (F.live) S.liveTimer = setInterval(async () => {
    if (!S.status?.market_open || (location.hash.slice(1).split("/")[0]) !== "find") return;
    const d = await api("/find");
    if (!d.job.running) startFind(true);
  }, 300000);
}

async function startFind(silent = false) {
  F.amount = fval("fAmt") || F.amount;
  F.days = parseInt(val("fDays")) || F.days;
  localStorage.setItem("sb_famt", F.amount); localStorage.setItem("sb_fdays", F.days); localStorage.setItem("sb_frisk", F.risk);
  findBusy(true);
  try {
    const r = await post("/find", { amount: F.amount, days: F.days, risk: F.risk });
    S.findLog = [];
    showProgress(r.job);
    if (!silent) $("#findOut")?.scrollIntoView({ behavior: "smooth", block: "start" });
    pollFind();
  } catch (e) { findBusy(false); toast(e.message, true); }
}

function findBusy(on) {
  const b = $("#findBtn");
  if (!b) return;
  b.disabled = on;
  b.innerHTML = on ? '<span class="spinner"></span> Searching the market…' : "🔍 Find";
}

// a live "terminal": every step the laptop is doing, as it happens
function terminal(lines, running, title = "Live: what your laptop is doing") {
  return `<div class="term"><div class="term-h"><span>${running ? '<span class="spinner sm"></span>' : "■"} ${esc(title)}</span>
    <span class="muted">${lines.length} lines</span></div><div class="term-b">${lines.map((l) =>
      `<div><span class="t">${esc(l.t)}</span> ${l.m.startsWith("ERROR") ? `<span class="e">${esc(l.m)}</span>` : l.m.startsWith("  ") ? `<span class="d">${esc(l.m)}</span>` : esc(l.m)}</div>`).join("")}
    ${running ? '<div class="cursor">▋</div>' : ""}</div></div>`;
}
function scrollTerm() { $$(".term-b").forEach((b) => { b.scrollTop = b.scrollHeight; }); }

function showProgress(job) {
  const out = $("#findOut");
  if (!out) return;
  out.innerHTML = `<div class="card"><div class="row"><span class="spinner"></span><b>${esc(job.step || "Starting")}…</b></div>
    <p class="muted small-t" style="margin:6px 0 10px">The first search for a new number of days trains and tests the model (1-2 minutes). After that it takes a few seconds.</p>
    ${terminal(S.findLog || [], true)}</div>`;
  scrollTerm();
}

function pollFind() {
  clearInterval(S.findPoll);
  S.findLog = S.findLog || [];
  findBusy(true);
  S.findPoll = setInterval(async () => {
    try {
      const d = await api("/find?after=" + S.findLog.length);
      S.findLog.push(...d.job.log);
      if (d.job.running) { showProgress(d.job); return; }
      clearInterval(S.findPoll);
      findBusy(false);
      if (d.job.error) { toast("Find failed: " + d.job.error, true); $("#findOut").innerHTML = `<div class="card"><b>Find failed</b><p class="muted">${esc(d.job.error)}</p>${terminal(S.findLog, false)}</div>`; }
      else if (d.result) { showFind(d.result, d.job); toast("Found ✓"); }
    } catch {}
  }, 1200);
}

function showFind(r, job) {
  const out = $("#findOut");
  if (!out) return;
  const o = r.outcome, t = r.test;
  const k = "k" + ([1, 2, 3, 5].reduce((a, b) => Math.abs(b - (r.picks.length || 1)) < Math.abs(a - (r.picks.length || 1)) ? b : a));
  const bt = t[k];
  const picks = r.picks.map((p) => `<div class="card tap" data-go="#stock/${encodeURIComponent(p.sym)}">
      <div class="row nowrap"><div class="grow"><div class="sym">${esc(p.sym)}</div><div class="name">${esc(p.name)} · ${esc(p.sector)}</div></div>
        ${spark(p.spark)}<div class="price"><div>${num(p.price)}</div><div class="small-t muted">per share</div></div></div>
      <div class="plan"><div><span>Buy qty</span><b>${p.qty}</b></div><div><span>Cost</span><b>${inr(p.amount)}</b></div>
        <div><span>Stop-loss</span><b class="down">${num(p.stop, 1)}</b></div><div><span>Model target</span><b class="up">${num(p.target, 1)}</b></div></div>
      <ul class="why">${p.patterns.map((x) => `<li class="p">• ${esc(x)}</li>`).join("")}</ul>
      <div class="muted small-t" style="margin-top:4px">Model: ${pct(p.pred, 1)} better than the average large cap in ${r.days} days (tested avg for this rank ${pct(p.tested_avg, 1)}) · risk (volatility) ${pct(p.vol, 0, false)}/yr</div></div>`).join("");
  const rows = r.ranked.map((s, i) => `<tr class="tap" data-go="#stock/${encodeURIComponent(s.sym)}"><td>${i + 1}. <b>${esc(s.sym)}</b>
      ${s.move ? `<span class="${s.move > 0 ? "up" : "down"} small-t">${s.move > 0 ? "▲" : "▼"}${Math.abs(s.move)}</span>` : ""}<div class="name">${esc(s.sector)}</div></td>
      <td>${num(s.price, 1)}</td><td class="${cls(s.pred)}">${pct(s.pred, 1)}</td><td>${pct(s.r21, 0)}</td></tr>`).join("");
  out.innerHTML = `
    <div class="card result regime ${r.edge ? "positive" : "neutral"}">
      ${r.verdict.map((v, i) => `<p class="${i === 0 ? "" : "muted small-t"}" style="${i === 0 ? "font-weight:700" : ""}">${esc(v)}</p>`).join("")}
      <div class="muted small-t">Scanned ${esc(r.time)} IST · prices of ${esc(r.data_date)}${r.market_open ? " (live, ~15 min delay)" : ""}</div>
    </div>
    ${o ? `<h2>Your ${inr(r.amount)} after ${r.days} days</h2>
    <div class="card"><div class="grid3"><div class="kv"><span>Bad case</span><b class="down">${inr(o.bad)}</b></div>
      <div class="kv"><span>Typical</span><b>${inr(o.typical)}</b></div><div class="kv"><span>Good case</span><b class="up">${inr(o.good)}</b></div></div>
      <p class="small-t" style="margin-top:8px">Chance of making money (in testing): <b>${pct(o.win, 0, false)}</b>.
        Worst case seen in testing: <b class="down">${inr(o.worst)}</b>. Charges ≈ ${inr(o.charges)} are already taken off.
        ${o.cash_left ? `${inr(o.cash_left)} stays as cash (not enough for one more share).` : ""}</p>
      <div class="grid2" style="margin-top:6px"><div class="kv"><span>Instead: FD / liquid fund</span><b>${inr(r.fd)}</b><span style="text-transform:none">almost no risk</span></div>
        <div class="kv"><span>Instead: Nifty ETF (typical)</span><b>${inr(r.nifty_typical)}</b><span style="text-transform:none">whole market</span></div></div>
      <p class="muted small-t" style="margin-top:8px">Bad / typical / good = what happened to the model's picks 10% / 50% / 90% of the time when tested on ${esc(t.test_from)} to ${esc(t.test_to)}.
        The model's own hope for today's picks: ${inr(o.model_view)} (less reliable than the tested range).</p></div>` : ""}
    ${picks ? `<h2>What to buy on Groww</h2>${picks}` : ""}
    <div class="card"><button class="big" data-act="explain">🤖 Explain this in simple words (local AI)</button><div id="aiOut"></div></div>
    <h2>How accurate is this? (honest test)</h2>
    <div class="card small-t">
      <p>The model was trained only on the past, then tested on <b>${esc(t.test_from)} to ${esc(t.test_to)}</b>, data it had never seen, for ${r.days}-day periods:</p>
      <div class="grid2"><div class="kv"><span>Picks made money</span><b>${pct(bt.win, 0, false)}</b></div><div class="kv"><span>Picks beat Nifty</span><b>${pct(bt.beat_nifty, 0, false)}</b></div>
        <div class="kv"><span>Avg pick return</span><b class="${cls(bt.mean)}">${pct(bt.mean, 1)}</b></div><div class="kv"><span>Avg Nifty return</span><b class="${cls(bt.nifty_mean)}">${pct(bt.nifty_mean, 1)}</b></div>
        <div class="kv"><span>Up/down calls right</span><b>${pct(t.direction_acc, 0, false)}</b></div><div class="kv"><span>Worst period</span><b class="down">${pct(bt.worst, 0)}</b></div></div>
      <p class="muted" style="margin-top:8px">50% = coin flip. Anything that claims 90% accuracy on stocks is lying. A real edge is a few % above 50%, repeated many times with small money and stop-losses.
        The test uses today's large companies (a small advantage), on ${bt.n} overlapping periods. Past results do not guarantee future ones.</p></div>
    ${S.findLog?.length ? `<details class="card"><summary>Show what the laptop did (${S.findLog.length} steps)</summary>${terminal(S.findLog, false, "Log of this search")}</details>` : ""}
    <h2>Live ranking (all ${r.ranked.length} best)</h2>
    <div class="card"><table><tr><th>Stock</th><th>Price</th><th>Model ${r.days}d</th><th>1 mo</th></tr>${rows}</table>
      <p class="muted small-t" style="margin-top:6px">▲▼ = moved up/down since the previous scan. Turn on Live tracker above to re-scan every 5 minutes in market hours.</p></div>
    ${disclaimer}`;
}

async function explainFind() {
  const box = $("#aiOut");
  box.innerHTML = spinner("Preparing…");
  let r;
  try { r = await post("/explain"); } catch (e) { box.innerHTML = `<p class="muted small-t">${esc(e.message)}</p>`; return; }
  const draw = (ai) => {
    const aiPart = ai.state === "done" ? `<h3>🤖 StockBot AI says</h3><div class="small-t" style="white-space:pre-wrap">${esc(ai.text)}</div>
        <p class="muted small-t">Written by ${esc(ai.model)} on your laptop, from the numbers above only.</p>`
      : ai.state === "error" ? `<p class="muted small-t">🤖 ${esc(ai.error)} Tap the button again later.</p>`
      : `<p class="muted small-t"><span class="spinner"></span> 🤖 The local AI is writing its own explanation (it waits its turn if JobBot is using it; can take a few minutes). You can leave this screen.</p>`;
    box.innerHTML = `<h3>In simple words</h3><div class="small-t" style="white-space:pre-wrap">${esc(r.quick)}</div>${aiPart}`;
  };
  draw(r);
  if (r.state !== "running") return;
  clearInterval(S.aiPoll);
  S.aiPoll = setInterval(async () => {
    if (!$("#aiOut")) { clearInterval(S.aiPoll); return; }
    try { const ai = await api("/explain"); if (ai.state !== "running") { clearInterval(S.aiPoll); draw(ai); } } catch {}
  }, 4000);
}

// ---------------- PICKS ----------------
function shortCard(p) {
  const pl = p.plan;
  return `<div class="card tap" data-go="#stock/${encodeURIComponent(p.sym)}">
    <div class="row nowrap"><div class="score ${sc(p.short.score)}">${p.short.score}</div>
      <div class="grow"><div class="sym">${esc(p.sym)} <span class="chip">${esc(p.short.setup)}</span></div>
        <div class="name">${esc(p.name)} · ${esc(p.sector)}</div></div>
      <div class="price"><div>${num(p.price)}</div><div class="small-t ${cls(p.chg1d)}">${pct(p.chg1d, 2)}</div></div></div>
    <div class="plan"><div><span>Buy</span><b>${num(pl.entry, 0)}</b></div><div><span>Stop-loss</span><b class="down">${num(pl.stop, 0)}</b></div>
      <div><span>Target 1</span><b class="up">${num(pl.target1, 0)}</b></div><div><span>Target 2</span><b class="up">${num(pl.target2, 0)}</b></div></div>
    <div class="row between" style="margin-top:8px"><span class="small-t"><b>${esc(p.short.signal)}</b> · hold ${esc(pl.hold)}</span>${riskChip(p.risk.level)}</div>
    <div class="muted small-t">Risk ${pct(pl.risk_pct, 1, false)} to make ${pct(pl.reward_pct, 1, false)}</div>
  </div>`;
}
function longCard(p) {
  return `<div class="card tap" data-go="#stock/${encodeURIComponent(p.sym)}">
    <div class="row nowrap"><div class="score ${sc(p.long.score)}">${p.long.score}</div>
      <div class="grow"><div class="sym">${esc(p.sym)}</div><div class="name">${esc(p.name)} · ${esc(p.sector)}</div></div>
      <div class="price"><div>${num(p.price)}</div><div class="small-t ${cls(p.chg1y)}">${pct(p.chg1y, 0)} 1y</div></div></div>
    <div class="grid3 wide4" style="margin-top:10px"><div class="kv"><span>P/E</span><b>${num(p.pe, 1)}</b></div>
      <div class="kv"><span>ROE</span><b>${pct(p.roe, 0, false)}</b></div>
      <div class="kv"><span>5y / yr</span><b class="${cls(p.cagr5y)}">${pct(p.cagr5y, 0)}</b></div>
      <div class="kv"><span>Worst fall</span><b class="down">${pct(p.max_dd, 0)}</b></div></div>
    <div class="row between" style="margin-top:8px"><span class="small-t"><b>${esc(p.long.view)}</b> · hold 3-5+ years</span>${riskChip(p.risk.level)}</div>
    <div class="muted small-t">Max ${p.risk.max_alloc_pct}% of your portfolio in this one stock.</div>
  </div>`;
}

async function renderPicks() {
  const rid = S.routeId;
  view.innerHTML = spinner();
  await loadReport();
  if (rid !== S.routeId) return;
  const r = S.rep;
  if (!r) return needReport();
  const seg = S.picksSeg;
  const tabs = [["short", "Short-term"], ["long", "Long-term"], ["etf", "ETFs"], ["all", "All stocks"], ["avoid", "Avoid"]];
  let body = "";
  if (seg === "short") {
    body = `<div class="warnbox">Swing trades for <b>2-6 weeks</b>. Buy near the Buy price, place the stop-loss on Groww right away
      (GTT / stop-loss order), book half at Target 1. Market now: <b>${esc(r.regime.label)}</b>${r.regime.points < 1 ? " → trade half your normal size" : ""}.</div>`
      + (r.short_picks.length ? r.short_picks.map(shortCard).join("") : `<div class="card muted">No stock passes today's bar. Not trading is a valid choice.</div>`);
  } else if (seg === "long") {
    body = `<div class="warnbox">Quality businesses at fair prices, ranked against ~110 large caps (quality 30%, growth 20%, valuation 20%,
      stability 20%, trend 10%). Buy in 3-4 parts over a few months; hold <b>3-5+ years</b>; review every quarter.</div>`
      + r.long_picks.map(longCard).join("");
  } else if (seg === "etf") {
    body = `<div class="warnbox">ETFs trade like stocks on Groww and are the easiest way to own the whole market cheaply.
      A Nifty 50 ETF/index fund should be the core (50%+) of most long-term portfolios.</div>`
      + r.etfs.map((e) => `<div class="card tap" data-go="#stock/${encodeURIComponent(e.sym)}"><div class="row nowrap">
        <div class="grow"><div class="sym">${esc(e.sym)}</div><div class="name">${esc(e.name)} · ${esc(e.kind)}</div></div>
        ${spark(e.spark)}<div class="price"><div>${num(e.price)}</div><div class="small-t ${cls(e.chg1d)}">${pct(e.chg1d, 2)}</div></div></div>
        <div class="grid3 wide4" style="margin-top:8px"><div class="kv"><span>1 year</span><b class="${cls(e.chg1y)}">${pct(e.chg1y, 0)}</b></div>
        <div class="kv"><span>3y / yr</span><b class="${cls(e.cagr3y)}">${pct(e.cagr3y, 0)}</b></div>
        <div class="kv"><span>5y / yr</span><b class="${cls(e.cagr5y)}">${pct(e.cagr5y, 0)}</b></div>
        <div class="kv"><span>Volatility</span><b>${pct(e.vol, 0, false)}</b></div></div></div>`).join("");
  } else if (seg === "all") {
    const key = { short: (s) => s.short.score, long: (s) => s.long.score, chg1d: (s) => s.chg1d, chg1y: (s) => s.chg1y, risk: (s) => -(s.vol || 1) }[S.allSort];
    const rows = [...r.stocks].sort((a, b) => (key(b) ?? -9) - (key(a) ?? -9));
    body = `<div class="row" style="margin-bottom:8px"><span class="muted small-t">Sort by</span>
      <select data-change="sort" style="width:auto">${[["short", "Short-term score"], ["long", "Long-term score"], ["chg1d", "Today"], ["chg1y", "1 year"], ["risk", "Lowest risk"]]
        .map(([k, l]) => `<option value="${k}" ${S.allSort === k ? "selected" : ""}>${l}</option>`).join("")}</select></div>
      <div class="card"><table><tr><th>Stock</th><th>Price</th><th>Today</th><th>Short</th><th>Long</th></tr>
      ${rows.map((s) => `<tr class="tap" data-go="#stock/${encodeURIComponent(s.sym)}"><td><b>${esc(s.sym)}</b><div class="name">${esc(s.sector)}</div></td>
        <td>${num(s.price, 1)}</td><td class="${cls(s.chg1d)}">${pct(s.chg1d)}</td>
        <td><span class="chip ${s.short.score >= 62 ? "g" : s.short.score < 45 ? "r" : "y"}">${s.short.score}</span></td>
        <td><span class="chip ${s.long.score >= 62 ? "g" : s.long.score < 45 ? "r" : "y"}">${s.long.score}</span></td></tr>`).join("")}</table></div>`;
  } else {
    body = `<div class="warnbox">Weakest on both price trend and business scores today. Not a "sell" call: if you own one, check it in the Stock tab and keep a stop-loss.</div>`
      + r.avoid.map((s) => `<div class="card tap" data-go="#stock/${encodeURIComponent(s.sym)}"><div class="row nowrap">
        <div class="grow"><div class="sym">${esc(s.sym)}</div><div class="name">${esc(s.name)} · ${esc(s.sector)}</div></div>
        <span class="chip r">S ${s.short_score}</span><span class="chip r">L ${s.long_score}</span></div>
        <ul class="why">${s.why.map((w) => `<li class="${w.startsWith("-") ? "m" : "p"}">${esc(w)}</li>`).join("")}</ul></div>`).join("");
  }
  view.innerHTML = `<div class="seg">${tabs.map(([k, l]) => `<button class="${seg === k ? "on" : ""}" data-act="seg" data-k="${k}">${l}</button>`).join("")}</div>
    ${body}<p class="muted small-t">Updated ${esc(r.created)} IST.</p>${disclaimer}`;
  ACT.seg = (el) => { S.picksSeg = el.dataset.k; localStorage.setItem("sb_picks", S.picksSeg); renderPicks(); };
  ACT.sort = (el) => { S.allSort = el.value; renderPicks(); };
}

// ---------------- STOCK ----------------
async function renderStock(sym) {
  const rid = S.routeId;
  const recent = JSON.parse(localStorage.getItem("sb_recent") || "[]");
  view.innerHTML = `<div class="row nowrap"><input id="q" placeholder="Search: name or NSE symbol (e.g. TCS)" autocomplete="off" value="">
      <button data-act="go">Go</button></div>
    <div id="res" class="search-res"></div><div id="detail"></div>`;
  const q = $("#q");
  let t;
  q.addEventListener("input", () => {
    clearTimeout(t);
    t = setTimeout(async () => {
      const s = q.value.trim();
      if (!s) { $("#res").innerHTML = ""; return; }
      $("#res").innerHTML = `<div class="card mid"><span class="spinner"></span> <span class="muted">Searching "${esc(s)}"…</span></div>`;
      const d = await api("/search?q=" + encodeURIComponent(s));
      if (q.value.trim() !== s) return;
      $("#res").innerHTML = d.results.length ? `<div class="card">${d.results.map((x) => `<div class="list-row tap" data-go="#stock/${encodeURIComponent(x.sym)}">
        <div class="grow"><div class="sym">${esc(x.sym)}</div><div class="name">${esc(x.name)}</div></div><span class="chip">${esc(x.sector)}</span></div>`).join("")}</div>`
        : `<p class="muted">Not in the list: press Go to analyse "${esc(s.toUpperCase())}" as an NSE symbol.</p>`;
    }, 250);
  });
  q.addEventListener("keydown", (e) => { if (e.key === "Enter") ACT.go(); });
  ACT.go = () => { const s = q.value.trim().toUpperCase(); if (s) location.hash = "#stock/" + encodeURIComponent(s); };
  if (!sym) {
    $("#detail").innerHTML = (recent.length ? `<h2>Recently viewed</h2><div class="row">${recent.map((s) => `<button class="small" data-go="#stock/${encodeURIComponent(s)}">${esc(s)}</button>`).join("")}</div>` : "")
      + `<div class="card" style="margin-top:12px"><p class="muted">Search any NSE stock or ETF to get a full report: verdict, buy/stop-loss/targets,
      long-term quality score, risk, what it may be worth in 3 months to 5 years, and how much of it to buy for your money.</p></div>`;
    return;
  }
  $("#detail").innerHTML = spinner("Analysing " + sym + "… (5-10 s)");
  const d = await api("/stock/" + encodeURIComponent(sym));
  if (rid !== S.routeId) return;
  localStorage.setItem("sb_recent", JSON.stringify([d.sym, ...recent.filter((s) => s !== d.sym)].slice(0, 8)));
  const i = d.ind, f = d.fund || {}, pl = d.plan, st = d.short, lt = d.long;
  const why = (arr) => `<ul class="why">${arr.map((w) => `<li class="${w.trim().startsWith("-") ? "m" : "p"}">${esc(w)}</li>`).join("")}</ul>`;
  const chart = () => {
    const c = d.chart;
    if (S.chartRange === "5y") return lineChart([{ data: c.w, color: "var(--accent2)" }], { labels: [c.wd[0], c.wd[c.wd.length - 1]] });
    return lineChart([{ data: c.c, color: "var(--accent2)", width: 1.8 }, { data: c.s50, color: "var(--warn)", width: 1, dash: "3 2" },
      { data: c.s200, color: "#9333ea", width: 1, dash: "3 2" }], { labels: [c.d[0], c.d[c.d.length - 1]] });
  };
  const sz = d.sizing;
  $("#detail").innerHTML = `
    <div class="card"><div class="row nowrap"><div class="grow"><h1 style="margin:0">${esc(d.sym)}</h1>
      <div class="name">${esc(d.name)} · ${esc(d.sector)}${d.industry ? " · " + esc(d.industry) : ""}</div></div>
      <div class="price"><div style="font-size:1.25rem">${num(i.price)}</div><div class="${cls(i.chg1d)}">${pct(i.chg1d, 2)}</div></div></div>
      <div class="seg" style="margin:10px 0 4px"><button class="${S.chartRange === "1y" ? "on" : ""}" data-act="range" data-k="1y">1 year</button>
        <button class="${S.chartRange === "5y" ? "on" : ""}" data-act="range" data-k="5y">5 years</button></div>
      <div id="chart">${chart()}</div>
      <div class="tag-legend"><span><i style="background:var(--accent2)"></i>price</span><span><i style="background:var(--warn)"></i>50-day avg</span><span><i style="background:#9333ea"></i>200-day avg</span></div>
      <div class="grid3 wide4" style="margin-top:10px">
        <div class="kv"><span>1 week</span><b class="${cls(i.chg1w)}">${pct(i.chg1w)}</b></div><div class="kv"><span>1 month</span><b class="${cls(i.chg1m)}">${pct(i.chg1m)}</b></div>
        <div class="kv"><span>1 year</span><b class="${cls(i.chg1y)}">${pct(i.chg1y, 0)}</b></div><div class="kv"><span>5y / yr</span><b class="${cls(i.cagr5y)}">${pct(i.cagr5y, 0)}</b></div>
        <div class="kv"><span>52w high</span><b>${num(i.hi52, 0)}</b></div><div class="kv"><span>52w low</span><b>${num(i.lo52, 0)}</b></div>
        <div class="kv"><span>From high</span><b class="${cls(i.from_hi)}">${pct(i.from_hi)}</b></div><div class="kv"><span>RSI</span><b>${num(i.rsi, 0)}</b></div></div>
    </div>
    <div class="card regime ${lt.score >= 60 || st.score >= 62 ? "positive" : lt.score < 45 && st.score < 45 ? "risk-off" : "neutral"}">
      <div class="muted small-t">StockBot's view</div><div class="verdict">${esc(d.verdict)}</div>
      <div class="row" style="margin-top:6px">${riskChip(d.risk.level)}<span class="chip">Short ${st.score}</span><span class="chip">Long ${lt.score}</span>
      ${d.watching ? `<span class="chip g">★ watching</span>` : ""}</div>
      <div class="row" style="margin-top:10px">
        <a class="btn small primary" href="${esc(d.groww)}" target="_blank" rel="noopener noreferrer">Open in Groww ↗</a>
        <button class="small" data-act="watch">${d.watching ? "★ Unwatch" : "☆ Watch"}</button>
        <button class="small" data-act="own">+ I own this</button></div>
      <div id="ownForm"></div>
    </div>
    <h2>Short-term trade (days to weeks)</h2>
    <div class="card"><div class="row nowrap"><div class="score ${sc(st.score)}">${st.score}</div>
      <div class="grow"><b>${esc(st.signal)}</b><div class="muted small-t">Setup: ${esc(st.setup)}</div></div></div>
      <div class="plan"><div><span>Buy</span><b>${num(pl.entry, 1)}</b></div><div><span>Stop-loss</span><b class="down">${num(pl.stop, 1)}</b></div>
        <div><span>Target 1</span><b class="up">${num(pl.target1, 1)}</b></div><div><span>Target 2</span><b class="up">${num(pl.target2, 1)}</b></div></div>
      <p class="small-t" style="margin-top:8px">Hold <b>${esc(pl.hold)}</b>. Risk ${pct(pl.risk_pct, 1, false)} to make ${pct(pl.reward_pct, 1, false)}. ${esc(pl.rule)}</p>
      ${sz ? `<div class="warnbox" style="margin:8px 0 0">For your trading money: buy <b>${sz.qty} shares</b> (${inr(sz.invest)}).
        If the stop-loss hits you lose about <b>${inr(sz.max_loss)}</b>. ${esc(sz.note)}</div>` : ""}
      <details><summary class="muted small-t">Why this score</summary>${why(st.why)}</details></div>
    <h2>Long-term investment (3+ years)</h2>
    <div class="card"><div class="row nowrap"><div class="score ${sc(lt.score)}">${lt.score}</div>
      <div class="grow"><b>${esc(lt.view)}</b><div class="muted small-t">Max ${d.risk.max_alloc_pct}% of your portfolio → up to ${inr(d.max_long_amount)} of your capital</div></div></div>
      ${Object.entries(lt.parts).map(([k, v]) => `<div class="row nowrap small-t" style="margin-top:6px"><span style="width:70px" class="muted">${k}</span>
        <div class="grow bar"><i style="width:${v}%;background:${v >= 60 ? "var(--up)" : v >= 40 ? "var(--warn)" : "var(--down)"}"></i></div><span style="width:28px;text-align:right">${v}</span></div>`).join("")}
      ${why(lt.why)}
      <div class="grid3 wide4" style="margin-top:10px">
        <div class="kv"><span>P/E</span><b>${num(f.trailingPE, 1)}</b></div><div class="kv"><span>P/B</span><b>${num(f.priceToBook, 1)}</b></div>
        <div class="kv"><span>ROE</span><b>${pct(f.returnOnEquity, 0, false)}</b></div><div class="kv"><span>Debt/Eq</span><b>${isNum(f.debtToEquity) ? num(f.debtToEquity / 100, 2) : "–"}</b></div>
        <div class="kv"><span>Margin</span><b>${pct(f.profitMargins, 0, false)}</b></div><div class="kv"><span>Profit gr.</span><b class="${cls(f.earningsGrowth)}">${pct(f.earningsGrowth, 0)}</b></div>
        <div class="kv"><span>Dividend</span><b>${isNum(f.dividendYield) ? num(f.dividendYield, 1) + "%" : "–"}</b></div><div class="kv"><span>Mkt cap</span><b>${isNum(f.marketCap) ? "₹" + Math.round(f.marketCap / 1e7).toLocaleString("en-IN") + " Cr" : "–"}</b></div></div>
      ${d.analyst.target ? `<p class="small-t" style="margin-top:8px">Analysts (${d.analyst.count || "?"}): average target <b>${num(d.analyst.target, 0)}</b>
        (<span class="${cls(d.analyst.upside)}">${pct(d.analyst.upside, 0)}</span>), view: ${esc(d.analyst.view || "–")}.</p>` : ""}
    </div>
    <h2>Risk</h2>
    <div class="card"><div class="grid3">
      <div class="kv"><span>Volatility/yr</span><b>${pct(i.vol, 0, false)}</b></div><div class="kv"><span>Beta</span><b>${num(i.beta, 2)}</b></div>
      <div class="kv"><span>Worst fall 3y</span><b class="down">${pct(i.max_dd, 0)}</b></div><div class="kv"><span>Bad day (5%)</span><b class="down">-${pct(i.var95, 1, false)}</b></div>
      <div class="kv"><span>Sharpe 1y</span><b>${num(i.sharpe, 2)}</b></div><div class="kv"><span>Daily move</span><b>${pct(i.atr_pct, 1, false)}</b></div></div>
      <p class="muted small-t" style="margin-top:8px">Beta ${num(i.beta, 1)}: when Nifty moves 1%, this stock moves about ${num(i.beta, 1)}% on average.
      On 1 day in 20 it falls ${pct(i.var95, 1, false)} or more. Its worst fall in 3 years was ${pct(i.max_dd, 0)}: be ready for that again.</p></div>
    <h2>What it may be worth</h2>
    <div class="card"><table><tr><th>In</th><th>Bad case</th><th>Typical</th><th>Good case</th></tr>
      ${d.projection.ranges.map((x) => `<tr><td>${x.years < 1 ? "3 months" : x.years + (x.years === 1 ? " year" : " years")}</td>
        <td class="down">${num(x.low, 0)}</td><td>${num(x.mid, 0)}</td><td class="up">${num(x.high, 0)}</td></tr>`).join("")}</table>
      <p class="muted small-t" style="margin-top:8px">Statistical range from its own volatility and an assumed ${pct(d.projection.expected_return, 1, false)}/year drift
      (8 in 10 outcomes fall between bad and good). Not a forecast.</p>
      ${d.past.length ? `<h3>₹10,000 invested earlier is now</h3><div class="grid3">${d.past.map((p) => `<div class="kv"><span>${esc(p.period)} ago</span><b class="${p.value >= 10000 ? "up" : "down"}">${inr(p.value)}</b></div>`).join("")}</div>` : ""}
    </div>
    ${f.longBusinessSummary ? `<details class="card"><summary>About the company</summary><p class="muted small-t">${esc(f.longBusinessSummary)}…</p></details>` : ""}
    <p class="muted small-t">Updated ${esc(d.updated)} IST.</p>${disclaimer}`;
  ACT.range = (el) => { S.chartRange = el.dataset.k; $("#chart").innerHTML = chart(); $$("[data-act=range]").forEach((b) => b.classList.toggle("on", b.dataset.k === S.chartRange)); };
  ACT.watch = async () => { await post("/watchlist", { sym: d.sym, on: !d.watching }); toast(d.watching ? "Removed from watchlist" : "Added to watchlist"); renderStock(d.sym); };
  ACT.own = () => {
    $("#ownForm").innerHTML = `<div class="grid2"><div><label>Quantity</label><input id="oq" inputmode="decimal"></div>
      <div><label>Average buy price</label><input id="oa" inputmode="decimal" value="${i.price}"></div></div>
      <p></p><button class="primary" data-act="ownSave">Add to portfolio</button>`;
  };
  ACT.ownSave = async () => { await post("/holdings", { sym: d.sym, qty: fval("oq"), avg: fval("oa") }); toast("Added to your portfolio"); $("#ownForm").innerHTML = ""; };
}

// ---------------- PLAN ----------------
async function renderPlan() {
  const rid = S.routeId;
  view.innerHTML = spinner();
  await loadReport();
  if (rid !== S.routeId) return;
  const p = S.plan, s = p.settings, pr = p.projection;
  const blocks = p.blocks.map((b) => `<div class="card"><div class="row between nowrap"><div class="grow"><b>${esc(b.name)}</b>
      <div class="muted small-t">${esc(b.how)}</div></div><div class="price"><div>${inr(b.amount)}</div><div class="muted small-t">${b.pct}% · ${inr(b.monthly)}/mo</div></div></div>
      ${b.items.length ? `<table style="margin-top:8px"><tr><th>Buy</th><th>Price</th><th>Qty</th><th>Hold</th></tr>${b.items.map((x) => `<tr class="tap" data-go="#stock/${encodeURIComponent(x.sym)}">
        <td><b>${esc(x.sym)}</b>${x.stop ? `<div class="name">SL ${num(x.stop, 0)} · T ${num(x.target, 0)}</div>` : ""}</td><td>${num(x.price, 1)}</td><td>${x.qty}</td><td class="small-t">${esc(x.hold)}</td></tr>`).join("")}</table>` : ""}
      ${b.note ? `<p class="muted small-t" style="margin-top:6px">${esc(b.note)}</p>` : ""}</div>`).join("");
  const prof = (id, cur) => `<select id="${id}">${["conservative", "moderate", "aggressive"].map((x) => `<option ${cur === x ? "selected" : ""}>${x}</option>`).join("")}</select>`;
  view.innerHTML = `
    <h1>Your investment plan</h1>
    <div class="card"><div class="grid2">
      <div><label>Invest now (₹)</label><input id="sCap" inputmode="numeric" value="${s.capital}"></div>
      <div><label>Monthly SIP (₹)</label><input id="sMon" inputmode="numeric" value="${s.monthly}"></div>
      <div><label>For how many years</label><input id="sYrs" inputmode="decimal" value="${s.years}"></div>
      <div><label>Risk you can take</label>${prof("sProf", s.risk_profile)}</div></div>
      <p></p><button class="primary big" data-act="saveSettings">Update my plan</button></div>
    <div class="card regime positive"><div class="muted small-t">In ${s.years} years your ${inr(s.capital)} + ${inr(s.monthly)}/month (total ${lakh(pr.end.invested)} put in) could become</div>
      <div class="lbl up" style="font-size:1.5rem;font-weight:800">${lakh(pr.end.p50)}</div>
      <div class="grid3" style="margin-top:6px"><div class="kv"><span>Bad case</span><b class="down">${lakh(pr.end.p10)}</b></div>
        <div class="kv"><span>Typical</span><b>${lakh(pr.end.p50)}</b></div><div class="kv"><span>Good case</span><b class="up">${lakh(pr.end.p90)}</b></div></div>
      <p class="small-t" style="margin-top:8px">After tax ≈ <b>${lakh(pr.after_tax_p50)}</b> · in today's money ≈ <b>${lakh(pr.real_p50)}</b> (6% inflation) ·
        chance of ending below what you put in: <b>${pct(pr.p_loss, 0, false)}</b>. Expected ${pct(pr.expected_return, 1, false)}/yr.</p>
      <p class="muted small-t">${esc(pr.bad_year_text)}</p></div>
    <h2>Where to put it (today)</h2>
    ${p.notes.map((n) => `<div class="warnbox">${esc(n)}</div>`).join("")}
    ${blocks}
    <h2>What will my money become?</h2>
    <div class="card"><div class="grid2">
      <div><label>One-time amount (₹)</label><input id="cL" inputmode="numeric" value="${s.capital}"></div>
      <div><label>Monthly SIP (₹)</label><input id="cM" inputmode="numeric" value="${s.monthly}"></div>
      <div><label>Years</label><input id="cY" inputmode="decimal" value="10"></div>
      <div><label>Raise SIP every year by %</label><input id="cS" inputmode="decimal" value="10"></div></div>
      <label>Risk profile</label>${prof("cP", s.risk_profile)}
      <p></p><button class="primary big" data-act="calc">Calculate</button><div id="calcOut"></div></div>
    <h2>Reach a goal</h2>
    <div class="card"><div class="grid2"><div><label>Target amount (₹)</label><input id="gT" inputmode="numeric" value="5000000"></div>
      <div><label>In years</label><input id="gY" inputmode="decimal" value="10"></div></div>
      <label>Already have (₹)</label><input id="gL" inputmode="numeric" value="0">
      <p></p><button class="big" data-act="goal">How much SIP do I need?</button><div id="goalOut"></div></div>
    <h2>Trade size calculator</h2>
    <div class="card"><div class="grid2"><div><label>Trading capital (₹)</label><input id="zC" inputmode="numeric" value="${Math.round(s.capital * s.trading_share / 100) || 10000}"></div>
      <div><label>Risk per trade %</label><input id="zR" inputmode="decimal" value="${s.risk_per_trade}"></div>
      <div><label>Buy price</label><input id="zE" inputmode="decimal"></div><div><label>Stop-loss price</label><input id="zS" inputmode="decimal"></div></div>
      <p></p><button class="big" data-act="size">How many shares?</button><div id="sizeOut"></div></div>
    <h2>Groww charges & break-even</h2>
    <div class="card"><div class="grid3"><div><label>Buy</label><input id="kB" inputmode="decimal"></div><div><label>Sell</label><input id="kS" inputmode="decimal"></div>
      <div><label>Qty</label><input id="kQ" inputmode="numeric"></div></div>
      <label><input type="checkbox" id="kI" style="width:auto"> Intraday (same-day)</label>
      <button class="big" data-act="charges">Calculate charges</button><div id="chOut"></div></div>
    ${disclaimer}`;
  ACT.saveSettings = async () => {
    await post("/settings", { capital: fval("sCap"), monthly: fval("sMon"), years: fval("sYrs") || 5, risk_profile: val("sProf") });
    S.repAt = 0; toast("Plan updated"); renderPlan();
  };
  ACT.calc = async () => {
    const r = await post("/plan", { lumpsum: fval("cL"), monthly: fval("cM"), years: fval("cY") || 10, stepup: fval("cS") / 100, profile: val("cP") });
    const rows = r.rows;
    $("#calcOut").innerHTML = `<div style="margin-top:12px">${lineChart([{ data: rows.map((x) => x.p50), color: "var(--up)", width: 2 },
        { data: rows.map((x) => x.invested), color: "var(--muted)", width: 1.2, dash: "4 3" }],
        { area: [{ data: rows.map((x) => x.p10) }, { data: rows.map((x) => x.p90) }], fmt: (v) => lakh(v).replace("₹", ""), labels: ["now", rows[rows.length - 1].year + " yrs"] })}
      <div class="tag-legend"><span><i style="background:var(--up)"></i>typical</span><span><i style="background:rgba(56,189,248,.5)"></i>bad-good range</span><span><i style="background:var(--muted)"></i>money put in</span></div>
      <div class="grid3" style="margin-top:8px"><div class="kv"><span>Bad case</span><b class="down">${lakh(r.end.p10)}</b></div><div class="kv"><span>Typical</span><b>${lakh(r.end.p50)}</b></div>
        <div class="kv"><span>Good case</span><b class="up">${lakh(r.end.p90)}</b></div></div>
      <p class="small-t" style="margin-top:8px">You put in <b>${lakh(r.end.invested)}</b>. After tax ≈ ${lakh(r.after_tax_p50)} (tax ≈ ${inr(r.tax_est)}).
        Today's money ≈ ${lakh(r.real_p50)}. Chance of loss ${pct(r.p_loss, 0, false)}. Mix: ${pct(r.equity_share, 0, false)} equity, expected ${pct(r.expected_return, 1, false)}/yr, volatility ${pct(r.volatility, 0, false)}.</p>
      <table><tr><th>Year</th><th>Put in</th><th>Bad</th><th>Typical</th><th>Good</th></tr>
        ${rows.filter((x, k) => k > 0 && (rows.length <= 11 || k % Math.ceil(rows.length / 10) === 0 || k === rows.length - 1)).map((x) => `<tr><td>${x.year}</td><td>${lakh(x.invested)}</td>
        <td class="down">${lakh(x.p10)}</td><td>${lakh(x.p50)}</td><td class="up">${lakh(x.p90)}</td></tr>`).join("")}</table>
      <h3>Split</h3>${r.alloc.map((a) => `<div class="list-row small-t"><span class="grow">${esc(a.name)}</span><span class="muted">${a.pct}%</span>
        <span style="width:80px;text-align:right">${inr(a.lumpsum)}</span><span style="width:80px;text-align:right">${inr(a.monthly)}/mo</span></div>`).join("")}
      ${r.notes.map((n) => `<p class="muted small-t">• ${esc(n)}</p>`).join("")}</div>`;
  };
  ACT.goal = async () => {
    const r = await post("/goal", { target: fval("gT"), years: fval("gY") || 10, lumpsum: fval("gL"), profile: s.risk_profile });
    $("#goalOut").innerHTML = `<div class="grid2" style="margin-top:10px"><div class="kv"><span>Monthly SIP (typical)</span><b>${inr(r.monthly_typical)}</b></div>
      <div class="kv"><span>Safer (3 in 4 chance)</span><b class="up">${inr(r.monthly_safer)}</b></div></div>
      <p class="muted small-t" style="margin-top:8px">At ~${pct(r.expected_return, 1, false)}/yr (${esc(s.risk_profile)} mix). ${inr(r.target)} in ${r.years} years is worth about
      ${lakh(r.real_target_today)} in today's money.</p>`;
  };
  ACT.size = async () => {
    try {
      const r = await post("/size", { capital: fval("zC"), risk_pct: fval("zR") || 1, entry: fval("zE"), stop: fval("zS") });
      $("#sizeOut").innerHTML = `<div class="grid2" style="margin-top:10px"><div class="kv"><span>Buy shares</span><b>${r.qty}</b></div>
        <div class="kv"><span>Money needed</span><b>${inr(r.invest)}</b></div><div class="kv"><span>Max loss</span><b class="down">${inr(r.max_loss)}</b></div>
        <div class="kv"><span>Targets 2R / 3R</span><b class="up">${num(r.target_2r, 1)} / ${num(r.target_3r, 1)}</b></div></div>
        <p class="muted small-t" style="margin-top:6px">${esc(r.note)} ${r.pct_of_capital}% of your trading capital.</p>`;
    } catch (e) { toast(e.message, true); }
  };
  ACT.charges = async () => {
    try {
      const r = await post("/charges", { buy: fval("kB"), sell: fval("kS"), qty: Math.round(fval("kQ")), intraday: $("#kI").checked });
      $("#chOut").innerHTML = `<table style="margin-top:10px"><tr><td>Brokerage</td><td>${inr(r.brokerage, 2)}</td></tr><tr><td>STT</td><td>${inr(r.stt, 2)}</td></tr>
        <tr><td>Stamp duty</td><td>${inr(r.stamp, 2)}</td></tr><tr><td>Exchange + SEBI</td><td>${inr(r.exchange, 2)}</td></tr><tr><td>GST</td><td>${inr(r.gst, 2)}</td></tr>
        <tr><td>DP charge (sell)</td><td>${inr(r.dp, 2)}</td></tr><tr><th>Total charges</th><th>${inr(r.total, 2)}</th></tr>
        <tr><td>Profit before charges</td><td class="${cls(r.gross)}">${inr(r.gross, 2)}</td></tr><tr><th>Net profit</th><th class="${cls(r.net)}">${inr(r.net, 2)}</th></tr>
        <tr><td>Break-even sell price</td><td>${num(r.breakeven, 2)}</td></tr></table>
        <p class="muted small-t">Approximate, before income tax. Check groww.in/pricing for the latest rates.</p>`;
    } catch (e) { toast(e.message, true); }
  };
}

// ---------------- PORTFOLIO / ME ----------------
async function renderMe() {
  const rid = S.routeId;
  const seg = S.meSeg;
  const tabs = [["portfolio", "Holdings"], ["watch", "Watchlist"], ["track", "Track record"], ["guide", "Guide"], ["settings", "Settings"]];
  view.innerHTML = `<div class="seg">${tabs.map(([k, l]) => `<button class="${seg === k ? "on" : ""}" data-act="mseg" data-k="${k}">${l}</button>`).join("")}</div><div id="me">${spinner()}</div>`;
  ACT.mseg = (el) => { S.meSeg = el.dataset.k; localStorage.setItem("sb_me", S.meSeg); renderMe(); };
  const box = $("#me");
  if (seg === "portfolio") return renderPortfolio(box);
  if (seg === "watch") {
    const d = await api("/watchlist");
    if (rid !== S.routeId) return;
    box.innerHTML = d.items.length ? `<div class="card">${d.items.map((x) => `<div class="list-row tap" data-go="#stock/${encodeURIComponent(x.sym)}">
      <div class="grow"><div class="sym">${esc(x.sym)}</div><div class="name">${esc(x.signal || "")}</div></div>
      ${x.short != null ? `<span class="chip">S ${x.short}</span><span class="chip">L ${x.long}</span>` : ""}
      <div class="price"><div>${num(x.price)}</div><div class="small-t ${cls(x.chg1d)}">${pct(x.chg1d, 2)}</div></div></div>`).join("")}</div>`
      : `<div class="card muted">Nothing yet. Open a stock and tap ☆ Watch.</div>`;
  } else if (seg === "track") {
    const d = await api("/track");
    if (rid !== S.routeId) return;
    const sm = d.summary;
    const line = (h, l) => sm[h] ? `<div class="kv"><span>${l}: ${sm[h].count} picks</span><b class="${cls(sm[h].avg)}">${pct(sm[h].avg)}</b>
      <span style="text-transform:none">${pct(sm[h].win, 0, false)} won · ${pct(sm[h].beat, 0, false)} beat Nifty</span></div>` : "";
    box.innerHTML = `<div class="card"><p class="muted small-t">Every pick is saved on the day it was made. Short-term picks count as closed at their target or stop-loss.
      This is the honest scorecard: judge StockBot by it before trusting it with real money.</p>
      <div class="grid2">${line("short", "Short-term")}${line("long", "Long-term")}</div></div>
      ${d.items.length ? `<div class="card"><table><tr><th>Pick</th><th>Since</th><th>Return</th><th>Nifty</th></tr>${d.items.map((x) => `<tr class="tap" data-go="#stock/${encodeURIComponent(x.sym)}">
        <td><b>${esc(x.sym)}</b><div class="name">${x.horizon} · ${esc(x.state)}</div></td><td class="small-t">${esc(x.day.slice(5))}</td>
        <td class="${cls(x.ret)}">${pct(x.ret)}</td><td class="${cls(x.nifty)}">${pct(x.nifty)}</td></tr>`).join("")}</table></div>`
        : `<div class="card muted">Picks appear here from the first analysis on. Check back in a few days.</div>`}`;
  } else if (seg === "guide") {
    box.innerHTML = GUIDE;
  } else {
    const s = await api("/settings");
    if (rid !== S.routeId) return;
    box.innerHTML = `<div class="card"><h3>Trading rules</h3>
      <label>Risk per trade (% of trading money you may lose on one trade)</label><input id="tR" inputmode="decimal" value="${s.risk_per_trade}">
      <label>Max share of your money for short-term trading (%)</label><input id="tS" inputmode="decimal" value="${s.trading_share}">
      <p></p><button class="primary" data-act="saveT">Save</button></div>
      <div class="card"><h3>About</h3><p class="muted small-t">Analysis runs on your laptop at 08:50 (pre-market), every 30 min while the market
      is open, and 15:50 (after close) on weekdays. Next: ${esc(S.status?.next || "–")}. Data: Yahoo Finance (NSE, ~15 min delayed).
      StockBot never logs in to Groww and never places orders.</p>
      <button class="danger" data-act="logout">Log out of this phone</button></div>`;
    ACT.saveT = async () => { await post("/settings", { risk_per_trade: fval("tR") || 1, trading_share: fval("tS") }); S.repAt = 0; toast("Saved"); };
    ACT.logout = logout;
  }
}

async function renderPortfolio(box) {
  const rid = S.routeId;
  const d = await api("/portfolio");
  if (rid !== S.routeId) return;
  const t = d.total, rk = d.risk || {};
  const form = `<div class="card"><h3>Add a holding</h3><div class="grid3"><div><label>Symbol</label><input id="hS" placeholder="TCS" autocapitalize="characters"></div>
      <div><label>Qty</label><input id="hQ" inputmode="decimal"></div><div><label>Avg price</label><input id="hA" inputmode="decimal"></div></div>
      <p></p><button class="primary" data-act="hAdd">Add</button>
      <h3 style="margin-top:16px">Import from Groww</h3>
      <p class="muted small-t">Groww app → Profile → Reports → <b>Holdings statement</b> → download (Excel). Then pick that file here. It replaces the list.</p>
      <input type="file" id="hF" accept=".xlsx,.xls,.csv" data-change="hImport"></div>`;
  if (!d.holdings.length) {
    box.innerHTML = `<div class="card muted">No holdings yet. Add what you own on Groww to get profit/loss, risk and a suggestion for each stock.</div>${form}`;
  } else {
    box.innerHTML = `<div class="card"><div class="muted small-t">Current value</div><div style="font-size:1.5rem;font-weight:800">${inr(t.value)}</div>
      <div class="grid3" style="margin-top:6px"><div class="kv"><span>Invested</span><b>${inr(t.invested)}</b></div>
      <div class="kv"><span>Profit</span><b class="${cls(t.gain)}">${inr(t.gain)}</b><span class="${cls(t.gain)}" style="text-transform:none">${pct(t.gain_pct)}</span></div>
      <div class="kv"><span>Today</span><b class="${cls(t.day)}">${inr(t.day)}</b></div></div></div>
      ${rk.vol ? `<div class="card"><h3 style="margin-top:0">Portfolio risk</h3><div class="grid3">
        <div class="kv"><span>Volatility/yr</span><b>${pct(rk.vol, 0, false)}</b></div><div class="kv"><span>Beta</span><b>${num(rk.beta, 2)}</b></div>
        <div class="kv"><span>Worst fall 1y</span><b class="down">${pct(rk.max_dd, 0)}</b></div><div class="kv"><span>Bad day (5%)</span><b class="down">-${inr(rk.var95_amt)}</b></div>
        <div class="kv"><span>This mix 1y</span><b class="${cls(rk.ret1y)}">${pct(rk.ret1y, 0)}</b></div><div class="kv"><span>Nifty 1y</span><b class="${cls(rk.nifty1y)}">${pct(rk.nifty1y, 0)}</b></div></div></div>` : ""}
      ${d.warnings.map((w) => `<div class="warnbox">⚠ ${esc(w)}</div>`).join("")}
      <div class="card"><h3 style="margin-top:0">Sectors</h3>${d.sectors.map((s) => `<div class="row nowrap small-t" style="margin:5px 0"><span style="width:100px">${esc(s.sector)}</span>
        <div class="grow bar"><i style="width:${(s.weight * 100).toFixed(0)}%;background:var(--accent2)"></i></div><span style="width:40px;text-align:right">${pct(s.weight, 0, false)}</span></div>`).join("")}</div>
      ${d.holdings.map((h) => `<div class="card"><div class="row nowrap tap" data-go="#stock/${encodeURIComponent(h.sym)}">
        <div class="grow"><div class="sym">${esc(h.sym)} ${h.risk ? riskChip(h.risk) : ""}</div><div class="name">${num(h.qty, 0)} × ${num(h.avg)} · ${pct(h.weight, 0, false)} of portfolio</div></div>
        <div class="price"><div>${inr(h.value)}</div><div class="small-t ${cls(h.gain)}">${inr(h.gain)} (${pct(h.gain_pct)})</div></div></div>
        <p class="small-t" style="margin:8px 0 0">💡 ${esc(h.advice)}</p>
        <div class="row between" style="margin-top:6px"><span class="muted small-t">${h.short_score != null ? `Short ${h.short_score} · Long ${h.long_score} · stop ${num(h.stop, 0)}` : ""}</span>
        <button class="small danger" data-act="hDel" data-id="${h.id}">Remove</button></div></div>`).join("")}
      ${form}`;
  }
  ACT.hAdd = async () => {
    try { await post("/holdings", { sym: val("hS"), qty: fval("hQ"), avg: fval("hA") }); toast("Added"); renderMe(); } catch (e) { toast(e.message, true); }
  };
  ACT.hDel = async (el) => { if (confirm("Remove this holding?")) { await del("/holdings/" + el.dataset.id); renderMe(); } };
  ACT.hImport = async (el) => {
    const file = el.files[0];
    if (!file) return;
    const b64 = await new Promise((res, rej) => { const r = new FileReader(); r.onload = () => res(r.result.split(",")[1]); r.onerror = rej; r.readAsDataURL(file); });
    toast("Importing…");
    try {
      const r = await post("/holdings/import", { filename: file.name, data: b64, replace: true });
      toast(`Imported ${r.added} holdings` + (r.missed.length ? `, couldn't match: ${r.missed.map((m) => m.name).join(", ")}` : ""), !!r.missed.length);
      renderMe();
    } catch (e) { toast(e.message, true); }
  };
}

const GUIDE = `
<div class="card"><h3 style="margin-top:0">Start here: the order that matters</h3><ol class="small-t">
  <li><b>Emergency fund first:</b> 6 months of expenses in a savings account / liquid fund.</li>
  <li><b>Insurance:</b> health cover and term life (if anyone depends on you) before investing.</li>
  <li><b>Core = index funds:</b> a monthly SIP in a Nifty 50 index fund (direct plan) on Groww. This alone beats most traders over 10+ years.</li>
  <li><b>Satellite = stocks:</b> 4-8 quality stocks (Long-term picks), max 2 per sector, max 10% each.</li>
  <li><b>Trading:</b> only money you can afford to lose, max 10% of your total, 1% risk per trade.</li></ol></div>
<div class="card"><h3 style="margin-top:0">How long to hold</h3><ul class="small-t">
  <li><b>Money needed within 1 year:</b> not in stocks. Liquid fund / FD.</li>
  <li><b>1-3 years:</b> mostly debt + some gold, up to ~40% equity.</li>
  <li><b>3-5 years:</b> balanced, ~60% equity.</li>
  <li><b>5+ years:</b> equity can be 70-90%. Stocks have beaten FDs over almost every 7+ year period in India, but they can fall 30-50% on the way.</li>
  <li><b>Swing trades:</b> 2-6 weeks, exit at the stop-loss or target, never "convert" a losing trade into a long-term investment.</li></ul></div>
<div class="card"><h3 style="margin-top:0">Reading StockBot's scores</h3><ul class="small-t">
  <li><b>Short-term score</b> (0-100): price trend, momentum, RSI, volume, distance to 52-week high. 62+ = buy setup, below 45 = avoid.</li>
  <li><b>Long-term score</b> (0-100): quality (ROE, margins, debt), growth, valuation vs sector, stability, trend; ranked vs ~110 large caps.</li>
  <li><b>Risk level:</b> from volatility, beta and worst fall. Decides the max % of your portfolio in one stock (Low 10%, Medium 7%, High 5%, Very high 3%).</li>
  <li><b>Market regime:</b> Nifty trend + breadth + India VIX. In weak markets StockBot raises the bar for trades and tells you to stagger lump sums.</li>
  <li><b>Track record</b> (in this tab) shows how every past pick really did. Trust it only as far as that record earns.</li></ul></div>
<div class="card"><h3 style="margin-top:0">Words you'll see</h3><ul class="small-t">
  <li><b>Stop-loss:</b> the price where you sell to cap the loss. On Groww use a Stop-loss order or GTT so it executes even when you're busy.</li>
  <li><b>RSI:</b> 0-100 strength gauge. Above 70 overbought, below 30 oversold.</li>
  <li><b>50/200-day average:</b> trend lines. Price above the 200-day = long-term uptrend.</li>
  <li><b>P/E:</b> price ÷ yearly profit per share. Compare within the same sector.</li>
  <li><b>ROE:</b> profit made on shareholders' money. 15%+ is good.</li>
  <li><b>Beta:</b> 1.2 = moves 20% more than Nifty. <b>Volatility:</b> how much it swings in a year.</li>
  <li><b>India VIX:</b> the fear gauge. Under 13 calm, above 20 nervous, above 25 fear.</li>
  <li><b>SIP / STP:</b> fixed monthly investing / moving a lump sum from a liquid fund into equity month by month.</li></ul></div>
<div class="card"><h3 style="margin-top:0">Tax & costs (India, 2025-26 rules)</h3><ul class="small-t">
  <li>Shares / equity funds held <b>over 1 year</b>: 12.5% tax on gains above ₹1.25 lakh a year (LTCG).</li>
  <li>Held <b>1 year or less</b>: 20% on the gain (STCG). Intraday profits: taxed as business income at your slab.</li>
  <li>Debt funds: taxed at your income slab.</li>
  <li>Groww delivery: brokerage ₹20 or 0.1% (lower) per order + STT 0.1% each side + DP charge on selling. Direct mutual funds: no commission. Use the charges calculator in Plan.</li>
  <li>Rules change with each Budget: check before filing.</li></ul></div>
<div class="card"><h3 style="margin-top:0">Rules that save money</h3><ul class="small-t">
  <li>SEBI's studies found about 9 in 10 individual F&amp;O (futures &amp; options) traders lost money. StockBot does not suggest F&amp;O.</li>
  <li>Never average down a losing trade. Average down a long-term holding only if the business is still strong.</li>
  <li>Don't put more than 20% in one stock or 35% in one sector.</li>
  <li>Don't stop SIPs when markets fall: that's when they buy the most units.</li>
  <li>Ignore tips on Telegram / WhatsApp / YouTube "multibaggers".</li></ul></div>
${disclaimer}`;

// ---------------- start ----------------
pollStatus().finally(route);


// ---------------- MORE (everything that isn't a main tab) ----------------
function renderMore() {
  const tile = (go, ico, t, sub) => `<a class="tile" href="${go}"><span class="ico">${ico}</span><b>${t}</b><span class="muted">${sub}</span></a>`;
  view.innerHTML = `<h1>More</h1><div class="tiles">
    ${tile("#me", "💼", "Portfolio", "Your holdings, watchlist, track record, settings")}
    ${tile("#find", "⚡", "Find stocks", "Best stocks for an amount and number of days")}
    ${tile("#picks", "🎯", "Top picks", "Today's highest-rated stocks")}
    ${tile("#plan", "💰", "Money planner", "How your SIP could grow")}
    ${tile("#stock", "🔍", "Search a stock", "Price, chart and verdict for any stock")}
    ${tile("#journal", "📒", "Journal", "Your plan, investments and Claude's checks")}
  </div>${disclaimer}`;
}

// ---------------- JOURNAL (Claude's record: data/advisor.db) ----------------
const VERD = { agree: ["✅", "Agree", "g"], caution: ["⚠️", "Careful", "y"], disagree: ["❌", "Disagree", "r"] };
const ALLOC_COL = ["#16a34a", "#0b6bcb", "#f59e0b", "#9333ea", "#64748b"];

async function renderJournal() {
  const rid = S.routeId;
  view.innerHTML = spinner("Loading your journal…");
  const j = await api("/journal");
  if (rid !== S.routeId) return;
  const thisMonth = new Date().toISOString().slice(0, 7);
  const planCard = (p) => {
    const parts = Object.entries(p.allocation || {}).filter(([, v]) => v > 0);
    const tot = parts.reduce((a, [, v]) => a + v, 0) || 1;
    return `<div class="card"><div class="row between"><b>${esc(p.month)}${p.month === thisMonth ? " · this month" : ""}</b><b>${inr(p.amount)}</b></div>
      <div class="alloc">${parts.map(([, v], i) => `<i style="width:${v / tot * 100}%;background:${ALLOC_COL[i % 5]}"></i>`).join("")}</div>
      <div class="legend">${parts.map(([k, v], i) => `<span><i style="background:${ALLOC_COL[i % 5]}"></i>${esc(k)}: <b>${inr(v)}</b></span>`).join("")}</div>
      ${p.status ? `<p class="muted small-t" style="margin:8px 0 0">Status: ${esc(p.status)}</p>` : ""}</div>`;
  };
  const inv = [...j.investments.map((x) => ({ name: x.instrument, sub: `${x.kind || ""} · ${x.date || ""}${x.note ? " · " + x.note : ""}`, amt: x.amount, st: x.status })),
    ...j.holdings.map((h) => ({ name: h.sym, sub: `${h.qty} @ ${num(h.avg)} · bought ${h.bought || ""}${h.stop ? " · stop " + num(h.stop) : ""}`, amt: h.qty * h.avg, st: h.kind }))];
  const v = j.verdicts || {};
  const review = (r) => {
    const [ico, lbl, col] = VERD[r.verdict] || ["•", r.verdict, ""];
    return `<div class="verdict-row"><div class="row between"><span class="chip ${col}">${ico} ${lbl}</span>
      <span class="muted small-t">${r.source === "coach" ? "Coach card" : "Chat answer"} · ${esc(r.ts.slice(5, 16))}</span></div>
      <div class="said">${esc((r.said || "").replace(/^assistant: /, ""))}</div><div class="reason">${esc(r.reason || "")}</div></div>`;
  };
  const p = j.profile;
  view.innerHTML = `<h1>📒 Your journal</h1>
    <p class="muted">Everything we decide is saved here, so every future suggestion builds on it.</p>
    <h2>Your plan</h2>${j.plans.map(planCard).join("") || `<div class="card muted">No plan yet.</div>`}
    <h2>What you've invested</h2>
    <div class="card">${inv.length ? inv.map((x) => `<div class="list-row"><div class="grow"><div class="sym">${esc(x.name)}</div>
      <div class="name">${esc(x.sub)}</div></div><div class="price">${inr(x.amt)}<div class="small-t muted">${esc(x.st || "")}</div></div></div>`).join("")
      : `<p class="muted" style="margin:0">Nothing yet. After you invest, tell me in the chat (or tap "I bought it" on a Home card) and it shows up here.</p>`}
      ${j.trades.length ? `<h3>Closed trades</h3><table><tr><th>Stock</th><th>Buy</th><th>Sell</th><th>P/L</th></tr>${j.trades.map((t) => `<tr><td><b>${esc(t.sym)}</b>
        <div class="name">${esc(t.sold || "")}</div></td><td>${num(t.buy, 1)}</td><td>${num(t.sell, 1)}</td><td class="${cls(t.pnl)}">${inr(t.pnl)}</td></tr>`).join("")}</table>` : ""}</div>
    <h2>Claude's checks on Stock Bot</h2>
    <div class="card"><div class="score-strip"><div class="sg"><b>${v.agree || 0}</b><span>✅ Agreed</span></div>
      <div class="sy"><b>${v.caution || 0}</b><span>⚠️ Careful</span></div><div class="sr"><b>${v.disagree || 0}</b><span>❌ Disagreed</span></div></div>
      <p class="muted small-t" style="margin:8px 0 0">I check Stock Bot's answers and coach cards before you act on them. This is its report card.</p>
      ${j.reviews.map(review).join("")}</div>
    <h2>Decisions</h2>
    <div class="card">${j.decisions.map((d) => `<div class="verdict-row"><div class="row between"><b>${esc(d.summary)}</b></div>
      <div class="muted small-t">${esc(d.ts)}</div>${d.details ? `<div class="said">${esc(d.details)}</div>` : ""}</div>`).join("") || `<span class="muted">None yet.</span>`}</div>
    <h2>Market diary</h2>
    <div class="card"><table><tr><th>When</th><th>Nifty</th><th>Day</th><th>VIX</th></tr>${j.market.slice(0, 12).map((m) => `<tr>
      <td class="small-t">${esc(m.ts.slice(5))}<div class="name">${esc(m.mood || "")}</div></td><td>${num(m.nifty, 0)}</td>
      <td class="${cls(m.nifty_chg)}">${pct(m.nifty_chg, 2)}</td><td>${num(m.vix, 1)}</td></tr>`).join("")}</table></div>
    <h2>About you</h2>
    <div class="card small-t">${Object.entries(p).map(([k, x]) => `<div class="list-row"><div class="grow muted">${esc(k.replace(/_/g, " "))}</div><div style="text-align:right;max-width:62%">${esc(x)}</div></div>`).join("")}</div>
    ${disclaimer}`;
}

// ---------------- Ask: chat that analyses before answering ----------------
const ASK_IDEAS = ["Mere paas ₹20,000 hai 30 din ke liye, kya kharidu?", "Should I buy TCS now?", "Check my portfolio: kya bechna chahiye?",
  "Is the market safe to buy today?", "Reliance vs HDFC Bank for 1 year?", "Explain this screenshot"];

function md(t) {   // tiny, safe markdown: **bold**, bullets, line breaks
  return esc(t).replace(/\*\*(.+?)\*\*/g, "<b>$1</b>").replace(/^\s*[-•*]\s+(.*)$/gm, "<li>$1</li>")
    .replace(/<\/li>\s*\n(?=<li>)/g, "</li>\n")   // blank lines between bullets: keep one list
    .replace(/(<li>.*<\/li>\n?)+/g, (m) => `<ul class="md">${m.replace(/\n/g, "")}</ul>`).replace(/<\/ul>\n+/g, "</ul>")
    .replace(/\n{2,}/g, "<br><br>").replace(/\n/g, "<br>");
}

function factsBox(f) {
  if (!f) return "";
  const parts = [];
  if (f.market?.regime) parts.push(`Market: <b>${esc(f.market.regime)}</b>`);
  (f.attachments || []).forEach((a) => parts.push(`📎 ${esc(a.file)}: ${a.error ? `<span class="down">${esc(a.error)}</span>` : esc(a.kind) + ", " + (a.text || "").length + " chars read"}`));
  (f.stocks || []).forEach((s) => parts.push(s.error ? `${esc(s.symbol)}: <span class="down">${esc(s.error)}</span>` :
    `<b>${esc(s.symbol)}</b> ₹${num(s.price)} · ${esc(s.app_verdict)}${typeof s.ml_model_tested_rank === "object" ?
      ` · model rank ${s.ml_model_tested_rank.rank_among_large_caps_pct}% (tested win ${s.ml_model_tested_rank.tested_win_rate_pct}%)` : ""}`));
  if (f.find_result?.picks) parts.push(`Model run for ₹${num(f.find_result.amount_rs, 0)} / ${f.find_result.days} days: ` +
    (f.find_result.picks.map((p) => `${p.qty}× ${esc(p.symbol)}`).join(", ") || "nothing qualifies") + (f.find_result.model_has_tested_edge ? " (tested edge ✓)" : " (no clear tested edge)"));
  if (f.you?.holdings?.length) parts.push(`Your holdings: ${f.you.holdings.map((h) => esc(h.symbol)).join(", ")}`);
  return `<details class="facts"><summary>🔎 What I checked (${parts.length})</summary><ul>${parts.map((p) => `<li>${p}</li>`).join("")}</ul>
    <details><summary class="muted small-t">All raw data</summary><pre>${esc(JSON.stringify(f, null, 1))}</pre></details></details>`;
}

function bubble(m) {
  if (m.role === "user") return `<div class="msg me"><div class="b">${esc(m.text)}${(m.files || []).length ? `<div class="small-t att">📎 ${m.files.map(esc).join(", ")}</div>` : ""}</div><div class="tm">${esc(m.time || "")}</div></div>`;
  if (m.role === "claude") return `<div class="msg claude"><div class="who">🧠 Claude${m.secs ? ` · answered in ${Math.round(m.secs)} s` : " · second opinion"}</div><div class="b">${md(m.text)}</div><div class="tm">${esc(m.time || "")}</div></div>`;
  if (m.background) return `<details class="msg bot bgans"><summary>🤖 StockBot's own answer (local AI, for comparison)</summary><div class="b">${md(m.text)}${factsBox(m.facts)}</div><div class="tm">${esc(m.time || "")}</div></details>`;
  return `<div class="msg bot"><div class="b">${md(m.text)}${factsBox(m.facts)}</div><div class="tm">${esc(m.time || "")}</div></div>`;
}

// Claude's reviews arrive in the chat table from outside the app: re-check every 10 s while Ask is open.
function watchAsk(history) {
  clearInterval(S.askWatch);
  const lastId = (h) => (h.length ? h[h.length - 1].id : 0);
  S.askLastId = lastId(history);
  S.askWatch = setInterval(async () => {
    if (!$("#chatList")) return clearInterval(S.askWatch);
    try {
      const d = await api("/chat?history=1");
      if (d.job.running || lastId(d.history) === S.askLastId) return;
      S.askLastId = lastId(d.history);
      $("#chatList").innerHTML = d.history.map(bubble).join("");
      $("#chatList").lastElementChild?.scrollIntoView({ block: "end" });
    } catch {}
  }, 10000);
}

async function renderAsk() {
  const id = S.routeId;
  view.innerHTML = spinner("Loading chat…");
  const d = await api("/chat?history=1");
  if (id !== S.routeId) return;
  S.askFiles = S.askFiles || [];
  view.innerHTML = `<div class="ask">
    <div class="row"><h2 class="grow" style="margin:6px 0">Ask StockBot</h2><button class="small" data-act="askClear">Clear</button></div>
    <p class="muted small-t" style="margin-top:0">I check live data, the tested model and your portfolio first, then answer. Attach screenshots, PDF, Word or Excel.</p>
    <div id="chatList">${d.history.map(bubble).join("") || `<div class="ideas">${ASK_IDEAS.map((q) => `<button class="chip-btn" data-act="askIdea">${esc(q)}</button>`).join("")}</div>`}</div>
    <div id="chatLive"></div>
    <div class="composer">
      <div id="attList" class="att-list"></div>
      <div class="row nowrap">
        <label class="btn att-btn" title="Attach">📎<input id="askFile" type="file" multiple hidden data-change="askAttach"
          accept="image/*,.pdf,.docx,.xlsx,.xls,.csv,.txt"></label>
        <textarea id="askIn" rows="1" placeholder="Ask anything… (English / Hinglish)"></textarea>
        <button class="primary" id="askSend" data-act="askSend">➤</button>
      </div></div></div>`;
  showAtt();
  const ta = $("#askIn");
  ta.addEventListener("input", () => { ta.style.height = "auto"; ta.style.height = Math.min(140, ta.scrollHeight) + "px"; });
  ta.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey && window.innerWidth > 700) { e.preventDefault(); ACT.askSend(); } });
  ACT.askIdea = (b) => { ta.value = b.textContent; ta.focus(); };
  ACT.askAttach = async (inp) => {
    for (const f of [...inp.files]) {
      if (S.askFiles.length >= 4) { toast("At most 4 files", true); break; }
      if (f.size > 25e6) { toast(f.name + " is too big", true); continue; }
      try { S.askFiles.push(await readAttachment(f)); } catch (e) { toast("Couldn't read " + f.name, true); }
    }
    inp.value = "";
    showAtt();
  };
  ACT.askRm = (b) => { S.askFiles.splice(+b.dataset.i, 1); showAtt(); };
  ACT.askClear = async () => { if (!confirm("Delete the whole chat?")) return; await del("/chat"); renderAsk(); };
  ACT.askSend = async () => {
    const msg = ta.value.trim();
    if (!msg && !S.askFiles.length) return;
    try {
      await post("/chat", { message: msg, files: S.askFiles });
      $(".ideas")?.remove();
      $("#chatList").insertAdjacentHTML("beforeend", bubble({ role: "user", text: msg || "Please analyse the attached file(s) for me.", files: S.askFiles.map((f) => f.name), time: "now" }));
      ta.value = ""; ta.style.height = "auto"; S.askFiles = []; showAtt();
      pollAsk();
    } catch (e) { toast(e.message, true); }
  };
  $("#chatList").lastElementChild?.scrollIntoView({ block: "end" });
  watchAsk(d.history);
  if (d.job.running) pollAsk();
}

function showAtt() {
  const el = $("#attList");
  if (el) el.innerHTML = (S.askFiles || []).map((f, i) => `<span class="chip">${f.type.startsWith("image/") ? "🖼" : "📄"} ${esc(f.name)}
    <a href="#" data-act="askRm" data-i="${i}">✕</a></span>`).join("");
}

function readAttachment(file) {
  return new Promise((resolve, reject) => {
    const fr = new FileReader();
    fr.onerror = reject;
    fr.onload = () => {
      if (!file.type.startsWith("image/")) return resolve({ name: file.name, type: file.type, data: fr.result });
      const img = new Image();   // shrink big screenshots before upload (faster, OCR still reads them)
      img.onerror = () => resolve({ name: file.name, type: file.type, data: fr.result });
      img.onload = () => {
        const k = Math.min(1, 1800 / Math.max(img.width, img.height));
        const c = document.createElement("canvas");
        c.width = Math.round(img.width * k); c.height = Math.round(img.height * k);
        c.getContext("2d").drawImage(img, 0, 0, c.width, c.height);
        resolve({ name: file.name.replace(/\.\w+$/, "") + ".jpg", type: "image/jpeg", data: c.toDataURL("image/jpeg", 0.88) });
      };
      img.src = fr.result;
    };
    fr.readAsDataURL(file);
  });
}

function pollAsk() {
  clearInterval(S.askPoll);
  S.askLog = [];
  const btn = $("#askSend");
  if (btn) btn.disabled = true;
  const tick = async () => {
    try {
      const d = await api("/chat?after=" + S.askLog.length);
      S.askLog.push(...d.job.log);
      const live = $("#chatLive");
      if (!live) return clearInterval(S.askPoll);
      const cl = d.job.claude || {};
      const claudeLive = cl.state === "done" ? bubble({ role: "claude", text: cl.text, secs: cl.secs, time: "now" })
        : cl.state === "thinking" ? `<div class="msg claude"><div class="who">🧠 Claude is answering…</div><div class="b muted">Usually 10–30 seconds.</div></div>` : "";
      if (d.job.running) {
        live.innerHTML = `${claudeLive}${d.job.text ? `<div class="msg bot"><div class="b">${md(d.job.text)}<span class="cursor">▋</span></div></div>` : ""}
          ${terminal(S.askLog, true, "Analysing before answering")}`;
        scrollTerm();
        live.scrollIntoView({ block: "end" });
        return;
      }
      clearInterval(S.askPoll);
      if (btn) btn.disabled = false;
      if (d.job.error) {
        live.innerHTML = `${claudeLive}<div class="msg bot"><div class="b"><b class="down">Couldn't answer</b><br>${esc(d.job.error)}</div></div>${terminal(S.askLog, false)}`;
      } else {
        live.innerHTML = "";
        const add = (cl.state === "done" ? claudeLive : "") +
          (d.job.text ? bubble({ role: "assistant", text: d.job.text, facts: d.job.facts, time: "now" }) : "") +
          (d.job.mode === "rush" && cl.state === "done" ? `<div class="muted small-t">StockBot's own AI is also answering in the background; it appears here, folded, when ready.</div>` : "");
        $("#chatList").insertAdjacentHTML("beforeend", add);
        $("#chatList").lastElementChild?.scrollIntoView({ block: "end" });
      }
    } catch {}
  };
  tick();
  S.askPoll = setInterval(tick, 1500);
}
