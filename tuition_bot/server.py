"""AI Tuition server: runs on the laptop; the phone app talks to it through Tailscale.

Start:  python server.py        (or double-click start_server.bat; autostart: install_autostart.ps1)
Phone:  https://<laptop>.ts.net:8700  (tailscale serve), log in with the link from show_login.bat.
"""
import json
import os
import queue
import secrets
import shutil
import subprocess
import sys
import threading
import time
import traceback
from datetime import date, timedelta
from pathlib import Path
from typing import List, Optional

import uvicorn
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel

import chat_files
import config
import db
import resume_link
import security
import tutor
import videos

ROOT, DATA, WEB = config.ROOT, config.DATA, config.ROOT / "web"
TOKEN_FILE = DATA / "token.txt"
PORT, HTTPS_PORT = int(os.environ.get("TUITION_PORT", 8400)), 8700
VERSION = "1.0"

if sys.stdout is None:   # started hidden with pythonw: log to a file
    sys.stdout = sys.stderr = open(DATA / "server.log", "a", encoding="utf-8", buffering=1)
else:
    for _s in (sys.stdout, sys.stderr):
        try:
            _s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def log(msg):
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


def get_token():
    """The access key, stored encrypted with your Windows account (a OneDrive copy is useless elsewhere)."""
    raw = TOKEN_FILE.read_text(encoding="utf-8").strip() if TOKEN_FILE.exists() else ""
    try:
        tok = security.unprotect(raw)
    except security.SecretError:
        tok = ""
    if len(tok) < 16:
        tok = secrets.token_urlsafe(24)
    if not raw or not security.is_protected(raw):
        security.write_atomic(TOKEN_FILE, security.protect(tok))
    return tok


TOKEN = get_token()
LOCKOUT = security.Lockout()
app = FastAPI(title="AI Tuition", docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def guard(request: Request, call_next):
    info = security.client_info(request.headers, request.client.host if request.client else "")
    if not security.allowed(info["net"], config.settings()):
        return JSONResponse({"detail": security.refusal(info["net"])}, status_code=403)
    request.state.client = info
    resp = await call_next(request)
    for k, v in security.HEADERS:
        resp.headers[k.decode()] = v.decode()
    resp.headers["content-security-policy"] = security.CSP
    if request.url.path.startswith("/api/"):
        resp.headers["cache-control"] = "no-store"
    return resp


def auth(request: Request):
    ip = request.state.client["ip"] or "?"
    if LOCKOUT.is_blocked(ip):
        raise HTTPException(429, "Too many wrong access keys. Try again in 15 minutes.")
    tok = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    if not tok or not secrets.compare_digest(tok.encode("utf-8", "replace"), TOKEN.encode()):
        LOCKOUT.failed(ip)
        raise HTTPException(401, "Missing or wrong access key")
    LOCKOUT.succeeded(ip)


api = APIRouter(prefix="/api", dependencies=[Depends(auth)])


def need_db():
    if not db.login():
        raise HTTPException(503, "setup_required")
    try:
        db.q1("SELECT 1 AS ok")
    except db.NotReady:
        raise HTTPException(503, "setup_required")
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, f"MySQL is not reachable: {e}")


def J(obj):
    return JSONResponse(db.jsonable(obj))


# ---------------- models ----------------
class DbSetupIn(BaseModel):
    user: str = "root"
    password: str
    host: str = "127.0.0.1"
    port: int = 3306


class KeyIn(BaseModel):
    api_key: str


class FileIn(BaseModel):
    name: str
    data: str                      # base64


class ChatIn(BaseModel):
    text: str = ""
    files: List[FileIn] = []


class QuizStartIn(BaseModel):
    topic_id: Optional[int] = None


class QuizSubmitIn(BaseModel):
    answers: List[Optional[int]]


class PlanActionIn(BaseModel):
    action: str          # start | done | reset


class ProjectDraftIn(BaseModel):
    title: str
    details: str
    link: str = ""


class VideoMarkIn(BaseModel):
    watched: Optional[bool] = None
    hidden: Optional[bool] = None


class ProjectAddIn(BaseModel):
    title: str
    bullets: List[str]
    link: str = ""


# ---------------- setup & state ----------------
@api.get("/state")
def state():
    return J({"version": VERSION, "db": db.status(), "brain": tutor.brain(), "settings": config.settings(),
              "models": config.MODELS})


@api.post("/setup/db")
def setup_db(body: DbSetupIn):
    try:
        st = db.setup(body.user.strip() or "root", body.password, body.host.strip() or "127.0.0.1", body.port)
    except Exception as e:  # noqa: BLE001
        msg = str(e)
        if "Access denied" in msg:
            msg = "MySQL said: access denied. Check the user name and password."
        elif "Can't connect" in msg or "10061" in msg:
            msg = "Can't reach MySQL on that host/port. Is the MySQL94 service running?"
        raise HTTPException(400, msg)
    log(f"database ready: {st}")
    db.migrate()
    return J({"ok": True, "status": st})


@api.post("/setup/claude")
def setup_claude(body: KeyIn):
    key = body.api_key.strip()
    if not key.startswith("sk-ant-") or len(key) < 40:
        raise HTTPException(400, "That doesn't look like an Anthropic API key (it starts with sk-ant-).")
    r = tutor.check_key(key)
    if not r["ok"]:
        raise HTTPException(400, r["error"])
    config.set_secret("anthropic_api_key", key)
    tutor._state.update(down_until=0.0, error="")
    log("Claude API key saved")
    return J({"ok": True, "model": r["model"], "brain": tutor.brain()})


@api.delete("/setup/claude")
def remove_claude():
    config.set_secret("anthropic_api_key", None)
    return J({"ok": True, "brain": tutor.brain()})


@api.get("/settings")
def get_settings():
    return J({"settings": config.settings(), "models": config.MODELS, "efforts": config.EFFORTS,
              "brain": tutor.brain(), "db": db.status()})


@api.post("/settings")
def set_settings(changes: dict):
    try:
        s = config.save_settings(changes)
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e))
    return J({"ok": True, "settings": s, "brain": tutor.brain()})


# ---------------- context (memory injection) ----------------
def build_context():
    snap = db.snapshot()
    gap, _ = resume_link.skills_gap()
    return tutor.render_context(snap, gap, config.settings()["pass_mark"]), snap


@api.get("/context")
def context_view():
    need_db()
    text, _ = build_context()
    return J({"context": text})


# ---------------- dashboard ----------------
@api.get("/dashboard")
def dashboard():
    need_db()
    snap = db.snapshot()
    days = db.q("SELECT log_date, SUM(minutes_spent) AS minutes, SUM(doubts_count) AS doubts, "
                "SUM(messages_count) AS msgs FROM daily_logs WHERE log_date >= CURDATE() - INTERVAL 13 DAY "
                "GROUP BY log_date ORDER BY log_date")
    by_day = {r["log_date"]: r for r in days}
    strip = []
    for i in range(13, -1, -1):
        d = date.today() - timedelta(days=i)
        r = by_day.get(d) or {}
        strip.append({"date": d.isoformat(), "minutes": int(r.get("minutes") or 0), "doubts": int(r.get("doubts") or 0)})
    gap, jobs = resume_link.skills_gap()
    cur = snap.get("current")
    best = db.best_percent(cur["id"]) if cur else None
    return J({**snap, "days": strip, "gap": gap, "gap_jobs": jobs, "brain": tutor.brain(),
              "current_best": best, "pass_mark": config.settings()["pass_mark"]})


# ---------------- study plan ----------------
@api.get("/plan")
def plan_view():
    need_db()
    best = {r["topic_id"]: float(r["p"]) for r in db.q(
        "SELECT topic_id, MAX(percent) AS p FROM quiz_scores WHERE submitted_at IS NOT NULL AND topic_id IS NOT NULL "
        "GROUP BY topic_id")}
    vids = db.video_counts()
    phases = []
    for t in db.plan():
        if not phases or phases[-1]["phase_no"] != t["phase_no"]:
            phases.append({"phase_no": t["phase_no"], "phase_name": t["phase_name"], "weeks": []})
        weeks = phases[-1]["weeks"]
        if not weeks or weeks[-1]["week_no"] != t["week_no"]:
            weeks.append({"week_no": t["week_no"], "module": t["module"], "topics": []})
        weeks[-1]["topics"].append({**t, "best": best.get(t["id"]), "videos": vids.get(t["id"])})
    cur = db.current_topic()
    return J({"phases": phases, "current_id": cur["id"] if cur else None})


@api.post("/plan/{tid}")
def plan_action(tid: int, body: PlanActionIn):
    need_db()
    t = db.topic(tid)
    if not t:
        raise HTTPException(404, "No such topic")
    if body.action == "start":
        t = db.jump_to(tid)
        db.add_message("note", f"Switched to the topic \"{t['topic']}\" (Week {t['week_no']}).", "chat", tid)
    elif body.action == "done":
        t = db.set_status(tid, "completed", "manual")
        extra = (f" No resume skill added: pass its quiz to add \"{t['resume_skill']}\"." if t.get("resume_skill") else "")
        db.add_message("note", f"Marked done without a quiz: \"{t['topic']}\".{extra}", "chat", tid)
    elif body.action == "reset":
        t = db.set_status(tid, "pending")
    else:
        raise HTTPException(400, "action must be start, done or reset")
    return J({"ok": True, "topic": t})


# ---------------- chat ----------------
COMMANDS = {"start today's lesson": "lesson", "next": "lesson", "simpler please": "lesson",
            "give me an exercise": "lesson", "explain my quiz mistakes": "quiz", "summary": "summary",
            "continue": "lesson", "give me a hint": "lesson", "termux steps": "lesson",
            "explain in hinglish": "lesson"}


class ChatJob:
    def __init__(self, user_id, topic):
        self.q, self.parts, self.user_id, self.topic = queue.Queue(), [], user_id, topic
        self.started, self.done, self.answer_id = time.time(), False, None
        self.cancel = False


LIVE = {"job": None}
LIVE_LOCK = threading.Lock()


def _busy():
    j = LIVE["job"]
    return j is not None and not j.done and time.time() - j.started < 900


def _run_chat(job, t, kind, context, hist):
    meta, err = {}, None
    gen = tutor.stream_chat(context, hist)
    try:
        for k, v in gen:
            if job.cancel:
                gen.close()                                 # closes the Claude/Ollama stream: stops billing/GPU
                job.parts.append("\n\n_(stopped)_")
                break
            if k == "text":
                job.parts.append(v)
                job.q.put(("d", v))
            elif k == "done":
                meta = v
            elif k == "error":
                err = v
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        err = f"Tutor failed: {e}"
    answer = "".join(job.parts).strip()
    if job.cancel and answer in ("", "_(stopped)_"):
        answer, err = "", None                       # stopped before the first word: save nothing
    try:
        if answer:
            job.answer_id = db.add_message("assistant", answer, kind, t["id"], meta.get("model"),
                                           meta.get("tokens_in"), meta.get("tokens_out"))
            if kind == "summary":
                db.save_summary(date.today(), answer)
        if err:
            db.add_message("note", err, "chat", t["id"])
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        err = err or f"Could not save the answer: {e}"
    if err:
        job.q.put(("error", err))
    job.q.put(("done", {"id": job.answer_id, "brain": meta.get("brain"), "model": meta.get("model"),
                        "note": meta.get("note"), "cache_read": meta.get("cache_read")}))
    job.done = True


@api.get("/chat")
def chat_get(after: int = 0, limit: int = 120):
    need_db()
    return J({"messages": db.messages(after, min(limit, 300)), "busy": _busy()})


@api.get("/chat/live")
def chat_live():
    j = LIVE["job"]
    return J({"busy": _busy(), "text": "".join(j.parts) if j else "", "user_id": j.user_id if j else None})


@api.post("/chat/new")
def chat_new():
    need_db()
    t = db.current_topic()
    db.add_message("note", "New conversation started (earlier messages are kept but not sent to the tutor).",
                   "chat", t["id"] if t else None)
    return J({"ok": True})


def _start_chat(t, uid, kind):
    """Start the tutor's answer in a background thread; returns the NDJSON stream for the phone."""
    context, _ = build_context()
    hist = db.history(config.settings()["history_messages"])
    job = ChatJob(uid, t["topic"])
    LIVE["job"] = job
    threading.Thread(target=_run_chat, args=(job, t, kind, context, hist), daemon=True).start()

    def stream():
        yield json.dumps({"t": "start", "user_id": uid, "topic": t["topic"]}) + "\n"
        while True:
            try:
                k, v = job.q.get(timeout=20)
            except queue.Empty:
                yield json.dumps({"t": "ping"}) + "\n"          # keeps proxies from closing a slow answer
                continue
            if k == "d":
                yield json.dumps({"t": "d", "d": v}) + "\n"
            elif k == "error":
                yield json.dumps({"t": "error", "msg": v}) + "\n"
            elif k == "done":
                yield json.dumps({"t": "done", **v}) + "\n"
                return

    return StreamingResponse(stream(), media_type="application/x-ndjson",
                             headers={"cache-control": "no-store", "x-accel-buffering": "no"})


@api.post("/chat")
def chat_post(c: ChatIn):
    need_db()
    text = c.text.strip()[:8000]
    if c.files:
        try:
            att = chat_files.attach([(f.name, f.data) for f in c.files])
        except chat_files.UploadError as e:
            raise HTTPException(400, str(e))
        text = (text or "Please look at the file I attached.") + "\n\n" + att
    if not text:
        raise HTTPException(400, "Empty message")
    with LIVE_LOCK:
        if _busy():
            raise HTTPException(409, "The tutor is still answering your previous message.")
        t = db.start_topic(db.current_topic())
        kind = COMMANDS.get(text.lower().rstrip(".!"), "doubt")
        uid = db.add_message("user", text, kind, t["id"])
        db.log_activity(t, doubt=text if kind == "doubt" else None)
        return _start_chat(t, uid, kind)


@api.post("/chat/retry")
def chat_retry():
    """Answer the last question again: removes the tutor's last answer (and error notes after it)."""
    need_db()
    with LIVE_LOCK:
        if _busy():
            raise HTTPException(409, "The tutor is still answering.")
        last_user = db.q1("SELECT id, kind FROM chat_messages WHERE role='user' ORDER BY id DESC LIMIT 1")
        if not last_user:
            raise HTTPException(400, "Nothing to retry yet.")
        db.run("DELETE FROM chat_messages WHERE id > %s AND (role='assistant' OR "
               "(role='note' AND content NOT LIKE 'New conversation%%'))", (last_user["id"],))
        t = db.start_topic(db.current_topic())
        return _start_chat(t, last_user["id"], last_user["kind"])


@api.post("/chat/stop")
def chat_stop():
    j = LIVE["job"]
    if j and not j.done:
        j.cancel = True
        tutor.abort()
        if not j.parts:                              # still thinking: free the chat right away
            j.done = True
            j.q.put(("done", {"id": None, "stopped": True}))
    return J({"ok": True})


# ---------------- quizzes ----------------
def public_quiz(qz):
    qs = [{"question": x["question"], "code": x.get("code", ""), "options": x["options"]} for x in qz["questions_json"]]
    return {"id": qz["id"], "topic": qz["topic"], "topic_id": qz["topic_id"], "questions": qs, "model": qz["model"]}


@api.get("/quiz/open")
def quiz_open():
    need_db()
    qz = db.quiz_open()
    return J({"quiz": public_quiz(qz) if qz else None})


@api.post("/quiz/start")
def quiz_start(body: QuizStartIn):
    need_db()
    t = db.topic(body.topic_id) if body.topic_id else db.current_topic()
    if not t:
        raise HTTPException(404, "No such topic")
    qz = db.quiz_open()
    if qz and qz["topic_id"] == t["id"]:
        return J({"quiz": public_quiz(qz), "resumed": True})
    taught = "\n\n".join(r["content"] for r in reversed(db.q(
        "SELECT content FROM chat_messages WHERE topic_id=%s AND role='assistant' ORDER BY id DESC LIMIT 8", (t["id"],))))
    try:
        qs, model = tutor.make_quiz(t, db.weak_areas(), taught, config.settings()["quiz_questions"])
    except tutor.Unavailable as e:
        raise HTTPException(503, str(e))
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        raise HTTPException(502, f"Could not write the quiz: {e}")
    qid = db.quiz_create(t, qs, model)
    return J({"quiz": public_quiz(db.quiz(qid)), "resumed": False})


def grant_skill(t, qid, pct):
    skill, group = t["resume_skill"], t["resume_group"] or "AI/ML Integration"
    try:
        r = resume_link.add_skill(skill, group)
        rec = db.skill_record(skill, group, r["status"], t["id"], qid, pct,
                              note=f"saved via {r['via']}" if r.get("via") else "already on the resume")
        log(f"resume skill {skill}: {r['status']}")
    except Exception as e:  # noqa: BLE001
        rec = db.skill_record(skill, group, "failed", t["id"], qid, pct, note=str(e))
        log(f"resume skill {skill} failed: {e}")
    return rec


@api.post("/quiz/{qid}/submit")
def quiz_submit(qid: int, body: QuizSubmitIn):
    need_db()
    qz = db.quiz(qid)
    if not qz:
        raise HTTPException(404, "No such quiz")
    if qz["submitted_at"]:
        raise HTTPException(409, "This quiz was already submitted")
    qs = qz["questions_json"]
    answers = (list(body.answers) + [None] * len(qs))[:len(qs)]
    score, weak = 0, []
    for x, a in zip(qs, answers):
        x["given"] = a
        if a == x["answer"]:
            score += 1
        elif x["concept"] not in weak:
            weak.append(x["concept"])
    qz = db.quiz_save_result(qid, score, weak, qs)
    pct = float(qz["percent"] or 0)
    pm = config.settings()["pass_mark"]
    passed = pct >= pm
    t = db.topic(qz["topic_id"]) if qz["topic_id"] else None
    skill_rec, next_topic = None, None
    if t and passed:
        if t["status"] != "completed" or t["completed_by"] != "quiz":
            db.set_status(t["id"], "completed", "quiz")
        if t.get("resume_skill") and config.settings()["auto_resume"]:
            prev = db.q1("SELECT status FROM skills_earned WHERE skill=%s", (t["resume_skill"],))
            if not prev or prev["status"] == "failed":
                skill_rec = grant_skill(t, qid, pct)
        next_topic = db.current_topic()
    note = (f"Quiz result for \"{qz['topic']}\": {score}/{len(qs)} ({pct:.0f}%), "
            + ("PASSED." if passed else f"not passed yet (pass mark {pm}%).")
            + (f" Weak areas: {', '.join(weak)}." if weak else ""))
    if skill_rec and skill_rec["status"] == "added":
        note += f" \"{skill_rec['skill']}\" was added to the resume (JobBot will use it)."
    if passed and next_topic and t and next_topic["id"] != t["id"]:
        note += f" Next topic: \"{next_topic['topic']}\"."
    db.add_message("note", note, "quiz", qz["topic_id"])
    return J({"score": score, "total": len(qs), "percent": pct, "passed": passed, "pass_mark": pm, "weak": weak,
              "questions": qs, "skill": skill_rec, "next_topic": next_topic})


@api.get("/quizzes")
def quiz_list():
    need_db()
    return J({"quizzes": db.quizzes(50)})


@api.get("/logs")
def logs_list():
    need_db()
    return J({"logs": db.logs(30)})


# ---------------- resume (JobBot link) ----------------
@api.get("/resume")
def resume_view():
    need_db()
    try:
        text, source = resume_link.read_resume()
        err = ""
    except Exception as e:  # noqa: BLE001
        text, source, err = "", None, str(e)
    upcoming = db.q("SELECT p.id, p.topic, p.week_no, p.resume_skill, p.resume_group, p.status FROM study_plan p "
                    "LEFT JOIN skills_earned s ON s.skill = p.resume_skill AND s.status IN ('added','already_listed') "
                    "WHERE p.resume_skill IS NOT NULL AND s.id IS NULL ORDER BY p.sort_order LIMIT 40")
    gap, jobs = resume_link.skills_gap()
    return J({"text": text, "source": source, "error": err, "jobbot": resume_link.status(),
              "skills": db.skills(), "upcoming": upcoming, "gap": gap, "gap_jobs": jobs,
              "auto_resume": config.settings()["auto_resume"], "pass_mark": config.settings()["pass_mark"]})


@api.post("/resume/skills/{sid}/undo")
def resume_undo(sid: int):
    need_db()
    s = db.skill(sid)
    if not s or s["status"] != "added":
        raise HTTPException(400, "Only skills this app added can be removed here")
    try:
        r = resume_link.remove_skill(s["skill"], s["resume_group"])
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"Could not update the resume: {e}")
    db.skill_record(s["skill"], s["resume_group"], "undone", note="removed by you")
    return J({"ok": True, "removed": r.get("removed")})


@api.post("/resume/skills/{sid}/readd")
def resume_readd(sid: int):
    need_db()
    s = db.skill(sid)
    if not s or s["status"] not in ("undone", "failed"):
        raise HTTPException(400, "Nothing to add back")
    t = db.topic(s["topic_id"]) if s["topic_id"] else None
    best = db.best_percent(s["topic_id"]) if s["topic_id"] else None
    if not t or best is None or best < config.settings()["pass_mark"]:
        raise HTTPException(400, "Pass this topic's quiz first")
    return J({"ok": True, "skill": grant_skill(t, s["quiz_id"], best)})


@api.post("/resume/project/draft")
def project_draft(body: ProjectDraftIn):
    need_db()
    if len(body.details.strip()) < 40:
        raise HTTPException(400, "Describe what you built in a few sentences first")
    try:
        bullets, model = tutor.polish_project(body.title.strip(), body.details.strip(), body.link.strip())
    except tutor.Unavailable as e:
        raise HTTPException(503, str(e))
    if not bullets:
        raise HTTPException(502, "Could not write bullets from that description. Add a little more detail.")
    return J({"bullets": bullets, "model": model})


@api.post("/resume/project/add")
def project_add(body: ProjectAddIn):
    need_db()
    bullets = [b.strip() for b in body.bullets if b.strip()][:5]
    if not body.title.strip() or not bullets:
        raise HTTPException(400, "A title and at least one bullet are needed")
    try:
        r = resume_link.add_project(body.title, bullets, body.link)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"Could not update the resume: {e}")
    t = db.current_topic()
    db.add_message("note", f"Project \"{body.title.strip()}\" was added to the resume.", "chat", t["id"] if t else None)
    return J({"ok": True, **r})


# ---------------- tutorial videos ----------------
@api.get("/topic/{tid}/videos")
def topic_videos(tid: int, refresh: int = 0):
    need_db()
    t = db.topic(tid)
    if not t:
        raise HTTPException(404, "No such topic")
    rows, err = videos.for_topic(t, refresh=bool(refresh))
    return J({"topic": {k: t[k] for k in ("id", "topic", "module", "week_no", "status")},
              "videos": rows, "error": err, "query": videos.query_for(t),
              "search_en": videos.search_url(t, "en"), "search_hi": videos.search_url(t, "hi")})


@api.post("/videos/{vid}")
def video_mark(vid: int, body: VideoMarkIn):
    need_db()
    v = db.video(vid)
    if not v:
        raise HTTPException(404, "No such video")
    newly_watched = body.watched and not v["watched_at"]
    v = db.video_mark(vid, body.watched, body.hidden)
    if newly_watched:
        db.log_video(db.topic(v["topic_id"]), (v["duration_sec"] or 600) / 60)
    return J({"ok": True, "video": v})


app.include_router(api)


# ---------------- web app ----------------
@app.get("/")
def index():
    return FileResponse(WEB / "index.html", headers={"cache-control": "no-cache"})


@app.get("/{path:path}")
def static(path: str):
    p = (WEB / path).resolve()
    if not str(p).startswith(str(WEB.resolve())) or not p.is_file():
        return FileResponse(WEB / "index.html", headers={"cache-control": "no-cache"})
    headers = {"cache-control": "no-cache"}
    if p.name == "sw.js":
        headers["service-worker-allowed"] = "/"
    return FileResponse(p, headers=headers)


# ---------------- background work ----------------
def background():
    """Writes yesterday's study notes, retries resume updates that failed, keeps JobBot's skills gap fresh."""
    time.sleep(20)
    while True:
        try:
            if db.login() and db.ready():
                for row in db.logs_missing_summary():
                    text = db.chat_text_for_day(row["log_date"])
                    if len(text) > 200:
                        try:
                            db.save_summary(row["log_date"], tutor.summarize_day(text))
                            log(f"study notes written for {row['log_date']}")
                        except tutor.Unavailable:
                            break
                    else:
                        db.save_summary(row["log_date"], "(short session)")
                    break                                   # one per round
                if config.settings()["auto_resume"]:
                    for s in db.q("SELECT * FROM skills_earned WHERE status='failed' AND updated_at < NOW() - INTERVAL 30 MINUTE"):
                        t = db.topic(s["topic_id"]) if s["topic_id"] else None
                        if t and t.get("resume_skill"):
                            grant_skill(t, s["quiz_id"], float(s["quiz_percent"] or 0))
                resume_link.skills_gap()
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        time.sleep(300)


def video_prefetch():
    """Finds tutorial videos for every topic ahead of time: current + upcoming first, one topic every 90 s."""
    time.sleep(45)
    migrated = False
    while True:
        try:
            if db.login() and db.ready():
                if not migrated:
                    db.migrate()
                    migrated = True
                if not videos.prefetch_one():
                    time.sleep(3600)                        # all topics done: check for stale ones hourly
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        time.sleep(90)


# ---------------- startup ----------------
def tailscale_name():
    exe = shutil.which("tailscale") or r"C:\Program Files\Tailscale\tailscale.exe"
    try:
        out = subprocess.run([exe, "status", "--json"], capture_output=True, text=True, timeout=5)
        return json.loads(out.stdout)["Self"]["DNSName"].rstrip(".") or None
    except Exception:  # noqa: BLE001
        return None


def banner(show_key=None):
    if show_key is None:
        show_key = bool(getattr(sys.stdout, "isatty", lambda: False)())
    ts = tailscale_name()
    url = f"https://{ts}:{HTTPS_PORT}" if ts else f"http://localhost:{PORT}"
    print("\n" + "=" * 64)
    print("  AI Tuition is running")
    print("=" * 64)
    print(f"  Phone (Tailscale): {url}")
    print(f"  This laptop:       http://localhost:{PORT}")
    if show_key:
        login = f"{url}/#login={TOKEN}"
        try:
            import qrcode
            qr = qrcode.QRCode(border=1)
            qr.add_data(login)
            qr.print_ascii(invert=True)
            print("  Scan with your phone camera. Keep this private: it opens your tutor.")
        except Exception:  # noqa: BLE001
            pass
        print(f"  Login link: {login}")
        print(f"  Access key: {TOKEN}")
    else:
        print("  Login link / QR code: run show_login.bat")
    print("=" * 64 + "\n", flush=True)


if __name__ == "__main__":
    if "--login" in sys.argv:
        banner(show_key=True)
        sys.exit(0)
    banner()
    try:
        if db.login():
            db.migrate()                                    # new tables (e.g. topic_videos) on an existing database
    except Exception as e:  # noqa: BLE001
        log(f"migration skipped: {e}")
    threading.Thread(target=background, daemon=True).start()
    threading.Thread(target=video_prefetch, daemon=True).start()
    # 127.0.0.1 only: reachable from this laptop and through `tailscale serve` (your devices), nothing else
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
