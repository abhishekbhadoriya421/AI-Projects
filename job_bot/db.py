"""MySQL storage: jobs, job history, runs, logs, applications (with a step-by-step trace),
background tasks, every AI call, your permission decisions, emails, feedback, lessons,
skill reports and training runs.

One-time setup (creates database `jobbot` and a MySQL user `jobbot` that can only use it):
    python setup_db.py          (or from the app: it asks for your MySQL root password once)
The root password is used once and never saved. data/db.json keeps the jobbot user's login, with the
password encrypted with your Windows account (security.py).
"""
import json
import secrets
import threading
from datetime import datetime, timedelta
from pathlib import Path

import pymysql
from pymysql.cursors import DictCursor

import security

ROOT = Path(__file__).parent
DB_FILE = ROOT / "data" / "db.json"
JSON_COLS = {"analysis", "stats", "digest", "filled", "missing", "job", "skills", "plan", "metrics",
             "payload", "result", "steps", "trace", "info", "attachments"}

JOB_STATUSES = ["new", "scored", "ready", "applied", "interview", "offer", "rejected", "skipped"]
APP_ACTIVE = ("queued", "filling", "review", "submit", "submitting", "drafting", "email_review",
              "sending")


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
    # every unit of background work (search one site, analyse one job, fill one form...)
    """CREATE TABLE IF NOT EXISTS tasks (
        id BIGINT AUTO_INCREMENT PRIMARY KEY,
        kind VARCHAR(24) NOT NULL, pool VARCHAR(12) NOT NULL, label VARCHAR(300),
        ref VARCHAR(64) NULL, run_id INT NULL, parent_id BIGINT NULL,
        state VARCHAR(20) NOT NULL, payload JSON NULL, result JSON NULL, steps JSON NULL,
        worker VARCHAR(64) NULL, attempts INT NOT NULL DEFAULT 0, error TEXT NULL,
        created DATETIME, started DATETIME NULL, finished DATETIME NULL,
        INDEX (run_id), INDEX (state), INDEX (kind), INDEX (ref), INDEX (created)
    ) CHARACTER SET utf8mb4""",
    # every prompt sent to Ollama and its answer, with timings
    """CREATE TABLE IF NOT EXISTS llm_calls (
        id BIGINT AUTO_INCREMENT PRIMARY KEY, ts DATETIME, task_id BIGINT NULL, run_id INT NULL,
        purpose VARCHAR(120), model VARCHAR(80), prompt_tokens INT NULL, output_tokens INT NULL,
        seconds DOUBLE NULL, tok_s DOUBLE NULL, system_text MEDIUMTEXT, prompt_text MEDIUMTEXT,
        response_text MEDIUMTEXT, error TEXT NULL, INDEX (task_id), INDEX (ts)
    ) CHARACTER SET utf8mb4""",
    # every permission you gave, refused or took back
    """CREATE TABLE IF NOT EXISTS approvals (
        id BIGINT AUTO_INCREMENT PRIMARY KEY, ts DATETIME, action VARCHAR(30) NOT NULL,
        ref VARCHAR(200) NULL, decision VARCHAR(12) NOT NULL, info JSON NULL,
        content_hash CHAR(64) NULL, via VARCHAR(80) NULL, INDEX (action), INDEX (ts)
    ) CHARACTER SET utf8mb4""",
    # application emails: drafted by the AI, sent only after you approve that exact text
    """CREATE TABLE IF NOT EXISTS emails (
        id INT AUTO_INCREMENT PRIMARY KEY, job_id CHAR(10) NULL, app_id INT NULL,
        to_addr VARCHAR(320), subject VARCHAR(400), body MEDIUMTEXT, attachments JSON NULL,
        state VARCHAR(16) NOT NULL, approval_id BIGINT NULL, approved_hash CHAR(64) NULL,
        message_id VARCHAR(300) NULL, error TEXT NULL, created DATETIME, updated DATETIME,
        sent_at DATETIME NULL, INDEX (state), INDEX (job_id)
    ) CHARACTER SET utf8mb4""",
    # people JobBot may email: HR addresses found for a job, and people you ask for a referral
    """CREATE TABLE IF NOT EXISTS contacts (
        id INT AUTO_INCREMENT PRIMARY KEY, kind VARCHAR(12) NOT NULL,
        job_id CHAR(10) NULL, company VARCHAR(200), domain VARCHAR(200),
        name VARCHAR(200), role VARCHAR(200), email VARCHAR(320), linkedin VARCHAR(500),
        relation VARCHAR(200), source VARCHAR(500), confidence VARCHAR(12),
        status VARCHAR(16) NOT NULL DEFAULT 'new', note TEXT, linkedin_note TEXT,
        email_id INT NULL, do_not_contact TINYINT NOT NULL DEFAULT 0,
        created DATETIME, updated DATETIME, INDEX (job_id), INDEX (kind), INDEX (email)
    ) CHARACTER SET utf8mb4""",
    # job emails read from your inbox (job alerts, recruiter mails, replies, rejections, interviews)
    """CREATE TABLE IF NOT EXISTS inbox_mails (
        id BIGINT AUTO_INCREMENT PRIMARY KEY, msg_hash CHAR(40) NOT NULL UNIQUE,
        message_id VARCHAR(400), ts DATETIME NULL, fetched DATETIME,
        from_addr VARCHAR(320), from_name VARCHAR(200), subject VARCHAR(500),
        kind VARCHAR(16) NOT NULL, state VARCHAR(12) NOT NULL DEFAULT 'new',
        snippet TEXT, body MEDIUMTEXT, job_id CHAR(10) NULL, email_id INT NULL,
        jobs_found INT NOT NULL DEFAULT 0, INDEX (kind), INDEX (ts), INDEX (state)
    ) CHARACTER SET utf8mb4""",
]

# columns added after the first version (MySQL has no ADD COLUMN IF NOT EXISTS)
MIGRATIONS = [
    ("jobs", "apply_method", "VARCHAR(10) NULL"),
    ("jobs", "apply_target", "VARCHAR(500) NULL"),
    ("jobs", "next_action", "VARCHAR(300) NULL"),
    ("applications", "method", "VARCHAR(10) NOT NULL DEFAULT 'form'"),
    ("applications", "approval_id", "BIGINT NULL"),
    ("applications", "email_id", "INT NULL"),
    ("applications", "trace", "JSON NULL"),
    ("emails", "kind", "VARCHAR(12) NOT NULL DEFAULT 'application'"),
    ("emails", "in_reply_to", "VARCHAR(400) NULL"),
    ("emails", "contact_id", "INT NULL"),
    ("emails", "inbox_id", "BIGINT NULL"),
]


def now():
    return datetime.now().replace(microsecond=0)


# ---------------- connection ----------------
def configured():
    return DB_FILE.exists()


def _save_settings(s):
    security.write_atomic(DB_FILE, json.dumps(s | {"password": security.protect(s.get("password") or "")},
                                              indent=2))


def _settings():
    if not DB_FILE.exists():
        raise NotConfigured("Database not set up yet. Open the app (it asks once for your MySQL "
                            "root password) or run: python setup_db.py")
    s = json.loads(DB_FILE.read_text(encoding="utf-8"))
    stored = s.get("password") or ""
    try:
        s["password"] = security.unprotect(stored)
    except security.SecretError as e:
        raise NotConfigured(f"{e} Set up the database again in the app (More -> Database).") from e
    if stored and not security.is_protected(stored) and security.DPAPI:
        try:                                      # saved by an older JobBot: encrypt it now
            _save_settings(s)
        except OSError:
            pass
    return s


def connect(**s):
    return pymysql.connect(host=s.get("host", "127.0.0.1"), port=int(s.get("port", 3306)),
                           user=s["user"], password=s.get("password", ""),
                           database=s.get("database"), charset="utf8mb4",
                           cursorclass=DictCursor, autocommit=True, connect_timeout=5)


_local = threading.local()
_switch = {"gen": 0}         # +1 when setup() switches to another database: every thread reconnects


def conn():
    c = getattr(_local, "c", None)
    if c is not None and getattr(_local, "gen", None) != _switch["gen"]:
        try:
            c.close()
        except Exception:  # noqa: BLE001
            pass
        c = _local.c = None
    if c is not None:
        try:
            c.ping(reconnect=True)
            return c
        except pymysql.Error:
            _local.c = None
    _local.c = connect(**_settings())
    _local.gen = _switch["gen"]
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
    moved_from = None
    if configured():                          # moving: copy everything from the current database first
        try:
            cur_s = _settings()
            local = ("127.0.0.1", "localhost")
            same_host = (cur_s.get("host") in local and host in local) or cur_s.get("host") == host
            same = same_host and int(cur_s.get("port", 3306)) == int(port) and cur_s.get("database") == database
            if not same:
                export_all()
                moved_from = f"{cur_s.get('host')}:{cur_s.get('port')}/{cur_s.get('database')}"
        except Exception:  # noqa: BLE001 - the old database is gone: the last saved copy is used
            pass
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
    _save_settings(s)
    _switch["gen"] += 1                       # every thread of this process reconnects to the new database
    init()
    carried, kept = {}, False
    if CARRY_FILE.exists():
        if not q1("SELECT id FROM jobs LIMIT 1"):
            carried = import_all(CARRY_FILE)
            CARRY_FILE.replace(CARRY_FILE.with_name("carry_over.imported.json"))
            init()                            # permission records etc. for the imported rows
        else:
            kept = True                       # that database already has jobs: don't mix, keep the copy
    out = import_legacy()                     # no-op when the carry-over already filled the tables
    if carried:
        out.update(jobs=carried.get("jobs", 0), feedback=carried.get("feedback", 0),
                   lessons=carried.get("lessons", 0), carried_over=carried)
    out.update(moved_from=moved_from, copy_not_imported=str(CARRY_FILE) if kept else None)
    return out


def init():
    for stmt in SCHEMA:
        x(stmt)
    have = {(r["t"], r["c"]) for r in q(
        "SELECT TABLE_NAME t, COLUMN_NAME c FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE()")}
    for table, col, ddl in MIGRATIONS:
        if (table, col) not in have:
            x(f"ALTER TABLE `{table}` ADD COLUMN `{col}` {ddl}")
    # applications approved in the app before permissions were recorded: record that approval
    for a in q("SELECT id, job_id, mode, approved_at FROM applications WHERE approval_id IS NULL"):
        aid = approval_add("apply", "granted", ref=a["job_id"], via="app (before permission records)",
                           info={"app_id": a["id"], "mode": a["mode"], "method": "form",
                                 "note": "You ticked the permission box in the app on this date."})
        x("UPDATE approvals SET ts=%s WHERE id=%s", (a["approved_at"], aid))
        x("UPDATE applications SET approval_id=%s, trace=COALESCE(trace, JSON_ARRAY()) WHERE id=%s", (aid, a["id"]))
    # applications left "in progress" with no background task (e.g. an older version was running): show them
    for a in q("SELECT id FROM applications WHERE state IN ('queued','filling','submit','submitting','drafting',"
               "'sending')"):
        busy = q1("SELECT id FROM tasks WHERE ref=%s AND kind IN ('apply','draft_email') AND state IN "
                  "('queued','running') LIMIT 1", (str(a["id"]),)) or q1(
            "SELECT t.id FROM tasks t JOIN emails e ON t.ref=CAST(e.id AS CHAR) WHERE e.app_id=%s AND "
            "t.kind='send_email' AND t.state IN ('queued','running') LIMIT 1", (a["id"],))
        if not busy:
            x("UPDATE applications SET state='needs_you', error=%s WHERE id=%s",
              ("Stopped before it finished (JobBot was restarted or updated): check it, then tap Retry.", a["id"]))


def status():
    if not configured():
        return {"configured": False, "ok": False, "saved_copy": _copy_info()}
    try:
        s = _settings()
        counts = {t: q1(f"SELECT COUNT(*) n FROM {t}")["n"]
                  for t in ("jobs", "runs", "logs", "applications", "feedback", "lessons")}
        return {"configured": True, "ok": True, "database": s.get("database"),
                "host": f"{s.get('host')}:{s.get('port')}", "counts": counts, "saved_copy": _copy_info()}
    except Exception as e:  # noqa: BLE001
        return {"configured": True, "ok": False, "error": str(e)[:300], "saved_copy": _copy_info()}


def _copy_info():
    """data/carry_over.json: a saved copy of all your data, imported by the next setup."""
    if not CARRY_FILE.exists():
        return None
    return {"file": CARRY_FILE.name, "saved": datetime.fromtimestamp(CARRY_FILE.stat().st_mtime)
            .strftime("%Y-%m-%d %H:%M"), "kb": CARRY_FILE.stat().st_size // 1024}


# ---------------- jobs ----------------
JOB_FIELDS = ["url", "source", "title", "company", "location", "description", "posted", "status",
              "score", "verdict", "shortlist_chance", "prescreen_score", "years_required",
              "summary", "analysis", "folder", "note", "run_id", "apply_method", "apply_target",
              "next_action"]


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
             "summary, note, folder, first_seen, updated_at, years_required, apply_method, "
             "apply_target, next_action, run_id")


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
def app_create(jid, mode, method="form", approval_id=None):
    return x("INSERT INTO applications (job_id, state, mode, approved_at, method, approval_id, trace) "
             "VALUES (%s,%s,%s,%s,%s,%s,JSON_ARRAY())",
             (jid, "queued" if method == "form" else "drafting", mode, now(), method, approval_id))


def app_update(app_id, **f):
    f = {k: (_j(v) if k in ("filled", "missing", "trace") else v) for k, v in f.items()}
    sets = ", ".join(f"{k}=%s" for k in f)
    x(f"UPDATE applications SET {sets} WHERE id=%s", (*f.values(), app_id))


def app_trace(app_id, step):
    """Append one step to the application's JSON trace (what JobBot did, when, and why)."""
    x("UPDATE applications SET trace=JSON_ARRAY_APPEND(COALESCE(trace, JSON_ARRAY()), '$', "
      "CAST(%s AS JSON)) WHERE id=%s", (_j(step), app_id))


def app_get(app_id):
    return q1("SELECT * FROM applications WHERE id=%s", (app_id,))


def app_for_job(jid):
    return q1("SELECT * FROM applications WHERE job_id=%s ORDER BY id DESC LIMIT 1", (jid,))


APP_LIST_COLS = ("a.id, a.job_id, a.state, a.mode, a.method, a.approved_at, a.started, a.finished, a.ats, "
                 "a.apply_url, a.filled, a.missing, a.screenshot, a.error, a.approval_id, a.email_id, "
                 "JSON_LENGTH(a.trace) AS steps")


def apps(states=None, limit=200):
    """Applications without their (long) trace: app_get() has everything."""
    sql = (f"SELECT {APP_LIST_COLS}, j.title, j.company, j.score, j.shortlist_chance FROM applications a "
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


# ---------------- background tasks ----------------
TASK_OPEN = ("queued", "running")


def task_create(kind, pool, label, payload=None, ref=None, run_id=None, parent_id=None):
    return x("INSERT INTO tasks (kind, pool, label, ref, run_id, parent_id, state, payload, steps, created) "
             "VALUES (%s,%s,%s,%s,%s,%s,'queued',%s,JSON_ARRAY(),%s)",
             (kind, pool, (label or "")[:300], ref, run_id, parent_id, _j(payload or {}), now()))


def task_get(tid):
    return q1("SELECT * FROM tasks WHERE id=%s", (tid,))


def task_update(tid, **f):
    f = {k: (_j(v) if k in ("payload", "result") else v) for k, v in f.items()}
    if f:
        x(f"UPDATE tasks SET {', '.join(f'{k}=%s' for k in f)} WHERE id=%s", (*f.values(), tid))


def task_claim(tid, worker):
    """queued -> running, atomically (two workers can never run the same task)."""
    return x("UPDATE tasks SET state='running', worker=%s, started=%s, attempts=attempts+1 "
             "WHERE id=%s AND state='queued'", (worker, now(), tid)) == 1


def task_step(tid, step):
    x("UPDATE tasks SET steps=JSON_ARRAY_APPEND(COALESCE(steps, JSON_ARRAY()), '$', CAST(%s AS JSON)) "
      "WHERE id=%s", (_j(step), tid))


TASK_LIST_COLS = ("id, kind, pool, label, ref, run_id, parent_id, state, worker, attempts, error, "
                  "created, started, finished, JSON_LENGTH(steps) AS n_steps")


def tasks(run_id=None, states=None, kind=None, ref=None, limit=100):
    where, args = [], []
    if run_id:
        where.append("run_id=%s"); args.append(run_id)
    if states:
        where.append(f"state IN ({', '.join(['%s'] * len(states))})"); args += list(states)
    if kind:
        where.append("kind=%s"); args.append(kind)
    if ref:
        where.append("ref=%s"); args.append(ref)
    sql = f"SELECT {TASK_LIST_COLS} FROM tasks" + (f" WHERE {' AND '.join(where)}" if where else "")
    return q(sql + " ORDER BY id DESC LIMIT %s", (*args, limit))


def task_counts(run_id=None):
    sql = "SELECT kind, state, COUNT(*) n FROM tasks" + (" WHERE run_id=%s" if run_id else "") + \
          " GROUP BY kind, state"
    return q(sql, (run_id,) if run_id else None)


# ---------------- AI calls (everything sent to Ollama, and its answer) ----------------
def llm_call_add(**f):
    cols = ["ts", "task_id", "run_id", "purpose", "model", "prompt_tokens", "output_tokens", "seconds",
            "tok_s", "system_text", "prompt_text", "response_text", "error"]
    f["ts"] = f.get("ts") or now()
    return x(f"INSERT INTO llm_calls ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})",
             tuple(f.get(c) for c in cols))


def llm_calls(task_id=None, limit=50):
    cols = ("id, ts, task_id, run_id, purpose, model, prompt_tokens, output_tokens, seconds, tok_s, "
            "error, LEFT(response_text, 160) AS preview")
    if task_id:
        return q(f"SELECT {cols} FROM llm_calls WHERE task_id=%s ORDER BY id", (task_id,))
    return q(f"SELECT {cols} FROM llm_calls ORDER BY id DESC LIMIT %s", (limit,))


def llm_call_get(cid):
    return q1("SELECT * FROM llm_calls WHERE id=%s", (cid,))


def llm_stats(hours=24):
    return q1("SELECT COUNT(*) calls, COALESCE(SUM(seconds),0) seconds, COALESCE(AVG(seconds),0) avg_s, "
              "COALESCE(AVG(tok_s),0) avg_tok_s, SUM(error IS NOT NULL AND error <> 'Cancelled') errors, "
              "SUM(error = 'Cancelled') cancelled FROM llm_calls "
              "WHERE ts >= %s", (now() - timedelta(hours=hours),))


# ---------------- your permissions (every decision is kept) ----------------
def approval_add(action, decision, ref=None, info=None, content_hash=None, via=None):
    return x("INSERT INTO approvals (ts, action, ref, decision, info, content_hash, via) "
             "VALUES (%s,%s,%s,%s,%s,%s,%s)",
             (now(), action[:30], (str(ref)[:200] if ref is not None else None), decision, _j(info), content_hash,
              (via or "")[:80]))


def approval_get(aid):
    return q1("SELECT * FROM approvals WHERE id=%s", (aid,))


def approvals(limit=100, action=None):
    if action:
        return q("SELECT * FROM approvals WHERE action=%s ORDER BY id DESC LIMIT %s", (action, limit))
    return q("SELECT * FROM approvals ORDER BY id DESC LIMIT %s", (limit,))


# ---------------- emails ----------------
def email_create(job_id, app_id, to_addr, subject, body, attachments, kind="application", in_reply_to=None,
                 contact_id=None, inbox_id=None):
    t = now()
    return x("INSERT INTO emails (job_id, app_id, to_addr, subject, body, attachments, state, created, updated, "
             "kind, in_reply_to, contact_id, inbox_id) VALUES (%s,%s,%s,%s,%s,%s,'draft',%s,%s,%s,%s,%s,%s)",
             (job_id, app_id, to_addr, subject, body, _j(attachments or []), t, t, kind, in_reply_to,
              contact_id, inbox_id))


def email_get(eid):
    return q1("SELECT e.*, j.title, j.company FROM emails e LEFT JOIN jobs j ON j.id=e.job_id WHERE e.id=%s", (eid,))


def email_update(eid, **f):
    f = {k: (_j(v) if k == "attachments" else v) for k, v in f.items()} | {"updated": now()}
    x(f"UPDATE emails SET {', '.join(f'{k}=%s' for k in f)} WHERE id=%s", (*f.values(), eid))


def emails(states=None, limit=100):
    sql = ("SELECT e.*, j.title, j.company FROM emails e LEFT JOIN jobs j ON j.id=e.job_id")
    if states:
        return q(sql + f" WHERE e.state IN ({', '.join(['%s'] * len(states))}) ORDER BY e.id DESC LIMIT %s",
                 (*states, limit))
    return q(sql + " ORDER BY e.id DESC LIMIT %s", (limit,))


def outreach_sent_today():
    """Emails sent today that are not applications (follow-ups, referral requests, replies)."""
    return q1("SELECT COUNT(*) n FROM emails WHERE state='sent' AND app_id IS NULL AND sent_at >= %s",
              (now().replace(hour=0, minute=0, second=0),))["n"]


# ---------------- contacts (HR addresses, referral people) ----------------
CONTACT_FIELDS = ("kind", "job_id", "company", "domain", "name", "role", "email", "linkedin", "relation",
                  "source", "confidence", "status", "note", "linkedin_note", "email_id", "do_not_contact")


def contact_add(**f):
    f = {k: v for k, v in f.items() if k in CONTACT_FIELDS}
    t = now()
    f |= {"created": t, "updated": t}
    return x(f"INSERT INTO contacts ({', '.join(f)}) VALUES ({', '.join(['%s'] * len(f))})", tuple(f.values()))


def contact_get(cid):
    return q1("SELECT c.*, j.title, j.company AS job_company, j.url AS job_url FROM contacts c "
              "LEFT JOIN jobs j ON j.id=c.job_id WHERE c.id=%s", (cid,))


def contact_update(cid, **f):
    f = {k: v for k, v in f.items() if k in CONTACT_FIELDS} | {"updated": now()}
    x(f"UPDATE contacts SET {', '.join(f'{k}=%s' for k in f)} WHERE id=%s", (*f.values(), cid))


def contacts(kind=None, job_id=None, limit=300):
    sql, args = ("SELECT c.*, j.title, j.company AS job_company, j.url AS job_url FROM contacts c "
                 "LEFT JOIN jobs j ON j.id=c.job_id WHERE 1=1"), []
    if kind:
        sql += " AND c.kind=%s"
        args.append(kind)
    if job_id:
        sql += " AND c.job_id=%s"
        args.append(job_id)
    return q(sql + " ORDER BY c.id DESC LIMIT %s", (*args, limit))


def blocked_address(addr):
    """True if this address asked not to be emailed (or you blocked it)."""
    return bool(q1("SELECT id FROM contacts WHERE email=%s AND do_not_contact=1 LIMIT 1",
                   ((addr or "").strip().lower(),)))


# ---------------- job emails read from your inbox ----------------
def inbox_known(hashes):
    if not hashes:
        return set()
    rows = q(f"SELECT msg_hash FROM inbox_mails WHERE msg_hash IN ({', '.join(['%s'] * len(hashes))})",
             tuple(hashes))
    return {r["msg_hash"] for r in rows}


def inbox_add(**f):
    f |= {"fetched": now()}
    return x(f"INSERT IGNORE INTO inbox_mails ({', '.join(f)}) VALUES ({', '.join(['%s'] * len(f))})",
             tuple(f.values()))


def inbox_list(kinds=None, states=None, limit=200):
    sql, args = ("SELECT m.id, m.ts, m.from_addr, m.from_name, m.subject, m.kind, m.state, m.snippet, m.job_id, "
                 "m.email_id, m.jobs_found, j.title, j.company FROM inbox_mails m LEFT JOIN jobs j ON "
                 "j.id=m.job_id WHERE 1=1"), []
    if kinds:
        sql += f" AND m.kind IN ({', '.join(['%s'] * len(kinds))})"
        args += list(kinds)
    if states:
        sql += f" AND m.state IN ({', '.join(['%s'] * len(states))})"
        args += list(states)
    return q(sql + " ORDER BY m.ts DESC, m.id DESC LIMIT %s", (*args, limit))


def inbox_get(mid):
    return q1("SELECT m.*, j.title, j.company FROM inbox_mails m LEFT JOIN jobs j ON j.id=m.job_id WHERE m.id=%s",
              (mid,))


# ---------------- moving everything to another MySQL ----------------
CARRY_FILE = ROOT / "data" / "carry_over.json"
CARRY_TABLES = ["jobs", "job_events", "runs", "logs", "applications", "feedback", "lessons",
                "skill_reports", "train_runs", "tasks", "llm_calls", "approvals", "emails",
                "contacts", "inbox_mails"]


def export_all(path=CARRY_FILE):
    """Every table as JSON. setup() imports this file into a new, empty database."""
    present = {r["t"] for r in q("SELECT TABLE_NAME t FROM information_schema.TABLES "
                                  "WHERE TABLE_SCHEMA=DATABASE()")}
    data = {t: q(f"SELECT * FROM `{t}`") for t in CARRY_TABLES if t in present}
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
