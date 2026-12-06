"""MySQL storage: jobs, job history, runs, logs, applications, feedback, lessons,
skill reports and training runs.

One-time setup (creates database `jobbot` and a MySQL user `jobbot` that can only use it):
    python setup_db.py          (or from the app: it asks for your MySQL root password once)
The root password is used once and never saved. data/db.json keeps the jobbot user's login.
"""
import json
import secrets
import threading
from datetime import datetime, timedelta
from pathlib import Path

import pymysql
from pymysql.cursors import DictCursor

ROOT = Path(__file__).parent
DB_FILE = ROOT / "data" / "db.json"
JSON_COLS = {"analysis", "stats", "digest", "filled", "missing", "job", "skills", "plan", "metrics"}

JOB_STATUSES = ["scored", "ready", "applied", "interview", "offer", "rejected", "skipped"]
APP_ACTIVE = ("queued", "filling", "review", "submit", "submitting")


class NotConfigured(Exception):
    pass


SCHEMA = [
    """CREATE TABLE IF NOT EXISTS jobs (
        id CHAR(10) PRIMARY KEY,
        url VARCHAR(2000) NOT NULL,
        source VARCHAR(40), title VARCHAR(300), company VARCHAR(200), location VARCHAR(200),
        description MEDIUMTEXT, posted VARCHAR(40),
        status VARCHAR(20) NOT NULL DEFAULT 'scored',
        score TINYINT NULL, verdict VARCHAR(10), shortlist_chance TINYINT NULL,
        prescreen_score TINYINT NULL, years_required DECIMAL(4,1) NULL,
        summary TEXT, analysis JSON NULL, folder VARCHAR(500), note TEXT,
        run_id INT NULL, first_seen DATETIME, last_seen DATETIME, updated_at DATETIME,
        INDEX (status), INDEX (first_seen)
    ) CHARACTER SET utf8mb4""",
    """CREATE TABLE IF NOT EXISTS job_events (
        id BIGINT AUTO_INCREMENT PRIMARY KEY,
        job_id CHAR(10) NOT NULL, ts DATETIME NOT NULL, event VARCHAR(40) NOT NULL, detail TEXT,
        INDEX (job_id)
    ) CHARACTER SET utf8mb4""",
    """CREATE TABLE IF NOT EXISTS runs (
        id INT AUTO_INCREMENT PRIMARY KEY,
        kind VARCHAR(20), label VARCHAR(250), state VARCHAR(20),
        started DATETIME, finished DATETIME NULL, stats JSON NULL, digest JSON NULL,
        seen TINYINT NOT NULL DEFAULT 0, INDEX (started)
    ) CHARACTER SET utf8mb4""",
    """CREATE TABLE IF NOT EXISTS logs (
        id BIGINT AUTO_INCREMENT PRIMARY KEY,
        ts DATETIME NOT NULL, run_id INT NULL, level VARCHAR(10) NOT NULL DEFAULT 'info',
        message TEXT, INDEX (run_id), INDEX (ts)
    ) CHARACTER SET utf8mb4""",
    """CREATE TABLE IF NOT EXISTS applications (
        id INT AUTO_INCREMENT PRIMARY KEY,
        job_id CHAR(10) NOT NULL, state VARCHAR(20) NOT NULL, mode VARCHAR(10) NOT NULL,
        approved_at DATETIME NOT NULL, started DATETIME NULL, finished DATETIME NULL,
        ats VARCHAR(30), apply_url VARCHAR(2000), filled JSON NULL, missing JSON NULL,
        screenshot VARCHAR(500), error TEXT, INDEX (state), INDEX (job_id)
    ) CHARACTER SET utf8mb4""",
    """CREATE TABLE IF NOT EXISTS feedback (
        id CHAR(8) PRIMARY KEY, ts DATETIME, kind VARCHAR(20), rating VARCHAR(20),
        comment TEXT, job JSON NULL, before_text MEDIUMTEXT, after_text MEDIUMTEXT,
        analyzed TINYINT NOT NULL DEFAULT 0
    ) CHARACTER SET utf8mb4""",
    """CREATE TABLE IF NOT EXISTS lessons (
        id CHAR(8) PRIMARY KEY, kind VARCHAR(20), text TEXT, why TEXT, status VARCHAR(20),
        created DATETIME, decided DATETIME NULL, source VARCHAR(120)
    ) CHARACTER SET utf8mb4""",
    """CREATE TABLE IF NOT EXISTS skill_reports (
        id INT AUTO_INCREMENT PRIMARY KEY, created DATETIME, days INT, jobs INT,
        skills JSON NULL, plan JSON NULL
    ) CHARACTER SET utf8mb4""",
    """CREATE TABLE IF NOT EXISTS train_runs (
        id INT AUTO_INCREMENT PRIMARY KEY, started DATETIME, finished DATETIME NULL,
        state VARCHAR(20), base VARCHAR(200), model VARCHAR(100), examples INT,
        metrics JSON NULL
    ) CHARACTER SET utf8mb4""",
]


def now():
    return datetime.now().replace(microsecond=0)


# ---------------- connection ----------------
def configured():
    return DB_FILE.exists()


def _settings():
    if not DB_FILE.exists():
        raise NotConfigured("Database not set up yet. Open the app (it asks once for your MySQL "
                            "root password) or run: python setup_db.py")
    return json.loads(DB_FILE.read_text(encoding="utf-8"))


def connect(**s):
    return pymysql.connect(host=s.get("host", "127.0.0.1"), port=int(s.get("port", 3306)),
                           user=s["user"], password=s.get("password", ""),
                           database=s.get("database"), charset="utf8mb4",
                           cursorclass=DictCursor, autocommit=True, connect_timeout=5)


_local = threading.local()


def conn():
    c = getattr(_local, "c", None)
    if c is not None:
        try:
            c.ping(reconnect=True)
            return c
        except pymysql.Error:
            _local.c = None
    _local.c = connect(**_settings())
    return _local.c


def _decode(row):
    if row:
        for k in JSON_COLS & row.keys():
            if isinstance(row[k], (str, bytes)):
                try:
                    row[k] = json.loads(row[k])
                except ValueError:
                    pass
        for k, v in row.items():
            if isinstance(v, datetime):
                row[k] = v.strftime("%Y-%m-%d %H:%M:%S")
            elif k in ("years_required",) and v is not None:
                row[k] = float(v)
    return row


def q(sql, args=None):
    with conn().cursor() as cur:
        cur.execute(sql, args)
        return [_decode(r) for r in cur.fetchall()]


def q1(sql, args=None):
    rows = q(sql, args)
    return rows[0] if rows else None


def x(sql, args=None):
    with conn().cursor() as cur:
        cur.execute(sql, args)
        return cur.lastrowid or cur.rowcount


def _j(v):
    return None if v is None else json.dumps(v, ensure_ascii=False)


# ---------------- setup ----------------
def setup(admin_user, admin_password, host="127.0.0.1", port=3306, database="jobbot"):
    """Create the database + a dedicated user, save its login, create tables, import old data."""
    admin = connect(host=host, port=port, user=admin_user, password=admin_password)
    pw = secrets.token_urlsafe(18)
    with admin.cursor() as cur:
        cur.execute(f"CREATE DATABASE IF NOT EXISTS `{database}` CHARACTER SET utf8mb4")
        cur.execute("CREATE USER IF NOT EXISTS 'jobbot'@'localhost' IDENTIFIED BY %s", (pw,))
        cur.execute("ALTER USER 'jobbot'@'localhost' IDENTIFIED BY %s", (pw,))
        cur.execute(f"GRANT ALL PRIVILEGES ON `{database}`.* TO 'jobbot'@'localhost'")
    admin.close()
    s = {"host": "localhost" if host in ("127.0.0.1", "localhost") else host, "port": port,
         "user": "jobbot", "password": pw, "database": database}
    connect(**s).close()                      # prove the new login works before saving it
    DB_FILE.parent.mkdir(exist_ok=True)
    DB_FILE.write_text(json.dumps(s, indent=2), encoding="utf-8")
    _local.c = None
    init()
    carried = {}
    if CARRY_FILE.exists() and not q1("SELECT id FROM jobs LIMIT 1"):
        carried = import_all(CARRY_FILE)
        CARRY_FILE.rename(CARRY_FILE.with_name("carry_over.imported.json"))
    out = import_legacy()                     # no-op when the carry-over already filled the tables
    if carried:
        out.update(jobs=carried.get("jobs", 0), feedback=carried.get("feedback", 0),
                   lessons=carried.get("lessons", 0), carried_over=carried)
    return out


def init():
    for stmt in SCHEMA:
        x(stmt)


def status():
    if not configured():
        return {"configured": False, "ok": False}
    try:
        s = _settings()
        counts = {t: q1(f"SELECT COUNT(*) n FROM {t}")["n"]
                  for t in ("jobs", "runs", "logs", "applications", "feedback", "lessons")}
        return {"configured": True, "ok": True, "database": s.get("database"),
                "host": f"{s.get('host')}:{s.get('port')}", "counts": counts}
    except Exception as e:  # noqa: BLE001
        return {"configured": True, "ok": False, "error": str(e)[:300]}


# ---------------- jobs ----------------
JOB_FIELDS = ["url", "source", "title", "company", "location", "description", "posted", "status",
              "score", "verdict", "shortlist_chance", "prescreen_score", "years_required",
              "summary", "analysis", "folder", "note", "run_id"]


def save_job(jid, job, **fields):
    """Insert a job, or update it if it is already stored. Records history events."""
    data = {"url": job.get("url"), "source": job.get("source"), "title": job.get("title"),
            "company": job.get("company"), "location": job.get("location"),
            "description": job.get("description"), "posted": str(job.get("date") or "")[:40]}
    data |= fields
    data = {k: (_j(v) if k == "analysis" else v) for k, v in data.items() if k in JOB_FIELDS}
    old = q1("SELECT status FROM jobs WHERE id=%s", (jid,))
    t = now()
    if old:
        sets = ", ".join(f"{k}=%s" for k in data) + ", last_seen=%s, updated_at=%s"
        x(f"UPDATE jobs SET {sets} WHERE id=%s", (*data.values(), t, t, jid))
    else:
        cols = ", ".join(["id", *data, "first_seen", "last_seen", "updated_at"])
        marks = ", ".join(["%s"] * (len(data) + 4))
        x(f"INSERT INTO jobs ({cols}) VALUES ({marks})", (jid, *data.values(), t, t, t))
        add_event(jid, "found", f"{job.get('source', '')}: {job.get('title', '')} @ {job.get('company', '')}")
    if "status" in fields and (not old or old["status"] != fields["status"]):
        add_event(jid, f"status:{fields['status']}", fields.get("note") or "")
    return jid


def update_job(jid, **fields):
    fields = {k: (_j(v) if k == "analysis" else v) for k, v in fields.items() if k in JOB_FIELDS}
    if not fields:
        return get_job(jid)
    old = q1("SELECT status FROM jobs WHERE id=%s", (jid,))
    if not old:
        return None
    sets = ", ".join(f"{k}=%s" for k in fields)
    x(f"UPDATE jobs SET {sets}, updated_at=%s WHERE id=%s", (*fields.values(), now(), jid))
    if "status" in fields and fields["status"] != old["status"]:
        add_event(jid, f"status:{fields['status']}", fields.get("note") or "")
    return get_job(jid)


def get_job(jid):
    return q1("SELECT * FROM jobs WHERE id=%s", (jid,))


LIST_COLS = ("id, url, source, title, company, location, status, score, verdict, shortlist_chance, "
             "summary, note, folder, first_seen, updated_at, years_required")


def list_jobs(status=None, limit=300):
    if status == "all" or not status:
        return q(f"SELECT {LIST_COLS} FROM jobs ORDER BY updated_at DESC LIMIT %s", (limit,))
    return q(f"SELECT {LIST_COLS} FROM jobs WHERE status=%s "
             "ORDER BY score DESC, updated_at DESC LIMIT %s", (status, limit))


def known_ids(ids):
    ids = list(ids)
    if not ids:
        return set()
    found = set()
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        rows = q(f"SELECT id FROM jobs WHERE id IN ({', '.join(['%s'] * len(part))})", part)
        found |= {r["id"] for r in rows}
    return found


def touch_jobs(ids):
    ids = list(ids)
    if ids:
        x(f"UPDATE jobs SET last_seen=%s WHERE id IN ({', '.join(['%s'] * len(ids))})",
          (now(), *ids))


def counts():
    rows = q("SELECT status, COUNT(*) n FROM jobs GROUP BY status")
    out = {s: 0 for s in JOB_STATUSES}
    out |= {r["status"]: r["n"] for r in rows}
    return out


def jobs_since(days):
    return q("SELECT id, title, company, score, shortlist_chance, analysis, status FROM jobs "
             "WHERE first_seen >= %s AND analysis IS NOT NULL",
             (now() - timedelta(days=days),))


def add_event(jid, event, detail=""):
    x("INSERT INTO job_events (job_id, ts, event, detail) VALUES (%s,%s,%s,%s)",
      (jid, now(), event, (detail or "")[:2000]))


def events(jid):
    return q("SELECT ts, event, detail FROM job_events WHERE job_id=%s ORDER BY id", (jid,))


# ---------------- runs & logs ----------------
def run_start(kind, label):
    return x("INSERT INTO runs (kind, label, state, started) VALUES (%s,%s,'running',%s)",
             (kind, label, now()))


def run_finish(run_id, state, stats=None, digest=None):
    x("UPDATE runs SET state=%s, finished=%s, stats=COALESCE(%s, stats), "
      "digest=COALESCE(%s, digest) WHERE id=%s",
      (state, now(), _j(stats), _j(digest), run_id))


def run_digest(run_id, digest):
    x("UPDATE runs SET digest=%s WHERE id=%s", (_j(digest), run_id))


def runs(limit=30):
    return q("SELECT id, kind, label, state, started, finished, stats, digest, seen FROM runs "
             "ORDER BY id DESC LIMIT %s", (limit,))


def last_search_run():
    return q1("SELECT * FROM runs WHERE kind='run' AND digest IS NOT NULL ORDER BY id DESC LIMIT 1")


def unseen_runs():
    return q1("SELECT COUNT(*) n FROM runs WHERE kind='run' AND digest IS NOT NULL AND seen=0")["n"]


def mark_runs_seen():
    x("UPDATE runs SET seen=1 WHERE seen=0")


def log(run_id, message, level="info"):
    x("INSERT INTO logs (ts, run_id, level, message) VALUES (%s,%s,%s,%s)",
      (now(), run_id, level, message[:5000]))


def logs(run_id=None, limit=500):
    if run_id:
        return q("SELECT ts, level, message FROM logs WHERE run_id=%s ORDER BY id LIMIT %s",
                 (run_id, limit))
    return q("SELECT ts, run_id, level, message FROM logs ORDER BY id DESC LIMIT %s", (limit,))


# ---------------- applications ----------------
def app_create(jid, mode):
    return x("INSERT INTO applications (job_id, state, mode, approved_at) VALUES (%s,'queued',%s,%s)",
             (jid, mode, now()))


def app_update(app_id, **f):
    f = {k: (_j(v) if k in ("filled", "missing") else v) for k, v in f.items()}
    sets = ", ".join(f"{k}=%s" for k in f)
    x(f"UPDATE applications SET {sets} WHERE id=%s", (*f.values(), app_id))


def app_get(app_id):
    return q1("SELECT * FROM applications WHERE id=%s", (app_id,))


def app_for_job(jid):
    return q1("SELECT * FROM applications WHERE job_id=%s ORDER BY id DESC LIMIT 1", (jid,))


def apps(states=None, limit=200):
    sql = ("SELECT a.*, j.title, j.company, j.score, j.shortlist_chance FROM applications a "
           "JOIN jobs j ON j.id=a.job_id")
    if states:
        sql += f" WHERE a.state IN ({', '.join(['%s'] * len(states))})"
        return q(sql + " ORDER BY a.id DESC LIMIT %s", (*states, limit))
    return q(sql + " ORDER BY a.id DESC LIMIT %s", (limit,))


def apps_todo():
    return q("SELECT * FROM applications WHERE state IN ('queued','submit') ORDER BY id")


def submitted_today():
    return q1("SELECT COUNT(*) n FROM applications WHERE state='submitted' AND finished >= %s",
              (now().replace(hour=0, minute=0, second=0),))["n"]


# ---------------- feedback & lessons ----------------
def fb_add(item):
    x("INSERT INTO feedback (id, ts, kind, rating, comment, job, before_text, after_text, analyzed) "
      "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,0)",
      (item["id"], item.get("ts") or now(), item["kind"], item["rating"], item["comment"],
       _j(item.get("job") or {}),
       item.get("before"), item.get("after")))


def fb_list():
    rows = q("SELECT * FROM feedback ORDER BY ts, id")
    for r in rows:
        r["before"], r["after"] = r.pop("before_text"), r.pop("after_text")
        r["analyzed"] = bool(r["analyzed"])
    return rows


def fb_mark_analyzed():
    x("UPDATE feedback SET analyzed=1 WHERE analyzed=0")


def lessons():
    return q("SELECT * FROM lessons ORDER BY created, id")


def lesson_add(item):
    x("INSERT INTO lessons (id, kind, text, why, status, created, decided, source) "
      "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
      (item["id"], item["kind"], item["text"], item.get("why", ""), item["status"],
       item.get("created") or now(), item.get("decided"), item.get("source", "")))


def lesson_update(lid, **f):
    if f:
        sets = ", ".join(f"{k}=%s" for k in f)
        x(f"UPDATE lessons SET {sets} WHERE id=%s", (*f.values(), lid))
    return q1("SELECT * FROM lessons WHERE id=%s", (lid,))


# ---------------- skills & training ----------------
def skill_report_save(days, jobs, skills, plan):
    return x("INSERT INTO skill_reports (created, days, jobs, skills, plan) VALUES (%s,%s,%s,%s,%s)",
             (now(), days, jobs, _j(skills), _j(plan)))


def skill_report_latest():
    return q1("SELECT * FROM skill_reports ORDER BY id DESC LIMIT 1")


def train_start(base, model, examples):
    return x("INSERT INTO train_runs (started, state, base, model, examples) "
             "VALUES (%s,'running',%s,%s,%s)", (now(), base, model, examples))


def train_finish(tid, state, metrics=None):
    x("UPDATE train_runs SET state=%s, finished=%s, metrics=%s WHERE id=%s",
      (state, now(), _j(metrics), tid))


def train_runs(limit=10):
    return q("SELECT * FROM train_runs ORDER BY id DESC LIMIT %s", (limit,))


# ---------------- moving everything to another MySQL ----------------
CARRY_FILE = ROOT / "data" / "carry_over.json"
CARRY_TABLES = ["jobs", "job_events", "runs", "logs", "applications", "feedback", "lessons",
                "skill_reports", "train_runs"]


def export_all(path=CARRY_FILE):
    """Every table as JSON. setup() imports this file into a new, empty database."""
    data = {t: q(f"SELECT * FROM `{t}`") for t in CARRY_TABLES}
    Path(path).write_text(json.dumps(data, ensure_ascii=False, default=str), encoding="utf-8")
    return {t: len(v) for t, v in data.items()}


def import_all(path=CARRY_FILE):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    for t in CARRY_TABLES:
        for r in data.get(t, []):
            cols = ", ".join(f"`{c}`" for c in r)
            vals = [_j(v) if isinstance(v, (dict, list)) else v for v in r.values()]
            x(f"INSERT IGNORE INTO `{t}` ({cols}) VALUES ({', '.join(['%s'] * len(r))})", vals)
    return {t: len(data.get(t, [])) for t in CARRY_TABLES}


# ---------------- one-time import of the old CSV / JSON files ----------------
def import_legacy():
    import csv
    import hashlib
    data, out = ROOT / "data", {"jobs": 0, "feedback": 0, "lessons": 0}
    csv_file = ROOT / "applications.csv"
    if csv_file.exists() and not q1("SELECT id FROM jobs LIMIT 1"):
        with csv_file.open(newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                jid = hashlib.sha1(r["url"].encode("utf-8")).hexdigest()[:10]
                info = {}
                folder = Path(r.get("folder") or "")
                if r.get("folder") and (folder / "job.json").exists():
                    info = json.loads((folder / "job.json").read_text(encoding="utf-8"))
                elif (data / "skipped" / f"{jid}.json").exists():
                    info = json.loads((data / "skipped" / f"{jid}.json").read_text(encoding="utf-8"))
                a = info.get("analysis") or {}
                save_job(jid, {**r, "description": info.get("description", ""),
                               "date": info.get("date", "")},
                         status=r["status"], score=int(r["score"]) if r.get("score") else None,
                         verdict=a.get("verdict"), analysis=a or None, summary=a.get("reason"),
                         folder=r.get("folder") or None, note=r.get("note") or "")
                out["jobs"] += 1
    fb_file = data / "feedback.jsonl"
    if fb_file.exists() and not q1("SELECT id FROM feedback LIMIT 1"):
        for line in fb_file.read_text(encoding="utf-8").splitlines():
            if line.strip():
                item = json.loads(line)
                fb_add(item)
                if item.get("analyzed"):
                    x("UPDATE feedback SET analyzed=1 WHERE id=%s", (item["id"],))
                out["feedback"] += 1
    ls_file = data / "lessons.json"
    if ls_file.exists() and not q1("SELECT id FROM lessons LIMIT 1"):
        for item in json.loads(ls_file.read_text(encoding="utf-8")):
            lesson_add(item)
            out["lessons"] += 1
    return out
