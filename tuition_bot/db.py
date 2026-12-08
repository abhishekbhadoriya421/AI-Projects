"""MySQL storage for the tutor: setup, connection pool, and the queries behind the app.

Setup (once): db.setup(admin_user, admin_password) runs sql/schema.sql + sql/seed_roadmap.sql as a MySQL
admin, creates the user `tutor` (all rights on database `tuition`, nothing else) with a random password,
and saves that login encrypted in data/db.json. The admin password is never saved.
"""
import json
import secrets as pysecrets
import threading
import time
from collections import Counter
from datetime import date, datetime, timedelta

import mysql.connector
from mysql.connector import errors as myerr
from mysql.connector import pooling

import config
import security

DB_FILE = config.DATA / "db.json"
SQL_DIR = config.ROOT / "sql"
DB_NAME, DB_USER = "tuition", "tutor"

_pool, _pool_lock = None, threading.Lock()
_activity = {"last": 0.0}


class NotReady(RuntimeError):
    """MySQL has not been set up yet (or the saved login stopped working)."""


# ---------------- login & connections ----------------
def login():
    try:
        d = json.loads(DB_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    try:
        d["password"] = security.unprotect(d.get("password", ""))
    except security.SecretError:
        return None
    return d


def _new_pool():
    s = login()
    if not s:
        raise NotReady("MySQL is not set up yet. Open the app and finish the one-time setup.")
    return pooling.MySQLConnectionPool(
        pool_name="tuition", pool_size=8, pool_reset_session=True,
        host=s["host"], port=int(s["port"]), user=s["user"], password=s["password"], database=s["database"],
        autocommit=True, charset="utf8mb4", collation="utf8mb4_0900_ai_ci", connection_timeout=8)


def reset_pool():
    global _pool
    with _pool_lock:
        _pool = None


def _conn():
    global _pool
    with _pool_lock:
        if _pool is None:
            _pool = _new_pool()
        p = _pool
    deadline = time.time() + 8
    while True:
        try:
            return p.get_connection()
        except myerr.PoolError:
            if time.time() > deadline:
                raise
            time.sleep(0.05)


def _exec(sql, args=(), fetch="all"):
    for attempt in (1, 2):
        cnx = _conn()
        try:
            cur = cnx.cursor(dictionary=True)
            cur.execute(sql, args)
            if fetch == "all":
                out = cur.fetchall() if cur.with_rows else []
            elif fetch == "one":
                rows = cur.fetchall() if cur.with_rows else []
                out = rows[0] if rows else None
            else:
                out = cur.lastrowid if fetch == "id" else cur.rowcount
            cur.close()
            return out
        except (myerr.OperationalError, myerr.InterfaceError):
            if attempt == 2:
                raise
            try:                                    # MySQL restarted: drop dead connections, retry once
                cnx.reconnect(attempts=2, delay=1)
            except Exception:  # noqa: BLE001
                reset_pool()
        finally:
            try:
                cnx.close()
            except Exception:  # noqa: BLE001
                pass


def q(sql, args=()):
    return _exec(sql, args, "all")


def q1(sql, args=()):
    return _exec(sql, args, "one")


def run(sql, args=()):
    return _exec(sql, args, "count")


def insert(sql, args=()):
    return _exec(sql, args, "id")


def ready():
    try:
        return bool(q1("SELECT COUNT(*) AS n FROM study_plan")["n"])
    except Exception:  # noqa: BLE001
        return False


def status():
    s = login()
    if not s:
        return {"ready": False, "reason": "not set up"}
    try:
        n = q1("SELECT COUNT(*) AS n FROM study_plan")["n"]
        ver = q1("SELECT VERSION() AS v")["v"]
        return {"ready": True, "host": s["host"], "port": s["port"], "database": s["database"],
                "user": s["user"], "mysql": ver, "topics": n}
    except NotReady as e:
        return {"ready": False, "reason": str(e)}
    except Exception as e:  # noqa: BLE001
        return {"ready": False, "reason": f"MySQL error: {e}"}


# ---------------- one-time setup ----------------
def split_sql(text):
    """Statements of a .sql file: splits on ; outside quotes, drops -- comments."""
    out, buf, quote, i, n = [], [], None, 0, len(text)
    while i < n:
        ch = text[i]
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = None
        elif ch in ("'", '"', "`"):
            quote = ch
            buf.append(ch)
        elif ch == "-" and text.startswith("--", i) and (i + 2 >= n or text[i + 2] in " \t\r\n"):
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        elif ch == ";":
            stmt = "".join(buf).strip()
            if stmt:
                out.append(stmt)
            buf = []
        else:
            buf.append(ch)
        i += 1
    stmt = "".join(buf).strip()
    if stmt:
        out.append(stmt)
    return out


def setup(admin_user, admin_password, host="127.0.0.1", port=3306):
    """Create database, tables, views, roadmap and the `tutor` user. Safe to run again."""
    cnx = mysql.connector.connect(host=host, port=int(port), user=admin_user, password=admin_password,
                                  autocommit=True, connection_timeout=8, charset="utf8mb4")
    try:
        cur = cnx.cursor()
        for name in ("schema.sql", "seed_roadmap.sql"):
            for stmt in split_sql((SQL_DIR / name).read_text(encoding="utf-8")):
                cur.execute(stmt)
                if cur.with_rows:
                    cur.fetchall()
        # a long random password that also passes MySQL's validate_password policy
        pw = "Tt9-" + pysecrets.token_urlsafe(24)
        cur.execute(f"CREATE USER IF NOT EXISTS '{DB_USER}'@'localhost' IDENTIFIED BY %s", (pw,))
        cur.execute(f"ALTER USER '{DB_USER}'@'localhost' IDENTIFIED BY %s", (pw,))
        cur.execute(f"GRANT ALL PRIVILEGES ON `{DB_NAME}`.* TO '{DB_USER}'@'localhost'")
        cur.close()
    finally:
        cnx.close()
    saved = {"host": host, "port": int(port), "user": DB_USER, "database": DB_NAME,
             "password": security.protect(pw)}
    security.write_atomic(DB_FILE, json.dumps(saved, indent=2))
    reset_pool()
    st = status()
    if not st.get("ready"):
        raise RuntimeError(st.get("reason", "setup finished but the tutor login does not work"))
    return st


def migrate():
    """Create tables added after setup (CREATE TABLE IF NOT EXISTS from schema.sql). Runs at server start."""
    for stmt in split_sql((SQL_DIR / "schema.sql").read_text(encoding="utf-8")):
        if stmt.upper().startswith("CREATE TABLE IF NOT EXISTS"):
            run(stmt)


# ---------------- study plan ----------------
def plan():
    return q("SELECT * FROM study_plan ORDER BY sort_order")


def topic(tid):
    return q1("SELECT * FROM study_plan WHERE id=%s", (tid,))


def current_topic():
    t = q1("SELECT * FROM v_current_topic")
    return t or q1("SELECT * FROM study_plan ORDER BY sort_order DESC LIMIT 1")


def start_topic(t):
    if t and t["status"] == "pending":
        run("UPDATE study_plan SET status='in_progress', started_at=COALESCE(started_at, NOW()) WHERE id=%s",
            (t["id"],))
        t = topic(t["id"])
    return t


def set_status(tid, status, by="manual"):
    if status == "completed":
        run("UPDATE study_plan SET status='completed', completed_at=NOW(), completed_by=%s, "
            "started_at=COALESCE(started_at, NOW()) WHERE id=%s", (by, tid))
    elif status == "in_progress":
        run("UPDATE study_plan SET status='in_progress', completed_at=NULL, completed_by=NULL, "
            "started_at=COALESCE(started_at, NOW()) WHERE id=%s", (tid,))
    else:
        run("UPDATE study_plan SET status='pending', started_at=NULL, completed_at=NULL, completed_by=NULL "
            "WHERE id=%s", (tid,))
    return topic(tid)


def jump_to(tid):
    """Make this topic the current one (other in-progress topics go back to pending)."""
    run("UPDATE study_plan SET status='pending', started_at=NULL WHERE status='in_progress' AND id<>%s", (tid,))
    return set_status(tid, "in_progress")


# ---------------- chat ----------------
def add_message(role, content, kind="chat", topic_id=None, model=None, tokens_in=None, tokens_out=None):
    return insert("INSERT INTO chat_messages (role, kind, topic_id, content, model, tokens_in, tokens_out) "
                  "VALUES (%s,%s,%s,%s,%s,%s,%s)", (role, kind, topic_id, content, model, tokens_in, tokens_out))


def messages(after=0, limit=120):
    rows = q("SELECT id, created_at, role, kind, topic_id, content, model FROM chat_messages "
             "WHERE id > %s ORDER BY id DESC LIMIT %s", (int(after), int(limit)))
    return list(reversed(rows))


def history(limit):
    """Recent conversation for the tutor, starting after the last 'new conversation' marker."""
    mark = q1("SELECT COALESCE(MAX(id), 0) AS id FROM chat_messages WHERE role='note' AND kind='chat' "
              "AND content LIKE 'New conversation%%'")["id"]
    rows = q("SELECT role, kind, content FROM chat_messages WHERE id > %s ORDER BY id DESC LIMIT %s",
             (mark, int(limit)))
    rows.reverse()
    out = []
    for r in rows:
        if r["role"] == "note":
            out.append({"role": "user", "content": f"[App note] {r['content']}"})
        elif r["content"].strip():
            out.append({"role": r["role"], "content": r["content"]})
    while out and out[0]["role"] != "user":
        out.pop(0)
    return out


def chat_text_for_day(day):
    rows = q("SELECT role, content FROM chat_messages WHERE DATE(created_at)=%s AND role IN ('user','assistant') "
             "ORDER BY id", (day,))
    return "\n\n".join(f"{'LEARNER' if r['role'] == 'user' else 'TUTOR'}: {r['content']}" for r in rows)


# ---------------- daily logs ----------------
def log_activity(t, doubt=None):
    """Count a study message for today's log: minutes (gaps under 15 min count), doubts asked."""
    now = time.time()
    gap = now - _activity["last"]
    minutes = max(1, round(gap / 60)) if gap < 900 else 2
    _activity["last"] = now
    d = (doubt or "").strip().replace("\n", " ")[:300] or None
    run("INSERT INTO daily_logs (log_date, topic_id, topic_learned, doubts_asked, doubts_count, messages_count, "
        "minutes_spent) VALUES (CURDATE(), %s, %s, %s, %s, 1, %s) AS new "
        "ON DUPLICATE KEY UPDATE messages_count = daily_logs.messages_count + 1, "
        "doubts_count = daily_logs.doubts_count + new.doubts_count, "
        "doubts_asked = LEFT(CONCAT_WS('\\n', daily_logs.doubts_asked, new.doubts_asked), 60000), "
        "minutes_spent = LEAST(daily_logs.minutes_spent + new.minutes_spent, 1440)",
        (t["id"], t["topic"][:200], d, 1 if d else 0, minutes))


def log_video(t, minutes):
    """A tutorial video watched today counts as study time (and keeps the streak)."""
    m = max(1, min(60, int(minutes or 10)))
    run("INSERT INTO daily_logs (log_date, topic_id, topic_learned, doubts_count, messages_count, minutes_spent) "
        "VALUES (CURDATE(), %s, %s, 0, 0, %s) AS new "
        "ON DUPLICATE KEY UPDATE minutes_spent = LEAST(daily_logs.minutes_spent + new.minutes_spent, 1440)",
        (t["id"], t["topic"][:200], m))


def logs(days=30):
    return q("SELECT l.*, p.week_no, p.phase_no FROM daily_logs l JOIN study_plan p ON p.id = l.topic_id "
             "ORDER BY l.log_date DESC, l.id DESC LIMIT %s", (int(days) * 3,))


def logs_missing_summary(before_today=True):
    cond = "log_date < CURDATE()" if before_today else "log_date <= CURDATE()"
    return q(f"SELECT DISTINCT log_date FROM daily_logs WHERE summary_notes IS NULL AND {cond} "
             "AND messages_count >= 2 ORDER BY log_date DESC LIMIT 3")


def save_summary(day, text):
    run("UPDATE daily_logs SET summary_notes=%s WHERE log_date=%s", (text[:20000], day))


# ---------------- quizzes ----------------
def quiz_create(t, questions, model):
    return insert("INSERT INTO quiz_scores (quiz_date, topic_id, topic, total_questions, questions_json, model) "
                  "VALUES (CURDATE(), %s, %s, %s, %s, %s)",
                  (t["id"], t["topic"][:200], len(questions), json.dumps(questions), model))


def quiz(qid):
    r = q1("SELECT * FROM quiz_scores WHERE id=%s", (qid,))
    if r and isinstance(r.get("questions_json"), (str, bytes, bytearray)):
        r["questions_json"] = json.loads(r["questions_json"])
    return r


def quiz_open():
    r = q1("SELECT id FROM quiz_scores WHERE submitted_at IS NULL AND created_at > NOW() - INTERVAL 2 DAY "
           "ORDER BY id DESC LIMIT 1")
    return quiz(r["id"]) if r else None


def quiz_save_result(qid, score, weak, questions):
    run("UPDATE quiz_scores SET score=%s, weak_areas=%s, questions_json=%s, submitted_at=NOW() WHERE id=%s",
        (score, ", ".join(weak)[:2000] or None, json.dumps(questions), qid))
    return quiz(qid)


def quizzes(limit=30):
    return q("SELECT id, quiz_date, topic_id, topic, score, total_questions, percent, weak_areas, model, "
             "submitted_at FROM quiz_scores WHERE submitted_at IS NOT NULL ORDER BY submitted_at DESC LIMIT %s",
             (int(limit),))


def best_percent(tid):
    r = q1("SELECT MAX(percent) AS p FROM quiz_scores WHERE topic_id=%s AND submitted_at IS NOT NULL", (tid,))
    return float(r["p"]) if r and r["p"] is not None else None


# ---------------- skills earned (resume link) ----------------
def skill_record(skill, group, status, topic_id=None, quiz_id=None, pct=None, note=None):
    run("INSERT INTO skills_earned (skill, resume_group, topic_id, quiz_id, quiz_percent, status, note) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s) AS new ON DUPLICATE KEY UPDATE resume_group=new.resume_group, "
        "topic_id=COALESCE(new.topic_id, skills_earned.topic_id), "
        "quiz_id=COALESCE(new.quiz_id, skills_earned.quiz_id), "
        "quiz_percent=COALESCE(new.quiz_percent, skills_earned.quiz_percent), status=new.status, note=new.note",
        (skill, group, topic_id, quiz_id, pct, status, (note or "")[:255] or None))
    return q1("SELECT * FROM skills_earned WHERE skill=%s", (skill,))


def skills(include_undone=True):
    cond = "" if include_undone else "WHERE status IN ('added','already_listed')"
    return q(f"SELECT * FROM skills_earned {cond} ORDER BY created_at DESC")


def skill(sid):
    return q1("SELECT * FROM skills_earned WHERE id=%s", (sid,))


# ---------------- memory & context (read before every tutor reply) ----------------
def streak():
    days = [r["log_date"] for r in q("SELECT DISTINCT log_date FROM daily_logs ORDER BY log_date DESC LIMIT 400")]
    today = date.today()
    studied_today = bool(days) and days[0] == today
    s, expect = 0, (today if studied_today else today - timedelta(days=1))
    for d in days:
        if d == expect:
            s += 1
            expect -= timedelta(days=1)
        elif d < expect:
            break
    return s, studied_today


def weak_areas(limit=6):
    rows = q("SELECT weak_areas FROM v_recent_quizzes WHERE weak_areas IS NOT NULL")
    c = Counter()
    for i, r in enumerate(rows):                       # newer quizzes count more
        for w in (r["weak_areas"] or "").split(","):
            w = w.strip()
            if w:
                c[w] += 3 if i < 3 else 1
    return [w for w, _ in c.most_common(limit)]


# ---------------- tutorial videos ----------------
VIDEO_COLS = ("id, topic_id, video_id, title, channel, duration_sec, views, published, lang, rank_no, trusted, "
              "fetched_at, watched_at")


def videos(tid):
    return q(f"SELECT {VIDEO_COLS} FROM topic_videos WHERE topic_id=%s AND hidden=0 "
             "ORDER BY lang, (watched_at IS NULL) DESC, rank_no, id", (tid,))


def videos_save(tid, picks):
    """Replace a topic's suggestions; videos you watched or hid are kept (so hidden ones never come back)."""
    run("DELETE FROM topic_videos WHERE topic_id=%s AND watched_at IS NULL AND hidden=0", (tid,))
    for v in picks:
        run("INSERT INTO topic_videos (topic_id, video_id, title, channel, duration_sec, views, published, lang, "
            "rank_no, trusted) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) AS new "
            "ON DUPLICATE KEY UPDATE title=new.title, views=new.views, published=new.published, "
            "rank_no=new.rank_no, fetched_at=CURRENT_TIMESTAMP",
            (tid, v["video_id"], v["title"], v.get("channel"), v.get("duration_sec"), v.get("views"),
             v.get("published"), v["lang"], v["rank_no"], v.get("trusted", 0)))


def video(vid_row):
    return q1(f"SELECT {VIDEO_COLS}, hidden FROM topic_videos WHERE id=%s", (vid_row,))


def video_mark(vid_row, watched=None, hidden=None):
    if watched is not None:
        run("UPDATE topic_videos SET watched_at=IF(%s, COALESCE(watched_at, NOW()), NULL) WHERE id=%s",
            (bool(watched), vid_row))
    if hidden is not None:
        run("UPDATE topic_videos SET hidden=%s WHERE id=%s", (int(bool(hidden)), vid_row))
    return video(vid_row)


def video_counts():
    """{topic_id: {"n": suggestions, "watched": watched}} for the Plan tab."""
    return {r["topic_id"]: {"n": int(r["n"]), "watched": int(r["w"] or 0)} for r in q(
        "SELECT topic_id, COUNT(*) AS n, SUM(watched_at IS NOT NULL) AS w FROM topic_videos WHERE hidden=0 "
        "GROUP BY topic_id")}


def snapshot():
    """Everything the tutor should know before answering: progress, yesterday, scores, weak areas."""
    prog = q1("SELECT * FROM v_progress") or {}
    cur = current_topic()
    nxt = q("SELECT id, topic, week_no, module FROM study_plan WHERE sort_order > %s ORDER BY sort_order LIMIT 3",
            (cur["sort_order"],)) if cur else []
    phases = q("SELECT * FROM v_phase_progress")
    last = q1("SELECT MAX(log_date) AS d FROM daily_logs WHERE log_date < CURDATE()")
    last_day = last["d"] if last else None
    last_logs = q("SELECT topic_learned, summary_notes, doubts_asked, doubts_count, minutes_spent FROM daily_logs "
                  "WHERE log_date=%s ORDER BY id", (last_day,)) if last_day else []
    today = q("SELECT topic_learned, doubts_count, messages_count, minutes_spent FROM daily_logs "
              "WHERE log_date=CURDATE() ORDER BY id")
    recent_done = q("SELECT topic, completed_at, completed_by FROM study_plan WHERE status='completed' "
                    "ORDER BY completed_at DESC LIMIT 5")
    s, studied_today = streak()
    try:
        vids = videos(cur["id"]) if cur else []
    except Exception:  # noqa: BLE001  (table not migrated yet)
        vids = []
    return {
        "videos": vids,
        "today": date.today().isoformat(),
        "progress": {k: (float(v) if hasattr(v, "is_finite") else v) for k, v in prog.items()},
        "current": cur, "next": nxt, "phases": phases,
        "last_day": last_day.isoformat() if last_day else None, "last_logs": last_logs,
        "today_logs": today, "recent_done": recent_done,
        "quizzes": quizzes(5), "weak_areas": weak_areas(),
        "skills": skills(include_undone=False),
        "streak": s, "studied_today": studied_today,
    }


def jsonable(obj):
    """Dates/decimals to plain JSON types (for API responses)."""
    if isinstance(obj, dict):
        return {k: jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [jsonable(v) for v in obj]
    if isinstance(obj, (datetime, date)):
        return obj.isoformat(sep=" ", timespec="minutes") if isinstance(obj, datetime) else obj.isoformat()
    if hasattr(obj, "is_finite"):                      # Decimal
        return float(obj)
    if isinstance(obj, (bytes, bytearray)):
        return obj.decode("utf-8", "replace")
    return obj
