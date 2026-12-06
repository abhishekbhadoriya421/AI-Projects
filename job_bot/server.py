"""JobBot server: runs 24/7 on the laptop. The phone app and the web page talk to it.

Start:  python server.py         (or double-click start_server.bat)
Then open the URL it prints on your phone (scan the QR code) and "Install app".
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
from datetime import datetime
from pathlib import Path
from typing import Optional

import pymysql
import uvicorn
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import agent
import apply_bot
import db
import ide
import learning
import main as bot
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
            except bot.Stopped:
                t["state"] = "stopped"
                log("■ Stopped by you")
            except InterruptedError:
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


# ---------------- helpers ----------------
def cfg():
    return bot.load_cfg()


def client(c=None):
    o = (c or cfg())["ollama"]
    return OllamaClient(o["host"], o["model"], o.get("num_ctx", 6144), o.get("temperature", 0.3),
                        o.get("timeout", 900), o.get("think"))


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


def kick_apply_queue():
    """Start working on approved applications if the laptop is idle."""
    try:
        if runner.busy() or not db.apps_todo():
            return False
        runner.start("apply", "Apply to approved jobs",
                     lambda log, stop, rid: apply_bot.process_queue(cfg(), log, stop))
        return True
    except HTTPException:
        return False


# ---------------- API ----------------
app = FastAPI(title="JobBot", docs_url=None, redoc_url=None)
api = APIRouter(prefix="/api", dependencies=[Depends(auth)])


@app.exception_handler(db.NotConfigured)
def _no_db(_req, e):
    return JSONResponse({"detail": str(e), "code": "db_setup"}, status_code=503)


@app.exception_handler(pymysql.err.OperationalError)
def _db_down(_req, e):
    return JSONResponse({"detail": f"MySQL is not reachable (is the MySQL94 service running?): {e}",
                         "code": "db_down"}, status_code=503)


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
           "last_auto_run": load_state().get("last_auto_run"), "server_time": now(),
           "db": {"configured": db.configured()}, "ide": bool(c.get("ide", {}).get("enabled"))}
    if not db.configured():
        return out
    try:
        lsum = learning.summary()
        last = db.last_search_run()
        rep = db.skill_report_latest()
        out |= {"counts": db.counts(),
                "learning": {"pending": lsum["pending"], "feedback_new": lsum["feedback_new"]},
                "needs_you": len(db.apps(("review", "needs_you"))),
                "applying": len(db.apps(db.APP_ACTIVE)),
                "applied_today": db.submitted_today(),
                "last_run": {"id": last["id"], "digest": last["digest"], "finished": last["finished"]}
                if last else None,
                "unseen_runs": db.unseen_runs(),
                "skills_headline": ((rep or {}).get("plan") or {}).get("headline"),
                "db": {"configured": True, "ok": True}}
    except Exception as e:  # noqa: BLE001
        out["db"] = {"configured": True, "ok": False, "error": str(e)[:200]}
    return out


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
    return runner.start("run", "Find & analyse jobs",
                        lambda log, stop, rid: bot.cmd_run(cfg(), log, stop, rid))


@api.post("/tailor")
def tailor(body: TailorIn):
    if len(body.description.strip()) < 50:
        raise HTTPException(400, "Paste the full job description (at least a few lines).")
    return runner.start("tailor", f"Tailor: {body.title} @ {body.company}",
                        lambda log, stop, rid: bot.tailor_text(cfg(), body.description, body.url,
                                                               body.title, body.company, log))


@api.post("/stop")
def stop():
    if not runner.busy():
        return {"ok": True, "message": "Nothing is running"}
    runner.stop.set()
    return {"ok": True, "message": "Stopping after the current step (an AI call can take a minute)"}


APPLYING = ("queued", "filling", "review", "submit", "submitting", "needs_you", "failed")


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
                                   "years_required")}
            | {"has_files": bool(r.get("folder")),
               "app": {"id": latest[r["id"]]["id"], "state": latest[r["id"]]["state"]}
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
    a = db.app_for_job(jid)
    out["app"] = ({k: a[k] for k in ("id", "state", "mode", "ats", "apply_url", "filled", "missing",
                                     "error", "approved_at", "finished")}
                  | {"has_shot": bool(a.get("screenshot"))}) if a else None
    return out


@api.post("/jobs/{jid}/tailor")
def job_tailor(jid: str):
    row = find_row(jid)
    return runner.start("tailor", f"Tailor: {row['title']} @ {row['company']}",
                        lambda log, stop, rid: str(bot.tailor_job(cfg(), jid, log)))


@api.post("/jobs/bulk")
def jobs_bulk(body: BulkIn):
    rows = [find_row(j) for j in body.ids]
    if body.action == "skip":
        for r in rows:
            db.update_job(r["id"], status="skipped", note="Skipped by you")
        return {"ok": True, "count": len(rows)}
    if body.action == "tailor":
        def fn(log, stop, rid):
            for r in rows:
                if stop.is_set():
                    raise bot.Stopped()
                log(f"Tailoring: {r['title']} @ {r['company']}")
                bot.tailor_job(cfg(), r["id"], log)
            return len(rows)
        return runner.start("tailor", f"Tailor {len(rows)} job(s)", fn)
    raise HTTPException(400, "action must be skip or tailor")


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
def apply(body: ApplyIn):
    if not body.consent:
        raise HTTPException(400, "Tick the permission box to let JobBot apply for you.")
    if body.mode not in ("review", "auto"):
        raise HTTPException(400, "mode must be review or auto")
    created, skipped = [], []
    for jid in dict.fromkeys(body.ids):
        row = find_row(jid)
        a = db.app_for_job(jid)
        if row["status"] in ("applied", "interview", "offer") or (a and a["state"] in db.APP_ACTIVE):
            skipped.append(row["title"])
            continue
        created.append(db.app_create(jid, body.mode))
        db.add_event(jid, "apply:approved", f"You approved applying ({body.mode})")
    started = kick_apply_queue()
    return {"created": len(created), "skipped": skipped, "started": started,
            "message": f"{len(created)} application(s) queued" +
                       ("" if started else ". They start when the current task finishes.")}


@api.get("/apps")
def apps_list(state: str = ""):
    return db.apps(tuple(state.split(",")) if state else None)


def _app(aid):
    a = db.app_get(aid)
    if not a:
        raise HTTPException(404, "Application not found")
    return a


@api.post("/apps/{aid}/submit")
def app_submit(aid: int):
    a = _app(aid)
    if a["state"] not in ("review", "needs_you", "failed"):
        raise HTTPException(400, f"Can't submit an application that is '{a['state']}'")
    db.app_update(aid, state="submit")
    db.add_event(a["job_id"], "apply:submit-approved", "You approved submitting")
    started = kick_apply_queue()
    return {"ok": True, "started": started}


class AnswersIn(BaseModel):
    answers: dict
    save: bool = True


@api.post("/apps/{aid}/answers")
def app_answers(aid: int, body: AnswersIn):
    """Your answers to the questions the bot couldn't answer; then it fills the form again."""
    a = _app(aid)
    given = {str(k): str(v).strip() for k, v in body.answers.items() if str(v).strip()}
    if not given:
        raise HTTPException(400, "Type at least one answer")
    filled = {k: v for k, v in (a.get("filled") or [])} | given
    db.app_update(aid, filled=[[k, v] for k, v in filled.items()], state="queued", error=None,
                  missing=[m for m in (a.get("missing") or []) if m not in given])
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
    return {"ok": True, "started": kick_apply_queue()}


@api.post("/apps/{aid}/retry")
def app_retry(aid: int):
    a = _app(aid)
    db.app_update(aid, state="queued", error=None)
    return {"ok": True, "started": kick_apply_queue()} | {"job": a["job_id"]}


@api.post("/apps/{aid}/cancel")
def app_cancel(aid: int):
    a = _app(aid)
    if a["state"] in ("submitted",):
        raise HTTPException(400, "Already submitted")
    db.app_update(aid, state="cancelled", finished=db.now())
    db.add_event(a["job_id"], "apply:cancelled", "")
    return {"ok": True}


@api.get("/apps/{aid}/screenshot")
def app_shot(aid: int):
    a = _app(aid)
    if not a.get("screenshot") or not Path(a["screenshot"]).exists():
        raise HTTPException(404, "No screenshot")
    return FileResponse(a["screenshot"], media_type="image/jpeg")


# ---------------- skills, history ----------------
@api.get("/skills")
def skills_get(days: int = 7):
    import skills
    rep = db.skill_report_latest()
    try:
        live, n = skills.gap_stats(utils.load_resume(cfg()["profile"]["resume_file"]), days)
    except FileNotFoundError:
        live, n = [], 0
    return {"report": rep, "live": live[:15], "jobs": n, "days": days}


@api.post("/skills/refresh")
def skills_refresh(days: int = 7):
    import skills
    return runner.start("skills", "Skills report",
                        lambda log, stop, rid: bool(skills.make_report(cfg(), bot.make_llm(cfg()), days, log)))


@api.get("/runs")
def runs_list():
    return db.runs(40)


@api.get("/runs/{rid}/logs")
def run_logs(rid: int):
    return db.logs(rid, 3000)


# ---------------- database setup (from the app, no terminal needed) ----------------
@api.get("/db")
def db_status():
    return db.status()


@api.post("/db/setup")
def db_setup(body: DbSetupIn):
    try:
        imported = db.setup(body.user, body.password, body.host, body.port)
    except pymysql.err.OperationalError as e:
        raise HTTPException(400, f"MySQL login failed: {e.args[-1] if e.args else e}")
    return {"ok": True, "imported": imported, "status": db.status()}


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
    "search": ["keywords", "locations", "exclude_title_words", "sources", "max_jobs_per_source"],
    "matching": ["min_score", "max_jobs_to_score", "max_jobs_to_tailor", "max_years_gap",
                 "verify_no_fabrication", "prescreen_model"],
    "ollama": ["model", "num_ctx"],
    "schedule": ["auto_run_every_hours"],
    "jobspy": ["enabled"],
    "profile": ["years_experience"],
    "applicant": APPLICANT,
    "apply": ["max_per_day", "ai_answers", "headless"],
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
                current.setdefault(sec, {})[k] = v
    bot.SETTINGS.parent.mkdir(exist_ok=True)
    bot.SETTINGS.write_text(json.dumps(current, indent=2, ensure_ascii=False), encoding="utf-8")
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


@api.post("/mini/train")
def mini_train(body: TrainIn):
    host = cfg()["ollama"]["host"]
    epochs = max(1, min(body.epochs, 6))
    return runner.start("train", f"Train {trainer.NAME}",
                        lambda log, stop, rid: trainer.train(host, log, stop, epochs))


@api.post("/mini/use")
def mini_use(body: UseIn):
    put_settings({"matching": {"prescreen_model": trainer.NAME if body.on else ""}})
    return mini_status()


@api.get("/connect")
def connect_info():
    return {"urls": connect_urls()}


app.include_router(api)
app.include_router(ide.router, dependencies=[Depends(auth)])


@app.get("/api/ping")
def ping():
    return {"ok": True, "app": "jobbot"}


app.mount("/", StaticFiles(directory=WEB, html=True), name="web")


# ---------------- scheduled runs + apply queue ----------------
def scheduler():
    while True:
        time.sleep(30)
        try:
            if not db.configured() or runner.busy():
                continue
            hours = float(cfg().get("schedule", {}).get("auto_run_every_hours") or 0)
            last = load_state().get("last_auto_run")
            due = hours > 0 and (not last or (datetime.now() - datetime.strptime(
                last, "%Y-%m-%d %H:%M:%S")).total_seconds() >= hours * 3600)
            if due:
                save_state(last_auto_run=now())
                runner.start("run", "Scheduled: find & analyse jobs",
                             lambda log, stop, rid: bot.cmd_run(cfg(), log, stop, rid))
            else:
                kick_apply_queue()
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
    for ip in lan_ips():
        urls.append({"kind": "wifi", "url": f"http://{ip}:{port}", "note": "Same Wi-Fi only (no Code tab)"})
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
    st = db.status()
    print(f"  Database:      {'MySQL ' + st.get('database', '') + ' ok' if st.get('ok') else 'NOT SET UP - open the app, it will ask for your MySQL password' if not st['configured'] else 'ERROR ' + st.get('error', '')}")
    best = urls[0]["url"] if urls else f"http://localhost:{port}"
    login = f"{best}/?token={TOKEN}"
    try:
        import qrcode
        qr = qrcode.QRCode(border=1)
        qr.add_data(login)
        qr.print_ascii(invert=True)
        qrcode.make(login).save(DATA / "connect_qr.png")
        print("  Scan with your phone camera (also saved to data\\connect_qr.png)")
    except Exception:  # noqa: BLE001
        pass
    print(f"  Login link: {login}")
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
    server_cfg = cfg().get("server", {})
    host, port = server_cfg.get("host", "0.0.0.0"), int(server_cfg.get("port", 8000))
    wait_for_port(host, port)
    if db.configured():
        try:
            db.init()
        except Exception as e:  # noqa: BLE001
            print(f"Database problem: {e}")
    print_banner(port)
    threading.Thread(target=scheduler, daemon=True).start()
    threading.Thread(target=trainer.environment, daemon=True).start()  # slow torch import, done early
    uvicorn.run(app, host=host, port=port, log_level="warning")
