/* JobBot app: runs in the phone (installed) or any browser. All work happens on the laptop. */
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const view = $("#view");

const S = {
  token: localStorage.getItem("jb_token") || "",
  status: null,
  task: { id: null, since: 0, lines: [], state: "idle" },
  jobsFilter: localStorage.getItem("jb_filter") || "ready",
  chat: JSON.parse(localStorage.getItem("jb_chat") || "[]"),
  chatModel: localStorage.getItem("jb_chat_model") || "",
  chatResume: localStorage.getItem("jb_chat_resume") === "1",
  chatBusy: false,
  installEvt: null,
};

// login link from the QR code: /?token=...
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
  try {
    r = await fetch("/api" + path, { ...opts, headers });
  } catch (e) {
    setOnline(false);
    throw new Error("Can't reach your laptop");
  }
  setOnline(true);
  if (r.status === 401) { logout(); throw new Error("Please log in again"); }
  if (!r.ok) {
    let m = r.statusText;
    try { m = (await r.json()).detail || m; } catch {}
    throw new Error(typeof m === "string" ? m : JSON.stringify(m));
  }
  return (r.headers.get("content-type") || "").includes("json") ? r.json() : r.text();
}
const post = (p, b) => api(p, { method: "POST", body: JSON.stringify(b || {}) });
const put = (p, b) => api(p, { method: "PUT", body: JSON.stringify(b) });
const dl = (p) => `/api${p}${p.includes("?") ? "&" : "?"}token=${encodeURIComponent(S.token)}`;

function md(text) {
  // tiny markdown renderer for resume previews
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
async function copy(text) {
  try { await navigator.clipboard.writeText(text); toast("Copied"); }
  catch { toast("Copy failed: long-press the text to copy", true); }
}

function logout() {
  localStorage.removeItem("jb_token");
  S.token = "";
  render();
}

// ---------------- status polling ----------------
async function refreshStatus() {
  if (!S.token) return;
  try {
    S.status = await api("/status");
    const c = $("#conn"), st = S.status;
    c.className = "conn " + (st.ollama_ok && st.model_installed ? "ok" : st.ollama_ok ? "warn" : "bad");
    $("#connText").textContent = st.task.state === "running" ? "working…" : st.ollama_ok ? "laptop online" : "Ollama off";
    const b = $("#learnBadge");
    b.textContent = st.learning.pending;
    b.classList.toggle("hidden", !st.learning.pending);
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
    if (box) {
      box.textContent = S.task.lines.join("\n") || "No activity yet.";
      box.scrollTop = box.scrollHeight;
    }
    updateTaskUI();
    if (was === "running" && t.state !== "running") {
      toast(t.state === "done" ? `✔ ${t.label}` : `${t.label}: ${t.state}`, t.state === "error");
      refreshStatus();
      if (location.hash.startsWith("#jobs") || location.hash.startsWith("#learn")) render();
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

views.home = async () => {
  const st = S.status || (await api("/status").catch(() => null)) || {};
  S.status = st;
  const c = st.counts || {};
  const stat = (k, label) => `<a class="stat" href="#jobs" data-f="${k}"><b>${c[k] ?? 0}</b><span>${label}</span></a>`;
  view.innerHTML = `
    <div class="card">
      <div class="row between"><b>Laptop</b><span class="muted">${esc(st.server_time || "")}</span></div>
      <p class="muted" style="margin:6px 0 0">
        ${st.ollama_ok ? "✅ Ollama running" : "❌ Ollama not reachable: open the Ollama app on the laptop"}<br>
        🤖 Model: <b>${esc(st.model || "?")}</b> ${st.model_installed === false ? "⚠️ not installed" : ""}<br>
        ⏱ Auto search: ${st.auto_run_every_hours ? `every ${st.auto_run_every_hours} h` : "off"}
      </p>
    </div>
    <div class="grid">${stat("ready", "Ready")}${stat("applied", "Applied")}${stat("interview", "Interview")}${stat("offer", "Offer")}</div>
    ${st.learning?.pending ? `<a class="card row between" href="#learn" style="text-decoration:none;color:var(--text);margin-top:12px">
        <span>🧠 <b>${st.learning.pending}</b> lesson(s) waiting for your approval</span><span>›</span></a>` : ""}
    <p></p>
    <button class="primary big" id="runBtn" data-needs-idle>🔍 Find &amp; tailor new jobs</button>
    <p></p>
    <div class="row">
      <a class="btn" style="flex:1" href="#tailor">📋 Paste a job</a>
      <button class="danger hidden" id="stopBtn" style="flex:1">■ Stop</button>
    </div>
    <h2>Activity</h2>
    <p class="muted" id="taskLabel">Idle</p>
    <div class="console" id="log">${esc(S.task.lines.join("\n")) || "No activity yet."}</div>`;
  $$(".stat").forEach((a) => (a.onclick = () => { S.jobsFilter = a.dataset.f; localStorage.setItem("jb_filter", S.jobsFilter); }));
  $("#runBtn").onclick = () => startTask("/run");
  $("#stopBtn").onclick = async () => { try { toast((await post("/stop")).message); } catch (e) { toast(e.message, true); } };
  const box = $("#log"); box.scrollTop = box.scrollHeight;
  updateTaskUI();
  pollTask();
};

views.jobs = async () => {
  const filters = [["ready", "Ready"], ["applied", "Applied"], ["interview", "Interview"], ["offer", "Offer"], ["rejected", "Rejected"], ["skipped", "Skipped"], ["all", "All"]];
  view.innerHTML = `<div class="row between"><h1>Jobs</h1><a class="btn small" href="#tailor">+ Paste a job</a></div>
    <div class="chips">${filters.map(([k, l]) => `<button class="chip ${S.jobsFilter === k ? "on" : ""}" data-f="${k}">${l}</button>`).join("")}</div>
    <div id="list"><p class="muted">Loading…</p></div>`;
  $$(".chip").forEach((b) => (b.onclick = () => { S.jobsFilter = b.dataset.f; localStorage.setItem("jb_filter", S.jobsFilter); views.jobs(); }));
  try {
    const jobs = await api(`/jobs?status=${S.jobsFilter}`);
    $("#list").innerHTML = jobs.length ? jobs.map((j) => `
      <a class="card job" href="#job/${j.id}">
        <div class="score ${scoreCls(+j.score)}">${esc(j.score || "–")}</div>
        <div class="info"><div class="t">${esc(j.title)}</div>
          <div class="s">${esc(j.company)} · ${esc(j.location || j.source)}</div>
          <div class="s"><span class="pill ${j.status}">${j.status}</span> ${esc(j.date)} ${j.note ? "· " + esc(j.note) : ""}</div></div>
        <span class="muted">›</span>
      </a>`).join("") : `<div class="card muted">Nothing here yet. ${S.jobsFilter === "ready" ? "Tap <b>Find &amp; tailor new jobs</b> on Home." : ""}</div>`;
  } catch (e) { $("#list").innerHTML = `<div class="card">${esc(e.message)}</div>`; }
};

views.job = async (id) => {
  view.innerHTML = `<p class="muted">Loading…</p>`;
  let j;
  try { j = await api(`/jobs/${id}`); } catch (e) { view.innerHTML = `<div class="card">${esc(e.message)}</div>`; return; }
  const a = j.analysis || {}, fc = j.fact_check || {};
  const statusBtns = ["applied", "interview", "offer", "rejected", "skipped"].map((s) =>
    `<button class="small ${j.status === s ? "primary" : ""}" data-s="${s}">${{ applied: "✅ Applied", interview: "🎤 Interview", offer: "🎉 Offer", rejected: "✖ Rejected", skipped: "⏭ Skip" }[s]}</button>`).join("");
  const fb = (kind) => `<div class="row" style="margin-top:8px">
      <button class="small" data-fb="${kind}" data-r="up">👍</button><button class="small" data-fb="${kind}" data-r="down">👎</button>
      <input class="small" style="flex:1;min-width:120px" placeholder="What should improve? (teaches the bot)" data-fbc="${kind}"></div>`;
  view.innerHTML = `
    <a href="#jobs" class="muted" style="text-decoration:none">‹ Jobs</a>
    <div class="row" style="margin-top:8px;align-items:flex-start">
      <div class="score ${scoreCls(+j.score)}">${esc(j.score || "–")}</div>
      <div style="flex:1;min-width:0"><h1 style="margin:0">${esc(j.title)}</h1>
        <div class="muted">${esc(j.company)} · ${esc(j.location || j.source)} · <span class="pill ${j.status}">${j.status}</span></div></div>
    </div>
    <div class="card" style="margin-top:12px">
      <p>${esc(a.reason || "No analysis.")}</p>
      ${a.matching_skills?.length ? `<div>${a.matching_skills.map((s) => `<span class="tag">${esc(s)}</span>`).join("")}</div>` : ""}
      ${a.missing_skills?.length ? `<div style="margin-top:6px"><span class="muted">Missing:</span> ${a.missing_skills.map((s) => `<span class="tag miss">${esc(s)}</span>`).join("")}</div>` : ""}
      ${fc.fabricated_claims?.length ? `<p style="color:var(--yellow);margin-top:10px">⚠️ Fact-check flagged: ${esc(fc.fabricated_claims.join("; "))}. Read the resume before sending.</p>` : ""}
      ${fc.auto_removed?.length ? `<p class="muted" style="margin-top:6px">Auto-removed unsupported text: ${esc(fc.auto_removed.join(" | "))}</p>` : ""}
      ${fb("score")}
    </div>
    <div class="row">
      ${j.url?.startsWith("http") ? `<a class="btn primary" style="flex:1" href="${esc(j.url)}" target="_blank" rel="noopener">Open job posting ↗</a>` : ""}
      ${j.has_files ? `<a class="btn" style="flex:1" href="${dl(`/jobs/${id}/resume.docx`)}">⬇ Resume .docx</a>` : ""}
      ${j.has_files ? `<button style="flex:1" id="copyCover">📋 Copy cover letter</button>` : ""}
      ${!j.has_files && j.can_tailor ? `<button class="primary" style="flex:1" id="tailorAnyway" data-needs-idle>✍️ Tailor anyway</button>` : ""}
    </div>
    <h2>Status</h2>
    <div class="row">${statusBtns}</div>
    <input id="note" placeholder="Note (e.g. interview on Monday)" value="${esc(j.note || "")}" style="margin-top:8px">
    ${j.has_files ? `
    <div class="seg"><button class="on" data-t="resume">Resume</button><button data-t="cover">Cover letter</button><button data-t="jd">Job</button></div>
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
    `<h2>Job description</h2><div class="letter">${esc(j.description || "No description saved.")}</div>`}`;

  $$("[data-s]").forEach((b) => (b.onclick = async () => {
    try { await put(`/jobs/${id}/status`, { status: b.dataset.s, note: $("#note").value }); toast(`Marked ${b.dataset.s}`); views.job(id); refreshStatus(); }
    catch (e) { toast(e.message, true); }
  }));
  $$("[data-fb]").forEach((b) => (b.onclick = async () => {
    const kind = b.dataset.fb, c = $(`[data-fbc="${kind}"]`);
    try { await post(`/jobs/${id}/feedback`, { kind, rating: b.dataset.r, comment: c.value }); c.value = ""; toast("Thanks! The bot will learn from this."); refreshStatus(); }
    catch (e) { toast(e.message, true); }
  }));
  $$(".seg button").forEach((b) => (b.onclick = () => {
    $$(".seg button").forEach((x) => x.classList.toggle("on", x === b));
    ["resume", "cover", "jd"].forEach((t) => $(`#tab-${t}`).classList.toggle("hidden", t !== b.dataset.t));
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
  if ($("#copyCover")) $("#copyCover").onclick = () => copy($("#coverEdit").value);
  if ($("#tailorAnyway")) $("#tailorAnyway").onclick = () => startTask(`/jobs/${id}/tailor`);
  updateTaskUI();
};

views.tailor = () => {
  view.innerHTML = `
    <a href="#jobs" class="muted" style="text-decoration:none">‹ Jobs</a>
    <h1>Paste a job</h1>
    <p class="muted">Found a job on LinkedIn, Naukri or a company site? Paste it here; your laptop scores it and tailors your resume.</p>
    <label>Job title</label><input id="t" placeholder="e.g. Backend Developer (Node.js)">
    <label>Company</label><input id="c" placeholder="e.g. Acme">
    <label>Job link (optional)</label><input id="u" placeholder="https://…" inputmode="url">
    <label>Full job description</label><textarea id="d" style="min-height:260px" placeholder="Paste the whole description here"></textarea>
    <p></p><button class="primary big" id="go" data-needs-idle>✍️ Score &amp; tailor</button>`;
  $("#go").onclick = () => startTask("/tailor", { title: $("#t").value || "Target role", company: $("#c").value || "Company", url: $("#u").value, description: $("#d").value });
  updateTaskUI();
};

// ---------------- terminal (chat with Ollama) ----------------
async function ensureStatus() {
  if (!S.status) S.status = await api("/status").catch(() => null);
  return S.status || {};
}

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
    line("sys", "", `JobBot terminal · model: ${S.chatModel} · runs on your laptop`);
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
    if (text === "/help") { line("sys", "", "/clear  clear history\n/model <name>  switch model\n/models  list models\nTick 'resume' to give the model your resume as context."); return; }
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
      if (!r.ok) throw new Error((await r.text()) || r.statusText);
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
    <h2>Build my own model</h2>
    <div class="card">
      <p class="muted">Creates a custom Ollama model on your laptop: <b>${esc(st.model || "")}</b> + JobBot persona + your ${approved.length} active lesson(s).
      You can then pick it in the terminal or in Settings. You can rebuild it any time.</p>
      <label>Model name</label><input id="mname" value="jobbot">
      <p></p><button class="primary big" id="build" data-needs-idle>🛠 Build custom model</button>
    </div>
    <h2>Training data</h2>
    <div class="card">
      <p class="muted">Your approved edits saved as a dataset (JSONL) for real fine-tuning later on stronger hardware.</p>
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
views.settings = async () => {
  view.innerHTML = `<p class="muted">Loading…</p>`;
  let data, resume, conn;
  try { [data, resume, conn] = await Promise.all([api("/settings"), api("/resume"), api("/connect")]); }
  catch (e) { view.innerHTML = `<div class="card">${esc(e.message)}</div>`; return; }
  const s = data.settings, list = (a) => (a || []).join(", ");
  view.innerHTML = `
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
    </div>
    <div class="card">
      <h3 style="margin-top:0">Matching</h3>
      <label>Minimum fit score to tailor: <b id="msv">${s.matching.min_score}</b></label>
      <input type="range" id="ms" min="30" max="95" step="5" value="${s.matching.min_score}">
      <label>Max jobs to tailor per run</label><input id="mx" type="number" min="1" max="30" value="${s.matching.max_jobs_to_tailor}">
      <label>Auto search every N hours (0 = off)</label><input id="auto" type="number" min="0" max="72" value="${s.schedule.auto_run_every_hours}">
      <label class="check" style="margin-top:12px"><input type="checkbox" id="vf" ${s.matching.verify_no_fabrication ? "checked" : ""}> Fact-check every tailored resume</label>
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
    try {
      await put("/settings", {
        search: { keywords: csv($("#kw").value), locations: csv($("#loc").value), exclude_title_words: csv($("#ex").value),
                  sources: $$("[data-src]").filter((c) => c.checked).map((c) => c.dataset.src) },
        jobspy: { enabled: $("#jobspy").checked },
        matching: { min_score: +$("#ms").value, max_jobs_to_tailor: +$("#mx").value, verify_no_fabrication: $("#vf").checked },
        schedule: { auto_run_every_hours: +$("#auto").value },
        ollama: { model: $("#model").value, num_ctx: +$("#ctx").value },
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
  const [route, arg] = (location.hash.slice(1) || "home").split("/");
  $("#tabbar").classList.toggle("hidden", !S.token);
  if (!S.token) return views.login();
  const tab = { job: "jobs", tailor: "jobs" }[route] || route;
  $$(".tabbar a").forEach((a) => a.classList.toggle("on", a.dataset.tab === tab));
  window.scrollTo(0, 0);
  try { await (views[route] || views.home)(arg); }
  catch (e) { view.innerHTML = `<div class="card">${esc(e.message)}</div>`; }
}
window.addEventListener("hashchange", render);
render();
refreshStatus();
