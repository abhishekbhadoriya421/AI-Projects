"""Background work for JobBot: Redis queues, parallel workers and a live event feed.

How a piece of work flows:
  enqueue("analyze", ...)  ->  a row in MySQL `tasks` (state "queued", the permanent record)
                           ->  its id is pushed onto the Redis list  jb:q:<pool>
  worker.py threads        ->  take ids from their pool's list (several at once), mark the task
                               "running", call the handler, record every step in tasks.steps
                               and publish it on the live feed
  the app's Live screen    ->  workers, queues, running tasks and every step, as it happens

Pools (each with its own number of parallel workers, see config.yaml -> workers):
  net      searching job sites, light bookkeeping          (network-bound: many at once)
  ai       Ollama: analyse, tailor, write emails           (GPU-bound: 1 on a 4 GB GPU)
  browser  filling application forms                       (RAM-bound: 1-2 browsers)
  mail     sending emails you approved                     (1)

MySQL stays the source of truth: if Redis restarts, the server rebuilds the queues from the
`tasks` table. Redis only holds ids, heartbeats, counters and the last 2000 live events.
"""
import json
import os
import threading
import time

import redis

import db

P = "jb:"
POOLS = {"net": "Search & bookkeeping", "ai": "AI (Ollama)", "browser": "Browser (forms)",
         "mail": "Email"}
# kind -> (pool, short description, safe to re-run if a worker was interrupted)
KINDS = {
    "plan":        ("net", "Plan the search", True),
    "search":      ("net", "Search one site", True),
    "analyze":     ("ai", "Analyse one job", True),
    "finalize":    ("net", "Pick the best matches", True),
    "tailor":      ("ai", "Tailor resume + cover letter", True),
    "tailor_text": ("ai", "Analyse + tailor a pasted job", True),
    "digest":      ("ai", "Summarise the run", True),
    "skills":      ("ai", "Skills study plan", True),
    "suggest":     ("ai", "Suggest search keywords", True),
    "apply":       ("browser", "Fill an application form", False),
    "draft_email": ("ai", "Write an application email (draft)", True),
    "send_email":  ("mail", "Send an email you approved", False),
    "inbox":       ("net", "Read job emails in your inbox", True),
    "find_contacts": ("net", "Find HR email addresses for a job", True),
    "draft_outreach": ("ai", "Write a referral / follow-up / reply (draft)", True),
}
DEFAULT_THREADS = {"net": 4, "ai": 1, "browser": 2, "mail": 1}

current = threading.local()      # the task a worker thread is running (for AI-call records)

_r = None
_r_lock = threading.Lock()


def settings():
    import main
    c = main.load_cfg().get("redis", {}) or {}
    return {"host": c.get("host", "127.0.0.1"), "port": int(c.get("port", 6379)), "db": int(c.get("db", 0))}


def r():
    global _r
    if _r is None:
        with _r_lock:
            if _r is None:
                s = settings()
                _r = redis.Redis(host=s["host"], port=s["port"], db=s["db"], decode_responses=True,
                                 socket_timeout=15, socket_connect_timeout=3, health_check_interval=30)
    return _r


def ok():
    try:
        return bool(r().ping())
    except redis.RedisError:
        return False


class RedisDown(RuntimeError):
    pass


class Cancelled(Exception):
    """You cancelled the task (or stopped its run)."""


class Interrupted(Exception):
    """The worker is shutting down (server stopped / new version): the task goes back in the queue."""


class NeedsPermission(Exception):
    """The task needs an approval that you haven't given (or that no longer matches)."""


def _need():
    if not ok():
        raise RedisDown("Redis is not running, so background work can't start. The server starts it "
                        "automatically; see Live for details.")


# ---------------- live event feed ----------------
def emit(kind, text, **data):
    """One line on the live feed (the Live screen, `python worker.py --watch`). Never raises."""
    try:
        ev = {"id": r().incr(P + "ev:seq"), "t": time.strftime("%H:%M:%S"), "kind": kind,
              "text": str(text)[:500], **{k: v for k, v in data.items() if v is not None}}
        s = json.dumps(ev, ensure_ascii=False, default=str)
        p = r().pipeline()
        p.lpush(P + "ev:list", s)
        p.ltrim(P + "ev:list", 0, 1999)
        p.publish(P + "ev", s)
        p.execute()
        return ev
    except redis.RedisError:
        return None


def events_after(after=0, limit=300):
    try:
        raw = r().lrange(P + "ev:list", 0, limit - 1)
    except redis.RedisError:
        return []
    out = []
    for s in raw:
        try:
            e = json.loads(s)
        except ValueError:
            continue
        if e.get("id", 0) <= after:
            break
        out.append(e)
    return out[::-1]


# ---------------- tasks ----------------
def enqueue(kind, label, payload=None, ref=None, run_id=None, parent_id=None, urgent=False):
    """Record the task in MySQL and put it in its pool's queue. Returns the task id."""
    _need()
    pool = KINDS[kind][0]
    tid = db.task_create(kind, pool, label, payload, ref, run_id, parent_id)
    q = P + f"q:{pool}"
    (r().rpush if urgent else r().lpush)(q, tid)          # workers take from the right end
    emit("queued", label, task=tid, pool=pool, task_kind=kind, run=run_id, ref=ref)
    return tid


def cancel_task(tid, why="Cancelled by you"):
    t = db.task_get(tid)
    if not t or t["state"] not in db.TASK_OPEN:
        return False
    if t["state"] == "queued":
        db.task_update(tid, state="cancelled", finished=db.now(), error=why)
        try:
            r().lrem(P + f"q:{t['pool']}", 0, tid)
        except redis.RedisError:
            pass
    else:                                       # running: the worker stops at its next safe point
        r().set(P + f"cancel:{tid}", 1, ex=3600)
    emit("cancel", f"{why}: {t['label']}", task=tid, pool=t["pool"])
    return True


def cancel_run_tasks(run_id, why="Run stopped by you"):
    n = 0
    for t in db.tasks(run_id=run_id, states=db.TASK_OPEN, limit=2000):
        n += cancel_task(t["id"], why)
    return n


def requeue(task, front=True):
    db.task_update(task["id"], state="queued", worker=None)
    q = P + f"q:{task['pool']}"
    (r().rpush if front else r().lpush)(q, task["id"])


def _alive_on(worker, tid):
    """True if that worker is alive and busy with this task right now."""
    if not worker:
        return False
    h = r().hgetall(P + f"w:{worker}")
    return bool(h) and str(h.get("task")) == str(tid)


def rebuild_queues(log=print):
    """After a restart: make Redis match MySQL. Tasks that were running when their worker stopped are
    re-queued if that is safe; an interrupted form submit or email send is never repeated. Tasks a
    live worker is still running (e.g. one you started yourself) are left alone."""
    rr = r()
    for pool in POOLS:
        rr.delete(P + f"q:{pool}")
    alive = {w["name"] for w in workers()}
    for k in rr.scan_iter(P + "p:*"):
        if k[len(P) + 2:] not in alive:
            rr.delete(k)
    n = 0
    for t in db.q("SELECT id, kind, pool, state, ref, attempts, worker FROM tasks "
                  "WHERE state IN ('queued','running') ORDER BY id"):
        if t["state"] == "running":
            if _alive_on(t["worker"], t["id"]):
                continue
            if not KINDS.get(t["kind"], ("", "", False))[2]:
                db.task_update(t["id"], state="failed", finished=db.now(),
                               error="Interrupted (the server or a worker stopped). Not repeated "
                                     "automatically: check the result, then retry from the app.")
                _interrupted_side_effects(t)
                continue
            if t["attempts"] >= 3:
                db.task_update(t["id"], state="failed", finished=db.now(), error="Interrupted 3 times")
                continue
            db.task_update(t["id"], state="queued", worker=None)
        rr.lpush(P + f"q:{t['pool']}", t["id"])
        n += 1
    if n:
        log(f"Re-queued {n} unfinished task(s)")
    return n


def reap_orphans(grace=90):
    """Tasks marked running whose worker vanished (crashed or killed): re-queue them if that is safe,
    otherwise mark them failed so you can check and retry. The server calls this every 30 s."""
    n = 0
    for t in db.q("SELECT id, kind, pool, state, ref, attempts, worker, "
                  "TIMESTAMPDIFF(SECOND, started, %s) AS age FROM tasks WHERE state='running'", (db.now(),)):
        if t["age"] is not None and t["age"] < grace:
            continue
        if _alive_on(t["worker"], t["id"]):
            continue                                        # its worker is alive and on it
        if t["worker"]:
            r().lrem(P + f"p:{t['worker']}", 0, t["id"])
        if not KINDS.get(t["kind"], ("", "", False))[2]:
            db.task_update(t["id"], state="failed", finished=db.now(),
                           error="Its worker stopped unexpectedly. Not repeated automatically: check the "
                                 "result, then retry from the app.")
            _interrupted_side_effects(t)
        elif t["attempts"] >= 3:
            db.task_update(t["id"], state="failed", finished=db.now(), error="Its worker stopped 3 times")
        else:
            requeue(t)
        emit("error", f"Worker {t['worker'] or '?'} disappeared during task #{t['id']}: "
                      f"{'re-queued' if KINDS.get(t['kind'], ('', '', False))[2] else 'marked failed'}",
             task=t["id"], pool=t["pool"])
        n += 1
    return n


def _interrupted_side_effects(t):
    """Leave the application / email in a state that tells you what happened."""
    try:
        if t["kind"] == "apply" and t.get("ref"):
            a = db.app_get(int(t["ref"]))
            if a and a["state"] in ("filling", "submitting"):
                msg = ("Interrupted while submitting: check with the company whether it arrived "
                       "before retrying." if a["state"] == "submitting" else "Interrupted while filling.")
                db.app_update(a["id"], state="needs_you" if a["state"] == "submitting" else "failed",
                              error=msg, finished=db.now())
                db.app_trace(a["id"], {"t": str(db.now()), "step": "interrupted", "text": msg})
        if t["kind"] == "send_email" and t.get("ref"):
            e = db.email_get(int(t["ref"]))
            if e and e["state"] in ("sending", "approved"):
                msg = "Interrupted while sending: check your Sent folder before approving it again."
                db.email_update(e["id"], state="failed", error=msg)
                if e.get("app_id"):
                    db.app_update(e["app_id"], state="needs_you", error=msg, finished=db.now())
                    db.app_trace(e["app_id"], {"t": str(db.now()), "step": "interrupted", "text": msg})
    except Exception:  # noqa: BLE001
        pass


# ---------------- runs: fan-out / fan-in counters ----------------
def run_key(run_id):
    return P + f"run:{run_id}"


def run_init(run_id, **fields):
    r().hset(run_key(run_id), mapping={"pending_search": 0, "pending_analyze": 0, "pending_tailor": 0,
                                       **{k: v for k, v in fields.items()}})
    r().expire(run_key(run_id), 7 * 86400)


def run_incr(run_id, field, n=1):
    return r().hincrby(run_key(run_id), field, n)


def run_get(run_id):
    h = r().hgetall(run_key(run_id))
    return {k: (int(v) if str(v).lstrip("-").isdigit() else v) for k, v in h.items()}


def run_once(run_id, flag):
    """True for exactly one caller: used so a stage starts once even with many parallel workers."""
    return bool(r().hsetnx(run_key(run_id), flag, 1))


def run_done(run_id, stage, tid):
    """Count a finished task of a stage exactly once (a re-run after a crash doesn't count twice).
    Returns the stage's remaining count."""
    if r().sadd(run_key(run_id) + f":done_{stage}", tid):
        r().expire(run_key(run_id) + f":done_{stage}", 7 * 86400)
        return r().hincrby(run_key(run_id), f"pending_{stage}", -1)
    return int(r().hget(run_key(run_id), f"pending_{stage}") or 0)


def run_take_slot(run_id, cap):
    """One of the run's 'analyse' slots (max new jobs analysed per run)."""
    n = r().hincrby(run_key(run_id), "analyse_slots", 1)
    if n > cap:
        r().hincrby(run_key(run_id), "analyse_slots", -1)
        return False
    return True


def stop_run(run_id):
    r().set(P + f"stop:run:{run_id}", 1, ex=7 * 86400)


def run_stopped(run_id):
    try:
        return bool(run_id) and bool(r().exists(P + f"stop:run:{run_id}"))
    except redis.RedisError:
        return False


# ---------------- pause / hold / workers ----------------
def set_paused(on, pool=None):
    key = P + ("paused" if not pool else f"paused:{pool}")
    (r().set(key, 1) if on else r().delete(key))
    emit("control", ("Paused" if on else "Resumed") + (f" {POOLS.get(pool, pool)}" if pool else " all background work"))


def paused(pool=None):
    try:
        return bool(r().exists(P + "paused")) or bool(pool and r().exists(P + f"paused:{pool}"))
    except redis.RedisError:
        return True


def hold(pool, on, why=""):
    """Like pause, but set by JobBot itself (e.g. the GPU is busy training jobbot-mini)."""
    key = P + f"hold:{pool}"
    (r().set(key, why or 1, ex=6 * 3600) if on else r().delete(key))


def held(pool):
    try:
        return r().get(P + f"hold:{pool}")
    except redis.RedisError:
        return None


def generation():
    try:
        return r().get(P + "gen")
    except redis.RedisError:
        return None


def new_generation():
    import uuid
    g = uuid.uuid4().hex[:8]
    r().set(P + "gen", g)
    return g


def server_beat():
    try:
        r().set(P + "server", os.getpid(), ex=45)
    except redis.RedisError:
        pass


def server_alive():
    try:
        return bool(r().exists(P + "server"))
    except redis.RedisError:
        return False


def workers():
    out = []
    try:
        for k in r().scan_iter(P + "w:*"):
            h = r().hgetall(k)
            if h:
                h["name"] = k[len(P) + 2:]
                out.append(h)
    except redis.RedisError:
        return []
    return sorted(out, key=lambda w: (list(POOLS).index(w.get("pool", "net")) if w.get("pool") in POOLS else 9,
                                      w["name"]))


def queue_lengths():
    try:
        p = r().pipeline()
        for pool in POOLS:
            p.llen(P + f"q:{pool}")
        return dict(zip(POOLS, p.execute()))
    except redis.RedisError:
        return {}


def snapshot(after=0):
    """Everything the Live screen shows that lives in Redis."""
    up = ok()
    if not up:
        return {"redis": False, "workers": [], "queues": {}, "events": [], "paused": False}
    return {"redis": True, "paused": bool(r().exists(P + "paused")),
            "paused_pools": [p for p in POOLS if r().exists(P + f"paused:{p}")],
            "held": {p: held(p) for p in POOLS if held(p)},
            "workers": workers(), "queues": queue_lengths(), "events": events_after(after),
            "generation": generation()}
