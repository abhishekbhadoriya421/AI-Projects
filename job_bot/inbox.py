"""Read job emails from your Gmail inbox (read-only: nothing is marked read, moved or deleted).

Uses the same Gmail address and app password as sending (IMAP, imap.gmail.com:993). Every hour (Email
account -> "Check my inbox every N minutes"), if you turned on the permission "Read job emails in my
inbox", JobBot looks at the last few days of mail and sorts each job email:

  job_alert   LinkedIn / Naukri / Indeed... job alerts: every job in it is added to Jobs (and analysed
              by the AI like any other job). You apply on LinkedIn / Naukri yourself, or email HR.
  reply       an answer to an email JobBot sent for you (linked to that job)
  interview   an interview invitation or next-round email -> the job is marked Interview
  rejection   "unfortunately..." -> the job is marked Rejected
  recruiter   a recruiter or company writing to you about a role

Interviews, replies and recruiter emails show on Home (Job emails) with "Draft a reply". Nothing is
ever sent without your approval. Mail that isn't about jobs is skipped and not stored (only a
fingerprint, so it isn't read twice). A reply is sorted by what the person wrote, not by your own
email quoted below it.
"""
import email
import hashlib
import imaplib
import re
import time
from datetime import datetime, timedelta
from email import policy
from email.utils import parseaddr, parsedate_to_datetime
from urllib.parse import unquote

import requests

import apply_bot
import db
import mailer
import utils
from job_sources import BROWSER_UA, NAUKRI_HEADERS, clean_html

ALERT_SENDERS = re.compile(r"linkedin\.com|naukri\.com|naukrigulf|indeed\.|foundit\.|monsterindia|instahyre|"
                           r"iimjobs|hirist|cutshort|wellfound|glassdoor|apna\.co|shine\.com|timesjobs", re.I)
GMAIL_QUERY = ("(from:linkedin.com OR from:naukri.com OR from:indeed.com OR from:foundit.in OR from:instahyre.com "
               "OR from:iimjobs.com OR from:hirist.tech OR from:cutshort.io OR from:glassdoor.com OR from:shine.com "
               "OR subject:interview OR subject:application OR subject:applied OR subject:job OR subject:jobs "
               "OR subject:hiring OR subject:opportunity OR subject:opening OR subject:position OR subject:role "
               "OR subject:resume OR subject:CV OR subject:referral OR subject:shortlisted OR subject:candidature "
               "OR subject:assessment OR from:mailer-daemon OR from:postmaster OR subject:undeliverable "
               "OR subject:delivery)")
NOREPLY = re.compile(r"no-?reply|do-?not-?reply|notification|newsletter|digest|marketing|updates?@|news@|"
                     r"alerts?@|mailer|info@", re.I)
REJECTION = re.compile(r"unfortunately|regret to inform|not (be )?moving forward|decided to (move|proceed) forward "
                       r"with other|other candidates|not been (selected|shortlisted)|position has been filled|"
                       r"will not be proceeding|not a (good )?fit at this time|unable to offer", re.I)
INTERVIEW = re.compile(r"\binterview\b|schedule (a|the) (call|meeting|discussion)|next round|technical round|"
                       r"assessment link|coding (test|challenge|round)|your availability|shortlisted|"
                       r"(calendly|meet\.google|zoom\.us|teams\.microsoft)", re.I)
RECRUITER = re.compile(r"opportunit|opening|position|\brole\b|hiring|job description|\bJD\b|your profile|"
                       r"resume|\bCV\b|interested|candidature|requirement|vacancy|notice period|current ctc", re.I)
JOBBY = re.compile(r"application|applied|position|role|candidate|candidature|job|opening|resume|cv\b", re.I)
STOP = re.compile(r"\b(unsubscribe me|stop (emailing|contacting|sending)|remove me|do not (email|contact)|"
                  r"don'?t (email|contact) me)\b", re.I)
LI_JOB = re.compile(r"linkedin\.com/(?:comm/)?jobs/view/(?:[^/?\s\"'<>]*?-)?(\d{6,})")
NK_JOB = re.compile(r"naukri\.com/(job-listings-[a-z0-9-]+?-(\d{9,}))(?=[^a-z0-9-]|$)", re.I)
# where the earlier messages quoted in a reply start: "On Mon, 1 Dec 2026, X <x@y.com> wrote:" (may wrap)
QUOTE_HEADER = re.compile(r"(?:^|\s)On\s.{5,300}?\bwrote:\s*$", re.S)
BOUNCE_FROM = re.compile(r"mailer-daemon|postmaster|mail delivery", re.I)
ADDR = re.compile(r"[\w.+'-]+@[\w-]+(?:\.[\w-]+)+")
HEADERS_ONLY = "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID FROM DATE SUBJECT)])"


# ---------------- reading the mailbox ----------------
def connect(s=None):
    s = s or mailer.load()
    if not mailer.configured(s) or not s.get("app_password"):
        raise ValueError("Set up your Gmail address and app password first (More -> Email account).")
    m = imaplib.IMAP4_SSL(s.get("imap_host") or "imap.gmail.com", int(s.get("imap_port") or 993), timeout=40)
    m.login(s["address"], s["app_password"])
    return m


def test():
    """Email account -> 'Test inbox access': logs in and counts the last 7 days of mail."""
    m = connect()
    try:
        m.select("INBOX", readonly=True)
        typ, data = m.uid("search", None, "SINCE", (datetime.now() - timedelta(days=7)).strftime("%d-%b-%Y"))
        return {"ok": True, "messages_last_7_days": len((data[0] or b"").split())}
    finally:
        m.logout()


def search(m, s, days):
    gmail = "gmail" in (s.get("imap_host") or "")
    uids = []
    if gmail:
        queries = [f"newer_than:{days}d {GMAIL_QUERY}"]
        sent_to = [r["to_addr"] for r in db.q(
            "SELECT DISTINCT to_addr FROM emails WHERE state='sent' AND sent_at >= DATE_SUB(%s, INTERVAL 45 DAY) "
            "LIMIT 40", (db.now(),))]
        if sent_to:   # replies from anyone JobBot emailed for you
            queries.append(f"newer_than:{days}d from:(" + " OR ".join(sent_to) + ")")
        for q in queries:
            typ, data = m.uid("search", None, "X-GM-RAW", '"' + q.replace('"', "") + '"')
            if typ == "OK":
                uids += (data[0] or b"").split()
    else:
        typ, data = m.uid("search", None, "SINCE", (datetime.now() - timedelta(days=days)).strftime("%d-%b-%Y"))
        uids = (data[0] or b"").split() if typ == "OK" else []
    return list(dict.fromkeys(uids))[-250:]


def parse_bounce(msg, frm, frm_name):
    """A "message not delivered" report (DSN) -> (failed addresses, Message-IDs of the original mail,
    reason), or None if this isn't a bounce."""
    if not (BOUNCE_FROM.search(f"{frm} {frm_name}") or msg.get_content_type() == "multipart/report"):
        return None
    addrs, ids, reason = set(), set(), ""
    for h in msg.get_all("X-Failed-Recipients") or []:
        addrs |= {a.lower() for a in ADDR.findall(str(h))}
    for part in msg.walk():
        ct = part.get_content_type()
        if ct == "message/delivery-status":
            for block in part.get_payload() or []:
                for key in ("Final-Recipient", "Original-Recipient"):
                    if block.get(key):
                        addrs |= {a.lower() for a in ADDR.findall(str(block.get(key)))}
                if block.get("Diagnostic-Code") and not reason:
                    reason = re.sub(r"^\s*smtp;\s*", "", str(block.get("Diagnostic-Code")), flags=re.I)
        elif ct in ("message/rfc822", "text/rfc822-headers"):
            inner = part.get_payload()
            inner = inner[0] if isinstance(inner, list) and inner else inner
            if hasattr(inner, "get"):
                raw = str(inner.get("Message-ID") or "")
            else:
                m = re.search(r"^Message-ID:\s*(<[^>]+>)", str(inner), re.I | re.M)
                raw = m.group(1) if m else ""
            ids |= set(re.findall(r"<[^>]+>", raw))
    if not reason:   # Gmail's text part: "The response from the remote server was: 554 5.7.1 ..."
        plain, _ = body_text(msg)
        m = re.search(r"response (?:from the remote server )?was:\s*(.+)", plain or "", re.I)
        reason = m.group(1).strip() if m else ""
        if not addrs:
            m = re.search(r"delivered to\s+(\S+@\S+?)[\s,.]", plain or "", re.I)
            addrs |= {m.group(1).lower()} if m else set()
    return addrs, ids, re.sub(r"\s+", " ", reason)[:400] or "the receiving server rejected it"


def handle_bounce(eid, addr, reason, ctx):
    """The email couldn't be delivered: show it as failed, put the job back to Ready and never use that
    address again (the bounce report is proof it doesn't exist / doesn't accept mail)."""
    e = db.email_get(eid)
    if not e or e["state"] != "sent":
        return False
    why = f"Bounced: {addr} doesn't accept mail ({reason})"
    db.email_update(eid, state="bounced", error=why[:1000])
    if e.get("app_id"):
        db.app_update(e["app_id"], state="failed", error=f"Email not delivered. {why}"[:500])
        apply_bot.Trace(e["app_id"])("bounced", f"Not delivered: {why}. Try another HR address or apply on "
                                                f"the job page.")
    if e.get("job_id") and (e.get("kind") or "application") == "application":
        db.update_job(e["job_id"], status="ready", note=f"Email to {addr} bounced: find another address")
    if e.get("job_id"):
        db.add_event(e["job_id"], "email:bounced", why[:300])
    rows = db.q("SELECT id FROM contacts WHERE email=%s", (addr,))
    for c in rows:
        db.contact_update(c["id"], do_not_contact=1, status="bounced", note=why[:500])
    if not rows:
        db.contact_add(kind="hr", email=addr, do_not_contact=1, status="bounced", source="email bounced",
                       note=why[:500])
    ctx.step(f"Bounce: email #{eid} to {addr} was not delivered ({reason[:120]}). Address blocked.")
    return True


def fingerprint(msg):
    """Identifies an email without keeping it: a hash of its Message-ID (or sender + date + subject)."""
    mid = (msg.get("Message-ID") or "").strip()
    _, frm = parseaddr(msg.get("From") or "")
    subject = str(msg.get("Subject") or "")[:500]
    return hashlib.sha1((mid or f"{frm}|{msg.get('Date')}|{subject}").encode("utf-8", "replace")).hexdigest()


def new_uids(m, uids):
    """The emails not read before. Only their headers are downloaded to tell, not the whole emails."""
    fresh = []
    for i in range(0, len(uids), 100):
        chunk = uids[i:i + 100]
        typ, data = m.uid("fetch", b",".join(chunk), HEADERS_ONLY)
        data = data if typ == "OK" and data else []
        got = {}
        for k, item in enumerate(data):
            if not isinstance(item, tuple):
                continue
            after = data[k + 1] if k + 1 < len(data) and isinstance(data[k + 1], bytes) else b""
            u = re.search(rb"UID (\d+)", item[0]) or re.search(rb"UID (\d+)", after)   # before or after the headers
            if u:
                got[u.group(1)] = fingerprint(email.message_from_bytes(item[1], policy=policy.default))
        known = db.inbox_known(list(got.values()))
        fresh += [u for u in chunk if u not in got or got[u] not in known]   # unsure: read it (hash check later)
    return fresh


def own_text(text):
    """What the sender wrote, without the earlier messages quoted below it ("On ... wrote:" and all
    that follows, Outlook's "-----Original Message-----" / "From: ... Sent: ..." block, "> " lines)."""
    lines = (text or "").splitlines()
    out = []
    for i, line in enumerate(lines):
        s = line.strip()
        nxt = lines[i + 1].strip() if i + 1 < len(lines) else ""
        if re.match(r"-{2,}\s*Original Message\s*-{2,}|_{20,}$", s, re.I) or \
                (s.startswith("From:") and re.match(r"(Sent|Date):", nxt)):
            break
        q = QUOTE_HEADER.search(s) or (QUOTE_HEADER.search(f"{s} {nxt}") if nxt.endswith("wrote:") else None)
        if q and q.start() <= len(s):
            out.append(s[:q.start()])
            break
        if not s.startswith(">"):
            out.append(line)
    return "\n".join(out).strip()


def drop_quoted_html(html):
    """HTML without the quoted earlier messages (Gmail's gmail_quote, Outlook's reply block, <blockquote>)."""
    html = re.sub(r'<div[^>]*(class="[^"]*gmail_quote|id="(divRplyFwdMsg|appendonsend)").*', "", html,
                  flags=re.S | re.I)
    return re.sub(r"<blockquote\b.*?</blockquote>", "", html, flags=re.S | re.I)


def body_text(msg):
    plain, html = "", ""
    for part in msg.walk():
        if part.is_multipart() or part.get_content_disposition() == "attachment":
            continue
        try:
            content = part.get_content()
        except Exception:  # noqa: BLE001 - odd charsets
            continue
        if part.get_content_type() == "text/plain" and not plain:
            plain = content
        elif part.get_content_type() == "text/html" and not html:
            html = content
    return plain, html


def html_with_links(html):
    """HTML -> text, keeping each link's address right after its text: 'Node.js Developer [[url]]'."""
    html = re.sub(r'<a\b[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', lambda m: f"{m.group(2)} [[{m.group(1)}]]",
                  html, flags=re.S | re.I)
    return clean_html(html)


# ---------------- jobs inside job-alert emails ----------------
def linkedin_job(job_id, context):
    url = f"https://www.linkedin.com/jobs/view/{job_id}/"
    job = {"source": "linkedin (email alert)", "url": url, "title": "", "company": "", "location": "",
           "description": "", "date": ""}
    try:
        time.sleep(1.5)                  # LinkedIn limits automated reading: one public page per job, slowly
        r = requests.get(f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{job_id}", headers=BROWSER_UA,
                         timeout=25)
        if r.status_code != 200 or "top-card-layout__title" not in r.text:
            r = requests.get(url, headers=BROWSER_UA, timeout=25)
        if r.status_code == 200:
            t = r.text
            pick = lambda pat: (clean_html(m.group(1)) if (m := re.search(pat, t, re.S)) else "").strip()  # noqa: E731
            job["title"] = pick(r'top-card-layout__title[^>]*>(.*?)</h2>')
            job["company"] = pick(r'topcard__org-name-link[^>]*>(.*?)</a>') or pick(r'topcard__flavor">(.*?)</span>')
            job["location"] = pick(r'topcard__flavor--bullet[^>]*>(.*?)</span>')
            job["description"] = pick(r'<div class="show-more-less-html__markup[^"]*"[^>]*>(.*?)</div>')
    except requests.RequestException:
        pass
    if not job["title"]:
        job.update(guess_from_context(context))
    if not job["description"]:
        job["description"] = (f"{job['title']} at {job['company']} ({job['location']}). From a LinkedIn job "
                              "alert email: open the posting to read it.")
    return job


def naukri_job(slug, jid, context):
    url = f"https://www.naukri.com/{slug}"
    job = {"source": "naukri (email alert)", "url": url, "title": "", "company": "", "location": "",
           "description": "", "date": ""}
    try:
        r = requests.get(f"https://www.naukri.com/jobapi/v4/job/{jid}",
                         headers=NAUKRI_HEADERS | {"appid": "121"}, timeout=25)
        if r.status_code == 200:
            d = r.json().get("jobDetails") or {}
            job["title"] = d.get("title") or ""
            job["company"] = (d.get("companyDetail") or {}).get("name") or ""
            job["location"] = ", ".join(l.get("label", "") for l in d.get("locations") or [])
            job["description"] = clean_html(d.get("description") or "")
            if d.get("minimumExperience") is not None:
                job["description"] = (f"Experience: {d.get('minimumExperience')}-{d.get('maximumExperience')} "
                                      f"years\n\n") + job["description"]
    except (requests.RequestException, ValueError):
        pass
    if not job["title"]:
        g = guess_from_context(context)
        words = re.sub(r"^job-listings-|-\d+-to-\d+-years.*$|-\d{9,}$", "", slug).replace("-", " ")
        job.update(g)
        job["title"] = g.get("title") or words.title()
    if not job["description"]:
        job["description"] = (f"{job['title']} at {job['company']} ({job['location']}). From a Naukri job alert "
                              "email: open the posting to read it.")
    return job


JUNK_LINE = re.compile(r"^(view job|apply|easy apply|see (all|more)|actively recruiting|promoted|new|\d+ "
                       r"(connections?|alumni|applicants?)|be an early applicant|.*\[\[.*\]\]\s*$|https?://)", re.I)


def guess_from_context(context):
    """Title / company / location from the alert email's text around the job link."""
    lines = [l.strip(" ·•|-") for l in context.splitlines()]
    lines = [l for l in lines if l and not JUNK_LINE.match(l) and len(l) < 120]
    out = {}
    if lines:
        out["title"] = lines[0]
    if len(lines) > 1:
        out["company"] = lines[1]
    if len(lines) > 2:
        out["location"] = lines[2]
    return out


def jobs_in_alert(text):
    """[(kind, id, slug, context)] for every LinkedIn / Naukri job linked in the email."""
    text_u = unquote(unquote(text))
    found, seen = [], set()
    for m in LI_JOB.finditer(text_u):
        if m.group(1) in seen:
            continue
        seen.add(m.group(1))
        start = text_u.rfind("\n\n", 0, m.start())
        ctx = text_u[max(0, start, m.start() - 300): m.start()]
        ctx = ctx + text_u[m.start(): m.start() + 200]
        found.append(("li", m.group(1), "", ctx))
    for m in NK_JOB.finditer(text_u):
        if m.group(2) in seen:
            continue
        seen.add(m.group(2))
        found.append(("nk", m.group(2), m.group(1).lower(), text_u[max(0, m.start() - 300): m.start()]))
    return found


# ---------------- sorting one email ----------------
def classify(frm, subject, text, refs, our_ids, sent_to=None, links=""):
    """(kind, our email id it answers or None). `text` is what the sender wrote (own_text: without the
    quoted thread, so words from your own email can't make a reply look like an interview); `links` is
    the full text with link addresses; `sent_to` maps addresses JobBot emailed to that email's id."""
    replying_to = next((our_ids[r] for r in refs if r in our_ids), None)
    if not replying_to and sent_to and not NOREPLY.search(frm):
        replying_to = sent_to.get(frm.lower())      # someone you emailed wrote back in a new thread
    blob = f"{subject}\n{text[:6000]}"
    if replying_to:
        if REJECTION.search(blob):
            return "rejection", replying_to
        if INTERVIEW.search(blob):
            return "interview", replying_to
        return "reply", replying_to
    links = unquote(links or text)
    if ALERT_SENDERS.search(frm) and (LI_JOB.search(links) or NK_JOB.search(links) or
                                      re.search(r"job alert|jobs? for you|recommended jobs|new jobs|jobs matching|"
                                                r"is hiring|are hiring", subject, re.I)):
        return "job_alert", None
    if ALERT_SENDERS.search(frm) and re.search(r"application (was )?(sent|viewed|submitted)|your application",
                                               subject, re.I):
        return ("rejection" if REJECTION.search(blob) else "update"), None
    if REJECTION.search(blob) and JOBBY.search(blob):
        return "rejection", None
    if INTERVIEW.search(blob) and JOBBY.search(blob) and not NOREPLY.search(frm):
        return "interview", None
    if RECRUITER.search(subject) and RECRUITER.search(text[:4000]) and not NOREPLY.search(frm) and \
            not ALERT_SENDERS.search(frm):
        return "recruiter", None
    return "other", None


def match_job(frm_addr, frm_name, subject, text):
    """The job you applied to that this email is about (by company name), if exactly one fits."""
    dom = frm_addr.split("@")[-1].lower()
    rows = db.q("SELECT id, company FROM jobs WHERE status IN ('applied','interview') AND company<>'' "
                "ORDER BY updated_at DESC LIMIT 300")
    hits = []
    blob = f"{frm_name} {subject} {text[:3000]}".lower()
    for r in rows:
        words = [w for w in re.sub(r"[^a-z0-9 ]", " ", r["company"].lower()).split()
                 if len(w) >= 4 and w not in ("private", "limited", "technologies", "solutions", "india",
                                              "software", "services", "global", "systems")]
        if words and (words[0] in dom or all(w in blob for w in words[:2])):
            hits.append(r["id"])
    return hits[0] if len(set(hits)) == 1 else None


def set_status(jid, status, why):
    j = db.get_job(jid)
    if not j:
        return
    order = ["new", "scored", "ready", "skipped", "applied", "interview", "offer", "rejected"]
    if status == "interview" and j["status"] in ("offer", "rejected", "interview"):
        return
    if status == "rejected" and j["status"] in ("offer", "rejected"):
        return
    if status in order:
        db.update_job(jid, status=status, note=why)
        db.add_event(jid, f"status:{status}", why)


# ---------------- the worker task ----------------
def h_inbox(ctx):
    import jobqueue as jq
    import pipeline
    cfg = ctx.cfg
    s = mailer.load()
    days = int(s.get("inbox_days") or 7)
    ctx.step(f"Logging in to {s.get('imap_host')} as {s.get('address')} (read-only)")
    m = connect(s)
    stats = {"read": 0, "job_alert": 0, "jobs_added": 0, "reply": 0, "interview": 0, "rejection": 0,
             "recruiter": 0, "other": 0, "update": 0}
    sent = db.q("SELECT id, message_id, to_addr FROM emails WHERE state='sent' ORDER BY id")
    our_ids = {r["message_id"]: r["id"] for r in sent if r["message_id"]}
    sent_to = {(r["to_addr"] or "").lower(): r["id"] for r in sent}     # the latest email to each address
    new_jobs = []
    try:
        m.select("INBOX", readonly=True)
        uids = search(m, s, days)
        fresh = new_uids(m, uids)
        ctx.step(f"{len(uids)} possibly job-related email(s) in the last {days} days, {len(fresh)} not read before")
        for i in range(0, len(fresh), 25):
            ctx.check()
            typ, data = m.uid("fetch", b",".join(fresh[i:i + 25]), "(BODY.PEEK[])")
            if typ != "OK":
                continue
            for item in data:
                if not isinstance(item, tuple):
                    continue
                msg = email.message_from_bytes(item[1], policy=policy.default)
                h = fingerprint(msg)
                if db.inbox_known([h]):
                    continue
                mid = (msg.get("Message-ID") or "").strip()
                frm_name, frm = parseaddr(msg.get("From") or "")
                subject = str(msg.get("Subject") or "")[:500]
                stats["read"] += 1
                plain, html = body_text(msg)
                text = plain or (html_with_links(html) if html else "")
                if html and not LI_JOB.search(unquote(text)) and not NK_JOB.search(unquote(text)):
                    text_links = html_with_links(html)      # links are often only in the HTML part
                else:
                    text_links = text
                own = own_text(plain) if plain else own_text(html_with_links(drop_quoted_html(html)) if html else "")
                refs = re.findall(r"<[^>]+>", f"{msg.get('In-Reply-To') or ''} {msg.get('References') or ''}")
                bounce = parse_bounce(msg, frm, frm_name)
                if bounce:
                    b_addrs, b_ids, reason = bounce
                    hits = {(our_ids[i], None) for i in b_ids if i in our_ids}
                    hits |= {(sent_to[a], a) for a in b_addrs if a in sent_to}
                    for eid, a in hits:
                        a = a or (db.email_get(eid) or {}).get("to_addr", "").lower()
                        if handle_bounce(eid, a, reason, ctx):
                            stats["bounced"] = stats.get("bounced", 0) + 1
                    db.inbox_add(msg_hash=h, message_id=mid[:400], ts=db.now(), from_addr=frm[:320],
                                 from_name=frm_name[:200], subject=subject, kind="bounce", state="done",
                                 snippet=f"{', '.join(sorted(b_addrs))}: {reason}"[:400], job_id=None,
                                 email_id=next(iter(hits))[0] if hits else None, jobs_found=0)
                    continue
                kind, replying_to = classify(frm, subject, own, refs, our_ids, sent_to, text_links)
                stats[kind] = stats.get(kind, 0) + 1
                try:
                    ts = parsedate_to_datetime(msg.get("Date")).astimezone().replace(tzinfo=None)
                except Exception:  # noqa: BLE001
                    ts = db.now()
                if kind == "other":            # not about jobs: only the fingerprint is kept, so it isn't read again
                    db.inbox_add(msg_hash=h, ts=ts, kind="other", state="done")
                    continue
                job_id = None
                if replying_to:
                    job_id = (db.email_get(replying_to) or {}).get("job_id")
                elif kind in ("interview", "rejection", "recruiter", "update"):
                    job_id = match_job(frm, frm_name, subject, text)
                found = 0
                if kind == "job_alert":
                    alerts = jobs_in_alert(text_links)
                    ctx.step(f"Job alert from {frm}: {len(alerts)} job link(s): “{subject[:80]}”")
                    for k, jid_ext, slug, context in alerts[:15]:
                        url = (f"https://www.linkedin.com/jobs/view/{jid_ext}/" if k == "li"
                               else f"https://www.naukri.com/{slug}")
                        jid = utils.job_id(url)
                        if db.known_ids({jid: 1}) or jid in {j[0] for j in new_jobs}:
                            continue
                        job = linkedin_job(jid_ext, context) if k == "li" else naukri_job(slug, jid_ext, context)
                        new_jobs.append((jid, job))
                        found += 1
                if kind in ("interview", "rejection") and job_id:
                    set_status(job_id, "interview" if kind == "interview" else "rejected",
                               f"From an email by {frm}: “{subject[:120]}”")
                if replying_to and STOP.search(own[:3000]):
                    c = db.q1("SELECT id FROM contacts WHERE email=%s LIMIT 1", (frm.lower(),))
                    if c:
                        db.contact_update(c["id"], do_not_contact=1, status="stopped")
                    else:
                        db.contact_add(kind="hr", email=frm.lower(), do_not_contact=1, status="stopped",
                                       source="asked not to be emailed (reply in your inbox)")
                    ctx.step(f"{frm} asked not to be emailed: blocked for all future emails")
                db.inbox_add(msg_hash=h, message_id=mid[:400], ts=ts, from_addr=frm[:320], from_name=frm_name[:200],
                             subject=subject, kind=kind, state="done" if kind in ("job_alert", "update") else "new",
                             snippet=re.sub(r"\s+", " ", (own or text)[:400]), body=text[:20000], job_id=job_id,
                             email_id=replying_to, jobs_found=found)
                if kind not in ("job_alert",):
                    ctx.step(f"{kind}: {frm} “{subject[:80]}”" + (f" (job {job_id})" if job_id else ""))
    finally:
        try:
            m.logout()
        except Exception:  # noqa: BLE001
            pass

    # jobs from the alerts: same filters and AI analysis as a normal search
    if new_jobs:
        kept, why = pipeline.filter_jobs([j for _, j in new_jobs], cfg["search"])
        keep_urls = {j["url"] for j in kept}
        auto = pipeline.perm(cfg, "auto_analyze")
        for jid, j in new_jobs:
            if j["url"] not in keep_urls:
                continue
            how = apply_bot.detect_method(j)
            db.save_job(jid, j, status="new", apply_method=how["method"], apply_target=how["target"][:500],
                        next_action=how["action"][:300])
            stats["jobs_added"] += 1
            if auto and stats["jobs_added"] <= 20:
                jq.enqueue("analyze", f"Analyse: {j['title'][:60]} @ {j['company'][:30]}", {"job_id": jid},
                           ref=jid, parent_id=ctx.id)
        if why:
            ctx.step("Left out of the alert jobs: " + ", ".join(f"{v} {k}" for k, v in why.items()))
    ctx.step("Result: " + (", ".join(f"{k.replace('_', ' ')} {v}" for k, v in stats.items() if v) or "nothing new"))
    return stats
