"""Apply by email from your own mailbox, only with your permission.

  1. draft  (AI worker)   the AI writes a short application email; your tailored resume is attached.
                          Nothing is sent. The application waits in the app ("Approvals").
  2. you read it, edit it if you like, and tap Approve & send. JobBot stores your approval with a
     fingerprint (SHA-256) of the exact recipient, subject, text and attachments.
  3. send   (mail worker) sends it over SMTP only if the email still matches that fingerprint
                          (any later edit needs a new approval), then marks the job Applied.

Your mailbox login stays on this laptop (data/mail.json, never in git or in the app's responses), and the
app password is stored encrypted with your Windows account (security.py), so a copy of the file (OneDrive,
a backup) can't be used. If the mail server or address is changed, the saved password is dropped: it is
only ever sent to the server you typed it for.
Gmail: turn on 2-step verification, create an App Password (Google Account -> Security -> App
passwords) and use it here instead of your normal password.
"""
import hashlib
import json
import re
import smtplib
import ssl
import random
import time
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
from pathlib import Path

import agent
import apply_bot
import db
import security
import utils

ROOT = Path(__file__).parent
SETTINGS = ROOT / "data" / "mail.json"
DEFAULTS = {"address": "", "display_name": "", "smtp_host": "smtp.gmail.com", "smtp_port": 587,
            "security": "starttls", "app_password": "", "attach_cover_letter": False,
            # reading job emails (inbox.py): same Gmail address and app password, over IMAP
            "imap_host": "imap.gmail.com", "imap_port": 993, "inbox_every_minutes": 60, "inbox_days": 7,
            # outreach (outreach.py): follow-ups, referral requests, replies
            "followup_days": 5, "outreach_max_per_day": 10, "hunter_api_key": "", "college": ""}
SECRETS = ("app_password", "hunter_api_key")
# where the password is sent: if any of these change, the saved password is dropped (enter it again)
PASSWORD_BOUND = ("address", "smtp_host", "smtp_port", "security", "imap_host", "imap_port")
LOCAL = ("127.0.0.1", "localhost", "::1")
_problem = {"text": ""}


# ---------------- your mailbox settings ----------------
def _write(s):
    stored = {k: (security.protect(v) if k in SECRETS and v else v) for k, v in s.items()}
    security.write_atomic(SETTINGS, json.dumps(stored, indent=2))


def load():
    """Your settings with the secrets decrypted (in memory only)."""
    s = dict(DEFAULTS)
    if not SETTINGS.exists():
        return s
    raw = json.loads(SETTINGS.read_text(encoding="utf-8"))
    s |= raw
    plain_on_disk = False
    _problem["text"] = ""
    for k in SECRETS:
        v = raw.get(k) or ""
        try:
            s[k] = security.unprotect(v)
        except security.SecretError as e:
            s[k], _problem["text"] = "", str(e)
        plain_on_disk |= bool(v) and not security.is_protected(v)
    if plain_on_disk and security.DPAPI:            # saved by an older JobBot: encrypt it now
        try:
            _write(s)
        except OSError:
            pass
    return s


def public():
    s = load()
    return {k: v for k, v in s.items() if k not in SECRETS} | {
        "has_password": bool(s.get("app_password")), "has_hunter_key": bool(s.get("hunter_api_key")),
        "configured": configured(s), "encrypted": security.DPAPI, "problem": _problem["text"]}


def configured(s=None):
    s = s or load()
    return bool(s.get("address") and s.get("smtp_host") and
                (s.get("app_password") or s.get("smtp_host") in LOCAL))


def save(new):
    old = load()
    s = dict(old)
    for k in DEFAULTS:
        if k in new and new[k] is not None:
            if k in SECRETS and not str(new[k]).strip():
                continue                      # empty = keep the stored password / key
            v = new[k].strip() if isinstance(new[k], str) else new[k]
            if isinstance(DEFAULTS[k], bool):
                v = bool(v)
            elif isinstance(DEFAULTS[k], str):
                v = re.sub(r"[\r\n\t]+", " ", str(v)).strip()[:300]     # no header injection via line breaks
            s[k] = v
    try:
        s["smtp_port"] = max(1, min(65535, int(s.get("smtp_port") or 587)))
        for k, lo, hi in (("imap_port", 1, 65535), ("inbox_every_minutes", 0, 1440), ("inbox_days", 1, 60),
                          ("followup_days", 0, 30), ("outreach_max_per_day", 0, 50)):
            s[k] = max(lo, min(hi, int(s.get(k) if s.get(k) not in (None, "") else DEFAULTS[k])))
    except (TypeError, ValueError):
        raise ValueError("Ports, minutes and days must be whole numbers") from None
    s["address"] = s["address"].lower()
    if s["address"] and not apply_bot.EMAIL_RE.fullmatch(s["address"]):
        raise ValueError("That is not a valid email address")
    for k in ("smtp_host", "imap_host"):
        if s[k] and not re.fullmatch(r"[A-Za-z0-9.-]{1,253}", s[k]):
            raise ValueError(f"{k.replace('_', ' ').upper()}: only a host name, like smtp.gmail.com")
    if s["security"] not in ("starttls", "ssl", "none"):
        raise ValueError("security must be starttls, ssl or none")
    if s["security"] == "none" and s["smtp_host"] not in LOCAL:
        raise ValueError("Unencrypted SMTP is only allowed to this laptop (testing). Use starttls or ssl.")
    # Never send a saved password to a server (or for an address) it wasn't typed for: someone with your
    # access key could otherwise point JobBot at their own server and capture it.
    cleared = False
    if old.get("app_password") and not str(new.get("app_password") or "").strip() and any(
            str(s.get(k)) != str(old.get(k)) for k in PASSWORD_BOUND):
        s["app_password"], cleared = "", True
    _write(s)
    return public() | {"password_cleared": cleared}


# ---------------- the fingerprint you approve ----------------
def _file_sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def content_hash(e):
    files = []
    for a in e.get("attachments") or []:
        p = Path(a["path"])
        files.append([a["name"], _file_sha(p) if p.exists() else "missing"])
    blob = json.dumps([e["to_addr"].strip().lower(), e["subject"], e["body"], files], ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


# ---------------- 1. draft (AI) ----------------
EMAIL_SCHEMA = {"type": "object", "properties": {"subject": {"type": "string"}, "body": {"type": "string"}},
                "required": ["subject", "body"]}
PLACEHOLDER = re.compile(r"\[(your |candidate'?s? )?(name|phone|email|number|linkedin)[^\]]*\]", re.I)
# "Subject: ..." / "To: ..." lines the AI sometimes repeats at the top of the body (also **Subject:**)
HEADER_LINE = re.compile(r"^\s*[*_]*\s*(subject|to|from|cc|bcc)\s*[*_]*\s*:\s*[*_]*\s*(.*?)\s*[*_]*\s*$", re.I)


def strip_headers(body):
    """Remove header lines from the top of the body; returns (body, {"subject": ...})."""
    lines, found = body.splitlines(), {}
    while lines and (not lines[0].strip() or HEADER_LINE.match(lines[0])):
        m = HEADER_LINE.match(lines.pop(0))
        if m:
            found[m.group(1).lower()] = m.group(2)
    return "\n".join(lines).strip(), found


def write_draft(cfg, row, prof, resume, cover_text, llm, ask_referral=False, cover_attached=False):
    a = row.get("analysis") or {}
    name = prof.get("full_name") or ""
    system = ("Write a short, professional job application email in the first person, for the candidate. "
              "90-170 words. Mention the role and the company, 2-3 concrete points where the candidate's "
              "REAL experience matches the job (only facts from the resume), say the resume is attached, "
              "and close politely with the candidate's name, phone and LinkedIn. If the posting asks for a "
              "specific subject line or specific information, follow it exactly. Never invent experience, "
              "numbers, employers or skills. No placeholders. subject: a clear subject line. JSON.")
    if cover_attached:
        system += " Say that the resume AND a cover letter are attached."
    if ask_referral:
        system += (" Just before the closing, add ONE polite sentence: if they are not the right person, could "
                   "they refer the candidate for this role or forward the profile to the hiring manager.")
    user = (f"JOB:\n{agent._job_text(utils_job(row))[:3500]}\n\nHOW THE POSTING SAYS TO APPLY: "
            f"{a.get('how_to_apply') or '(not stated)'}\n\nCANDIDATE: {name} · {prof.get('phone', '')} · "
            f"{prof.get('linkedin', '')}\n\nRESUME:\n{resume}\n\nCOVER LETTER (reference):\n{cover_text[:1500]}")
    out = llm.ask_json(system, user, schema=EMAIL_SCHEMA, purpose="write application email")
    forbidden = agent.forbidden_terms(resume, a)
    body, head = strip_headers(out.get("body", "").strip())
    body, removed = agent.sanitize(body, resume, forbidden)
    body, made_up = agent.drop_unsupported_numbers(body, resume, agent._job_text(utils_job(row)),
                                                   prof.get("phone", ""), prof.get("linkedin", ""),
                                                   cfg["profile"].get("years_experience", ""))
    removed += made_up
    fill = {"name": name, "phone": prof.get("phone", ""), "email": prof.get("email", ""),
            "number": prof.get("phone", ""), "linkedin": prof.get("linkedin", "")}
    body = PLACEHOLDER.sub(lambda m: fill.get(m.group(2).lower(), m.group(0)), body)
    subject = (out.get("subject") or head.get("subject") or f"Application: {row['title']} - {name}").strip()[:300]
    return subject, body, removed


def utils_job(row):
    import main
    return main.job_from_row(row)


def h_draft(ctx):
    """Worker handler: write the email (never sends)."""
    import main
    app = db.app_get(int(ctx.payload["app_id"]))
    if not app or app["state"] in ("cancelled", "submitted"):
        return {"skipped": "application cancelled or done"}
    if not apply_bot.permission_for(app):
        raise apply_bot.blocked(app, ctx, apply_bot.NO_PERMISSION)
    row = db.get_job(app["job_id"])
    trace = apply_bot.Trace(app["id"], ctx)
    last = db.q1("SELECT to_addr FROM emails WHERE app_id=%s ORDER BY id DESC LIMIT 1", (app["id"],))
    to = (ctx.payload.get("to") or (last or {}).get("to_addr") or row.get("apply_target") or "").strip()
    if not apply_bot.EMAIL_RE.fullmatch(to):
        raise ValueError(f"No valid application email address for this job ({to or 'none found'}).")
    trace("start", f"Preparing an application email to {to} for {row['title']} @ {row['company']}", to=to)
    db.app_update(app["id"], state="drafting", started=db.now(), error=None)
    cfg = ctx.cfg
    row, pdf, cover_pdf, cover_text = apply_bot.ensure_files(cfg, row, lambda m: trace("files", m))
    resume = utils.load_resume(cfg["profile"]["resume_file"])
    prof = apply_bot.applicant(cfg, resume)
    ctx.check()
    trace("draft", "The AI is writing the email from your resume and the job posting")
    p = ctx.payload
    with_cover = bool(p.get("cover_letter")) or bool(load().get("attach_cover_letter"))
    subject, body, removed = write_draft(cfg, row, prof, resume, cover_text, main.make_llm(cfg),
                                         ask_referral=bool(p.get("ask_referral")), cover_attached=with_cover)
    if removed:
        trace("honesty", f"Removed {len(removed)} sentence(s) your resume doesn't back up (a skill you don't "
                         "list, or a number the AI made up)", removed=removed)
    person = utils.slug(prof.get("full_name") or "Resume", 30)
    att = [{"name": f"{person}_Resume.pdf", "path": str(pdf)}]
    if with_cover:
        att.append({"name": f"{person}_Cover_Letter.pdf", "path": str(cover_pdf)})
    db.x("UPDATE emails SET state='replaced', updated=%s WHERE app_id=%s AND state IN ('draft','failed')",
         (db.now(), app["id"]))
    eid = db.email_create(row["id"], app["id"], to, subject, body, att)
    db.app_update(app["id"], state="email_review", email_id=eid, finished=db.now())
    db.add_event(row["id"], "email:drafted", f"to {to}: {subject}")
    import bulkmail
    if bulkmail.auto_send_ok(p):
        waiting = db.q1("SELECT COUNT(*) n FROM emails WHERE kind='application' AND state IN ('approved','sending')")["n"]
        if bulkmail.slots_left(cfg) - waiting > 0:
            trace("approved", f"Sending by itself: part of your one-tap bulk email (permission #{p['batch']})",
                  email_id=eid)
            approve(eid, f"one-tap bulk email (permission #{p['batch']})", pace=True)
            return {"email_id": eid, "auto_sent": True}
        trace("waiting", "Today's sending limit is reached: this draft waits in To-do (tap Approve & send all "
                         "tomorrow, or raise the limit in Settings)", email_id=eid)
        return {"email_id": eid, "auto_sent": False}
    trace("waiting", f"Draft ready: \"{subject}\". Waiting for you to read and approve it (nothing is sent "
                     "until you do)", email_id=eid, subject=subject, to=to)
    return {"email_id": eid}


# ---------------- 2. your edits and your approval ----------------
def kind_label(e):
    return {"application": "Application email", "followup": "Follow-up email", "referral": "Referral request",
            "reply": "Reply"}.get(e.get("kind") or "application", "Email")


def edit(eid, to=None, subject=None, body=None, via=""):
    """Your changes to a draft. An email that was approved but not sent yet goes back to draft."""
    e = db.email_get(eid)
    if not e:
        raise ValueError("Email not found")
    if e["state"] not in ("draft", "failed", "approved"):
        raise ValueError(f"This email is '{e['state']}' and can't be edited")
    f = {}
    if to is not None:
        to = to.strip()
        if not apply_bot.EMAIL_RE.fullmatch(to):
            raise ValueError("That is not a valid email address")
        f["to_addr"] = to
    if subject is not None:
        f["subject"] = subject.strip()[:300]
    if body is not None:
        f["body"] = body.strip()
    if not f:
        return e
    if e["state"] == "approved":
        db.approval_add("send_email", "revoked", ref=eid, via=via, info={"why": "you edited the email"})
        f |= {"state": "draft", "approval_id": None, "approved_hash": None}
        if e.get("app_id"):
            db.app_update(e["app_id"], state="email_review")
    db.email_update(eid, **f)
    if e.get("app_id"):
        apply_bot.Trace(e["app_id"])("edited", "You edited the email: " + ", ".join(
            k.replace("to_addr", "recipient") for k in f if k in ("to_addr", "subject", "body")))
    return db.email_get(eid)


def cancel(eid, via=""):
    e = db.email_get(eid)
    if not e:
        raise ValueError("Email not found")
    if e["state"] in ("sent", "sending"):
        raise ValueError(f"This email is already {e['state']}")
    db.email_update(eid, state="cancelled")
    db.approval_add("send_email", "denied", ref=eid, via=via, info={"to": e["to_addr"]})
    if e.get("app_id"):
        db.app_update(e["app_id"], state="cancelled", finished=db.now())
        apply_bot.Trace(e["app_id"])("cancelled", "You cancelled this email. Nothing was sent.")
    return {"ok": True}


def approve(eid, via="", pace=False):
    """Record your approval of this exact email and queue it for sending."""
    import jobqueue as jq
    e = db.email_get(eid)
    if not e:
        raise ValueError("Email not found")
    if e["state"] not in ("draft", "failed"):
        raise ValueError(f"This email is '{e['state']}'")
    if not configured():
        raise ValueError("Set up your email account first: Settings -> Email.")
    if db.blocked_address(e["to_addr"]):
        raise ValueError(f"{e['to_addr']} asked not to be emailed (or you blocked it). This email can't be sent.")
    gone = [a["name"] for a in e.get("attachments") or [] if not Path(a["path"]).exists()]
    if gone:
        raise ValueError(f"Attachment missing ({', '.join(gone)}): tap 'New draft' to recreate it.")
    h = content_hash(e)
    aid = db.approval_add("send_email", "granted", ref=eid, content_hash=h, via=via,
                          info={"to": e["to_addr"], "subject": e["subject"],
                                "attachments": [a["name"] for a in e.get("attachments") or []],
                                "job": e.get("job_id")})
    db.email_update(eid, state="approved", approval_id=aid, approved_hash=h, error=None)
    if e.get("app_id"):
        db.app_update(e["app_id"], state="sending")
        apply_bot.Trace(e["app_id"])("approved", f"You approved sending this email to {e['to_addr']} "
                                                 f"(permission #{aid}, fingerprint {h[:12]}…)", approval=aid)
    tid = jq.enqueue("send_email", f"Send email to {e['to_addr'][:60]}", {"email_id": eid, "pace": pace},
                     ref=str(eid), urgent=not pace)
    return {"approval_id": aid, "task_id": tid}


# ---------------- 3. send (SMTP) ----------------
def smtp_send(msg, s):
    host, port = s["smtp_host"], int(s["smtp_port"])
    if s["security"] == "ssl":
        smtp = smtplib.SMTP_SSL(host, port, timeout=40, context=ssl.create_default_context())
    else:
        smtp = smtplib.SMTP(host, port, timeout=40)
    with smtp:
        smtp.ehlo()
        if s["security"] == "starttls":
            smtp.starttls(context=ssl.create_default_context())
            smtp.ehlo()
        elif host not in LOCAL:
            raise RuntimeError("Refusing to send without encryption to a remote server.")
        if s.get("app_password"):
            smtp.login(s["address"], s["app_password"])
        smtp.send_message(msg)


def build_message(e, s):
    msg = EmailMessage()
    msg["From"] = formataddr((s.get("display_name") or "", s["address"]))
    msg["To"] = e["to_addr"]
    msg["Subject"] = e["subject"]
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=s["address"].split("@")[-1])
    if e.get("in_reply_to"):                 # a follow-up or a reply stays in the same conversation
        msg["In-Reply-To"] = e["in_reply_to"]
        msg["References"] = e["in_reply_to"]
    msg.set_content(e["body"])
    for a in e.get("attachments") or []:
        data = Path(a["path"]).read_bytes()
        msg.add_attachment(data, maintype="application", subtype="pdf", filename=a["name"])
    return msg


def h_send(ctx):
    """Worker handler: sends only an email you approved, unchanged since."""
    import jobqueue as jq
    eid = int(ctx.payload["email_id"])
    e = db.email_get(eid)
    if not e:
        return {"skipped": "email not found"}
    if e["state"] == "sent":
        return {"skipped": "already sent"}
    if e["state"] != "approved" or not e.get("approved_hash"):
        raise jq.NeedsPermission("You haven't approved this email.")
    appr = db.approval_get(e["approval_id"]) if e.get("approval_id") else None
    if not appr or appr["decision"] != "granted" or appr["content_hash"] != e["approved_hash"]:
        raise jq.NeedsPermission("No matching approval found for this email.")
    if content_hash(e) != e["approved_hash"]:
        # someone/something changed the text, recipient or attachment after you approved it: not sent
        db.email_update(eid, state="draft", approved_hash=None, approval_id=None,
                        error="Changed after you approved it: check it and approve again.")
        db.approval_add("send_email", "revoked", ref=eid, via="JobBot (safety check)",
                        info={"why": "the email changed after you approved it (fingerprint mismatch)",
                              "approved": e["approved_hash"][:12], "now": content_hash(e)[:12]})
        if e.get("app_id"):
            db.app_update(e["app_id"], state="email_review")
            apply_bot.Trace(e["app_id"], ctx)("blocked", "Not sent: the email changed after you approved it "
                                                       "(fingerprint mismatch). Check it and approve again.")
        raise jq.NeedsPermission("The email changed after you approved it: approve it again.")
    s = load()
    if not configured(s):
        raise jq.NeedsPermission("Set up your email account in Settings -> Email first.")
    trace = apply_bot.Trace(e["app_id"], ctx) if e.get("app_id") else (lambda *a, **k: ctx.step(a[1]))
    cfg = ctx.cfg
    if e.get("app_id") and not apply_bot.take_submit_slot(cfg):
        msg = (f"Not sent: the daily limit of {cfg.get('apply', {}).get('max_per_day', 15)} applications is "
               "reached. Approve it again tomorrow (or raise the limit in Settings).")
        db.email_update(eid, state="failed", error=msg)
        db.app_update(e["app_id"], state="email_review", error=msg)
        trace("waiting", msg)
        raise jq.NeedsPermission(msg)
    if not e.get("app_id"):
        cap = int(s.get("outreach_max_per_day") or 0)
        if db.outreach_sent_today() >= cap:
            msg = (f"Not sent: the daily limit of {cap} follow-up / referral / reply emails is reached. "
                   "Approve it again tomorrow (or raise the limit in Email account).")
            db.email_update(eid, state="failed", error=msg)
            raise jq.NeedsPermission(msg)
    if db.blocked_address(e["to_addr"]):
        db.email_update(eid, state="cancelled", error="This address asked not to be emailed.")
        raise jq.NeedsPermission(f"{e['to_addr']} asked not to be emailed: not sent.")
    if ctx.payload.get("pace"):           # bulk: never a burst of emails (Gmail flags that as spam)
        wait = random.randint(20, 45)
        ctx.step(f"Waiting {wait} s before sending (bulk emails are spaced out)")
        for _ in range(wait):
            time.sleep(1)
            ctx.check()
    ctx.check()
    db.email_update(eid, state="sending")
    msg = build_message(e, s)
    trace("send", f"Connecting to {s['smtp_host']}:{s['smtp_port']} ({s['security']}) as {s['address']}")
    try:
        smtp_send(msg, s)
    except Exception as ex:
        db.email_update(eid, state="failed", error=f"{type(ex).__name__}: {ex}"[:1000])
        if e.get("app_id"):
            apply_bot.release_submit_slot()
            db.app_update(e["app_id"], state="failed", error=f"Email not sent: {ex}"[:500], finished=db.now())
        trace("failed", f"Not sent: {type(ex).__name__}: {ex}")
        raise
    db.email_update(eid, state="sent", sent_at=db.now(), message_id=msg["Message-ID"])
    kind = e.get("kind") or "application"
    if e.get("app_id"):
        db.app_update(e["app_id"], state="submitted", finished=db.now())
    if e.get("job_id") and kind == "application":
        db.update_job(e["job_id"], status="applied", note=f"Applied by email to {e['to_addr']} (JobBot)")
    if e.get("job_id"):
        db.add_event(e["job_id"], f"email:{kind}-sent", f"to {e['to_addr']}")
    if e.get("contact_id"):
        db.contact_update(e["contact_id"], status="sent", email_id=eid)
    if e.get("inbox_id"):
        db.x("UPDATE inbox_mails SET state='done' WHERE id=%s", (e["inbox_id"],))
    trace("sent", f"Sent to {e['to_addr']} from {s['address']}. A copy is in your mailbox's Sent folder.",
          message_id=msg["Message-ID"])
    return {"sent": True, "message_id": msg["Message-ID"]}


def send_test(via=""):
    """'Send me a test email' button: to your own address only."""
    s = load()
    if not configured(s):
        raise ValueError("Fill in your address and app password first.")
    db.approval_add("send_test_email", "granted", ref=s["address"], via=via, info={"to": s["address"]})
    msg = EmailMessage()
    msg["From"] = formataddr((s.get("display_name") or "", s["address"]))
    msg["To"] = s["address"]
    msg["Subject"] = "JobBot test email"
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=s["address"].split("@")[-1])
    msg.set_content("JobBot can send email from your account. Nothing is sent to employers unless you "
                    "approve each email in the app.")
    smtp_send(msg, s)
    return {"ok": True, "to": s["address"]}
