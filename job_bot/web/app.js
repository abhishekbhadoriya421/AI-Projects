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
};

const urlToken = new URLSearchParams(location.search).get("token");
if (urlToken) {
  S.token = urlToken;
  localStorage.setItem("jb_token", urlToken);
  history.replaceState(null, "", location.pathname + (location.hash || "#home"));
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
const dl = (p) => `/api${p}${p.includes("?") ? "&" : "?"}token=${encodeURIComponent(S.token)}`;

function md(text) {
  const inline = (s) => esc(s).replace(/\*\*(.+?)\*\*/g, "<b>$1</b>").replace(/(https?:\/\/[^\s|]+)/g, '<a href="$1" target="_blank" rel="noopener">$1</a>');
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
  submitted: "✅ submitted", needs_you: "🙋 needs you", failed: "⚠️ failed", cancelled: "cancelled" };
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
    const c = $("#conn"), st = S.status;
    c.className = "conn " + (st.ollama_ok && st.model_installed ? "ok" : st.ollama_ok ? "warn" : "bad");
    $("#connText").textContent = st.task.state === "running" ? "working…" : st.ollama_ok ? "laptop online" : "Ollama off";
    const b = $("#moreBadge"), n = st.learning?.pending || 0;
    b.textContent = n; b.classList.toggle("hidden", !n);
    const jb = $("#jobsBadge"), nj = st.needs_you || 0;
    jb.textContent = nj; jb.classList.toggle("hidden", !nj);
    const hb = $("#homeBadge"), nh = st.unseen_runs || 0;
    hb.textContent = "new"; hb.classList.toggle("hidden", !nh || location.hash.startsWith("#home"));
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
  if (stop) stop.classList.toggle("hidden", !running);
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
    <p class="muted">Scan the QR code shown on your laptop when the server starts, or paste the access token
    from <b>data\\token.txt</b>.</p>
    <input id="tok" placeholder="Access token" autocomplete="off">
    <p></p><button class="primary big" id="go">Connect</button>
  </div>`;
  $("#go").onclick = async () => {
    S.token = $("#tok").value.trim();
    try { await api("/status"); localStorage.setItem("jb_token", S.token); location.hash = "#home"; render(); refreshStatus(); }
    catch (e) { toast(e.message, true); }
  };
};

views.dbsetup = async () => {
  const st = await api("/db").catch(() => ({}));
  view.innerHTML = `
    <h1>Set up the database</h1>
    <div class="card">
      ${st.ok ? `<p>✅ MySQL is set up: <b>${esc(st.database)}</b> on ${esc(st.host)}</p><p class="muted">${Object.entries(st.counts || {}).map(([k, v]) => `${k}: ${v}`).join(" · ")}</p>
        <a class="btn primary big" href="#home">Continue</a>` : `
      <p>JobBot saves every job, application, run and log in your local <b>MySQL</b>. Enter your MySQL admin
      (root) password once: JobBot creates a database <b>jobbot</b> and its own MySQL user that can only use it.
      Your root password is used once and <b>not saved</b>.</p>
      ${st.error ? `<p style="color:var(--red)">${esc(st.error)}</p>` : ""}
      <label>MySQL admin user</label><input id="u" value="root" autocomplete="off">
      <label>Password</label><input id="p" type="password" autocomplete="off">
      <div class="row"><div style="flex:2"><label>Host</label><input id="h" value="127.0.0.1"></div>
        <div style="flex:1"><label>Port</label><input id="po" value="3306" inputmode="numeric"></div></div>
      <p></p><button class="primary big" id="go">Create database</button>`}
    </div>`;
  if ($("#go")) $("#go").onclick = async () => {
    $("#go").disabled = true;
    try {
      const r = await post("/db/setup", { user: $("#u").value, password: $("#p").value, host: $("#h").value, port: +$("#po").value });
      toast(`Database ready. Imported ${r.imported.jobs} job(s).`);
      S.status = null; refreshStatus(); location.hash = "#home";
    } catch (e) { toast(e.message, true); $("#go").disabled = false; }
  };
};

views.home = async () => {
  const st = (S.status = await api("/status").catch(() => S.status)) || {};
  if (st.db && !st.db.configured) { location.hash = "#dbsetup"; return; }
  const c = st.counts || {}, d = st.last_run?.digest;
  const stat = (k, label) => `<a class="stat" href="#jobs" data-f="${k}"><b>${c[k] ?? 0}</b><span>${label}</span></a>`;
  view.innerHTML = `
    <div class="card">
      <div class="row between"><b>Laptop</b><span class="muted">${esc(st.server_time || "")}</span></div>
      <p class="muted" style="margin:6px 0 0">
        ${st.ollama_ok ? "✅ Ollama running" : "❌ Ollama not reachable: open the Ollama app on the laptop"} ·
        ${st.db?.ok ? "✅ MySQL" : "❌ MySQL " + esc(st.db?.error || "")}<br>
        🤖 Model: <b>${esc(st.model || "?")}</b> ${st.model_installed === false ? "⚠️ not installed" : ""}<br>
        ⏱ Auto search: ${st.auto_run_every_hours ? `every ${st.auto_run_every_hours} h${st.last_auto_run ? ` (last ${ago(st.last_auto_run)})` : ""}` : "off"} · 📤 applied today: ${st.applied_today ?? 0}
      </p>
    </div>
    ${st.needs_you ? `<a class="card row between alert" href="#jobs" data-f="applying"><span>🙋 <b>${st.needs_you}</b> application(s) need you</span><span>›</span></a>` : ""}
    ${d ? `<div class="card">
      <div class="row between"><b>Latest results ${st.unseen_runs ? '<span class="pill pending">new</span>' : ""}</b><span class="muted">${esc(d.finished || "")}</span></div>
      <p class="muted" style="margin:6px 0">Found ${d.found} · new ${d.new} · analysed ${d.analysed} · <b>matched ${d.matched}</b> · tailored ${d.tailored}${d.skipped_experience ? ` · too senior ${d.skipped_experience}` : ""}</p>
      ${(d.top || []).map((j) => `<a class="job mini" href="#job/${j.id}"><div class="score sm ${scoreCls(j.score)}">${j.score}</div>
        <div class="info"><div class="t">${esc(j.title)}</div><div class="s">${esc(j.company)} · ${chance(j.chance)}</div></div></a>`).join("") || `<p class="muted">No matches this time.</p>`}
      ${d.skills?.length ? `<p class="muted" style="margin-top:8px">Skills these jobs wanted: ${d.skills.map((s) => `<span class="tag">${esc(s)}</span>`).join("")}</p>` : ""}
    </div>` : ""}
    ${st.skills_headline ? `<a class="card row between" href="#skills" style="text-decoration:none;color:var(--text)"><span>📚 ${esc(st.skills_headline)}</span><span>›</span></a>` : ""}
    <div class="grid">${stat("scored", "Matched")}${stat("ready", "Ready")}${stat("applied", "Applied")}${stat("interview", "Interview")}</div>
    ${st.learning?.pending ? `<a class="card row between" href="#learn" style="text-decoration:none;color:var(--text);margin-top:12px">
        <span>🧠 <b>${st.learning.pending}</b> lesson(s) waiting for your approval</span><span>›</span></a>` : ""}
    <p></p>
    <button class="primary big" id="runBtn" data-needs-idle>🔍 Find &amp; analyse new jobs</button>
    <p></p>
    <div class="row">
      <a class="btn" style="flex:1" href="#tailor">📋 Paste a job</a>
      <button class="danger hidden" id="stopBtn" style="flex:1">■ Stop</button>
    </div>
    <h2>Activity</h2>
    <p class="muted" id="taskLabel">Idle</p>
    <div class="console" id="log">${esc(S.task.lines.join("\n")) || "No activity yet."}</div>`;
  $$("[data-f]").forEach((a) => (a.onclick = () => { S.jobsFilter = a.dataset.f; localStorage.setItem("jb_filter2", S.jobsFilter); }));
  $("#runBtn").onclick = () => startTask("/run");
  $("#stopBtn").onclick = async () => { try { toast((await post("/stop")).message); } catch (e) { toast(e.message, true); } };
  const box = $("#log"); box.scrollTop = box.scrollHeight;
  updateTaskUI();
  pollTask();
  if (st.unseen_runs) post("/runs/seen").then(() => $("#homeBadge").classList.add("hidden")).catch(() => {});
};

// ---------------- jobs ----------------
const FILTERS = [["scored", "Matched"], ["ready", "Ready"], ["applying", "Applying"], ["applied", "Applied"], ["interview", "Interview"],
  ["offer", "Offer"], ["rejected", "Rejected"], ["skipped", "Skipped"], ["all", "All"]];

views.jobs = async () => {
  view.innerHTML = `<div class="row between"><h1>Jobs</h1><div class="row">
      <button class="small" id="selBtn">${S.select ? "Done" : "☑ Select"}</button><a class="btn small" href="#tailor">+ Paste</a></div></div>
    <div class="chips">${FILTERS.map(([k, l]) => `<button class="chip ${S.jobsFilter === k ? "on" : ""}" data-f="${k}">${l}</button>`).join("")}</div>
    <div id="list"><p class="muted">Loading…</p></div>
    <div class="selbar ${S.select ? "" : "hidden"}" id="selbar">
      <span id="selN">0 selected</span>
      <button class="small" id="selAll">All</button>
      <button class="small" id="bTailor">✍️ Tailor</button>
      <button class="small" id="bSkip">⏭ Skip</button>
      <button class="small primary" id="bApply">📤 Apply</button>
    </div>`;
  $$(".chip").forEach((b) => (b.onclick = () => { S.jobsFilter = b.dataset.f; localStorage.setItem("jb_filter2", S.jobsFilter); views.jobs(); }));
  $("#selBtn").onclick = () => { S.select = S.select ? null : new Set(); views.jobs(); };
  let jobs = [];
  try { jobs = await api(`/jobs?status=${S.jobsFilter}`); }
  catch (e) { $("#list").innerHTML = `<div class="card">${esc(e.message)}</div>`; return; }
  const empty = { scored: "No matched jobs yet. Tap <b>Find &amp; analyse new jobs</b> on Home.", applying: "Nothing being applied to. Select jobs and tap <b>Apply</b>." }[S.jobsFilter] || "Nothing here yet.";
  $("#list").innerHTML = jobs.length ? jobs.map((j) => `
    <a class="card job ${S.select?.has(j.id) ? "picked" : ""}" href="#job/${j.id}" data-id="${j.id}">
      ${S.select ? `<input type="checkbox" class="pick" ${S.select.has(j.id) ? "checked" : ""}>` : ""}
      <div class="score ${scoreCls(+j.score)}">${esc(j.score ?? "–")}</div>
      <div class="info"><div class="t">${esc(j.title)}</div>
        <div class="s">${esc(j.company)} · ${esc(j.location || j.source)}</div>
        ${j.summary ? `<div class="sum">${esc(j.summary)}</div>` : ""}
        <div class="s"><span class="pill ${j.status}">${j.status === "scored" ? "matched" : j.status}</span> ${chance(j.shortlist_chance)}
          ${j.app ? `<span class="pill app">${APP_LABEL[j.app.state] || j.app.state}</span>` : ""} ${j.has_files ? "📄" : ""}</div></div>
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
    $("#bTailor").onclick = async () => { if (!need()) return; const ids = [...S.select]; S.select = null; await startTask("/jobs/bulk", { ids, action: "tailor" }); };
    $("#bSkip").onclick = async () => {
      if (!need() || !confirm(`Mark ${S.select.size} job(s) as skipped?`)) return;
      try { await post("/jobs/bulk", { ids: [...S.select], action: "skip" }); S.select = new Set(); toast("Skipped"); views.jobs(); } catch (e) { toast(e.message, true); }
    };
  }
};

async function applySheet(ids, jobs) {
  let set;
  try { set = await api("/settings"); } catch (e) { toast(e.message, true); return; }
  const a = { ...set.applicant_from_resume };
  Object.entries(set.settings.applicant || {}).forEach(([k, v]) => { if (v && (!Array.isArray(v) || v.length)) a[k] = v; });
  const name = a.first_name && a.last_name ? `${a.first_name} ${a.last_name}` : a.full_name;
  const already = jobs.filter((j) => ["applied", "interview", "offer"].includes(j.status));
  const d = sheet(`
    <h2 style="margin-top:0">📤 Apply for me</h2>
    <p><b>${ids.length}</b> job(s):</p>
    <ul class="mini-list">${jobs.slice(0, 12).map((j) => `<li>${esc(j.title)} <span class="muted">@ ${esc(j.company)}</span></li>`).join("")}${jobs.length > 12 ? `<li class="muted">…and ${jobs.length - 12} more</li>` : ""}</ul>
    ${already.length ? `<p class="muted">${already.length} already applied: they will be skipped.</p>` : ""}
    <p class="muted">For each job, your laptop opens the application form and fills in:</p>
    <div class="card" style="font-size:.85rem">
      👤 ${esc(name || "?")} · ✉️ ${esc(a.email || "?")} · 📞 ${esc(a.phone || "?")}<br>
      🔗 ${esc(a.linkedin || "no LinkedIn")} ${a.github ? "· " + esc(a.github) : ""}<br>
      📄 tailored resume (PDF) + cover letter${(set.settings.applicant?.answers || []).length ? ` + ${set.settings.applicant.answers.length} saved answer(s)` : ""}
      ${set.settings.apply?.ai_answers !== false ? "<br>💬 open questions answered from your resume" : ""}
      <br><a href="#settings" id="editProf">Edit apply profile</a>
    </div>
    <label class="check"><input type="radio" name="mode" value="review" checked><span>Show me each filled form first; I tap <b>Submit</b> (recommended)</span></label>
    <label class="check"><input type="radio" name="mode" value="auto"><span>Submit directly, no review</span></label>
    <p class="muted">Jobs without a tailored resume are tailored first. Forms with a CAPTCHA, a login, or questions it can't answer honestly come back to you. At most ${set.settings.apply?.max_per_day ?? 15} submitted per day.</p>
    <label class="check consent"><input type="checkbox" id="consent"><span>I give JobBot permission to apply to these jobs on my behalf with the details above.</span></label>
    <div class="row" style="margin-top:12px"><button id="no" style="flex:1">Cancel</button><button class="primary" id="go" style="flex:2" disabled>Apply to ${ids.length}</button></div>`);
  $("#consent", d).onchange = (e) => ($("#go", d).disabled = !e.target.checked);
  $("#no", d).onclick = () => d.remove();
  $("#editProf", d).onclick = () => d.remove();
  $("#go", d).onclick = async () => {
    try {
      const r = await post("/apply", { ids, mode: $("input[name=mode]:checked", d).value, consent: true });
      d.remove(); S.select = null;
      toast(r.message + (r.skipped.length ? ` (${r.skipped.length} skipped)` : ""));
      S.jobsFilter = "applying"; localStorage.setItem("jb_filter2", "applying");
      refreshStatus(); location.hash = "#jobs"; render();
    } catch (e) { toast(e.message, true); }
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
  const appCard = ap && ap.state !== "cancelled" ? `
    <div class="card ${["review", "needs_you"].includes(ap.state) ? "alert" : ""}">
      <div class="row between"><b>Application</b><span class="pill app">${APP_LABEL[ap.state] || ap.state}</span></div>
      <p class="muted" style="margin:6px 0">${ap.ats ? `Form: ${esc(ap.ats)} · ` : ""}approved by you ${ago(ap.approved_at)} · ${ap.mode === "review" ? "review first" : "direct submit"}</p>
      ${ap.error ? `<p>${esc(ap.error)}</p>` : ""}
      ${ap.missing?.length ? `<p><b>Answer these and JobBot fills the form again:</b></p>
        ${ap.missing.map((m, i) => `<label>${esc(m)}</label><input data-ans="${i}" placeholder="Your answer">`).join("")}
        <label class="check"><input type="checkbox" id="ansSave" checked><span>Remember these answers for future applications</span></label>
        <button class="ok" style="width:100%;margin-top:6px" id="ansGo">💾 Save answers &amp; fill again</button>` : ""}
      ${ap.filled?.length ? `<details><summary class="muted">${ap.filled.length} field(s) filled</summary><ul class="mini-list">${ap.filled.map(([k, v]) => `<li><b>${esc(k)}</b>: ${esc(String(v).slice(0, 160))}</li>`).join("")}</ul></details>` : ""}
      ${ap.has_shot ? `<a href="${dl(`/apps/${ap.id}/screenshot`)}&t=${Date.now()}" target="_blank"><img class="shot" src="${dl(`/apps/${ap.id}/screenshot`)}&t=${Date.now()}" alt="filled form"></a>` : ""}
      <div class="row" style="margin-top:8px">
        ${ap.state === "review" ? `<button class="primary" style="flex:2" data-app="submit">✅ Submit application</button>` : ""}
        ${["needs_you", "failed"].includes(ap.state) && ap.apply_url ? `<a class="btn primary" style="flex:2" href="${esc(ap.apply_url)}" target="_blank" rel="noopener">Open form ↗</a>` : ""}
        ${["needs_you", "failed"].includes(ap.state) ? `<button style="flex:1" data-app="retry">↻ Retry</button>` : ""}
        ${!["submitted"].includes(ap.state) ? `<button class="danger" style="flex:1" data-app="cancel">Cancel</button>` : ""}
      </div>
    </div>` : "";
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
    ${appCard}
    <div class="row">
      ${j.url?.startsWith("http") ? `<a class="btn" style="flex:1" href="${esc(j.url)}" target="_blank" rel="noopener">Open posting ↗</a>` : ""}
      ${!["applied", "interview", "offer"].includes(j.status) && !(ap && ["queued", "filling", "review", "submit", "submitting"].includes(ap.state)) ? `<button class="primary" style="flex:1" id="applyOne">📤 Apply for me</button>` : ""}
      <button style="flex:1" id="tailor" data-needs-idle>✍️ ${j.has_files ? "Re-tailor" : "Tailor"}</button>
    </div>
    ${j.has_files ? `<div class="row" style="margin-top:8px">
      <a class="btn" style="flex:1" href="${dl(`/jobs/${id}/resume.pdf`)}">⬇ Resume PDF</a>
      <a class="btn" style="flex:1" href="${dl(`/jobs/${id}/resume.docx`)}">⬇ .docx</a>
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
        <a class="btn small" href="${dl(`/jobs/${id}/cover.txt`)}">⬇ .txt</a></div>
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
    if (act === "submit" && !confirm(`Submit your application to ${j.company} now?`)) return;
    if (act === "cancel" && !confirm("Cancel this application?")) return;
    try { const r = await post(`/apps/${ap.id}/${act}`); toast(act === "submit" ? (r.started ? "Submitting…" : "Will submit when the laptop is free") : "Done"); views.job(id); refreshStatus(); }
    catch (e) { toast(e.message, true); }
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
    try { const r = await post(`/apps/${ap.id}/answers`, { answers, save: $("#ansSave").checked }); toast(r.started ? "Filling the form again…" : "Saved: it runs when the laptop is free"); views.job(id); refreshStatus(); }
    catch (e) { toast(e.message, true); }
  };
  if ($("#copyCover")) $("#copyCover").onclick = () => copy($("#coverEdit").value);
  if ($("#applyOne")) $("#applyOne").onclick = () => applySheet([id], [j]);
  $("#tailor").onclick = () => startTask(`/jobs/${id}/tailor`);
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
    <p></p><button class="primary big" id="go" data-needs-idle>✍️ Analyse &amp; tailor</button>`;
  $("#go").onclick = () => startTask("/tailor", { title: $("#t").value || "Target role", company: $("#c").value || "Company", url: $("#u").value, description: $("#d").value });
  updateTaskUI();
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
    <button class="primary big" id="refresh" data-needs-idle>🔄 Make a new study plan</button>
    <h2>Most requested skills you don't list (${s.jobs} job(s))</h2>
    ${s.live.length ? s.live.map((x) => `<div class="card skill"><div class="row between"><b>${esc(x.skill)}</b><span class="muted">${x.jobs} job(s)</span></div>
      <div class="bar"><i style="width:${Math.round((100 * x.jobs) / max)}%"></i></div><p class="muted" style="margin:4px 0 0">${esc(x.examples.join(" · "))}</p></div>`).join("")
      : `<p class="muted">Run a job search first.</p>`}`;
  $("#days").onchange = (e) => { localStorage.setItem("jb_skill_days", e.target.value); views.skills(); };
  $("#refresh").onclick = () => startTask(`/skills/refresh?days=${days}`);
  updateTaskUI();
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
    ${item("#learn", "🧠", "Learning", "Lessons from your feedback, your approval needed", st.learning?.pending ? `<span class="pill pending">${st.learning.pending}</span>` : "")}
    ${item("#mini", "🤖", "My mini model", "Train jobbot-mini on this laptop")}
    ${item("#history", "🕘", "History & logs", "Every run and its log, from MySQL")}
    ${item("#settings", "⚙️", "Settings", "Search, apply profile, AI model, resume")}
    ${item("#dbsetup", "🗄", "Database", st.db?.ok ? "MySQL connected" : "Set up MySQL")}`;
};

views.history = async (rid) => {
  if (rid) {
    view.innerHTML = `<a href="#history" class="muted">‹ History</a><p class="muted">Loading…</p>`;
    const logs = await api(`/runs/${rid}/logs`);
    view.innerHTML = `<a href="#history" class="muted" style="text-decoration:none">‹ History</a><h1>Run #${esc(rid)}</h1>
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
        GPU: ${esc(m.env.gpu || (m.env.torch ? "none (CPU, slow)" : "PyTorch not installed"))}</p>
      ${last ? `<p>Last training ${esc(last.finished || "")}: on <b>${last.examples}</b> jobs · score error ±${met.score_mae ?? "?"} · verdict agreement ${met.verdict_acc ?? "?"}% · valid answers ${met.valid_pct ?? "?"}%</p>` : ""}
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
      <div class="row"><button id="export">Export</button><a class="btn" href="${dl("/learning/dataset")}">⬇ Download</a></div>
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

views.settings = async () => {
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
    <div class="card">
      <h3 style="margin-top:0">Apply profile</h3>
      <p class="muted">Used to fill application forms. Empty fields use your resume (shown in grey). Saved only on your laptop.</p>
      ${AP_FIELDS.map(([k, l]) => `<label>${l}</label><input data-ap="${k}" value="${esc(ap[k] || "")}" placeholder="${esc(fr[k] || "")}">`).join("")}
      <label>Answers to common questions, one per line: <i>keyword = answer</i></label>
      <textarea id="answers" style="min-height:110px" placeholder="sponsorship = No&#10;authorized to work in India = Yes&#10;relocate = Yes&#10;gender = Prefer not to say">${esc((ap.answers || []).join("\n"))}</textarea>
      <p class="muted">When a form question contains the keyword, JobBot uses your answer. Questions without an answer come back to you.</p>
      <label>Max applications submitted per day</label><input id="mpd" type="number" min="1" max="50" value="${s.apply.max_per_day ?? 15}">
      <label class="check" style="margin-top:12px"><input type="checkbox" id="aia" ${s.apply.ai_answers !== false ? "checked" : ""}> Answer open questions ("Why us?") from my resume</label>
      <label class="check"><input type="checkbox" id="hdl" ${s.apply.headless !== false ? "checked" : ""}> Hidden browser (untick to watch it fill forms on the laptop)</label>
    </div>
    <div class="card">
      <h3 style="margin-top:0">AI model (on the laptop)</h3>
      <label>Model</label><select id="model">${data.models.map((m) => `<option ${m === s.ollama.model ? "selected" : ""}>${esc(m)}</option>`).join("")}</select>
      <label>Context window</label><select id="ctx">${[4096, 6144, 8192].map((n) => `<option ${n === s.ollama.num_ctx ? "selected" : ""}>${n}</option>`).join("")}</select>
    </div>
    <button class="primary big" id="save">💾 Save settings</button>
    <h2>My resume</h2>
    <div class="card">
      <p class="muted">${esc(resume.path)} ${resume.editable ? "" : "(PDF/DOCX: read-only here)"} · a backup is kept on every save</p>
      <textarea id="resume" style="min-height:360px" ${resume.editable ? "" : "readonly"}>${esc(resume.text)}</textarea>
      ${resume.editable ? `<p></p><button class="ok" id="saveResume">💾 Save resume</button>` : ""}
    </div>
    <h2>Connect another device</h2>
    <div class="card">${conn.urls.map((u) => `<p><b>${esc(u.kind)}</b>: <span style="user-select:all">${esc(u.url)}</span><br><span class="muted">${esc(u.note)}</span></p>`).join("") || "<p class='muted'>No network address found.</p>"}
      <button class="small" id="copyTok">Copy login link</button></div>
    <p></p><button class="danger big" id="logout">Log out of this device</button>`;

  const csv = (v) => v.split(",").map((x) => x.trim()).filter(Boolean);
  $("#ms").oninput = (e) => ($("#msv").textContent = e.target.value);
  $("#save").onclick = async () => {
    const applicant = {};
    $$("[data-ap]").forEach((i) => (applicant[i.dataset.ap] = i.value.trim()));
    applicant.answers = $("#answers").value.split("\n").map((l) => l.trim()).filter((l) => l.includes("="));
    try {
      await put("/settings", {
        search: { keywords: csv($("#kw").value), locations: csv($("#loc").value), exclude_title_words: csv($("#ex").value),
                  sources: $$("[data-src]").filter((c) => c.checked).map((c) => c.dataset.src) },
        jobspy: { enabled: $("#jobspy").checked },
        matching: { min_score: +$("#ms").value, max_jobs_to_score: +$("#msc").value, max_jobs_to_tailor: +$("#mx").value,
                    max_years_gap: +$("#gap").value, verify_no_fabrication: $("#vf").checked },
        profile: { years_experience: $("#yrs").value === "" ? null : +$("#yrs").value },
        schedule: { auto_run_every_hours: +$("#auto").value },
        ollama: { model: $("#model").value, num_ctx: +$("#ctx").value },
        applicant,
        apply: { max_per_day: +$("#mpd").value, ai_answers: $("#aia").checked, headless: $("#hdl").checked },
      });
      toast("Settings saved");
      refreshStatus();
    } catch (e) { toast(e.message, true); }
  };
  if ($("#saveResume")) $("#saveResume").onclick = async () => {
    try { await put("/resume", { text: $("#resume").value }); toast("Resume saved (backup kept)"); } catch (e) { toast(e.message, true); }
  };
  $("#copyTok").onclick = () => copy(`${(conn.urls[0] || { url: location.origin }).url}/?token=${S.token}`);
  $("#logout").onclick = () => { if (confirm("Log out of JobBot on this device?")) logout(); };
  if ($("#install")) $("#install").onclick = async () => { S.installEvt.prompt(); await S.installEvt.userChoice; S.installEvt = null; views.settings(); };
};

// ---------------- router ----------------
async function render() {
  const [route, ...rest] = (location.hash.slice(1) || "home").split("/");
  const arg = rest.join("/");
  $("#tabbar").classList.toggle("hidden", !S.token);
  if (!S.token) return views.login();
  const tab = { job: "jobs", tailor: "jobs", edit: "code", learn: "more", mini: "more", history: "more", settings: "more", dbsetup: "more" }[route] || route;
  $$(".tabbar a").forEach((a) => a.classList.toggle("on", a.dataset.tab === tab));
  document.body.classList.toggle("wide", route === "edit");
  if (route !== "jobs") S.select = null;
  window.scrollTo(0, 0);
  try { await (views[route] || views.home)(arg); }
  catch (e) { view.innerHTML = `<div class="card">${esc(e.message)}</div>`; }
}
window.addEventListener("hashchange", render);
render();
refreshStatus();
