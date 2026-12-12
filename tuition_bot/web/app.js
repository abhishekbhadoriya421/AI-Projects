"use strict";
/* AI Tuition phone app: chat with the tutor, quizzes, progress, plan, resume, settings. */

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const S = {
  token: localStorage.getItem("tt_token") || "", state: null, dash: null, view: "learn",
  busy: false, msgs: [], quiz: null, qi: 0, answers: [], draft: null,
};
const TYPING = '<span class="typing"><i></i><i></i><i></i></span>';
const sleep = ms => new Promise(r => setTimeout(r, ms));

// ---------------- small helpers ----------------
function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function el(html) { const t = document.createElement("template"); t.innerHTML = html.trim(); return t.content.firstElementChild; }
let toastTimer = null;
function toast(msg, ms = 2800) {
  const t = $("#toast"); t.textContent = msg; t.hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => { t.hidden = true; }, ms);
}
function modelName(m) {
  if (!m) return "";
  if (m.startsWith("claude-")) {
    const parts = m.replace("claude-", "").split("-");
    const name = parts[0][0].toUpperCase() + parts[0].slice(1);
    return `Claude ${name} ${parts.slice(1).join(".")}`.trim();
  }
  return `local · ${m.replace(":", " ")}`;
}
function pct(v) { return v == null ? "–" : `${Math.round(v)}%`; }

// ---------------- markdown (safe: everything is escaped first) ----------------
function inline(s) {
  const codes = [];
  s = s.replace(/`([^`]+)`/g, (m, c) => { codes.push(c); return `\u0000${codes.length - 1}\u0000`; });
  s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  s = s.replace(/(^|[\s(])\*([^*\s][^*]*?)\*(?=[\s).,!?:;]|$)/g, "$1<em>$2</em>");
  s = s.replace(/(^|[\s(])_([^_\s][^_]*?)_(?=[\s).,!?:;]|$)/g, "$1<em>$2</em>");
  s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
  return s.replace(/\u0000(\d+)\u0000/g, (m, i) => `<code>${codes[+i]}</code>`);
}
const inlineMd = s => inline(esc(s));
// ---------------- code: highlighting, copy, Termux ----------------
const PY_KW = new Set("False None True and as assert async await break class continue def del elif else except finally for from global if import in is lambda nonlocal not or pass raise return try while with yield match case".split(" "));
const PY_BI = new Set("print len range int str float bool list dict set tuple open enumerate zip sum min max abs sorted type isinstance input map filter round any all super self".split(" "));
function highlight(code, lang) {
  lang = (lang || "").toLowerCase();
  const py = /^(py|python|python3|pycon)$/.test(lang), sh = /^(bash|sh|shell|console|termux|zsh)$/.test(lang);
  if (!py && !sh) return esc(code);
  const re = py
    ? /(#[^\n]*)|("{3}[\s\S]*?"{3}|'{3}[\s\S]*?'{3}|[rRfFbBuU]{0,2}"(?:\\.|[^"\\\n])*"|[rRfFbBuU]{0,2}'(?:\\.|[^'\\\n])*')|\b(\d+(?:\.\d+)?(?:e-?\d+)?)\b|\b([A-Za-z_]\w*)\b/g
    : /((?:^|\s)#[^\n]*)|("(?:\\.|[^"\\])*"|'[^']*')|(^[ \t]*(?:\$ )?[\w.\/-]+)|(\s--?[\w-]+)/gm;
  let out = "", last = 0, m;
  while ((m = re.exec(code))) {
    if (m[0] === "") { re.lastIndex++; continue; }
    out += esc(code.slice(last, m.index));
    const tok = esc(m[0]);
    let cls = "";
    if (m[1]) cls = "c"; else if (m[2]) cls = "s"; else if (m[3]) cls = py ? "n" : "k";
    else if (m[4]) {
      if (!py) cls = "o";
      else if (PY_KW.has(m[4])) cls = "k";
      else if (PY_BI.has(m[4])) cls = "b";
      else if (code[m.index + m[0].length] === "(") cls = "f";
    }
    out += cls ? `<span class="hl-${cls}">${tok}</span>` : tok;
    last = m.index + m[0].length;
  }
  return out + esc(code.slice(last));
}
function isPy(lang) { return /^(py|python|python3)$/i.test(lang || ""); }
function termuxCommand(code) {
  const m = code.match(/^\s*#\s*(?:file|filename|save as|save it as)\s*:?\s*([\w.\/-]+\.py)\b/i);
  const name = m ? m[1] : "lesson.py";
  return { name, cmd: `cat > ${name} << 'PYEOF'\n${code.replace(/\s+$/, "")}\nPYEOF\npython ${name}` };
}
async function copyText(t) {
  try { await navigator.clipboard.writeText(t); return true; }
  catch {
    const ta = document.createElement("textarea"); ta.value = t; ta.style.position = "fixed"; ta.style.opacity = "0";
    document.body.append(ta); ta.select();
    let ok = false; try { ok = document.execCommand("copy"); } catch { ok = false; }
    ta.remove(); return ok;
  }
}
function codeBlock(code, lang) {
  const tm = isPy(lang) ? `<button type="button" class="termux" title="Copy a Termux command that creates this file and runs it">▶ Termux</button>` : "";
  return `<div class="code" data-lang="${esc(lang || "")}"><div class="code-h"><span>${esc(lang || "code")}</span><span class="code-b">${tm}<button type="button" class="copy">Copy</button></span></div><pre><code>${highlight(code, lang)}</code></pre></div>`;
}
// The tutor ends answers with "Quick replies: a | b | c"; the app shows them as buttons.
const QUICK = /\n[ \t>*_]*quick[ -]?repl(?:y|ies)[ \t*_]*:[ \t*_]*([^\n]*)\s*$/i;
function splitQuick(text) {
  const t = String(text || "");
  const m = ("\n" + t).match(QUICK);
  if (!m) return { body: t, quick: [] };
  const quick = m[1].split("|").map(x => x.replace(/[*_`"]/g, "").trim()).filter(x => x && x.length <= 60).slice(0, 4);
  return { body: ("\n" + t).slice(0, m.index).replace(/^\n/, "").trimEnd(), quick };
}
function streamingBody(text) {    // hide a half-written "Quick replies" line while the answer streams in
  return splitQuick(text).body.replace(/\n[ \t>*_]*q(?:u(?:i(?:c(?:k[^\n]*)?)?)?)?$/i, "");
}
const LIST = /^\s*([-*•]|\d+[.)])\s+/;
function md(src) {
  const lines = String(src || "").replace(/\r/g, "").split("\n");
  const out = [];
  let i = 0;
  while (i < lines.length) {
    const L = lines[i];
    let m = L.match(/^\s*```\s*([\w+#.-]*)\s*$/);
    if (m) {
      const buf = []; i++;
      while (i < lines.length && !/^\s*```\s*$/.test(lines[i])) { buf.push(lines[i]); i++; }
      i++; out.push(codeBlock(buf.join("\n"), m[1])); continue;
    }
    m = L.match(/^(#{1,6})\s+(.*)$/);
    if (m) { out.push(`<h4>${inlineMd(m[2])}</h4>`); i++; continue; }
    if (/^\s*\|.*\|\s*$/.test(L) && i + 1 < lines.length && /^\s*\|?[\s:|-]+\|?\s*$/.test(lines[i + 1]) && lines[i + 1].includes("-")) {
      const cells = r => r.trim().replace(/^\||\|$/g, "").split("|").map(c => inlineMd(c.trim()));
      const head = cells(L); i += 2; const rows = [];
      while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) { rows.push(cells(lines[i])); i++; }
      out.push(`<table><tr>${head.map(c => `<th>${c}</th>`).join("")}</tr>${rows.map(r => `<tr>${r.map(c => `<td>${c}</td>`).join("")}</tr>`).join("")}</table>`);
      continue;
    }
    if (LIST.test(L)) {
      const ordered = /^\s*\d+[.)]/.test(L);
      const start = ordered ? parseInt(L.trim(), 10) || 1 : 1;
      const items = [];
      while (i < lines.length && LIST.test(lines[i]) && /^\s*\d+[.)]/.test(lines[i]) === ordered) {
        items.push(lines[i].replace(LIST, "")); i++;
        while (i < lines.length && /^\s{2,}\S/.test(lines[i]) && !LIST.test(lines[i])) { items[items.length - 1] += " " + lines[i].trim(); i++; }
      }
      const tag = ordered ? "ol" : "ul";
      out.push(`<${tag}${ordered && start !== 1 ? ` start="${start}"` : ""}>${items.map(x => `<li>${inlineMd(x)}</li>`).join("")}</${tag}>`);
      continue;
    }
    if (/^\s*>\s?/.test(L)) {
      const buf = [];
      while (i < lines.length && /^\s*>\s?/.test(lines[i])) { buf.push(lines[i].replace(/^\s*>\s?/, "")); i++; }
      out.push(`<blockquote>${buf.map(inlineMd).join("<br>")}</blockquote>`); continue;
    }
    if (/^\s*(---|\*\*\*|___)\s*$/.test(L)) { out.push("<hr>"); i++; continue; }
    if (!L.trim()) { i++; continue; }
    const para = [L]; i++;
    while (i < lines.length && lines[i].trim() && !/^\s*(```|#{1,6}\s|>)/.test(lines[i]) && !LIST.test(lines[i]) && !/^\s*\|.*\|\s*$/.test(lines[i])) { para.push(lines[i]); i++; }
    out.push(`<p>${para.map(inlineMd).join("<br>")}</p>`);
  }
  return out.join("");
}

// ---------------- API ----------------
class ApiError extends Error { constructor(msg, status) { super(msg); this.status = status; } }
async function api(path, opts = {}) {
  const hasBody = opts.body !== undefined;
  const headers = { Authorization: "Bearer " + S.token };
  if (hasBody) headers["Content-Type"] = "application/json";
  let r;
  try {
    r = await fetch("/api" + path, { method: opts.method || (hasBody ? "POST" : "GET"), headers, body: hasBody ? JSON.stringify(opts.body) : undefined });
  } catch (e) { throw new ApiError("Can't reach your laptop. Check Tailscale and that AI Tuition is running.", 0); }
  let data = null;
  try { data = await r.json(); } catch { data = null; }
  if (r.status === 401) { showLogin("That access key was not accepted."); throw new ApiError("Wrong access key", 401); }
  if (r.status === 503 && data && data.detail === "setup_required") { showSetup(); throw new ApiError("Database setup needed", 503); }
  if (!r.ok) throw new ApiError((data && data.detail) || `Error ${r.status}`, r.status);
  return data;
}

// ---------------- theme ----------------
function applyTheme(t) {
  t = t || "light";
  const dark = t === "dark" || (t === "auto" && matchMedia("(prefers-color-scheme: dark)").matches);
  document.documentElement.dataset.theme = dark ? "dark" : "light";
  document.querySelector('meta[name="theme-color"]').content = dark ? "#171a22" : "#4f46e5";
  localStorage.setItem("tt_theme", t);
}
applyTheme(localStorage.getItem("tt_theme") || "light");

// ---------------- login & setup ----------------
function takeLoginFromHash() {
  const v = location.hash.match(/view=(learn|progress|plan|resume|more)/);
  if (v) S.view = v[1];
  const m = location.hash.match(/login=([\w-]+)/);
  if (m) {
    S.token = m[1]; localStorage.setItem("tt_token", S.token);
    history.replaceState(null, "", location.pathname);
  }
}
function showLogin(msg) { $("#loginLayer").hidden = false; $("#loginErr").textContent = msg || ""; }
function showSetup() { $("#setupLayer").hidden = false; }

$("#loginForm").addEventListener("submit", e => {
  e.preventDefault();
  const k = $("#loginKey").value.trim();
  const m = k.match(/login=([\w-]+)/);
  S.token = m ? m[1] : k;
  localStorage.setItem("tt_token", S.token);
  boot();
});

$("#setupForm").addEventListener("submit", async e => {
  e.preventDefault();
  const btn = $("#setupBtn"); btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> Creating…';
  $("#setupErr").textContent = "";
  try {
    await api("/setup/db", { body: { user: $("#setupUser").value, password: $("#setupPass").value, host: $("#setupHost").value, port: parseInt($("#setupPort").value, 10) || 3306 } });
    $("#setupPass").value = "";
    $("#setupLayer").hidden = true;
    toast("Database ready: 106 topics loaded");
    boot();
  } catch (err) { $("#setupErr").textContent = err.message; }
  btn.disabled = false; btn.textContent = "Create my database";
});

// ---------------- boot ----------------
function setBrain(b) {
  if (!b) return;
  const dot = $("#brainDot");
  dot.className = "brain " + b.active;
  dot.title = b.active === "claude" ? `Tutor: ${modelName(b.model)}` : b.active === "local" ? `Tutor: local model (${b.model}). Add a Claude key in More.` : "No AI available";
}
async function refreshState() {
  try { S.state = await api("/state"); setBrain(S.state.brain); } catch { /* shown elsewhere */ }
}
function updateTopicChip() {
  const cur = S.dash && S.dash.current;
  const chip = $("#topicChip");
  if (!cur) { chip.hidden = true; return; }
  chip.hidden = false;
  chip.textContent = `W${cur.week_no} · ${cur.topic}`;
}
async function refreshDash() {
  try { S.dash = await api("/dashboard"); updateTopicChip(); setBrain(S.dash.brain); } catch { /* ignore */ }
  return S.dash;
}

async function boot() {
  takeLoginFromHash();
  if (!S.token) { showLogin(); return; }
  $("#loginLayer").hidden = true;
  try { S.state = await api("/state"); }
  catch (e) { if (e.status !== 401) toast(e.message, 5000); return; }
  setBrain(S.state.brain);
  if (!localStorage.getItem("tt_theme_set") && S.state.settings.theme) applyTheme(S.state.settings.theme);
  if (!S.state.db.ready) { showSetup(); return; }
  $("#setupLayer").hidden = true;
  await refreshDash();
  await loadChat();
  show(S.view);
}

// ---------------- views ----------------
function show(view) {
  S.view = view;
  $$(".view").forEach(v => { v.hidden = v.id !== view; });
  $$("#tabs button").forEach(b => b.classList.toggle("on", b.dataset.view === view));
  if (view === "progress") renderProgress();
  if (view === "plan") renderPlan();
  if (view === "resume") renderResume();
  if (view === "more") renderMore();
  if (view === "learn") scrollBottom(true);
}
$("#tabs").addEventListener("click", e => { const b = e.target.closest("button[data-view]"); if (b) show(b.dataset.view); });
$("#topicChip").addEventListener("click", () => show("plan"));

// ---------------- chat ----------------
function scrollBottom(force) {
  const box = $("#msgs");
  if (force || box.scrollHeight - box.scrollTop - box.clientHeight < 160) box.scrollTop = box.scrollHeight;
}
function noteClass(m) {
  if (m.kind === "quiz") return "quiz";
  return /fail|error|can't|cannot|isn't available|rejected|too low|not reachable/i.test(m.content) ? "error" : "";
}
function userEl(text) {
  text = text.replace(/\[image: chat_files\/[\w.\-]+\]/g, "🖼 (image sent)");
  return el(`<div class="msg user">${text.includes("```") ? md(text) : esc(text)}</div>`);
}
function msgEl(m, isLast) {
  if (m.role === "user") return userEl(m.content);
  if (m.role === "note") return el(`<div class="msg note ${noteClass(m)}">${esc(m.content)}</div>`);
  const { body, quick } = splitQuick(m.content);
  const d = el(`<div class="msg assistant" data-id="${m.id}"></div>`);
  d.innerHTML = md(body) + `<div class="acts">${m.model ? `<span class="meta">${esc(modelName(m.model))}</span>` : "<span></span>"}
      <span><button type="button" data-mact="copy" aria-label="Copy answer">📋</button><button type="button" data-mact="listen" aria-label="Read aloud">🔊</button>${isLast ? '<button type="button" data-mact="retry" aria-label="Answer again">↻</button>' : ""}</span></div>`;
  if (isLast && quick.length) {
    const q = el(`<div class="quick">${quick.map(x => `<button type="button" class="chip" data-cmd="${esc(x)}">${esc(x)}</button>`).join("")}</div>`);
    const wrap = document.createElement("div"); wrap.className = "msg-wrap"; wrap.append(d, q); return wrap;
  }
  return d;
}
function welcomeCard() {
  const cur = S.dash && S.dash.current;
  const b = S.state && S.state.brain;
  const hint = b && b.active !== "claude"
    ? `<p class="small muted">${b.active === "local" ? "Using the slow local model for now (answers can take minutes)." : "No AI is available yet."} Add your Claude API key in <b>More → Tutor</b> for the best lessons.</p>` : "";
  return el(`<div class="welcome">
    <h3>${S.dash && S.dash.studied_today ? "Welcome back" : "Ready to learn?"}</h3>
    ${cur ? `<div class="small muted">Week ${cur.week_no} · ${esc(cur.module)}</div><div><b>${esc(cur.topic)}</b></div>` : ""}
    ${hint}
    <button type="button" class="btn primary" data-cmd="Start today's lesson">▶ Start today's lesson</button>
  </div>`);
}
function renderMsgs() {
  const box = $("#msgs");
  box.innerHTML = "";
  const n = new Date();
  const today = `${n.getFullYear()}-${String(n.getMonth() + 1).padStart(2, "0")}-${String(n.getDate()).padStart(2, "0")}`;
  const hasToday = S.msgs.some(m => String(m.created_at).slice(0, 10) === today && m.role === "user");
  const lastIdx = S.msgs.length - 1;
  S.msgs.forEach((m, i) => box.append(msgEl(m, i === lastIdx && m.role === "assistant")));
  if (lastIdx >= 0 && S.msgs[lastIdx].role === "user" && !S.busy)
    box.append(el('<div class="quick"><button type="button" class="chip" data-action="retry">↻ Answer again</button></div>'));
  if (!hasToday) box.append(welcomeCard());
  scrollBottom(true);
}
async function loadChat() {
  let d;
  try { d = await api("/chat?limit=150"); } catch (e) { if (e.status === 0) toast(e.message, 5000); return; }
  S.msgs = d.messages;
  renderMsgs();
  if (d.busy && !S.busy) followLive();
}
const SEND_ICON = '<svg viewBox="0 0 24 24" width="22" height="22"><path fill="currentColor" d="M3.4 20.4 21 12 3.4 3.6 3.4 10l12.6 2-12.6 2z"/></svg>';
const STOP_ICON = '<svg viewBox="0 0 24 24" width="20" height="20"><rect x="6" y="6" width="12" height="12" rx="2" fill="currentColor"/></svg>';
function setBusy(b) {
  S.busy = b;
  const btn = $("#sendBtn");
  btn.classList.toggle("stop", b);
  btn.innerHTML = b ? STOP_ICON : SEND_ICON;
  btn.setAttribute("aria-label", b ? "Stop the answer" : "Send");
  $$("#chips .chip, .quick .chip").forEach(c => { c.disabled = b; });
}
async function stopAnswer() {
  try { await api("/chat/stop", { body: {} }); toast("Stopping…"); } catch (e) { toast(e.message); }
}
async function followLive() {
  setBusy(true);
  let bub = null;
  for (let n = 0; n < 900; n++) {
    let d;
    try { d = await api("/chat/live"); } catch { await sleep(3000); continue; }
    if (!d.busy) break;
    if (!bub) { bub = el('<div class="msg assistant"></div>'); $("#msgs").append(bub); }
    bub.innerHTML = md(streamingBody(d.text)) || TYPING;
    scrollBottom();
    await sleep(1500);
  }
  if (bub) bub.remove();
  setBusy(false);
  await loadChat();
}
// ---- file attachments (sent with the next message) ----
S.files = [];
function renderAttach() {
  const box = $("#attachList");
  box.hidden = !S.files.length;
  box.innerHTML = S.files.map((f, i) => `<span class="attach-chip">📎 ${esc(f.name)} <button type="button" data-rm="${i}" aria-label="Remove">✕</button></span>`).join("");
}
$("#attachBtn").addEventListener("click", () => $("#fileInput").click());
$("#fileInput").addEventListener("change", async e => {
  for (const f of e.target.files) {
    if (S.files.length >= 5) { toast("Up to 5 files per message"); break; }
    if (f.size > 10 * 1024 * 1024) { toast(`${f.name} is over 10 MB`); continue; }
    const data = await new Promise((res, rej) => { const r = new FileReader(); r.onload = () => res(r.result); r.onerror = rej; r.readAsDataURL(f); });
    S.files.push({ name: f.name, data });
  }
  e.target.value = "";
  renderAttach();
});
$("#attachList").addEventListener("click", e => {
  const b = e.target.closest("[data-rm]");
  if (b) { S.files.splice(+b.dataset.rm, 1); renderAttach(); }
});

async function send(text) {
  text = (text || "").trim();
  const files = S.files;
  if (!text && !files.length) return;
  if (S.busy) { toast("The tutor is still answering…"); return; }
  speechSynthesis && speechSynthesis.cancel();
  S.files = []; renderAttach();
  const shown = (text || "Please look at the file I attached.") + files.map(f => "\n📎 " + f.name).join("");
  return streamAnswer("/api/chat", { text, files }, shown);
}
async function retryLast() {
  if (S.busy) { toast("The tutor is still answering…"); return; }
  let i = S.msgs.length - 1;
  while (i >= 0 && S.msgs[i].role !== "user") i--;
  if (i < 0) return;
  S.msgs = S.msgs.slice(0, i + 1);
  renderMsgs();
  return streamAnswer("/api/chat/retry", {}, null);
}
async function streamAnswer(path, payload, userText) {
  setBusy(true);
  const box = $("#msgs");
  $$(".welcome, .quick", box).forEach(w => w.remove());
  if (userText) box.append(userEl(userText));
  const bub = el(`<div class="msg assistant">${TYPING}</div>`);
  box.append(bub);
  scrollBottom(true);
  let answer = "", painting = false, finished = false, failed = false;
  const paint = () => { painting = false; bub.innerHTML = md(streamingBody(answer)) || TYPING; scrollBottom(); };
  try {
    const r = await fetch(path, { method: "POST", headers: { Authorization: "Bearer " + S.token, "Content-Type": "application/json" }, body: JSON.stringify(payload) });
    if (!r.ok) {
      let d = {}; try { d = await r.json(); } catch { /* not json */ }
      if (r.status === 401) showLogin("That access key was not accepted.");
      if (d.detail === "setup_required") showSetup();
      failed = true;
      throw new Error(d.detail || `Error ${r.status}`);
    }
    const reader = r.body.getReader();
    const dec = new TextDecoder();
    let buf = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let i;
      while ((i = buf.indexOf("\n")) >= 0) {
        const line = buf.slice(0, i).trim(); buf = buf.slice(i + 1);
        if (!line) continue;
        const ev = JSON.parse(line);
        if (ev.t === "d") { answer += ev.d; if (!painting) { painting = true; requestAnimationFrame(paint); } }
        else if (ev.t === "error") box.append(el(`<div class="msg note error">${esc(ev.msg)}</div>`));
        else if (ev.t === "done") { finished = true; if (ev.note) toast(ev.note, 6000); }
      }
    }
  } catch (e) {
    if (failed) { bub.remove(); toast(e.message, 5000); }
  }
  setBusy(false);
  if (!finished && !failed) { bub.remove(); await followLive(); }   // connection dropped: the laptop keeps writing
  else await loadChat();
  refreshState();
}

const input = $("#input");
input.addEventListener("input", () => { input.style.height = "auto"; input.style.height = Math.min(input.scrollHeight, 140) + "px"; });
input.addEventListener("keydown", e => {
  if (e.key === "Enter" && !e.shiftKey && matchMedia("(pointer: fine)").matches) { e.preventDefault(); $("#composer").requestSubmit(); }
});
$("#composer").addEventListener("submit", e => {
  e.preventDefault();
  if (S.busy) { stopAnswer(); return; }
  const t = input.value;
  if ((!t.trim() && !S.files.length) || S.busy) return;
  input.value = ""; input.style.height = "auto";
  send(t);
});
document.addEventListener("click", e => {
  const c = e.target.closest("[data-cmd]");
  if (c && !c.disabled) { if (S.view !== "learn") show("learn"); send(c.dataset.cmd); return; }
  const a = e.target.closest("[data-action]");
  if (a && !a.disabled) {
    if (a.dataset.action === "quiz") startQuiz();
    if (a.dataset.action === "newchat") newChat();
    if (a.dataset.action === "paste") pasteOutput();
    if (a.dataset.action === "retry") retryLast();
    if (a.dataset.action === "videos") openVideos(a.dataset.topic ? +a.dataset.topic : null);
  }
  const cp = e.target.closest(".copy");
  if (cp) {
    const code = cp.closest(".code").querySelector("code").textContent;
    copyText(code).then(ok => { cp.textContent = ok ? "Copied" : "Copy failed"; setTimeout(() => { cp.textContent = "Copy"; }, 1500); });
    return;
  }
  const tm = e.target.closest(".termux");
  if (tm) {
    const { name, cmd } = termuxCommand(tm.closest(".code").querySelector("code").textContent);
    copyText(cmd).then(ok => toast(ok ? `Copied. Paste it in Termux: it saves ${name} and runs it.` : "Couldn't copy", 4500));
    return;
  }
  const ma = e.target.closest("[data-mact]");
  if (ma) {
    const id = +ma.closest("[data-id]").dataset.id;
    const m = S.msgs.find(x => x.id === id);
    if (!m) return;
    if (ma.dataset.mact === "copy") copyText(splitQuick(m.content).body).then(ok => toast(ok ? "Answer copied" : "Couldn't copy"));
    if (ma.dataset.mact === "listen") speak(splitQuick(m.content).body, ma);
    if (ma.dataset.mact === "retry") retryLast();
  }
});

// ---------------- paste Termux output ----------------
async function pasteOutput() {
  if (S.view !== "learn") show("learn");
  let clip = "";
  try { clip = (await navigator.clipboard.readText()) || ""; } catch { clip = ""; }
  clip = clip.replace(/\s+$/, "");
  const head = "Here is my Termux output:\n```\n", tail = "\n```\n";
  const before = input.value.trim() ? input.value.trim() + "\n\n" : "";
  input.value = before + head + clip + tail;
  input.dispatchEvent(new Event("input"));
  input.focus();
  const caret = clip ? input.value.length : (before + head).length;
  input.setSelectionRange(caret, caret);
  toast(clip ? "Pasted from your clipboard. Add a question if you like, then send." : "Long-press between the ``` lines and paste what Termux printed.", 4000);
}

// ---------------- read aloud ----------------
function speakable(text) {
  return text.replace(/```[\s\S]*?```/g, " (code block) ").replace(/`([^`]+)`/g, "$1")
    .replace(/\[([^\]]+)\]\([^)]+\)/g, "$1").replace(/[*_#>|]/g, " ").replace(/\s+/g, " ").trim();
}
function speak(text, btn) {
  if (!("speechSynthesis" in window)) { toast("Read-aloud isn't supported in this browser"); return; }
  if (speechSynthesis.speaking) { speechSynthesis.cancel(); return; }
  const t = speakable(text);
  const lang = /[\u0900-\u097F]/.test(t) ? "hi-IN" : "en-IN";
  const voice = speechSynthesis.getVoices().find(v => v.lang.replace("_", "-") === lang) || speechSynthesis.getVoices().find(v => v.lang.startsWith(lang.slice(0, 2)));
  const parts = t.match(/[^.!?]+[.!?]*\s*/g) || [t];
  let chunk = "";
  const chunks = [];
  for (const p of parts) { if ((chunk + p).length > 220 && chunk) { chunks.push(chunk); chunk = ""; } chunk += p; }
  if (chunk) chunks.push(chunk);
  chunks.forEach((c, i) => {
    const u = new SpeechSynthesisUtterance(c);
    u.lang = lang; if (voice) u.voice = voice; u.rate = 1.0;
    if (btn && i === 0) u.onstart = () => { btn.textContent = "⏹"; };
    if (btn && i === chunks.length - 1) u.onend = u.onerror = () => { btn.textContent = "🔊"; };
    speechSynthesis.speak(u);
  });
}

// ---------------- voice input ----------------
const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
let rec = null;
if (SR) {
  const mic = $("#micBtn");
  mic.hidden = false;
  mic.addEventListener("click", () => {
    if (rec) { rec.stop(); return; }
    const lang = localStorage.getItem("tt_mic_lang") || "en-IN";
    rec = new SR();
    rec.lang = lang; rec.interimResults = true; rec.continuous = false;
    const base = input.value.trim() ? input.value.trim() + " " : "";
    rec.onresult = ev => {
      let txt = "";
      for (const r of ev.results) txt += r[0].transcript;
      input.value = base + txt;
      input.dispatchEvent(new Event("input"));
    };
    rec.onerror = ev => { if (ev.error === "not-allowed") toast("Allow the microphone for this app in Chrome's site settings"); };
    rec.onend = () => { rec = null; mic.classList.remove("on"); input.focus(); };
    rec.start();
    mic.classList.add("on");
    if (!localStorage.getItem("tt_mic_tip")) { localStorage.setItem("tt_mic_tip", "1"); toast("Listening… Long-press 🎤 to switch English ⇄ Hindi.", 4000); }
  });
  mic.addEventListener("contextmenu", e => {
    e.preventDefault();
    const next = (localStorage.getItem("tt_mic_lang") || "en-IN") === "en-IN" ? "hi-IN" : "en-IN";
    localStorage.setItem("tt_mic_lang", next);
    toast(next === "hi-IN" ? "Voice input: Hindi (हिंदी)" : "Voice input: English (India)");
  });
}
async function newChat() {
  try { await api("/chat/new", { body: {} }); await loadChat(); toast("New conversation started"); } catch (e) { toast(e.message); }
}

// ---------------- quiz ----------------
function openQuiz(html) { $("#quizBox").innerHTML = html; $("#quizLayer").hidden = false; }
function closeQuiz() { $("#quizLayer").hidden = true; }
async function startQuiz(topicId) {
  if (S.busy) { toast("Wait for the tutor to finish"); return; }
  const name = topicId ? "" : (S.dash && S.dash.current ? S.dash.current.topic : "this topic");
  openQuiz(`<div class="center-pad"><div class="spinner"></div><p>Writing your quiz${name ? ` on<br><b>${esc(name)}</b>` : ""}…</p><p class="small">This can take up to a minute.</p></div>`);
  try {
    const d = await api("/quiz/start", { body: { topic_id: topicId || null } });
    S.quiz = d.quiz; S.qi = 0; S.quizDone = false; S.answers = new Array(d.quiz.questions.length).fill(null);
    renderQuestion();
    if (d.resumed) toast("Continuing your unfinished quiz");
  } catch (e) { closeQuiz(); toast(e.message, 6000); }
}
function renderQuestion() {
  const qz = S.quiz, q = qz.questions[S.qi], n = qz.questions.length;
  const dots = qz.questions.map((_, i) => `<i class="${S.answers[i] != null ? "done" : ""} ${i === S.qi ? "cur" : ""}"></i>`).join("");
  const last = S.qi === n - 1;
  $("#quizBox").innerHTML = `
    <div class="quiz-top"><div><div class="small muted">Quiz · ${esc(qz.topic)}</div><div class="dots">${dots}</div></div>
      <button type="button" class="qx" aria-label="Close">×</button></div>
    <div class="quiz-q"><div class="small muted">Question ${S.qi + 1} of ${n}</div>
      <h3>${inlineMd(q.question)}</h3>
      ${q.code ? codeBlock(q.code, "python") : ""}
      ${q.options.map((o, i) => `<button type="button" class="opt ${S.answers[S.qi] === i ? "sel" : ""}" data-i="${i}"><b>${String.fromCharCode(65 + i)}.</b> ${inlineMd(o)}</button>`).join("")}
    </div>
    <div class="quiz-nav">
      <button type="button" class="btn qback" ${S.qi === 0 ? "disabled" : ""}>Back</button>
      ${last ? `<button type="button" class="btn primary qsubmit" ${S.answers.some(a => a == null) ? "disabled" : ""}>Submit</button>`
             : `<button type="button" class="btn primary qnext" ${S.answers[S.qi] == null ? "disabled" : ""}>Next</button>`}
    </div>`;
}
$("#quizBox").addEventListener("click", async e => {
  const t = e.target;
  if (t.closest(".qx")) { closeQuiz(); if (S.quiz && !S.quizDone) toast("Quiz saved. Tap Quiz to continue it."); return; }
  if (!S.quiz) return;
  const opt = t.closest(".opt");
  if (opt && !S.quizDone) { S.answers[S.qi] = +opt.dataset.i; renderQuestion(); return; }
  if (t.closest(".qnext")) { S.qi++; renderQuestion(); return; }
  if (t.closest(".qback")) { S.qi--; renderQuestion(); return; }
  if (t.closest(".qsubmit")) { submitQuiz(); return; }
  if (t.closest(".qexplain")) { closeQuiz(); show("learn"); send("Explain my quiz mistakes"); return; }
  if (t.closest(".qdone")) { closeQuiz(); return; }
});
async function submitQuiz() {
  const btn = $(".qsubmit"); if (btn) { btn.disabled = true; btn.textContent = "Checking…"; }
  try {
    const r = await api(`/quiz/${S.quiz.id}/submit`, { body: { answers: S.answers } });
    S.quizDone = true;
    renderResult(r);
    refreshDash(); loadChat();
  } catch (e) { toast(e.message, 5000); if (btn) { btn.disabled = false; btn.textContent = "Submit"; } }
}
function renderResult(r) {
  const wrong = r.questions.filter(q => q.given !== q.answer).length;
  const skill = r.skill && r.skill.status === "added"
    ? `<p class="ok"><b>🎓 “${esc(r.skill.skill)}” was added to your resume.</b><br><span class="small">JobBot will use it for job matching.</span></p>`
    : r.skill && r.skill.status === "already_listed" ? `<p class="small muted">“${esc(r.skill.skill)}” is already on your resume.</p>`
    : r.skill && r.skill.status === "failed" ? `<p class="err small">Couldn't update the resume yet (${esc(r.skill.note || "")}). It will retry automatically.</p>` : "";
  $("#quizBox").innerHTML = `
    <div class="quiz-top"><div class="small muted">Quiz result · ${esc(S.quiz.topic)}</div><button type="button" class="qdone" aria-label="Close">×</button></div>
    <div class="quiz-q">
      <div class="score"><b>${r.score}/${r.total}</b><span class="tag ${r.passed ? "good" : "warn"}">${pct(r.percent)} · ${r.passed ? "Passed" : `Pass mark ${r.pass_mark}%`}</span></div>
      ${skill}
      ${r.passed && r.next_topic ? `<p class="small">Next topic: <b>${esc(r.next_topic.topic)}</b></p>` : ""}
      ${!r.passed ? `<p class="small">Review the mistakes below, ask the tutor, then retake the quiz. You've got this.</p>` : ""}
      ${r.weak.length ? `<div class="tags" style="margin:8px 0">${r.weak.map(w => `<span class="tag warn">${esc(w)}</span>`).join("")}</div>` : ""}
      ${r.questions.map((q, i) => `
        <div class="review">
          <div><b>${i + 1}.</b> ${inlineMd(q.question)}</div>
          ${q.code ? codeBlock(q.code, "python") : ""}
          <div class="ans ${q.given === q.answer ? "ok" : "err"}">${q.given === q.answer ? "✓" : "✗"} Your answer: ${q.given == null ? "–" : inlineMd(q.options[q.given])}</div>
          ${q.given !== q.answer ? `<div class="ans ok">Correct: ${inlineMd(q.options[q.answer])}</div>` : ""}
          <div class="exp small">${inlineMd(q.explanation)}</div>
        </div>`).join("")}
    </div>
    <div class="quiz-nav">
      ${wrong ? '<button type="button" class="btn qexplain">Explain my mistakes</button>' : ""}
      <button type="button" class="btn primary qdone">Done</button>
    </div>`;
}

// ---------------- progress ----------------
async function renderProgress() {
  const v = $("#progress");
  if (!S.dash) v.innerHTML = '<div class="center-pad"><div class="spinner"></div></div>';
  const d = await refreshDash();
  if (!d) return;
  const p = d.progress || {};
  const cur = d.current;
  const done = p.topics_done || 0, total = p.topics_total || 0;
  const maxMin = Math.max(30, ...d.days.map(x => x.minutes));
  const hours = ((p.minutes_total || 0) / 60).toFixed(1);
  v.innerHTML = `
    <div class="grid2">
      <div class="stat"><b>🔥 ${d.streak}</b><span>day streak${d.studied_today ? " · today ✓" : ""}</span></div>
      <div class="stat"><b>${done}/${total}</b><span>topics done</span></div>
      <div class="stat"><b>${p.avg_quiz_percent == null ? "–" : pct(p.avg_quiz_percent)}</b><span>avg quiz · ${p.quizzes_taken || 0} taken</span></div>
      <div class="stat"><b>${hours}h</b><span>studied · ${p.study_days || 0} days</span></div>
    </div>
    ${cur ? `<div class="card">
      <div class="sub">Now studying · Phase ${cur.phase_no} · Week ${cur.week_no}</div>
      <h3 style="margin:4px 0">${esc(cur.topic)}</h3>
      <div class="sub">${esc(cur.module)}${cur.resume_skill ? ` · 🎓 ${esc(cur.resume_skill)}` : ""}${d.current_best != null ? ` · best quiz ${pct(d.current_best)}` : ""}</div>
      <div class="row" style="margin-top:10px">
        <button type="button" class="btn primary" data-cmd="Start today's lesson" style="flex:1">Continue</button>
        <button type="button" class="btn" data-action="quiz" style="flex:1">📝 Quiz</button>
      </div>
      <button type="button" class="btn" data-action="videos" data-topic="${cur.id}" style="width:100%;margin-top:8px">🎬 Tutorial videos${d.videos && d.videos.length ? ` · ${d.videos.filter(x => x.watched_at).length}/${d.videos.length} watched` : ""}</button></div>` : ""}
    <div class="card"><h3>Roadmap</h3>
      <div class="bar"><i style="width:${total ? (100 * done / total).toFixed(1) : 0}%"></i></div>
      ${(d.phases || []).map(ph => `<div class="phase-row"><div class="row between"><span>P${ph.phase_no} · ${esc(ph.phase_name)}</span><span class="muted">${ph.topics_done || 0}/${ph.topics_total}</span></div>
        <div class="bar ${ph.topics_done == ph.topics_total ? "good" : ""}"><i style="width:${(100 * (ph.topics_done || 0) / ph.topics_total).toFixed(1)}%"></i></div></div>`).join("")}
    </div>
    <div class="card"><h3>Last 14 days</h3><div class="sub">minutes studied</div>
      <div class="days">${d.days.map(x => `<div><i class="${x.minutes ? "" : "zero"}" style="height:${Math.max(3, 100 * x.minutes / maxMin)}%" title="${x.date}: ${x.minutes} min"></i><small>${x.date.slice(8)}</small></div>`).join("")}</div>
    </div>
    <div class="card"><h3>Quiz scores</h3>
      ${(d.quizzes || []).length ? d.quizzes.map(q => `<div class="list-item"><span>${esc(q.topic)}<br><span class="small muted">${q.quiz_date}${q.weak_areas ? ` · weak: ${esc(q.weak_areas)}` : ""}</span></span><b class="${q.percent >= d.pass_mark ? "ok" : "err"}">${q.score}/${q.total_questions}</b></div>`).join("") : '<p class="sub">No quizzes yet. Finish a topic and tap 📝 Quiz.</p>'}
    </div>
    ${(d.weak_areas || []).length ? `<div class="card"><h3>Weak areas</h3><div class="tags">${d.weak_areas.map(w => `<span class="tag warn">${esc(w)}</span>`).join("")}</div><p class="sub" style="margin-bottom:0">The tutor revisits these in warm-ups.</p></div>` : ""}
    ${d.last_day ? `<div class="card"><h3>Last study day · ${d.last_day}</h3>${(d.last_logs || []).map(l => `<div class="small"><b>${esc(l.topic_learned)}</b> · ${l.minutes_spent} min · ${l.doubts_count} doubts</div>${l.summary_notes ? `<div class="msg assistant" style="max-width:100%;box-shadow:none;margin-top:6px">${md(l.summary_notes)}</div>` : ""}`).join("")}</div>` : ""}
    <div class="card"><h3>Resume skills from this course</h3>
      ${(d.skills || []).length ? `<div class="tags">${d.skills.map(s => `<span class="tag good">${esc(s.skill)}</span>`).join("")}</div>` : '<p class="sub" style="margin:0">Pass a topic quiz to earn your first skill.</p>'}
      ${(d.gap || []).length ? `<h3 style="margin-top:14px">Employers want (from JobBot)</h3><div class="tags">${d.gap.slice(0, 10).map(g => `<span class="tag plain">${esc(g.skill)} · ${g.jobs}</span>`).join("")}</div>` : ""}
    </div>`;
}

// ---------------- plan ----------------
async function renderPlan() {
  const v = $("#plan");
  v.innerHTML = '<div class="center-pad"><div class="spinner"></div></div>';
  let d;
  try { d = await api("/plan"); } catch (e) { v.innerHTML = `<p class="err">${esc(e.message)}</p>`; return; }
  S.plan = d;
  v.innerHTML = d.phases.map(ph => {
    const all = ph.weeks.flatMap(w => w.topics);
    const done = all.filter(t => t.status === "completed").length;
    const open = all.some(t => t.id === d.current_id);
    return `<details class="phase" ${open ? "open" : ""}><summary>
        <div class="row between"><b>Phase ${ph.phase_no} · ${esc(ph.phase_name)}</b><span class="muted small">${done}/${all.length}</span></div>
        <div class="sub">Weeks ${ph.weeks[0].week_no}–${ph.weeks[ph.weeks.length - 1].week_no}</div>
        <div class="bar ${done === all.length ? "good" : ""}" style="margin-top:6px"><i style="width:${(100 * done / all.length).toFixed(1)}%"></i></div>
      </summary><div class="weeks">${ph.weeks.map(w => `<div class="week"><h4>Week ${w.week_no} · ${esc(w.module)}</h4>${w.topics.map(t => `
        <div class="topic ${t.status} ${t.id === d.current_id ? "current" : ""}" data-id="${t.id}">
          <span class="ic">${t.status === "completed" ? "✓" : ""}</span>
          <div class="t">${esc(t.topic)}<small>${t.kind === "project" ? "🛠 project · " : ""}${t.est_days} day${t.est_days > 1 ? "s" : ""}${t.resume_skill ? ` · 🎓 ${esc(t.resume_skill)}` : ""}${t.best != null ? ` · best ${pct(t.best)}` : ""}${t.completed_by === "manual" ? " · marked done" : ""}${t.videos && t.videos.watched ? ` · 🎬 ${t.videos.watched} watched` : ""}</small></div>
        </div>`).join("")}</div>`).join("")}</div></details>`;
  }).join("");
}
$("#plan").addEventListener("click", e => {
  const row = e.target.closest(".topic");
  if (!row || !S.plan) return;
  const t = S.plan.phases.flatMap(p => p.weeks.flatMap(w => w.topics)).find(x => x.id === +row.dataset.id);
  if (!t) return;
  actionSheet(`<h3>${esc(t.topic)}</h3><p class="sub">Week ${t.week_no} · ${esc(t.module)} · ${t.status.replace("_", " ")}${t.resume_skill ? ` · passing its quiz adds 🎓 ${esc(t.resume_skill)}` : ""}</p>
      <button type="button" class="btn primary" data-act="start">Study this now</button>
      <button type="button" class="btn" data-act="videos">🎬 Tutorial videos${t.videos ? ` (${t.videos.n})` : ""}</button>
      <button type="button" class="btn" data-act="quiz">📝 Take its quiz</button>
      ${t.status !== "completed" ? `<button type="button" class="btn" data-act="done">Mark done (no quiz, no resume skill)</button>` : ""}
      ${t.status !== "pending" ? `<button type="button" class="btn danger" data-act="reset">Reset to not started</button>` : ""}
      <button type="button" class="btn" data-act="cancel">Cancel</button>`,
  async act => {
    if (act === "cancel") return;
    if (act === "quiz") { startQuiz(t.id); return; }
    if (act === "videos") { openVideos(t.id); return; }
    try {
      await api(`/plan/${t.id}`, { body: { action: act } });
      toast(act === "start" ? "Switched topic" : act === "done" ? "Marked done" : "Reset");
      await refreshDash(); renderPlan(); loadChat();
      if (act === "start") { show("learn"); send("Start today's lesson"); }
    } catch (err) { toast(err.message); }
  });
});
function actionSheet(html, onAct) {
  const L = $("#actionLayer");
  $("#actionBox").innerHTML = html;
  L.hidden = false;
  L.onclick = e => {
    if (e.target === L) { L.hidden = true; return; }
    const b = e.target.closest("[data-act]");
    if (b) { L.hidden = true; onAct(b.dataset.act); }
  };
}

// ---------------- tutorial videos ----------------
const V = { topic: null, data: null, lang: localStorage.getItem("tt_vlang") || "en", playing: null };
function fmtDur(sec) {
  if (!sec) return "";
  const h = Math.floor(sec / 3600), m = Math.floor(sec % 3600 / 60), s = sec % 60;
  return h ? `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}` : `${m}:${String(s).padStart(2, "0")}`;
}
function fmtViews(n) {
  if (!n) return "";
  return n >= 1e6 ? `${(n / 1e6).toFixed(1)}M views` : n >= 1e3 ? `${Math.round(n / 1e3)}K views` : `${n} views`;
}
async function openVideos(topicId, refresh) {
  const tid = topicId || (S.dash && S.dash.current && S.dash.current.id);
  if (!tid) { toast("No current topic yet"); return; }
  V.topic = tid; V.playing = null;
  const box = $("#videoBox");
  $("#videoLayer").hidden = false;
  box.innerHTML = `<div class="quiz-top"><div class="small muted">Tutorial videos</div><button type="button" class="vclose" aria-label="Close">×</button></div>
    <div class="center-pad"><div class="spinner"></div><p>${refresh ? "Searching YouTube for fresh picks" : "Finding the best tutorials"}…</p><p class="small">The first time for a topic takes about 10 seconds.</p></div>`;
  try { V.data = await api(`/topic/${tid}/videos${refresh ? "?refresh=1" : ""}`); }
  catch (e) { box.querySelector(".center-pad").innerHTML = `<p class="err">${esc(e.message)}</p>`; return; }
  if (!V.data.videos.some(v => v.lang === V.lang) && V.data.videos.length) V.lang = V.data.videos[0].lang;
  renderVideos();
}
function videoCard(v) {
  const meta = [v.channel ? esc(v.channel) + (v.trusted ? ' <span class="ok" title="Known for clear teaching">✓</span>' : "") : "", fmtViews(v.views), esc(v.published || "")].filter(Boolean).join(" · ");
  return `<div class="vcard ${v.watched_at ? "watched" : ""} ${V.playing === v.id ? "playing" : ""}" data-vid="${v.id}">
    <button type="button" class="vthumb" data-play="${v.id}" aria-label="Play">
      <img src="https://i.ytimg.com/vi/${esc(v.video_id)}/mqdefault.jpg" alt="" loading="lazy">
      <span class="vdur">${fmtDur(v.duration_sec)}</span>${v.watched_at ? '<span class="vseen">✓ watched</span>' : ""}
    </button>
    <div class="vinfo">
      <button type="button" class="vtitle" data-play="${v.id}">${esc(v.title)}</button>
      <div class="small muted">${meta}</div>
      <div class="vbtns">
        <button type="button" class="btn small ${v.watched_at ? "" : "primary"}" data-watch="${v.id}">${v.watched_at ? "✓ Done" : "Mark ✓"}</button>
        <a class="btn small" href="https://www.youtube.com/watch?v=${esc(v.video_id)}" target="_blank" rel="noopener noreferrer">YouTube ↗</a>
        <button type="button" class="btn small ghost" data-hide="${v.id}" aria-label="Not helpful" title="Not helpful: hide it">✕</button>
      </div>
    </div></div>`;
}
function renderVideos() {
  const d = V.data, t = d.topic;
  const list = d.videos.filter(v => v.lang === V.lang);
  const n = { en: d.videos.filter(v => v.lang === "en").length, hi: d.videos.filter(v => v.lang === "hi").length };
  const playing = V.playing && d.videos.find(v => v.id === V.playing);
  $("#videoBox").innerHTML = `
    <div class="quiz-top"><div><div class="small muted">Tutorial videos · Week ${t.week_no}</div><b>${esc(t.topic)}</b></div><button type="button" class="vclose" aria-label="Close">×</button></div>
    ${playing ? `<div class="vplayer"><iframe src="https://www.youtube-nocookie.com/embed/${esc(playing.video_id)}?autoplay=1&rel=0&playsinline=1&modestbranding=1"
        title="${esc(playing.title)}" allow="autoplay; encrypted-media; picture-in-picture; fullscreen"
        referrerpolicy="strict-origin-when-cross-origin"></iframe></div>
      <div class="vnow"><div class="small"><b>${esc(playing.title)}</b></div>
        <div class="row" style="gap:8px;margin-top:6px">
          <button type="button" class="btn small ${playing.watched_at ? "" : "primary"}" data-watch="${playing.id}">${playing.watched_at ? "Watched ✓" : "✓ Mark watched"}</button>
          <button type="button" class="btn small" data-askvid="${playing.id}">💬 Ask a doubt about it</button>
        </div>
        <p class="small muted" style="margin:6px 0 0">Won't play here? Some creators block embedding: use YouTube ↗.</p></div>` : ""}
    <div class="seg vlang"><button type="button" data-lang="en" class="${V.lang === "en" ? "on" : ""}">English (${n.en})</button><button type="button" data-lang="hi" class="${V.lang === "hi" ? "on" : ""}">हिंदी Hindi (${n.hi})</button></div>
    ${d.error ? `<p class="err small">${esc(d.error)}</p>` : ""}
    <div class="vlist">${list.length ? list.map(videoCard).join("") : `<p class="sub">No good ${V.lang === "hi" ? "Hindi" : "English"} picks for this topic yet.</p>`}</div>
    <div class="vfoot">
      <a class="btn" href="${esc(V.lang === "hi" ? d.search_hi : d.search_en)}" target="_blank" rel="noopener noreferrer">🔎 More on YouTube</a>
      <button type="button" class="btn" data-vrefresh="1">↻ Find new picks</button>
    </div>
    <p class="small muted">Picked automatically: teaching channels first (✓), lesson-length videos, matching this topic. Watched videos count as study time. Watch, then come back and tap 📝 Quiz.</p>`;
}
function closeVideos() { $("#videoLayer").hidden = true; $("#videoBox").innerHTML = ""; V.playing = null; }
$("#videoLayer").addEventListener("click", async e => {
  if (e.target.id === "videoLayer" || e.target.closest(".vclose")) { closeVideos(); if (S.view === "progress") renderProgress(); if (S.view === "plan") renderPlan(); return; }
  const lang = e.target.closest("[data-lang]");
  if (lang) { V.lang = lang.dataset.lang; localStorage.setItem("tt_vlang", V.lang); renderVideos(); return; }
  const play = e.target.closest("[data-play]");
  if (play) { V.playing = +play.dataset.play; renderVideos(); $("#videoBox").scrollTop = 0; return; }
  const w = e.target.closest("[data-watch]");
  const h = e.target.closest("[data-hide]");
  if (w || h) {
    const id = +(w || h).dataset[w ? "watch" : "hide"];
    const v = V.data.videos.find(x => x.id === id);
    try {
      const r = await api(`/videos/${id}`, { body: w ? { watched: !v.watched_at } : { hidden: true } });
      if (h) { V.data.videos = V.data.videos.filter(x => x.id !== id); if (V.playing === id) V.playing = null; toast("Hidden: it won't be suggested again"); }
      else { Object.assign(v, r.video); if (r.video.watched_at) toast("Nice! Counted as study time"); }
      renderVideos();
    } catch (err) { toast(err.message); }
    return;
  }
  const ask = e.target.closest("[data-askvid]");
  if (ask) {
    const v = V.data.videos.find(x => x.id === +ask.dataset.askvid);
    closeVideos(); show("learn");
    const inp = $("#input");
    inp.value = `I watched the video "${v.title}" (${v.channel}). My doubt: `;
    inp.dispatchEvent(new Event("input")); inp.focus();
    inp.setSelectionRange(inp.value.length, inp.value.length);
    return;
  }
  if (e.target.closest("[data-vrefresh]")) openVideos(V.topic, true);
});

// ---------------- resume ----------------
async function renderResume() {
  const v = $("#resume");
  v.innerHTML = '<div class="center-pad"><div class="spinner"></div></div>';
  let d;
  try { d = await api("/resume"); } catch (e) { v.innerHTML = `<p class="err">${esc(e.message)}</p>`; return; }
  const jb = d.jobbot || {};
  const st = { added: "good", already_listed: "plain", failed: "bad", undone: "plain" };
  const label = { added: "", already_listed: " · already listed", failed: " · failed, retrying", undone: " · removed" };
  v.innerHTML = `
    <div class="card"><div class="row between"><h3 style="margin:0">JobBot link</h3>
      <span class="tag ${jb.jobbot === "online" ? "good" : jb.jobbot === "offline" ? "warn" : "bad"}">${jb.jobbot === "online" ? "connected" : jb.jobbot === "offline" ? "JobBot offline" : "error"}</span></div>
      <p class="sub" style="margin:8px 0 0">When you <b>pass a topic's quiz</b> (${d.pass_mark}%+), its skill is added to your resume's Technical Skills, which JobBot uses to match and apply for jobs. Skills are never added for topics you only marked done.${d.auto_resume ? "" : " <b>Auto-add is OFF (More → Quizzes).</b>"}</p>
      ${jb.error && jb.jobbot !== "online" ? `<p class="small err">${esc(jb.error)}</p>` : ""}
    </div>
    <div class="card"><h3>Skills earned</h3>
      ${(d.skills || []).length ? `<div class="tags">${d.skills.map(s => `<span class="tag ${st[s.status]}">${esc(s.skill)}${label[s.status]}${s.status === "added" ? `<button type="button" data-undo="${s.id}" aria-label="Remove">×</button>` : ""}${s.status === "undone" || s.status === "failed" ? `<button type="button" data-readd="${s.id}" aria-label="Add back">↺</button>` : ""}</span>`).join("")}</div>` : '<p class="sub" style="margin:0">None yet. Your first: <b>NumPy</b> (Week 2).</p>'}
    </div>
    <div class="card"><h3>Coming up</h3>
      ${(d.upcoming || []).slice(0, 8).map(u => `<div class="list-item"><span>🎓 <b>${esc(u.resume_skill)}</b><br><span class="small muted">Week ${u.week_no} · pass “${esc(u.topic)}”</span></span><span class="small muted">${esc(u.resume_group)}</span></div>`).join("")}
    </div>
    ${(d.gap || []).length ? `<div class="card"><h3>Employers want</h3><p class="sub">Skills in recent jobs JobBot found (${d.gap_jobs} jobs) that your resume lacks:</p><div class="tags">${d.gap.map(g => `<span class="tag plain">${esc(g.skill)} · ${g.jobs}</span>`).join("")}</div></div>` : ""}
    <div class="card"><h3>Add a project you built</h3>
      <p class="sub">Describe it in your own words. The tutor turns it into resume bullets using only your facts, and you check them before anything is saved.</p>
      <div class="stack">
        <input id="pjTitle" placeholder="Project title (e.g. House Price Predictor)">
        <input id="pjLink" placeholder="GitHub link (optional)">
        <textarea id="pjDetails" class="field" placeholder="What did you build, with which tools, and what did it do? Include real numbers only."></textarea>
        <button type="button" class="btn" id="pjDraft">Write resume bullets</button>
        <div id="pjOut"></div>
      </div>
    </div>
    <div class="card"><details><summary>Your resume (as JobBot sees it)</summary>
      <div class="resume-md">${d.text ? md(d.text) : `<p class="err">${esc(d.error || "Not available")}</p>`}</div></details></div>`;
}
$("#resume").addEventListener("click", async e => {
  const u = e.target.closest("[data-undo]"), r = e.target.closest("[data-readd]");
  if (u) {
    if (!confirm("Remove this skill from your resume?")) return;
    try { await api(`/resume/skills/${u.dataset.undo}/undo`, { body: {} }); toast("Removed from resume"); renderResume(); } catch (err) { toast(err.message); }
    return;
  }
  if (r) {
    try { await api(`/resume/skills/${r.dataset.readd}/readd`, { body: {} }); toast("Added back"); renderResume(); } catch (err) { toast(err.message); }
    return;
  }
  if (e.target.closest("#pjDraft")) {
    const btn = $("#pjDraft"); btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> Writing…';
    try {
      const d = await api("/resume/project/draft", { body: { title: $("#pjTitle").value, details: $("#pjDetails").value, link: $("#pjLink").value } });
      $("#pjOut").innerHTML = `<p class="sub">Edit if needed, then add:</p>${d.bullets.map(b => `<textarea class="field pjB" style="min-height:64px">${esc(b)}</textarea>`).join("")}
        <button type="button" class="btn primary" id="pjAdd" style="width:100%">Add to my resume</button>`;
    } catch (err) { toast(err.message, 5000); }
    btn.disabled = false; btn.textContent = "Write resume bullets";
    return;
  }
  if (e.target.closest("#pjAdd")) {
    const bullets = $$(".pjB").map(t => t.value.trim()).filter(Boolean);
    try {
      await api("/resume/project/add", { body: { title: $("#pjTitle").value, link: $("#pjLink").value, bullets } });
      toast("Project added to your resume"); renderResume();
    } catch (err) { toast(err.message, 5000); }
  }
});

// ---------------- more / settings ----------------
async function renderMore() {
  const v = $("#more");
  v.innerHTML = '<div class="center-pad"><div class="spinner"></div></div>';
  let d;
  try { d = await api("/settings"); } catch (e) { v.innerHTML = `<p class="err">${esc(e.message)}</p>`; return; }
  const s = d.settings, b = d.brain, theme = localStorage.getItem("tt_theme") || s.theme || "light";
  setBrain(b);
  v.innerHTML = `
    <div class="card"><h3>Tutor</h3>
      <p class="small" style="margin-top:0">${b.active === "claude" ? `<span class="ok">●</span> Teaching with <b>${esc(modelName(b.model))}</b> (effort: ${esc(b.effort)}).`
        : b.active === "local" ? `<span style="color:var(--warn)">●</span> Using the <b>local model</b> (${esc(b.local_model)}) on your laptop. It shares the GPU with JobBot, so an answer can take several minutes. Add a Claude key for fast, much better lessons.`
        : `<span class="err">●</span> No AI available yet.`}</p>
      ${b.error ? `<p class="small err">${esc(b.error)}${b.retry_in ? ` (retrying in ${Math.ceil(b.retry_in / 60)} min)` : ""}</p>` : ""}
      ${b.key_saved ? `<div class="row between"><span class="small ok">Claude API key saved (encrypted) ✓</span><button type="button" class="btn small danger" id="keyRemove">Remove</button></div>`
        : `<form id="keyForm" class="stack"><label>Claude API key<input id="keyInput" type="password" placeholder="sk-ant-…" autocomplete="off"></label>
           <button class="btn primary" type="submit">Save key</button>
           <p class="small muted" style="margin:0">Create one at platform.claude.com → API keys (a Console account with credits; separate from a claude.ai plan). It's stored encrypted with your Windows login.</p></form>`}
      <label style="margin-top:12px">Model<select id="setModel">${Object.entries(d.models).map(([k, n]) => `<option value="${k}" ${k === s.model ? "selected" : ""}>${esc(n)}</option>`).join("")}</select></label>
      <label style="margin-top:10px">Where I code<select id="setEnv">${[["mixed", "Phone (Termux) on weekdays, laptop on weekends"], ["termux", "Always on my phone (Termux)"], ["laptop", "Always on my laptop"]].map(([k, n]) => `<option value="${k}" ${k === (s.coding_env || "mixed") ? "selected" : ""}>${n}</option>`).join("")}</select></label>
      <label style="margin-top:10px">Thinking effort</label>
      <div class="seg" id="setEffort">${d.efforts.map(x => `<button type="button" data-v="${x}" class="${x === s.effort ? "on" : ""}">${x}</button>`).join("")}</div>
    </div>
    <div class="card"><h3>Quizzes & resume</h3>
      <label>Pass mark<select id="setPass">${[50, 60, 70, 80, 90].map(x => `<option ${x === s.pass_mark ? "selected" : ""}>${x}</option>`).join("")}</select></label>
      <label style="margin-top:10px">Questions per quiz<select id="setQn">${[3, 5, 7, 10].map(x => `<option ${x === s.quiz_questions ? "selected" : ""}>${x}</option>`).join("")}</select></label>
      <label style="margin-top:10px;flex-direction:row;align-items:center;gap:10px;color:var(--text)"><input type="checkbox" id="setAuto" style="width:auto" ${s.auto_resume ? "checked" : ""}> Add skills to my resume when I pass a quiz</label>
    </div>
    <div class="card"><h3>Appearance</h3>
      <div class="seg" id="setTheme">${["light", "dark", "auto"].map(x => `<button type="button" data-v="${x}" class="${x === theme ? "on" : ""}">${x}</button>`).join("")}</div>
    </div>
    <div class="card"><h3>Memory</h3>
      <p class="sub">Before every answer, the tutor reads this from your MySQL database:</p>
      <button type="button" class="btn small" id="showCtx">What the tutor knows about me</button> <button type="button" class="btn small" id="showLogs">Study log</button>
      <div id="memOut"></div>
    </div>
    <div class="card"><h3>System</h3>
      <div class="small">${d.db.ready ? `MySQL ${esc(d.db.mysql)} · database <b>${esc(d.db.database)}</b> · user ${esc(d.db.user)} · ${d.db.topics} topics` : `<span class="err">Database: ${esc(d.db.reason || "not ready")}</span>`}</div>
      <div class="small muted">Install: Chrome menu ⋮ → Install app (or Add to Home screen).</div>
      <button type="button" class="btn small danger" id="logout" style="margin-top:10px">Log out of this phone</button>
    </div>`;
}
async function saveSetting(key, value) {
  try { const r = await api("/settings", { body: { [key]: value } }); setBrain(r.brain); toast("Saved"); } catch (e) { toast(e.message); }
}
$("#more").addEventListener("change", e => {
  if (e.target.id === "setModel") saveSetting("model", e.target.value);
  if (e.target.id === "setEnv") saveSetting("coding_env", e.target.value);
  if (e.target.id === "setPass") saveSetting("pass_mark", +e.target.value);
  if (e.target.id === "setQn") saveSetting("quiz_questions", +e.target.value);
  if (e.target.id === "setAuto") saveSetting("auto_resume", e.target.checked);
});
$("#more").addEventListener("submit", async e => {
  if (e.target.id !== "keyForm") return;
  e.preventDefault();
  const btn = e.target.querySelector("button"); btn.disabled = true; btn.textContent = "Checking…";
  try { await api("/setup/claude", { body: { api_key: $("#keyInput").value } }); toast("Claude is now your tutor ✓"); renderMore(); refreshState(); }
  catch (err) { toast(err.message, 6000); btn.disabled = false; btn.textContent = "Save key"; }
});
$("#more").addEventListener("click", async e => {
  const seg = e.target.closest(".seg button");
  if (seg) {
    const box = seg.parentElement;
    $$("button", box).forEach(x => x.classList.toggle("on", x === seg));
    if (box.id === "setEffort") saveSetting("effort", seg.dataset.v);
    if (box.id === "setTheme") { applyTheme(seg.dataset.v); localStorage.setItem("tt_theme_set", "1"); saveSetting("theme", seg.dataset.v); }
    return;
  }
  if (e.target.id === "keyRemove") {
    if (!confirm("Remove the saved Claude API key?")) return;
    try { await api("/setup/claude", { method: "DELETE" }); toast("Key removed"); renderMore(); refreshState(); } catch (err) { toast(err.message); }
  }
  if (e.target.id === "showCtx") {
    try { const d = await api("/context"); $("#memOut").innerHTML = `<pre class="context">${esc(d.context)}</pre>`; } catch (err) { toast(err.message); }
  }
  if (e.target.id === "showLogs") {
    try {
      const d = await api("/logs");
      $("#memOut").innerHTML = d.logs.length ? d.logs.map(l => `<div class="list-item"><span><b>${l.log_date}</b> · ${esc(l.topic_learned)}<br><span class="small muted">${l.minutes_spent} min · ${l.doubts_count} doubts · ${l.messages_count} messages</span>${l.summary_notes ? `<div class="small">${md(l.summary_notes)}</div>` : ""}</span></div>`).join("") : '<p class="sub">No study days yet.</p>';
    } catch (err) { toast(err.message); }
  }
  if (e.target.id === "logout") {
    if (!confirm("Log out on this phone? You'll need the login link again.")) return;
    localStorage.removeItem("tt_token"); S.token = ""; showLogin();
  }
});

// ---------------- app lifecycle ----------------
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible" && S.token && !S.busy && S.state && S.state.db.ready) { loadChat(); refreshDash(); }
});
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => applyTheme(localStorage.getItem("tt_theme") || "light"));
if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
boot();
