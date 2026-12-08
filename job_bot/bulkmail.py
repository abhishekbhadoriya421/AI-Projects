"""Email HR for many jobs at once: one tap in the app (Jobs -> "Email HR for all").

For every current match (or the jobs you selected) JobBot:
  1. picks the best HR address: the one in the posting, else one already found on the company website,
     else it looks for one now (find_contacts) and continues by itself when it finds one;
  2. writes the email from your resume (name, phone, LinkedIn, real experience: all pre-filled),
     attaches your tailored resume and cover letter PDFs, and ends with one line asking HR to refer you
     or forward your profile to the hiring manager;
  3. sends it, if you chose "send automatically", or leaves it in To-do where "Approve & send all"
     sends every draft with one tap.

Your one tap is recorded as one permission (action 'bulk_email') covering exactly the jobs listed.
Safety limits, always on:
  - at most `apply.max_per_day` applications are SENT per day (default 15); the rest wait in To-do as
    drafts for the next day,
  - sends are spaced 20-45 seconds apart (a burst of identical-looking emails gets a Gmail account flagged),
  - guessed addresses (careers@ / hr@ that nobody confirmed) are skipped unless you allow them,
  - an address is never emailed twice in 30 days, and addresses that asked not to be emailed never are,
  - jobs you already applied to, skipped or cancelled are left alone.
"""
import apply_bot
import db
import jobqueue as jq
import mailer

ORDER = {"high": 0, "medium": 1, "low": 2, "guess": 3}
MAX_PER_BATCH = 40


def _recently_emailed(addr):
    return bool(db.q1("SELECT id FROM emails WHERE to_addr=%s AND kind='application' AND state IN "
                      "('draft','approved','sending','sent') AND created >= DATE_SUB(%s, INTERVAL 30 DAY) LIMIT 1",
                      (addr.lower(), db.now())))


def best_address(row, include_guesses=False):
    """(address, where it came from, confidence) or (None, reason, None)."""
    import main
    how = apply_bot.detect_method(main.job_from_row(row), row.get("analysis"))
    cands = []
    if how["method"] == "email":
        cands.append((how["target"].lower(), "written in the job posting", "high"))
    for c in sorted(db.contacts("hr", row["id"]), key=lambda c: ORDER.get(c.get("confidence"), 9)):
        if c.get("email") and not c.get("do_not_contact"):
            cands.append((c["email"].lower(), c.get("source") or "found on the company website",
                          c.get("confidence") or "low"))
    for addr, src, conf in cands:
        if conf == "guess" and not include_guesses:
            continue
        if db.blocked_address(addr) or _recently_emailed(addr):
            continue
        return addr, src, conf
    if any(c[2] == "guess" for c in cands):
        return None, "only a guessed address (allow guesses to use it)", None
    if cands:
        return None, "every address was emailed in the last 30 days or asked not to be emailed", None
    if db.tasks(ref=row["id"], kind="find_contacts", limit=1):
        return None, "no HR address found on the company website", None
    return None, "lookup", None


def candidates(cfg, ids=None, include_guesses=False):
    """The jobs a bulk send would cover, each with the address it would use."""
    min_score = int((cfg.get("matching") or {}).get("min_score", 65))
    if ids:
        rows = db.q(f"SELECT * FROM jobs WHERE id IN ({', '.join(['%s'] * len(ids))})", tuple(ids))
    else:
        rows = db.q("SELECT * FROM jobs WHERE status IN ('scored','ready') AND COALESCE(score,0) >= %s "
                    "ORDER BY score + COALESCE(shortlist_chance,0)/2 DESC LIMIT 120", (min_score,))
    out = []
    for r in rows:
        item = {"id": r["id"], "title": r["title"], "company": r["company"], "score": r.get("score")}
        if r["status"] in ("applied", "interview", "offer", "rejected", "skipped"):
            out.append(item | {"state": "skip", "why": f"already {r['status']}"})
            continue
        if db.app_for_job(r["id"]):
            out.append(item | {"state": "skip", "why": "an application exists (open, sent or cancelled by you)"})
            continue
        addr, why, conf = best_address(r, include_guesses)
        if addr:
            out.append(item | {"state": "ready", "to": addr, "source": why, "confidence": conf})
        elif why == "lookup":
            out.append(item | {"state": "lookup", "why": "JobBot looks for the HR address first"})
        else:
            out.append(item | {"state": "skip", "why": why})
    return out


def slots_left(cfg):
    cap = int((cfg.get("apply") or {}).get("max_per_day", 15))
    return max(0, cap - int(db.submitted_today() or 0))


def start(cfg, ids, opts, via):
    """Your one tap. Returns a summary for the app."""
    if not mailer.configured():
        raise ValueError("Set up your email account first (More -> Email account).")
    if not jq.ok():
        raise ValueError("Redis is not running, so nothing can start. See Live.")
    items = candidates(cfg, ids, opts.get("include_guesses"))
    go = [i for i in items if i["state"] in ("ready", "lookup")][:MAX_PER_BATCH]
    if not go:
        return {"started": 0, "lookups": 0, "skipped": [i for i in items if i["state"] == "skip"],
                "message": "Nothing to send: no current job has a usable HR address"}
    batch = db.approval_add("bulk_email", "granted", ref=f"{len(go)} jobs", via=via,
                            info={"jobs": [i["id"] for i in go], "auto_send": bool(opts.get("auto_send")),
                                  "cover_letter": bool(opts.get("cover_letter", True)),
                                  "ask_referral": bool(opts.get("ask_referral", True)),
                                  "include_guesses": bool(opts.get("include_guesses"))})
    flags = {"batch": batch, "auto_send": bool(opts.get("auto_send")),
             "cover_letter": bool(opts.get("cover_letter", True)), "ask_referral": bool(opts.get("ask_referral", True)),
             "include_guesses": bool(opts.get("include_guesses"))}
    started = lookups = 0
    for i in go:
        if i["state"] == "ready":
            start_one(db.get_job(i["id"]), i["to"], i["source"], flags, via)
            started += 1
        else:
            jq.enqueue("find_contacts", f"Find HR email (bulk): {i['title'][:50]} @ {i['company'][:25]}",
                       {"job_id": i["id"], **flags}, ref=i["id"])
            lookups += 1
    left = slots_left(cfg)
    msg = f"Writing {started} email(s)" + (f"; looking up HR addresses for {lookups} more" if lookups else "")
    if flags["auto_send"]:
        msg += (f". They are sent as soon as each is written (up to {left} today, spaced out); the rest wait "
                "in To-do for tomorrow" if left < started + lookups else ". They are sent as soon as each is written")
    else:
        msg += ". Then tap 'Approve & send all' in To-do"
    return {"started": started, "lookups": lookups, "batch": batch, "message": msg,
            "skipped": [i for i in items if i["state"] == "skip"]}


def start_one(row, to, source, flags, via):
    app_id = db.app_create(row["id"], "review", "email")
    pid = db.approval_add("apply", "granted", ref=row["id"], via=via,
                          info={"app_id": app_id, "title": row["title"], "company": row["company"], "method": "email",
                                "target": to, "address_source": source, "bulk": flags["batch"],
                                "auto_send": flags["auto_send"]})
    db.app_update(app_id, approval_id=pid)
    apply_bot.Trace(app_id)("approved", f"Part of your one-tap bulk email (permission #{flags['batch']}): email {to} "
                                        f"({source}). " + ("Sent as soon as it is written." if flags["auto_send"] else
                                                           "Waits for your approval in To-do."), target=to)
    db.update_job(row["id"], apply_method="email", apply_target=to[:500],
                  next_action=f"Bulk email to {to}"[:300])
    db.add_event(row["id"], "apply:bulk", f"Bulk email to HR at {to}")
    return jq.enqueue("draft_email", f"Bulk email: {row['title'][:50]} @ {row['company'][:25]}",
                      {"app_id": app_id, "to": to, **flags}, ref=str(app_id))


def after_lookup(ctx, row):
    """Called when a bulk lookup finishes: continue with the best address, if there is one."""
    p = ctx.payload
    if not db.q1("SELECT id FROM approvals WHERE id=%s AND action='bulk_email' AND decision='granted'",
                 (p["batch"],)):
        return None
    if db.app_for_job(row["id"]) or row["status"] in ("applied", "interview", "offer", "rejected", "skipped"):
        return None
    addr, why, _ = best_address(row, p.get("include_guesses"))
    if not addr:
        ctx.step(f"Bulk email: skipped ({why})")
        return None
    ctx.step(f"Bulk email: continuing with {addr} ({why})")
    flags = {k: p.get(k) for k in ("batch", "auto_send", "cover_letter", "ask_referral", "include_guesses")}
    return start_one(row, addr, why, flags, "one-tap bulk email")


def auto_send_ok(payload):
    """True if this draft belongs to a bulk send you allowed to send automatically."""
    if not payload.get("auto_send") or not payload.get("batch"):
        return False
    a = db.q1("SELECT decision, info FROM approvals WHERE id=%s AND action='bulk_email'", (payload["batch"],))
    return bool(a and a["decision"] == "granted" and (a.get("info") or {}).get("auto_send"))


def approve_all(via, ids=None):
    """'Approve & send all' in To-do: every application / follow-up / referral draft waiting for you."""
    if ids:
        rows = db.q(f"SELECT id FROM emails WHERE state IN ('draft','failed') AND id IN "
                    f"({', '.join(['%s'] * len(ids))}) ORDER BY id", tuple(ids))
    else:
        rows = db.q("SELECT id FROM emails WHERE state IN ('draft','failed') AND kind IN ('application','followup',"
                    "'referral') ORDER BY id")
    sent, errors = 0, []
    for r in rows:
        try:
            mailer.approve(r["id"], via, pace=True)
            sent += 1
        except ValueError as e:
            errors.append({"email_id": r["id"], "error": str(e)})
    return {"approved": sent, "errors": errors}
