"""Code tab: edit this project and run commands on the laptop from your phone.

Security: needs the access key like every other API call, AND the request must come from the laptop
itself or from your Tailscale devices (100.x, or `tailscale serve`). Plain Wi-Fi, Tailscale Funnel and
any other tunnel or proxy (they all look like 127.0.0.1) are refused: see security.client_info. The secret
files (access key, mail and database logins) can't be opened here, and every command and saved file is
recorded in your decision log (More -> Permissions). Turn it off in More -> Security.
"""
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

import security

ROOT = Path(__file__).parent.resolve()
HIDE = {".git", "__pycache__", "node_modules", ".venv", "venv", ".mypy_cache", ".pytest_cache"}
PROTECTED = {"data/token.txt", "data/mail.json", "data/db.json"}
MAX_FILE = 2_000_000
GIT_BASH = r"C:\Program Files\Git\bin\bash.exe"


def guard(request: Request):
    import main
    if not main.load_cfg().get("ide", {}).get("enabled", False):
        raise HTTPException(403, "The Code tab is turned off (ide.enabled in config.yaml).")
    info = getattr(request.state, "jb_client", None) or security.client_info(
        request.headers, request.client.host if request.client else "")
    if info["net"] not in ("local", "tailnet"):
        raise HTTPException(403, "For safety the Code tab only works on the laptop or through Tailscale "
                                 "(https://…ts.net address), never over Wi-Fi, a tunnel or the internet.")
    request.state.ide_who = f"{info['ip']} {info.get('user') or ''}".strip()[:80]


def audit(request, action, ref, **info):
    """Every command and file change from the Code tab goes into the decision log."""
    try:
        import db
        db.approval_add(action, "granted", ref=ref, via=getattr(request.state, "ide_who", ""), info=info)
    except Exception:  # noqa: BLE001 - no database yet: the Code tab still works
        pass


router = APIRouter(prefix="/api/ide", dependencies=[Depends(guard)])


def resolve(rel):
    p = (ROOT / (rel or "").lstrip("/\\")).resolve()
    if p != ROOT and ROOT not in p.parents:
        raise HTTPException(400, "Path is outside the project")
    if relpath(p).lower() in PROTECTED:
        raise HTTPException(403, "This file holds a secret (encrypted login or access key): it can't be "
                                 "opened from the app.")
    return p


def relpath(p):
    return p.relative_to(ROOT).as_posix() if p != ROOT else ""


class FileIn(BaseModel):
    path: str
    text: str = ""


class NewIn(BaseModel):
    path: str
    dir: bool = False


class RenameIn(BaseModel):
    path: str
    to: str


class ExecIn(BaseModel):
    cmd: str
    shell: str = "powershell"
    cwd: str = ""


@router.get("/tree")
def tree(path: str = ""):
    d = resolve(path)
    if not d.is_dir():
        raise HTTPException(400, "Not a folder")
    items = []
    for c in d.iterdir():
        if c.name in HIDE or relpath(c).lower() in PROTECTED:
            continue
        st = c.stat()
        items.append({"name": c.name, "path": relpath(c), "dir": c.is_dir(),
                      "size": st.st_size, "mtime": int(st.st_mtime)})
    items.sort(key=lambda i: (not i["dir"], i["name"].lower()))
    return {"path": relpath(d), "root": ROOT.name, "items": items}


@router.get("/file")
def read_file(path: str):
    p = resolve(path)
    if not p.is_file():
        raise HTTPException(404, "File not found")
    if p.stat().st_size > MAX_FILE:
        raise HTTPException(400, "File is too big to edit on the phone (over 2 MB)")
    raw = p.read_bytes()
    if b"\x00" in raw[:4000]:
        raise HTTPException(400, "This is a binary file")
    return {"path": relpath(p), "text": raw.decode("utf-8", errors="replace"),
            "mtime": int(p.stat().st_mtime)}


@router.put("/file")
def write_file(body: FileIn, request: Request):
    p = resolve(body.path)
    audit(request, "ide_save", relpath(p), bytes=len(body.text))
    if p.is_dir():
        raise HTTPException(400, "That is a folder")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(body.text, encoding="utf-8", newline="")
    return {"ok": True, "path": relpath(p), "mtime": int(p.stat().st_mtime)}


@router.post("/new")
def new_item(body: NewIn):
    p = resolve(body.path)
    if p.exists():
        raise HTTPException(409, "Already exists")
    if body.dir:
        p.mkdir(parents=True)
    else:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("", encoding="utf-8")
    return {"ok": True, "path": relpath(p)}


@router.post("/rename")
def rename(body: RenameIn):
    src, dst = resolve(body.path), resolve(body.to)
    if src == ROOT or not src.exists():
        raise HTTPException(400, "Can't rename that")
    if dst.exists():
        raise HTTPException(409, "Target already exists")
    dst.parent.mkdir(parents=True, exist_ok=True)
    src.rename(dst)
    return {"ok": True, "path": relpath(dst)}


@router.delete("/file")
def delete(path: str, request: Request):
    p = resolve(path)
    audit(request, "ide_delete", relpath(p))
    if p == ROOT or not p.exists():
        raise HTTPException(400, "Can't delete that")
    shutil.rmtree(p) if p.is_dir() else p.unlink()
    return {"ok": True}


# ---------------- shell: one background process per command, output polled ----------------
JOBS = {}


def _argv(cmd, shell):
    if shell == "bash" and Path(GIT_BASH).exists():
        return [GIT_BASH, "-lc", cmd]
    if shell == "cmd":
        return ["cmd", "/c", cmd]
    return ["powershell", "-NoProfile", "-NonInteractive", "-Command",
            "[Console]::OutputEncoding=[Text.Encoding]::UTF8; $ProgressPreference='SilentlyContinue'; " + cmd]


@router.post("/exec")
def exec_cmd(body: ExecIn, request: Request):
    if not body.cmd.strip():
        raise HTTPException(400, "Empty command")
    audit(request, "ide_command", body.shell, cmd=body.cmd[:500])
    running = [j for j in JOBS.values() if j["proc"].poll() is None]
    if len(running) >= 3:
        raise HTTPException(409, "3 commands are already running. Stop one first.")
    cwd = resolve(body.cwd)
    env = os.environ | {"PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1", "FORCE_COLOR": "0",
                        "GIT_TERMINAL_PROMPT": "0"}
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    proc = subprocess.Popen(_argv(body.cmd, body.shell), cwd=cwd, env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, creationflags=flags)
    jid = uuid.uuid4().hex[:8]
    job = {"id": jid, "cmd": body.cmd, "shell": body.shell, "proc": proc, "out": "",
           "started": time.time(), "code": None}
    JOBS[jid] = job

    def pump():
        while True:
            chunk = proc.stdout.read1(4096) if hasattr(proc.stdout, "read1") else proc.stdout.read(1024)
            if not chunk:
                break
            job["out"] = (job["out"] + chunk.decode("utf-8", errors="replace"))[-300_000:]
        job["code"] = proc.wait()

    threading.Thread(target=pump, daemon=True).start()
    for old in [k for k, j in JOBS.items() if j["code"] is not None and time.time() - j["started"] > 3600]:
        JOBS.pop(old, None)
    return {"id": jid}


@router.get("/exec/{jid}")
def exec_poll(jid: str, since: int = 0):
    job = JOBS.get(jid)
    if not job:
        raise HTTPException(404, "Command not found (the server may have restarted)")
    out = job["out"]
    since = min(since, len(out))
    return {"out": out[since:], "total": len(out), "done": job["code"] is not None, "code": job["code"],
            "seconds": round(time.time() - job["started"])}


@router.post("/exec/{jid}/kill")
def exec_kill(jid: str):
    job = JOBS.get(jid)
    if job and job["proc"].poll() is None:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(job["proc"].pid)], capture_output=True)
    return {"ok": True}


@router.post("/restart")
def restart():
    """Restart the JobBot server (after you edit its code). The app reconnects by itself."""
    def later():
        time.sleep(1.0)
        exe = Path(sys.executable)
        pyw = exe.with_name("pythonw.exe")
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        subprocess.Popen([str(pyw if pyw.exists() else exe), str(ROOT / "server.py")], cwd=ROOT,
                         creationflags=flags, close_fds=True)
        os._exit(0)

    threading.Thread(target=later, daemon=True).start()
    return {"ok": True, "message": "Restarting… the app reconnects in a few seconds."}
