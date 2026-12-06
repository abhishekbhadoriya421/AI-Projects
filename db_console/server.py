"""DB Console: browse and query the JobBot MySQL database from your phone over Tailscale.

    python server.py

Only Tailscale devices (100.64.0.0/10) and this laptop can reach it, and every request needs
the access token. It uses the database login from ../job_bot/data/db.json (read only; that
project's files are never changed). Every SQL statement you run is recorded in data/query_log.jsonl.
"""
import ipaddress
import json
import re
import secrets
import shutil
import socket
import subprocess
import sys
from datetime import date, datetime, time as dtime, timedelta
from decimal import Decimal
from pathlib import Path

import pymysql
import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

ROOT = Path(__file__).parent
DATA = ROOT / "data"
if sys.stdout is None:  # started with pythonw (no console): log to a file instead
    DATA.mkdir(exist_ok=True)
    sys.stdout = sys.stderr = open(DATA / "server.log", "a", encoding="utf-8", buffering=1)
CONFIG = ROOT / "config.json"
QUERY_LOG = DATA / "query_log.jsonl"
DEFAULTS = {
    "db_file": str((ROOT.parent / "job_bot" / "data" / "db.json").resolve()),
    "host": "0.0.0.0",
    "port": 8100,
    "allow_lan": False,      # true = devices on your home Wi-Fi may connect too (still need the token)
    "max_rows": 1000,        # most rows a query returns to the phone
    "query_timeout_s": 20,   # SELECTs running longer than this are stopped
}
TAILSCALE_NETS = [ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48")]
LAN_NETS = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]
READ_WORDS = ("select", "show", "describe", "desc", "explain")
WRITE_HINT = re.compile(r"\b(insert|update|delete|replace|drop|alter|create|truncate|rename|grant|"
                        r"revoke|lock|call|load|handler|set)\b", re.I)


# ---------------- settings ----------------
def load_config():
    DATA.mkdir(exist_ok=True)
    cfg = dict(DEFAULTS)
    if CONFIG.exists():
        cfg |= json.loads(CONFIG.read_text(encoding="utf-8"))
    if not cfg.get("token"):
        cfg["token"] = secrets.token_urlsafe(24)
    CONFIG.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    return cfg


CFG = load_config()


def db_settings():
    p = Path(CFG["db_file"])
    if not p.exists():
        raise HTTPException(500, f"Database login not found: {p}. Set db_file in config.json.")
    return json.loads(p.read_text(encoding="utf-8"))


def connect():
    s = db_settings()
    host = s.get("host", "127.0.0.1")
    if host == "localhost":   # Windows tries IPv6 (::1) first; MySQL listens on IPv4 -> 2 s delay
        host = "127.0.0.1"
    try:
        return pymysql.connect(host=host, port=int(s.get("port", 3306)),
                               user=s["user"], password=s.get("password", ""),
                               database=s.get("database"), charset="utf8mb4", autocommit=True,
                               connect_timeout=5)
    except pymysql.Error as e:
        raise HTTPException(502, f"Cannot reach MySQL: {e}") from e


def clean(v, cut=None):
    """Make a MySQL value JSON-safe; optionally shorten long text for list views."""
    if v is None or isinstance(v, (int, float, bool)):
        return v
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(v, (date, dtime, timedelta)):
        return str(v)
    if isinstance(v, (bytes, bytearray)):
        try:
            v = v.decode("utf-8")
        except UnicodeDecodeError:
            return f"<{len(v)} bytes>"
    v = str(v)
    return v[:cut] + "…" if cut and len(v) > cut else v


def run(sql, args=None, cut=None, limit=None):
    c = connect()
    try:
        with c.cursor() as cur:
            cur.execute(sql, args)
            cols = [d[0] for d in cur.description] if cur.description else []
            rows = cur.fetchmany(limit) if limit else cur.fetchall()
            more = bool(limit and cur.fetchone())
            return cols, [[clean(v, cut) for v in r] for r in rows], more, cur.rowcount
    finally:
        c.close()


def dicts(sql, args=None, cut=None):
    cols, rows, _, _ = run(sql, args, cut)
    return [dict(zip(cols, r)) for r in rows]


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


app = FastAPI(title="DB Console", docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def only_tailscale(request: Request, call_next):
    host = request.client.host if request.client else ""
    if not allowed_ip(host):
        return JSONResponse({"detail": "Only Tailscale devices can use this console."}, 403)
    resp = await call_next(request)
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


STATIC = ROOT / "static"


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


# installable app (PWA): manifest, service worker (must be served from the root) and icons
@app.get("/manifest.webmanifest")
def manifest():
    return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json")


@app.get("/sw.js")
def service_worker():
    return FileResponse(STATIC / "sw.js", media_type="text/javascript",
                        headers={"Service-Worker-Allowed": "/"})


@app.get("/icons/{name}")
def icon(name: str):
    p = (STATIC / "icons" / name).resolve()
    if p.parent != (STATIC / "icons").resolve() or not p.is_file():
        raise HTTPException(404)
    return FileResponse(p)


# ---------------- API ----------------
def table_names():
    return [r[0] for r in run("SHOW TABLES")[1]]


def check_table(name):
    if name not in table_names():
        raise HTTPException(404, f"No table named {name}")
    return name


@app.get("/api/info", dependencies=[Depends(auth)])
def info():
    s = db_settings()
    ver = run("SELECT VERSION()")[1][0][0]
    return {"database": s.get("database"), "server": f"{s.get('host')}:{s.get('port')}",
            "user": s.get("user"), "mysql": ver, "max_rows": CFG["max_rows"]}


@app.get("/api/tables", dependencies=[Depends(auth)])
def tables():
    names = table_names()
    if not names:
        return []
    counts = " UNION ALL ".join(f"SELECT '{t}', COUNT(*) FROM `{t}`" for t in names)
    return [{"name": t, "rows": n} for t, n in run(counts)[1]]


def table_meta(name):
    cols = dicts(f"SHOW COLUMNS FROM `{name}`")
    pk = [c["Field"] for c in cols if c["Key"] == "PRI"]
    return cols, (pk[0] if len(pk) == 1 else None)


@app.get("/api/tables/{name}", dependencies=[Depends(auth)])
def browse(name: str, page: int = 1, size: int = 25, sort: str = "", dir: str = "desc", q: str = ""):
    check_table(name)
    cols, pk = table_meta(name)
    names = [c["Field"] for c in cols]
    size = max(1, min(size, 200))
    page = max(1, page)
    sort = sort if sort in names else (pk or names[0])
    order = "ASC" if dir.lower() == "asc" else "DESC"
    where, args = "", []
    if q.strip():
        where = "WHERE CONCAT_WS(' ', " + ", ".join(f"`{c}`" for c in names) + ") LIKE %s"
        args.append(f"%{q.strip()}%")
    total = run(f"SELECT COUNT(*) FROM `{name}` {where}", args)[1][0][0]
    _, rows, _, _ = run(f"SELECT * FROM `{name}` {where} ORDER BY `{sort}` {order} LIMIT %s OFFSET %s",
                        [*args, size, (page - 1) * size], cut=120)
    return {"columns": names, "types": [c["Type"] for c in cols], "pk": pk, "rows": rows,
            "total": total, "page": page, "size": size, "sort": sort, "dir": order.lower()}


@app.get("/api/tables/{name}/row", dependencies=[Depends(auth)])
def row(name: str, pk: str):
    check_table(name)
    _, key = table_meta(name)
    if not key:
        raise HTTPException(400, "This table has no single primary key.")
    found = dicts(f"SELECT * FROM `{name}` WHERE `{key}`=%s", (pk,))
    if not found:
        raise HTTPException(404, "Row not found")
    return found[0]


@app.get("/api/tables/{name}/schema", dependencies=[Depends(auth)])
def schema(name: str):
    check_table(name)
    return {"columns": dicts(f"SHOW COLUMNS FROM `{name}`"),
            "create": run(f"SHOW CREATE TABLE `{name}`")[1][0][1]}


def strip_comments(sql):
    sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.S)
    sql = re.sub(r"(--\s|#)[^\n]*", " ", sql)
    return sql.strip().rstrip(";").strip()


def is_read(sql):
    first = (sql.split(None, 1) or [""])[0].lower()
    if first in READ_WORDS:
        return True
    return first == "with" and not WRITE_HINT.search(sql)


class QueryIn(BaseModel):
    sql: str
    confirm: bool = False


def record(request, sql, ok, kind, rows=None, ms=0, error=None):
    entry = {"ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
             "ip": request.client.host if request.client else "", "kind": kind, "sql": sql[:5000],
             "ok": ok, "rows": rows, "ms": ms, "error": error}
    with QUERY_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


@app.post("/api/query", dependencies=[Depends(auth)])
def query(body: QueryIn, request: Request):
    sql = strip_comments(body.sql)
    if not sql:
        raise HTTPException(400, "Type a SQL statement first.")
    # several statements in one go are rejected by MySQL itself (multi-statements are off)
    read = is_read(sql)
    if not read and not body.confirm:
        return JSONResponse({"needs_confirm": True,
                             "detail": "This statement can change data. Confirm to run it."}, 409)
    started = datetime.now()
    c = connect()
    try:
        with c.cursor() as cur:
            if read:
                # read statements run in a read-only transaction: they cannot change anything
                cur.execute(f"SET SESSION max_execution_time={int(CFG['query_timeout_s']) * 1000}")
                cur.execute("START TRANSACTION READ ONLY")
            cur.execute(body.sql.strip().rstrip(";"))
            cols = [d[0] for d in cur.description] if cur.description else []
            limit = int(CFG["max_rows"])
            rows = [[clean(v) for v in r] for r in cur.fetchmany(limit)] if cols else []
            more = bool(cols and cur.fetchone())
            affected = cur.rowcount
            if read:
                cur.execute("COMMIT")
    except pymysql.Error as e:
        ms = int((datetime.now() - started).total_seconds() * 1000)
        msg = e.args[1] if len(e.args) > 1 else str(e)
        record(request, body.sql, False, "read" if read else "write", ms=ms, error=str(msg))
        raise HTTPException(400, f"MySQL error {e.args[0]}: {msg}") from e
    finally:
        c.close()
    ms = int((datetime.now() - started).total_seconds() * 1000)
    record(request, body.sql, True, "read" if read else "write", len(rows) if cols else affected, ms)
    return {"columns": cols, "rows": rows, "truncated": more, "affected": None if cols else affected,
            "ms": ms, "kind": "read" if read else "write"}


@app.get("/api/history", dependencies=[Depends(auth)])
def history(limit: int = 100):
    if not QUERY_LOG.exists():
        return []
    lines = QUERY_LOG.read_text(encoding="utf-8").splitlines()[-limit:]
    return [json.loads(x) for x in reversed(lines) if x.strip()]


def safe(fn, default):
    try:
        return fn()
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001  (a JobBot table may not exist yet)
        return default


@app.get("/api/activity", dependencies=[Depends(auth)])
def activity():
    """What JobBot has been doing: queue, job statuses, runs, recent events and log lines."""
    return {
        "jobs": safe(lambda: dicts("SELECT status, COUNT(*) n FROM jobs GROUP BY status ORDER BY n DESC"), []),
        "queue": safe(lambda: dicts(
            "SELECT state, COUNT(*) n FROM applications GROUP BY state ORDER BY n DESC"), []),
        "pending": safe(lambda: dicts(
            "SELECT a.id, a.state, a.mode, a.approved_at, a.error, j.title, j.company "
            "FROM applications a LEFT JOIN jobs j ON j.id=a.job_id "
            "WHERE a.state IN ('queued','filling','review','submit','submitting','needs_you') "
            "ORDER BY a.id DESC LIMIT 30", cut=160), []),
        "runs": safe(lambda: dicts(
            "SELECT id, kind, label, state, started, finished FROM runs ORDER BY id DESC LIMIT 10",
            cut=120), []),
        "events": safe(lambda: dicts(
            "SELECT e.ts, e.event, e.detail, j.title, j.company FROM job_events e "
            "LEFT JOIN jobs j ON j.id=e.job_id ORDER BY e.id DESC LIMIT 40", cut=160), []),
        "logs": safe(lambda: dicts(
            "SELECT ts, run_id, level, message FROM logs ORDER BY id DESC LIMIT 40", cut=240), []),
        "today": safe(lambda: dicts(
            "SELECT (SELECT COUNT(*) FROM jobs WHERE first_seen >= CURDATE()) AS found, "
            "(SELECT COUNT(*) FROM applications WHERE state='submitted' AND finished >= CURDATE()) "
            "AS submitted, (SELECT COUNT(*) FROM job_events WHERE ts >= CURDATE()) AS events")[0], {}),
    }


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
        sys.exit(f"Port {port} is in use: DB Console is probably already running.")
    ts = tailscale_ip()
    print("DB Console")
    print(f"  Laptop : http://127.0.0.1:{port}/?t={CFG['token']}")
    if ts:
        print(f"  Phone  : http://{ts}:{port}/?t={CFG['token']}   (Tailscale must be on on the phone)")
    else:
        print("  Tailscale not found: install it and sign in to reach this from your phone.")
    print(f"  App    : https://abhisek.taila8570e.ts.net:8443/?t={CFG['token']}   (installable)")
    print("  Open the link once; the phone remembers the token. Ctrl+C to stop.")
    uvicorn.run(app, host=CFG["host"], port=port, log_level="warning")
