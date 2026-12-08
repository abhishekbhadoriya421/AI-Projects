/* JobBot app: runs in the phone (installed) or any browser. All work happens on the laptop. */
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const view = $("#view");

const S = {
  token: localStorage.getItem("jb_token") || "",
  status: null,
  task: { id: null, since: 0, lines: [], state: "idle" },
  jobsFilter: localStorage.getItem("jb_filter2") || "scored",
  select: null,                       // Set of selected job ids while in select mode
  chat: JSON.parse(localStorage.getItem("jb_chat") || "[]"),
  chatModel: localStorage.getItem("jb_chat_model") || "",
  chatResume: localStorage.getItem("jb_chat_resume") === "1",
  chatBusy: false,
  installEvt: null,
  code: { dir: localStorage.getItem("jb_code_dir") || "", shell: localStorage.getItem("jb_shell") || "powershell",
          job: null, out: "", since: 0, history: JSON.parse(localStorage.getItem("jb_cmds") || "[]") },
  live: { after: 0, events: [], timer: null },
};

// login link: /#login=KEY (the part after # never reaches a server); older links: /?token=KEY
const loginKey = (location.hash.match(/^#login=([\w-]{16,})/) || [])[1] || new URLSearchParams(location.search).get("token");
if (loginKey) {
  S.token = loginKey;
  localStorage.setItem("jb_token", loginKey);
  history.replaceState(null, "", location.pathname + (location.hash.startsWith("#login=") ? "#home" : location.hash || "#home"));
}

if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
window.addEventListener("beforeinstallprompt", (e) => { e.preventDefault(); S.installEvt = e; });

// ---------------- helpers ----------------
function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function toast(msg, err = false) {
  const t = $("#toast");
  t.textContent = msg;
  t.className = "toast" + (err ? " err" : "");
  clearTimeout(toast.t);
  toast.t = setTimeout(() => t.classList.add("hidden"), err ? 5000 : 2600);
}
function setOnline(ok) { $("#offline").classList.toggle("hidden", ok); }

async function api(path, opts = {}) {
  const headers = { Authorization: "Bearer " + S.token, ...(opts.headers || {}) };
  if (opts.body && typeof opts.body === "string") headers["Content-Type"] = "application/json";
  let r;
  try { r = await fetch("/api" + path, { ...opts, headers }); }
  catch (e) { setOnline(false); throw new Error("Can't reach your laptop"); }
  setOnline(true);
  if (r.status === 401) { logout(); throw new Error("Please log in again"); }
  if (!r.ok) {
    let m = r.statusText, code = "";
    try { const j = await r.json(); m = j.detail || m; code = j.code || ""; } catch {}
    if (code === "db_setup" && location.hash !== "#dbsetup") location.hash = "#dbsetup";
    throw new Error(typeof m === "string" ? m : JSON.stringify(m));
  }
  return (r.headers.get("content-type") || "").includes("json") ? r.json() : r.text();
}
const post = (p, b) => api(p, { method: "POST", body: JSON.stringify(b || {}) });
const put = (p, b) => api(p, { method: "PUT", body: JSON.stringify(b) });
const del = (p) => api(p, { method: "DELETE" });
// Files (resumes, screenshots, attachments) are fetched with the access key in a header, never in the URL
// (a URL ends up in history, logs and screenshots). Links: <a data-dl="/path" data-name="file.pdf">,
// pictures: <img data-auth-src="/path">.
async function fetchBlob(path) {
  const r = await fetch("/api" + path, { headers: { Authorization: "Bearer " + S.token } });
  if (r.status === 401) { logout(); throw new Error("Please log in again"); }
  if (!r.ok) { let m = r.statusText; try { m = (await r.json()).detail || m; } catch {} throw new Error(m); }
  return r.blob();
}
async function download(path, name, open = false) {
  try {
    const url = URL.createObjectURL(await fetchBlob(path));
    const a = document.createElement("a");
    a.href = url;
    if (open) a.target = "_blank"; else a.download = name || path.split("/").pop();
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 60000);
  } catch (e) { toast(e.message, true); }
}
document.addEventListener("click", (e) => {
  const a = e.target.closest("[data-dl]");
  if (!a) return;
  e.preventDefault();
  download(a.dataset.dl, a.dataset.name, a.dataset.open === "1");
});
new MutationObserver(() => $$("img[data-auth-src]").forEach(async (img) => {
  const src = img.dataset.authSrc; img.removeAttribute("data-auth-src");
  try { img.src = URL.createObjectURL(await fetchBlob(src)); } catch { img.alt = "picture not available"; }
})).observe(document.body, { childList: true, subtree: true });
const dlBtn = (path, label, name, cls = "btn") => `<a class="${cls}" href="#" data-dl="${esc(path)}" data-name="${esc(name || "")}">${label}</a>`;
// only http(s) links are ever shown: a "javascript:" link from a scraped job page could run code
const safeUrl = (u) => (/^https?:\/\//i.test(String(u || "").trim()) ? String(u).trim() : "");
const ext = (u, label, cls = "", style = "") => safeUrl(u) ? `<a class="${cls}" style="${style}" href="${esc(safeUrl(u))}" target="_blank" rel="noopener noreferrer">${label}</a>` : "";

function md(text) {
  const inline = (s) => esc(s).replace(/\*\*(.+?)\*\*/g, "<b>$1</b>").replace(/(https?:\/\/[^\s|]+)/g, '<a href="$1" target="_blank" rel="noopener noreferrer">$1</a>');
  let html = "", inList = false;
  for (const raw of String(text || "").split("\n")) {
    const l = raw.trim();
    const bullet = /^[-*•]\s+/.test(l);
    if (inList && !bullet) { html += "</ul>"; inList = false; }
    if (!l || /^---+$/.test(l)) continue;
    if (l.startsWith("### ")) html += `<h3>${inline(l.slice(4))}</h3>`;
    else if (l.startsWith("## ")) html += `<h2>${inline(l.slice(3))}</h2>`;
    else if (l.startsWith("# ")) html += `<h1>${inline(l.slice(2))}</h1>`;
    else if (bullet) { if (!inList) { html += "<ul>"; inList = true; } html += `<li>${inline(l.replace(/^[-*•]\s+/, ""))}</li>`; }
    else html += `<p>${inline(l)}</p>`;
  }
  return html + (inList ? "</ul>" : "");
}
const scoreCls = (s) => (s >= 70 ? "hi" : s >= 50 ? "mid" : "lo");
const chance = (c) => (c === null || c === undefined || c === "" ? "" : `<span class="chance ${scoreCls(+c + 15)}">${c}% chance</span>`);
const APP_LABEL = { queued: "⏳ queued", filling: "✍️ filling form", review: "👀 review & submit", submit: "⏳ submitting soon", submitting: "📤 submitting",
  submitted: "✅ submitted", needs_you: "🙋 needs you", failed: "⚠️ failed", cancelled: "cancelled",
  drafting: "🤖 writing email", email_review: "✉️ approve email", sending: "📤 sending email" };
const METHOD = { form: "📝 form", email: "✉️ email", manual: "🔒 apply yourself" };
const POOL_ICO = { net: "🌐", ai: "🤖", browser: "🧭", mail: "✉️" };
const T_ICO = { queued: "⏳", running: "▶️", done: "✅", failed: "✖", cancelled: "■", waiting: "🔐" };
const pretty = (o) => esc(JSON.stringify(o, null, 2));
const secs = (s) => (s === null || s === undefined || s === "" ? "" : +s >= 90 ? `${Math.round(s / 60)} min` : `${(+s).toFixed(+s < 10 ? 1 : 0)} s`);
const since = (t) => (t ? secs(Date.now() / 1000 - +t) : "");
const dur = (a, b) => (a ? secs((new Date((b || "").replace(" ", "T") || Date.now()) - new Date(a.replace(" ", "T"))) / 1000) : "");
// "net-1 · 2.0 s · error": only the parts a task has (one cancelled in the queue has no worker or time)
const tmeta = (t, withError = false) => [t.worker, dur(t.started, t.finished), withError && t.error ? t.error.slice(0, 90) : ""].filter(Boolean).map(esc).join(" · ");
async function queued(path, body, goto = "") {
  // for actions that become background tasks: show what happened, optionally open the task
  try {
    const r = await post(path, body);
    toast(r.message || "Queued: watch it on Live");
    refreshStatus();
    if (goto === "task" && r.task_id) location.hash = `#task/${r.task_id}`;
    else if (goto) location.hash = goto;
    return r;
  } catch (e) { toast(e.message, true); return null; }
}
async function copy(text) {
  try { await navigator.clipboard.writeText(text); toast("Copied"); }
  catch { toast("Copy failed: long-press the text to copy", true); }
}
function logout() { localStorage.removeItem("jb_token"); S.token = ""; render(); }
function sheet(html) {
  const d = document.createElement("div");
  d.className = "sheet-bg";
  d.innerHTML = `<div class="sheet">${html}</div>`;
  document.body.appendChild(d);
  d.onclick = (e) => { if (e.target === d) d.remove(); };
  return d;
}
const ago = (ts) => (ts ? ts.slice(5, 16) : "");

// ---------------- status polling ----------------
async function refreshStatus() {
  if (!S.token) return;
  try {
    S.status = await api("/status");
    const c = $("#conn"), st = S.status, lv = st.live || {};
    c.className = "conn " + (st.ollama_ok && st.model_installed && lv.redis !== false ? "ok" : st.ollama_ok ? "warn" : "bad");
    $("#connText").textContent = lv.redis === false ? "queue off" : lv.busy || st.task.state === "running" ? "working…" : st.ollama_ok ? "laptop online" : "Ollama off";
    const b = $("#moreBadge"), n = st.learning?.pending || 0;
    b.textContent = n; b.classList.toggle("hidden", !n);
    const tb = $("#todoBadge"), ni = st.inbox || 0;
    tb.textContent = ni; tb.classList.toggle("hidden", !ni);
    const hb = $("#homeBadge");
    hb.textContent = "new"; hb.classList.toggle("hidden", !st.unseen_runs || location.hash.startsWith("#home"));
    if (st.task.state === "running" || st.task.id !== S.task.id) pollTask();
  } catch {
    $("#conn").className = "conn bad";
    $("#connText").textContent = "offline";
  }
}

async function pollTask() {
  try {
    const t = await api(`/task?since=${S.task.id === S.status?.task?.id ? S.task.since : 0}`);
    if (t.id !== S.task.id) S.task = { id: t.id, since: 0, lines: [], state: t.state };
    S.task.lines.push(...t.lines);
    S.task.since = t.total;
    const was = S.task.state;
    S.task.state = t.state;
    S.task.label = t.label;
    const box = $("#log");
    if (box) { box.textContent = S.task.lines.join("\n") || "No activity yet."; box.scrollTop = box.scrollHeight; }
    updateTaskUI();
    if (was === "running" && t.state !== "running") {
      toast(t.state === "done" ? `✔ ${t.label}` : `${t.label}: ${t.state}`, t.state === "error");
      refreshStatus();
      if (/^#(jobs|job|learn|skills|mini|home|history)/.test(location.hash)) render();
    }
  } catch {}
}
setInterval(() => { if (S.task.state === "running") pollTask(); }, 2500);
setInterval(refreshStatus, 15000);

function updateTaskUI() {
  const running = S.task.state === "running";
  $$("[data-needs-idle]").forEach((b) => (b.disabled = running));
  const stop = $("#stopBtn");
  if (stop) stop.classList.toggle("hidden", !running && !S.status?.active_run);
  const lbl = $("#taskLabel");
  if (lbl) lbl.innerHTML = running ? `<span class="spinner"></span> ${esc(S.task.label)}` : S.task.id ? `Last: ${esc(S.task.label || "")} (${S.task.state})` : "Idle";
}

async function startTask(path, body) {
  try {
    await post(path, body);
    S.task = { id: null, since: 0, lines: [], state: "running" };
    toast("Started. You can close the app; the laptop keeps working.");
    await refreshStatus();
    pollTask();
    if (!location.hash.startsWith("#home")) location.hash = "#home";
  } catch (e) { toast(e.message, true); }
}
async function ensureStatus() {
  if (!S.status) S.status = await api("/status").catch(() => null);
  return S.status || {};
}

// ---------------- views ----------------
const views = {};

views.login = () => {
  view.innerHTML = `
  <div class="login card">
    <img src="/icons/icon-192.png" alt="">
    <h1>Connect to your laptop</h1>
    <p class="muted">On the laptop, double-click <b>show_login.bat</b> in the JobBot folder and scan the QR code with
    your phone camera. Or paste the access key it shows.</p>
    <input id="tok" placeholder="Access key" autocomplete="off" autocapitalize="off" spellcheck="false">
    <p></p><button class="primary big" id="go">Connect</button>
    <p class="muted" style="margin-top:12px">🔒 The key stays on this device. Use the Tailscale address (https://…ts.net) so the connection is encrypted.</p>
  </div>`;
  $("#go").onclick = async () => {
    S.token = $("#tok").value.trim().replace(/^.*#login=/, "");
    try { await api("/status"); localStorage.setItem("jb_token", S.token); location.hash = "#home"; render(); refreshStatus(); }
    catch (e) { toast(e.message, true); }
  };
};

views.dbsetup = async () => {
  const st = await api("/db").catch(() => ({}));
  const copy = st.saved_copy;
  const form = (btn) => `
      <label>MySQL admin user</label><input id="u" value="root" autocomplete="off">
      <label>Password</label><input id="p" type="password" autocomplete="off">
      <div class="row"><div style="flex:2"><label>Host</label><input id="h" value="127.0.0.1"></div>
        <div style="flex:1"><label>Port</label><input id="po" value="3306" inputmode="numeric"></div></div>
      <p class="muted">Your admin password is used once and <b>not saved</b>: JobBot creates a database <b>jobbot</b>
      and its own MySQL user that can only use it.</p>
      <button class="primary big" id="go">${btn}</button>`;
  view.innerHTML = `
    <a href="#more" class="muted" style="text-decoration:none">‹ More</a>
    <h1>🗄 Database</h1>
    ${st.ok ? `<div class="card">
        <p>✅ Your data is in MySQL: <b>${esc(st.database)}</b> on ${esc(st.host)}</p>
        <p class="muted">${Object.entries(st.counts || {}).map(([k, v]) => `${k}: ${v}`).join(" · ")}</p>
        <a class="btn primary big" href="#home">Continue</a></div>
      <details class="card"><summary><b>Move everything to another MySQL</b></summary>
        <p class="muted">For example from a temporary database to your own MySQL. JobBot copies every job,
        application, permission, email, task and AI call, then switches over. Nothing is deleted from the current one.</p>
        ${form("Copy my data and switch")}</details>` : `<div class="card">
      ${st.configured ? `<p style="color:var(--red)">Can't reach the database: ${esc(st.error || "")}</p>
        <p>Set up your own MySQL below.</p>` :
        `<p>JobBot saves every job, application, run and log in your local <b>MySQL</b>. Enter your MySQL admin (root) password once.</p>`}
      ${copy ? `<p>💾 A saved copy of your data (${esc(copy.saved)}, ${copy.kb} KB) is imported into the new database.</p>` : ""}
      ${form("Set up the database")}</div>`}`;
  if ($("#go")) $("#go").onclick = async () => {
    $("#go").disabled = true;
    try {
      const r = await post("/db/setup", { user: $("#u").value, password: $("#p").value, host: $("#h").value, port: +$("#po").value });
      const im = r.imported || {};
      toast(im.copy_not_imported ? "Switched. That database already had jobs, so your copy was NOT imported (kept in data/carry_over.json)."
        : im.carried_over ? `Done: ${im.carried_over.jobs} job(s), ${im.carried_over.applications} application(s) copied${im.moved_from ? " from " + im.moved_from : ""}.`
        : `Database ready. Imported ${im.jobs || 0} job(s).`, !!im.copy_not_imported);
      S.status = null; refreshStatus(); location.hash = "#home";
    } catch (e) { toast(e.message, true); $("#go").disabled = false; }
  };
};

views.home = async () => {
  const st = (S.status = await api("/status").catch(() => S.status)) || {};
  if (st.db && !st.db.configured) { location.hash = "#dbsetup"; return; }
  const c = st.counts || {}, d = st.last_run?.digest, lv = st.live || {}, run = st.active_run;
  const todo = (st.setup || []).filter((s) => !s.done);
  const healthy = st.ollama_ok && st.db?.ok && lv.redis && st.model_installed !== false;
  const funnel = [["scored", "Matched", c.scored], ["applying", "Applying", st.applying], ["applied", "Applied", c.applied],
    ["interview", "Interview", c.interview], ["offer", "Offer", c.offer]];
  view.innerHTML = `
    ${st.inbox ? `<a class="card row between alert big-alert" href="#inbox"><span>✅ <b>${st.inbox}</b> thing(s) ready for your OK<br><span class="muted">Applications to submit, emails to approve, replies</span></span><span class="go">Open ›</span></a>` : ""}
    ${todo.length ? `<div class="card"><div class="row between"><b>🚀 Get set up</b><span class="muted">${(st.setup || []).length - todo.length}/${(st.setup || []).length} done</span></div>
      <div class="bar" style="margin:8px 0"><i style="width:${Math.round(100 * ((st.setup || []).length - todo.length) / Math.max(1, (st.setup || []).length))}%"></i></div>
      ${todo.map((s) => `<a class="chk" href="${s.href}"><span class="box"></span>${esc(s.text)}<span class="go">›</span></a>`).join("")}</div>` : ""}
    <div class="funnel">${funnel.map(([k, l, n]) => `<a href="#jobs" data-f="${k}"><b>${n ?? 0}</b><span>${l}</span></a>`).join("")}</div>
    <div class="row" style="margin:12px 0">
      <button class="primary" style="flex:2" id="runBtn" ${run ? "disabled" : ""}>🔍 ${run ? "Searching…" : "Find new jobs now"}</button>
      <a class="btn" style="flex:1" href="#tailor">📋 Paste a job</a>
    </div>
    <div class="card">
      <div class="row between"><b>🤖 Auto-apply</b><span class="pill ${st.auto_apply ? "approved" : "disabled"}">${st.auto_apply ? "on" : "off"}</span></div>
      <p class="muted" style="margin:6px 0">${st.auto_apply ? "After every search JobBot fills the forms and writes the emails for your best matches. You approve each one in To-do."
        : "Let JobBot prepare applications for your best matches after every search: you just tap Submit / Approve."}</p>
      <div class="row">${st.auto_apply ? `<button class="small" id="prepNow">⚡ Prepare applications now</button>` : `<a class="btn small primary" href="#perms">Turn on</a>`}
        <span class="muted">⏱ Search ${st.auto_run_every_hours && st.auto_search ? `every ${st.auto_run_every_hours} h${st.last_auto_run ? ` · last ${ago(st.last_auto_run)}` : ""}` : "automatic search off"} · 📤 ${st.applied_today ?? 0} applied today</span></div>
    </div>
    <a class="card row between link nowcard" href="#live">
      <span>${run ? `<span class="spinner"></span> <b>Search #${run.id}</b> running` : lv.busy ? `<span class="spinner"></span> <b>${lv.busy}</b> worker(s) busy` : "💤 Nothing running"}
        ${lv.queued ? ` · ${lv.queued} queued` : ""}${lv.paused ? " · ⏸ paused" : ""}<br><span class="muted">See every step live</span></span><span>Live ›</span></a>
    ${d ? `<div class="card">
      <div class="row between"><b>Latest matches ${st.unseen_runs ? '<span class="pill pending">new</span>' : ""}</b><span class="muted">${esc(d.finished || "")}</span></div>
      <p class="muted" style="margin:6px 0">Found ${d.found} · new ${d.new} · analysed ${d.analysed} · <b>matched ${d.matched}</b>${d.auto_apply && (d.auto_apply.forms || d.auto_apply.emails) ? ` · <b>${d.auto_apply.forms + d.auto_apply.emails} prepared</b>` : ""}</p>
      ${(d.top || []).map((j) => `<a class="job mini" href="#job/${j.id}"><div class="score sm ${scoreCls(j.score)}">${j.score}</div>
        <div class="info"><div class="t">${esc(j.title)}</div><div class="s">${esc(j.company)} · ${chance(j.chance)}</div></div><span class="go">›</span></a>`).join("") || `<p class="muted">No matches this time.</p>`}
      ${d.skills?.length ? `<p class="muted" style="margin-top:8px">Skills these jobs wanted: ${d.skills.map((s) => `<span class="tag">${esc(s)}</span>`).join("")}</p>` : ""}
    </div>` : ""}
    ${st.skills_headline ? `<a class="card row between link" href="#skills"><span>📚 ${esc(st.skills_headline)}</span><span>›</span></a>` : ""}
    ${st.learning?.pending ? `<a class="card row between link" href="#learn"><span>🧠 <b>${st.learning.pending}</b> lesson(s) waiting for your approval</span><span>›</span></a>` : ""}
    <details class="card sys" ${healthy ? "" : "open"}><summary>${healthy ? "✅ Laptop, AI, database and queue are fine" : "⚠️ Something on the laptop needs attention"}</summary>
      <p class="muted" style="margin:8px 0 0">
        ${st.ollama_ok ? "✅ Ollama running" : "❌ Ollama not reachable: open the Ollama app on the laptop"}<br>
        ${st.db?.ok ? "✅ MySQL" : `❌ MySQL ${esc(st.db?.error || "")} <a href="#dbsetup">Set up / move the database ›</a>`}<br>
        ${lv.redis ? `✅ Queue (${lv.workers || 0} workers)` : "❌ Queue (Redis) not running: see Live"}<br>
        🤖 Model: <b>${esc(st.model || "?")}</b> ${st.model_installed === false ? "⚠️ not installed" : ""} · ${esc(st.server_time || "")}</p>
      <div class="row" style="margin-top:8px"><button class="small" id="suggest">💡 AI: suggest keywords</button>
        <button class="small danger ${run || st.task?.state === "running" ? "" : "hidden"}" id="stopBtn">■ Stop</button></div>
    </details>
    ${S.task.id || st.task?.state === "running" ? `<h2>Server job</h2>
    <p class="muted" id="taskLabel">Idle</p>
    <div class="console" id="log">${esc(S.task.lines.join("\n")) || "No activity yet."}</div>` : ""}`;
  $$("[data-f]").forEach((a) => (a.onclick = () => { S.jobsFilter = a.dataset.f; localStorage.setItem("jb_filter2", S.jobsFilter); }));
  $("#runBtn").onclick = () => queued("/run", {}, "#live");
  if ($("#prepNow")) $("#prepNow").onclick = () => queued("/auto-apply/run", {});
  $("#suggest").onclick = () => queued("/queries/suggest", {}).then((r) => r && toast("The AI is looking at your resume and matches. Its suggestion appears in To-do; nothing changes until you approve."));
  $("#stopBtn").onclick = async () => { try { toast((await post("/stop")).message); views.home(); } catch (e) { toast(e.message, true); } };
  const box = $("#log"); if (box) box.scrollTop = box.scrollHeight;
  updateTaskUI();
  pollTask();
  if (st.unseen_runs) post("/runs/seen").then(() => $("#homeBadge").classList.add("hidden")).catch(() => {});
};

// ---------------- jobs ----------------
const FILTERS = [["scored", "Matched"], ["new", "New"], ["ready", "Ready"], ["applying", "Applying"], ["applied", "Applied"], ["interview", "Interview"],
  ["offer", "Offer"], ["rejected", "Rejected"], ["skipped", "Skipped"], ["all", "All"]];

views.jobs = async () => {
  view.innerHTML = `<div class="row between"><h1>Jobs</h1><div class="row">
      <button class="small primary" id="bulkHr">✉️ Email HR for all</button><button class="small" id="selBtn">${S.select ? "Done" : "☑ Select"}</button><a class="btn small" href="#tailor">+ Paste</a></div></div>
    <div class="row searchbar"><input id="q" type="search" placeholder="🔎 Search title, company, place…" value="${esc(S.jobsQuery || "")}" style="flex:1">
      <select id="sort" style="width:auto">${[["best", "Best match"], ["new", "Newest"], ["chance", "Best chance"]].map(([k, l]) => `<option value="${k}" ${(S.jobsSort || "best") === k ? "selected" : ""}>${l}</option>`).join("")}</select></div>
    <div class="chips">${FILTERS.map(([k, l]) => `<button class="chip ${S.jobsFilter === k ? "on" : ""}" data-f="${k}">${l}</button>`).join("")}</div>
    <div id="list"><p class="muted">Loading…</p></div>
    <div class="selbar ${S.select ? "" : "hidden"}" id="selbar">
      <span id="selN">0 selected</span>
      <button class="small" id="selAll">All</button>
      <button class="small" id="bAnalyse">🧠 Analyse</button>
      <button class="small" id="bTailor">✍️ Tailor</button>
      <button class="small" id="bSkip">⏭ Skip</button>
      <button class="small" id="bMail">✉️ Email HR</button>
      <button class="small primary" id="bApply">📤 Apply</button>
    </div>`;
  $$(".chip").forEach((b) => (b.onclick = () => { S.jobsFilter = b.dataset.f; localStorage.setItem("jb_filter2", S.jobsFilter); views.jobs(); }));
  $("#selBtn").onclick = () => { S.select = S.select ? null : new Set(); views.jobs(); };
  $("#bulkHr").onclick = () => bulkMailSheet([]);
  if ($("#bMail")) $("#bMail").onclick = () => { if (!S.select?.size) { toast("Select some jobs first", true); return; } bulkMailSheet([...S.select]); };
  let jobs = [];
  try { jobs = await api(`/jobs?status=${S.jobsFilter}`); }
  catch (e) { $("#list").innerHTML = `<div class="card">${esc(e.message)}</div>`; return; }
  const all = jobs;
  const q = (S.jobsQuery || "").toLowerCase().trim();
  if (q) jobs = jobs.filter((j) => `${j.title} ${j.company} ${j.location} ${j.source} ${j.summary}`.toLowerCase().includes(q));
  const sorters = { best: (a, b) => (+b.score || 0) - (+a.score || 0), chance: (a, b) => (+b.shortlist_chance || 0) - (+a.shortlist_chance || 0),
    new: (a, b) => String(b.first_seen || "").localeCompare(String(a.first_seen || "")) };
  jobs = [...jobs].sort(sorters[S.jobsSort || "best"] || sorters.best);
  $("#q").oninput = (e) => { S.jobsQuery = e.target.value; clearTimeout(S.qT); S.qT = setTimeout(() => { views.jobs().then(() => { const i = $("#q"); i.focus(); i.setSelectionRange(i.value.length, i.value.length); }); }, 350); };
  $("#sort").onchange = (e) => { S.jobsSort = e.target.value; views.jobs(); };
  if (q && !jobs.length && all.length) { $("#list").innerHTML = `<div class="card muted">No job matches “${esc(q)}” here. Try the <b>All</b> filter.</div>`; return; }
  const empty = { scored: "No matched jobs yet. Tap <b>Find &amp; analyse new jobs</b> on Home.", applying: "Nothing being applied to. Select jobs and tap <b>Apply</b>.",
    new: "No unanalysed jobs. Jobs land here when a search finds more than the AI analyses per run (Settings), or when automatic analysis is off (Permissions)." }[S.jobsFilter] || "Nothing here yet.";
  $("#list").innerHTML = jobs.length ? jobs.map((j) => `
    <a class="card job ${S.select?.has(j.id) ? "picked" : ""}" href="#job/${j.id}" data-id="${j.id}">
      ${S.select ? `<input type="checkbox" class="pick" ${S.select.has(j.id) ? "checked" : ""}>` : ""}
      <div class="score ${scoreCls(+j.score)}">${esc(j.score ?? "–")}</div>
      <div class="info"><div class="t">${esc(j.title)}</div>
        <div class="s">${esc(j.company)} · ${esc(j.location || j.source)}</div>
        ${j.summary ? `<div class="sum">${esc(j.summary)}</div>` : ""}
        <div class="s"><span class="pill ${j.status}">${j.status === "scored" ? "matched" : j.status}</span> ${chance(j.shortlist_chance)}
          ${j.app ? `<span class="pill app">${APP_LABEL[j.app.state] || j.app.state}</span>` : j.apply_method ? `<span class="muted">${METHOD[j.apply_method] || ""}</span>` : ""} ${j.has_files ? "📄" : ""}</div>
        ${j.next_action && !j.app && !["applied", "interview", "offer", "rejected"].includes(j.status) ? `<div class="s next">➜ ${esc(j.next_action)}</div>` : ""}</div>
    </a>`).join("") : `<div class="card muted">${empty}</div>`;
  const upd = () => { $("#selN").textContent = `${S.select?.size || 0} selected`; };
  if (S.select) {
    $$("#list .job").forEach((a) => (a.onclick = (e) => {
      e.preventDefault();
      const id = a.dataset.id;
      S.select.has(id) ? S.select.delete(id) : S.select.add(id);
      a.classList.toggle("picked"); $(".pick", a).checked = S.select.has(id); upd();
    }));
    upd();
    $("#selAll").onclick = () => { jobs.forEach((j) => S.select.add(j.id)); views.jobs(); };
    const need = () => { if (!S.select.size) { toast("Select some jobs first", true); return false; } return true; };
    $("#bApply").onclick = () => need() && applySheet([...S.select], jobs.filter((j) => S.select.has(j.id)));
    $("#bTailor").onclick = async () => { if (!need()) return; const ids = [...S.select]; S.select = null; await queued("/jobs/bulk", { ids, action: "tailor" }, "#live"); };
    $("#bAnalyse").onclick = async () => { if (!need()) return; const ids = [...S.select]; S.select = null; await queued("/jobs/bulk", { ids, action: "analyze" }, "#live"); };
    $("#bSkip").onclick = async () => {
      if (!need() || !confirm(`Mark ${S.select.size} job(s) as skipped?`)) return;
      try { await post("/jobs/bulk", { ids: [...S.select], action: "skip" }); S.select = new Set(); toast("Skipped"); views.jobs(); } catch (e) { toast(e.message, true); }
    };
  }
};

async function bulkMailSheet(ids) {
  let P;
  const load = async (guess) => api(`/bulk-email/plan?ids=${encodeURIComponent(ids.join(","))}&include_guesses=${guess ? "true" : "false"}`);
  try { P = await load(false); } catch (e) { toast(e.message, true); return; }
  const d = sheet(`<h2 style="margin-top:0">✉️ Email HR for ${ids.length ? "the selected jobs" : "all current matches"}</h2><div id="bmBody"></div>`);
  const draw = () => {
    const go = P.items.filter((i) => i.state !== "skip").slice(0, P.max_batch);
    const row = (i) => `<li>${esc(i.title)} <span class="muted">@ ${esc(i.company)}${i.state === "ready" ? ` → <b>${esc(i.to)}</b>${i.confidence === "guess" ? " (guess)" : ""}` : i.state === "lookup" ? " → finds the HR address first" : ` · ${esc(i.why)}`}</span></li>`;
    $("#bmBody", d).innerHTML = `
      ${!P.mail_configured ? `<p style="color:var(--yellow)">Set up your <a href="#mail">email account</a> first.</p>` : ""}
      <p><b>${P.ready}</b> ready · <b>${P.lookup}</b> need an HR lookup first · <span class="muted">${P.skip} skipped</span></p>
      <ul class="mini-list" style="max-height:34vh;overflow:auto">${go.map(row).join("")}${P.items.filter((i) => i.state === "skip").slice(0, 20).map(row).join("")}</ul>
      <div class="card" style="font-size:.85rem">Each email is written from <b>your resume</b> (name, phone, LinkedIn and real experience filled in), with your tailored <b>resume</b> attached.
        Writing takes about 1–3 minutes per job on the laptop (tailoring the resume first if needed).</div>
      <label class="check"><input type="checkbox" id="bmCover" checked><span>Attach the cover letter too</span></label>
      <label class="check"><input type="checkbox" id="bmRef" checked><span>Ask HR to refer me or forward my profile to the hiring manager</span></label>
      <label class="check"><input type="checkbox" id="bmGuess"><span>Also use guessed addresses (careers@ / hr@, not confirmed: may bounce)</span></label>
      <label class="check"><input type="radio" name="bmMode" value="auto" checked><span><b>Send automatically</b> as soon as each email is written</span></label>
      <label class="check"><input type="radio" name="bmMode" value="review"><span>Let me check the drafts first, then <b>Approve &amp; send all</b> in To-do</span></label>
      <p class="muted">Limits: at most ${P.max_per_day} applications sent per day (${P.slots_left} left today; the rest wait in To-do), 20–45 s between emails, never the same address twice in 30 days. Every email is in your Gmail Sent folder and in each job's trace.</p>
      <label class="check consent"><input type="checkbox" id="bmOk"><span>I give JobBot permission to email HR for these ${go.length} job(s) from my Gmail, with the details above.</span></label>
      <div class="row" style="margin-top:12px"><button id="bmNo" style="flex:1">Cancel</button><button class="primary" id="bmGo" style="flex:2" disabled>Start (${go.length})</button></div>`;
    $("#bmGuess", d).onchange = async (e) => { try { P = await load(e.target.checked); draw(); $("#bmGuess", d).checked = e.target.checked; } catch (err) { toast(err.message, true); } };
    $("#bmOk", d).onchange = (e) => ($("#bmGo", d).disabled = !e.target.checked || !go.length || !P.mail_configured);
    $("#bmNo", d).onclick = () => d.remove();
    $("#bmGo", d).onclick = async () => {
      $("#bmGo", d).disabled = true;
      try {
        const r = await post("/bulk-email/start", { ids, consent: true, auto_send: $("input[name=bmMode]:checked", d).value === "auto",
          cover_letter: $("#bmCover", d).checked, ask_referral: $("#bmRef", d).checked, include_guesses: $("#bmGuess", d).checked });
        d.remove(); S.select = null; toast(r.message); refreshStatus(); location.hash = "#live";
      } catch (e) { toast(e.message, true); $("#bmGo", d).disabled = false; }
    };
  };
  draw();
}

async function applySheet(ids, jobs) {
  let set;
  try { set = await api("/settings"); } catch (e) { toast(e.message, true); return; }
  const a = { ...set.applicant_from_resume };
  Object.entries(set.settings.applicant || {}).forEach(([k, v]) => { if (v && (!Array.isArray(v) || v.length)) a[k] = v; });
  const name = a.first_name && a.last_name ? `${a.first_name} ${a.last_name}` : a.full_name;
  const already = jobs.filter((j) => ["applied", "interview", "offer"].includes(j.status));
  const how = (j) => (j.how || {}).method || j.apply_method || "form";   // job detail has .how, the list has apply_method
  const target = (j) => (j.how || {}).target || j.apply_target || "";
  const n = { form: 0, email: 0, manual: 0 };
  jobs.forEach((j) => { if (!already.includes(j)) n[how(j)] = (n[how(j)] || 0) + 1; });
  const d = sheet(`
    <h2 style="margin-top:0">📤 Apply for me</h2>
    <p><b>${ids.length}</b> job(s):</p>
    <ul class="mini-list">${jobs.slice(0, 14).map((j) => `<li>${esc(j.title)} <span class="muted">@ ${esc(j.company)} · ${METHOD[how(j)] || ""}${how(j) === "email" && target(j) ? " to " + esc(target(j)) : ""}</span></li>`).join("")}${jobs.length > 14 ? `<li class="muted">…and ${jobs.length - 14} more</li>` : ""}</ul>
    ${already.length ? `<p class="muted">${already.length} already applied: they will be skipped.</p>` : ""}
    <div class="card" style="font-size:.85rem">
      ${n.form ? `📝 <b>${n.form}</b> by application form: a browser worker opens it and fills it in.<br>` : ""}
      ${n.email ? `✉️ <b>${n.email}</b> by email: the AI writes each email; <b>you read and approve every email</b> before it is sent from your account.<br>` : ""}
      ${n.manual ? `🔒 <b>${n.manual}</b> need your login (LinkedIn, Naukri, Workday…): JobBot skips them and keeps the link for you.<br>` : ""}
      <span class="muted">(Jobs not analysed yet are checked when you tap Apply.)</span>
    </div>
    <p class="muted">Details used:</p>
    <div class="card" style="font-size:.85rem">
      👤 ${esc(name || "?")} · ✉️ ${esc(a.email || "?")} · 📞 ${esc(a.phone || "?")}<br>
      🔗 ${esc(a.linkedin || "no LinkedIn")} ${a.github ? "· " + esc(a.github) : ""}<br>
      📄 tailored resume (PDF) + cover letter${(set.settings.applicant?.answers || []).length ? ` + ${set.settings.applicant.answers.length} saved answer(s)` : ""}
      <br><a href="#settings" id="editProf">Edit apply profile</a> · <a href="#perms" id="editPerm">Permissions</a>
    </div>
    <label class="check"><input type="radio" name="mode" value="review" checked><span>Show me each filled form first; I tap <b>Submit</b> (recommended)</span></label>
    <label class="check"><input type="radio" name="mode" value="auto"><span>Submit forms directly, no review (emails still need your approval)</span></label>
    <p class="muted">Every step is recorded (open the application → <b>Trace</b>). Forms with a CAPTCHA, a login, or questions it can't answer honestly come back to you. At most ${set.settings.apply?.max_per_day ?? 15} submitted per day.</p>
    <label class="check consent"><input type="checkbox" id="consent"><span>I give JobBot permission to apply to these jobs on my behalf with the details above.</span></label>
    <div class="row" style="margin-top:12px"><button id="no" style="flex:1">Cancel</button><button class="primary" id="go" style="flex:2" disabled>Apply to ${ids.length}</button></div>`);
  $("#consent", d).onchange = (e) => ($("#go", d).disabled = !e.target.checked);
  $("#no", d).onclick = () => d.remove();
  $("#editProf", d).onclick = () => d.remove();
  $("#editPerm", d).onclick = () => d.remove();
  $("#go", d).onclick = async () => {
    $("#go", d).disabled = true;
    try {
      const r = await post("/apply", { ids, mode: $("input[name=mode]:checked", d).value, consent: true });
      d.remove(); S.select = null;
      toast(r.message + (r.skipped.length ? ` (${r.skipped.length} skipped)` : ""));
      if (r.manual?.length) sheet(`<h2 style="margin-top:0">🔒 Apply to these yourself</h2><p class="muted">They need your login, so JobBot doesn't touch them.</p>
        ${r.manual.map((m) => `<p><b>${esc(m.title)}</b><br><span class="muted">${esc(m.why)}</span><br>${ext(m.url, "Open ↗")}</p>`).join("")}`);
      refreshStatus(); location.hash = "#live";
    } catch (e) { toast(e.message, true); $("#go", d).disabled = false; }
  };
}

views.job = async (id) => {
  view.innerHTML = `<p class="muted">Loading…</p>`;
  let j;
  try { j = await api(`/jobs/${id}`); } catch (e) { view.innerHTML = `<div class="card">${esc(e.message)}</div>`; return; }
  const a = j.analysis || {}, fc = j.fact_check || {}, ap = j.app;
  const statusBtns = ["applied", "interview", "offer", "rejected", "skipped"].map((s) =>
    `<button class="small ${j.status === s ? "primary" : ""}" data-s="${s}">${{ applied: "✅ Applied", interview: "🎤 Interview", offer: "🎉 Offer", rejected: "✖ Rejected", skipped: "⏭ Skip" }[s]}</button>`).join("");
  const fb = (kind) => `<div class="row" style="margin-top:8px">
      <button class="small" data-fb="${kind}" data-r="up">👍</button><button class="small" data-fb="${kind}" data-r="down">👎</button>
      <input class="small" style="flex:1;min-width:120px" placeholder="What should improve? (teaches the bot)" data-fbc="${kind}"></div>`;
  const em = ap?.email;
  const appCard = ap && ap.state !== "cancelled" ? `
    <div class="card ${["review", "needs_you", "email_review", "failed"].includes(ap.state) ? "alert" : ""}">
      <div class="row between"><b>Application ${METHOD[ap.method] ? "· " + METHOD[ap.method] : ""}</b><span class="pill app">${APP_LABEL[ap.state] || ap.state}</span></div>
      <p class="muted" style="margin:6px 0">${ap.ats ? `Form: ${esc(ap.ats)} · ` : ""}permission given by you ${ago(ap.approved_at)} (#${esc(ap.approval_id ?? "?")}) · ${ap.method === "email" ? "you approve the email" : ap.mode === "review" ? "check first" : "direct submit"} ·
        <a href="#trace/${ap.id}">📜 ${ap.steps || 0} step(s): full trace</a></p>
      ${ap.error ? `<p>${esc(ap.error)}</p>` : ""}
      ${em ? `<p>✉️ Email to <b>${esc(em.to_addr)}</b>: “${esc(em.subject)}” <span class="pill app">${esc(em.state)}</span></p>` : ""}
      ${ap.missing?.length ? `<p><b>Answer these and JobBot fills the form again:</b></p>
        ${ap.missing.map((m, i) => `<label>${esc(m)}</label><input data-ans="${i}" placeholder="Your answer">`).join("")}
        <label class="check"><input type="checkbox" id="ansSave" checked><span>Remember these answers for future applications</span></label>
        <button class="ok" style="width:100%;margin-top:6px" id="ansGo">💾 Save answers &amp; fill again</button>` : ""}
      ${ap.filled?.length ? `<details><summary class="muted">${ap.filled.length} field(s) filled (and where each answer came from)</summary><ul class="mini-list">${ap.filled.map(([k, v, src]) => `<li><b>${esc(k)}</b>: ${esc(String(v).slice(0, 160))} <span class="muted">· ${esc(src || "")}</span></li>`).join("")}</ul></details>` : ""}
      ${ap.has_shot ? `<a href="#" data-dl="/apps/${ap.id}/screenshot" data-open="1"><img class="shot" data-auth-src="/apps/${ap.id}/screenshot?t=${Date.now()}" alt="filled form"></a>` : ""}
      <div class="row" style="margin-top:8px">
        ${ap.state === "review" ? `<button class="primary" style="flex:2" data-app="submit">✅ Submit application</button>` : ""}
        ${ap.state === "email_review" && em ? `<a class="btn primary" style="flex:2" href="#email/${em.id}">✉️ Read &amp; approve the email</a>` : ""}
        ${["needs_you", "failed"].includes(ap.state) ? ext(ap.apply_url, "Open form ↗", "btn primary", "flex:2") : ""}
        ${["needs_you", "failed"].includes(ap.state) || (ap.method === "email" && ap.state === "email_review") ? `<button style="flex:1" data-app="retry">↻ ${ap.method === "email" ? "New draft" : "Retry"}</button>` : ""}
        ${!["submitted"].includes(ap.state) ? `<button class="danger" style="flex:1" data-app="cancel">Cancel</button>` : ""}
      </div>
    </div>` : "";
  const howCard = !ap || ap.state === "cancelled" ? (j.next_action || j.how?.action) && !["applied", "interview", "offer", "rejected"].includes(j.status)
    ? `<div class="card"><b>➜ Next step</b><p style="margin:6px 0 0">${esc(j.next_action || j.how.action)}</p>${j.how?.how ? `<p class="muted" style="margin:4px 0 0">The posting says: ${esc(j.how.how)}</p>` : ""}</div>` : "" : "";
  const taskList = (j.tasks || []).length ? `<details class="card"><summary><b>⚙️ Background tasks for this job (${j.tasks.length})</b></summary>
      ${j.tasks.map((t) => `<a class="trow" href="#task/${t.id}">${T_ICO[t.state] || "•"} ${esc(t.label)} <span class="muted">${esc(ago(t.created))}</span></a>`).join("")}</details>` : "";
  view.innerHTML = `
    <a href="#jobs" class="muted" style="text-decoration:none">‹ Jobs</a>
    <div class="row" style="margin-top:8px;align-items:flex-start">
      <div class="score ${scoreCls(+j.score)}">${esc(j.score ?? "–")}</div>
      <div style="flex:1;min-width:0"><h1 style="margin:0">${esc(j.title)}</h1>
        <div class="muted">${esc(j.company)} · ${esc(j.location || j.source)} · <span class="pill ${j.status}">${j.status === "scored" ? "matched" : j.status}</span></div></div>
    </div>
    <div class="card" style="margin-top:12px">
      <p>${esc(j.summary || a.summary || a.reason || "No analysis yet.")}</p>
      ${j.shortlist_chance !== null && j.shortlist_chance !== undefined ? `<p>${chance(j.shortlist_chance)} <span class="muted">${esc(a.chance_reason || "")}</span></p>` : ""}
      ${j.years_required ? `<p class="muted">Asks for ${j.years_required}+ years of experience.</p>` : ""}
      ${a.matching_skills?.length ? `<div>${a.matching_skills.map((s) => `<span class="tag">${esc(s)}</span>`).join("")}</div>` : ""}
      ${a.missing_skills?.length ? `<div style="margin-top:6px"><span class="muted">Missing:</span> ${a.missing_skills.map((s) => `<span class="tag miss">${esc(s)}</span>`).join("")}</div>` : ""}
      ${fc.fabricated_claims?.length ? `<p style="color:var(--yellow);margin-top:10px">⚠️ Fact-check flagged: ${esc(fc.fabricated_claims.join("; "))}. Read the resume before sending.</p>` : ""}
      ${fb("score")}
    </div>
    ${a.resume_changes?.length ? `<div class="card"><h3 style="margin-top:0">✏️ Resume changes for this job</h3><ul class="mini-list">${a.resume_changes.map((s) => `<li>${esc(s)}</li>`).join("")}</ul>
      <p class="muted">${j.has_files ? "The tailored resume below already applies these." : "Tap <b>Tailor</b> and the bot makes these changes for you."}</p></div>` : ""}
    ${a.skills_to_learn?.length ? `<div class="card"><h3 style="margin-top:0">📚 Skills to learn for jobs like this</h3>${a.skills_to_learn.map((s) => `<span class="tag">${esc(s)}</span>`).join("")} <a href="#skills" class="small">study plan ›</a></div>` : ""}
    ${appCard}${howCard}
    <div id="outreach"></div>
    <div class="row">
      ${ext(j.url, "Open posting ↗", "btn", "flex:1")}
      ${!["applied", "interview", "offer"].includes(j.status) && !(ap && ["queued", "filling", "review", "submit", "submitting", "drafting", "email_review", "sending", "needs_you"].includes(ap.state)) && j.how?.method !== "manual" ? `<button class="primary" style="flex:1" id="applyOne">📤 Apply for me</button>` : ""}
      ${j.how?.method === "manual" && !["applied", "interview", "offer", "rejected"].includes(j.status) ? `<button class="ok" style="flex:1" id="iApplied">✅ I applied</button>` : ""}
      <button style="flex:1" id="tailor">✍️ ${j.has_files ? "Re-tailor" : "Tailor"}</button>
      <button style="flex:1" id="reanalyse">🧠 ${j.analysis && Object.keys(j.analysis).length ? "Re-analyse" : "Analyse"}</button>
    </div>
    ${taskList}
    ${j.has_files ? `<div class="row" style="margin-top:8px">
      ${dlBtn(`/jobs/${id}/resume.pdf`, "⬇ Resume PDF", "Resume.pdf")}
      ${dlBtn(`/jobs/${id}/resume.docx`, "⬇ .docx", "Resume.docx")}
      <button style="flex:1" id="copyCover">📋 Cover letter</button></div>` : ""}
    <h2>Status</h2>
    <div class="row">${statusBtns}</div>
    <input id="note" placeholder="Note (e.g. interview on Monday)" value="${esc(j.note || "")}" style="margin-top:8px">
    ${j.has_files ? `
    <div class="seg"><button class="on" data-t="resume">Resume</button><button data-t="cover">Cover letter</button><button data-t="jd">Job</button><button data-t="hist">History</button></div>
    <div id="tab-resume">
      <div class="doc" id="resumeView">${md(j.resume)}</div>
      <textarea id="resumeEdit" class="hidden" style="min-height:420px">${esc(j.resume)}</textarea>
      <div class="row" style="margin-top:8px"><button class="small" id="editResume">✏️ Edit</button><button class="small ok hidden" id="saveResume">💾 Save (bot learns from it)</button></div>
      ${fb("resume")}
    </div>
    <div id="tab-cover" class="hidden">
      <div class="letter" id="coverView">${esc(j.cover)}</div>
      <textarea id="coverEdit" class="hidden" style="min-height:360px">${esc(j.cover)}</textarea>
      <div class="row" style="margin-top:8px"><button class="small" id="editCover">✏️ Edit</button><button class="small ok hidden" id="saveCover">💾 Save (bot learns from it)</button>
        ${dlBtn(`/jobs/${id}/cover.txt`, "⬇ .txt", "Cover_letter.txt", "btn small")}</div>
      ${fb("cover")}
    </div>
    <div id="tab-jd" class="hidden"><div class="letter">${esc(j.description || "No description saved.")}</div></div>` :
    `<div class="seg"><button class="on" data-t="jd">Job description</button><button data-t="hist">History</button></div>
     <div id="tab-jd"><div class="letter">${esc(j.description || "No description saved.")}</div></div>`}
    <div id="tab-hist" class="hidden"><div class="card">${(j.events || []).map((e) => `<div class="ev"><span class="muted">${esc(e.ts.slice(5, 16))}</span> <b>${esc(e.event)}</b> ${esc(e.detail || "")}</div>`).join("") || "<p class='muted'>No history.</p>"}</div></div>`;

  $$("[data-s]").forEach((b) => (b.onclick = async () => {
    try { await put(`/jobs/${id}/status`, { status: b.dataset.s, note: $("#note").value }); toast(`Marked ${b.dataset.s}`); views.job(id); refreshStatus(); }
    catch (e) { toast(e.message, true); }
  }));
  $$("[data-fb]").forEach((b) => (b.onclick = async () => {
    const kind = b.dataset.fb, c = $(`[data-fbc="${kind}"]`);
    try { await post(`/jobs/${id}/feedback`, { kind, rating: b.dataset.r, comment: c.value }); c.value = ""; toast("Thanks! The bot will learn from this."); refreshStatus(); }
    catch (e) { toast(e.message, true); }
  }));
  $$("[data-app]").forEach((b) => (b.onclick = async () => {
    const act = b.dataset.app;
    if (act === "submit" && !confirm(`Submit your application to ${j.company} now?\n\nThis records your permission and a browser worker submits the form (see Live).`)) return;
    if (act === "cancel" && !confirm("Cancel this application? Nothing more is done for it.")) return;
    try {
      await post(`/apps/${ap.id}/${act}`);
      toast({ submit: "Permission recorded: submitting now (see Live)", retry: "Queued again (see Live)", cancel: "Cancelled" }[act] || "Done");
      views.job(id); refreshStatus();
    } catch (e) { toast(e.message, true); }
  }));
  $$(".seg button").forEach((b) => (b.onclick = () => {
    $$(".seg button").forEach((x) => x.classList.toggle("on", x === b));
    ["resume", "cover", "jd", "hist"].forEach((t) => $(`#tab-${t}`)?.classList.toggle("hidden", t !== b.dataset.t));
  }));
  const editor = (name, file, viewFn) => {
    const edit = $(`#edit${name}`), save = $(`#save${name}`);
    if (!edit) return;
    edit.onclick = () => { $(`#${file}View`).classList.toggle("hidden"); $(`#${file}Edit`).classList.toggle("hidden"); save.classList.toggle("hidden"); };
    save.onclick = async () => {
      const text = $(`#${file}Edit`).value;
      try {
        const r = await put(`/jobs/${id}/${file}`, { text });
        $(`#${file}View`).innerHTML = viewFn(text);
        edit.click();
        toast(r.changed ? "Saved. Edit recorded for learning." : "No changes");
        refreshStatus();
      } catch (e) { toast(e.message, true); }
    };
  };
  editor("Resume", "resume", md);
  editor("Cover", "cover", esc);
  if ($("#ansGo")) $("#ansGo").onclick = async () => {
    const answers = {};
    $$("[data-ans]").forEach((i) => { if (i.value.trim()) answers[ap.missing[+i.dataset.ans]] = i.value.trim(); });
    if (!Object.keys(answers).length) { toast("Type at least one answer", true); return; }
    try { await post(`/apps/${ap.id}/answers`, { answers, save: $("#ansSave").checked }); toast("Saved: a browser worker fills the form again (see Live)"); views.job(id); refreshStatus(); }
    catch (e) { toast(e.message, true); }
  };
  if ($("#copyCover")) $("#copyCover").onclick = () => copy($("#coverEdit").value);
  if ($("#applyOne")) $("#applyOne").onclick = () => applySheet([id], [j]);
  if ($("#iApplied")) $("#iApplied").onclick = async () => {
    try { await put(`/jobs/${id}/status`, { status: "applied", note: $("#note").value || "Applied myself" }); toast("Marked applied 🎉 Ask someone there for a referral below"); views.job(id); refreshStatus(); }
    catch (e) { toast(e.message, true); }
  };
  $("#tailor").onclick = () => queued(`/jobs/${id}/tailor`, {}, "task");
  $("#reanalyse").onclick = () => queued(`/jobs/${id}/analyze`, {}, "task");
  loadOutreach(id, j);
  updateTaskUI();
};

views.tailor = () => {
  view.innerHTML = `
    <a href="#jobs" class="muted" style="text-decoration:none">‹ Jobs</a>
    <h1>Paste a job</h1>
    <p class="muted">Found a job on LinkedIn, Naukri or a company site? Paste it here; your laptop analyses it and tailors your resume.</p>
    <label>Job title</label><input id="t" placeholder="e.g. Backend Developer (Node.js)">
    <label>Company</label><input id="c" placeholder="e.g. Acme">
    <label>Job link (optional, needed for "Apply for me")</label><input id="u" placeholder="https://…" inputmode="url">
    <label>Full job description</label><textarea id="d" style="min-height:260px" placeholder="Paste the whole description here"></textarea>
    <p></p><button class="primary big" id="go">✍️ Analyse &amp; tailor</button>`;
  $("#go").onclick = () => queued("/tailor", { title: $("#t").value || "Target role", company: $("#c").value || "Company", url: $("#u").value, description: $("#d").value }, "task");
};

// ---------------- skills ----------------
views.skills = async () => {
  const days = +(localStorage.getItem("jb_skill_days") || 7);
  view.innerHTML = `<p class="muted">Loading…</p>`;
  let s;
  try { s = await api(`/skills?days=${days}`); } catch (e) { view.innerHTML = `<div class="card">${esc(e.message)}</div>`; return; }
  const rep = s.report, plan = rep?.plan || {}, max = Math.max(1, ...s.live.map((x) => x.jobs));
  view.innerHTML = `
    <div class="row between"><h1>Skills to study</h1>
      <select id="days" style="width:auto">${[7, 30].map((d) => `<option value="${d}" ${d === days ? "selected" : ""}>last ${d} days</option>`).join("")}</select></div>
    ${rep ? `<div class="card"><p><b>${esc(plan.headline || "")}</b></p><p class="muted">Study plan from ${rep.jobs} job(s) · ${esc(rep.created)}</p></div>
      ${(plan.plan || []).map((p, i) => `<div class="card"><div class="row between"><h3 style="margin:0">${i + 1}. ${esc(p.skill)}</h3><span class="pill ready">~${p.hours} h</span></div>
        <p style="margin-top:6px">${esc(p.why)}</p><p><b>Start with:</b> ${esc(p.start_with)}</p><p><b>Project idea:</b> ${esc(p.project_idea)}</p></div>`).join("")}`
      : `<div class="card muted">No study plan yet. It's made automatically once a day after a search, or tap the button below.</div>`}
    <button class="primary big" id="refresh">🔄 Make a new study plan</button>
    <h2>Most requested skills you don't list (${s.jobs} job(s))</h2>
    ${s.live.length ? s.live.map((x) => `<div class="card skill"><div class="row between"><b>${esc(x.skill)}</b><span class="muted">${x.jobs} job(s)</span></div>
      <div class="bar"><i style="width:${Math.round((100 * x.jobs) / max)}%"></i></div><p class="muted" style="margin:4px 0 0">${esc(x.examples.join(" · "))}</p></div>`).join("")
      : `<p class="muted">Run a job search first.</p>`}`;
  $("#days").onchange = (e) => { localStorage.setItem("jb_skill_days", e.target.value); views.skills(); };
  $("#refresh").onclick = () => queued(`/skills/refresh?days=${days}`, {}, "task");
};

// ---------------- AI terminal (chat with Ollama) ----------------
views.chat = async () => {
  const st = await ensureStatus();
  const models = st.models || [];
  if (!S.chatModel || !models.includes(S.chatModel)) S.chatModel = st.model || models[0] || "";
  view.innerHTML = `
    <div class="term">
      <div class="bar">
        <select id="model">${models.map((m) => `<option ${m === S.chatModel ? "selected" : ""}>${esc(m)}</option>`).join("")}</select>
        <label class="check" style="margin:0;white-space:nowrap"><input type="checkbox" id="useResume" ${S.chatResume ? "checked" : ""}> resume</label>
        <button class="small" id="clear">Clear</button>
      </div>
      <div class="out" id="out"></div>
      <form id="f"><textarea id="msg" placeholder="Message your model…  (/help)" enterkeyhint="send"></textarea>
        <button class="primary" id="send">➤</button></form>
    </div>`;
  const out = $("#out");
  const line = (cls, prefix, text) => {
    const d = document.createElement("div");
    d.className = cls;
    d.textContent = (prefix ? prefix + " " : "") + text;
    out.appendChild(d);
    out.scrollTop = out.scrollHeight;
    return d;
  };
  const redraw = () => {
    out.innerHTML = "";
    line("sys", "", `JobBot AI terminal · model: ${S.chatModel} · runs on your laptop`);
    S.chat.forEach((m) => line(m.role === "user" ? "u" : "a", m.role === "user" ? "you ›" : "ai  ›", m.content));
  };
  redraw();
  const save = () => { S.chat = S.chat.slice(-40); localStorage.setItem("jb_chat", JSON.stringify(S.chat)); };
  $("#model").onchange = (e) => { S.chatModel = e.target.value; localStorage.setItem("jb_chat_model", S.chatModel); line("sys", "", `model → ${S.chatModel}`); };
  $("#useResume").onchange = (e) => { S.chatResume = e.target.checked; localStorage.setItem("jb_chat_resume", S.chatResume ? "1" : "0"); };
  $("#clear").onclick = () => { S.chat = []; save(); redraw(); };
  const msg = $("#msg");
  msg.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey && window.innerWidth > 700) { e.preventDefault(); $("#f").requestSubmit(); } });
  $("#f").onsubmit = async (e) => {
    e.preventDefault();
    const text = msg.value.trim();
    if (!text || S.chatBusy) return;
    msg.value = "";
    if (text === "/help") { line("sys", "", "/clear  clear history\n/model <name>  switch model\n/models  list models\nTick 'resume' to give the model your resume as context.\nFor shell commands on the laptop use the Code tab."); return; }
    if (text === "/clear") { $("#clear").click(); return; }
    if (text === "/models") { line("sys", "", models.join("\n")); return; }
    if (text.startsWith("/model ")) {
      const m = text.slice(7).trim();
      if (models.includes(m)) { $("#model").value = m; $("#model").onchange({ target: { value: m } }); } else line("err", "", `unknown model: ${m}`);
      return;
    }
    S.chat.push({ role: "user", content: text });
    line("u", "you ›", text);
    const d = line("a cursor", "ai  ›", "");
    S.chatBusy = true;
    let reply = "";
    try {
      const r = await fetch("/api/chat", {
        method: "POST",
        headers: { Authorization: "Bearer " + S.token, "Content-Type": "application/json" },
        body: JSON.stringify({ messages: S.chat, model: S.chatModel, use_resume: S.chatResume }),
      });
      if (!r.ok) { let m = r.statusText; try { m = (await r.json()).detail || m; } catch {} throw new Error(m); }
      const reader = r.body.getReader(), dec = new TextDecoder();
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        reply += dec.decode(value, { stream: true });
        d.textContent = "ai  › " + reply;
        out.scrollTop = out.scrollHeight;
      }
    } catch (err) {
      reply += `\n[error] ${err.message}`;
      d.textContent = "ai  › " + reply;
      d.classList.add("err");
    }
    d.classList.remove("cursor");
    S.chat.push({ role: "assistant", content: reply });
    save();
    S.chatBusy = false;
  };
};

// ---------------- Code tab: files, editor, shell ----------------
let cmReady = null;
function loadCodeMirror() {
  if (cmReady) return cmReady;
  const base = "/vendor/codemirror/";
  ["codemirror.css", "theme/material-darker.css"].forEach((h) => {
    const l = document.createElement("link"); l.rel = "stylesheet"; l.href = base + h; document.head.appendChild(l);
  });
  const js = ["codemirror.js", "mode/xml.js", "mode/javascript.js", "mode/css.js", "mode/htmlmixed.js", "mode/python.js", "mode/yaml.js",
    "mode/markdown.js", "mode/shell.js", "mode/powershell.js", "mode/sql.js", "addon/matchbrackets.js", "addon/closebrackets.js",
    "addon/active-line.js", "addon/searchcursor.js"];
  cmReady = js.reduce((p, s) => p.then(() => new Promise((ok, bad) => {
    const e = document.createElement("script"); e.src = base + s; e.onload = ok; e.onerror = bad; document.head.appendChild(e);
  })), Promise.resolve());
  return cmReady;
}
const modeFor = (p) => ({ py: "python", js: "javascript", mjs: "javascript", json: { name: "javascript", json: true }, ts: "text/typescript",
  css: "css", html: "htmlmixed", yaml: "yaml", yml: "yaml", md: "markdown", sh: "shell", ps1: "powershell", sql: "sql" }[p.split(".").pop().toLowerCase()] || null);
const fsize = (n) => (n > 1048576 ? (n / 1048576).toFixed(1) + " MB" : n > 1024 ? Math.round(n / 1024) + " KB" : n + " B");

views.code = async (sub) => {
  const tab = sub === "shell" ? "shell" : "files";
  view.innerHTML = `
    <div class="seg" style="margin-top:0"><button class="${tab === "files" ? "on" : ""}" data-go="#code">📁 Files</button><button class="${tab === "shell" ? "on" : ""}" data-go="#code/shell">⌨️ Shell</button></div>
    <div id="codeBody"><p class="muted">Loading…</p></div>`;
  $$("[data-go]").forEach((b) => (b.onclick = () => (location.hash = b.dataset.go)));
  return tab === "shell" ? codeShell() : codeFiles();
};

async function codeFiles() {
  const box = $("#codeBody");
  let t;
  try { t = await api(`/ide/tree?path=${encodeURIComponent(S.code.dir)}`); }
  catch (e) {
    if (S.code.dir) { S.code.dir = ""; localStorage.setItem("jb_code_dir", ""); return codeFiles(); }
    box.innerHTML = `<div class="card">${esc(e.message)}</div>`; return;
  }
  const parts = t.path ? t.path.split("/") : [];
  box.innerHTML = `
    <div class="row between"><div class="crumbs"><a href="#code" data-dir="">${esc(t.root)}</a>${parts.map((p, i) => ` / <a href="#code" data-dir="${esc(parts.slice(0, i + 1).join("/"))}">${esc(p)}</a>`).join("")}</div>
      <div class="row"><button class="small" id="nf">+ File</button><button class="small" id="nd">+ Folder</button></div></div>
    <div class="card files">${t.items.map((i) => `<div class="frow" data-path="${esc(i.path)}" data-dir="${i.dir ? 1 : 0}">
        <span class="fname">${i.dir ? "📁" : "📄"} ${esc(i.name)}</span><span class="muted">${i.dir ? "" : fsize(i.size)}</span><button class="small more" data-more="${esc(i.path)}">⋯</button></div>`).join("") || "<p class='muted'>Empty folder</p>"}</div>
    <p class="muted">Edits save straight to the laptop. Use the Shell tab for git (status / commit / push) and to restart the server after changing its code.</p>`;
  $$("[data-dir]", box).forEach((a) => a.tagName === "A" && (a.onclick = (e) => { e.preventDefault(); S.code.dir = a.dataset.dir; localStorage.setItem("jb_code_dir", S.code.dir); codeFiles(); }));
  $$(".frow", box).forEach((r) => (r.onclick = (e) => {
    if (e.target.dataset.more) return;
    if (r.dataset.dir === "1") { S.code.dir = r.dataset.path; localStorage.setItem("jb_code_dir", S.code.dir); codeFiles(); }
    else location.hash = "#edit/" + encodeURIComponent(r.dataset.path);
  }));
  $$("[data-more]", box).forEach((b) => (b.onclick = async () => {
    const p = b.dataset.more;
    const act = prompt(`${p}\n\nType: r = rename, d = delete`);
    try {
      if (act === "r") { const to = prompt("New path", p); if (to && to !== p) { await post("/ide/rename", { path: p, to }); codeFiles(); } }
      else if (act === "d" && confirm(`Delete ${p}? This can't be undone.`)) { await del(`/ide/file?path=${encodeURIComponent(p)}`); toast("Deleted"); codeFiles(); }
    } catch (e) { toast(e.message, true); }
  }));
  const mk = async (dir) => {
    const name = prompt(dir ? "New folder name" : "New file name (e.g. notes.md)");
    if (!name) return;
    const path = (S.code.dir ? S.code.dir + "/" : "") + name;
    try { await post("/ide/new", { path, dir }); dir ? codeFiles() : (location.hash = "#edit/" + encodeURIComponent(path)); } catch (e) { toast(e.message, true); }
  };
  $("#nf").onclick = () => mk(false);
  $("#nd").onclick = () => mk(true);
}

views.edit = async (encPath) => {
  const path = decodeURIComponent(encPath || "");
  view.innerHTML = `<p class="muted">Opening ${esc(path)}…</p>`;
  let f;
  try { [f] = await Promise.all([api(`/ide/file?path=${encodeURIComponent(path)}`), loadCodeMirror()]); }
  catch (e) { view.innerHTML = `<a href="#code" class="muted">‹ Files</a><div class="card">${esc(e.message)}</div>`; return; }
  view.innerHTML = `
    <div class="edbar"><a href="#code" class="btn small" id="back">‹</a><span class="epath">${esc(path)}</span>
      <span class="dirty hidden" id="dirty">●</span>
      ${path.endsWith(".py") ? `<button class="small" id="runPy">▶ Run</button>` : ""}
      <button class="small ok" id="save">💾 Save</button></div>
    <div id="ed" class="editor"></div>`;
  const cm = window.CodeMirror($("#ed"), { value: f.text, mode: modeFor(path), theme: "material-darker", lineNumbers: true, indentUnit: 4,
    tabSize: 4, matchBrackets: true, autoCloseBrackets: true, styleActiveLine: true, lineWrapping: false, inputStyle: "contenteditable", spellcheck: false, autocorrect: false, autocapitalize: false });
  let saved = f.text;
  cm.on("change", () => $("#dirty").classList.toggle("hidden", cm.getValue() === saved));
  const save = async () => {
    try { await put("/ide/file", { path, text: cm.getValue() }); saved = cm.getValue(); $("#dirty").classList.add("hidden"); toast("Saved on the laptop"); return true; }
    catch (e) { toast(e.message, true); return false; }
  };
  $("#save").onclick = save;
  cm.setOption("extraKeys", { "Ctrl-S": save, "Cmd-S": save });
  $("#back").onclick = (e) => { if (cm.getValue() !== saved && !confirm("Leave without saving?")) e.preventDefault(); };
  if ($("#runPy")) $("#runPy").onclick = async () => { if (cm.getValue() !== saved && !(await save())) return; runCommand(`python "${path}"`); location.hash = "#code/shell"; };
  setTimeout(() => cm.refresh(), 50);
};

async function runCommand(cmd) {
  try {
    const r = await post("/ide/exec", { cmd, shell: S.code.shell });
    S.code.job = r.id; S.code.out = `$ ${cmd}\n`; S.code.since = 0;
    S.code.history = [cmd, ...S.code.history.filter((c) => c !== cmd)].slice(0, 15);
    localStorage.setItem("jb_cmds", JSON.stringify(S.code.history));
    pollShell();
  } catch (e) { toast(e.message, true); }
}
async function pollShell() {
  const id = S.code.job;
  if (!id) return;
  try {
    const r = await api(`/ide/exec/${id}?since=${S.code.since}`);
    S.code.out += r.out; S.code.since = r.total;
    if (r.done) { S.code.out += `\n[exit ${r.code} · ${r.seconds}s]\n`; S.code.job = null; }
  } catch (e) { S.code.out += `\n[${e.message}]\n`; S.code.job = null; }
  const o = $("#shout");
  if (o) { o.textContent = S.code.out; o.scrollTop = o.scrollHeight; }
  const k = $("#kill"); if (k) k.classList.toggle("hidden", !S.code.job);
  if (S.code.job) setTimeout(pollShell, 800);
}

function codeShell() {
  const quick = ["git status", "git pull", "git log --oneline -8", "git diff --stat", "python main.py status", "pip list"];
  $("#codeBody").innerHTML = `
    <div class="row"><select id="shell" style="width:auto">${["powershell", "bash", "cmd"].map((s) => `<option ${s === S.code.shell ? "selected" : ""}>${s}</option>`).join("")}</select>
      <button class="small danger hidden" id="kill">■ Stop</button><span style="flex:1"></span><button class="small" id="restart">↻ Restart server</button></div>
    <div class="console shell" id="shout">${esc(S.code.out || "Commands run on your laptop, in the project folder.\n")}</div>
    <form id="sf" class="row" style="margin-top:8px"><input id="cmd" placeholder="command, e.g. git status" autocomplete="off" autocapitalize="off" spellcheck="false" style="flex:1">
      <button class="primary">Run</button></form>
    <div class="chips" style="margin-top:8px">${[...new Set([...S.code.history, ...quick])].slice(0, 14).map((c) => `<button class="chip" data-cmd="${esc(c)}">${esc(c)}</button>`).join("")}</div>
    <p class="muted">No interactive programs (no prompts). For a commit: <code>git add -A; git commit -m "msg"; git push</code></p>`;
  $("#shell").onchange = (e) => { S.code.shell = e.target.value; localStorage.setItem("jb_shell", S.code.shell); };
  $("#sf").onsubmit = (e) => { e.preventDefault(); const c = $("#cmd").value.trim(); if (c) { $("#cmd").value = ""; runCommand(c); } };
  $$("[data-cmd]").forEach((b) => (b.onclick = () => runCommand(b.dataset.cmd)));
  $("#kill").onclick = () => S.code.job && post(`/ide/exec/${S.code.job}/kill`).catch(() => {});
  $("#restart").onclick = async () => {
    if (!confirm("Restart the JobBot server? Running tasks stop.")) return;
    try { toast((await post("/ide/restart")).message); } catch (e) { toast(e.message, true); }
    setTimeout(() => { refreshStatus(); }, 6000);
  };
  const o = $("#shout"); o.scrollTop = o.scrollHeight;
  if (S.code.job) pollShell();
}

// ---------------- More ----------------
views.more = async () => {
  const st = await ensureStatus();
  const item = (href, ico, title, sub, badge = "") => `<a class="card row between link" href="${href}"><span>${ico} <b>${title}</b><br><span class="muted">${sub}</span></span><span>${badge} ›</span></a>`;
  view.innerHTML = `<h1>More</h1>
    <h2>Your job search</h2>
    ${item("#mails", "📬", "Job emails", "Alerts, recruiter mails, replies and interviews from your inbox")}
    ${item("#skills", "📚", "Skills to study", st.skills_headline ? esc(st.skills_headline).slice(0, 80) : "What the jobs ask for that your resume doesn't list")}
    ${item("#history", "🕘", "History", "Every search, its tasks and its log")}
    <h2>Safety &amp; accounts</h2>
    ${item("#perms", "🛡", "Permissions", "What JobBot may do by itself (auto-search, auto-apply…) and every decision you made")}
    ${item("#security", "🔒", "Security & privacy", "Connection, devices, access key, encrypted passwords")}
    ${item("#mail", "✉️", "Email account", "Your Gmail: send applications, read job emails, follow-ups")}
    ${item("#settings", "⚙️", "Settings", "Resume, apply profile, job search, matching, AI model")}
    <h2>Laptop &amp; AI</h2>
    ${item("#live", "📡", "Live", "What the laptop is doing right now")}
    ${item("#chat", "💬", "AI chat", "Talk to your local model")}
    ${st.ide ? item("#code", "🧑‍💻", "Code", "Edit the project and run commands on the laptop") : ""}
    ${item("#learn", "🧠", "Learning", "Lessons from your feedback, your approval needed", st.learning?.pending ? `<span class="pill pending">${st.learning.pending}</span>` : "")}
    ${item("#calls", "🤖", "AI calls", "Every prompt sent to Ollama and its answer")}
    ${item("#mini", "🏋️", "My mini model", "Train jobbot-mini on this laptop")}
    ${item("#dbsetup", "🗄", "Database", st.db?.ok ? "MySQL connected" : "Set up MySQL")}`;
};

// ---------------- security & privacy ----------------
views.security = async () => {
  let s;
  try { s = await api("/security"); } catch (e) { view.innerHTML = `<div class="card">${esc(e.message)}</div>`; return; }
  const ok = (b) => (b ? "✅" : "⚠️");
  const sec = (k, v) => `<div class="row between"><span>${k}</span><span class="pill ${v === "encrypted" ? "approved" : v === "none" ? "disabled" : "rejected"}">${v === "encrypted" ? "encrypted" : v === "none" ? "not saved" : "plain text"}</span></div>`;
  view.innerHTML = `
    <a href="#more" class="muted" style="text-decoration:none">‹ More</a>
    <h1>🔒 Security &amp; privacy</h1>
    <div class="card ${s.you.net === "lan" || s.you.net === "public" ? "alert" : ""}">
      <b>${ok(["local", "tailnet"].includes(s.you.net))} This device is connected through ${esc(s.you.label)}</b>
      <p class="muted" style="margin:4px 0 0">${esc(s.you.via)}${s.you.net === "lan" ? " · Anyone on this Wi-Fi could read the traffic: use the Tailscale address instead." : ""}</p></div>
    <h2>Who can reach JobBot</h2>
    <div class="card">
      <p style="margin:0 0 6px">✅ This laptop and your Tailscale devices (encrypted)</p>
      <label class="check perm-row"><span style="flex:1"><b>Allow plain Wi-Fi</b><br><span class="muted">Not encrypted: others on the same network could read your access key and data. Keep off.</span></span>
        <input type="checkbox" class="switch" id="wifi" ${s.allow_wifi ? "checked" : ""}></label>
      <p class="muted" style="margin:8px 0 0">${s.allow_internet ? "⚠️ Internet access (allow_internet) is ON in config.yaml." : "🚫 The internet (Funnel, tunnels): always refused."}</p></div>
    <h2>Your access key</h2>
    <div class="card"><p class="muted" style="margin-top:0">It opens your JobBot. If a device was lost or you shared the key, make a new one: every other device is logged out.</p>
      <button class="danger" id="newKey" style="width:100%">🔑 New key: log out all other devices</button>
      <p class="muted" style="margin:8px 0 0">${s.logins.failed_total ? `${s.logins.failed_total} wrong key attempt(s) since the server started${s.logins.blocked.length ? ` · blocked: ${esc(s.logins.blocked.join(", "))}` : ""}` : "No wrong key attempts since the server started."}</p></div>
    <h2>Devices that used JobBot (since the server started)</h2>
    <div class="card">${s.devices.map((d) => `<div class="row between ev"><span>${esc(d.device)}</span><span class="muted">${esc(d.last)} · ${d.requests}</span></div>`).join("") || "<p class='muted'>None yet.</p>"}</div>
    <h2>Saved passwords</h2>
    <div class="card">
      ${sec("Access key", s.secrets.access_key)}${sec("Gmail app password", s.secrets.gmail_password)}${sec("Hunter.io key", s.secrets.hunter_key)}${sec("MySQL password", s.secrets.mysql_password)}
      <p class="muted" style="margin:8px 0 0">Encrypted with your Windows account: a copy of the files (OneDrive, a backup, another PC) can't be used.</p>
      ${s.mail_problem ? `<p style="color:var(--yellow)">${esc(s.mail_problem)}</p>` : ""}</div>
    <h2>Code tab</h2>
    <div class="card"><label class="check perm-row"><span style="flex:1"><b>Edit files and run commands on the laptop</b><br><span class="muted">Only from the laptop or Tailscale. Every command is in your decision log. Turn off when you don't need it.</span></span>
      <input type="checkbox" class="switch" id="ide" ${s.ide ? "checked" : ""}></label></div>
    ${s.onedrive || s.in_git.length ? `<h2>Your personal files</h2>` : ""}
    ${s.in_git.length ? `<div class="card alert">⚠️ Git still tracks: <b>${esc(s.in_git.join(", "))}</b>. The next <code>git push</code> would put them on GitHub.</div>` : ""}
    ${s.onedrive ? `<div class="card"><b>☁️ The JobBot folder is in OneDrive</b><p class="muted" style="margin:4px 0 0">Your resume, tailored resumes and the data folder are copied to your Microsoft account. Passwords are encrypted, the rest is not. For the most privacy, move the JobBot folder out of the Desktop / OneDrive (for example to C:\\JobBot).</p></div>` : ""}
    <p class="muted">The AI runs on your laptop: your resume and jobs are never sent to an AI company.</p>`;
  const save = async (body, el) => {
    try { await put("/security", body); toast("Saved (recorded in your decision log)"); views.security(); }
    catch (e) { toast(e.message, true); el.checked = !el.checked; }
  };
  $("#wifi").onchange = (e) => {
    if (e.target.checked && !confirm("Allow plain Wi-Fi? The connection is NOT encrypted: others on the same network could read your access key and your data.")) { e.target.checked = false; return; }
    if (!e.target.checked && s.you.net === "lan" && !confirm("You are connected over Wi-Fi now: this device will be disconnected. Continue?")) { e.target.checked = true; return; }
    save({ allow_wifi: e.target.checked }, e.target);
  };
  $("#ide").onchange = (e) => save({ ide: e.target.checked }, e.target);
  $("#newKey").onclick = async () => {
    if (!confirm("Make a new access key? Every other device (phone app, Termux, other browsers) must log in again with the new QR code (show_login.bat on the laptop).")) return;
    try { const r = await post("/security/new-key"); S.token = r.token; localStorage.setItem("jb_token", r.token); toast(r.message); views.security(); }
    catch (e) { toast(e.message, true); }
  };
};

views.history = async (rid) => {
  if (rid) {
    view.innerHTML = `<a href="#history" class="muted">‹ History</a><p class="muted">Loading…</p>`;
    const [run, logs] = await Promise.all([api(`/runs/${rid}`), api(`/runs/${rid}/logs`)]);
    const cnt = {};
    (run.task_counts || []).forEach((t) => { cnt[t.kind] = cnt[t.kind] || {}; cnt[t.kind][t.state] = t.n; });
    view.innerHTML = `<a href="#history" class="muted" style="text-decoration:none">‹ History</a><h1>${esc(run.label || "Run")} #${esc(rid)}</h1>
      <p class="muted">${esc(run.started || "")} → ${esc(run.finished || "running")} · <span class="pill ${run.state === "done" ? "approved" : run.state === "running" ? "pending" : "disabled"}">${esc(run.state)}</span></p>
      ${Object.keys(cnt).length ? `<div class="card"><b>Tasks</b>${Object.entries(cnt).map(([k, v]) => `<div class="muted">${esc(k)}: ${Object.entries(v).map(([s, n]) => `${T_ICO[s] || ""} ${n} ${s}`).join(" · ")}</div>`).join("")}</div>` : ""}
      ${(run.tasks || []).length ? `<details class="card"><summary><b>All ${run.tasks.length} task(s)</b></summary>${run.tasks.map((t) => `<a class="trow" href="#task/${t.id}">${T_ICO[t.state] || "•"} ${esc(t.label)} <span class="muted">${tmeta(t)}</span></a>`).join("")}</details>` : ""}
      <h2>Log</h2>
      <div class="console" style="height:auto;max-height:none">${esc(logs.map((l) => `${l.ts.slice(11)} ${l.message}`).join("\n") || "No log lines.")}</div>`;
    return;
  }
  const runs = await api("/runs");
  view.innerHTML = `<h1>History</h1>${runs.map((r) => {
    const d = r.digest || {}, s = r.stats || {};
    const line = d.found !== undefined ? `found ${d.found} · analysed ${d.analysed} · matched ${d.matched} · tailored ${d.tailored}` : Object.entries(s).filter(([k]) => k !== "top" && k !== "skills").map(([k, v]) => `${k}: ${typeof v === "object" ? JSON.stringify(v) : v}`).join(" · ").slice(0, 140);
    return `<a class="card link" href="#history/${r.id}"><div class="row between"><b>${esc(r.label)}</b><span class="pill ${r.state === "done" ? "approved" : r.state === "running" ? "pending" : "disabled"}">${esc(r.state)}</span></div>
      <p class="muted" style="margin:4px 0 0">${esc(r.started)} ${line ? "· " + esc(line) : ""}</p></a>`;
  }).join("") || "<p class='muted'>No runs yet.</p>"}`;
};

// ---------------- mini model ----------------
views.mini = async () => {
  view.innerHTML = `<p class="muted">Loading…</p>`;
  let m;
  try { m = await api("/mini"); } catch (e) { view.innerHTML = `<div class="card">${esc(e.message)}</div>`; return; }
  const last = (m.runs || []).find((r) => r.state === "done"), met = last?.metrics || {};
  const pct = Math.min(100, Math.round((100 * m.examples) / m.min_examples));
  view.innerHTML = `
    <a href="#more" class="muted" style="text-decoration:none">‹ More</a>
    <h1>🤖 jobbot-mini</h1>
    <div class="card">
      <p>A small model (${esc(m.base.split("/")[1])}, 360M) <b>fine-tuned on this laptop</b> from the big model's analyses of your jobs,
      leaving out the scores you marked 👎. It learns your profile, so it rates a job in about a second. Once you switch it on, it
      <b>pre-screens</b> new jobs and the big model only analyses the promising ones, so runs get faster.</p>
      <p class="muted">Nothing is uploaded. Training only starts when you press Train. The base model is downloaded once from Hugging Face (~0.7 GB).</p>
    </div>
    <div class="card">
      <div class="row between"><b>Training data</b><span>${m.examples} / ${m.min_examples} jobs</span></div>
      <div class="bar"><i style="width:${pct}%"></i></div>
      <p class="muted" style="margin-top:6px">${m.ready ? "Enough data to train." : `Needs ${m.min_examples - m.examples} more analysed job(s): the automatic search adds them.`}
        GPU: ${esc(m.env.checking ? "checking… (open this screen again in a minute)" : m.env.gpu || (m.env.torch ? "none (CPU, slow)" : "PyTorch not installed"))}</p>
      ${last ? `<p>Last training ${esc(last.finished || "")}: on <b>${last.examples}</b> jobs · score error ±${met.score_mae ?? "?"} · verdict agreement ${met.verdict_acc ?? "?"}% · answered ${met.valid_pct ?? "?"}%</p>` : ""}
      ${(m.runs || []).filter((r) => r.state === "error").slice(0, 1).map((r) => `<p style="color:var(--red)">Last error: ${esc(r.metrics?.error || "")}</p>`).join("")}
      <label>Epochs</label><select id="ep" style="width:auto">${[2, 3, 4].map((n) => `<option ${n === 3 ? "selected" : ""}>${n}</option>`).join("")}</select>
      <p></p><button class="primary big" id="train" data-needs-idle ${m.ready && m.env.torch ? "" : "disabled"}>🏋️ Train jobbot-mini</button>
    </div>
    <div class="card">
      <label class="check" style="margin:0"><input type="checkbox" id="use" ${m.prescreen ? "checked" : ""} ${m.installed ? "" : "disabled"}>
        Use jobbot-mini to pre-screen new jobs</label>
      <p class="muted" style="margin-top:6px">${m.installed ? "Jobs it scores well below your minimum are skipped without the big model. You can switch this off any time." : "Train it first."}</p>
    </div>`;
  $("#train").onclick = () => {
    if (!confirm(`Train jobbot-mini now on ${m.examples} jobs?\n\n• Ollama models are unloaded from the GPU while training\n• First time: downloads the base model (~0.7 GB)\n• Takes roughly 10–40 minutes; the AI terminal waits until it's done\n• Nothing leaves your laptop`)) return;
    startTask("/mini/train", { epochs: +$("#ep").value });
  };
  $("#use").onchange = async (e) => {
    try { await post("/mini/use", { on: e.target.checked }); toast(e.target.checked ? "Pre-screening on" : "Pre-screening off"); } catch (err) { toast(err.message, true); }
  };
  updateTaskUI();
};

// ---------------- learning ----------------
views.learn = async () => {
  view.innerHTML = `<p class="muted">Loading…</p>`;
  let L;
  try { L = await api("/learning"); } catch (e) { view.innerHTML = `<div class="card">${esc(e.message)}</div>`; return; }
  const st = await ensureStatus();
  const pending = L.lessons.filter((l) => l.status === "pending");
  const approved = L.lessons.filter((l) => l.status === "approved");
  const other = L.lessons.filter((l) => !["pending", "approved"].includes(l.status));
  const kinds = ["all", "score", "resume", "cover", "chat"];
  const kindSel = (l) => `<select data-kind="${l.id}" style="width:auto;padding:5px 8px">${kinds.map((k) => `<option ${k === l.kind ? "selected" : ""}>${k}</option>`).join("")}</select>`;
  view.innerHTML = `
    <a href="#more" class="muted" style="text-decoration:none">‹ More</a>
    <h1>Learning</h1>
    <div class="card">
      <p class="muted">The bot improves from your 👍/👎, comments, your edits to resumes and letters, and interview/rejection
      results. It <b>proposes</b> lessons; nothing changes until you approve. Rules against inventing skills stay on regardless.</p>
      <div class="row between"><span>Feedback: <b>${L.feedback_total}</b> (${L.feedback_new} new)</span><span>Active lessons: <b>${L.approved}</b></span></div>
      <p></p><button class="primary big" id="analyze" data-needs-idle ${L.feedback_new ? "" : "disabled"}>🧠 Learn from ${L.feedback_new} new feedback item(s)</button>
    </div>
    <h2>Waiting for your approval (${pending.length})</h2>
    ${pending.length ? pending.map((l) => `
      <div class="card lesson">
        <div class="row between"><span class="pill pending">pending</span>${kindSel(l)}</div>
        <textarea data-text="${l.id}" style="margin-top:8px">${esc(l.text)}</textarea>
        <p class="muted" style="margin-top:6px">Why: ${esc(l.why)} · from ${esc(l.source || "")}</p>
        <div class="row"><button class="ok" data-act="approved" data-id="${l.id}" style="flex:1">✔ Approve</button>
          <button class="danger" data-act="rejected" data-id="${l.id}" style="flex:1">✖ Reject</button></div>
      </div>`).join("") : `<p class="muted">Nothing pending.</p>`}
    <h2>Active lessons (${approved.length})</h2>
    ${approved.map((l) => `<div class="card"><div class="row between"><span class="pill approved">${esc(l.kind)}</span>
        <button class="small" data-act="disabled" data-id="${l.id}">Turn off</button></div><p style="margin-top:8px">${esc(l.text)}</p></div>`).join("") || `<p class="muted">None yet.</p>`}
    <div class="card">
      <label style="margin-top:0">Add your own rule</label>
      <textarea id="newLesson" style="min-height:60px;font-family:inherit" placeholder="e.g. Always mention my Redis queue project for backend roles"></textarea>
      <div class="row" style="margin-top:8px">${kindSel({ id: "new", kind: "all" })}<button class="ok" id="addLesson" style="flex:1">+ Add rule</button></div>
    </div>
    <h2>Custom prompt model</h2>
    <div class="card">
      <p class="muted">Creates an Ollama model: <b>${esc(st.model || "")}</b> + JobBot persona + your ${approved.length} active lesson(s), for the AI terminal.
      (For a model that is actually <i>trained</i> on your data, see <a href="#mini">jobbot-mini</a>.)</p>
      <label>Model name</label><input id="mname" value="jobbot">
      <p></p><button class="primary big" id="build" data-needs-idle>🛠 Build custom model</button>
    </div>
    <h2>Training data</h2>
    <div class="card">
      <p class="muted">Your approved resume/letter edits as a dataset (JSONL).</p>
      <div class="row"><button id="export">Export</button>${dlBtn("/learning/dataset", "⬇ Download", "jobbot_training_dataset.jsonl")}</div>
    </div>
    ${other.length ? `<h2>Rejected / turned off</h2>${other.map((l) => `<div class="card"><div class="row between"><span class="pill disabled">${l.status}</span>
        <button class="small" data-act="approved" data-id="${l.id}">Re-enable</button></div><p class="muted" style="margin-top:6px">${esc(l.text)}</p></div>`).join("")}` : ""}`;

  $("#analyze").onclick = () => startTask("/learning/analyze");
  $$("[data-act]").forEach((b) => (b.onclick = async () => {
    const id = b.dataset.id, t = $(`[data-text="${id}"]`), k = $(`[data-kind="${id}"]`);
    try { await put(`/learning/lessons/${id}`, { status: b.dataset.act, text: t ? t.value : null, kind: k ? k.value : null }); toast(b.dataset.act === "approved" ? "Approved: used from the next run" : "Updated"); refreshStatus(); views.learn(); }
    catch (e) { toast(e.message, true); }
  }));
  $("#addLesson").onclick = async () => {
    try { await post("/learning/lessons", { text: $("#newLesson").value, kind: $('[data-kind="new"]').value }); toast("Rule added"); views.learn(); }
    catch (e) { toast(e.message, true); }
  };
  $("#build").onclick = () => {
    const name = $("#mname").value.trim() || "jobbot";
    if (!confirm(`Create Ollama model "${name}" on your laptop from ${st.model} with ${approved.length} lesson(s)?\n\nThis only adds a system prompt; it does not download anything.`)) return;
    startTask("/learning/build-model", { name });
  };
  $("#export").onclick = async () => { try { toast(`Exported ${(await post("/learning/export")).rows} example(s)`); } catch (e) { toast(e.message, true); } };
  updateTaskUI();
};

// ---------------- settings ----------------
const AP_FIELDS = [["first_name", "First name"], ["last_name", "Last name"], ["email", "Email"], ["phone", "Phone"], ["location", "City, country"],
  ["linkedin", "LinkedIn URL"], ["github", "GitHub URL"], ["portfolio", "Portfolio / website"], ["current_company", "Current company"],
  ["current_title", "Current job title"], ["notice_period", "Notice period (e.g. 30 days)"], ["current_ctc", "Current salary / CTC"],
  ["expected_ctc", "Expected salary / CTC"], ["how_heard", "How did you hear about us"]];

views.settings = async (sub) => {
  view.innerHTML = `<p class="muted">Loading…</p>`;
  let data, resume, conn;
  try { [data, resume, conn] = await Promise.all([api("/settings"), api("/resume"), api("/connect")]); }
  catch (e) { view.innerHTML = `<div class="card">${esc(e.message)}</div>`; return; }
  const s = data.settings, list = (a) => (a || []).join(", "), ap = s.applicant || {}, fr = data.applicant_from_resume || {};
  view.innerHTML = `
    <a href="#more" class="muted" style="text-decoration:none">‹ More</a>
    <h1>Settings</h1>
    ${S.installEvt ? `<button class="primary big" id="install">📲 Install JobBot on this phone</button><p></p>` : ""}
    <div class="card">
      <h3 style="margin-top:0">Job search</h3>
      <label>Keywords (comma separated)</label><input id="kw" value="${esc(list(s.search.keywords))}">
      <button class="small" id="sugKw" style="margin-top:6px">💡 Ask the AI for more keywords</button>
      <label>Where LinkedIn / Naukri search (e.g. Noida, Delhi NCR, India)</label><input id="sloc" value="${esc(s.search.search_location || "")}">
      <label>Allowed locations (comma separated; empty = anywhere)</label><input id="loc" value="${esc(list(s.search.locations))}">
      <label>Skip titles containing</label><input id="ex" value="${esc(list(s.search.exclude_title_words))}">
      <label>Sources</label>
      <div>${data.available_sources.map((x) => `<label class="check"><input type="checkbox" data-src="${x}" ${(s.search.sources || []).includes(x) ? "checked" : ""}> ${x}</label>`).join("")}
        <label class="check"><input type="checkbox" id="jobspy" ${s.jobspy.enabled ? "checked" : ""}> LinkedIn / Indeed / Naukri (JobSpy scraper, may break)</label></div>
      <label>Auto search every N hours (0 = off)</label><input id="auto" type="number" min="0" max="72" value="${s.schedule.auto_run_every_hours}">
    </div>
    <div class="card">
      <h3 style="margin-top:0">Matching</h3>
      <label>Your years of experience</label><input id="yrs" type="number" step="0.5" min="0" max="40" value="${s.profile.years_experience ?? ""}">
      <label>Minimum fit score for "Matched": <b id="msv">${s.matching.min_score}</b></label>
      <input type="range" id="ms" min="30" max="95" step="5" value="${s.matching.min_score}">
      <label>New jobs analysed per run</label><input id="msc" type="number" min="1" max="100" value="${s.matching.max_jobs_to_score ?? 30}">
      <label>Best matches tailored per run</label><input id="mx" type="number" min="0" max="30" value="${s.matching.max_jobs_to_tailor}">
      <label>Skip jobs asking for this many more years than you have</label><input id="gap" type="number" min="1" max="20" value="${s.matching.max_years_gap ?? 3}">
      <label class="check" style="margin-top:12px"><input type="checkbox" id="vf" ${s.matching.verify_no_fabrication ? "checked" : ""}> Fact-check every tailored resume</label>
    </div>
    <div class="card" id="sec-profile">
      <h3 style="margin-top:0">Apply profile</h3>
      <p class="muted">Used to fill application forms. Empty fields use your resume (shown in grey). Saved only on your laptop.</p>
      ${AP_FIELDS.map(([k, l]) => `<label>${l}</label><input data-ap="${k}" value="${esc(ap[k] || "")}" placeholder="${esc(fr[k] || "")}">`).join("")}
      <label>Answers to common questions, one per line: <i>keyword = answer</i></label>
      <textarea id="answers" style="min-height:110px" placeholder="sponsorship = No&#10;authorized to work in India = Yes&#10;relocate = Yes&#10;gender = Prefer not to say">${esc((ap.answers || []).join("\n"))}</textarea>
      <p class="muted">When a form question contains the keyword, JobBot uses your answer. Questions without an answer come back to you.</p>
      <label>Max applications submitted per day</label><input id="mpd" type="number" min="1" max="50" value="${s.apply.max_per_day ?? 15}">
      <label class="check" style="margin-top:12px"><input type="checkbox" id="hdl" ${s.apply.headless !== false ? "checked" : ""}> Hidden browser (untick to watch it fill forms on the laptop)</label>
      <h3>Auto-apply</h3>
      <p class="muted">Turned on in <a href="#perms">Permissions</a>. After each search JobBot prepares applications for your best matches; you approve each in To-do.</p>
      <label>Only jobs scoring at least: <b id="amsv">${s.apply.auto_min_score ?? 75}</b></label>
      <input type="range" id="ams" min="50" max="95" step="5" value="${s.apply.auto_min_score ?? 75}">
      <label>At most this many prepared per search</label><input id="amx" type="number" min="1" max="30" value="${s.apply.auto_max_per_run ?? 5}">
      <p class="muted" style="margin-top:8px">AI answers to open questions, automatic search / analysis / tailoring: <a href="#perms">Permissions</a>. Applying by email: <a href="#mail">Email account</a>.</p>
    </div>
    <div class="card">
      <h3 style="margin-top:0">AI model (on the laptop)</h3>
      <label>Model</label><select id="model">${data.models.map((m) => `<option ${m === s.ollama.model ? "selected" : ""}>${esc(m)}</option>`).join("")}</select>
      <label>Context window</label><select id="ctx">${[4096, 6144, 8192].map((n) => `<option ${n === s.ollama.num_ctx ? "selected" : ""}>${n}</option>`).join("")}</select>
    </div>
    <button class="primary big" id="save">💾 Save settings</button>
    <h2 id="sec-resume">My resume</h2>
    <div class="card">
      <p class="muted">${esc(resume.path)} ${resume.editable ? "" : "(PDF/DOCX: read-only here)"} · a backup is kept on every save</p>
      <textarea id="resume" style="min-height:360px" ${resume.editable ? "" : "readonly"}>${esc(resume.text)}</textarea>
      ${resume.editable ? `<p></p><button class="ok" id="saveResume">💾 Save resume</button>` : ""}
    </div>
    <h2>Connect another device</h2>
    <p class="muted">Easiest: run <b>show_login.bat</b> on the laptop and scan the QR code. Security: <a href="#security">More → Security</a>.</p>
    <div class="card">${conn.urls.map((u) => `<p><b>${esc(u.kind)}</b>: <span style="user-select:all">${esc(u.url)}</span><br><span class="muted">${esc(u.note)}</span></p>`).join("") || "<p class='muted'>No network address found.</p>"}
      <button class="small" id="copyTok">Copy login link</button></div>
    <p></p><button class="danger big" id="logout">Log out of this device</button>`;

  const csv = (v) => v.split(",").map((x) => x.trim()).filter(Boolean);
  $("#ms").oninput = (e) => ($("#msv").textContent = e.target.value);
  $("#ams").oninput = (e) => ($("#amsv").textContent = e.target.value);
  if (sub) setTimeout(() => $(`#sec-${sub}`)?.scrollIntoView({ behavior: "smooth" }), 80);
  $("#sugKw").onclick = () => queued("/queries/suggest", {}).then((r) => r && toast("The AI is thinking. Its suggestion appears in your Inbox; nothing changes until you approve."));
  $("#save").onclick = async () => {
    const applicant = {};
    $$("[data-ap]").forEach((i) => (applicant[i.dataset.ap] = i.value.trim()));
    applicant.answers = $("#answers").value.split("\n").map((l) => l.trim()).filter((l) => l.includes("="));
    try {
      await put("/settings", {
        search: { keywords: csv($("#kw").value), locations: csv($("#loc").value), exclude_title_words: csv($("#ex").value), search_location: $("#sloc").value,
                  sources: $$("[data-src]").filter((c) => c.checked).map((c) => c.dataset.src) },
        jobspy: { enabled: $("#jobspy").checked },
        matching: { min_score: +$("#ms").value, max_jobs_to_score: +$("#msc").value, max_jobs_to_tailor: +$("#mx").value,
                    max_years_gap: +$("#gap").value, verify_no_fabrication: $("#vf").checked },
        profile: { years_experience: $("#yrs").value === "" ? null : +$("#yrs").value },
        schedule: { auto_run_every_hours: +$("#auto").value },
        ollama: { model: $("#model").value, num_ctx: +$("#ctx").value },
        applicant,
        apply: { max_per_day: +$("#mpd").value, headless: $("#hdl").checked, auto_min_score: +$("#ams").value, auto_max_per_run: +$("#amx").value },
      });
      toast("Settings saved");
      refreshStatus();
    } catch (e) { toast(e.message, true); }
  };
  if ($("#saveResume")) $("#saveResume").onclick = async () => {
    try { await put("/resume", { text: $("#resume").value }); toast("Resume saved (backup kept)"); } catch (e) { toast(e.message, true); }
  };
  $("#copyTok").onclick = () => { if (confirm("Copy your login link? Anyone with it can open your JobBot (from your Tailscale devices). Paste it only on your own devices.")) copy(`${(conn.urls[0] || { url: location.origin }).url}/#login=${S.token}`); };
  $("#logout").onclick = () => { if (confirm("Log out of JobBot on this device?")) logout(); };
  if ($("#install")) $("#install").onclick = async () => { S.installEvt.prompt(); await S.installEvt.userChoice; S.installEvt = null; views.settings(); };
};

// ---------------- Live: everything happening right now ----------------
const EV_CLS = { failed: "e-bad", error: "e-bad", done: "e-ok", queued: "e-dim", cancel: "e-dim", approval: "e-you", control: "e-you",
  waiting: "e-you", ai: "e-ai", run: "e-run", server: "e-srv" };
const EV_ICO = { queued: "＋", start: "▶", step: "·", done: "✔", failed: "✖", cancel: "■", approval: "🔐", control: "⏯", error: "✖",
  run: "🔍", waiting: "⏸", ai: "🤖", server: "🖥" };
const evLine = (e) => `<div class="ev-l ${EV_CLS[e.kind] || "p-" + (e.pool || "")}" ${e.call ? `data-call="${e.call}"` : e.task ? `data-task="${e.task}"` : ""}>` +
  `<span class="t">${esc(e.t)}</span> <span class="w">${esc(String(e.worker || e.pool || e.kind || "").slice(0, 10))}</span> ${EV_ICO[e.kind] || "•"} ${esc(e.text)}</div>`;
function stopLive() { clearTimeout(S.live.timer); S.live.timer = null; }

views.live = async () => {
  stopLive();
  S.live.after = 0; S.live.events = [];
  view.innerHTML = `
    <div class="row between"><h1>Live</h1><div class="row">
      <button class="small" id="pauseAll">⏸ Pause</button><button class="small" id="restartW">↻ Restart workers</button></div></div>
    <div id="lvTop"><p class="muted">Connecting…</p></div>
    <h2>Workers</h2><div id="lvWorkers"></div>
    <h2>Queues</h2><div id="lvQueues"></div>
    <div class="row between"><h2>Live feed</h2><label class="check" style="margin:0"><input type="checkbox" id="follow" checked> follow</label></div>
    <div class="console feed" id="lvFeed"></div>
    <p class="muted">Tap a line to open its task or AI call. The same feed on the laptop: <code>python worker.py --watch</code> (watch.bat).</p>
    <h2>Recently finished</h2><div id="lvRecent"></div>
    <details class="card" id="lvCfg"><summary><b>⚙️ Workers: how many run at once</b></summary><div id="lvCfgBody"></div></details>`;
  $("#lvFeed").onclick = (e) => {
    const l = e.target.closest(".ev-l");
    if (l?.dataset.call) location.hash = `#llm/${l.dataset.call}`;
    else if (l?.dataset.task) location.hash = `#task/${l.dataset.task}`;
  };
  let paused = false, cfgShown = false;
  $("#pauseAll").onclick = async () => {
    try { await post("/pause", { on: !paused }); toast(paused ? "Resumed" : "Paused: running steps finish, nothing new starts"); tick(true); }
    catch (e) { toast(e.message, true); }
  };
  $("#restartW").onclick = async () => {
    if (!confirm("Restart the workers? Running steps finish first; unfinished tasks that are safe to repeat go back in the queue.")) return;
    try { toast((await post("/workers/restart")).message); } catch (e) { toast(e.message, true); }
  };
  const tick = async (once) => {
    if (!location.hash.startsWith("#live")) return stopLive();
    let L;
    try { L = await api(`/live?after=${S.live.after}`); }
    catch (e) { $("#lvTop").innerHTML = `<div class="card">${esc(e.message)}</div>`; if (!once) S.live.timer = setTimeout(tick, 4000); return; }
    if (!location.hash.startsWith("#live")) return stopLive();
    paused = !!L.paused;
    $("#pauseAll").textContent = paused ? "▶ Resume" : "⏸ Pause";
    const run = L.run, c = run?.counters || {}, boot = L.boot || {};
    $("#lvTop").innerHTML = `
      ${!L.redis ? `<div class="card alert"><b>❌ The queue (Redis) is not running</b><p class="muted">Background work can't run. The server tries to start it every 15 s.</p>
        <div class="console" style="height:auto;max-height:180px">${esc((boot.log || []).join("\n"))}</div></div>` : ""}
      ${boot.state === "error" && L.redis ? `<div class="card alert"><b>Startup problem</b><div class="console" style="height:auto;max-height:180px">${esc((boot.log || []).join("\n"))}</div></div>` : ""}
      ${L.process?.gave_up ? `<div class="card alert">The workers stopped 5 times in 10 minutes. Check the worker console or data\\logs\\worker.log, then tap Restart workers.</div>` : ""}
      ${paused ? `<div class="card alert">⏸ Paused by you: nothing new starts until you tap Resume.</div>` : ""}
      ${Object.entries(L.held || {}).map(([p, why]) => `<div class="card alert">${POOL_ICO[p] || ""} ${esc(why)}</div>`).join("")}
      ${L.inbox ? `<a class="card row between alert" href="#inbox"><span>🔐 <b>${L.inbox}</b> thing(s) waiting for your OK</span><span>›</span></a>` : ""}
      ${run ? `<div class="card"><div class="row between"><b><span class="spinner"></span> Search #${run.id}</b><span class="muted">since ${esc(ago(run.started))}</span></div>
        <div class="kv">${[["searches left", c.pending_search], ["found", c.found], ["new", c.new], ["queued for AI", c.queued_for_ai], ["AI left", c.pending_analyze],
          ["analysed", c.analysed], ["matched", c.matched], ["tailoring left", c.pending_tailor], ["tailored", c.tailored], ["too senior", c.skipped_experience],
          ["other stack", c.skipped_stack], ["left for later", c.left_for_later]]
          .filter(([, v]) => v !== undefined && v !== null && +v !== 0).map(([k, v]) => `<span><b>${esc(v)}</b> ${k}</span>`).join("") || "<span>starting…</span>"}</div>
        <div class="row" style="margin-top:8px"><a class="btn small" href="#history/${run.id}">Tasks &amp; log</a><button class="small danger" id="stopRun">■ Stop search</button></div></div>` : ""}
      ${L.server_task?.state === "running" ? `<a class="card row between link" href="#home"><span>🖥 <span class="spinner"></span> ${esc(L.server_task.label)}</span><span>›</span></a>` : ""}
      <div class="card row between"><span>🤖 AI, last hour: <b>${L.ai?.calls ?? 0}</b> call(s) · avg ${secs(L.ai?.avg_s) || "–"} · ${(+L.ai?.avg_tok_s || 0).toFixed(1)} tok/s${L.ai?.errors ? ` · <span style="color:var(--red)">${L.ai.errors} error(s)</span>` : ""}</span><a href="#calls">All ›</a></div>`;
    if ($("#stopRun")) $("#stopRun").onclick = async () => {
      if (!confirm(`Stop search #${run.id}? Its unfinished tasks are cancelled.`)) return;
      try { toast((await post("/stop")).message); } catch (e) { toast(e.message, true); }
    };
    const ws = L.workers || [];
    $("#lvWorkers").innerHTML = ws.length ? ws.map((w) => `
      <div class="card wrow ${esc(w.state)}" ${w.task ? `data-task="${esc(w.task)}"` : ""}>
        <div class="row between"><b>${POOL_ICO[w.pool] || ""} ${esc(w.name)}</b><span class="wstate ${esc(w.state)}">${esc(w.state)} ${w.state === "busy" ? since(w.since) : ""}</span></div>
        ${w.label ? `<div class="wl">${esc(w.label)}</div>` : ""}${w.step ? `<div class="muted ws">${esc(w.step)}</div>` : ""}</div>`).join("")
      : `<div class="card muted">${L.redis ? "No workers running. The server starts them; if this stays empty, tap Restart workers." : "Waiting for the queue."}</div>`;
    $$("#lvWorkers [data-task]").forEach((d) => (d.onclick = () => (location.hash = `#task/${d.dataset.task}`)));
    const waiting = L.waiting || [];
    $("#lvQueues").innerHTML = `<div class="card">${Object.entries(L.pools || {}).map(([p, name]) => {
      const items = waiting.filter((t) => t.pool === p), n = (L.queues || {})[p] ?? 0;
      return `<div class="qrow"><div class="row between"><span>${POOL_ICO[p] || ""} <b>${esc(name)}</b> <span class="muted">· ${L.threads?.[p] ?? "?"} at once</span></span><span class="pill ${n ? "pending" : "disabled"}">${n} queued</span></div>
        ${items.slice(0, 4).map((t) => `<a class="trow" href="#task/${t.id}">⏳ ${esc(t.label)}</a>`).join("")}${items.length > 4 ? `<div class="muted">…${items.length - 4} more</div>` : ""}</div>`;
    }).join("")}</div>`;
    const fresh = (L.events || []).filter((e) => e.id > S.live.after);
    if (fresh.length) {
      if (!S.live.events.length) $("#lvFeed").innerHTML = "";
      S.live.after = fresh[fresh.length - 1].id;
      S.live.events = S.live.events.concat(fresh).slice(-400);
      const box = $("#lvFeed");
      box.insertAdjacentHTML("beforeend", fresh.map(evLine).join(""));
      while (box.children.length > 400) box.firstChild.remove();
      if ($("#follow").checked) box.scrollTop = box.scrollHeight;
    } else if (!S.live.events.length) $("#lvFeed").innerHTML = `<div class="muted">Nothing yet. Start a search on Home.</div>`;
    $("#lvRecent").innerHTML = (L.recent || []).length ? `<div class="card">${L.recent.map((t) => `<a class="trow" href="#task/${t.id}">${T_ICO[t.state] || "•"} ${esc(t.label)} <span class="muted">${tmeta(t, true)}</span></a>`).join("")}</div>` : `<div class="card muted">Nothing finished yet.</div>`;
    if (!cfgShown && L.pools) {
      cfgShown = true;
      const lim = { net: [1, 8], ai: [1, 2], browser: [0, 3], mail: [0, 2] };
      $("#lvCfgBody").innerHTML = `
        <p class="muted">More search workers = faster searching. The AI does one job at a time on a 4 GB GPU (2 only helps with a bigger GPU). Each browser uses about 300 MB of RAM.</p>
        ${Object.entries(L.pools).map(([p, name]) => `<label>${POOL_ICO[p] || ""} ${esc(name)} (${lim[p][0]}–${lim[p][1]})</label><input type="number" data-th="${p}" min="${lim[p][0]}" max="${lim[p][1]}" value="${L.threads?.[p] ?? 1}">`).join("")}
        <label class="check" style="margin-top:12px"><input type="checkbox" id="wcons" ${L.console ? "checked" : ""}> Show the workers' console window on the laptop</label>
        <p></p><button class="ok" id="wsave">💾 Save &amp; restart workers</button>`;
      $("#wsave").onclick = async () => {
        const threads = {};
        $$("[data-th]").forEach((i) => (threads[i.dataset.th] = +i.value));
        try { toast((await put("/workers", { threads, console: $("#wcons").checked })).message); } catch (e) { toast(e.message, true); }
      };
    }
    if (!once) S.live.timer = setTimeout(tick, document.hidden ? 8000 : 2000);
  };
  tick();
};

// ---------------- one task: every step, its AI calls, input and result ----------------
views.task = async (tid) => {
  let t;
  try { t = await api(`/tasks/${tid}`); } catch (e) { view.innerHTML = `<div class="card">${esc(e.message)}</div>`; return; }
  const open = ["queued", "running"].includes(t.state), y = window.scrollY;
  view.innerHTML = `
    <a href="#live" class="muted" style="text-decoration:none">‹ Live</a>
    <h1>${T_ICO[t.state] || ""} ${esc(t.label)}</h1>
    <div class="card">
      <div class="kv"><span><b>${esc(t.state)}</b></span><span>${POOL_ICO[t.pool] || ""} <b>${esc(t.pool)}</b> pool</span>
        <span><b>${esc(t.kind)}</b>: ${esc(t.kind_info || "")}</span>${t.worker ? `<span>worker <b>${esc(t.worker)}</b></span>` : ""}
        <span>attempt <b>${t.attempts}</b></span>${t.run_id ? `<span><a href="#history/${t.run_id}">search #${t.run_id}</a></span>` : ""}<span>task #${t.id}</span></div>
      <p class="muted" style="margin:8px 0 0">queued ${esc(t.created || "")}${t.started ? ` · started ${esc(t.started.slice(11))}` : ""}${t.finished ? ` · finished ${esc(t.finished.slice(11))} (${dur(t.started, t.finished)})` : t.started ? ` · running for ${dur(t.started)}` : ""}</p>
      ${t.error ? `<p style="color:${t.state === "waiting" ? "var(--yellow)" : "var(--red)"};margin-top:8px">${esc(t.error)}</p>` : ""}
      <div class="row" style="margin-top:8px">
        ${t.app_id ? `<a class="btn small" href="#trace/${t.app_id}">📜 Application trace</a>` : ""}
        ${t.job_id ? `<a class="btn small" href="#job/${t.job_id}">💼 Job</a>` : ""}
        ${open ? `<button class="small danger" id="tcancel">■ Cancel</button>` : ""}
        ${["failed", "cancelled"].includes(t.state) && !["apply", "draft_email", "send_email"].includes(t.kind) ? `<button class="small" id="tretry">↻ Retry</button>` : ""}
      </div>
    </div>
    <h2>Steps (${(t.steps || []).length})</h2>
    <div class="card timeline">${(t.steps || []).map((s) => `<div class="st"><span class="muted">${s.s !== undefined ? "+" + s.s + "s" : esc((s.t || "").slice(11))}</span> ${esc(s.text)}
      ${s.data ? `<details><summary class="muted">details</summary><pre>${pretty(s.data)}</pre></details>` : ""}</div>`).join("") || `<p class="muted">${t.state === "queued" ? "Waiting for a free worker." : "No steps recorded."}</p>`}</div>
    ${(t.ai_calls || []).length ? `<h2>AI calls (${t.ai_calls.length})</h2><div class="card">${t.ai_calls.map((c) => `<a class="trow" href="#llm/${c.id}">🤖 <b>${esc(c.purpose)}</b> <span class="muted">${esc(c.model)} · ${c.prompt_tokens ?? "?"}→${c.output_tokens ?? "?"} tokens · ${secs(c.seconds)}${c.tok_s ? ` · ${c.tok_s} tok/s` : ""}${c.error ? " · ERROR" : ""}</span></a>`).join("")}</div>` : ""}
    ${(t.children || []).length ? `<p class="muted">It queued ${t.children.map((c) => `${c.n} ${c.state}`).join(", ")} follow-up task(s).</p>` : ""}
    <details class="card"><summary><b>Input (payload)</b></summary><pre>${pretty(t.payload || {})}</pre></details>
    ${t.result ? `<details class="card" open><summary><b>Result</b></summary><pre>${pretty(t.result)}</pre></details>` : ""}`;
  window.scrollTo(0, y);
  if ($("#tcancel")) $("#tcancel").onclick = async () => { try { toast((await post(`/tasks/${tid}/cancel`)).message); views.task(tid); } catch (e) { toast(e.message, true); } };
  if ($("#tretry")) $("#tretry").onclick = () => queued(`/tasks/${tid}/retry`, {}, "task");
  if (open) setTimeout(() => { if (location.hash === `#task/${tid}`) views.task(tid); }, 2500);
};

// ---------------- AI calls: exactly what was sent to Ollama and what it answered ----------------
views.llm = async (cid) => {
  let c;
  try { c = await api(`/llm/${cid}`); } catch (e) { view.innerHTML = `<div class="card">${esc(e.message)}</div>`; return; }
  const block = (title, text, id) => `<div class="row between"><h2>${title}</h2><button class="small" data-copy="${id}">Copy</button></div><pre class="console big" id="${id}">${esc(text || "")}</pre>`;
  view.innerHTML = `
    <a href="${c.task_id ? `#task/${c.task_id}` : "#calls"}" class="muted" style="text-decoration:none">‹ ${c.task_id ? "Task" : "AI calls"}</a>
    <h1>🤖 ${esc(c.purpose)}</h1>
    <div class="card kv"><span><b>${esc(c.model)}</b></span><span><b>${c.prompt_tokens ?? "?"}</b> tokens in</span><span><b>${c.output_tokens ?? "?"}</b> out</span>
      <span><b>${secs(c.seconds)}</b></span>${c.tok_s ? `<span><b>${c.tok_s}</b> tok/s</span>` : ""}<span>${esc(c.ts)}</span></div>
    ${c.error ? `<div class="card alert">${esc(c.error)}</div>` : ""}
    ${block("Instructions (system)", c.system_text, "cs")}
    ${block("Sent to the AI", c.prompt_text, "cp")}
    ${block("The AI's answer", c.response_text, "cr")}
    <p class="muted">The AI runs on your laptop (Ollama): nothing here was sent to the internet.</p>`;
  $$("[data-copy]").forEach((b) => (b.onclick = () => copy($("#" + b.dataset.copy).textContent)));
};

views.calls = async () => {
  let L;
  try { L = await api("/llm?limit=100"); } catch (e) { view.innerHTML = `<div class="card">${esc(e.message)}</div>`; return; }
  const s1 = L.stats_1h || {}, s24 = L.stats_24h || {};
  view.innerHTML = `
    <a href="#more" class="muted" style="text-decoration:none">‹ More</a>
    <h1>🤖 AI calls</h1>
    <div class="card"><p style="margin:0">Last hour: <b>${s1.calls ?? 0}</b> call(s), ${secs(s1.seconds) || "0 s"} of AI time, avg ${secs(s1.avg_s) || "–"}, ${(+s1.avg_tok_s || 0).toFixed(1)} tok/s<br>
      Last 24 h: <b>${s24.calls ?? 0}</b> call(s), ${secs(s24.seconds) || "0 s"}, avg ${secs(s24.avg_s) || "–"}${s24.errors ? `, <span style="color:var(--red)">${s24.errors} error(s)</span>` : ""}</p>
      <p class="muted" style="margin:6px 0 0">Tokens per second = how fast the model writes. On the GTX 1650 it is fast when the whole model fits in the GPU's memory and slow when part of it runs on the CPU.</p></div>
    <div class="card">${(L.calls || []).map((c) => `<a class="trow" href="#llm/${c.id}">${c.error ? "✖" : "🤖"} <b>${esc(c.purpose)}</b> <span class="muted">${esc(ago(c.ts))} · ${secs(c.seconds)}${c.tok_s ? ` · ${c.tok_s} tok/s` : ""} · ${esc((c.preview || "").slice(0, 70))}</span></a>`).join("") || "<p class='muted'>No AI calls yet.</p>"}</div>`;
};

// ---------------- inbox: everything waiting for your OK ----------------
views.inbox = async () => {
  let I;
  try { I = await api("/inbox"); } catch (e) { view.innerHTML = `<div class="card">${esc(e.message)}</div>`; return; }
  const items = I.items || [];
  const title = (it) => `${esc(it.title || "")} <span class="muted">@ ${esc(it.company || "")}</span>`;
  const trace = (it) => (it.app_id ? `<a class="btn small" href="#trace/${it.app_id}">📜 Trace</a>` : "");
  const preview = (e) => (e?.preview ? `<div class="letter preview">${esc(e.preview)}${e.preview.length >= 700 ? "…" : ""}</div>` : "");
  const card = (it) => {
    if (it.type === "submit") return `<div class="card todo"><b>📝 Form filled: check and submit</b><p style="margin:4px 0">${title(it)}</p>
      ${it.has_shot ? `<a href="#" data-dl="/apps/${it.app_id}/screenshot" data-open="1"><img class="thumb" data-auth-src="/apps/${it.app_id}/screenshot" alt="filled form"></a>` : ""}
      <div class="row"><button class="primary small" data-submit="${it.app_id}" data-co="${esc(it.company || "")}">✅ Submit</button><a class="btn small" href="#job/${it.job_id}">See answers</a>${trace(it)}<button class="small danger" data-cancel="${it.app_id}">Skip</button></div></div>`;
    if (it.type === "answers") return `<div class="card todo"><b>🙋 JobBot needs your answer</b><p style="margin:4px 0">${title(it)}</p>
      ${it.missing?.length ? `<p class="muted">${it.missing.map(esc).join(" · ")}</p>` : it.error ? `<p class="muted">${esc(it.error)}</p>` : ""}
      <div class="row"><a class="btn primary small" href="#job/${it.job_id}">Answer</a>${trace(it)}<button class="small danger" data-cancel="${it.app_id}">Skip</button></div></div>`;
    if (it.type === "mail") return `<div class="card todo"><b>${MAIL_KIND[it.mail.kind] || "📨 Job email"}</b><p style="margin:4px 0">${esc(it.title || "")}<br><span class="muted">${esc(it.company || "")}</span></p>
      ${it.mail.snippet ? `<p class="muted">${esc(it.mail.snippet.slice(0, 220))}</p>` : ""}
      <div class="row"><a class="btn primary small" href="#mailmsg/${it.mail.id}">Read &amp; reply</a></div></div>`;
    if (it.type === "email") return `<div class="card todo"><b>✉️ ${{ followup: "Follow-up", referral: "Referral request", reply: "Reply" }[it.kind] || "Application email"}: approve to send</b><p style="margin:4px 0">${title(it)}</p>
      ${it.email ? `<p class="muted" style="margin:0 0 4px">To <b>${esc(it.email.to_addr)}</b> · “${esc(it.email.subject)}”</p>${preview(it.email)}` : ""}${it.error ? `<p style="color:var(--yellow)">${esc(it.error)}</p>` : ""}
      ${it.email ? `<div class="row"><button class="primary small" data-approve="${it.email.id}" data-to="${esc(it.email.to_addr)}">✅ Approve &amp; send</button><a class="btn small" href="#email/${it.email.id}">✏️ Edit</a>${trace(it)}</div>` : ""}</div>`;
    if (it.type === "failed") return `<div class="card"><b>⚠️ Application failed</b><p style="margin:4px 0">${title(it)}</p><p class="muted">${esc(it.error || "")}</p>
      <div class="row"><button class="small" data-retry="${it.app_id}">↻ Retry</button><a class="btn small" href="#job/${it.job_id}">Job</a>${trace(it)}<button class="small danger" data-cancel="${it.app_id}">Dismiss</button></div></div>`;
    if (it.type === "keywords") return `<div class="card todo"><b>💡 The AI suggests new search keywords</b><p class="muted" style="margin:4px 0">${esc(it.why)}</p>
      ${it.keywords.map((k) => `<label class="check"><input type="checkbox" data-kw="${esc(k)}" checked> ${esc(k)}</label>`).join("")}
      <div class="row" style="margin-top:8px"><button class="ok small" data-kwok="${it.task_id}">✔ Add selected</button><button class="small" data-kwno="${it.task_id}">Dismiss</button><a class="btn small" href="#task/${it.task_id}">Why?</a></div></div>`;
    return "";
  };
  const groups = [["Ready to send", ["submit", "email"]], ["Needs you", ["answers", "failed"]], ["Replies & interviews", ["mail"]], ["Suggestions", ["keywords"]]];
  const drafts = items.filter((i) => i.type === "email" && i.email && i.kind !== "reply");
  view.innerHTML = `<h1>✅ To-do</h1>
    <p class="muted">JobBot never submits a form or sends an email without your OK. Approve right here.</p>
    ${drafts.length >= 2 ? `<button class="primary" id="sendAll" style="width:100%;margin-bottom:10px">✅ Approve &amp; send all ${drafts.length} emails</button>` : ""}
    ${groups.map(([g, types]) => { const list = items.filter((i) => types.includes(i.type)); return list.length ? `<h2>${g} (${list.length})</h2>${list.map(card).join("")}` : ""; }).join("")
      || `<div class="card empty">🎉 Nothing is waiting for you.<br><span class="muted">${S.status?.auto_apply ? "New applications appear here after the next search." : "Turn on auto-apply (Permissions) and JobBot prepares applications for your best matches."}</span></div>`}
    ${I.lessons_pending ? `<a class="card row between link" href="#learn"><span>🧠 <b>${I.lessons_pending}</b> lesson(s) to approve</span><span>›</span></a>` : ""}
    <p class="muted"><a href="#perms">Permissions and your decision log ›</a></p>`;
  const again = () => { views.inbox(); refreshStatus(); };
  if ($("#sendAll")) $("#sendAll").onclick = async () => {
    if (!confirm(`Send all ${drafts.length} emails from your Gmail?\n\n${drafts.slice(0, 12).map((d) => "• " + d.email.to_addr + " (" + (d.company || "") + ")").join("\n")}${drafts.length > 12 ? "\n…" : ""}\n\nThey go out one by one, 20-45 s apart. Replies to recruiters are not included.`)) return;
    $("#sendAll").disabled = true;
    try { toast((await post("/emails/approve-all", { ids: drafts.map((d) => d.email.id) })).message); again(); }
    catch (e) { toast(e.message, true); $("#sendAll").disabled = false; }
  };
  $$("[data-approve]").forEach((b) => (b.onclick = async () => {
    if (!confirm(`Send this email to ${b.dataset.to} now, from your Gmail?`)) return;
    b.disabled = true;
    try { toast((await post(`/emails/${b.dataset.approve}/approve`)).message); again(); } catch (e) { toast(e.message, true); b.disabled = false; }
  }));
  $$("[data-submit]").forEach((b) => (b.onclick = async () => {
    if (!confirm(`Submit your application to ${b.dataset.co || "this company"} now?`)) return;
    b.disabled = true;
    try { await post(`/apps/${b.dataset.submit}/submit`); toast("Submitting (see Live)"); again(); } catch (e) { toast(e.message, true); b.disabled = false; }
  }));
  $$("[data-retry]").forEach((b) => (b.onclick = async () => { await queued(`/apps/${b.dataset.retry}/retry`, {}); views.inbox(); }));
  $$("[data-cancel]").forEach((b) => (b.onclick = async () => {
    if (!confirm("Skip this application? Nothing is sent, and auto-apply won't prepare it again.")) return;
    try { await post(`/apps/${b.dataset.cancel}/cancel`); again(); } catch (e) { toast(e.message, true); }
  }));
  $$("[data-kwok]").forEach((b) => (b.onclick = async () => {
    const keywords = $$("[data-kw]", b.closest(".card")).filter((c) => c.checked).map((c) => c.dataset.kw);
    try { const r = await post("/queries/approve", { task_id: +b.dataset.kwok, keywords }); toast(r.added.length ? `Added to your searches: ${r.added.join(", ")}` : "Nothing added"); again(); }
    catch (e) { toast(e.message, true); }
  }));
  $$("[data-kwno]").forEach((b) => (b.onclick = async () => {
    try { await post("/queries/dismiss", { task_id: +b.dataset.kwno }); again(); } catch (e) { toast(e.message, true); }
  }));
};

// ---------------- permissions and the log of every decision ----------------
const DEC_CLS = { granted: "approved", revoked: "rejected", denied: "rejected" };
const ACTION_TXT = { apply: "Apply to a job", submit: "Submit a filled form", answers: "Answers to form questions", retry: "Try again",
  cancel: "Cancel an application", send_email: "Send an email", send_test_email: "Test email to yourself", permission: "Permission switch",
  keywords: "AI keyword suggestion", mail_settings: "Email account settings", pause: "Pause work", resume: "Resume work",
  database: "Database set up / moved", security: "Security setting", auto_apply: "Prepare applications now",
  ide_command: "Code tab: command", ide_save: "Code tab: saved a file", ide_delete: "Code tab: deleted", referral: "Referral request",
  draft_reply: "Reply draft", block_contact: "Do not contact", rotate_token: "New access key" };
function infoTxt(a) {
  const i = a.info || {}, bits = [];
  if (i.title) bits.push(`${i.title}${i.company ? " @ " + i.company : ""}`);
  if (i.method) bits.push(i.method === "email" ? `by email to ${i.target}` : "by form");
  if (i.mode && i.method !== "email") bits.push(i.mode === "review" ? "check first" : "submit directly");
  if (i.to) bits.push(`to ${i.to}`);
  if (i.subject) bits.push(`“${i.subject}”`);
  if (i.switch) bits.push(i.switch);
  if (i.added) bits.push(i.added.length ? `added ${i.added.join(", ")}` : "nothing added");
  if (i.questions) bits.push(`${i.questions.length} answer(s)`);
  if (i.why) bits.push(i.why);
  if (i.address) bits.push(`${i.address}${i.password_changed ? " (password changed)" : ""}`);
  if (i.moved_from) bits.push(`moved from ${i.moved_from}`);
  if (i.carried_over) bits.push(`${i.carried_over.jobs || 0} job(s), ${i.carried_over.applications || 0} application(s) copied`);
  return bits.length ? `<span class="muted">${esc(bits.join(" · "))}</span>` : "";
}
views.perms = async () => {
  let P;
  try { P = await api("/permissions"); } catch (e) { view.innerHTML = `<div class="card">${esc(e.message)}</div>`; return; }
  view.innerHTML = `
    <a href="#more" class="muted" style="text-decoration:none">‹ More</a>
    <h1>🛡 Permissions</h1>
    <h2>JobBot may do these by itself</h2>
    ${P.switches.map((s) => `<label class="card perm"><div><b>${esc(s.title)}</b><p class="muted" style="margin:4px 0 0">${esc(s.detail)}</p></div>
      <input type="checkbox" class="switch" data-perm="${s.key}" ${s.on ? "checked" : ""}></label>`).join("")}
    <h2>Always asks you first</h2>
    <div class="card"><ul class="mini-list">${P.always_ask.map((t) => `<li>${esc(t)}</li>`).join("")}<li>At most <b>${P.max_per_day}</b> applications are submitted per day (Settings).</li></ul></div>
    <h2>Never</h2>
    <div class="card"><ul class="mini-list">${P.never.map((t) => `<li>${esc(t)}</li>`).join("")}</ul></div>
    <h2>Your decisions (${P.log.length})</h2>
    <p class="muted">Every permission you gave, refused or took back, and the device it came from. Stored in MySQL (table <code>approvals</code>).</p>
    <div class="card">${P.log.map((a) => `<div class="ev"><span class="muted">${esc(ago(a.ts))}</span> <span class="pill ${DEC_CLS[a.decision] || "disabled"}">${esc(a.decision)}</span>
      <b>${esc(ACTION_TXT[a.action] || a.action)}</b> ${a.ref ? `<span class="muted">#${esc(a.ref)}</span>` : ""} ${infoTxt(a)}
      <span class="muted">· ${esc(a.via || "")}</span></div>`).join("") || "<p class='muted'>No decisions yet.</p>"}</div>`;
  $$("[data-perm]").forEach((c) => (c.onchange = async () => {
    try { await put("/permissions", { [c.dataset.perm]: c.checked }); toast(`${c.checked ? "Allowed" : "Turned off"} (recorded)`); views.perms(); }
    catch (e) { toast(e.message, true); c.checked = !c.checked; }
  }));
};

// ---------------- your email account (for jobs that ask you to apply by email) ----------------
views.mail = async () => {
  let m;
  try { m = await api("/mail/settings"); } catch (e) { view.innerHTML = `<div class="card">${esc(e.message)}</div>`; return; }
  const secOpts = ["starttls", "ssl", ...(m.security === "none" ? ["none"] : [])];
  view.innerHTML = `
    <a href="#more" class="muted" style="text-decoration:none">‹ More</a>
    <h1>✉️ Email account</h1>
    <div class="card"><p>Some jobs say “send your CV to jobs@company.com”. JobBot can write that email and send it <b>from your own mailbox</b>,
      but only after you read and approve each email. Your app password stays on the laptop, <b>encrypted with your Windows account</b>, and is never shown in the app again.</p>
      <p class="muted"><b>Gmail:</b> turn on 2-step verification, then Google Account → Security → App passwords → create one named “JobBot” and paste it below (not your normal password).</p></div>
    <div class="card">
      <label style="margin-top:0">Your email address</label><input id="ma" value="${esc(m.address)}" inputmode="email" autocomplete="off">
      <label>Name shown to recipients</label><input id="mn" value="${esc(m.display_name)}">
      <label>App password ${m.has_password ? "(saved: leave empty to keep it)" : ""}</label><input id="mp" type="password" autocomplete="new-password" placeholder="${m.has_password ? "••••••••" : "app password"}">
      <div class="row"><div style="flex:2"><label>SMTP server</label><input id="mh" value="${esc(m.smtp_host)}"></div><div style="flex:1"><label>Port</label><input id="mo" value="${esc(m.smtp_port)}" inputmode="numeric"></div></div>
      <label>Security</label><select id="msec">${secOpts.map((x) => `<option ${x === m.security ? "selected" : ""}>${x}</option>`).join("")}</select>
      <label class="check" style="margin-top:12px"><input type="checkbox" id="mcl" ${m.attach_cover_letter ? "checked" : ""}> Also attach the cover letter PDF</label>
      <p></p><div class="row"><button class="ok" id="msave" style="flex:1">💾 Save</button><button id="mtest" style="flex:1" ${m.configured ? "" : "disabled"}>📨 Send me a test email</button></div>
      <p class="muted" style="margin-top:8px">${m.configured ? "✅ Ready. The test email goes only to your own address." : "Not set up yet."}</p>
    </div>
    <h2>📬 Reading job emails (read-only)</h2>
    <div class="card">
      <p class="muted" style="margin-top:0">Same address and app password, over IMAP. Turn it on in <a href="#perms">Permissions</a> (“Read job emails in my Gmail inbox”). Nothing in your mailbox is changed.</p>
      <div class="row"><div style="flex:2"><label>IMAP server</label><input id="mih" value="${esc(m.imap_host)}"></div><div style="flex:1"><label>Port</label><input id="mip" value="${esc(m.imap_port)}" inputmode="numeric"></div></div>
      <div class="row"><div style="flex:1"><label>Check every (minutes, 0 = off)</label><input id="mie" value="${esc(m.inbox_every_minutes)}" inputmode="numeric"></div><div style="flex:1"><label>Look back (days)</label><input id="mid" value="${esc(m.inbox_days)}" inputmode="numeric"></div></div>
      <button class="small" id="mitest" style="margin-top:8px" ${m.configured ? "" : "disabled"}>🔑 Test inbox access</button>
    </div>
    <h2>🤝 Follow-ups and referrals</h2>
    <div class="card">
      <div class="row"><div style="flex:1"><label>Follow up after (days, 0 = never)</label><input id="mfd" value="${esc(m.followup_days)}" inputmode="numeric"></div><div style="flex:1"><label>Max outreach emails / day</label><input id="mom" value="${esc(m.outreach_max_per_day)}" inputmode="numeric"></div></div>
      <label>Your college (for alumni searches)</label><input id="mcol" value="${esc(m.college || "")}" placeholder="e.g. AKTU / IIIT Delhi">
      <label>Hunter.io API key (optional: more HR addresses) ${m.has_hunter_key ? "(saved: leave empty to keep it)" : ""}</label><input id="mhk" type="password" autocomplete="off" placeholder="${m.has_hunter_key ? "••••••••" : "free key from hunter.io"}">
      <p class="muted" style="margin-top:8px">Follow-ups, referral requests and replies are drafts: you approve each one. Their daily limit is separate from applications.</p>
    </div>
    <button class="ok" id="msave2" style="width:100%;margin-top:4px">💾 Save all</button>`;
  $("#msave").onclick = async () => {
    try {
      const saved = await put("/mail/settings", { address: $("#ma").value, display_name: $("#mn").value, app_password: $("#mp").value, smtp_host: $("#mh").value,
        smtp_port: +$("#mo").value || 587, security: $("#msec").value, attach_cover_letter: $("#mcl").checked,
        imap_host: $("#mih").value, imap_port: +$("#mip").value || 993, inbox_every_minutes: $("#mie").value, inbox_days: $("#mid").value,
        followup_days: $("#mfd").value, outreach_max_per_day: $("#mom").value, college: $("#mcol").value, hunter_api_key: $("#mhk").value });
      if (saved.password_cleared) alert("You changed the mail server or address, so the saved app password was removed (JobBot only sends it to the server you typed it for). Enter the app password again and save.");
      else toast("Saved on the laptop (password encrypted)");
      views.mail();
    } catch (e) { toast(e.message, true); }
  };
  $("#msave2").onclick = () => $("#msave").click();
  $("#mitest").onclick = async () => {
    $("#mitest").disabled = true;
    try { const r = await post("/mail/inbox/test"); toast(`Inbox OK: ${r.messages_last_7_days} email(s) in the last 7 days`); } catch (e) { toast(e.message, true); }
    $("#mitest").disabled = false;
  };
  $("#mtest").onclick = async () => {
    if (!confirm(`Send a test email to yourself (${m.address})?`)) return;
    $("#mtest").disabled = true;
    try { const r = await post("/mail/test"); toast(`Test email sent to ${r.to}`); } catch (e) { toast(e.message, true); }
    $("#mtest").disabled = false;
  };
};

// ---------------- one application email: read, edit, approve ----------------
views.email = async (eid) => {
  let e;
  try { e = await api(`/emails/${eid}`); } catch (err) { view.innerHTML = `<div class="card">${esc(err.message)}</div>`; return; }
  const editable = ["draft", "failed", "approved"].includes(e.state);
  view.innerHTML = `
    <a href="${e.job_id ? `#job/${e.job_id}` : "#inbox"}" class="muted" style="text-decoration:none">‹ ${e.job_id ? "Job" : "Inbox"}</a>
    <h1>✉️ ${{ followup: "Follow-up email", referral: "Referral request", reply: "Reply" }[e.kind] || "Application email"}</h1>
    <div class="card"><div class="row between"><span>${esc(e.title || "")} <span class="muted">@ ${esc(e.company || "")}</span></span><span class="pill app">${esc(e.state)}</span></div>
      ${e.error ? `<p style="color:var(--yellow);margin-top:6px">${esc(e.error)}</p>` : ""}
      ${e.state === "sent" ? `<p class="muted" style="margin-top:6px">Sent ${esc(e.sent_at || "")} · Message-ID ${esc(e.message_id || "")}</p>` : ""}
      ${!e.mail?.configured ? `<p style="color:var(--yellow);margin-top:6px">Set up your <a href="#mail">email account</a> first.</p>` : `<p class="muted" style="margin-top:6px">From: ${esc(e.mail.display_name || "")} &lt;${esc(e.mail.address)}&gt;</p>`}</div>
    <label>To</label><input id="eto" value="${esc(e.to_addr)}" ${editable ? "" : "readonly"}>
    <label>Subject</label><input id="esub" value="${esc(e.subject)}" ${editable ? "" : "readonly"}>
    <label>Message (written by the AI from your resume and the posting: read it, change anything)</label>
    <textarea id="ebody" style="min-height:300px;font-family:inherit;font-size:.92rem" ${editable ? "" : "readonly"}>${esc(e.body)}</textarea>
    <label>Attachments</label>
    <div class="card">${(e.attachments || []).map((a) => `<div>📎 ${a.exists ? `<a href="#" data-dl="/emails/${eid}/attachment/${a.i}" data-name="${esc(a.name)}">${esc(a.name)}</a>` : `${esc(a.name)} <span style="color:var(--red)">missing</span>`}</div>`).join("") || "<span class='muted'>None</span>"}</div>
    ${editable ? `<div class="row"><button id="esave" style="flex:1">💾 Save changes</button><button class="primary" id="eok" style="flex:2" ${e.mail?.configured ? "" : "disabled"}>✅ Approve &amp; send</button></div>
      <div class="row" style="margin-top:8px">${e.app_id ? `<button class="small" id="eredraft">↻ New draft (AI)</button>` : ""}<button class="small danger" id="ecancel">Cancel this email</button></div>
      <p class="muted" style="margin-top:8px">Approving records your permission with a fingerprint of this exact email (recipient, subject, text, attachments). If anything changes afterwards, it is not sent until you approve again.</p>` : ""}
    ${(e.permissions || []).length ? `<h2>Decisions about this email</h2><div class="card">${e.permissions.map((a) => `<div class="ev"><span class="muted">${esc(ago(a.ts))}</span> <span class="pill ${DEC_CLS[a.decision] || "disabled"}">${esc(a.decision)}</span> ${esc(a.via || "")} ${a.content_hash ? `<span class="muted">· fingerprint ${esc(a.content_hash.slice(0, 12))}…</span>` : ""}</div>`).join("")}</div>` : ""}
    ${e.app_id ? `<p><a href="#trace/${e.app_id}">📜 Full application trace ›</a></p>` : ""}`;
  if (!editable) return;
  const changed = () => $("#eto").value.trim() !== e.to_addr || $("#esub").value.trim() !== e.subject || $("#ebody").value.trim() !== e.body;
  const save = async () => {
    if (!changed()) return true;
    try {
      const r = await put(`/emails/${eid}`, { to: $("#eto").value, subject: $("#esub").value, body: $("#ebody").value });
      Object.assign(e, { to_addr: r.to_addr, subject: r.subject, body: r.body, state: r.state });
      toast("Saved"); return true;
    } catch (err) { toast(err.message, true); return false; }
  };
  $("#esave").onclick = save;
  $("#eok").onclick = async () => {
    if (!(await save())) return;
    if (!confirm(`Send this email now?\n\nFrom: ${e.mail.address}\nTo: ${e.to_addr}\nSubject: ${e.subject}\nAttachments: ${(e.attachments || []).map((a) => a.name).join(", ") || "none"}`)) return;
    try { toast((await post(`/emails/${eid}/approve`)).message); views.email(eid); refreshStatus(); } catch (err) { toast(err.message, true); }
  };
  if ($("#eredraft")) $("#eredraft").onclick = async () => { if (!confirm("Ask the AI for a new draft? This one is replaced.")) return; await queued(`/apps/${e.app_id}/retry`, {}, "#live"); };
  $("#ecancel").onclick = async () => {
    if (!confirm(e.app_id ? "Cancel this email and its application? Nothing is sent." : "Cancel this email? Nothing is sent.")) return;
    try { await post(`/emails/${eid}/cancel`); toast("Cancelled"); views.email(eid); refreshStatus(); } catch (err) { toast(err.message, true); }
  };
};

// ---------------- the trace: every step JobBot took for one application ----------------
const STEP_ICO = { approved: "🔐", start: "▶", files: "📄", open: "🌐", navigate: "🧭", form_found: "📝", field: "✏️", ai_answer: "🤖", screenshot: "📸",
  needs_you: "🙋", review: "👀", submit: "📤", confirmation: "✅", done: "✅", failed: "✖", draft: "🤖", honesty: "🧹", waiting: "⏸", send: "📤",
  sent: "✅", edited: "✏️", cancelled: "■", interrupted: "⚠️", retry: "↻", answers: "💬" };
views.trace = async (aid) => {
  let T;
  try { T = await api(`/apps/${aid}/trace`); } catch (e) { view.innerHTML = `<div class="card">${esc(e.message)}</div>`; return; }
  const a = T.application, j = T.job, y = window.scrollY;
  view.innerHTML = `
    <a href="${j.id ? `#job/${j.id}` : "#inbox"}" class="muted" style="text-decoration:none">‹ Job</a>
    <h1>📜 Application #${esc(aid)}</h1>
    <div class="card"><div class="row between"><span><b>${esc(j.title || "")}</b> <span class="muted">@ ${esc(j.company || "")}</span></span><span class="pill app">${APP_LABEL[a.state] || esc(a.state)}</span></div>
      <p class="muted" style="margin:6px 0 0">${METHOD[a.method] || ""} · ${a.method === "email" ? "you approve the email" : a.mode === "review" ? "check first" : "submit directly"} · permission ${esc(a.approved_at || "")}${a.ats ? ` · ${esc(a.ats)}` : ""}</p>
      <div class="row" style="margin-top:8px">${dlBtn(`/apps/${aid}/trace.json`, "⬇ Download JSON", `application_${aid}_trace.json`, "btn small")}${a.screenshot ? `<a class="btn small" href="#" data-dl="/apps/${aid}/screenshot" data-open="1">📸 Screenshot</a>` : ""}</div></div>
    <h2>Every step (${T.trace.length})</h2>
    <div class="card timeline">${T.trace.map((s) => `<div class="st"><span class="muted">${esc((s.t || "").slice(5, 19))}</span> ${STEP_ICO[s.step] || "•"} <b>${esc(s.step)}</b> ${esc(s.text)}
      ${s.data ? `<details><summary class="muted">data</summary><pre>${pretty(s.data)}</pre></details>` : ""}</div>`).join("") || "<p class='muted'>No steps yet.</p>"}</div>
    <h2>Your permissions (${T.permissions.length})</h2>
    <div class="card">${T.permissions.map((p) => `<div class="ev"><span class="muted">${esc(ago(p.ts))}</span> <span class="pill ${DEC_CLS[p.decision] || "disabled"}">${esc(p.decision)}</span> <b>${esc(ACTION_TXT[p.action] || p.action)}</b> #${esc(p.id)} ${infoTxt(p)} <span class="muted">· ${esc(p.via || "")}${p.content_hash ? " · fingerprint " + esc(p.content_hash.slice(0, 12)) + "…" : ""}</span></div>`).join("") || "<p class='muted'>None.</p>"}</div>
    ${T.emails.length ? `<h2>Emails</h2>${T.emails.map((e) => `<a class="card link" href="#email/${e.id}"><div class="row between"><b>${esc(e.subject)}</b><span class="pill app">${esc(e.state)}</span></div><p class="muted" style="margin:4px 0 0">to ${esc(e.to_addr)}${e.sent_at ? " · sent " + esc(e.sent_at) : ""}</p></a>`).join("")}` : ""}
    <h2>Background tasks (${T.tasks.length})</h2>
    <div class="card">${T.tasks.map((t) => `<a class="trow" href="#task/${t.id}">${T_ICO[t.state] || "•"} ${esc(t.label)} <span class="muted">${tmeta(t)}</span></a>`).join("") || "<p class='muted'>None.</p>"}</div>`;
  window.scrollTo(0, y);
  if (["queued", "filling", "submit", "submitting", "drafting", "sending"].includes(a.state)) setTimeout(() => { if (location.hash === `#trace/${aid}`) views.trace(aid); }, 3000);
};

// ---------------- router ----------------
// ---------------- email HR directly + referrals (inside a job) ----------------
const CONF = { high: "✅ found", medium: "🟡 general inbox", low: "⚪ person", guess: "❔ guess" };
const REF_STATUS = { new: "new", drafted: "📝 drafted", sent: "📨 sent", replied: "💬 replied", referred: "🎉 referred", no_reply: "⌛ no reply", declined: "✖ declined", stopped: "⛔ do not contact" };
async function loadOutreach(id, j) {
  const box = $("#outreach");
  if (!box) return;
  let c;
  try { c = await api(`/jobs/${id}/contacts`); } catch (e) { box.innerHTML = ""; return; }
  const closed = ["applied", "interview", "offer", "rejected"].includes(j.status);
  const hr = c.hr || [], refs = c.referrals || [];
  box.innerHTML = `
    <div class="card">
      <div class="row between"><b>✉️ Email HR directly</b>${c.searching ? `<span class="pill pending">searching…</span>` : ""}</div>
      <p class="muted" style="margin:6px 0">JobBot looks for an HR address in the posting and on ${esc(j.company || "the company")}'s own website. You pick one, the AI writes the email, you approve it before it goes from your Gmail.</p>
      ${!c.mail_configured ? `<p style="color:var(--yellow)">First set up your <a href="#mail">email account</a>.</p>` : ""}
      ${hr.length ? hr.map((h) => `<div class="row between" style="margin:6px 0;align-items:flex-start">
          <span style="flex:1;min-width:0"><b>${esc(h.email)}</b> <span class="muted">${CONF[h.confidence] || ""}</span>${h.name ? `<br>${esc(h.name)} ${h.role ? "· " + esc(h.role) : ""}` : ""}<br><span class="muted" style="font-size:.78rem">${esc(h.source || "")}</span></span>
          ${h.do_not_contact ? `<span class="pill rejected">blocked</span>` : !closed ? `<button class="small primary" data-hr="${esc(h.email)}" data-cid="${h.id}" data-src="${esc(h.source || "")}">Email</button>` : ""}
        </div>`).join("") : `<p class="muted">No addresses yet.</p>`}
      <div class="row" style="margin-top:8px">
        <button class="small" id="findHr" ${c.searching ? "disabled" : ""}>🔎 ${hr.length ? "Search again" : "Find HR email"}</button>
        ${!closed ? `<button class="small" id="typeHr">✏️ Type an address</button>` : ""}
      </div>
    </div>
    <div class="card">
      <b>🤝 Ask for a referral</b>
      <p class="muted" style="margin:6px 0">Find someone at ${esc(j.company || "the company")} (alumni first: they say yes most often). Open a search, pick a person, add them below: the AI writes an email and a short LinkedIn note you paste yourself.</p>
      <div>${c.people_links.map((l) => ext(l.url, `${esc(l.label)} ↗`, "btn small", "margin:3px 3px 3px 0")).join("")}</div>
      ${refs.length ? `<div style="margin-top:8px">${refs.map((r) => `<div class="row between" style="margin:4px 0"><span>${esc(r.name || r.email)} <span class="muted">${esc(r.role || "")}</span></span><span class="pill app">${REF_STATUS[r.status] || esc(r.status)}</span></div>`).join("")}
        <a href="#referrals" class="small">Open Referrals ›</a></div>` : ""}
      ${c.notes ? `<details class="notes"><summary class="muted">📋 Ready-to-paste LinkedIn messages (for anyone at ${esc(j.company || "the company")})</summary>
        <label>1. Connection note (under 200 characters)</label><div class="letter small-letter">${esc(c.notes.connection_note)}</div>
        <button class="small" data-note="connection_note" style="margin-top:4px">📋 Copy note</button>
        <label>2. After they accept: ask for the referral</label><div class="letter small-letter">${esc(c.notes.referral_message)}</div>
        <button class="small" data-note="referral_message" style="margin-top:4px">📋 Copy message</button></details>` : ""}
      <button class="small primary" style="margin-top:8px" id="addRef">➕ Add a person (AI writes a personal request)</button>
    </div>`;
  $$("[data-note]", box).forEach((b) => (b.onclick = () => copy(c.notes[b.dataset.note])));
  $("#findHr").onclick = async () => { await queued(`/jobs/${id}/contacts/find`, {}); setTimeout(() => loadOutreach(id, j), 4000); };
  const emailSheet = (to = "", cid = null, src = "typed by you") => {
    const d = sheet(`<h2 style="margin-top:0">✉️ Email HR at ${esc(j.company || "")}</h2>
      <label>To</label><input id="hrTo" value="${esc(to)}" inputmode="email" placeholder="careers@company.com">
      <p class="muted">Where this address came from: ${esc(src)}</p>
      <div class="card" style="font-size:.85rem">The AI writes a short application email from your resume and this job and attaches your tailored resume PDF. <b>Nothing is sent</b> until you read it and tap <b>Approve &amp; send</b>.</div>
      <label class="check consent"><input type="checkbox" id="hrOk"><span>I give JobBot permission to draft an application email to this address.</span></label>
      <div class="row" style="margin-top:12px"><button id="hrNo" style="flex:1">Cancel</button><button class="primary" id="hrGo" style="flex:2" disabled>Write the email</button></div>`);
    $("#hrOk", d).onchange = (e) => ($("#hrGo", d).disabled = !e.target.checked);
    $("#hrNo", d).onclick = () => d.remove();
    $("#hrGo", d).onclick = async () => {
      $("#hrGo", d).disabled = true;
      try { const r = await post(`/jobs/${id}/email-hr`, { to: $("#hrTo", d).value, consent: true, contact_id: cid }); d.remove(); toast(r.message); refreshStatus(); views.job(id); }
      catch (e) { toast(e.message, true); $("#hrGo", d).disabled = false; }
    };
  };
  $$("[data-hr]").forEach((b) => (b.onclick = () => emailSheet(b.dataset.hr, +b.dataset.cid, b.dataset.src)));
  if ($("#typeHr")) $("#typeHr").onclick = () => emailSheet();
  $("#addRef").onclick = () => {
    const d = sheet(`<h2 style="margin-top:0">🤝 Referral at ${esc(j.company || "")}</h2>
      <label>LinkedIn profile link (paste it: the name fills itself)</label><input id="rl" inputmode="url" placeholder="https://www.linkedin.com/in/…">
      <label>Name</label><input id="rn" placeholder="Priya Sharma">
      <label>Their role</label><input id="rr" placeholder="Senior Software Engineer">
      <label>Email (optional: without it you get a LinkedIn message to paste)</label><input id="re" inputmode="email">
      <label>How you know them (optional)</label><input id="rc" placeholder="Same college (batch 2021) / ex-colleague / none">
      <label class="check consent"><input type="checkbox" id="rok"><span>I give JobBot permission to draft a referral request to this person.</span></label>
      <div class="row" style="margin-top:12px"><button id="rno" style="flex:1">Cancel</button><button class="primary" id="rgo" style="flex:2" disabled>Write the request</button></div>`);
    $("#rok", d).onchange = (e) => ($("#rgo", d).disabled = !e.target.checked);
    $("#rl", d).oninput = (e) => {
      const m = e.target.value.match(/linkedin\.com\/in\/([^/?#]+)/i);
      if (m && !$("#rn", d).value) $("#rn", d).value = decodeURIComponent(m[1]).split(/[-_]+/).filter((w) => /^[a-z]{2,}$/i.test(w)).slice(0, 3).map((w) => w[0].toUpperCase() + w.slice(1).toLowerCase()).join(" ");
    };
    $("#rno", d).onclick = () => d.remove();
    $("#rgo", d).onclick = async () => {
      $("#rgo", d).disabled = true;
      try {
        const r = await post(`/jobs/${id}/referral`, { name: $("#rn", d).value, role: $("#rr", d).value, email: $("#re", d).value, linkedin: $("#rl", d).value, relation: $("#rc", d).value, consent: true });
        d.remove(); toast(r.message); loadOutreach(id, j);
      } catch (e) { toast(e.message, true); $("#rgo", d).disabled = false; }
    };
  };
  if (c.searching) setTimeout(() => { if (location.hash === `#job/${id}`) loadOutreach(id, j); }, 5000);
}

// ---------------- Referrals: everyone you asked ----------------
views.referrals = async () => {
  let rows;
  try { rows = await api("/referrals"); } catch (e) { view.innerHTML = `<div class="card">${esc(e.message)}</div>`; return; }
  const opts = (r) => Object.entries(REF_STATUS).map(([k, v]) => `<option value="${k}" ${r.status === k ? "selected" : ""}>${v}</option>`).join("");
  view.innerHTML = `<a href="#more" class="muted" style="text-decoration:none">‹ More</a>
    <h1>🤝 People</h1>
    <p class="muted">Everyone you asked for a referral. Add people from a job's page (🤝 Ask for a referral). A referral makes a shortlist several times more likely: ask 2–3 people per job you really want.</p>
    ${rows.length ? `<div class="funnel small">${[["sent", "Asked"], ["replied", "Replied"], ["referred", "Referred"]].map(([k, l]) => `<div><b>${rows.filter((r) => k === "sent" ? ["sent", "replied", "referred", "no_reply", "declined"].includes(r.status) : r.status === k).length}</b><span>${l}</span></div>`).join("")}</div>` : ""}
    ${rows.map((r) => `<div class="card">
      <div class="row between"><b>${esc(r.name || r.email)}</b><span class="pill app">${REF_STATUS[r.status] || esc(r.status)}</span></div>
      <p class="muted" style="margin:4px 0">${esc(r.role || "")} ${r.relation ? "· " + esc(r.relation) : ""}<br>for <a href="#job/${r.job_id}">${esc(r.title || "")} @ ${esc(r.job_company || r.company || "")}</a></p>
      ${r.status === "sent" && r.updated && (Date.now() - new Date(r.updated.replace(" ", "T"))) / 864e5 >= 5 ? `<p style="color:var(--yellow);margin:4px 0">⏰ Asked ${Math.floor((Date.now() - new Date(r.updated.replace(" ", "T"))) / 864e5)} days ago: a short, friendly follow-up is fine. Or mark “no reply” and ask someone else.</p>` : ""}
      ${r.linkedin_note ? `<div class="letter" style="font-size:.85rem">${esc(r.linkedin_note)}</div>
        <div class="row" style="margin-top:6px"><button class="small" data-copy="${r.id}">📋 Copy LinkedIn note</button>${ext(r.linkedin, "Open profile ↗", "btn small")}</div>` : r.status === "new" ? `<p class="muted">The AI is writing the request…</p>` : ""}
      ${r.email_id ? `<p style="margin:6px 0">✉️ ${esc(r.email)} · email <b>${esc(r.email_state || "")}</b> <a class="btn small" href="#email/${r.email_id}">${["draft", "failed"].includes(r.email_state) ? "Read &amp; approve" : "Open"}</a></p>` : ""}
      <div class="row" style="margin-top:6px"><select class="small" data-st="${r.id}" style="flex:1">${opts(r)}</select>
        <button class="small" data-redraft="${r.id}">↻ New draft</button>${r.do_not_contact ? "" : `<button class="small danger" data-block="${r.id}">⛔</button>`}</div>
    </div>`).join("") || `<div class="card">No referral requests yet. Open a matched job → 🤝 Ask for a referral.</div>`}`;
  $$("[data-copy]").forEach((b) => (b.onclick = () => copy(rows.find((r) => r.id === +b.dataset.copy).linkedin_note)));
  $$("[data-st]").forEach((s) => (s.onchange = async () => { try { await put(`/contacts/${s.dataset.st}`, { status: s.value }); toast("Updated"); } catch (e) { toast(e.message, true); } }));
  $$("[data-redraft]").forEach((b) => (b.onclick = async () => { await queued(`/contacts/${b.dataset.redraft}/draft`, {}); }));
  $$("[data-block]").forEach((b) => (b.onclick = async () => {
    if (!confirm("Never email this person again? Drafts to them are cancelled.")) return;
    try { await post(`/contacts/${b.dataset.block}/block`); views.referrals(); } catch (e) { toast(e.message, true); }
  }));
};

// ---------------- Job emails read from your inbox ----------------
const MAIL_KIND = { job_alert: "🔔 Job alert", reply: "💬 Reply to you", interview: "🎤 Interview", rejection: "✖ Rejection", recruiter: "📨 Recruiter", update: "ℹ️ Update" };
views.mails = async () => {
  let r;
  try { r = await api("/mail/inbox"); } catch (e) { view.innerHTML = `<div class="card">${esc(e.message)}</div>`; return; }
  const f = S.mailFilter || "important";
  const show = r.mails.filter((m) => f === "all" || (f === "important" ? ["reply", "interview", "recruiter"].includes(m.kind) : m.kind === f));
  view.innerHTML = `<a href="#more" class="muted" style="text-decoration:none">‹ More</a>
    <h1>📬 Job emails</h1>
    ${!r.configured ? `<div class="card alert">Set up your <a href="#mail">email account</a> first (same Gmail app password).</div>` :
      !r.enabled ? `<div class="card alert">Turn on <b>Read job emails in my Gmail inbox</b> in <a href="#perms">Permissions</a>. It is read-only.</div>` : ""}
    <div class="row"><button class="small primary" id="chk" ${r.configured && r.enabled ? "" : "disabled"}>↻ Check now</button>
      <span class="muted">Last check: ${esc(r.last_check || "never")} · every ${esc(r.every_minutes || 0)} min</span></div>
    <div class="chips" style="margin-top:10px">${[["important", "Needs you"], ["job_alert", "Job alerts"], ["rejection", "Rejections"], ["all", "All"]].map(([k, v]) => `<button class="chip ${f === k ? "on" : ""}" data-mf="${k}">${v}</button>`).join("")}</div>
    ${show.map((m) => `<a class="card link" style="display:block" href="#mailmsg/${m.id}">
      <div class="row between"><span>${MAIL_KIND[m.kind] || esc(m.kind)}</span><span class="muted">${esc(ago(m.ts))}</span></div>
      <b>${esc(m.subject || "(no subject)")}</b><br><span class="muted">${esc(m.from_name || "")} &lt;${esc(m.from_addr)}&gt;</span>
      ${m.kind === "job_alert" ? `<br><span class="muted">${m.jobs_found} new job(s) added to Jobs</span>` : ""}
      ${m.title ? `<br><span class="muted">Job: ${esc(m.title)} @ ${esc(m.company || "")}</span>` : ""}
      ${m.state === "new" ? ` <span class="pill pending">new</span>` : ""}</a>`).join("") || `<div class="card">Nothing here yet.</div>`}`;
  $("#chk").onclick = () => queued("/mail/inbox/check", {}, "#live");
  $$("[data-mf]").forEach((b) => (b.onclick = () => { S.mailFilter = b.dataset.mf; views.mails(); }));
};

views.mailmsg = async (mid) => {
  let m;
  try { m = await api(`/mail/inbox/${mid}`); } catch (e) { view.innerHTML = `<div class="card">${esc(e.message)}</div>`; return; }
  view.innerHTML = `<a href="#mails" class="muted" style="text-decoration:none">‹ Job emails</a>
    <h1 style="font-size:1.15rem">${esc(m.subject || "(no subject)")}</h1>
    <div class="card"><span>${MAIL_KIND[m.kind] || esc(m.kind)}</span> · <span class="muted">${esc(m.ts || "")}</span><br>
      From: ${esc(m.from_name || "")} &lt;${esc(m.from_addr)}&gt;
      ${m.job_id ? `<br>Job: <a href="#job/${m.job_id}">${esc(m.title || m.job_id)} @ ${esc(m.company || "")}</a>` : ""}</div>
    <div class="letter" style="font-size:.88rem;max-height:60vh;overflow:auto">${esc(m.body || m.snippet || "")}</div>
    ${(m.drafts || []).map((d) => `<p>✉️ Your reply: <a href="#email/${d.id}">${esc(d.subject)}</a> <span class="pill app">${esc(d.state)}</span></p>`).join("")}
    <div class="row" style="margin-top:10px">
      ${m.kind !== "job_alert" ? `<button class="primary" style="flex:2" id="rep">🤖 Draft a reply</button>` : `<a class="btn primary" style="flex:2" href="#jobs">See the jobs</a>`}
      ${m.state !== "done" ? `<button style="flex:1" id="done">✔ Done</button>` : ""}</div>
    <p class="muted">The AI writes the reply from your resume and your saved answers (notice period, salary…). You read and approve it before it is sent.</p>`;
  if ($("#rep")) $("#rep").onclick = () => queued(`/mail/inbox/${mid}/reply`, {}, "#inbox");
  if ($("#done")) $("#done").onclick = async () => { await post(`/mail/inbox/${mid}/done`); toast("Marked done"); location.hash = "#mails"; refreshStatus(); };
};

async function render() {
  if (location.hash.startsWith("#login=")) history.replaceState(null, "", location.pathname + "#home");
  const [route, ...rest] = (location.hash.slice(1) || "home").split("/");
  const arg = rest.join("/");
  $("#tabbar").classList.toggle("hidden", !S.token);
  if (!S.token) return views.login();
  const tab = { job: "jobs", tailor: "jobs", trace: "jobs", inbox: "todo", email: "todo", referrals: "people" }[route] || (["home", "jobs"].includes(route) ? route : "more");
  $$(".tabbar a").forEach((a) => a.classList.toggle("on", a.dataset.tab === tab));
  document.body.classList.toggle("wide", route === "edit");
  if (route !== "jobs") S.select = null;
  if (route !== "live") stopLive();
  window.scrollTo(0, 0);
  try { await (views[route] || views.home)(arg); }
  catch (e) { view.innerHTML = `<div class="card">${esc(e.message)}</div>`; }
}
window.addEventListener("hashchange", render);
render();
refreshStatus();
