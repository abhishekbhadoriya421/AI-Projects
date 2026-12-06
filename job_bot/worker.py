"""JobBot worker: takes tasks from the Redis queues and runs them, several at the same time.

The server starts this for you (Settings -> Workers decides how many of each kind run in parallel
and whether they get a visible console window). You can also run it yourself:

  python worker.py                       all pools, threads from config.yaml (workers: threads)
  python worker.py --pools ai,net        only some pools
  python worker.py --threads net=6       override parallelism
  python worker.py --watch               read-only console: prints everything JobBot does, live

Every step of every task is written to MySQL (tasks.steps, logs) and published on the live feed.
"""
import argparse
import json
import os
import socket
import sys
import threading
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).parent
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))

import redis  # noqa: E402

import db  # noqa: E402
import jobqueue as jq  # noqa: E402
from jobqueue import P  # noqa: E402

# ---------------- console output ----------------
if sys.stdout is None:            # pythonw (hidden): write to a log file instead
    (ROOT / "data" / "logs").mkdir(parents=True, exist_ok=True)
    _log = ROOT / "data" / "logs" / "worker.log"
    if _log.exists() and _log.stat().st_size > 5_000_000:
        _log.replace(_log.with_suffix(".old.log"))
    sys.stdout = sys.stderr = open(_log, "a", encoding="utf-8", buffering=1)
    COLOR = False
else:
    for _s in (sys.stdout, sys.stderr):
        try:
            _s.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
        except (AttributeError, ValueError):
            pass
    COLOR = sys.stdout.isatty()
    if COLOR:
        os.system("")             # turns on ANSI colours in Windows consoles
MANAGED = False                   # started by the server (set in main())

C = {"net": "36", "ai": "35", "browser": "33", "mail": "32", "err": "31", "ok": "32", "dim": "90",
     "server": "34", "you": "96"}
_print_lock = threading.Lock()


def out(text, color=None):
    line = f"\x1b[{C.get(color, color)}m{text}\x1b[0m" if COLOR and color else text
    with _print_lock:
        print(line, flush=True)


def fmt_event(e):
    pool = e.get("pool") or ("you" if e.get("kind") in ("approval", "control") else "server")
    who = (e.get("worker") or pool)[:10]
    icon = {"queued": "＋", "start": "▶", "step": " ·", "done": "✔", "failed": "✖", "cancel": "■",
            "approval": "🔐", "control": "⏯", "error": "✖", "run": "🔍", "waiting": "⏸"}.get(e.get("kind"), "•")
    color = "err" if e.get("kind") in ("failed", "error") else "ok" if e.get("kind") == "done" else \
        "dim" if e.get("kind") == "queued" else pool
    return f"{e.get('t', '')} {who:<10} {icon} {e.get('text', '')}", color


# ---------------- heartbeats ----------------
class Heartbeat:
    """What this worker thread is doing right now (shown on the Live screen)."""
    all = []

    def __init__(self, name, pool, gen):
        self.key = P + f"w:{name}"
        self.data = {"pool": pool, "pid": os.getpid(), "host": socket.gethostname(), "state": "starting",
                     "task": "", "label": "", "step": "", "since": time.time(), "gen": gen or "",
                     "managed": "1" if MANAGED else "0"}
        Heartbeat.all.append(self)

    def set(self, **f):
        if "state" in f and f["state"] != self.data.get("state"):
            f.setdefault("since", time.time())
        self.data.update({k: ("" if v is None else v) for k, v in f.items()})
        self.push()

    def push(self):
        try:
            p = jq.r().pipeline()
            p.hset(self.key, mapping={**self.data, "beat": time.time()})
            p.expire(self.key, 20)
            p.execute()
        except redis.RedisError:
            pass

    def gone(self):
        try:
            jq.r().delete(self.key)
        except redis.RedisError:
            pass


def beat_loop(stop):
    while not stop.wait(5):
        for hb in Heartbeat.all:
            hb.push()


# ---------------- what a handler gets ----------------
class Ctx:
    def __init__(self, task, worker, hb, stop):
        import main
        self.task, self.id, self.worker, self.hb, self._stop = task, task["id"], worker, hb, stop
        self.run_id = task.get("run_id")
        self.payload = task.get("payload") or {}
        self.pool = task["pool"]
        self.cfg = main.load_cfg()
        self.t0 = time.time()

    def step(self, text, **data):
        """A visible step: stored in tasks.steps (+ logs) and shown live."""
        text = str(text).strip()
        st = {"t": time.strftime("%Y-%m-%d %H:%M:%S"), "s": round(time.time() - self.t0, 1), "text": text[:2000]}
        if data:
            st["data"] = data
        try:
            db.task_step(self.id, st)
            db.log(self.run_id, f"[{self.task['label'][:60]}] {text}")
        except Exception:  # noqa: BLE001 - a logging hiccup must not stop the work
            pass
        self.hb.set(step=text[:200])
        ev = jq.emit("step", text, task=self.id, pool=self.pool, worker=self.worker, run=self.run_id)
        if ev:
            out(*fmt_event(ev))

    log = step

    def check(self):
        """Call between steps: stops here if you cancelled, or if the worker is shutting down."""
        if jq.r().exists(P + f"cancel:{self.id}") or jq.run_stopped(self.run_id):
            raise jq.Cancelled()
        if self._stop.is_set():
            raise jq.Interrupted()


# ---------------- the work loop ----------------
def handlers():
    import apply_bot
    import inbox
    import mailer
    import outreach
    import pipeline
    return {"plan": pipeline.h_plan, "search": pipeline.h_search, "analyze": pipeline.h_analyze,
            "finalize": pipeline.h_finalize, "tailor": pipeline.h_tailor, "tailor_text": pipeline.h_tailor_text,
            "digest": pipeline.h_digest, "skills": pipeline.h_skills, "suggest": pipeline.h_suggest,
            "apply": apply_bot.h_apply, "draft_email": mailer.h_draft, "send_email": mailer.h_send,
            "inbox": inbox.h_inbox, "find_contacts": outreach.h_find_contacts,
            "draft_outreach": outreach.h_draft_outreach}


def recover(name, pool):
    """Tasks this worker had taken when it last died go back to the queue (if safe)."""
    rr = jq.r()
    while True:
        tid = rr.rpop(P + f"p:{name}")
        if not tid:
            return
        t = db.task_get(int(tid))
        if not t or t["state"] not in db.TASK_OPEN:
            continue
        if t["state"] == "running" and not jq.KINDS[t["kind"]][2]:
            db.task_update(t["id"], state="failed", finished=db.now(),
                           error="Interrupted. Not repeated automatically: check the result, then retry.")
            jq._interrupted_side_effects(t)
        else:
            jq.requeue(t)


def run_task(t, name, hb, stop, table):
    tid, label = t["id"], t["label"]
    ctx = Ctx(t, name, hb, stop)
    jq.current.task_id, jq.current.run_id, jq.current.label = tid, t.get("run_id"), label
    jq.current.check = ctx.check                  # AI calls check it every half second while generating
    hb.set(state="busy", task=tid, label=label, step="")
    ev = jq.emit("start", label, task=tid, pool=t["pool"], worker=name, run=t.get("run_id"), task_kind=t["kind"])
    if ev:
        out(*fmt_event(ev))
    try:
        res = table[t["kind"]](ctx)
        db.task_update(tid, state="done", result=res if isinstance(res, dict) else {"result": res},
                       finished=db.now())
        kind, text = "done", f"{label} ({time.time() - ctx.t0:.0f}s)"
        try:
            if jq.r().exists(P + f"cancel:{tid}"):    # be honest: the work was already finished
                text = f"Finished before your cancel reached it (the result is saved): {label}"
        except redis.RedisError:
            pass
    except jq.Cancelled:
        db.task_update(tid, state="cancelled", finished=db.now(), error="Cancelled")
        kind, text = "cancel", f"Cancelled: {label}"
    except jq.Interrupted:
        if jq.KINDS[t["kind"]][2]:
            jq.requeue(t)
            kind, text = "cancel", f"Paused (worker restarting), back in the queue: {label}"
        else:
            db.task_update(tid, state="failed", finished=db.now(), error="Interrupted by a restart")
            jq._interrupted_side_effects(t)
            kind, text = "failed", f"Interrupted: {label}"
    except jq.NeedsPermission as e:
        db.task_update(tid, state="waiting", finished=db.now(), error=str(e)[:2000])
        ctx.step(f"Waiting for your permission: {e}")
        kind, text = "waiting", f"Needs your permission: {label}"
    except Exception as e:  # noqa: BLE001 - every failure is shown in the app
        tb = traceback.format_exc(limit=6)
        db.task_update(tid, state="failed", finished=db.now(), error=f"{type(e).__name__}: {e}"[:2000])
        try:
            db.task_step(tid, {"t": time.strftime("%Y-%m-%d %H:%M:%S"), "text": f"Error: {e}", "data": {"traceback": tb}})
            db.log(t.get("run_id"), f"[{label[:60]}] failed: {e}", "error")
        except Exception:  # noqa: BLE001
            pass
        kind, text = "failed", f"{label}: {type(e).__name__}: {e}"
    finally:
        jq.current.task_id = jq.current.run_id = jq.current.label = jq.current.check = None
        try:
            jq.r().delete(P + f"cancel:{tid}")
        except redis.RedisError:
            pass
    ev = jq.emit(kind, text, task=tid, pool=t["pool"], worker=name, run=t.get("run_id"))
    if ev:
        out(*fmt_event(ev))


def work(pool, name, stop, gen, table):
    hb = Heartbeat(name, pool, gen)
    rr = jq.r()
    try:
        recover(name, pool)
    except Exception as e:  # noqa: BLE001
        out(f"{name}: recovery failed: {e}", "err")
    while not stop.is_set():
        try:
            if jq.paused(pool) or jq.held(pool):
                hb.set(state="held" if jq.held(pool) else "paused", task="", label="",
                       step=jq.held(pool) or "Paused by you")
                stop.wait(2)
                continue
            hb.set(state="idle", task="", label="", step="")
            tid = rr.blmove(P + f"q:{pool}", P + f"p:{name}", 3, "RIGHT", "LEFT")
        except redis.RedisError as e:
            hb.set(state="error", step=f"Redis: {e}"[:200])
            stop.wait(3)
            continue
        if not tid:
            continue
        try:
            if jq.paused(pool) or jq.held(pool):          # you paused while we were waiting: put it back, untouched
                rr.lmove(P + f"p:{name}", P + f"q:{pool}", "LEFT", "RIGHT")
                continue
        except redis.RedisError:
            continue                                      # the reaper re-queues it
        try:
            t = db.task_get(int(tid))
            if not t or not db.task_claim(int(tid), name):
                continue                                  # cancelled meanwhile, or taken by another worker
            t["state"] = "running"
            if jq.run_stopped(t.get("run_id")):
                db.task_update(t["id"], state="cancelled", finished=db.now(), error="Run stopped")
                continue
            run_task(t, name, hb, stop, table)
        except Exception as e:  # noqa: BLE001 - keep the worker alive whatever happens
            out(f"{name}: {e}", "err")
            traceback.print_exc()
            stop.wait(2)
        finally:
            try:
                rr.lrem(P + f"p:{name}", 1, tid)
            except redis.RedisError:
                pass
    hb.gone()


def watchdog(stop, gen, managed):
    """Managed workers (started by the server) stop when the server stops or a new version starts."""
    gone_since = None
    while not stop.wait(5):
        if not managed:
            continue
        g = jq.generation()
        if g and gen and g != gen:
            out("A new version of JobBot started: finishing up and exiting.", "dim")
            stop.set()
        if jq.server_alive():
            gone_since = None
        else:
            gone_since = gone_since or time.time()
            if time.time() - gone_since > 60:
                out("The JobBot server stopped: finishing up and exiting.", "dim")
                stop.set()


def watch():
    """Read-only console: print every event as it happens."""
    rr = jq.r()
    if COLOR:
        os.system("title JobBot - live")
    out("JobBot live feed (Ctrl+C to close). Showing the last 40 events, then everything new.", "dim")
    for e in jq.events_after(0, 40):
        out(*fmt_event(e))
    ps = rr.pubsub(ignore_subscribe_messages=True)
    ps.subscribe(P + "ev")
    for m in ps.listen():
        try:
            out(*fmt_event(json.loads(m["data"])))
        except (ValueError, TypeError):
            pass


def main():
    ap = argparse.ArgumentParser(description="JobBot background worker")
    ap.add_argument("--pools", default=",".join(jq.POOLS))
    ap.add_argument("--threads", default="", help="e.g. net=4,ai=1,browser=2,mail=1")
    ap.add_argument("--gen", default="", help="(set by the server)")
    ap.add_argument("--managed", action="store_true", help="(set by the server) exit when the server stops")
    ap.add_argument("--watch", action="store_true", help="only print the live feed")
    a = ap.parse_args()
    global MANAGED
    MANAGED = a.managed
    if not jq.ok():
        sys.exit(f"Redis is not reachable at {jq.settings()}. Start the JobBot server (it starts Redis), "
                 "or run redis-server.")
    if a.watch:
        try:
            watch()
        except KeyboardInterrupt:
            pass
        return
    import main as bot
    threads = jq.DEFAULT_THREADS | {k: int(v) for k, v in
                                    ((bot.load_cfg().get("workers") or {}).get("threads") or {}).items()}
    for part in filter(None, a.threads.split(",")):
        k, v = part.split("=")
        threads[k.strip()] = int(v)
    pools = [p for p in a.pools.split(",") if p in jq.POOLS and threads.get(p, 0) > 0]
    table = handlers()
    stop = threading.Event()
    if COLOR:
        os.system(f"title JobBot worker - {', '.join(f'{p} x{threads[p]}' for p in pools)}")
    out(f"JobBot worker (pid {os.getpid()}): " + ", ".join(f"{jq.POOLS[p]} x{threads[p]}" for p in pools), "ok")
    ts = []
    tag = "" if a.managed else f"-m{os.getpid()}"      # a worker you start yourself never shares names
    for p in pools:
        for i in range(1, threads[p] + 1):
            t = threading.Thread(target=work, args=(p, f"{p}-{i}{tag}", stop, a.gen, table), daemon=True,
                                 name=f"{p}-{i}")
            t.start()
            ts.append(t)
    threading.Thread(target=beat_loop, args=(stop,), daemon=True).start()
    threading.Thread(target=watchdog, args=(stop, a.gen, a.managed), daemon=True).start()
    try:
        while any(t.is_alive() for t in ts):
            time.sleep(1)
    except KeyboardInterrupt:
        out("Stopping: the current tasks finish or go back in the queue…", "dim")
        stop.set()
        for t in ts:
            t.join(timeout=30)
    out("Worker stopped.", "dim")


if __name__ == "__main__":
    main()
