"""JobBot server: runs 24/7 on the laptop. The phone app and the web page talk to it.

Start:  python server.py         (or double-click start_server.bat)
Then open the URL it prints on your phone (scan the QR code) and "Install app".
"""
import json
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import traceback
import uuid
from datetime import datetime
from pathlib import Path
from typing import Optional

import uvicorn
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import learning
import main as bot
import utils
from job_sources import SOURCES
from ollama_client import OllamaClient, OllamaError

ROOT = Path(__file__).parent
DATA = ROOT / "data"
WEB = ROOT / "web"
DATA.mkdir(exist_ok=True)
STATE_FILE = DATA / "state.json"
TOKEN_FILE = DATA / "token.txt"
LOG_FILE = DATA / "runs.log"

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


def get_token():
    if not TOKEN_FILE.exists():
        TOKEN_FILE.write_text(secrets.token_urlsafe(18), encoding="utf-8")
    return TOKEN_FILE.read_text(encoding="utf-8").strip()


TOKEN = get_token()


def auth(request: Request):
    tok = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    tok = tok or request.query_params.get("token", "")
    if not tok or not secrets.compare_digest(tok, TOKEN):
        raise HTTPException(401, "Missing or wrong access token")


# ---------------- background task runner (one long job at a time) ----------------
class Runner:
    def __init__(self):
        self.lock = threading.Lock()
        self.task = None
        self.stop = threading.Event()
        self.history = []

    def busy(self):
        return self.task is not None and self.task["state"] == "running"

    def start(self, kind, label, fn):
        with self.lock:
            if self.busy():
                raise HTTPException(409, f"Busy with: {self.task['label']}. Wait or press Stop.")
            self.stop.clear()
            t = {"id": uuid.uuid4().hex[:8], "kind": kind, "label": label, "state": "running",
                 "log": [], "started": now(), "finished": None, "result": None}
            self.task = t

        def log(msg):
            line = f"{time.strftime('%H:%M:%S')} {msg}"
            t["log"].append(line)
            del t["log"][:-3000]
            try:  # logging must never kill the task
                print(line)
                with LOG_FILE.open("a", encoding="utf-8") as f:
                    f.write(line + "\n")
            except Exception:  # noqa: BLE001
                pass

        def run():
            try:
                log(f"▶ {label}")
                t["result"] = fn(log, self.stop)
                t["state"] = "done"
                log("✔ Finished")
            except bot.Stopped:
                t["state"] = "stopped"
                log("■ Stopped by you")
            except Exception as e:  # noqa: BLE001 - show any failure in the app
                t["state"] = "error"
                log(f"✖ Error: {e}")
                traceback.print_exc()
            finally:
                t["finished"] = now()
                self.history.insert(0, {k: v for k, v in t.items() if k != "log"})
                del self.history[10:]

        threading.Thread(target=run, daemon=True).start()
        return self.public()

    def public(self, since=0):
        if not self.task:
            return {"state": "idle", "lines": [], "total": 0}
        t = self.task
        return {k: v for k, v in t.items() if k != "log"} | {
            "lines": t["log"][since:], "total": len(t["log"])}


runner = Runner()


# ---------------- helpers ----------------
def cfg():
    return bot.load_cfg()


def client(c=None):
    o = (c or cfg())["ollama"]
    return OllamaClient(o["host"], o["model"], o.get("num_ctx", 6144), o.get("temperature", 0.3),
                        o.get("timeout", 900), o.get("think"))


def find_row(jid):
    for r in utils.read_tracker():
        if r["id"] == jid:
            return r
    raise HTTPException(404, "Job not found")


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


# ---------------- API ----------------
app = FastAPI(title="JobBot", docs_url=None, redoc_url=None)
api = APIRouter(prefix="/api", dependencies=[Depends(auth)])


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


@api.get("/status")
def status():
    c = cfg()
    try:
        models, ok = client(c).list_models(), True
    except Exception:  # noqa: BLE001
        models, ok = [], False
    rows = utils.read_tracker()
    counts = {s: sum(1 for r in rows if r["status"] == s) for s in utils.STATUSES}
    lsum = learning.summary()
    st = load_state()
    return {"ollama_ok": ok, "model": c["ollama"]["model"], "models": models,
            "model_installed": c["ollama"]["model"] in models, "task": runner.public(),
            "counts": counts, "learning": {"pending": lsum["pending"],
                                           "feedback_new": lsum["feedback_new"]},
            "auto_run_every_hours": c.get("schedule", {}).get("auto_run_every_hours", 0),
            "last_auto_run": st.get("last_auto_run"), "history": runner.history,
            "server_time": now()}


@api.get("/task")
def task(since: int = 0):
    return runner.public(since)


@api.post("/run")
def run():
    return runner.start("run", "Find & tailor jobs", lambda log, stop: bot.cmd_run(cfg(), log, stop))


@api.post("/tailor")
def tailor(body: TailorIn):
    if len(body.description.strip()) < 50:
        raise HTTPException(400, "Paste the full job description (at least a few lines).")
    return runner.start("tailor", f"Tailor: {body.title} @ {body.company}",
                        lambda log, stop: bot.tailor_text(cfg(), body.description, body.url,
                                                          body.title, body.company, log))


@api.post("/stop")
def stop():
    if not runner.busy():
        return {"ok": True, "message": "Nothing is running"}
    runner.stop.set()
    return {"ok": True, "message": "Stopping after the current step (an AI call can take a minute)"}


@api.get("/jobs")
def jobs(status: str = ""):
    rows = utils.read_tracker()
    if status and status != "all":
        rows = [r for r in rows if r["status"] == status]
    rows.sort(key=lambda r: (r["date"], int(r["score"] or 0)), reverse=True)
    return [{k: r.get(k, "") for k in ("id", "date", "status", "score", "title", "company",
                                       "location", "source", "url", "note")}
            | {"has_files": bool(r.get("folder"))} for r in rows]


@api.get("/jobs/{jid}")
def job_detail(jid: str):
    row = find_row(jid)
    out = {k: v for k, v in row.items() if k != "folder"} | {"has_files": bool(row.get("folder"))}
    if row.get("folder") and Path(row["folder"]).exists():
        f = Path(row["folder"])
        info = json.loads(read(f / "job.json") or "{}")
        out |= {"resume": read(f / "resume.md"), "cover": read(f / "cover_letter.txt"),
                "fact_check": json.loads(read(f / "fact_check.json") or "{}"),
                "analysis": info.get("analysis", {}), "description": info.get("description", "")}
    else:
        cached = bot.load_skipped(jid) or {}
        out |= {"analysis": cached.get("analysis", {}), "description": cached.get("description", ""),
                "can_tailor": bool(cached)}
    return out


@api.post("/jobs/{jid}/tailor")
def job_tailor(jid: str):
    row = find_row(jid)
    return runner.start("tailor", f"Tailor anyway: {row['title']} @ {row['company']}",
                        lambda log, stop: bot.tailor_skipped(cfg(), jid, log))


@api.put("/jobs/{jid}/status")
def job_status(jid: str, body: StatusIn):
    if body.status not in utils.STATUSES:
        raise HTTPException(400, f"Status must be one of {utils.STATUSES}")
    row = find_row(jid)
    if body.status in ("interview", "offer", "rejected") and body.status != row["status"]:
        learning.add_feedback("score", rating=body.status, comment=body.note, job=job_meta(row))
    return utils.update_tracker(jid, status=body.status, note=body.note,
                                date=datetime.now().strftime("%Y-%m-%d"))


def _save_edit(jid, filename, kind, text):
    row = find_row(jid)
    f = job_folder(row)
    before = read(f / filename)
    if before.strip() == text.strip():
        return {"ok": True, "changed": False}
    (f / filename).write_text(text, encoding="utf-8")
    if filename == "resume.md":
        utils.markdown_to_docx(text, f / "resume.docx")
    learning.add_feedback(kind, rating="edit", job=job_meta(row), before=before, after=text)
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


@api.get("/jobs/{jid}/resume.docx")
def job_docx(jid: str):
    row = find_row(jid)
    f = job_folder(row) / "resume.docx"
    name = utils.slug(read(resume_path()).splitlines()[0].lstrip("# ") or "Resume", 30)
    return FileResponse(f, filename=f"{name}_Resume_{utils.slug(row['company'], 25)}.docx")


@api.get("/jobs/{jid}/cover.txt")
def job_cover_file(jid: str):
    row = find_row(jid)
    return FileResponse(job_folder(row) / "cover_letter.txt",
                        filename=f"Cover_Letter_{utils.slug(row['company'], 25)}.txt")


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


EDITABLE = {
    "search": ["keywords", "locations", "exclude_title_words", "sources", "max_jobs_per_source"],
    "matching": ["min_score", "max_jobs_to_tailor", "verify_no_fabrication"],
    "ollama": ["model", "num_ctx"],
    "schedule": ["auto_run_every_hours"],
    "jobspy": ["enabled"],
}


@api.get("/settings")
def get_settings():
    c = cfg()
    out = {sec: {k: c.get(sec, {}).get(k) for k in keys} for sec, keys in EDITABLE.items()}
    out["schedule"]["auto_run_every_hours"] = out["schedule"]["auto_run_every_hours"] or 0
    try:
        models = client(c).list_models()
    except Exception:  # noqa: BLE001
        models = []
    return {"settings": out, "available_sources": list(SOURCES), "models": models}


@api.put("/settings")
def put_settings(body: dict):
    current = json.loads(bot.SETTINGS.read_text(encoding="utf-8")) if bot.SETTINGS.exists() else {}
    for sec, values in body.items():
        if sec not in EDITABLE or not isinstance(values, dict):
            continue
        for k, v in values.items():
            if k in EDITABLE[sec]:
                current.setdefault(sec, {})[k] = v
    bot.SETTINGS.parent.mkdir(exist_ok=True)
    bot.SETTINGS.write_text(json.dumps(current, indent=2, ensure_ascii=False), encoding="utf-8")
    return get_settings()


@api.post("/chat")
def chat(body: ChatIn):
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


@api.get("/learning")
def get_learning():
    return learning.summary()


@api.post("/learning/analyze")
def learning_analyze():
    return runner.start("learn", "Learn from your feedback",
                        lambda log, stop: len(learning.propose_lessons(client(), log)))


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

    def fn(log, stop):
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


@api.get("/connect")
def connect_info():
    return {"urls": connect_urls()}


app.include_router(api)


@app.get("/api/ping")
def ping():
    return {"ok": True, "app": "jobbot"}


app.mount("/", StaticFiles(directory=WEB, html=True), name="web")


# ---------------- scheduled runs ----------------
def scheduler():
    while True:
        time.sleep(60)
        try:
            hours = float(cfg().get("schedule", {}).get("auto_run_every_hours") or 0)
            if hours <= 0 or runner.busy():
                continue
            last = load_state().get("last_auto_run")
            due = (not last or
                   (datetime.now() - datetime.strptime(last, "%Y-%m-%d %H:%M:%S")).total_seconds()
                   >= hours * 3600)
            if due:
                save_state(last_auto_run=now())
                runner.start("run", "Scheduled: find & tailor jobs",
                             lambda log, stop: bot.cmd_run(cfg(), log, stop))
        except Exception:  # noqa: BLE001
            traceback.print_exc()


# ---------------- startup info ----------------
def tailscale_name():
    exe = shutil.which("tailscale") or r"C:\Program Files\Tailscale\tailscale.exe"
    try:
        out = subprocess.run([exe, "status", "--json"], capture_output=True, text=True, timeout=5)
        dns = json.loads(out.stdout)["Self"]["DNSName"].rstrip(".")
        return dns or None
    except Exception:  # noqa: BLE001
        return None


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
    for ip in lan_ips():
        urls.append({"kind": "wifi", "url": f"http://{ip}:{port}", "note": "Same Wi-Fi only"})
    return urls


def print_banner(port):
    urls = connect_urls()
    print("\n" + "=" * 64)
    print("  JobBot server is running")
    print("=" * 64)
    for u in urls:
        print(f"  {u['kind']:16s} {u['url']}   ({u['note']})")
    print(f"  on this laptop    http://localhost:{port}")
    print(f"\n  Access token:  {TOKEN}")
    best = urls[0]["url"] if urls else f"http://localhost:{port}"
    login = f"{best}/?token={TOKEN}"
    try:
        import qrcode
        qr = qrcode.QRCode(border=1)
        qr.add_data(login)
        qr.print_ascii(invert=True)
        qrcode.make(login).save(DATA / "connect_qr.png")
        print(f"  Scan with your phone camera (also saved to data\\connect_qr.png)")
    except Exception:  # noqa: BLE001
        pass
    print(f"  Login link: {login}")
    print("=" * 64 + "\n")


if __name__ == "__main__":
    server_cfg = cfg().get("server", {})
    host, port = server_cfg.get("host", "0.0.0.0"), int(server_cfg.get("port", 8000))
    print_banner(port)
    threading.Thread(target=scheduler, daemon=True).start()
    uvicorn.run(app, host=host, port=port, log_level="warning")
