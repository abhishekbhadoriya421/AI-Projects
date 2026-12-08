"""JobBot server: runs 24/7 on the laptop. The phone app and the web page talk to it.

Start:  python server.py         (or double-click start_server.bat)
Then open the URL it prints on your phone (scan the QR code) and "Install app".

At startup it also starts Redis (the work queue) and the background workers (their own console
window: you see every step). Searches, AI analyses, tailoring, form filling and emails all run
as tasks on those workers, several at once. The Live screen in the app shows all of it.
Nothing that acts for you outside this laptop (submitting a form, sending an email) happens
without your explicit permission, and every permission decision is stored in MySQL.
"""
import json
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import traceback
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

import pymysql
import uvicorn
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import agent
import apply_bot
import db
import ide
import inbox as mailbox
import jobqueue as jq
import learning
import mailer
import main as bot
import outreach
import pipeline
import security
import services
import trainer
import utils
from job_sources import SOURCES
from ollama_client import OllamaClient, OllamaError

ROOT = Path(__file__).parent
DATA = ROOT / "data"
WEB = ROOT / "web"
DATA.mkdir(exist_ok=True)
STATE_FILE = DATA / "state.json"
TOKEN_FILE = DATA / "token.txt"

if sys.stdout is None:  # started with pythonw (no console): log to a file instead
    sys.stdout = sys.stderr = open(DATA / "server.log", "a", encoding="utf-8", buffering=1)
else:  # Windows consoles default to cp1252: never crash on symbols or accented job titles
    for _s in (sys.stdout, sys.stderr):
        try:
            _s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def load_state():
    return json.loads(STATE_FILE.read_text(encoding="utf-8")) if STATE_FILE.exists() else {}


def save_state(**kw):
    s = load_state() | kw
    STATE_FILE.write_text(json.dumps(s, indent=2), encoding="utf-8")


def save_token(tok):
    security.write_atomic(TOKEN_FILE, security.protect(tok))


def get_token():
    """The app's access key. Stored encrypted with your Windows account (data/token.txt = "dpapi:...")."""
    raw = TOKEN_FILE.read_text(encoding="utf-8").strip() if TOKEN_FILE.exists() else ""
    try:
        tok = security.unprotect(raw)
    except security.SecretError:
        print("The saved access key was encrypted by another Windows user or PC: making a new one "
              "(log in again on your devices: run show_login.bat).")
        tok = ""
    if len(tok) < 16:
        tok = secrets.token_urlsafe(24)
    if not security.is_protected(raw) or not raw:
        save_token(tok)                    # new, or plain text from an older JobBot: encrypt it
    return tok


TOKEN = get_token()
LOCKOUT, DEVICES = security.Lockout(), security.Devices()


def requester(request: Request):
    """Where this request really comes from (see security.client_info)."""
    info = getattr(request.state, "jb_client", None)
    return info or security.client_info(request.headers, request.client.host if request.client else "")


def auth(request: Request):
    """Every /api call needs the access key in the Authorization header (never in the URL, where it
    would end up in browser history and logs). Too many wrong keys from one device: locked out 15 min."""
    info = requester(request)
    key = info["ip"] or "?"
    if LOCKOUT.is_blocked(key):
        raise HTTPException(429, "Too many wrong access keys from this device. Try again in 15 minutes.")
    tok = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    if not tok or not secrets.compare_digest(tok.encode("utf-8", "replace"), TOKEN.encode()):
        LOCKOUT.failed(key)
        raise HTTPException(401, "Missing or wrong access key")
    LOCKOUT.succeeded(key)
    DEVICES.touch(via(request), info["net"])


def via(request: Request):
    """Where a decision came from, stored with every permission (device + real address + Tailscale user)."""
    ua = request.headers.get("user-agent", "")
    dev = next((n for k, n in (("Android", "Android phone"), ("iPhone", "iPhone"), ("iPad", "iPad"),
                               ("Windows", "Windows PC"), ("Macintosh", "Mac"), ("Linux", "Linux"),
                               ("Python-urllib", "Termux"))
                if k in ua), "app")
    info = requester(request)
    return f"{dev} {info['ip']}{' ' + info['user'] if info.get('user') else ''}".strip()[:80]


# ---------------- exclusive server jobs (training, building a model, learning) ----------------
class Runner:
    """The few heavy jobs that must run alone (they use the whole GPU). Everything else is a task
    on the workers."""

    def __init__(self):
        self.lock = threading.Lock()
        self.task = None
        self.stop = threading.Event()

    def busy(self):
        return self.task is not None and self.task["state"] == "running"

    def start(self, kind, label, fn):
        """fn(log, stop, run_id). Every line is also saved to MySQL (logs table)."""
        with self.lock:
            if self.busy():
                raise HTTPException(409, f"Busy with: {self.task['label']}. Wait or press Stop.")
            self.stop.clear()
            try:
                run_id = db.run_start(kind, label)
            except Exception:  # noqa: BLE001 - tasks still run if MySQL is briefly down
                run_id = None
            t = {"id": uuid.uuid4().hex[:8], "run_id": run_id, "kind": kind, "label": label,
                 "state": "running", "log": [], "started": now(), "finished": None, "result": None}
            self.task = t

        def log(msg):
            line = f"{time.strftime('%H:%M:%S')} {msg}"
            t["log"].append(line)
            del t["log"][:-3000]
            try:  # logging must never kill the task
                print(line)
                if run_id:
                    db.log(run_id, str(msg))
                jq.emit("server", str(msg), run=run_id)
            except Exception:  # noqa: BLE001
                pass

        def run():
            stats = None
            try:
                log(f"▶ {label}")
                t["result"] = fn(log, self.stop, run_id)
                stats = t["result"] if isinstance(t["result"], dict) else {"result": t["result"]}
                t["state"] = "done"
                log("✔ Finished")
            except (bot.Stopped, InterruptedError):
                t["state"] = "stopped"
                log("■ Stopped by you")
            except Exception as e:  # noqa: BLE001 - show any failure in the app
                t["state"] = "error"
                log(f"✖ Error: {e}")
                traceback.print_exc()
            finally:
                t["finished"] = now()
                try:
                    if run_id:
                        db.run_finish(run_id, t["state"], stats)
                except Exception:  # noqa: BLE001
                    pass

        threading.Thread(target=run, daemon=True).start()
        return self.public()

    def public(self, since=0):
        if not self.task:
            return {"state": "idle", "lines": [], "total": 0}
        t = self.task
        return {k: v for k, v in t.items() if k not in ("log", "result")} | {
            "lines": t["log"][since:], "total": len(t["log"])}


runner = Runner()
BOOT = {"state": "starting", "log": []}


def boot_log(msg):
    BOOT["log"].append(f"{time.strftime('%H:%M:%S')} {msg}")
    del BOOT["log"][:-60]
    print(msg)


# ---------------- helpers ----------------
def cfg():
    return bot.load_cfg()


def client(c=None):
    c = c or cfg()
    o = c["ollama"]
    return OllamaClient(o["host"], o["model"], o.get("num_ctx", 6144), o.get("temperature", 0.3),
                        o.get("timeout", 900), o.get("think"), options=bot.llm_options(c))


def find_row(jid):
    row = db.get_job(jid)
    if not row:
        raise HTTPException(404, "Job not found")
    return row


def job_folder(row):
    if not row.get("folder"):
        raise HTTPException(400, "This job has no tailored files yet")
    p = Path(row["folder"])
    if not p.exists():
        raise HTTPException(404, "Files for this job were deleted")
    return p


def read(p):
    return p.read_text(encoding="utf-8") if p.exists() else ""


def job_meta(row):
    return {"title": row["title"], "company": row["company"], "url": row["url"], "score": row["score"]}


def resume_path():
    p = utils.resolve_path(cfg()["profile"]["resume_file"])
    return p if p.is_absolute() else ROOT / p


def enqueue(*a, **k):
    """jq.enqueue, with a clear message for the app when Redis is down."""
    try:
        return jq.enqueue(*a, **k)
    except jq.RedisDown as e:
        raise HTTPException(503, str(e))


def where(row):
    return f"{(row.get('title') or '')[:60]} @ {(row.get('company') or '')[:30]}"


def write_settings(section, values):
    current = json.loads(bot.SETTINGS.read_text(encoding="utf-8")) if bot.SETTINGS.exists() else {}
    current.setdefault(section, {}).update(values)
    security.write_atomic(bot.SETTINGS, json.dumps(current, indent=2, ensure_ascii=False))


# ---------------- API ----------------
app = FastAPI(title="JobBot", docs_url=None, redoc_url=None, openapi_url=None)
api = APIRouter(prefix="/api", dependencies=[Depends(auth)])


class Guard:
    """Runs before every request: refuses networks you didn't allow (plain Wi-Fi, the internet), adds
    security headers (a strict Content-Security-Policy for the app, so a malicious job posting can't run
    code in it) and stops browsers from caching your data."""

    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.inner(scope, receive, send)
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers") or []}
        info = security.client_info(headers, (scope.get("client") or ("", 0))[0])
        scope.setdefault("state", {})["jb_client"] = info
        is_api = scope.get("path", "").startswith("/api/")
        if not security.allowed(info["net"], cfg().get("server") or {}):
            msg = security.refusal(info["net"])
            if is_api:
                body, ctype = json.dumps({"detail": msg, "code": "network"}).encode(), b"application/json"
            else:
                body = (f"<!DOCTYPE html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
                        f"<title>JobBot</title><body style='font:16px system-ui;padding:24px;max-width:560px'>"
                        f"<h2>🔒 Not allowed from this network</h2><p>{msg}</p>").encode()
                ctype = b"text/html; charset=utf-8"
            await send({"type": "http.response.start", "status": 403,
                        "headers": [(b"content-type", ctype), (b"content-length", str(len(body)).encode())]
                        + security.HEADERS})
            await send({"type": "http.response.body", "body": body})
            return

        async def send_with_headers(msg):
            if msg["type"] == "http.response.start":
                extra = list(security.HEADERS)
                extra.append((b"cache-control", b"no-store") if is_api else
                             (b"content-security-policy", security.CSP.encode()))
                msg = msg | {"headers": list(msg.get("headers") or []) + extra}
            await send(msg)

        await self.inner(scope, receive, send_with_headers)


app.add_middleware(Guard)


@app.exception_handler(db.NotConfigured)
def _no_db(_req, e):
    return JSONResponse({"detail": str(e), "code": "db_setup"}, status_code=503)


@app.exception_handler(pymysql.err.OperationalError)
def _db_down(_req, e):
    return JSONResponse({"detail": f"MySQL is not reachable (is the MySQL94 service running?): {e}",
                         "code": "db_down"}, status_code=503)


@app.exception_handler(jq.RedisDown)
def _redis_down(_req, e):
    return JSONResponse({"detail": str(e), "code": "redis_down"}, status_code=503)


class TextIn(BaseModel):
    text: str


class StatusIn(BaseModel):
    status: str
    note: str = ""


class FeedbackIn(BaseModel):
    kind: str
    rating: str
    comment: str = ""


class TailorIn(BaseModel):
    description: str
    title: str = "Target role"
    company: str = "Company"
    url: str = ""


class ChatIn(BaseModel):
    messages: list
    model: Optional[str] = None
    use_resume: bool = False


class LessonIn(BaseModel):
    status: Optional[str] = None
    text: Optional[str] = None
    kind: Optional[str] = None


class NewLessonIn(BaseModel):
    text: str
    kind: str = "all"


class BuildIn(BaseModel):
    name: str = "jobbot"
    base: Optional[str] = None


class ApplyIn(BaseModel):
    ids: list[str]
    mode: str = "review"
    consent: bool = False


class BulkIn(BaseModel):
    ids: list[str]
    action: str


class DbSetupIn(BaseModel):
    user: str = "root"
    password: str
    host: str = "127.0.0.1"
    port: int = 3306


class TrainIn(BaseModel):
    epochs: int = 3


class UseIn(BaseModel):
    on: bool


class AnswersIn(BaseModel):
    answers: dict
    save: bool = True


class EmailIn(BaseModel):
    to: Optional[str] = None
    subject: Optional[str] = None
    body: Optional[str] = None


class KeywordsIn(BaseModel):
    task_id: int
    keywords: list[str] = []


class PauseIn(BaseModel):
    on: bool
    pool: Optional[str] = None


class WorkersIn(BaseModel):
    threads: Optional[dict] = None
    console: Optional[bool] = None


# ---------------- status + live view ----------------
def live_summary():
    out = {"redis": jq.ok(), "boot": BOOT["state"]}
    if not out["redis"]:
        return out
    ws = jq.workers()
    q = jq.queue_lengths()
    out |= {"workers": len(ws), "busy": sum(w.get("state") == "busy" for w in ws),
            "queued": sum(q.values()), "paused": jq.paused()}
    return out


def active_run_row():
    return db.q1("SELECT id, label, started FROM runs WHERE kind='run' AND state='running' ORDER BY id DESC LIMIT 1")


def setup_checklist(c):
    """What still needs doing so JobBot can find and apply to jobs for you (Home shows the missing ones)."""
    ap = c.get("applicant") or {}
    try:
        resume_ok = len(utils.load_resume(str(resume_path())).strip()) > 300
    except Exception:  # noqa: BLE001
        resume_ok = False
    return [
        {"key": "resume", "done": resume_ok, "text": "Add your resume", "href": "#settings/resume"},
        {"key": "profile", "done": bool(ap.get("notice_period") and ap.get("expected_ctc")),
         "text": "Fill your apply profile (notice period, expected salary)", "href": "#settings/profile"},
        {"key": "mail", "done": mailer.configured(), "text": "Connect your Gmail (to email HR and referrals)",
         "href": "#mail"},
        {"key": "search", "done": bool(pipeline.perm(c, "auto_search") and
                                       float((c.get("schedule") or {}).get("auto_run_every_hours") or 0) > 0),
         "text": "Turn on automatic job search", "href": "#perms"},
        {"key": "auto_apply", "done": pipeline.perm(c, "auto_apply", False),
         "text": "Let JobBot prepare applications for your best matches", "href": "#perms"},
    ]


@api.get("/status")
def status():
    c = cfg()
    try:
        models, ok = client(c).list_models(), True
    except Exception:  # noqa: BLE001
        models, ok = [], False
    out = {"ollama_ok": ok, "model": c["ollama"]["model"], "models": models,
           "model_installed": c["ollama"]["model"] in models, "task": runner.public(),
           "auto_run_every_hours": c.get("schedule", {}).get("auto_run_every_hours", 0),
           "auto_run_at": c.get("schedule", {}).get("auto_run_at") or "",
           "ai_hours": c.get("schedule", {}).get("ai_hours") or "", "ai_allowed_now": ai_allowed(c),
           "auto_search": pipeline.perm(c, "auto_search"),
           "last_auto_run": load_state().get("last_auto_run"), "server_time": now(),
           "db": {"configured": db.configured()}, "ide": bool(c.get("ide", {}).get("enabled")),
           "live": live_summary()}
    if not db.configured():
        return out
    try:
        lsum = learning.summary()
        last = db.last_search_run()
        rep = db.skill_report_latest()
        run = active_run_row()
        out |= {"counts": db.counts(),
                "learning": {"pending": lsum["pending"], "feedback_new": lsum["feedback_new"]},
                "needs_you": len(db.apps(("review", "needs_you", "email_review", "failed"))),
                "inbox": len(inbox_items()),
                "applying": len(db.apps(db.APP_ACTIVE)),
                "applied_today": db.submitted_today(),
                "last_run": {"id": last["id"], "digest": last["digest"], "finished": last["finished"]}
                if last else None,
                "active_run": run,
                "unseen_runs": db.unseen_runs(),
                "skills_headline": ((rep or {}).get("plan") or {}).get("headline"),
                "setup": setup_checklist(c),
                "auto_apply": pipeline.perm(c, "auto_apply", False),
                "db": {"configured": True, "ok": True}}
    except Exception as e:  # noqa: BLE001
        out["db"] = {"configured": True, "ok": False, "error": str(e)[:200]}
    return out


@api.get("/live")
def live(after: int = 0):
    """Everything happening right now: workers, queues, running tasks, the live feed, AI speed."""
    out = jq.snapshot(after) | {"pools": jq.POOLS, "process": services.worker_process(),
                                "boot": BOOT, "server_task": {k: v for k, v in runner.public().items()
                                                              if k != "lines"}}
    c = cfg()
    out["threads"] = jq.DEFAULT_THREADS | ((c.get("workers") or {}).get("threads") or {})
    out["console"] = bool((c.get("workers") or {}).get("console", True))
    if db.configured():
        out["running"] = db.tasks(states=("running",), limit=40)
        out["waiting"] = db.tasks(states=("queued",), limit=40)
        out["recent"] = db.q(f"SELECT {db.TASK_LIST_COLS} FROM tasks WHERE state NOT IN ('queued','running') "
                             "ORDER BY COALESCE(finished, created) DESC LIMIT 25")
        run = active_run_row()
        if run and out.get("redis"):
            run["counters"] = jq.run_get(run["id"])
            run["tasks"] = db.task_counts(run["id"])
        out["run"] = run
        out["ai"] = db.llm_stats(1)
        out["inbox"] = len(inbox_items())
    return out


@api.get("/tasks")
def tasks_list(run_id: Optional[int] = None, state: str = "", kind: str = "", ref: str = "", limit: int = 100):
    return db.tasks(run_id=run_id, states=tuple(state.split(",")) if state else None, kind=kind or None,
                    ref=ref or None, limit=min(limit, 500))


@api.get("/tasks/{tid}")
def task_detail(tid: int):
    t = db.task_get(tid)
    if not t:
        raise HTTPException(404, "Task not found")
    t["ai_calls"] = db.llm_calls(task_id=tid)
    t["children"] = db.q("SELECT state, COUNT(*) n FROM tasks WHERE parent_id=%s GROUP BY state", (tid,))
    t["kind_info"] = jq.KINDS.get(t["kind"], ("", "", True))[1]
    t["retry_safe"] = jq.KINDS.get(t["kind"], ("", "", False))[2]
    if t["kind"] in ("apply", "draft_email") and t.get("ref"):
        t["app_id"] = int(t["ref"])
    if t["kind"] in ("analyze", "tailor") and t.get("ref"):
        t["job_id"] = t["ref"]
    return t


@api.post("/tasks/{tid}/cancel")
def task_cancel(tid: int, request: Request):
    t = db.task_get(tid)
    if not t:
        raise HTTPException(404, "Task not found")
    if not jq.cancel_task(tid, f"Cancelled by you ({via(request)})"):
        raise HTTPException(400, f"This task is '{t['state']}'")
    return {"ok": True, "message": "Cancelled" if t["state"] == "queued" else
            "Stopping at its next safe point (an AI call can take a minute)"}


@api.post("/tasks/{tid}/retry")
def task_retry(tid: int):
    t = db.task_get(tid)
    if not t:
        raise HTTPException(404, "Task not found")
    if t["state"] in db.TASK_OPEN:
        raise HTTPException(400, "It is still queued or running")
    if t["kind"] in ("apply", "draft_email", "send_email"):
        raise HTTPException(400, "Retry it from the application (it may need your permission again)")
    p = t.get("payload") or {}
    if t["kind"] == "analyze":
        p = p | {"again": True}
    nid = enqueue(t["kind"], f"Retry: {t['label']}"[:300], p, ref=t.get("ref"), parent_id=tid, urgent=True)
    return {"task_id": nid}


@api.get("/llm")
def llm_list(limit: int = 50):
    return {"calls": db.llm_calls(limit=min(limit, 300)), "stats_1h": db.llm_stats(1), "stats_24h": db.llm_stats(24)}


@api.get("/llm/{cid}")
def llm_detail(cid: int):
    c = db.llm_call_get(cid)
    if not c:
        raise HTTPException(404, "Not found")
    return c


@api.post("/pause")
def pause(body: PauseIn, request: Request):
    if body.pool and body.pool not in jq.POOLS:
        raise HTTPException(400, "Unknown pool")
    jq.set_paused(body.on, body.pool)
    db.approval_add("pause" if body.on else "resume", "granted", ref=body.pool or "all", via=via(request))
    return {"ok": True}


@api.get("/workers")
def workers_get():
    c = cfg()
    w = c.get("workers") or {}
    return {"threads": jq.DEFAULT_THREADS | (w.get("threads") or {}), "console": bool(w.get("console", True)),
            "pools": jq.POOLS, "process": services.worker_process(), "workers": jq.workers()}


LIMITS = {"net": (1, 8), "ai": (1, 2), "browser": (0, 3), "mail": (0, 2)}


@api.put("/workers")
def workers_put(body: WorkersIn):
    vals = {}
    if body.threads is not None:
        th = {}
        for k, v in body.threads.items():
            if k in LIMITS:
                lo, hi = LIMITS[k]
                th[k] = max(lo, min(hi, int(v)))
        vals["threads"] = th
    if body.console is not None:
        vals["console"] = bool(body.console)
    if vals:
        write_settings("workers", vals)
    threading.Thread(target=services.restart_workers, args=(cfg(), boot_log), daemon=True).start()
    return workers_get() | {"message": "Saved. The workers restart (current steps finish first)."}


@api.post("/workers/restart")
def workers_restart():
    threading.Thread(target=services.restart_workers, args=(cfg(), boot_log), daemon=True).start()
    return {"ok": True, "message": "Restarting the workers: their current steps finish first."}


# ---------------- searching ----------------
@api.post("/runs/seen")
def runs_seen():
    db.mark_runs_seen()
    return {"ok": True}


@api.get("/task")
def task(since: int = 0):
    return runner.public(since)


@api.post("/run")
def run():
    db.conn()
    try:
        rid = pipeline.start_run(cfg(), "you")
    except pipeline.Busy as e:
        raise HTTPException(409, str(e))
    return {"ok": True, "run_id": rid, "message": f"Search #{rid} started: watch it on Live"}


@api.post("/tailor")
def tailor(body: TailorIn):
    if len(body.description.strip()) < 50:
        raise HTTPException(400, "Paste the full job description (at least a few lines).")
    tid = enqueue("tailor_text", f"Analyse + tailor: {body.title[:60]} @ {body.company[:30]}",
                  body.model_dump(), urgent=True)
    return {"ok": True, "task_id": tid}


@api.post("/stop")
def stop():
    msgs = []
    r = active_run_row()
    if r:
        n = pipeline.stop_run(r["id"])
        msgs.append(f"Search #{r['id']} stopped ({n} task(s) cancelled)")
    if runner.busy():
        runner.stop.set()
        msgs.append(f"Stopping '{runner.task['label']}' after its current step")
    return {"ok": True, "message": "; ".join(msgs) or "Nothing is running"}


APPLYING = ("queued", "filling", "review", "submit", "submitting", "needs_you", "failed", "drafting",
            "email_review", "sending")


@api.get("/jobs")
def jobs(status: str = "scored"):
    latest = {}
    for a in db.apps(limit=1000):
        latest.setdefault(a["job_id"], a)
    if status == "applying":
        rows = [db.get_job(j) for j, a in latest.items() if a["state"] in APPLYING]
        rows = [r for r in rows if r]
    else:
        rows = db.list_jobs(status)
    return [{k: r.get(k) for k in ("id", "status", "score", "shortlist_chance", "title", "company",
                                   "location", "source", "url", "note", "summary", "first_seen",
                                   "years_required", "apply_method", "apply_target", "next_action")}
            | {"has_files": bool(r.get("folder")),
               "app": {"id": latest[r["id"]]["id"], "state": latest[r["id"]]["state"],
                       "method": latest[r["id"]].get("method")}
               if r["id"] in latest else None} for r in rows]


@api.get("/jobs/{jid}")
def job_detail(jid: str):
    row = find_row(jid)
    out = {k: v for k, v in row.items() if k != "folder"} | {"has_files": bool(row.get("folder"))}
    out["analysis"] = row.get("analysis") or {}
    if out["analysis"]:
        try:
            out["analysis"] = agent.clean_analysis(out["analysis"], utils.load_resume(str(resume_path())))
            out["summary"] = out["analysis"].get("summary") or out["summary"]
        except FileNotFoundError:
            pass
    if row.get("folder") and Path(row["folder"]).exists():
        f = Path(row["folder"])
        out |= {"resume": read(f / "resume.md"), "cover": read(f / "cover_letter.txt"),
                "fact_check": json.loads(read(f / "fact_check.json") or "{}")}
    out["events"] = db.events(jid)
    out["how"] = apply_bot.detect_method(bot.job_from_row(row), row.get("analysis"))
    a = db.app_for_job(jid)
    if a:
        e = db.q1("SELECT id, state, to_addr, subject FROM emails WHERE app_id=%s ORDER BY id DESC LIMIT 1",
                  (a["id"],))
        out["app"] = ({k: a.get(k) for k in ("id", "state", "mode", "method", "ats", "apply_url", "filled",
                                            "missing", "error", "approved_at", "finished", "approval_id")}
                      | {"has_shot": bool(a.get("screenshot")), "steps": len(a.get("trace") or []),
                         "email": e})
    else:
        out["app"] = None
    out["tasks"] = db.tasks(ref=jid, limit=20)
    return out


@api.post("/jobs/{jid}/tailor")
def job_tailor(jid: str):
    row = find_row(jid)
    return {"ok": True, "task_id": enqueue("tailor", f"Tailor: {where(row)}", {"job_id": jid}, ref=jid,
                                           urgent=True)}


@api.post("/jobs/{jid}/analyze")
def job_analyze(jid: str):
    row = find_row(jid)
    return {"ok": True, "task_id": enqueue("analyze", f"Analyse: {where(row)}", {"job_id": jid, "again": True},
                                           ref=jid, urgent=True)}


@api.post("/jobs/bulk")
def jobs_bulk(body: BulkIn):
    rows = [find_row(j) for j in dict.fromkeys(body.ids)]
    if body.action == "skip":
        for r in rows:
            db.update_job(r["id"], status="skipped", note="Skipped by you")
        return {"ok": True, "count": len(rows)}
    if body.action in ("tailor", "analyze"):
        ids = [enqueue(body.action, f"{'Tailor' if body.action == 'tailor' else 'Analyse'}: {where(r)}",
                       {"job_id": r["id"], "again": True}, ref=r["id"]) for r in rows]
        return {"ok": True, "count": len(ids), "task_ids": ids,
                "message": f"{len(ids)} task(s) queued: the AI worker does them one by one (see Live)"}
    raise HTTPException(400, "action must be skip, tailor or analyze")


@api.put("/jobs/{jid}/status")
def job_status(jid: str, body: StatusIn):
    if body.status not in db.JOB_STATUSES:
        raise HTTPException(400, f"Status must be one of {db.JOB_STATUSES}")
    row = find_row(jid)
    if body.status in ("interview", "offer", "rejected") and body.status != row["status"]:
        learning.add_feedback("score", rating=body.status, comment=body.note, job=job_meta(row))
    return db.update_job(jid, status=body.status, note=body.note)


def _save_edit(jid, filename, kind, text):
    row = find_row(jid)
    f = job_folder(row)
    before = read(f / filename)
    if before.strip() == text.strip():
        return {"ok": True, "changed": False}
    (f / filename).write_text(text, encoding="utf-8")
    if filename == "resume.md":
        utils.markdown_to_docx(text, f / "resume.docx")
    (f / ("resume.pdf" if filename == "resume.md" else "cover_letter.pdf")).unlink(missing_ok=True)
    learning.add_feedback(kind, rating="edit", job=job_meta(row), before=before, after=text)
    db.add_event(jid, f"edited:{kind}", "")
    return {"ok": True, "changed": True}


@api.put("/jobs/{jid}/resume")
def job_resume(jid: str, body: TextIn):
    return _save_edit(jid, "resume.md", "resume", body.text)


@api.put("/jobs/{jid}/cover")
def job_cover(jid: str, body: TextIn):
    return _save_edit(jid, "cover_letter.txt", "cover", body.text)


@api.post("/jobs/{jid}/feedback")
def job_feedback(jid: str, body: FeedbackIn):
    if body.kind not in ("score", "resume", "cover"):
        raise HTTPException(400, "kind must be score, resume or cover")
    return learning.add_feedback(body.kind, body.rating, body.comment, job_meta(find_row(jid)))


def _person():
    return utils.slug(read(resume_path()).splitlines()[0].lstrip("# ") or "Resume", 30)


@api.get("/jobs/{jid}/resume.docx")
def job_docx(jid: str):
    row = find_row(jid)
    f = job_folder(row) / "resume.docx"
    return FileResponse(f, filename=f"{_person()}_Resume_{utils.slug(row['company'], 25)}.docx")


@api.get("/jobs/{jid}/resume.pdf")
def job_pdf(jid: str):
    row = find_row(jid)
    folder = job_folder(row)
    pdf, md = folder / "resume.pdf", folder / "resume.md"
    if not pdf.exists() or pdf.stat().st_mtime < md.stat().st_mtime:
        utils.markdown_to_pdf(md.read_text(encoding="utf-8"), pdf)
    return FileResponse(pdf, filename=f"{_person()}_Resume_{utils.slug(row['company'], 25)}.pdf")


@api.get("/jobs/{jid}/cover.txt")
def job_cover_file(jid: str):
    row = find_row(jid)
    return FileResponse(job_folder(row) / "cover_letter.txt",
                        filename=f"Cover_Letter_{utils.slug(row['company'], 25)}.txt")


# ---------------- applying (only with your explicit permission) ----------------
@api.post("/apply")
def apply(body: ApplyIn, request: Request):
    """Bulk apply. Your permission is stored for each job; forms go to the browser workers, email
    applications to the AI (draft only: you approve each email before it is sent)."""
    if not body.consent:
        raise HTTPException(400, "Tick the permission box to let JobBot apply for you.")
    if body.mode not in ("review", "auto"):
        raise HTTPException(400, "mode must be review or auto")
    if not jq.ok():
        raise HTTPException(503, "Redis is not running, so applications can't start. See Live.")
    src = via(request)
    created, skipped, manual = [], [], []
    for jid in dict.fromkeys(body.ids):
        row = find_row(jid)
        a = db.app_for_job(jid)
        if row["status"] in ("applied", "interview", "offer") or (
                a and a["state"] in db.APP_ACTIVE + ("needs_you",)):
            skipped.append({"id": jid, "title": where(row), "why": "already applied, or an application is open"})
            continue
        how = apply_bot.detect_method(bot.job_from_row(row), row.get("analysis"))
        db.update_job(jid, apply_method=how["method"], apply_target=how["target"][:500],
                      next_action=how["action"][:300])
        if how["method"] == "manual":
            manual.append({"id": jid, "title": where(row), "why": how["action"], "url": row["url"]})
            continue
        app_id = db.app_create(jid, body.mode, how["method"])
        pid = db.approval_add("apply", "granted", ref=jid, via=src,
                              info={"app_id": app_id, "title": row["title"], "company": row["company"],
                                    "method": how["method"], "target": how["target"], "mode": body.mode})
        db.app_update(app_id, approval_id=pid)
        mode_txt = "check the form before it is submitted" if body.mode == "review" else "submit directly"
        apply_bot.Trace(app_id)(
            "approved", f"You gave permission to apply ({mode_txt if how['method'] == 'form' else 'by email: you approve the email before it is sent'}) "
                        f"from {src}. Permission #{pid}.", method=how["method"], target=how["target"],
            mode=body.mode, how_the_posting_says=how.get("how") or None)
        if how["method"] == "form":
            tid = enqueue("apply", f"Apply: {where(row)}", {"app_id": app_id}, ref=str(app_id))
        else:
            tid = enqueue("draft_email", f"Email draft: {where(row)}", {"app_id": app_id, "to": how["target"]},
                          ref=str(app_id))
        db.add_event(jid, "apply:approved", f"You approved applying ({how['method']}, {body.mode})")
        created.append({"app_id": app_id, "task_id": tid, "job_id": jid, "title": where(row),
                        "method": how["method"], "target": how["target"]})
    forms = sum(c["method"] == "form" for c in created)
    mails = len(created) - forms
    parts = []
    if forms:
        parts.append(f"{forms} form(s) queued for the browser workers")
    if mails:
        parts.append(f"{mails} email application(s): the AI drafts them, you approve each one")
    if manual:
        parts.append(f"{len(manual)} need you to apply yourself")
    return {"created": len(created), "items": created, "skipped": skipped, "manual": manual,
            "message": "; ".join(parts) or "Nothing new to apply to"}


@api.get("/apps")
def apps_list(state: str = ""):
    return db.apps(tuple(state.split(",")) if state else None)


def _app(aid):
    a = db.app_get(aid)
    if not a:
        raise HTTPException(404, "Application not found")
    return a


@api.post("/apps/{aid}/submit")
def app_submit(aid: int, request: Request):
    """Your second permission (check-first mode): submit this filled form."""
    a = _app(aid)
    if a.get("method") == "email":
        raise HTTPException(400, "This application is by email: approve the email instead.")
    if a["state"] not in ("review", "needs_you", "failed"):
        raise HTTPException(400, f"Can't submit an application that is '{a['state']}'")
    row = db.get_job(a["job_id"]) or {}
    pid = db.approval_add("submit", "granted", ref=aid, via=via(request),
                          info={"job": a["job_id"], "title": row.get("title"), "company": row.get("company"),
                                "fields": len(a.get("filled") or [])})
    db.app_update(aid, state="submit", error=None)
    apply_bot.Trace(aid)("approved", f"You approved submitting the filled form ({via(request)}). Permission #{pid}.")
    db.add_event(a["job_id"], "apply:submit-approved", "You approved submitting")
    tid = enqueue("apply", f"Submit: {where(row)}", {"app_id": aid}, ref=str(aid), urgent=True)
    return {"ok": True, "task_id": tid}


@api.post("/apps/{aid}/answers")
def app_answers(aid: int, body: AnswersIn, request: Request):
    """Your answers to the questions the bot couldn't answer; then it fills the form again."""
    a = _app(aid)
    given = {str(k): str(v).strip() for k, v in body.answers.items() if str(v).strip()}
    if not given:
        raise HTTPException(400, "Type at least one answer")
    filled = {f[0]: (f[1], f[2] if len(f) > 2 else "earlier fill") for f in (a.get("filled") or []) if f}
    filled |= {k: (v, "you (answered in the app)") for k, v in given.items()}
    db.app_update(aid, filled=[[k, v, s] for k, (v, s) in filled.items()], state="queued", error=None,
                  missing=[m for m in (a.get("missing") or []) if m not in given])
    db.approval_add("answers", "granted", ref=aid, via=via(request), info={"questions": list(given)})
    apply_bot.Trace(aid)("answers", f"You answered {len(given)} question(s); filling the form again",
                         answers=given)
    if body.save:  # remember them for future applications (Settings -> Apply profile)
        c = cfg()
        lines = list((c.get("applicant") or {}).get("answers") or [])
        have = {l.split("=", 1)[0].strip().lower() for l in lines if "=" in l}
        for q, v in given.items():
            key = re.sub(r"\s*\*\s*$", "", q).strip().lower()[:120]
            if key and key not in have and "\n" not in v and len(v) < 200:
                lines.append(f"{key} = {v}")
        put_settings({"applicant": {"answers": lines}})
    db.add_event(a["job_id"], "apply:answered", f"You answered {len(given)} question(s)")
    row = db.get_job(a["job_id"]) or {}
    return {"ok": True, "task_id": enqueue("apply", f"Apply (with your answers): {where(row)}", {"app_id": aid},
                                           ref=str(aid), urgent=True)}


@api.post("/apps/{aid}/retry")
def app_retry(aid: int, request: Request):
    a = _app(aid)
    if a["state"] in db.APP_ACTIVE and a["state"] not in ("review", "email_review"):
        raise HTTPException(400, f"It is still in progress ('{a['state']}')")
    if a["state"] == "submitted":
        raise HTTPException(400, "Already submitted")
    row = db.get_job(a["job_id"]) or {}
    db.approval_add("retry", "granted", ref=aid, via=via(request), info={"from_state": a["state"]})
    if a.get("method") == "email":
        db.app_update(aid, state="drafting", error=None)
        apply_bot.Trace(aid)("retry", "You asked for a new email draft")
        tid = enqueue("draft_email", f"Email draft (again): {where(row)}", {"app_id": aid}, ref=str(aid), urgent=True)
    else:
        db.app_update(aid, state="queued", error=None)
        apply_bot.Trace(aid)("retry", "You asked JobBot to try the form again")
        tid = enqueue("apply", f"Apply (retry): {where(row)}", {"app_id": aid}, ref=str(aid), urgent=True)
    return {"ok": True, "task_id": tid, "job": a["job_id"]}


@api.post("/apps/{aid}/cancel")
def app_cancel(aid: int, request: Request):
    a = _app(aid)
    if a["state"] == "submitted":
        raise HTTPException(400, "Already submitted")
    for t in db.tasks(ref=str(aid), states=db.TASK_OPEN):
        if t["kind"] in ("apply", "draft_email"):
            jq.cancel_task(t["id"], "You cancelled the application")
    for e in db.q("SELECT id FROM emails WHERE app_id=%s AND state IN ('draft','failed','approved')", (aid,)):
        db.email_update(e["id"], state="cancelled")
        for t in db.tasks(ref=str(e["id"]), kind="send_email", states=db.TASK_OPEN):
            jq.cancel_task(t["id"], "You cancelled the application")
    db.app_update(aid, state="cancelled", finished=db.now())
    db.approval_add("cancel", "granted", ref=aid, via=via(request), info={"from_state": a["state"]})
    apply_bot.Trace(aid)("cancelled", f"You cancelled this application ({via(request)})")
    db.add_event(a["job_id"], "apply:cancelled", "")
    return {"ok": True}


@api.get("/apps/{aid}/screenshot")
def app_shot(aid: int):
    a = _app(aid)
    if not a.get("screenshot") or not Path(a["screenshot"]).exists():
        raise HTTPException(404, "No screenshot")
    return FileResponse(a["screenshot"], media_type="image/jpeg")


def app_trace_doc(aid):
    """The full record of one application: every step, every permission, every email and task."""
    a = _app(aid)
    row = db.get_job(a["job_id"]) or {}
    emails = db.q("SELECT id, to_addr, subject, body, attachments, state, approval_id, approved_hash, "
                  "message_id, error, created, updated, sent_at FROM emails WHERE app_id=%s ORDER BY id", (aid,))
    perms = []
    if a.get("approval_id"):
        perms.append(db.approval_get(a["approval_id"]))
    perms += db.q("SELECT * FROM approvals WHERE ref=%s AND action IN ('submit','answers','retry','cancel') "
                  "ORDER BY id", (str(aid),))
    for e in emails:
        perms += db.q("SELECT * FROM approvals WHERE ref=%s AND action='send_email' ORDER BY id", (str(e["id"]),))
    tasks = db.tasks(ref=str(aid), limit=50) + [t for e in emails for t in db.tasks(ref=str(e["id"]), kind="send_email")]
    return {"application": {k: v for k, v in a.items() if k != "trace"},
            "job": {"id": row.get("id"), "title": row.get("title"), "company": row.get("company"),
                    "url": row.get("url"), "apply_method": row.get("apply_method"),
                    "apply_target": row.get("apply_target")},
            "trace": a.get("trace") or [], "permissions": [p for p in perms if p],
            "emails": emails, "tasks": sorted(tasks, key=lambda t: t["id"])}


@api.get("/apps/{aid}/trace")
def app_trace(aid: int):
    return app_trace_doc(aid)


@api.get("/apps/{aid}/trace.json")
def app_trace_file(aid: int):
    doc = app_trace_doc(aid)
    return Response(json.dumps(doc, indent=2, ensure_ascii=False, default=str), media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="application_{aid}_trace.json"'})


# ---------------- emails (drafted by the AI, sent only with your approval) ----------------
def _email(eid):
    e = db.email_get(eid)
    if not e:
        raise HTTPException(404, "Email not found")
    return e


@api.get("/emails")
def emails_list(state: str = ""):
    rows = db.emails(tuple(state.split(",")) if state else None)
    for r in rows:
        r["body"] = (r.get("body") or "")[:300]
    return rows


@api.get("/emails/{eid}")
def email_detail(eid: int):
    e = _email(eid)
    e["attachments"] = [{"i": i, "name": a["name"], "exists": Path(a["path"]).exists()}
                        for i, a in enumerate(e.get("attachments") or [])]
    e["mail"] = mailer.public()
    e["permissions"] = db.q("SELECT * FROM approvals WHERE ref=%s AND action='send_email' ORDER BY id", (str(eid),))
    return e


@api.get("/emails/{eid}/attachment/{i}")
def email_attachment(eid: int, i: int):
    e = _email(eid)
    att = (e.get("attachments") or [])
    if i >= len(att) or not Path(att[i]["path"]).exists():
        raise HTTPException(404, "Attachment not found")
    return FileResponse(att[i]["path"], filename=att[i]["name"])


def _value_error(fn, *a, **k):
    try:
        return fn(*a, **k)
    except ValueError as ex:
        raise HTTPException(400, str(ex))


@api.put("/emails/{eid}")
def email_edit(eid: int, body: EmailIn, request: Request):
    _email(eid)
    return _value_error(mailer.edit, eid, body.to, body.subject, body.body, via(request))


@api.post("/emails/{eid}/approve")
def email_approve(eid: int, request: Request):
    _email(eid)
    out = _value_error(mailer.approve, eid, via(request))
    return out | {"message": "Approved: the mail worker sends it now"}


@api.post("/emails/{eid}/cancel")
def email_cancel(eid: int, request: Request):
    _email(eid)
    return _value_error(mailer.cancel, eid, via(request))


# ---------------- one tap: email HR for all current matches ----------------
class BulkEmailIn(BaseModel):
    ids: list[str] = []
    consent: bool = False
    auto_send: bool = False
    cover_letter: bool = True
    ask_referral: bool = True
    include_guesses: bool = False


class ApproveAllIn(BaseModel):
    ids: list[int] = []


@api.get("/bulk-email/plan")
def bulk_email_plan(ids: str = "", include_guesses: bool = False):
    import bulkmail
    c = cfg()
    items = bulkmail.candidates(c, [i for i in ids.split(",") if i] or None, include_guesses)
    return {"items": items, "ready": sum(i["state"] == "ready" for i in items),
            "lookup": sum(i["state"] == "lookup" for i in items), "skip": sum(i["state"] == "skip" for i in items),
            "slots_left": bulkmail.slots_left(c), "max_per_day": int(c.get("apply", {}).get("max_per_day", 15)),
            "mail_configured": mailer.configured(), "max_batch": bulkmail.MAX_PER_BATCH}


@api.post("/bulk-email/start")
def bulk_email_start(body: BulkEmailIn, request: Request):
    import bulkmail
    if not body.consent:
        raise HTTPException(400, "Tick the permission box first.")
    out = _value_error(bulkmail.start, cfg(), body.ids or None, body.model_dump(), via(request))
    jq.emit("approval", f"You started a bulk email to HR: {out['message']}")
    return out


@api.post("/emails/approve-all")
def emails_approve_all(body: ApproveAllIn, request: Request):
    import bulkmail
    if not mailer.configured():
        raise HTTPException(400, "Set up your email account first.")
    out = bulkmail.approve_all(via(request), body.ids or None)
    out["message"] = (f"Approved {out['approved']} email(s): they are sent one by one, 20-45 s apart (see Live)"
                      + (f"; {len(out['errors'])} could not be approved" if out["errors"] else ""))
    return out


@api.get("/mail/settings")
def mail_settings():
    return mailer.public()


@api.put("/mail/settings")
def mail_settings_put(body: dict, request: Request):
    out = _value_error(mailer.save, body)
    db.approval_add("mail_settings", "granted", ref=out.get("address"), via=via(request),
                    info={"address": out.get("address"), "server": f"{out.get('smtp_host')}:{out.get('smtp_port')}",
                          "password_changed": bool(str(body.get("app_password") or "").strip())})
    return out


@api.post("/mail/test")
def mail_test(request: Request):
    try:
        return mailer.send_test(via(request))
    except ValueError as ex:
        raise HTTPException(400, str(ex))
    except Exception as ex:  # noqa: BLE001 - show the SMTP error in the app
        raise HTTPException(400, f"Sending failed: {type(ex).__name__}: {ex}")


# ---------------- job emails in your inbox (read-only) ----------------
@api.post("/mail/inbox/test")
def inbox_test():
    try:
        return mailbox.test()
    except ValueError as ex:
        raise HTTPException(400, str(ex))
    except Exception as ex:  # noqa: BLE001 - show the IMAP error in the app
        raise HTTPException(400, f"Inbox login failed: {type(ex).__name__}: {ex}")


@api.post("/mail/inbox/check")
def inbox_check(request: Request):
    if not mailer.configured():
        raise HTTPException(400, "Set up your email account first.")
    if not pipeline.perm(cfg(), "read_inbox", False):
        raise HTTPException(400, "Turn on 'Read job emails in my Gmail inbox' in Permissions first.")
    open_ = db.tasks(kind="inbox", states=db.TASK_OPEN, limit=1)
    if open_:
        return {"task_id": open_[0]["id"], "message": "Already checking your inbox"}
    save_state(last_inbox_check=now())
    return {"task_id": enqueue("inbox", "Read job emails in your inbox", {}, urgent=True),
            "message": "Checking your inbox (see Live)"}


@api.get("/mail/inbox")
def inbox_mails(kind: str = "", state: str = ""):
    rows = db.inbox_list(tuple(kind.split(",")) if kind else ("job_alert", "reply", "interview", "rejection",
                                                               "recruiter", "update"),
                         tuple(state.split(",")) if state else None, limit=200)
    return {"mails": rows, "enabled": pipeline.perm(cfg(), "read_inbox", False), "configured": mailer.configured(),
            "last_check": load_state().get("last_inbox_check"),
            "every_minutes": mailer.load().get("inbox_every_minutes")}


@api.get("/mail/inbox/{mid}")
def inbox_mail(mid: int):
    m = db.inbox_get(mid)
    if not m:
        raise HTTPException(404, "Email not found")
    m["drafts"] = db.q("SELECT id, state, subject FROM emails WHERE inbox_id=%s ORDER BY id DESC", (mid,))
    return m


@api.post("/mail/inbox/{mid}/done")
def inbox_done(mid: int):
    db.x("UPDATE inbox_mails SET state='done' WHERE id=%s", (mid,))
    return {"ok": True}


@api.post("/mail/inbox/{mid}/reply")
def inbox_reply(mid: int, request: Request):
    m = db.inbox_get(mid)
    if not m:
        raise HTTPException(404, "Email not found")
    if db.blocked_address(m["from_addr"]):
        raise HTTPException(400, "This address asked not to be emailed.")
    db.approval_add("draft_reply", "granted", ref=mid, via=via(request), info={"to": m["from_addr"]})
    return {"task_id": enqueue("draft_outreach", f"Reply draft: {m['from_addr'][:50]}", {"kind": "reply",
                                                                                        "inbox_id": mid},
                               ref=f"in{mid}", urgent=True),
            "message": "The AI is writing a reply: it appears in Waiting for you"}


# ---------------- email the company's HR directly, referrals ----------------
class EmailHrIn(BaseModel):
    to: str
    consent: bool = False
    contact_id: Optional[int] = None


class ReferralIn(BaseModel):
    name: str = ""
    email: str = ""
    linkedin: str = ""
    role: str = ""
    relation: str = ""
    consent: bool = False


class ContactIn(BaseModel):
    status: Optional[str] = None
    note: Optional[str] = None
    email: Optional[str] = None
    name: Optional[str] = None


@api.get("/jobs/{jid}/contacts")
def job_contacts(jid: str):
    row = find_row(jid)
    best = {"high": 0, "medium": 1, "low": 2, "guess": 3}    # addresses found on the site above guesses
    hr = sorted(db.contacts("hr", jid), key=lambda c: (best.get(c.get("confidence"), 9), c["id"]))
    c = cfg()
    try:
        resume = utils.load_resume(str(resume_path()))
        prof = apply_bot.applicant(c, resume)
    except Exception:  # noqa: BLE001
        resume, prof = "", {}
    return {"hr": hr, "referrals": db.contacts("referral", jid),
            "people_links": outreach.people_links(row),
            "notes": outreach.quick_notes(row, prof, c.get("profile", {}).get("years_experience") or "", resume),
            "searching": bool(db.tasks(ref=jid, kind="find_contacts", states=db.TASK_OPEN, limit=1)),
            "mail_configured": mailer.configured()}


@api.post("/jobs/{jid}/contacts/find")
def job_contacts_find(jid: str):
    row = find_row(jid)
    return {"task_id": enqueue("find_contacts", f"Find HR email: {where(row)}", {"job_id": jid}, ref=jid,
                               urgent=True), "message": "Looking for HR email addresses (see Live)"}


@api.post("/jobs/{jid}/email-hr")
def job_email_hr(jid: str, body: EmailHrIn, request: Request):
    """Apply by emailing an address you picked: the AI drafts the email, you approve it before it is sent."""
    if not body.consent:
        raise HTTPException(400, "Tick the permission box to let JobBot draft this email.")
    to = body.to.strip().lower()
    if not apply_bot.EMAIL_RE.fullmatch(to):
        raise HTTPException(400, "That is not a valid email address")
    if db.blocked_address(to):
        raise HTTPException(400, f"{to} asked not to be emailed.")
    if not mailer.configured():
        raise HTTPException(400, "Set up your email account first (More -> Email account).")
    row = find_row(jid)
    a = db.app_for_job(jid)
    if a and a["state"] in db.APP_ACTIVE + ("needs_you",):
        raise HTTPException(400, "An application for this job is already open: finish or cancel it first.")
    c = db.contact_get(body.contact_id) if body.contact_id else None
    src = (c or {}).get("source") or "typed by you"
    app_id = db.app_create(jid, "review", "email")
    pid = db.approval_add("apply", "granted", ref=jid, via=via(request),
                          info={"app_id": app_id, "title": row["title"], "company": row["company"], "method": "email",
                                "target": to, "address_source": src, "mode": "review"})
    db.app_update(app_id, approval_id=pid)
    if c:
        db.contact_update(c["id"], status="drafted")
    apply_bot.Trace(app_id)("approved", f"You chose to email {to} ({src}) from {via(request)}. Permission #{pid}. "
                                        "You approve the email before it is sent.", target=to)
    db.add_event(jid, "apply:approved", f"You chose to email HR at {to}")
    tid = enqueue("draft_email", f"Email draft to HR: {where(row)}", {"app_id": app_id, "to": to},
                  ref=str(app_id), urgent=True)
    return {"app_id": app_id, "task_id": tid, "message": "The AI is writing the email: approve it in Waiting for you"}


@api.post("/jobs/{jid}/referral")
def job_referral(jid: str, body: ReferralIn, request: Request):
    if not body.consent:
        raise HTTPException(400, "Tick the permission box to let JobBot draft this request.")
    link = security.safe_url(body.linkedin)
    if body.linkedin.strip() and not link:
        raise HTTPException(400, "The LinkedIn link must start with https://")
    if not body.name.strip() and link:
        body.name = outreach.name_from_linkedin(link)
    if not (body.name.strip() or body.email.strip()):
        raise HTTPException(400, "Give at least the person's name, email or LinkedIn profile link.")
    em = body.email.strip().lower()
    if em and not apply_bot.EMAIL_RE.fullmatch(em):
        raise HTTPException(400, "That is not a valid email address")
    if em and db.blocked_address(em):
        raise HTTPException(400, f"{em} asked not to be emailed.")
    row = find_row(jid)
    cid = db.contact_add(kind="referral", job_id=jid, company=row["company"], name=body.name.strip()[:200],
                         email=em or None, linkedin=link[:500] or None, role=body.role.strip()[:200],
                         relation=body.relation.strip()[:200], source="added by you", status="new")
    db.approval_add("referral", "granted", ref=cid, via=via(request),
                    info={"job": jid, "person": body.name, "email": em, "company": row["company"]})
    tid = enqueue("draft_outreach", f"Referral request draft: {body.name or em} @ {row['company'][:30]}",
                  {"kind": "referral", "contact_id": cid}, ref=f"c{cid}", urgent=True)
    return {"contact_id": cid, "task_id": tid,
            "message": "The AI is writing the request: see Referrals (nothing is sent until you approve)"}


@api.get("/referrals")
def referrals_list():
    rows = db.contacts("referral")
    for r in rows:
        r["email_state"] = (db.q1("SELECT state FROM emails WHERE id=%s", (r["email_id"],)) or {}).get("state") \
            if r.get("email_id") else None
    return rows


@api.put("/contacts/{cid}")
def contact_put(cid: int, body: ContactIn):
    c = db.contact_get(cid)
    if not c:
        raise HTTPException(404, "Contact not found")
    f = {k: v for k, v in body.model_dump().items() if v is not None}
    if "status" in f and f["status"] not in ("new", "drafted", "sent", "replied", "referred", "no_reply",
                                             "declined", "stopped"):
        raise HTTPException(400, "Unknown status")
    if f.get("email"):
        f["email"] = f["email"].strip().lower()
        if not apply_bot.EMAIL_RE.fullmatch(f["email"]):
            raise HTTPException(400, "That is not a valid email address")
    db.contact_update(cid, **f)
    if c.get("job_id") and f.get("status"):
        db.add_event(c["job_id"], f"referral:{f['status']}", c.get("name") or c.get("email") or "")
    return db.contact_get(cid)


@api.post("/contacts/{cid}/draft")
def contact_redraft(cid: int, request: Request):
    c = db.contact_get(cid)
    if not c or c["kind"] != "referral":
        raise HTTPException(404, "Referral contact not found")
    db.approval_add("referral", "granted", ref=cid, via=via(request), info={"again": True})
    return {"task_id": enqueue("draft_outreach", f"Referral request draft (again): {c.get('name') or c.get('email')}",
                               {"kind": "referral", "contact_id": cid}, ref=f"c{cid}", urgent=True),
            "message": "Writing a new draft (see Live)"}


@api.post("/contacts/{cid}/block")
def contact_block(cid: int, request: Request):
    c = db.contact_get(cid)
    if not c:
        raise HTTPException(404, "Contact not found")
    db.contact_update(cid, do_not_contact=1, status="stopped")
    for e in db.q("SELECT id FROM emails WHERE to_addr=%s AND state IN ('draft','failed','approved')",
                  ((c.get("email") or "").lower(),)):
        db.email_update(e["id"], state="cancelled", error="Address blocked (do not contact)")
    db.approval_add("block_contact", "granted", ref=cid, via=via(request), info={"email": c.get("email")})
    return {"ok": True}


# ---------------- your permissions ----------------
PERMS = {
    "auto_search": ("Search job sites automatically",
                    "Every few hours (Settings: schedule) JobBot reads the public job listings. It only reads.",
                    "permissions", True),
    "auto_analyze": ("Let the AI analyse new jobs a search finds",
                     "Runs on this laptop with Ollama. Nothing leaves the laptop.", "permissions", True),
    "auto_tailor": ("Tailor your resume + cover letter for the best matches",
                    "Writes files on this laptop for the top matches of each search. You can edit them.",
                    "permissions", True),
    "ai_answers": ("Let the AI answer open questions on application forms",
                   "Only from your resume. In 'check first' mode you see every answer before anything is "
                   "submitted.", "apply", True),
    "read_inbox": ("Read job emails in my Gmail inbox",
                   "Read-only, every hour (Email account). Adds jobs from LinkedIn / Naukri alerts, spots "
                   "replies, interviews and rejections. Mail that isn't about jobs is skipped.", "permissions", False),
    "auto_followup": ("Draft a follow-up when an application email gets no reply",
                      "Only a draft, once per application, after the days set in Email account. You approve "
                      "it before it is sent.", "permissions", True),
    "auto_apply": ("Prepare applications for my best matches automatically",
                   "After each search JobBot fills the forms and writes the emails for your best new matches "
                   "(Settings: minimum score, how many per search) and finds HR emails for LinkedIn / Naukri "
                   "jobs. You tap Submit / Approve in To-do: nothing is sent before that.", "permissions", False),
    "auto_submit": ("…and submit those forms without asking me",
                    "Only forms where every question was answered from your profile, with no CAPTCHA, within "
                    "your daily limit. Emails always wait for your approval.", "permissions", False),
}
ALWAYS_ASK = [
    "Applying to a job: you pick the jobs and tick the permission box. In 'check first' mode you also "
    "approve each filled form before it is submitted.",
    "Sending an email: you approve the exact email (recipient, subject, text and attachments). Any change "
    "afterwards needs a new approval.",
    "Adding search keywords the AI suggests.",
    "Changing these switches (every change is recorded below, with the device it came from).",
]
NEVER = ["Logging in to job sites (LinkedIn, Naukri, Workday…)", "Solving CAPTCHAs",
         "Inventing experience, skills or answers",
         "Emailing anyone you haven't approved (HR addresses found on the company website are shown "
         "with where they came from; you pick one and approve the email)",
         "Emailing an address that asked not to be emailed",
         "Scraping LinkedIn profiles or sending LinkedIn messages (it gives you the note to paste)",
         "Sending your data anywhere except the job site or address you approved (the AI runs locally)"]


@api.get("/permissions")
def permissions_get():
    c = cfg()
    return {"switches": [{"key": k, "title": t, "detail": d,
                          "on": bool((c.get(sec) or {}).get(k, dflt))} for k, (t, d, sec, dflt) in PERMS.items()],
            "always_ask": ALWAYS_ASK, "never": NEVER,
            "max_per_day": c.get("apply", {}).get("max_per_day", 15),
            "log": db.approvals(150) if db.configured() else []}


@api.put("/permissions")
def permissions_put(body: dict, request: Request):
    c = cfg()
    for k, v in body.items():
        if k not in PERMS:
            continue
        sec, on = PERMS[k][2], bool(v)
        if bool((c.get(sec) or {}).get(k, PERMS[k][3])) == on:
            continue
        write_settings(sec, {k: on})
        db.approval_add("permission", "granted" if on else "revoked", ref=k, via=via(request),
                        info={"switch": PERMS[k][0]})
        jq.emit("approval", f"You turned {'on' if on else 'off'}: {PERMS[k][0]}")
    return permissions_get()


def inbox_items():
    """Everything waiting for you."""
    items = []
    apps = db.apps(("review", "needs_you", "email_review", "failed"), limit=100)
    latest = {}
    ids = [a["id"] for a in apps if a.get("method") == "email"]
    if ids:
        for e in db.q(f"SELECT id, app_id, to_addr, subject, state, LEFT(body, 700) AS preview FROM emails "
                      f"WHERE app_id IN ({', '.join(['%s'] * len(ids))}) ORDER BY id", ids):
            latest[e["app_id"]] = e                   # the newest email of each application wins
    for a in apps:
        e = latest.get(a["id"])
        kind = {"review": "submit", "needs_you": "answers", "email_review": "email", "failed": "failed"}[a["state"]]
        items.append({"type": kind, "app_id": a["id"], "job_id": a["job_id"], "title": a["title"],
                      "company": a["company"], "method": a.get("method"), "error": a.get("error"),
                      "missing": a.get("missing") or [], "email": e, "has_shot": bool(a.get("screenshot")),
                      "score": a.get("score"), "ts": a.get("finished") or a.get("approved_at")})
    for e in db.q("SELECT e.id, e.kind, e.to_addr, e.subject, e.state, e.error, e.job_id, e.updated, j.title, "
                  "LEFT(e.body, 700) AS preview, "
                  "j.company FROM emails e LEFT JOIN jobs j ON j.id=e.job_id WHERE e.app_id IS NULL AND "
                  "e.state IN ('draft','failed') ORDER BY e.id DESC LIMIT 50"):
        items.append({"type": "email", "kind": e["kind"], "job_id": e["job_id"], "title": e["title"] or "",
                      "company": e["company"] or e["to_addr"], "error": e["error"], "ts": e["updated"],
                      "email": {k: e[k] for k in ("id", "to_addr", "subject", "state", "preview")}})
    for mm in db.inbox_list(("interview", "reply", "recruiter", "rejection"), ("new",), limit=30):
        items.append({"type": "mail", "mail": mm, "job_id": mm["job_id"], "title": mm["subject"],
                      "company": mm["from_name"] or mm["from_addr"], "ts": mm["ts"]})
    s = db.q1("SELECT id, result, finished FROM tasks WHERE kind='suggest' AND state='done' ORDER BY id DESC LIMIT 1")
    if s and (s.get("result") or {}).get("keywords") and not db.q1(
            "SELECT id FROM approvals WHERE action='keywords' AND ref=%s", (str(s["id"]),)):
        items.append({"type": "keywords", "task_id": s["id"], "keywords": s["result"]["keywords"],
                      "why": s["result"].get("why", ""), "ts": s["finished"]})
    return items


@api.get("/inbox")
def inbox():
    items = inbox_items()
    lsum = learning.summary()
    return {"items": items, "lessons_pending": lsum["pending"]}


@api.get("/approvals")
def approvals_list(limit: int = 150, action: str = ""):
    return db.approvals(min(limit, 1000), action or None)


# ---------------- AI keyword suggestions (only used after you approve them) ----------------
@api.post("/queries/suggest")
def queries_suggest():
    return {"task_id": enqueue("suggest", "Suggest search keywords", {}, urgent=True)}


@api.post("/queries/approve")
def queries_approve(body: KeywordsIn, request: Request):
    t = db.task_get(body.task_id)
    if not t or t["kind"] != "suggest":
        raise HTTPException(404, "Suggestion not found")
    add = [k.strip().lower() for k in body.keywords if 2 < len(k.strip()) < 50]
    c = cfg()
    current = list(c["search"].get("keywords") or [])
    new = [k for k in dict.fromkeys(add) if k not in {x.lower() for x in current}]
    if new:
        put_settings({"search": {"keywords": current + new}})
    db.approval_add("keywords", "granted" if new else "denied", ref=body.task_id, via=via(request),
                    info={"added": new, "suggested": (t.get("result") or {}).get("keywords")})
    return {"ok": True, "added": new, "keywords": current + new}


@api.post("/queries/dismiss")
def queries_dismiss(body: KeywordsIn, request: Request):
    db.approval_add("keywords", "denied", ref=body.task_id, via=via(request))
    return {"ok": True}


# ---------------- skills, history ----------------
@api.get("/skills")
def skills_get(days: int = 7):
    import skills
    rep = db.skill_report_latest()
    try:
        live_, n = skills.gap_stats(utils.load_resume(cfg()["profile"]["resume_file"]), days)
    except FileNotFoundError:
        live_, n = [], 0
    return {"report": rep, "live": live_[:15], "jobs": n, "days": days}


@api.post("/skills/refresh")
def skills_refresh(days: int = 7):
    return {"ok": True, "task_id": enqueue("skills", "Skills study plan", {"days": days}, urgent=True)}


@api.get("/runs")
def runs_list():
    return db.runs(40)


@api.get("/runs/{rid}")
def run_detail(rid: int):
    r = db.q1("SELECT * FROM runs WHERE id=%s", (rid,))
    if not r:
        raise HTTPException(404, "Run not found")
    r["counters"] = jq.run_get(rid) if jq.ok() else {}
    r["task_counts"] = db.task_counts(rid)
    r["tasks"] = db.tasks(run_id=rid, limit=300)
    return r


@api.get("/runs/{rid}/logs")
def run_logs(rid: int):
    return db.logs(rid, 3000)


# ---------------- database setup (from the app, no terminal needed) ----------------
@api.get("/db")
def db_status():
    return db.status()


@api.post("/db/setup")
def db_setup(body: DbSetupIn, request: Request):
    """First setup, or moving everything to another MySQL (it copies the current database first)."""
    try:
        imported = db.setup(body.user, body.password, body.host, body.port)
    except pymysql.err.OperationalError as e:
        raise HTTPException(400, f"MySQL login failed: {e.args[-1] if e.args else e}")
    st = db.status()
    db.approval_add("database", "granted", ref=f"{st.get('host')}/{st.get('database')}", via=via(request),
                    info={"moved_from": imported.get("moved_from"), "carried_over": imported.get("carried_over")})
    # the workers (own process) and the queue start again on the new database
    threading.Thread(target=boot, daemon=True).start()
    return {"ok": True, "imported": imported, "status": st}


# ---------------- resume & settings ----------------
@api.get("/resume")
def get_resume():
    p = resume_path()
    editable = p.suffix.lower() in (".md", ".txt")
    try:
        text = utils.load_resume(str(p))
    except Exception as e:  # noqa: BLE001
        text = f"(cannot read resume: {e})"
    return {"path": p.name, "editable": editable, "text": text}


@api.put("/resume")
def put_resume(body: TextIn):
    p = resume_path()
    if p.suffix.lower() not in (".md", ".txt"):
        raise HTTPException(400, "Your resume is a PDF/DOCX. Switch to my_resume.md to edit it here.")
    backups = DATA / "resume_backups"
    backups.mkdir(exist_ok=True)
    if p.exists():
        shutil.copy2(p, backups / f"{p.stem}_{datetime.now():%Y%m%d_%H%M%S}{p.suffix}")
    p.write_text(body.text, encoding="utf-8")
    return {"ok": True}


APPLICANT = ["first_name", "last_name", "email", "phone", "location", "linkedin", "github",
             "portfolio", "current_company", "current_title", "notice_period", "current_ctc",
             "expected_ctc", "how_heard", "answers"]
EDITABLE = {
    "search": ["keywords", "locations", "exclude_title_words", "sources", "max_jobs_per_source",
               "search_location"],
    "matching": ["min_score", "max_jobs_to_score", "max_jobs_to_tailor", "max_years_gap",
                 "verify_no_fabrication", "prescreen_model"],
    "ollama": ["model", "num_ctx"],
    "schedule": ["auto_run_every_hours", "auto_run_at", "ai_hours"],
    "jobspy": ["enabled"],
    "profile": ["years_experience"],
    "applicant": APPLICANT,
    "apply": ["max_per_day", "headless", "auto_min_score", "auto_max_per_run"],
}


def _num(lo, hi, kind=int, none_ok=False):
    def f(v):
        if v in (None, "") and none_ok:
            return None
        n = kind(float(v))
        if not lo <= n <= hi:
            raise ValueError(f"must be between {lo} and {hi}")
        return n
    return f


def _text(n=300):
    return lambda v: re.sub(r"\s+", " ", str(v or "")).strip()[:n]


def _words(n_items=50, n=100):
    def f(v):
        items = v if isinstance(v, list) else str(v or "").split(",")
        return [w for w in dict.fromkeys(_text(n)(x) for x in items) if w][:n_items]
    return f


def _sources(v):
    bad = [s for s in (v or []) if s not in SOURCES]
    if bad:
        raise ValueError(f"unknown source(s): {', '.join(map(str, bad))}")
    return list(dict.fromkeys(v or []))


VALIDATE = {
    ("search", "keywords"): _words(40, 80), ("search", "locations"): _words(60, 60),
    ("search", "exclude_title_words"): _words(60, 40), ("search", "sources"): _sources,
    ("search", "max_jobs_per_source"): _num(1, 100), ("search", "search_location"): _text(80),
    ("matching", "min_score"): _num(0, 100), ("matching", "max_jobs_to_score"): _num(1, 200),
    ("matching", "max_jobs_to_tailor"): _num(0, 50), ("matching", "max_years_gap"): _num(0, 30, float),
    ("matching", "verify_no_fabrication"): bool, ("matching", "prescreen_model"): _text(60),
    ("ollama", "model"): _text(100), ("ollama", "num_ctx"): _num(2048, 32768),
    ("schedule", "auto_run_every_hours"): _num(0, 168, float), ("jobspy", "enabled"): bool,
    ("schedule", "auto_run_at"): lambda v: _clock(v, empty_ok=True),
    ("schedule", "ai_hours"): lambda v: _window(v),
    ("profile", "years_experience"): _num(0, 60, float, none_ok=True),
    ("apply", "max_per_day"): _num(1, 100), ("apply", "headless"): bool,
    ("apply", "auto_min_score"): _num(40, 100), ("apply", "auto_max_per_run"): _num(1, 30),
    ("applicant", "answers"): _words(150, 300),
}


def clean_setting(sec, k, v):
    fn = VALIDATE.get((sec, k)) or (_text(300) if sec == "applicant" else None)
    if not fn:
        return v
    try:
        return fn(v)
    except (TypeError, ValueError) as e:
        raise HTTPException(400, f"Settings: {sec} → {k}: {e}") from None


@api.get("/settings")
def get_settings():
    c = cfg()
    out = {sec: {k: c.get(sec, {}).get(k) for k in keys} for sec, keys in EDITABLE.items()}
    out["schedule"]["auto_run_every_hours"] = out["schedule"]["auto_run_every_hours"] or 0
    try:
        models = client(c).list_models()
    except Exception:  # noqa: BLE001
        models = []
    try:
        from_resume = apply_bot.contact_from_resume(utils.load_resume(str(resume_path())))
    except Exception:  # noqa: BLE001
        from_resume = {}
    return {"settings": out, "available_sources": list(SOURCES), "models": models,
            "applicant_from_resume": from_resume}


@api.put("/settings")
def put_settings(body: dict):
    current = json.loads(bot.SETTINGS.read_text(encoding="utf-8")) if bot.SETTINGS.exists() else {}
    for sec, values in body.items():
        if sec not in EDITABLE or not isinstance(values, dict):
            continue
        for k, v in values.items():
            if k in EDITABLE[sec]:
                current.setdefault(sec, {})[k] = clean_setting(sec, k, v)
    security.write_atomic(bot.SETTINGS, json.dumps(current, indent=2, ensure_ascii=False))
    return get_settings()


@api.post("/chat")
def chat(body: ChatIn):
    if trainer.TRAINING["on"]:
        raise HTTPException(409, "The GPU is busy training jobbot-mini. Chat again when it finishes.")
    c = cfg()
    llm = client(c)
    model = body.model or c["ollama"]["model"]
    messages = [m for m in body.messages if m.get("role") in ("user", "assistant", "system")][-20:]
    if not any(m["role"] == "system" for m in messages):
        system = learning.PERSONA + learning.addendum("chat")
        if body.use_resume:
            try:
                system += "\n\nTHE CANDIDATE'S RESUME:\n" + utils.load_resume(str(resume_path()))
            except Exception:  # noqa: BLE001
                pass
        messages.insert(0, {"role": "system", "content": system})

    def gen():
        try:
            for chunk in llm.stream_chat(messages, model):
                yield chunk
        except (OllamaError, Exception) as e:  # noqa: BLE001
            yield f"\n[error] {e}"

    return StreamingResponse(gen(), media_type="text/plain; charset=utf-8",
                             headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"})


# ---------------- learning ----------------
@api.get("/learning")
def get_learning():
    return learning.summary()


@api.post("/learning/analyze")
def learning_analyze():
    return runner.start("learn", "Learn from your feedback",
                        lambda log, stop, rid: len(learning.propose_lessons(client(), log)))


@api.put("/learning/lessons/{lid}")
def learning_lesson(lid: str, body: LessonIn):
    item = learning.set_lesson(lid, body.status, body.text, body.kind)
    if not item:
        raise HTTPException(404, "Lesson not found")
    return item


@api.post("/learning/lessons")
def learning_add(body: NewLessonIn):
    if len(body.text.strip()) < 5:
        raise HTTPException(400, "Lesson is too short")
    return learning.add_lesson(body.text, body.kind if body.kind in learning.KINDS else "all")


@api.post("/learning/build-model")
def learning_build(body: BuildIn):
    c = cfg()
    base = body.base or c["ollama"]["model"]
    if base == body.name:  # rebuilding: start from the original base model
        base = load_state().get("custom_model_base", "qwen3:4b-instruct")
    name = utils.slug(body.name.lower(), 30).replace("_", "-") or "jobbot"

    def fn(log, stop, rid):
        learning.build_model(c["ollama"]["host"], base, name, log)
        save_state(custom_model_base=base, custom_model=name)
        return name

    return runner.start("build", f"Build custom model '{name}'", fn)


@api.post("/learning/export")
def learning_export():
    return {"rows": learning.export_dataset()}


@api.get("/learning/dataset")
def learning_dataset():
    if not learning.DATASET.exists():
        learning.export_dataset()
    return FileResponse(learning.DATASET, filename="jobbot_training_dataset.jsonl")


# ---------------- jobbot-mini (small model trained on this laptop) ----------------
@api.get("/mini")
def mini_status():
    c = cfg()
    return trainer.status(c["ollama"]["host"]) | {"prescreen": c["matching"].get("prescreen_model") or ""}


GPU_POOLS = ("ai", "browser")      # workers that use the AI on the GPU (forms: AI answers)


@api.post("/mini/train")
def mini_train(body: TrainIn):
    host = cfg()["ollama"]["host"]
    epochs = max(1, min(body.epochs, 6))

    def fn(log, stop, rid):
        """Training runs in its own process: PyTorch (~1 GB of RAM) is freed when it ends."""
        held, code = False, None
        try:
            if jq.ok():                   # the GPU can't train and run the AI at once (forms ask the AI too)
                for pool in GPU_POOLS:
                    jq.hold(pool, True, "Paused: the GPU is training jobbot-mini")
                held = True
                log("Pausing the AI and form workers while training (their current task finishes first)…")
                for _ in range(900):
                    if not any(w.get("pool") in GPU_POOLS and w.get("state") == "busy" for w in jq.workers()):
                        break
                    if stop.is_set():
                        raise bot.Stopped()
                    time.sleep(1)
            trainer.TRAINING["on"] = True
            trainer.STOP_FILE.unlink(missing_ok=True)
            p = subprocess.Popen([services.python_exe(), str(ROOT / "trainer.py"), "train", host, str(epochs)],
                                 cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                 encoding="utf-8", errors="replace", creationflags=services.NO_WINDOW)

            def watch_stop():
                while p.poll() is None:
                    if stop.is_set():     # ask it to stop after the current step, then insist
                        trainer.STOP_FILE.parent.mkdir(parents=True, exist_ok=True)
                        trainer.STOP_FILE.touch()
                        for _ in range(120):
                            if p.poll() is not None:
                                return
                            time.sleep(1)
                        services.kill_tree(p.pid)
                        return
                    time.sleep(1)

            threading.Thread(target=watch_stop, daemon=True).start()
            for line in p.stdout:
                log(line.rstrip())
            code = p.wait()
        finally:
            trainer.TRAINING["on"] = False
            trainer.STOP_FILE.unlink(missing_ok=True)
            if held:
                for pool in GPU_POOLS:
                    jq.hold(pool, False)
                log("AI and form workers resumed")
            if code not in (None, 0):     # a hard stop can leave the run marked as running
                db.x("UPDATE train_runs SET state='stopped', finished=%s WHERE state='running'", (db.now(),))
        if code == 2 or stop.is_set():
            raise bot.Stopped()
        if code != 0:
            raise RuntimeError("Training failed: see the lines above")
        return {"ok": True}

    return runner.start("train", f"Train {trainer.NAME}", fn)


@api.post("/mini/use")
def mini_use(body: UseIn):
    put_settings({"matching": {"prescreen_model": trainer.NAME if body.on else ""}})
    return mini_status()


# ---------------- security & privacy ----------------
_git_cache = {"t": 0.0, "files": []}


def personal_files_in_git():
    """Personal files git still tracks (they would be pushed to GitHub with the next push)."""
    if time.time() - _git_cache["t"] < 600:
        return _git_cache["files"]
    try:
        out = subprocess.run(["git", "ls-files", "--", "my_resume.*", "data", "output", "applications.csv"],
                             cwd=ROOT, capture_output=True, text=True, timeout=10).stdout.split()
    except Exception:  # noqa: BLE001
        out = []
    _git_cache.update(t=time.time(), files=out)
    return out


class SecurityIn(BaseModel):
    allow_wifi: Optional[bool] = None
    ide: Optional[bool] = None


@api.get("/security")
def security_status(request: Request):
    c = cfg()
    info = requester(request)
    m = mailer.load()
    raw_mail = json.loads(mailer.SETTINGS.read_text(encoding="utf-8")) if mailer.SETTINGS.exists() else {}
    raw_db = json.loads(db.DB_FILE.read_text(encoding="utf-8")) if db.DB_FILE.exists() else {}
    state = lambda v: "none" if not v else "encrypted" if security.is_protected(v) else "plain"  # noqa: E731
    return {
        "you": {"net": info["net"], "label": security.NET_LABEL.get(info["net"], info["net"]),
                "via": via(request), "proxied": info["proxied"]},
        "allow_wifi": bool((c.get("server") or {}).get("allow_wifi")),
        "allow_internet": bool((c.get("server") or {}).get("allow_internet")),
        "ide": bool((c.get("ide") or {}).get("enabled")),
        "secrets": {"access_key": state(TOKEN_FILE.read_text(encoding="utf-8").strip() if TOKEN_FILE.exists() else ""),
                    "gmail_password": state(raw_mail.get("app_password")),
                    "hunter_key": state(raw_mail.get("hunter_api_key")),
                    "mysql_password": state(raw_db.get("password"))},
        "mail_problem": mailer._problem["text"] if m else "",
        "onedrive": "onedrive" in str(ROOT).lower(),
        "in_git": personal_files_in_git(),
        "devices": DEVICES.list(), "logins": LOCKOUT.status(),
    }


@api.put("/security")
def security_put(body: SecurityIn, request: Request):
    if body.allow_wifi is not None:
        write_settings("server", {"allow_wifi": bool(body.allow_wifi)})
        db.approval_add("security", "granted" if body.allow_wifi else "revoked", ref="allow_wifi", via=via(request),
                        info={"switch": "Allow plain Wi-Fi connections (not encrypted)"})
    if body.ide is not None:
        write_settings("ide", {"enabled": bool(body.ide)})
        db.approval_add("security", "granted" if body.ide else "revoked", ref="ide", via=via(request),
                        info={"switch": "Code tab (edit files and run commands on the laptop)"})
    return security_status(request)


@api.post("/security/new-key")
def security_new_key(request: Request):
    """A new access key: every other device is logged out (scan the new QR code / login link there)."""
    global TOKEN
    new = secrets.token_urlsafe(24)
    save_token(new)
    TOKEN = new
    db.approval_add("security", "granted", ref="new_key", via=via(request),
                    info={"switch": "New access key: all other devices logged out"})
    jq.emit("control", "A new access key was made: other devices must log in again")
    return {"token": new, "message": "New key saved. Other devices must log in again (show_login.bat)."}


@api.post("/auto-apply/run")
def auto_apply_now(request: Request):
    c = cfg()
    if not pipeline.perm(c, "auto_apply", False):
        raise HTTPException(400, "Turn on 'Prepare applications for my best matches automatically' in Permissions first.")
    if not jq.ok():
        raise HTTPException(503, "Redis is not running: see Live.")
    db.approval_add("auto_apply", "granted", ref="now", via=via(request))
    out = pipeline.auto_prepare(c, log=lambda m: None)
    n = out["forms"] + out["emails"]
    msg = (f"Preparing {out['forms']} form(s) and {out['emails']} email(s)" if n else
           "Your applications waiting in To-do are enough for now: approve or dismiss them first"
           if out["skipped_full"] else "No new matches above your minimum score to prepare")
    if out["find_hr"]:
        msg += f"; looking for HR emails for {out['find_hr']} LinkedIn/Naukri job(s)"
    return out | {"message": msg}


@api.get("/connect")
def connect_info():
    return {"urls": connect_urls()}


app.include_router(api)
app.include_router(ide.router, dependencies=[Depends(auth)])


@app.get("/api/ping")
def ping():
    return {"ok": True, "app": "jobbot"}


app.mount("/", StaticFiles(directory=WEB, html=True), name="web")


# ---------------- startup: Redis, workers, then the schedule ----------------
def boot():
    """Start Redis, retire workers of the previous server, re-queue unfinished work, start workers."""
    c = cfg()
    BOOT["state"] = "starting"
    try:
        if not services.ensure_redis(c, boot_log):
            BOOT["state"] = "error"
            return
        jq.server_beat()
        gen = jq.new_generation()
        services.wait_old_workers(gen, boot_log)
        for pool in jq.POOLS:                 # a hold from a server that stopped mid-training is stale
            if jq.held(pool):
                jq.hold(pool, False)
                boot_log(f"Released a stale pause of the {pool} workers")
        if db.configured():
            jq.rebuild_queues(boot_log)
            pipeline.active_run()             # closes runs a crash left "running" with nothing to do
        services.start_workers(c, gen, boot_log)
        BOOT["state"] = "ready"
        jq.emit("control", "JobBot server started")
    except Exception as e:  # noqa: BLE001
        BOOT["state"] = "error"
        boot_log(f"Startup problem: {type(e).__name__}: {e}")
        traceback.print_exc()


def _minutes_since(key):
    last = load_state().get(key)
    if not last:
        return 1e9
    return (datetime.now() - datetime.strptime(last, "%Y-%m-%d %H:%M:%S")).total_seconds() / 60


def outreach_tick(c):
    """Inbox reading and follow-up drafts on their own timers (only with your permissions)."""
    try:
        m = mailer.load()
        every = int(m.get("inbox_every_minutes") or 0)
        if every > 0 and pipeline.perm(c, "read_inbox", False) and mailer.configured(m) and \
                _minutes_since("last_inbox_check") >= every and not db.tasks(kind="inbox", states=db.TASK_OPEN, limit=1):
            save_state(last_inbox_check=now())
            jq.enqueue("inbox", "Read job emails in your inbox", {})
        if pipeline.perm(c, "auto_followup") and _minutes_since("last_followup_check") >= 60:
            save_state(last_followup_check=now())
            outreach.queue_followups(c, jq.enqueue)
    except Exception:  # noqa: BLE001
        traceback.print_exc()


# ---------------- sharing the laptop's AI with StockBot ----------------
SCHED_POOLS = ("ai", "browser", "net")       # everything but sending emails you already approved
SCHED_NOTE = "Paused: StockBot's hours. JobBot works {win}"


def _clock(v, empty_ok=False):
    v = str(v or "").strip()
    if not v and empty_ok:
        return ""
    m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", v)
    if not m:
        raise ValueError("use HH:MM, e.g. 00:00")
    return f"{int(m[1]):02d}:{m[2]}"


def _window(v):
    v = str(v or "").strip()
    if not v:
        return ""
    a, _, b = v.partition("-")
    return f"{_clock(a)}-{_clock(b)}"


def in_window(win, t=None):
    """Is clock time t (default now) inside 'HH:MM-HH:MM'? Windows may cross midnight (15:00-07:00)."""
    if not win:
        return True
    a, b = win.split("-")
    t = (t or datetime.now()).strftime("%H:%M")
    return a <= t < b if a <= b else (t >= a or t < b)


def ai_allowed(c):
    """JobBot may use the AI now: inside schedule.ai_hours, or all day on Sat/Sun (market closed)."""
    s = c.get("schedule") or {}
    if s.get("weekends_all_day", True) and datetime.now().weekday() >= 5:
        return True
    return in_window(s.get("ai_hours") or "")


def gpu_schedule_tick(c):
    """Outside schedule.ai_hours, hold the AI, browser and search workers (they finish their current step
    and take no new task); release them when JobBot's hours start. Holds set for another reason (training,
    StockBot answering a question) are left alone."""
    win = (c.get("schedule") or {}).get("ai_hours") or ""
    allowed = ai_allowed(c)
    for pool in SCHED_POOLS:
        cur = jq.held(pool)
        if not allowed and not cur:
            jq.hold(pool, True, SCHED_NOTE.format(win=win))
            jq.emit("control", f"Paused {jq.POOLS[pool]}: the AI is StockBot's now (JobBot works {win})")
        elif allowed and cur and cur.startswith("Paused: StockBot's hours"):
            jq.hold(pool, False)
            jq.emit("control", f"Resumed {jq.POOLS[pool]}: JobBot's hours ({win})")


def auto_run_due(c):
    """Daily at schedule.auto_run_at, or every auto_run_every_hours; never outside JobBot's AI hours."""
    s = c.get("schedule") or {}
    if not pipeline.perm(c, "auto_search") or not ai_allowed(c):
        return False
    last = load_state().get("last_auto_run")
    last = datetime.strptime(last, "%Y-%m-%d %H:%M:%S") if last else None
    if s.get("auto_run_at"):
        h, m = map(int, s["auto_run_at"].split(":"))
        at = datetime.now().replace(hour=h, minute=m, second=0, microsecond=0)
        if at > datetime.now():
            at -= timedelta(days=1)                   # the most recent time it was due
        return (not last or last < at) and datetime.now() - at < timedelta(hours=6)
    hours = float(s.get("auto_run_every_hours") or 0)
    return hours > 0 and (not last or (datetime.now() - last).total_seconds() >= hours * 3600)


def scheduler():
    last_reap, redis_fail = 0.0, 0
    while True:
        time.sleep(15)
        try:
            c = cfg()
            if not jq.ok():
                redis_fail += 1
                if redis_fail >= 2:           # really down (not a hiccup): bring everything back
                    boot_log("Redis is not answering: starting it again")
                    boot()
                continue
            redis_fail = 0
            if BOOT["state"] == "error":
                boot()
                continue
            jq.server_beat()
            services.watch_workers(c, boot_log)
            if not db.configured():
                continue
            if time.time() - last_reap > 30:
                jq.reap_orphans()
                last_reap = time.time()
            gpu_schedule_tick(c)
            outreach_tick(c)
            if auto_run_due(c):
                save_state(last_auto_run=now())
                try:
                    pipeline.start_run(c, "schedule")
                except pipeline.Busy:
                    pass
        except Exception:  # noqa: BLE001
            traceback.print_exc()


# ---------------- startup info ----------------
_ts_cache = {"t": 0.0, "name": None}


def tailscale_name():
    if time.time() - _ts_cache["t"] < 300:     # the lookup shells out; don't repeat it per request
        return _ts_cache["name"]
    exe = shutil.which("tailscale") or r"C:\Program Files\Tailscale\tailscale.exe"
    try:
        out = subprocess.run([exe, "status", "--json"], capture_output=True, text=True, timeout=5)
        name = json.loads(out.stdout)["Self"]["DNSName"].rstrip(".") or None
    except Exception:  # noqa: BLE001
        name = None
    _ts_cache.update(t=time.time(), name=name)
    return name


def lan_ips():
    ips = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    return sorted(ips)


def connect_urls():
    c = cfg().get("server", {})
    port = c.get("port", 8000)
    urls = []
    ts = tailscale_name()
    if ts:
        urls.append({"kind": "tailscale-https", "url": f"https://{ts}",
                     "note": "Works anywhere (needs 'tailscale serve'). Best: installable app."})
        urls.append({"kind": "tailscale", "url": f"http://{ts}:{port}",
                     "note": "Works anywhere with Tailscale on"})
    if (cfg().get("server") or {}).get("allow_wifi"):
        for ip in lan_ips():
            urls.append({"kind": "wifi", "url": f"http://{ip}:{port}",
                         "note": "Same Wi-Fi only, NOT encrypted (no Code tab)"})
    return urls


def login_link(base):
    """The key goes after '#': browsers never send that part to a server or put it in a Referer."""
    return f"{base}/#login={TOKEN}"


def print_banner(port, show_key=None):
    """At startup. The access key and QR code only go to a real console window: when JobBot runs hidden
    (autostart, data/server.log) run show_login.bat to see them."""
    if show_key is None:
        show_key = bool(getattr(sys.stdout, "isatty", lambda: False)())
    (DATA / "connect_qr.png").unlink(missing_ok=True)   # older versions saved the key in this picture
    urls = connect_urls()
    print("\n" + "=" * 64)
    print("  JobBot server is running")
    print("=" * 64)
    for u in urls:
        print(f"  {u['kind']:16s} {u['url']}   ({u['note']})")
    print(f"  on this laptop    http://localhost:{port}")
    st = db.status()
    print(f"  Database:      {'MySQL ' + st.get('database', '') + ' ok' if st.get('ok') else 'NOT SET UP - open the app, it will ask for your MySQL password' if not st['configured'] else 'ERROR ' + st.get('error', '')}")
    best = urls[0]["url"] if urls else f"http://localhost:{port}"
    if show_key:
        login = login_link(best)
        try:
            import qrcode
            qr = qrcode.QRCode(border=1)
            qr.add_data(login)
            qr.print_ascii(invert=True)
            print("  Scan with your phone camera. Keep this key private: it opens your JobBot.")
        except Exception:  # noqa: BLE001
            pass
        print(f"  Login link: {login}")
    else:
        print("  Login link / QR code: run show_login.bat (not written to this log, for your privacy)")
    print("  Live view on this laptop:  python worker.py --watch   (or watch.bat)")
    print("=" * 64 + "\n")


def wait_for_port(host, port, seconds=25):
    """After a restart from the app, the old server may hold the port for a moment."""
    for _ in range(seconds * 2):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind((host, port))
                return
            except OSError:
                time.sleep(0.5)
    sys.exit(f"Port {port} is still in use: another JobBot server is probably running. "
             "Close it (or end python.exe in Task Manager) and try again.")


if __name__ == "__main__":
    if "--login" in sys.argv:                 # show_login.bat: the QR code and login link, nothing else
        print_banner(int(cfg().get("server", {}).get("port", 8000)), show_key=True)
        sys.exit(0)
    server_cfg = cfg().get("server", {})
    host, port = server_cfg.get("host", "0.0.0.0"), int(server_cfg.get("port", 8000))
    wait_for_port(host, port)
    if db.configured():
        try:
            db.init()
        except Exception as e:  # noqa: BLE001
            print(f"Database problem: {e}")
    print_banner(port)
    threading.Thread(target=boot, daemon=True).start()
    threading.Thread(target=scheduler, daemon=True).start()
    uvicorn.run(app, host=host, port=port, log_level="warning")
