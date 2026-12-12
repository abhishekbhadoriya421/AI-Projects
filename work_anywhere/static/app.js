// Work Anywhere: phone remote for Claude Code running on the laptop.
const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

// token: from ?t= once, then remembered on the phone
const qp = new URLSearchParams(location.search);
if (qp.get("t")) { localStorage.token = qp.get("t"); history.replaceState(null, "", "/"); }
const state = { chat: localStorage.chat || null, seen: 0, poll: null, path: "", project: localStorage.project || "" };

async function api(url, opts = {}) {
  const r = await fetch(url, { ...opts, headers: { "x-token": localStorage.token || "", "Content-Type": "application/json" } });
  if (r.status === 401) { $("#login").classList.remove("hidden"); throw new Error("Not connected"); }
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.detail || `Error ${r.status}`);
  return j;
}
function toast(msg) { const t = $("#toast"); t.textContent = msg; t.classList.remove("hidden"); clearTimeout(t._h); t._h = setTimeout(() => t.classList.add("hidden"), 3500); }

// ---------- tiny markdown (code blocks, inline code, bold, lists, headings) ----------
function md(src) {
  const parts = String(src).split(/```(\w*)\n?([\s\S]*?)```/g);
  let html = "";
  for (let i = 0; i < parts.length; i += 3) {
    html += esc(parts[i]).replace(/`([^`]+)`/g, "<code>$1</code>").replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>")
      .replace(/^#{1,4} (.*)$/gm, "<b>$1</b>").replace(/^\s*[-*] (.*)$/gm, "• $1")
      .split(/\n{2,}/).map((p) => `<p>${p.replace(/\n/g, "<br>")}</p>`).join("");
    if (parts[i + 2] !== undefined) html += `<pre><code>${esc(parts[i + 2])}</code></pre>`;
  }
  return html;
}

// ---------- navigation ----------
document.querySelectorAll("nav button").forEach((b) => b.onclick = () => show(b.dataset.view));
function show(v) {
  document.querySelectorAll("nav button").forEach((b) => b.classList.toggle("on", b.dataset.view === v));
  document.querySelectorAll(".view").forEach((s) => s.classList.toggle("hidden", s.id !== "v-" + v));
  if (v === "files" && !$("#tree").childElementCount) loadTree(state.project);
  if (v === "changes") loadChanges();
}

// ---------- startup ----------
async function boot() {
  if (!localStorage.token) { $("#login").classList.remove("hidden"); return; }
  const info = await api("/api/info");
  $("#project").innerHTML = `<option value="">📁 ${esc(info.workspace_name)} (everything)</option>` +
    info.projects.map((p) => `<option value="${esc(p)}">📁 ${esc(p)}</option>`).join("");
  if (!info.projects.includes(state.project)) state.project = "";
  $("#project").value = state.project;
  $("#mode").value = localStorage.mode || "edit";
  showLimits(info.limits);
  if (!info.claude) toast("Claude Code was not found on the laptop: set claude_path in config.json.");
  if (state.chat) openChat(state.chat); else renderEmpty();
}
$("#btn-login").onclick = () => { localStorage.token = $("#token").value.trim(); $("#login").classList.add("hidden"); boot().catch((e) => toast(e.message)); };
$("#project").onchange = () => {
  state.project = localStorage.project = $("#project").value;
  loadTree(state.project); if (!$("#v-changes").classList.contains("hidden")) loadChanges();
  newChat();
};
$("#mode").onchange = () => localStorage.mode = $("#mode").value;

function showLimits(l) {
  const w = l && l.five_hour;
  if (!w || w.used == null) return;
  const pct = Math.round(w.used * 100);
  const el = $("#limit");
  el.textContent = `${pct}% used` + (w.resets ? ` · resets ${new Date(w.resets * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}` : "");
  el.className = pct >= 90 ? "bad" : pct >= 70 ? "warn" : "";
}

// ---------- Claude chat ----------
function renderEmpty() {
  $("#msgs").innerHTML = `<div class="empty">Tell Claude what to do in <b>${esc(state.project || "the whole workspace")}</b>.<br><br>
    It works on the laptop, in that folder, and reports back here.<br>
    <small>Plan only: it looks and proposes, changes nothing.<br>Edit files: it may change files.<br>
    Full access: it may also run commands (tests, installs, git).</small></div>`;
}
function newChat() {
  stopPoll(); state.chat = null; localStorage.removeItem("chat"); state.seen = 0;
  $("#chat-title").textContent = "New task"; $("#chat-list").classList.add("hidden"); $("#msgs").classList.remove("hidden");
  renderEmpty(); setWorking(false);
}
$("#btn-new").onclick = newChat;

$("#btn-chats").onclick = async () => {
  const list = $("#chat-list");
  if (!list.classList.contains("hidden")) { list.classList.add("hidden"); $("#msgs").classList.remove("hidden"); return; }
  const { chats } = await api("/api/chats");
  list.innerHTML = chats.length ? chats.map((c) => `<div class="item" data-id="${c.id}"><span class="dot ${c.status}"></span>
      <div class="grow"><div class="ellipsis">${esc(c.title)}</div><div class="sub">📁 ${esc(c.project || "workspace")} · ${esc(c.updated)}</div></div>
      <button class="ghost del" data-id="${c.id}">🗑</button></div>`).join("") : `<div class="empty">No conversations yet.</div>`;
  list.classList.remove("hidden"); $("#msgs").classList.add("hidden");
};
$("#chat-list").onclick = async (e) => {
  const del = e.target.closest(".del");
  if (del) {
    e.stopPropagation();
    if (!confirm("Delete this conversation from the app? (Files Claude changed stay as they are.)")) return;
    try { await api("/api/chats/" + del.dataset.id, { method: "DELETE" }); del.closest(".item").remove(); if (state.chat === del.dataset.id) newChat(); }
    catch (err) { toast(err.message); }
    return;
  }
  const it = e.target.closest(".item"); if (!it) return;
  $("#chat-list").classList.add("hidden"); $("#msgs").classList.remove("hidden");
  openChat(it.dataset.id);
};

async function openChat(id) {
  stopPoll(); state.chat = id; localStorage.chat = id; state.seen = 0; $("#msgs").innerHTML = "";
  try { await pull(); } catch (e) { toast(e.message); newChat(); }
}

function addEvent(ev) {
  const box = $("#msgs");
  if (ev.kind === "tool_result") {
    const t = box.querySelector(`.tool[data-id="${CSS.escape(ev.id || "")}"]`);
    if (t) { t.querySelector(".out").textContent = ev.text || "(no output)"; if (ev.error) t.classList.add("err"); }
    return;
  }
  const d = document.createElement("div");
  if (ev.kind === "user") {
    d.className = "msg user"; d.textContent = ev.text;
    if (ev.files && ev.files.length) d.insertAdjacentHTML("beforeend", `<div class="files">${ev.files.map((f) => `<span class="chip">${fileIcon(f)} ${esc(f)}</span>`).join("")}</div>`);
  }
  else if (ev.kind === "text") { d.className = "msg text"; d.innerHTML = md(ev.text); }
  else if (ev.kind === "tool") {
    d.className = "tool"; d.dataset.id = ev.id || "";
    d.innerHTML = `<b>${esc(ev.name)}</b> ${esc(ev.summary)}<div class="out">…</div>`;
    d.onclick = () => d.classList.toggle("open");
  } else if (ev.kind === "result") {
    d.className = "msg result" + (ev.error ? " err" : "");
    d.innerHTML = `${ev.error ? md(ev.text || "Something went wrong.") : "✓ Done"}<div class="meta">${ev.seconds ?? "?"} s · ${ev.turns ?? "?"} steps · ${ev.t}</div>`;
  } else if (ev.kind === "error") { d.className = "msg error"; d.textContent = ev.text; }
  else return;
  box.appendChild(d);
}

async function pull() {
  const atBottom = $("#msgs").scrollHeight - $("#msgs").scrollTop - $("#msgs").clientHeight < 80;
  const j = await api(`/api/chats/${state.chat}?after=${state.seen}`);
  $("#chat-title").textContent = j.meta.title;
  $("#msgs .working")?.remove();
  j.events.forEach(addEvent);
  state.seen = j.total;
  showLimits(j.limits);
  setWorking(j.working);
  if (j.working) $("#msgs").insertAdjacentHTML("beforeend", `<div class="working">Claude is working</div>`);
  if (atBottom || j.events.length) $("#msgs").scrollTop = $("#msgs").scrollHeight;
  if (j.working && !state.poll) state.poll = setInterval(() => pull().catch(() => {}), 1500);
  if (!j.working) stopPoll();
}
function stopPoll() { clearInterval(state.poll); state.poll = null; }
function setWorking(on) {
  $("#btn-stop").classList.toggle("hidden", !on); $("#btn-send").classList.toggle("hidden", on);
}

$("#composer").onsubmit = async (e) => {
  e.preventDefault();
  const prompt = $("#prompt").value.trim(); if (!prompt && !attachments.length) return;
  $("#btn-send").disabled = true;
  try {
    if (attachments.some((a) => !a.id)) throw new Error("Wait until the files finish uploading.");
    const j = await api("/api/ask", { method: "POST", body: JSON.stringify({ prompt, chat: state.chat, project: state.project, mode: $("#mode").value, attachments: attachments.map((a) => a.id) }) });
    $("#prompt").value = ""; attachments = []; renderAttachments();
    if (j.chat !== state.chat) { state.chat = j.chat; localStorage.chat = j.chat; state.seen = 0; $("#msgs").innerHTML = ""; }
    await pull();
  } catch (err) { toast(err.message); }
  $("#btn-send").disabled = false;
};
$("#btn-stop").onclick = async () => { if (confirm("Stop Claude now?")) { await api("/api/stop", { method: "POST" }).catch((e) => toast(e.message)); setTimeout(() => pull().catch(() => {}), 1000); } };
$("#prompt").addEventListener("input", (e) => { e.target.style.height = "auto"; e.target.style.height = e.target.scrollHeight + "px"; });

// ---------- attachments (image / PDF / Excel) ----------
let attachments = [];   // {name, size, id?, error?, url?}
const fileIcon = (n) => /\.(png|jpe?g|webp|gif)$/i.test(n) ? "🖼" : /\.pdf$/i.test(n) ? "📕" : "📊";
$("#btn-attach").onclick = () => $("#file-in").click();
$("#file-in").onchange = async (e) => {
  const files = [...e.target.files]; e.target.value = "";
  for (const f of files) {
    if (f.size > 25 * 1024 * 1024) { toast(`${f.name} is bigger than 25 MB`); continue; }
    const a = { name: f.name, size: f.size, url: f.type.startsWith("image/") ? URL.createObjectURL(f) : null };
    attachments.push(a); renderAttachments();
    try {
      const r = await fetch("/api/upload?name=" + encodeURIComponent(f.name), { method: "POST", body: f, headers: { "x-token": localStorage.token || "" } });
      const j = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(j.detail || `Upload failed (${r.status})`);
      a.id = j.id; a.info = j;
      if (j.warning) toast(j.warning);
    } catch (err) { toast(`${f.name}: ${err.message}`); attachments = attachments.filter((x) => x !== a); }
    renderAttachments();
  }
};
function renderAttachments() {
  $("#attach-list").innerHTML = attachments.map((a, i) => `<span class="chip${a.id ? "" : " busy"}">
    ${a.url ? `<img src="${a.url}" alt="">` : fileIcon(a.name)} <span class="ellipsis">${esc(a.name)}</span>
    <small>${a.id ? (a.info && a.info.sheets ? a.info.sheets.length + " sheet(s)" : size(a.size)) : "uploading…"}</small>
    <button type="button" class="ghost x" data-i="${i}">✕</button></span>`).join("");
}
$("#attach-list").onclick = (e) => { const x = e.target.closest(".x"); if (x) { attachments.splice(+x.dataset.i, 1); renderAttachments(); } };

// ---------- files ----------
async function loadTree(path) {
  state.path = path || "";
  $("#viewer").classList.add("hidden");
  const j = await api("/api/tree?path=" + encodeURIComponent(state.path)).catch((e) => (toast(e.message), null));
  if (!j) return;
  const parts = j.path ? j.path.split("/") : [];
  $("#crumbs").innerHTML = `<a href="#" data-p="">🏠</a>` + parts.map((p, i) => ` / <a href="#" data-p="${esc(parts.slice(0, i + 1).join("/"))}">${esc(p)}</a>`).join("");
  $("#tree").innerHTML = (j.path ? `<div class="item" data-up="1">⬆️ <span class="grow">..</span></div>` : "") +
    j.items.map((i) => `<div class="item" data-name="${esc(i.name)}" data-dir="${i.dir ? 1 : ""}">${i.dir ? "📁" : "📄"}
      <span class="grow ellipsis">${esc(i.name)}</span><span class="sub">${i.dir ? "" : size(i.size) + " · "}${esc(i.mtime)}</span></div>`).join("") ||
    `<div class="empty">Empty folder</div>`;
}
const size = (n) => n < 1024 ? n + " B" : n < 1048576 ? (n / 1024).toFixed(1) + " KB" : (n / 1048576).toFixed(1) + " MB";
$("#crumbs").onclick = (e) => { const a = e.target.closest("a"); if (a) { e.preventDefault(); loadTree(a.dataset.p); } };
$("#tree").onclick = (e) => {
  const it = e.target.closest(".item"); if (!it) return;
  if (it.dataset.up) return loadTree(state.path.split("/").slice(0, -1).join("/"));
  const p = (state.path ? state.path + "/" : "") + it.dataset.name;
  it.dataset.dir ? loadTree(p) : openFile(p);
};
async function openFile(p) {
  const j = await api("/api/file?path=" + encodeURIComponent(p)).catch((e) => (toast(e.message), null));
  if (!j) return;
  state.file = p;
  $("#file-name").textContent = p.split("/").pop();
  const body = $("#file-body");
  if (j.image) body.innerHTML = `<img alt="" src="/api/raw?path=${encodeURIComponent(p)}&t=${encodeURIComponent(localStorage.token)}">`;
  else if (j.text === undefined) body.innerHTML = `<div class="empty">${j.binary ? "Binary file" : "File too big to show"} (${size(j.size)})</div>`;
  else body.innerHTML = `<div class="code">${j.text.split("\n").map((l, i) => `<div class="ln"><i>${i + 1}</i><span>${esc(l) || " "}</span></div>`).join("")}</div>`;
  body.scrollTop = 0;
  $("#viewer").classList.remove("hidden");
}
$("#btn-back").onclick = () => $("#viewer").classList.add("hidden");
$("#btn-askfile").onclick = () => {
  const rel = state.project && state.file.startsWith(state.project + "/") ? state.file.slice(state.project.length + 1) : state.file;
  show("claude"); $("#chat-list").classList.add("hidden"); $("#msgs").classList.remove("hidden");
  $("#prompt").value = `In @${rel}: `; $("#prompt").focus();
};
$("#btn-find").onclick = () => { $("#find").classList.toggle("hidden"); $("#find").focus(); };
let findTimer;
$("#find").oninput = () => {
  clearTimeout(findTimer);
  findTimer = setTimeout(async () => {
    const q = $("#find").value.trim(); if (q.length < 2) return loadTree(state.path);
    const j = await api(`/api/search?q=${encodeURIComponent(q)}&path=${encodeURIComponent(state.project)}`).catch(() => null);
    if (!j) return;
    $("#tree").innerHTML = j.results.map((r) => `<div class="item found" data-p="${esc(r)}">📄 <span class="grow ellipsis">${esc(r)}</span></div>`).join("") || `<div class="empty">No file found</div>`;
    $("#tree").querySelectorAll(".found").forEach((el) => el.onclick = (e) => { e.stopPropagation(); openFile(el.dataset.p); });
  }, 300);
};

// ---------- changes (git) ----------
async function loadChanges() {
  $("#diff").classList.add("hidden");
  const j = await api("/api/changes?path=" + encodeURIComponent(state.project)).catch((e) => (toast(e.message), null));
  if (!j) return;
  $("#changes").innerHTML = (j.files.length ? j.files.map((f) => `<div class="item" data-f="${esc(f.path)}"><span class="st">${esc(f.status)}</span>
      <span class="grow ellipsis">${esc(f.path)}</span></div>`).join("") : `<div class="empty">No uncommitted changes.</div>`) +
    (j.log.length ? `<div class="log"><b>Recent commits</b>\n${esc(j.log.join("\n"))}</div>` : "");
}
$("#btn-refresh").onclick = loadChanges;
$("#changes").onclick = async (e) => {
  const it = e.target.closest(".item[data-f]"); if (!it) return;
  const j = await api(`/api/diff?file=${encodeURIComponent(it.dataset.f)}&path=${encodeURIComponent(state.project)}`).catch((er) => (toast(er.message), null));
  if (!j) return;
  $("#diff-name").textContent = it.dataset.f;
  $("#diff-body").innerHTML = (j.diff || "(no text changes)").split("\n").map((l) =>
    `<span class="${l.startsWith("+") && !l.startsWith("+++") ? "a" : l.startsWith("-") && !l.startsWith("---") ? "d" : l.startsWith("@@") ? "h" : ""}">${esc(l) || " "}</span>`).join("\n");
  $("#diff").classList.remove("hidden");
};
$("#btn-dback").onclick = () => $("#diff").classList.add("hidden");

// refresh when the app comes back to the foreground
document.addEventListener("visibilitychange", () => { if (!document.hidden && state.chat) pull().catch(() => {}); });
if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js");
boot().catch((e) => toast(e.message));
