"""Work Anywhere: see your code and give Claude Code tasks from your phone.

    python server.py            (or double-click start.bat)

The laptop does all the work: Claude Code runs here, in your project folders, with your own
Claude login. The phone is a remote control reached over Tailscale. Only Tailscale devices
(100.64.0.0/10) and this laptop can connect, and every request needs the access token.

Port 8200 (JobBot uses 8000, DB Console 8100), so all three run side by side.
"""
import ipaddress
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

ROOT = Path(__file__).parent
DATA = ROOT / "data"
CHATS = DATA / "chats"
CHATS.mkdir(parents=True, exist_ok=True)
UPLOADS = DATA / "uploads"   # files sent from the phone (git-ignored with data/)
UPLOADS.mkdir(parents=True, exist_ok=True)
if sys.stdout is None:  # started with pythonw (no console): log to a file instead
    sys.stdout = sys.stderr = open(DATA / "server.log", "a", encoding="utf-8", buffering=1)
CONFIG = ROOT / "config.json"
STATIC = ROOT / "static"
APP_URL = "https://abhisek.taila8570e.ts.net:10000"
DEFAULTS = {
    "host": "0.0.0.0",
    "port": 8200,
    "workspace": str(ROOT.parent.resolve()),  # the folder you browse and work in
    "claude_path": "",       # empty = find it automatically
    "model": "",             # empty = your Claude Code default
    "allow_lan": False,      # true = home Wi-Fi devices may connect too (still need the token)
}
SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", "venv", ".mypy_cache", ".pytest_cache",
             ".idea", "dist", "build", ".next"}
MODES = {"plan": ["--permission-mode", "plan"],
         "edit": ["--permission-mode", "acceptEdits"],
         "full": ["--dangerously-skip-permissions"]}
PHONE_NOTE = ("The user is directing you from their phone through the Work Anywhere app and cannot see "
              "the laptop screen or answer questions mid-task. Work on your own judgment, and end with a "
              "short summary of what you changed (files, commands run, anything they must do).")
TAILSCALE_NETS = [ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48")]
LAN_NETS = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]


def load_config():
    cfg = dict(DEFAULTS)
    if CONFIG.exists():
        cfg |= json.loads(CONFIG.read_text(encoding="utf-8"))
    if not cfg.get("token"):
        cfg["token"] = secrets.token_urlsafe(24)
    CONFIG.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    return cfg


CFG = load_config()
WORKSPACE = Path(CFG["workspace"]).resolve()


def find_claude():
    if CFG.get("claude_path") and Path(CFG["claude_path"]).exists():
        return CFG["claude_path"]
    found = shutil.which("claude")
    if found:
        return found
    # the VS Code extension ships the CLI: take the newest installed version
    ext = Path.home() / ".vscode" / "extensions"
    exes = sorted(ext.glob("anthropic.claude-code-*/resources/native-binary/claude.exe"),
                  key=lambda p: p.stat().st_mtime, reverse=True)
    return str(exes[0]) if exes else None


# ---------------- access control ----------------
def allowed_ip(host):
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if ip.is_loopback:
        return True
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    nets = TAILSCALE_NETS + (LAN_NETS if CFG.get("allow_lan") else [])
    return any(ip in n for n in nets if n.version == ip.version)


def auth(request: Request):
    token = request.headers.get("x-token") or request.query_params.get("t") or ""
    if not secrets.compare_digest(token, CFG["token"]):
        raise HTTPException(401, "Wrong or missing access token.")


app = FastAPI(title="Work Anywhere", docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def only_tailscale(request: Request, call_next):
    host = request.client.host if request.client else ""
    if not allowed_ip(host):
        return JSONResponse({"detail": "Only Tailscale devices can use Work Anywhere."}, 403)
    resp = await call_next(request)
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


# ---------------- app shell (installable PWA) ----------------
@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/manifest.webmanifest")
def manifest():
    return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json")


@app.get("/sw.js")
def sw():
    return FileResponse(STATIC / "sw.js", media_type="text/javascript")


@app.get("/{name}.{ext}")
def static_file(name: str, ext: str):
    if ext not in ("css", "js", "png") or "/" in name or ".." in name:
        raise HTTPException(404)
    p = STATIC / f"{name}.{ext}"
    if not p.exists():
        raise HTTPException(404)
    return FileResponse(p)


@app.get("/icons/{name}")
def icon(name: str):
    p = STATIC / "icons" / Path(name).name
    if not p.exists():
        raise HTTPException(404)
    return FileResponse(p)


# ---------------- files ----------------
def safe_path(rel):
    p = (WORKSPACE / (rel or "")).resolve()
    if p != WORKSPACE and WORKSPACE not in p.parents:
        raise HTTPException(400, "That path is outside the workspace.")
    return p


def rel_of(p):
    return p.relative_to(WORKSPACE).as_posix() if p != WORKSPACE else ""


@app.get("/api/info", dependencies=[Depends(auth)])
def info():
    projects = sorted(p.name for p in WORKSPACE.iterdir()
                      if p.is_dir() and p.name not in SKIP_DIRS and not p.name.startswith("."))
    return {"workspace": str(WORKSPACE), "workspace_name": WORKSPACE.name, "projects": projects,
            "claude": bool(find_claude()), "running": RUNNER.active_info(), "limits": RUNNER.limits,
            "model": CFG.get("model") or ""}


@app.get("/api/tree", dependencies=[Depends(auth)])
def tree(path: str = ""):
    d = safe_path(path)
    if not d.is_dir():
        raise HTTPException(404, "Folder not found.")
    items = []
    for c in d.iterdir():
        if c.name in SKIP_DIRS:
            continue
        try:
            st = c.stat()
        except OSError:
            continue
        items.append({"name": c.name, "dir": c.is_dir(), "size": st.st_size if c.is_file() else None,
                      "mtime": datetime.fromtimestamp(st.st_mtime).strftime("%d %b %H:%M")})
    items.sort(key=lambda i: (not i["dir"], i["name"].lower()))
    return {"path": rel_of(d), "items": items}


@app.get("/api/file", dependencies=[Depends(auth)])
def read_file(path: str):
    p = safe_path(path)
    if not p.is_file():
        raise HTTPException(404, "File not found.")
    size = p.stat().st_size
    if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico"):
        return {"path": rel_of(p), "image": True, "size": size}
    if size > 2_000_000:
        return {"path": rel_of(p), "too_big": True, "size": size}
    raw = p.read_bytes()
    if b"\0" in raw[:8000]:
        return {"path": rel_of(p), "binary": True, "size": size}
    return {"path": rel_of(p), "size": size, "text": raw.decode("utf-8", errors="replace")}


@app.get("/api/raw", dependencies=[Depends(auth)])
def raw_file(path: str):
    p = safe_path(path)
    if not p.is_file():
        raise HTTPException(404)
    return FileResponse(p)


@app.get("/api/search", dependencies=[Depends(auth)])
def search(q: str, path: str = ""):
    """Find files whose name contains q (fast, no content search)."""
    base, q, out = safe_path(path), q.lower(), []
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for f in filenames:
            if q in f.lower():
                out.append(rel_of(Path(dirpath) / f))
                if len(out) >= 200:
                    return {"results": out}
    return {"results": out}


# ---------------- git changes ----------------
def git(args, cwd):
    try:
        r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=20, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return r.stdout
    except (OSError, subprocess.SubprocessError) as e:
        raise HTTPException(500, f"git failed: {e}") from e


@app.get("/api/changes", dependencies=[Depends(auth)])
def changes(path: str = ""):
    cwd = safe_path(path)
    files = []
    for line in git(["status", "--porcelain=v1", "-uall", "--", "."], cwd).splitlines():
        if len(line) > 3:
            files.append({"status": line[:2].strip() or "?", "path": line[3:].strip('"')})
    log = git(["log", "-8", "--pretty=format:%h  %ar  %s"], cwd).splitlines()
    return {"files": files, "log": log}


@app.get("/api/diff", dependencies=[Depends(auth)])
def diff(file: str, path: str = ""):
    cwd = safe_path(path)
    top = git(["rev-parse", "--show-toplevel"], cwd).strip()
    out = git(["diff", "HEAD", "--", file], top or cwd)
    if not out.strip():  # new, untracked file: show it whole
        p = Path(top or cwd) / file
        if p.is_file() and p.stat().st_size < 500_000:
            out = "".join("+" + ln for ln in p.read_text(encoding="utf-8", errors="replace").splitlines(True))
    return {"diff": out[:400_000]}


# ---------------- Claude Code ----------------
def summarize_tool(name, inp):
    inp = inp or {}
    for key in ("command", "file_path", "path", "pattern", "url", "query", "description", "prompt"):
        if inp.get(key):
            v = str(inp[key])
            if key == "file_path":
                try:
                    v = Path(v).resolve().relative_to(WORKSPACE).as_posix()
                except ValueError:
                    pass
            return v[:300]
    return ""


def tool_result_text(content):
    if isinstance(content, list):
        content = "\n".join(c.get("text", "") for c in content if isinstance(c, dict))
    return str(content or "")[:3000]


class Chat:
    """One conversation: its events are kept in data/chats/<id>.jsonl so history survives restarts."""

    def __init__(self, meta):
        self.meta = meta

    @property
    def file(self):
        return CHATS / f"{self.meta['id']}.jsonl"

    def add(self, ev):
        ev["t"] = time.strftime("%H:%M:%S")
        with self.file.open("a", encoding="utf-8") as f:
            f.write(json.dumps(ev, ensure_ascii=False) + "\n")
        return ev

    def events(self):
        if not self.file.exists():
            return []
        return [json.loads(ln) for ln in self.file.read_text(encoding="utf-8").splitlines() if ln.strip()]


INDEX = DATA / "chats.json"
_index_lock = threading.Lock()


def load_index():
    return json.loads(INDEX.read_text(encoding="utf-8")) if INDEX.exists() else []


def save_meta(meta):
    with _index_lock:
        items = [m for m in load_index() if m["id"] != meta["id"]]
        items.insert(0, meta)
        INDEX.write_text(json.dumps(items, indent=1, ensure_ascii=False), encoding="utf-8")


class Runner:
    """Runs one Claude Code task at a time (two at once could edit the same files)."""

    def __init__(self):
        self.proc = None
        self.chat = None
        self.started = None
        self.lock = threading.Lock()
        self.limits = {}

    def active_info(self):
        if self.proc and self.proc.poll() is None and self.chat:
            return {"chat": self.chat.meta["id"], "title": self.chat.meta["title"],
                    "seconds": int(time.time() - self.started)}
        return None

    def start(self, chat, prompt, mode, model, extra="", files=()):
        exe = find_claude()
        if not exe:
            raise HTTPException(500, "Claude Code was not found on the laptop. Set claude_path in config.json.")
        with self.lock:
            if self.active_info():
                raise HTTPException(409, "Claude is still working on another task. Wait or press Stop.")
            cwd = safe_path(chat.meta["project"])
            args = [exe, "-p", "--output-format", "stream-json", "--verbose",
                    "--append-system-prompt", PHONE_NOTE, "--add-dir", str(UPLOADS),
                    *MODES.get(mode, MODES["edit"])]
            if chat.meta.get("session_id"):
                args += ["--resume", chat.meta["session_id"]]
            if model or CFG.get("model"):
                args += ["--model", model or CFG["model"]]
            chat.add({"kind": "user", "text": prompt, "mode": mode, "files": list(files)})
            env = dict(os.environ, CLAUDE_CODE_ENTRYPOINT="work-anywhere")
            self.proc = subprocess.Popen(
                args, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            self.chat, self.started = chat, time.time()
            self.proc.stdin.write((prompt + extra).encode("utf-8"))
            self.proc.stdin.close()
            chat.meta["updated"] = datetime.now().strftime("%Y-%m-%d %H:%M")
            chat.meta["status"] = "working"
            save_meta(chat.meta)
            threading.Thread(target=self._read, args=(self.proc, chat), daemon=True).start()

    def _read(self, proc, chat):
        err_lines = []
        threading.Thread(target=lambda: err_lines.extend(proc.stderr.read().decode("utf-8", "replace")
                                                         .splitlines()[-20:]), daemon=True).start()
        got_result = False
        for raw in proc.stdout:
            try:
                ev = json.loads(raw.decode("utf-8", "replace"))
            except json.JSONDecodeError:
                continue
            got_result |= self._handle(ev, chat)
        proc.wait()
        time.sleep(0.3)
        if chat.meta.get("status") == "stopped":
            chat.add({"kind": "error", "text": "Stopped from the phone."})
        elif not got_result:
            chat.add({"kind": "error", "text": "Claude ended without an answer.\n" + "\n".join(err_lines)})
            chat.meta["status"] = "error"
        else:
            chat.meta["status"] = "done"
        chat.meta["updated"] = datetime.now().strftime("%Y-%m-%d %H:%M")
        save_meta(chat.meta)

    def _handle(self, ev, chat):
        t = ev.get("type")
        if t == "system" and ev.get("subtype") == "init":
            if ev.get("session_id") and ev["session_id"] != chat.meta.get("session_id"):
                chat.meta["session_id"] = ev["session_id"]
                save_meta(chat.meta)
        elif t == "rate_limit_event":
            for name, w in ((ev.get("rate_limit_info") or {}).get("unifiedWindows") or {}).items():
                self.limits[name] = {"used": w.get("utilization"), "resets": w.get("resetsAt")}
        elif t == "assistant":
            for c in ev.get("message", {}).get("content", []):
                if c.get("type") == "text" and c.get("text", "").strip():
                    chat.add({"kind": "text", "text": c["text"]})
                elif c.get("type") == "tool_use":
                    chat.add({"kind": "tool", "id": c.get("id"), "name": c.get("name"),
                              "summary": summarize_tool(c.get("name"), c.get("input"))})
        elif t == "user":
            content = ev.get("message", {}).get("content", [])
            for c in content if isinstance(content, list) else []:
                if c.get("type") == "tool_result":
                    chat.add({"kind": "tool_result", "id": c.get("tool_use_id"), "error": bool(c.get("is_error")),
                              "text": tool_result_text(c.get("content"))})
        elif t == "result":
            chat.add({"kind": "result", "error": bool(ev.get("is_error")), "text": ev.get("result") or "",
                      "seconds": round((ev.get("duration_ms") or 0) / 1000), "turns": ev.get("num_turns"),
                      "cost": ev.get("total_cost_usd")})
            return True
        return False

    def stop(self):
        p = self.proc
        if p and p.poll() is None:
            if self.chat:
                self.chat.meta["status"] = "stopped"
            if os.name == "nt":
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            else:
                p.kill()
            return True
        return False


RUNNER = Runner()


# ---------------- uploads (image / PDF / Excel from the phone) ----------------
MAX_UPLOAD = 25 * 1024 * 1024
UPLOAD_KINDS = {".png": "image", ".jpg": "image", ".jpeg": "image", ".webp": "image", ".gif": "image",
                ".pdf": "pdf", ".xlsx": "excel", ".xlsm": "excel", ".xls": "excel", ".csv": "csv"}


def _safe_name(name):
    keep = "".join(c if c.isalnum() or c in "._- " else "_" for c in Path(name or "file").name).strip(" .")
    return (keep or "file")[:80]


def _excel_to_csv(path):
    """Claude can't read .xlsx directly, so save every sheet as CSV next to it (works in Plan mode too)."""
    import pandas as pd
    out = []
    sheets = pd.read_excel(path, sheet_name=None)
    for name, df in sheets.items():
        csv = path.with_name(f"{path.stem}__{_safe_name(str(name))}.csv")
        df.to_csv(csv, index=False)
        out.append({"sheet": str(name), "rows": int(len(df)), "cols": int(len(df.columns)), "csv": str(csv)})
    return out


@app.post("/api/upload", dependencies=[Depends(auth)])
async def upload(request: Request, name: str):
    safe = _safe_name(name)
    kind = UPLOAD_KINDS.get(Path(safe).suffix.lower())
    if not kind:
        raise HTTPException(400, "Only images (PNG/JPG/WEBP/GIF), PDF and Excel/CSV files can be uploaded.")
    body = await request.body()
    if not body:
        raise HTTPException(400, "The file is empty.")
    if len(body) > MAX_UPLOAD:
        raise HTTPException(413, "File is bigger than 25 MB.")
    uid = uuid.uuid4().hex[:10]
    folder = UPLOADS / uid
    folder.mkdir(parents=True)
    path = folder / safe
    path.write_bytes(body)
    info = {"id": uid, "name": safe, "kind": kind, "size": len(body), "path": str(path)}
    if kind == "excel":
        try:
            info["sheets"] = _excel_to_csv(path)
        except Exception as e:
            info["sheets"] = []
            info["warning"] = f"Couldn't read the spreadsheet: {e}"
    (folder / "info.json").write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
    return {k: v for k, v in info.items() if k != "path"}


def attachment_note(ids):
    """Turn uploaded file ids into a short note telling Claude where the files are."""
    lines, names = [], []
    for uid in ids[:10]:
        if not uid.isalnum():
            continue
        f = UPLOADS / uid / "info.json"
        if not f.exists():
            continue
        info = json.loads(f.read_text(encoding="utf-8"))
        names.append(info["name"])
        if info["kind"] == "excel":
            sheets = info.get("sheets") or []
            desc = "; ".join(f'sheet "{s["sheet"]}" ({s["rows"]} rows x {s["cols"]} cols) as CSV: {s["csv"]}'
                             for s in sheets) or info.get("warning", "could not be converted")
            lines.append(f"- Excel file {info['path']} (read the CSV copies, not the .xlsx: {desc})")
        else:
            lines.append(f"- {info['kind'].upper()} file: {info['path']}")
    if not lines:
        return "", []
    note = ("\n\nThe user attached these files from their phone. Open them with the Read tool "
            "(it shows images and PDFs; spreadsheets are given as CSV):\n" + "\n".join(lines))
    return note, names


class Ask(BaseModel):
    attachments: list[str] = []   # ids returned by /api/upload
    prompt: str
    chat: str | None = None       # continue this conversation; empty = new one
    project: str = ""             # folder inside the workspace ("" = the whole workspace)
    mode: str = "edit"            # plan | edit | full
    model: str = ""


def get_chat(cid):
    for m in load_index():
        if m["id"] == cid:
            return Chat(m)
    raise HTTPException(404, "Conversation not found.")


@app.get("/api/chats", dependencies=[Depends(auth)])
def chats():
    return {"chats": load_index(), "running": RUNNER.active_info()}


@app.post("/api/ask", dependencies=[Depends(auth)])
def ask(a: Ask):
    if not a.prompt.strip():
        if not a.attachments:
            raise HTTPException(400, "Type what you want Claude to do.")
        a.prompt = "Look at the attached file(s) and tell me what's in them."
    if a.chat:
        chat = get_chat(a.chat)
    else:
        if a.project:
            safe_path(a.project)
        now = datetime.now().strftime("%Y-%m-%d %H:%M")
        chat = Chat({"id": uuid.uuid4().hex[:12], "title": a.prompt.strip().splitlines()[0][:70],
                     "project": a.project, "created": now, "updated": now, "session_id": None, "status": "new"})
    note, names = attachment_note(a.attachments)
    RUNNER.start(chat, a.prompt.strip(), a.mode, a.model, extra=note, files=names)
    return {"chat": chat.meta["id"]}


@app.get("/api/chats/{cid}", dependencies=[Depends(auth)])
def chat_events(cid: str, after: int = 0):
    chat = get_chat(cid)
    evs = chat.events()
    running = RUNNER.active_info()
    return {"meta": chat.meta, "events": evs[after:], "total": len(evs),
            "working": bool(running and running["chat"] == cid), "limits": RUNNER.limits}


@app.post("/api/stop", dependencies=[Depends(auth)])
def stop():
    return {"stopped": RUNNER.stop()}


@app.delete("/api/chats/{cid}", dependencies=[Depends(auth)])
def delete_chat(cid: str):
    running = RUNNER.active_info()
    if running and running["chat"] == cid:
        raise HTTPException(409, "Stop the task first.")
    chat = get_chat(cid)
    chat.file.unlink(missing_ok=True)
    with _index_lock:
        INDEX.write_text(json.dumps([m for m in load_index() if m["id"] != cid], indent=1), encoding="utf-8")
    return {"ok": True}


# ---------------- start ----------------
def tailscale_ip():
    exe = shutil.which("tailscale") or r"C:\Program Files\Tailscale\tailscale.exe"
    try:
        out = subprocess.run([exe, "ip", "-4"], capture_output=True, text=True, timeout=5).stdout.strip()
        return out.splitlines()[0] if out else None
    except (OSError, subprocess.SubprocessError):
        return None


def port_free(port):
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) != 0


if __name__ == "__main__":
    port = int(CFG["port"])
    if not port_free(port):
        sys.exit(f"Port {port} is in use: Work Anywhere is probably already running.")
    login = f"{APP_URL}/?t={CFG['token']}"
    print("=" * 64)
    print("  Work Anywhere is running")
    print("=" * 64)
    print(f"  Workspace : {WORKSPACE}")
    print(f"  Claude    : {find_claude() or 'NOT FOUND - set claude_path in config.json'}")
    print(f"  Laptop    : http://127.0.0.1:{port}/?t={CFG['token']}")
    ts = tailscale_ip()
    if ts:
        print(f"  Phone     : http://{ts}:{port}/?t={CFG['token']}")
    print(f"  App       : {login}   (installable)")
    try:
        import qrcode
        qr = qrcode.QRCode(border=1)
        qr.add_data(login)
        qr.print_ascii(invert=True)
        qrcode.make(login).save(DATA / "connect_qr.png")
        print("  Scan with the phone camera (also saved to data\\connect_qr.png)")
    except Exception:  # noqa: BLE001
        pass
    print("=" * 64)
    uvicorn.run(app, host=CFG["host"], port=port, log_level="warning")
