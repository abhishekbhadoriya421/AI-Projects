"""Starts what the background work needs: Redis (the queue) and the worker processes.

The server calls these at startup and keeps them running:
  Redis    redis-server on 127.0.0.1:6379, memory only (nothing written to disk, MySQL keeps the
           records), reachable only from this laptop.
  workers  `python worker.py --managed`: one process with a thread per parallel worker
           (config.yaml -> workers: threads). With workers: console: true it opens its own console
           window, so you can watch every step; otherwise it writes to data/logs/worker.log.
"""
import glob
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import jobqueue as jq

ROOT = Path(__file__).parent
LOGS = ROOT / "data" / "logs"
DETACHED, NEW_GROUP, NEW_CONSOLE, NO_WINDOW, BREAKAWAY = 0x8, 0x200, 0x10, 0x08000000, 0x01000000
CLOSED = 0xC000013A                       # exit code when a console window is closed (or Ctrl+C)

_lock = threading.Lock()
_proc = {"p": None, "gen": None, "restarts": []}


def _popen(cmd, flags, **kw):
    """Start a process that keeps running if the server's console closes."""
    try:
        return subprocess.Popen(cmd, creationflags=flags | BREAKAWAY, **kw)
    except OSError:                       # the parent's job object doesn't allow breaking away
        return subprocess.Popen(cmd, creationflags=flags, **kw)


# ---------------- Redis ----------------
def find_redis(cfg):
    c = (cfg.get("redis") or {}).get("server_exe")
    cands = [c] if c else []
    cands.append(shutil.which("redis-server"))
    local = os.environ.get("LOCALAPPDATA", "")
    if local:
        cands += glob.glob(os.path.join(local, "Microsoft", "WinGet", "Packages", "*edis*", "**",
                                        "redis-server.exe"), recursive=True)
    cands += [r"C:\Program Files\Redis\redis-server.exe", r"C:\Program Files\Memurai\memurai.exe"]
    return next((str(p) for p in cands if p and Path(p).exists()), None)


def ensure_redis(cfg, log=print):
    if jq.ok():
        return True
    s = jq.settings()
    if s["host"] not in ("127.0.0.1", "localhost"):
        log(f"Redis at {s['host']}:{s['port']} is not reachable (it isn't on this laptop, so JobBot "
            "can't start it).")
        return False
    exe = find_redis(cfg)
    if not exe:
        log("Redis is not installed. Install it with:  winget install taizod1024.redis-windows-fork   "
            "(or set redis: server_exe in config.yaml)")
        return False
    d = ROOT / "data" / "redis"
    d.mkdir(parents=True, exist_ok=True)
    args = [exe, "--port", str(s["port"]), "--bind", "127.0.0.1", "--protected-mode", "yes",
            "--save", "", "--appendonly", "no", "--logfile", "redis.log", "--maxmemory", "128mb",
            "--maxmemory-policy", "noeviction"]
    _popen(args, DETACHED | NEW_GROUP, cwd=d, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
           stderr=subprocess.DEVNULL, close_fds=True)
    for _ in range(60):
        time.sleep(0.25)
        if jq.ok():
            log(f"Started Redis ({Path(exe).name}, 127.0.0.1:{s['port']}, memory only)")
            return True
    log(f"Redis did not start: see {d / 'redis.log'}")
    return False


# ---------------- workers ----------------
def python_exe():
    exe = Path(sys.executable)
    return str(exe.with_name("python.exe") if exe.name.lower() == "pythonw.exe" else exe)


def start_workers(cfg, gen, log=print, console=None):
    with _lock:
        if console is None:
            console = bool((cfg.get("workers") or {}).get("console", True)) and not _proc.get("window_closed")
        cmd = [python_exe(), str(ROOT / "worker.py"), "--managed", "--gen", gen]
        if console:
            p = _popen(cmd, NEW_CONSOLE, cwd=ROOT)
        else:
            LOGS.mkdir(parents=True, exist_ok=True)
            f = open(LOGS / "worker.log", "a", encoding="utf-8")
            p = _popen(cmd, NO_WINDOW, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT)
        _proc.update(p=p, gen=gen)
        log(f"Started the workers (pid {p.pid}, {'own console window' if console else 'hidden, data/logs/worker.log'})")
        return p


def kill_tree(pid):
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)


def wait_old_workers(gen, log=print, timeout=45):
    """Workers of an older generation finish their current step and exit; stragglers are stopped."""
    t0 = time.time()
    while time.time() - t0 < timeout:
        old = [w for w in jq.workers() if w.get("managed") == "1" and w.get("gen") != gen]
        if not old:
            return 0
        time.sleep(1)
    pids = {int(w["pid"]) for w in jq.workers() if w.get("managed") == "1" and w.get("gen") != gen
            and str(w.get("pid", "")).isdigit()}
    for pid in pids:
        log(f"Old worker (pid {pid}) didn't stop in {timeout}s: ending it")
        kill_tree(pid)
    time.sleep(1)
    for w in jq.workers():
        if w.get("managed") == "1" and w.get("gen") != gen:
            jq.r().delete(jq.P + f"w:{w['name']}")
    return len(pids)


def restart_workers(cfg, log=print):
    """New generation: the running workers finish their step and exit, then fresh ones start."""
    gen = jq.new_generation()
    wait_old_workers(gen, log)
    p = _proc.get("p")
    if p and p.poll() is None:
        kill_tree(p.pid)
    _proc.update(restarts=[], gave_up=False, window_closed=False)
    jq.rebuild_queues(log)
    return start_workers(cfg, gen, log)


def watch_workers(cfg, log=print):
    """Called by the server every few seconds: restarts the worker process if it died (for example
    if its console window was closed)."""
    p = _proc.get("p")
    if not p or p.poll() is None or _proc.get("gen") != jq.generation() or _proc.get("gave_up"):
        return
    if p.returncode in (CLOSED, CLOSED - 2 ** 32):
        # you closed the worker window: keep working, but hidden, instead of popping it up again
        _proc["window_closed"] = True
        msg = ("You closed the workers' window: they keep running in the background (log: data/logs/worker.log). "
               "To see the window again: Live → Workers → Save & restart.")
        log(msg)
        jq.emit("control", msg)
        start_workers(cfg, _proc["gen"], log, console=False)
        return
    now = time.time()
    _proc["restarts"] = [t for t in _proc["restarts"] if now - t < 600]
    if len(_proc["restarts"]) >= 5:
        _proc["gave_up"] = True
        msg = ("The workers stopped 5 times in 10 minutes: not restarting them again. Check "
               f"{LOGS / 'worker.log'} or the worker console, then tap Restart workers on Live.")
        log(msg)
        jq.emit("error", msg)
        return
    _proc["restarts"].append(now)
    log(f"The worker process exited (code {p.returncode}): restarting it")
    jq.emit("error", f"Worker process exited (code {p.returncode}): restarting it")
    start_workers(cfg, _proc["gen"], log)


def worker_process():
    p = _proc.get("p")
    return {"pid": p.pid if p else None, "running": bool(p and p.poll() is None), "gen": _proc.get("gen"),
            "restarts_10min": len([t for t in _proc["restarts"] if time.time() - t < 600]),
            "gave_up": bool(_proc.get("gave_up"))}
