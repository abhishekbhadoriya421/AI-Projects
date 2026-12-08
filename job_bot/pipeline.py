"""The job search as small background tasks, so the parallel workers can share the work.

  plan      (net)  split the search into one task per site x keyword
  search    (net)  ask one site for one keyword (these run in parallel); save new jobs; quick rule
                   checks without AI (far too senior, none of your skills); queue an AI analysis
                   for each promising new job, up to the per-run limit
  analyze   (ai)   summary, fit score, shortlist chance, resume changes, skills to learn, how to apply
  finalize  (net)  when every analysis is done: pick the best matches, queue their tailoring
  tailor    (ai)   tailored resume + cover letter (only if auto-tailoring is allowed in Permissions)
  digest    (ai)   the run summary for Home + the daily skills report

Every step is recorded (tasks.steps, logs) and shown live in the app.
"""
import time
from collections import Counter

import agent
import apply_bot
import db
import jobqueue as jq
import main as bot
import utils
from job_sources import SOURCES, jobspy_search, relevant


class Busy(RuntimeError):
    pass


def resume_text(cfg):
    return utils.load_resume(cfg["profile"]["resume_file"])


def perm(cfg, key, default=True):
    return bool((cfg.get("permissions") or {}).get(key, default))


# ---------------- starting a run ----------------
def active_run():
    """The search run in progress, if any. Runs left 'running' by a crash are closed here."""
    for r in db.q("SELECT id, label, started FROM runs WHERE kind='run' AND state='running' ORDER BY id DESC"):
        if db.tasks(run_id=r["id"], states=db.TASK_OPEN, limit=1):
            return r
        db.run_finish(r["id"], "interrupted")
        db.log(r["id"], "■ Closed: this run was interrupted (server restart) and had no work left.")
    return None


def start_run(cfg, trigger="you"):
    """Start a search run. Returns its id. Raises Busy if one is already running."""
    if not jq.ok():
        raise jq.RedisDown("Redis is not running, so the search can't start. See the Live screen.")
    a = active_run()
    if a:
        raise Busy(f"A search is already running (#{a['id']}, started {a['started']}). See Live.")
    label = "Find & analyse jobs" + (" (scheduled)" if trigger == "schedule" else "")
    run_id = db.run_start("run", label)
    jq.run_init(run_id, cap=int(cfg["matching"].get("max_jobs_to_score", 30)), trigger=trigger,
                started=int(time.time()))
    who = "the schedule (permission: automatic search)" if trigger == "schedule" else "you"
    db.log(run_id, f"▶ {label}, started by {who}")
    jq.emit("run", f"Search #{run_id} started by {who}", run=run_id)
    jq.enqueue("plan", f"Plan search #{run_id}", {"trigger": trigger}, run_id=run_id, urgent=True)
    return run_id


def stop_run(run_id):
    jq.stop_run(run_id)
    n = jq.cancel_run_tasks(run_id)
    db.run_finish(run_id, "stopped")
    db.log(run_id, f"■ Stopped by you ({n} unfinished task(s) cancelled)")
    jq.emit("run", f"Search #{run_id} stopped by you", run=run_id)
    return n


def maybe_finalize(run_id):
    h = jq.run_get(run_id)
    if (h.get("pending_search", 0) <= 0 and h.get("pending_analyze", 0) <= 0
            and not jq.run_stopped(run_id) and jq.run_once(run_id, "finalized")):
        jq.enqueue("finalize", f"Pick the best matches #{run_id}", run_id=run_id, urgent=True)


def start_digest(run_id):
    if not jq.run_stopped(run_id) and jq.run_once(run_id, "digested"):
        jq.enqueue("digest", f"Summarise search #{run_id}", run_id=run_id, urgent=True)


# ---------------- stage handlers (called by worker.py) ----------------
def h_plan(ctx):
    s = ctx.cfg["search"]
    kws, srcs = s.get("keywords") or [], s.get("sources") or []
    work = [(src, kw) for kw in kws for src in srcs if src in SOURCES]
    if (ctx.cfg.get("jobspy") or {}).get("enabled"):
        work += [("jobspy", kw) for kw in kws]
    ctx.step(f"{len(kws)} keyword(s) x {len(srcs)} site(s) = {len(work)} searches, run in parallel by the "
             f"search workers")
    jq.run_incr(ctx.run_id, "pending_search", len(work))
    for src, kw in work:
        jq.enqueue("search", f"Search {src}: '{kw}'", {"source": src, "keyword": kw}, run_id=ctx.run_id,
                   parent_id=ctx.id)
    if not work:
        ctx.step("Nothing to search: add keywords and sites in Settings.")
        maybe_finalize(ctx.run_id)
    return {"searches": len(work)}


def filter_jobs(found, s):
    locs = [x.lower() for x in s.get("locations") or []]
    bad = [w.lower() for w in s.get("exclude_title_words") or []]
    kept, why = [], Counter()
    for j in found:
        if not j.get("url") or not j.get("description"):
            why["without link/description"] += 1
        elif locs and not any(x in (j.get("location") or "").lower() for x in locs):
            why["outside your locations"] += 1
        elif any(b in (j.get("title") or "").lower() for b in bad):
            why["excluded title words"] += 1
        else:
            kept.append(j)
    return kept, why


def h_search(ctx):
    p, cfg, run_id = ctx.payload, ctx.cfg, ctx.run_id
    s, m = cfg["search"], cfg["matching"]
    stats = Counter()
    try:
        ctx.check()
        src, kw = p["source"], p["keyword"]
        ctx.step(f"Asking {src} for '{kw}'…")
        if src == "jobspy":
            found = jobspy_search(kw, cfg["jobspy"])
        elif src in ("linkedin", "naukri"):
            try:            # these sites sometimes block automated reading: not an error, just nothing this time
                found = [j for j in SOURCES[src](kw, s.get("max_jobs_per_source", 25),
                                                 location=s.get("search_location", "India"))
                         if relevant(kw, j["title"], j["description"][:3000])]
            except RuntimeError as e:
                ctx.step(str(e))
                found = []
        else:
            found = [j for j in SOURCES[src](kw, s.get("max_jobs_per_source", 25),
                                               location=s.get("search_location", "India"))
                     if relevant(kw, j["title"], j["description"][:3000])]
        kept, why = filter_jobs(found, s)
        stats["found"] = len(kept)
        ctx.step(f"{len(found)} relevant result(s), {len(kept)} kept" +
                 (f" (left out: {', '.join(f'{v} {k}' for k, v in why.items())})" if why else ""))
        by_id = {utils.job_id(j["url"]): j for j in kept}
        known = db.known_ids(by_id)
        db.touch_jobs(known)
        stats["seen_before"] = len(known)
        resume = resume_text(cfg)
        skills = agent.resume_skills(resume)
        have = bot.years_exp(cfg)
        gap = float(m.get("max_years_gap", 3))
        cap = int(m.get("max_jobs_to_score", 30))
        auto = perm(cfg, "auto_analyze")
        for jid, j in by_id.items():
            if jid in known:
                continue
            if not jq.r().sadd(jq.run_key(run_id) + ":seen", jid):
                stats["duplicate"] += 1                 # another search of this run already has it
                continue
            stats["new"] += 1
            where = f"{j['title'][:60]} @ {j['company'][:30]}"
            need = agent.years_required(j["description"])
            if need and have and need - float(have) >= gap:
                db.save_job(jid, j, status="skipped", years_required=need, run_id=run_id, shortlist_chance=5,
                            summary=f"Asks for {need:g}+ years of experience (you have {have}).",
                            next_action="Skip: asks for much more experience")
                stats["skipped_experience"] += 1
                ctx.step(f"Skipped without AI: {where} asks for {need:g}+ years")
                continue
            hits = agent.skill_overlap(skills, f"{j['title']}\n{j['description']}")
            if len(skills) >= 5 and not hits:
                db.save_job(jid, j, status="skipped", run_id=run_id, shortlist_chance=0,
                            summary="None of the skills on your resume appear in this posting.",
                            next_action="Skip: a different tech stack")
                stats["skipped_stack"] += 1
                ctx.step(f"Skipped without AI: {where}: none of your skills appear")
                continue
            how = apply_bot.detect_method(j)
            db.save_job(jid, j, status="new", run_id=run_id, apply_method=how["method"],
                        apply_target=how["target"][:500], next_action=how["action"][:300])
            if auto and jq.run_take_slot(run_id, cap):
                jq.run_incr(run_id, "pending_analyze", 1)
                jq.enqueue("analyze", f"Analyse: {where}", {"job_id": jid}, ref=jid, run_id=run_id,
                           parent_id=ctx.id)
                stats["queued_for_ai"] += 1
            else:
                stats["left_for_later"] += 1
        ctx.step("Result: " + (", ".join(f"{k.replace('_', ' ')} {v}" for k, v in stats.items() if v)
                               or "nothing new"))
        return dict(stats)
    finally:
        for k, v in stats.items():
            jq.run_incr(run_id, k, v)
        if jq.run_done(run_id, "search", ctx.id) <= 0:
            maybe_finalize(run_id)


def next_action(match, how):
    if not match:
        return "Below your minimum score: skipped"
    return how["action"]


def h_analyze(ctx):
    jid, run_id, cfg = ctx.payload["job_id"], ctx.run_id, ctx.cfg
    m = cfg["matching"]
    try:
        row = db.get_job(jid)
        if not row:
            return {"skipped": "job not found"}
        if row.get("analysis") and not ctx.payload.get("again"):
            ctx.step("Already analysed: nothing to do")
            return {"skipped": "already analysed"}
        job = bot.job_from_row(row)
        pre = bot.prescreen(cfg, job)
        if pre is not None:
            ctx.step(f"jobbot-mini pre-screen score: {pre}")
            if pre < m["min_score"] - 15:
                db.update_job(jid, status="skipped", prescreen_score=pre,
                              summary=f"Pre-screened out by jobbot-mini (score {pre}).")
                if run_id:
                    jq.run_incr(run_id, "skipped_prescreen")
                return {"prescreen": pre, "skipped": True}
        ctx.check()
        ctx.step("Asking the AI: summary, fit score, shortlist chance, resume changes, skills, how to apply")
        a = agent.score_job(bot.make_llm(cfg), resume_text(cfg), job, bot.years_exp(cfg))
        ok = a["score"] >= m["min_score"]
        keep = row["status"] if row["status"] in ("applied", "interview", "offer", "rejected") else \
            ("scored" if ok else "skipped")
        bot.save_analysis(jid, job, a, keep, run_id or row.get("run_id"))
        how = apply_bot.detect_method(job, a)
        db.update_job(jid, apply_method=how["method"], apply_target=how["target"][:500],
                      next_action=next_action(ok, how)[:300], prescreen_score=pre)
        db.add_event(jid, "analysed", f"score {a['score']}, chance {a['shortlist_chance']}%")
        ctx.step(f"Score {a['score']} · shortlist chance {a['shortlist_chance']}% · "
                 f"{'MATCH' if ok else 'below your minimum'} · next: {next_action(ok, how)}",
                 summary=a.get("summary", "")[:300])
        if run_id:
            jq.run_incr(run_id, "analysed")
            if ok:
                jq.run_incr(run_id, "matched")
        return {"score": a["score"], "chance": a["shortlist_chance"], "match": ok, "next": how["method"]}
    finally:
        if run_id and jq.run_done(run_id, "analyze", ctx.id) <= 0:
            maybe_finalize(run_id)


def h_finalize(ctx):
    run_id, cfg = ctx.run_id, ctx.cfg
    rows = db.q("SELECT id, title, company, score, shortlist_chance, folder FROM jobs "
                "WHERE run_id=%s AND status='scored' ORDER BY score + COALESCE(shortlist_chance,0)/2 DESC",
                (run_id,))
    auto = perm(cfg, "auto_tailor")
    n = int(cfg["matching"].get("max_jobs_to_tailor", 5)) if auto else 0
    picks = [r for r in rows if not r.get("folder")][:n]
    ctx.step(f"{len(rows)} match(es) in this search; tailoring the best {len(picks)}" +
             ("" if auto else " (automatic tailoring is off in Permissions)"))
    jq.run_incr(run_id, "pending_tailor", len(picks))
    for r in picks:
        jq.enqueue("tailor", f"Tailor: {r['title'][:60]} @ {r['company'][:30]}", {"job_id": r["id"]},
                   ref=r["id"], run_id=run_id, parent_id=ctx.id)
    if not picks:
        start_digest(run_id)
    return {"matches": len(rows), "tailoring": len(picks)}


def h_tailor(ctx):
    jid = ctx.payload["job_id"]
    try:
        ctx.check()
        row = db.get_job(jid)
        ctx.step(f"Tailoring resume + cover letter for {row['title']} @ {row['company']}")
        folder = bot.tailor_job(ctx.cfg, jid, ctx.step, bot.make_llm(ctx.cfg), resume_text(ctx.cfg))
        if ctx.run_id:
            jq.run_incr(ctx.run_id, "tailored")
        return {"folder": folder.name}
    finally:
        if ctx.run_id and jq.run_done(ctx.run_id, "tailor", ctx.id) <= 0:
            start_digest(ctx.run_id)


def h_tailor_text(ctx):
    p = ctx.payload
    jid = bot.tailor_text(ctx.cfg, p["description"], p.get("url", ""), p.get("title", "Target role"),
                          p.get("company", "Company"), log=ctx.step)
    return {"job_id": jid}


def h_digest(ctx):
    run_id, cfg = ctx.run_id, ctx.cfg
    h = jq.run_get(run_id)
    rows = db.q("SELECT id, title, company, score, shortlist_chance, summary, analysis, status FROM jobs "
                "WHERE run_id=%s", (run_id,))
    matched = sorted([r for r in rows if r["status"] in ("scored", "ready") and r["score"] is not None],
                     key=lambda r: r["score"] + (r["shortlist_chance"] or 0) / 2, reverse=True)
    gaps = Counter(s.strip().lower() for r in matched for s in (r.get("analysis") or {}).get("skills_to_learn") or [])
    failed = sum(t["n"] for t in db.task_counts(run_id) if t["state"] == "failed")
    keys = ["found", "new", "analysed", "matched", "tailored", "skipped_experience", "skipped_stack",
            "skipped_prescreen", "left_for_later", "duplicate", "seen_before"]
    stats = {k: int(h.get(k, 0)) for k in keys} | {"matched": len(matched), "failed_tasks": failed}
    took = int(time.time()) - int(h.get("started") or time.time())
    digest = stats | {
        "top": [{"id": r["id"], "title": r["title"], "company": r["company"], "score": r["score"],
                 "chance": r["shortlist_chance"], "summary": (r["summary"] or "")[:200]} for r in matched[:5]],
        "skills": [s for s, _ in gaps.most_common(6)],
        "finished": db.now().strftime("%Y-%m-%d %H:%M"), "seconds": took}
    db.run_digest(run_id, digest)
    db.run_finish(run_id, "done", stats)
    text = (f"Search #{run_id} done in {took // 60} min: {stats['new']} new, {stats['analysed']} analysed by AI, "
            f"{stats['matched']} matched, {stats['tailored']} tailored" +
            (f", {failed} task(s) failed" if failed else ""))
    ctx.step(text)
    db.log(run_id, "✔ " + text)
    jq.emit("run", text, run=run_id)
    try:
        prep = auto_prepare(cfg, log=ctx.step)
        if prep.get("forms") or prep.get("emails"):
            msg = (f"Auto-apply: {prep['forms']} form(s) and {prep['emails']} email(s) prepared for your best "
                   "matches: approve them in To-do")
            db.log(run_id, msg)
            jq.emit("waiting", msg, run=run_id)
        digest["auto_apply"] = prep
    except Exception as e:  # noqa: BLE001 - never lose the digest because of it
        if isinstance(e, (jq.Cancelled, jq.Interrupted)):
            raise
        ctx.step(f"(auto-apply skipped: {e})")
    try:
        import skills
        skills.daily_report(cfg, bot.make_llm(cfg), ctx.step)
    except Exception as e:  # noqa: BLE001 - the report is a bonus
        if isinstance(e, (jq.Cancelled, jq.Interrupted)):
            raise
        ctx.step(f"(skills report skipped: {e})")
    return digest


def h_skills(ctx):
    import skills
    rep = skills.make_report(ctx.cfg, bot.make_llm(ctx.cfg), int(ctx.payload.get("days", 7)), ctx.step)
    return {"report_id": (rep or {}).get("id")}


SUGGEST_SCHEMA = {"type": "object", "properties": {
    "keywords": {"type": "array", "items": {"type": "string"}}, "why": {"type": "string"}},
    "required": ["keywords", "why"]}


def h_suggest(ctx):
    """The AI proposes search keywords. Nothing changes until you approve them in the app."""
    cfg = ctx.cfg
    current = cfg["search"].get("keywords") or []
    recent = db.q("SELECT title, score FROM jobs WHERE analysis IS NOT NULL ORDER BY first_seen DESC LIMIT 80")
    good = [r["title"] for r in recent if (r["score"] or 0) >= cfg["matching"]["min_score"]][:25]
    ctx.step(f"Looking at your resume and {len(good)} good match(es) so far")
    system = ("You help a software developer search job boards. Suggest 6 short search keywords "
              "(2-4 words, like 'node.js developer' or 'mern stack developer') that fit the candidate's "
              "REAL skills and experience level and would find jobs like the good matches. Do not "
              "repeat the current keywords. why: one sentence. JSON.")
    user = f"CURRENT KEYWORDS: {current}\nGOOD MATCHES SO FAR: {good}\n\nRESUME:\n{resume_text(cfg)[:3500]}"
    out = bot.make_llm(cfg).ask_json(system, user, schema=SUGGEST_SCHEMA, purpose="suggest search keywords")
    low = {c.lower() for c in current}
    kws = list(dict.fromkeys(k.strip().lower() for k in out.get("keywords") or []
                             if 2 < len(k.strip()) < 50 and k.strip().lower() not in low))[:8]
    ctx.step(f"Suggested: {', '.join(kws) or 'nothing new'} (waiting for your approval in the app)")
    return {"keywords": kws, "why": out.get("why", "")}


# ---------------- auto-apply: prepare applications for your best matches ----------------
OPEN_PREPARED = ("queued", "filling", "review", "drafting", "email_review", "needs_you")


def auto_prepare(cfg, log=print):
    """Your permission 'Prepare applications for my best matches automatically' (off by default).
    For the best recent matches it creates an application exactly like tapping Apply for me:
      form   -> a browser worker fills it and stops for your Submit (or submits, if you also allowed
                'submit those forms without asking me': only fully answered forms, no CAPTCHA, daily limit)
      email  -> the AI writes the email; it waits for your approval
      manual -> (LinkedIn / Naukri / Workday) it looks for the company's HR email, so you can email them
    It never touches a job you applied to, skipped, or whose application you cancelled."""
    out = {"forms": 0, "emails": 0, "find_hr": 0, "skipped_full": False}
    if not perm(cfg, "auto_apply", False):
        return out
    import mailer
    a = cfg.get("apply") or {}
    min_score, cap = int(a.get("auto_min_score", 75)), int(a.get("auto_max_per_run", 5))
    direct = perm(cfg, "auto_submit", False)
    waiting = db.q1(f"SELECT COUNT(*) n FROM applications WHERE state IN ({', '.join(['%s'] * len(OPEN_PREPARED))})",
                    OPEN_PREPARED)["n"]
    room = max(0, 2 * cap - waiting)            # don't pile up more than you can look at
    if room <= 0:
        out["skipped_full"] = True
        log(f"Auto-apply: {waiting} application(s) already wait for you: approve or dismiss them first")
        return out
    rows = db.q("SELECT * FROM jobs WHERE status IN ('scored','ready') AND score >= %s AND first_seen >= %s "
                "ORDER BY score + COALESCE(shortlist_chance,0)/2 DESC LIMIT 80",
                (min_score, db.now() - __import__("datetime").timedelta(days=14)))
    mail_ok = mailer.configured()
    for r in rows:
        if out["forms"] + out["emails"] >= min(cap, room):
            break
        if db.app_for_job(r["id"]):
            continue                            # applied, in progress or cancelled by you: never again
        job = bot.job_from_row(r)
        how = apply_bot.detect_method(job, r.get("analysis"))
        where = f"{r['title'][:60]} @ {r['company'][:30]}"
        if how["method"] == "manual":
            if out["find_hr"] < cap and not db.contacts("hr", r["id"]) and                     not db.tasks(ref=r["id"], kind="find_contacts", limit=1):
                jq.enqueue("find_contacts", f"Find HR email: {where}", {"job_id": r["id"]}, ref=r["id"])
                out["find_hr"] += 1
            continue
        if how["method"] == "email" and not mail_ok:
            continue
        mode = "auto" if direct and how["method"] == "form" else "review"
        app_id = db.app_create(r["id"], mode, how["method"])
        pid = db.approval_add("apply", "granted", ref=r["id"], via="auto-apply (your permission)",
                              info={"app_id": app_id, "title": r["title"], "company": r["company"],
                                    "method": how["method"], "target": how["target"], "mode": mode, "auto": True})
        db.app_update(app_id, approval_id=pid)
        apply_bot.Trace(app_id)("approved", "Prepared automatically for one of your best matches (score "
                                f"{r['score']}), with your 'auto-apply' permission #{pid}. " +
                                ("It submits only if every question is answered." if mode == "auto" else
                                 "Nothing is submitted or sent until you approve it."), mode=mode)
        db.update_job(r["id"], apply_method=how["method"], apply_target=how["target"][:500],
                      next_action=how["action"][:300])
        db.add_event(r["id"], "apply:auto", f"Prepared automatically ({how['method']}, {mode})")
        if how["method"] == "form":
            jq.enqueue("apply", f"Auto-apply: {where}", {"app_id": app_id}, ref=str(app_id))
            out["forms"] += 1
        else:
            jq.enqueue("draft_email", f"Auto-apply email: {where}", {"app_id": app_id, "to": how["target"]},
                       ref=str(app_id))
            out["emails"] += 1
        log(f"Auto-apply: prepared {how['method']} application for {where} (score {r['score']})")
    return out
