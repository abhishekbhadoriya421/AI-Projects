"""Email the company's HR directly, ask people for referrals, and follow up. Everything is a DRAFT
that you read and approve in the app; mailer.py sends only what you approved.

  find_contacts (net worker)    for one job: the address in the posting, then the company's own
                                website (careers / contact pages), then common HR addresses on that
                                domain (only if the domain receives mail), then Hunter.io if you added
                                a key. Every address is shown with where it came from.
  draft_outreach (AI worker)    writes one of:
      referral  - a short note asking someone at the company to refer you (email + a LinkedIn note
                  of 300 characters or less that you paste yourself)
      followup  - one polite follow-up in the same thread, N days after an application email with
                  no reply (never a second one)
      reply     - an answer to a recruiter email from your inbox

JobBot never scrapes LinkedIn profiles and never logs in anywhere: it builds the searches, you pick
the people.
"""
import re
from html import unescape
from urllib.parse import quote_plus, unquote, urljoin, urlparse

import requests

import agent
import apply_bot
import db
import mailer
import security
import utils

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0 Safari/537.36"}
EMAIL_RE = apply_bot.EMAIL_RE
# sites that host job posts for many companies: their domain is not the company's
BOARDS = re.compile(r"linkedin\.|naukri\.|indeed\.|glassdoor\.|greenhouse\.io|lever\.co|workable\.com|"
                    r"ashbyhq\.com|smartrecruiters\.|myworkdayjobs\.|workday\.|himalayas\.|remotive\.|"
                    r"remoteok\.|jobicy\.|arbeitnow\.|wellfound\.|angel\.co|instahyre\.|cutshort\.|"
                    r"foundit\.|monsterindia\.|iimjobs\.|hirist\.|google\.|bit\.ly|t\.co|youtube\.|"
                    r"facebook\.|twitter\.|x\.com|instagram\.|github\.com|medium\.com|breezy\.hr|"
                    r"recruitee\.|bamboohr\.|zohorecruit\.|keka\.com|darwinbox\.|freshteam\.|jobvite\.|"
                    r"icims\.|taleo\.|successfactors\.|apply\.|wikipedia\.", re.I)
ATS_SLUG = [r"boards\.greenhouse\.io/([a-z0-9-]+)", r"job-boards\.greenhouse\.io/([a-z0-9-]+)",
            r"jobs\.lever\.co/([a-z0-9-]+)", r"jobs\.ashbyhq\.com/([a-z0-9-]+)",
            r"apply\.workable\.com/([a-z0-9-]+)", r"([a-z0-9-]+)\.wd\d+\.myworkdayjobs",
            r"careers\.smartrecruiters\.com/([a-z0-9-]+)", r"([a-z0-9-]+)\.zohorecruit\.",
            r"([a-z0-9-]+)\.keka\.com", r"([a-z0-9-]+)\.breezy\.hr", r"([a-z0-9-]+)\.recruitee\.com"]
HR_LOCAL = re.compile(r"career|job|hr\b|^hr|hiring|recruit|talent|people|resume|cv\b|apply|join|staffing|"
                      r"placement", re.I)
GENERIC_LOCAL = re.compile(r"^(info|contact|hello|hi|office|admin|enquir|inquir|connect)", re.I)
SKIP_LOCAL = re.compile(r"no-?reply|donotreply|privacy|abuse|security|support|sales|billing|press|media|"
                        r"legal|example|test|webmaster|postmaster|sentry|wix|domain", re.I)
COMPANY_NOISE = re.compile(r"\b(pvt|private|ltd|limited|llp|llc|inc|corp|corporation|co|company|"
                           r"technologies|technology|tech|solutions|software|services|systems|labs|"
                           r"india|global|group|the)\b\.?", re.I)
LEGAL_SUFFIX = re.compile(r"\b(pvt|private|ltd|limited|llp|llc|inc|corp|corporation|co|company|plc|gmbh|the)\b\.?",
                          re.I)
PAGES = ["", "/careers", "/career", "/jobs", "/join-us", "/contact", "/contact-us", "/about", "/about-us"]


# ---------------- finding the company's domain ----------------
def core_name(company):
    words = COMPANY_NOISE.sub(" ", (company or "").lower())
    return re.sub(r"[^a-z0-9 ]+", "", words).split()


def company_words(company):
    """The name without Pvt Ltd / Inc / LLC, descriptive words kept: 'Eton Technologies Private Limited'
    -> ['eton', 'technologies']."""
    return re.sub(r"[^a-z0-9]+", " ", LEGAL_SUFFIX.sub(" ", (company or "").lower())).split()


def host_of(url):
    try:
        h = urlparse(url if "//" in url else "https://" + url).hostname or ""
    except ValueError:
        return ""
    return h.lower().removeprefix("www.")


def root_domain(host):
    parts = host.split(".")
    if len(parts) >= 3 and parts[-2] in ("co", "com", "net", "org", "ac", "gov") and len(parts[-1]) == 2:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def candidate_domains(row):
    """Domains that may be the company's own, most likely first."""
    out = []

    def add(d):
        d = root_domain(host_of(d)) if d else ""
        if d and "." in d and not BOARDS.search(d) and d not in out:
            out.append(d)

    add(row.get("url") or "")
    text = f"{row.get('url') or ''} {row.get('description') or ''}"
    for m in re.finditer(r"https?://[^\s\"'<>)\]]+", row.get("description") or ""):
        add(m.group(0))
    for m in EMAIL_RE.finditer(row.get("description") or ""):
        dom = m.group(0).split("@")[-1].lower()
        if not re.search(r"gmail|yahoo|outlook|hotmail|rediff", dom):
            add(dom)
    slugs = []
    for pat in ATS_SLUG:
        for m in re.finditer(pat, text, re.I):
            slugs.append(m.group(1).lower().replace("-", ""))
    full = company_words(row.get("company"))
    if len(full) > 1:
        slugs.append("".join(full))        # etontechnologies.com before eton.com
    words = core_name(row.get("company"))
    if words:
        slugs += ["".join(words), words[0]]
    raw = re.sub(r"[^a-z0-9]+", "", (row.get("company") or "").lower())
    if raw:
        slugs.append(raw)
    for s in dict.fromkeys(x for x in slugs if len(x) >= 3):
        for tld in ("com", "in", "io", "ai", "co", "tech", "co.in"):
            add(f"{s}.{tld}")
    return out[:14]


def has_mx(domain):
    """True if the domain receives email (MX record)."""
    try:
        import dns.resolver
        try:
            return bool(dns.resolver.resolve(domain, "MX", lifetime=8))
        except Exception:  # noqa: BLE001 - NXDOMAIN, no answer, timeout
            return False
    except ImportError:
        pass
    try:   # without dnspython: Google's public DNS-over-HTTPS (only the company's domain is sent)
        r = requests.get("https://dns.google/resolve", params={"name": domain, "type": "MX"}, timeout=8)
        return any(a.get("type") == 15 for a in r.json().get("Answer") or [])
    except Exception:  # noqa: BLE001
        return False


def fetch(url):
    try:
        # never this laptop or your network, also after redirects (a posting could point anywhere)
        r = security.safe_get(url, headers=UA, timeout=12)
        if r.status_code < 400 and "html" in r.headers.get("content-type", "html"):
            t = r.text                                # huge pages: the start and the footer (legal name)
            return r.url, t if len(t) <= 2_000_000 else t[:1_500_000] + t[-500_000:]
    except (requests.RequestException, security.UnsafeURL):
        pass
    return None, ""


def page_words(html):
    """The page's text as lowercase words: 'Eton <b>Technologies</b> Pvt.' -> 'eton technologies pvt'."""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", unescape(re.sub(r"<[^>]+>", " ", html)).lower()).split())


def site_matches(html, company, domain=""):
    """The homepage names the company as words in its text, so JobBot doesn't email a stranger who owns a
    similar domain, or a parked domain whose page only shows its own name ('coditationsystems.com').
    When the name had to be shortened to guess the domain ('Eton Technologies' -> eton.com, which belongs
    to another company), the page must show the full name, unless the domain is that full name."""
    core = core_name(company)
    words = [w for w in core if len(w) >= 3] or core
    text = f" {page_words(html)} "
    if not words or not all(f" {w} " in text for w in words[:2]):
        return False
    full = company_words(company)
    if len(full) <= len(core) or domain.split(".")[0] == "".join(full):
        return True
    return f" {' '.join(full)} " in text


def emails_in(html, domain):
    html = html.replace("[at]", "@").replace("(at)", "@").replace(" [dot] ", ".")
    found = set()
    for m in EMAIL_RE.finditer(html):
        e = m.group(0).strip(".").lower()
        dom = e.split("@")[-1]
        if (dom == domain or dom.endswith("." + domain)) and not SKIP_LOCAL.search(e.split("@")[0]) and \
                not re.search(r"\.(png|jpg|jpeg|gif|webp|svg)$", e):
            found.add(e)
    return found


def rank(email):
    local = email.split("@")[0]
    if HR_LOCAL.search(local):
        return "high"
    if GENERIC_LOCAL.search(local):
        return "medium"
    return "low"


def hunter(params, key):
    try:
        r = requests.get("https://api.hunter.io/v2/domain-search", params=params | {"api_key": key, "limit": 10},
                         timeout=20)
        return r.json().get("data") or {} if r.status_code == 200 else {}
    except Exception:  # noqa: BLE001
        return {}


def find_contacts(row, log=print):
    """HR addresses for this job, best first: [{email, name, role, source, confidence, domain}]."""
    out, seen = [], set()

    def add(email, source, confidence, domain="", name="", role="", linkedin=""):
        email = email.strip().strip(".").lower()
        if email in seen or not EMAIL_RE.fullmatch(email):
            return
        seen.add(email)
        out.append({"email": email, "source": source, "confidence": confidence, "domain": domain,
                    "name": name, "role": role, "linkedin": linkedin})

    how = apply_bot.detect_method(utils_job(row), row.get("analysis"))
    if how["method"] == "email":
        add(how["target"], "written in the job posting", "high", how["target"].split("@")[-1])
        log(f"The posting itself gives {how['target']}")

    domain, pages = "", {}
    for d in candidate_domains(row):
        log(f"Checking whether {d} is {row.get('company')}'s website…")
        url, html = fetch(f"https://{d}")
        if html and site_matches(html, row.get("company"), d) and root_domain(host_of(url or d)) == d:
            domain, pages[url] = d, html
            log(f"Found the company website: https://{d}")
            break
    key = mailer.load().get("hunter_api_key")
    if not domain and key:
        data = hunter({"company": row.get("company")}, key)
        if data.get("domain"):
            domain = data["domain"]
            log(f"Hunter.io says the company's domain is {domain}")

    if domain:
        home = next(iter(pages.values()), "")
        links = re.findall(r'href=["\']([^"\']+)["\']', home)
        extra = [l for l in links if re.search(r"career|job|join|contact|hiring|work-with", l, re.I)]
        urls = [f"https://{domain}{p}" for p in PAGES] + [urljoin(f"https://{domain}/", l) for l in extra[:6]]
        for u in dict.fromkeys(urls):
            if host_of(u) and root_domain(host_of(u)) != domain:
                continue
            if u not in pages:
                _, pages[u] = fetch(u)
            for e in sorted(emails_in(pages[u], domain)):
                add(e, f"on the company website ({u})", rank(e), domain)
        log(f"Read {len(pages)} page(s) of {domain}: {len(out)} address(es) so far")
        if key:
            data = hunter({"domain": domain, "department": "hr"}, key)
            for p in data.get("emails") or []:
                add(p.get("value", ""), f"Hunter.io (confidence {p.get('confidence', '?')}%)",
                    "high" if (p.get("confidence") or 0) >= 85 else "medium", domain,
                    " ".join(x for x in (p.get("first_name"), p.get("last_name")) if x),
                    p.get("position") or "", p.get("linkedin") or "")
        if not any(c["confidence"] == "high" for c in out):
            if has_mx(domain):
                for local in ("careers", "hr", "jobs"):
                    add(f"{local}@{domain}", f"a common HR address on {domain} (not confirmed: the domain "
                                             "receives mail, but this exact address may not exist)", "guess", domain)
            else:
                log(f"{domain} does not receive email (no MX record): no guessed addresses")
    else:
        log("Couldn't find the company's own website from the posting or its name")
    order = {"high": 0, "medium": 1, "low": 2, "guess": 3}
    return sorted(out, key=lambda c: order.get(c["confidence"], 9)), domain


def utils_job(row):
    import main
    return main.job_from_row(row)


def h_find_contacts(ctx):
    """Worker handler: look for HR addresses for one job and store them (nothing is sent)."""
    jid = ctx.payload["job_id"]
    row = db.get_job(jid)
    if not row:
        return {"skipped": "job not found"}
    ctx.step(f"Looking for an HR email address for {row['title']} @ {row['company']}")
    found, domain = find_contacts(row, ctx.step)
    db.x("DELETE FROM contacts WHERE job_id=%s AND kind='hr' AND status='new' AND email_id IS NULL", (jid,))
    have = {c["email"] for c in db.contacts("hr", jid)}
    for c in found:
        if c["email"] not in have:
            db.contact_add(kind="hr", job_id=jid, company=row["company"], status="new", **c)
    db.add_event(jid, "contacts:found", f"{len(found)} HR address(es)" + (f" on {domain}" if domain else ""))
    if ctx.payload.get("batch"):          # part of a one-tap bulk email: continue with the best address
        import bulkmail
        tid = bulkmail.after_lookup(ctx, db.get_job(jid))
        return {"found": len(found), "domain": domain, "bulk_email_task": tid}
    ctx.step(f"Done: {len(found)} address(es). Pick one in the app; nothing is sent until you approve the email.")
    return {"found": len(found), "domain": domain}


# ---------------- people to ask for a referral ----------------
def role_words(title):
    t = re.sub(r"\b(senior|sr|junior|jr|lead|principal|staff|i{1,3}|iv|\d+)\b\.?", " ", title or "", flags=re.I)
    return re.sub(r"[^\w.+# ]+", " ", t).split()[:3]


def people_links(row):
    """Searches you open on the phone to find people at the company (JobBot doesn't scrape profiles)."""
    company = (row.get("company") or "").strip()
    role = " ".join(role_words(row.get("title"))) or "software engineer"
    college = (mailer.load().get("college") or "").strip()
    g = lambda q: "https://www.google.com/search?q=" + quote_plus(q)  # noqa: E731
    li = lambda q: "https://www.linkedin.com/search/results/people/?keywords=" + quote_plus(q)  # noqa: E731
    links = [
        {"label": f"Recruiters / HR at {company} (Google)",
         "url": g(f'site:linkedin.com/in "{company}" (recruiter OR "talent acquisition" OR HR)')},
        {"label": f"{role} people at {company} (Google)", "url": g(f'site:linkedin.com/in "{company}" "{role}"')},
        {"label": f"Recruiters at {company} (LinkedIn app)", "url": li(f"{company} recruiter")},
        {"label": f"Engineers at {company} (LinkedIn app)", "url": li(f"{company} {role}")},
    ]
    if college:
        links.insert(0, {"label": f"Your college alumni at {company} (Google)",
                         "url": g(f'site:linkedin.com/in "{company}" "{college}"')})
        links.insert(1, {"label": f"Alumni at {company} (LinkedIn app)", "url": li(f"{company} {college}")})
    return links


def name_from_linkedin(url):
    """'https://www.linkedin.com/in/priya-sharma-1a2b3c/' -> 'Priya Sharma' (just the link, no scraping)."""
    m = re.search(r"linkedin\.com/in/([^/?#]+)", url or "", re.I)
    if not m:
        return ""
    parts = [w for w in re.split(r"[-_]+", unquote(m.group(1))) if w.isalpha() and len(w) > 1]
    return " ".join(w.capitalize() for w in parts[:3])


def quick_notes(row, prof, years="", resume=""):
    """Ready-to-paste messages for anyone at the company (no AI, nothing invented): a LinkedIn connection
    note (under 200 characters, the limit for free accounts) and a referral message for after they accept."""
    name = (prof.get("full_name") or "").strip()
    role = (row.get("title") or "this role").strip()[:70]
    company = (row.get("company") or "your company").strip()[:40]
    stack = ", ".join((agent.resume_skills(resume) if resume else [])[:2])
    what = f"developer ({stack})" if stack else "software developer"
    exp = f" with {years}+ years' experience" if years else ""
    note = f"Hi, I'm {name.split()[0] if name else 'a developer'}, a {what}{exp}. I'm applying for {role} at "            f"{company} and would value connecting with you."
    if len(note) > 200:
        note = f"Hi, I'm applying for {role} at {company} and would value connecting with you."[:200]
    url = row.get("url") if str(row.get("url") or "").startswith("http") else ""
    message = (f"Hi, thanks for connecting! I'm {name or 'a developer'}, a {what}{exp}. I'm applying for the "
               f"{role} role at {company}{' (' + url + ')' if url else ''}. If you think I'd be a good fit, would "
               "you be open to referring me? I'm happy to send my resume and a short summary. Thank you!")
    return {"connection_note": note, "referral_message": message}


# ---------------- drafts (AI) ----------------
SCHEMA = {"type": "object", "properties": {"subject": {"type": "string"}, "body": {"type": "string"},
                                           "linkedin_note": {"type": "string"}},
          "required": ["subject", "body"]}


def _clean(cfg, text, resume, row, prof):
    forbidden = agent.forbidden_terms(resume, (row or {}).get("analysis") or {})
    text, head = mailer.strip_headers(text.strip())
    text, removed = agent.sanitize(text, resume, forbidden)
    text, made_up = agent.drop_unsupported_numbers(
        text, resume, agent._job_text(utils_job(row)) if row else "", prof.get("phone", ""),
        prof.get("linkedin", ""), cfg["profile"].get("years_experience", ""))
    fill = {"name": prof.get("full_name", ""), "phone": prof.get("phone", ""), "email": prof.get("email", ""),
            "number": prof.get("phone", ""), "linkedin": prof.get("linkedin", "")}
    text = mailer.PLACEHOLDER.sub(lambda m: fill.get(m.group(2).lower(), m.group(0)), text)
    return text, head, removed + made_up


def _signature(prof):
    return "\n".join(x for x in (prof.get("full_name"), prof.get("phone"), prof.get("linkedin")) if x)


# a sentence claiming you know the person ("we both studied at...", "former colleague"): removed when you
# didn't say how you know them, because the AI sometimes invents one from your resume
CONNECTION_CLAIM = re.compile(r"\b(same (college|university|school|institute|company|team|batch|office)|"
                              r"we (both )?(studied|worked|met|were)|former (colleague|classmate|college ?mate)|"
                              r"ex-?colleague|(college|class|batch|school) ?mates?|fellow (alum\w*|student)|"
                              r"alumn(a|ae|i|us)\b|alma mater|we('ve| have) (met|worked|connected|spoken)|"
                              r"you may remember|as we (discussed|spoke))", re.I)
NO_RELATION = re.compile(r"^\s*(none|no|nil|n/?a|-+|not really|stranger)?\s*$", re.I)


def fit_note(note, limit=300):
    """A LinkedIn note that fits: drops middle sentences (keeps the greeting, the job and the ask) rather
    than cutting the request off mid-sentence. '' if it can't fit (the short standard note is used)."""
    note = note.replace("\n", " ").strip()
    if len(note) <= limit:
        return note
    parts = re.split(r"(?<=[.!?])\s+", note)
    keep = lambda i, p: i == 0 or re.search(r"refer|apply|applying|role|position|opening", p, re.I)  # noqa: E731
    for i in range(len(parts) - 1, 0, -1):
        if len(" ".join(parts)) <= limit:
            break
        if not keep(i, parts[i]):
            parts.pop(i)
    note = " ".join(parts)
    return note if len(note) <= limit else ""


def drop_connection_claims(text):
    """(text without sentences that claim a connection, the sentences removed)"""
    out, removed = [], []
    for line in text.split("\n"):
        parts = re.split(r"(?<=[.!?])\s+", line)
        keep = [p for p in parts if not CONNECTION_CLAIM.search(p)]
        removed += [p for p in parts if CONNECTION_CLAIM.search(p)]
        if keep or not line.strip():
            out.append(" ".join(keep))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip(), removed


def draft_referral(ctx, contact):
    import main
    cfg = ctx.cfg
    row = db.get_job(contact["job_id"]) if contact.get("job_id") else None
    resume = utils.load_resume(cfg["profile"]["resume_file"])
    prof = apply_bot.applicant(cfg, resume)
    first = (contact.get("name") or "").split()[0] if contact.get("name") else ""
    relation = "" if NO_RELATION.match(contact.get("relation") or "") else contact["relation"].strip()
    system = ("Write a short, warm, professional message asking a person at a company to refer the candidate "
              "for a specific job. Write it AS the candidate, in the first person ('I am applying...', 'my "
              "resume'), never about the candidate in the third person. 80-140 words. Greet them by first name "
              "if given. If RELATION is given, mention that connection exactly as given. If RELATION is 'none', "
              "do NOT claim any connection (no shared college, employer, friend or past meeting): say who you "
              "are in one line instead. Give the job title and the job link, 2 concrete reasons you fit (ONLY "
              "facts from the resume), say your resume is attached, make it easy to say no, thank them. Never "
              "invent experience, numbers, employers, skills or connections. No placeholders. Also write "
              "linkedin_note: the same request, also in the first person, in at most 280 characters for a "
              "LinkedIn connection note. JSON with subject, body, linkedin_note.")
    user = (f"PERSON: {contact.get('name') or '(name unknown)'} · {contact.get('role') or ''} at "
            f"{contact.get('company') or (row or {}).get('company', '')}\nRELATION: {relation or 'none'}\n\n"
            f"JOB: {(row or {}).get('title', '')} @ {(row or {}).get('company', '')}\nLINK: {(row or {}).get('url', '')}\n"
            f"{agent._job_text(utils_job(row))[:2500] if row else ''}\n\nCANDIDATE: {prof.get('full_name', '')} · "
            f"{prof.get('phone', '')} · {prof.get('linkedin', '')}\n\nRESUME:\n{resume}")
    ctx.step(f"The AI is writing a referral request to {contact.get('name') or contact.get('email') or 'this person'}")
    out = main.make_llm(cfg).ask_json(system, user, schema=SCHEMA, purpose="write referral request")
    body, head, removed = _clean(cfg, out.get("body", ""), resume, row, prof)
    note, _, removed2 = _clean(cfg, out.get("linkedin_note", ""), resume, row, prof)
    if not relation:                     # you didn't say how you know them: no "we both studied at..."
        body, gone = drop_connection_claims(body)
        note, gone2 = drop_connection_claims(note)
        removed, removed2 = removed + gone, removed2 + gone2
    note = fit_note(note)
    if not note:
        note = (f"Hi {first or 'there'}, I'm applying for the {(row or {}).get('title', 'open')} role at "
                f"{contact.get('company') or ''}. Would you be open to referring me? Happy to share my resume. "
                f"Thanks! - {prof.get('full_name', '')}")[:300]
    subject = (out.get("subject") or head.get("subject") or
               f"Referral request: {(row or {}).get('title', '')} at {contact.get('company', '')}").strip()[:300]
    eid = None
    if contact.get("email"):
        att = []
        if row:
            row, pdf, _, _ = apply_bot.ensure_files(cfg, row, ctx.step)
            att = [{"name": f"{utils.slug(prof.get('full_name') or 'Resume', 30)}_Resume.pdf", "path": str(pdf)}]
        db.x("UPDATE emails SET state='replaced', updated=%s WHERE contact_id=%s AND state IN ('draft','failed')",
             (db.now(), contact["id"]))
        eid = db.email_create(contact.get("job_id"), None, contact["email"], subject, body, att, kind="referral",
                              contact_id=contact["id"])
    db.contact_update(contact["id"], status="drafted", linkedin_note=note, email_id=eid)
    if contact.get("job_id"):
        db.add_event(contact["job_id"], "referral:drafted", contact.get("name") or contact.get("email") or "")
    if removed or removed2:
        ctx.step(f"Removed {len(removed) + len(removed2)} sentence(s) your resume doesn't back up, or that "
                 "claimed you know this person")
    ctx.step("Draft ready: read it in the app (Referrals). Nothing is sent until you approve it.")
    return {"email_id": eid, "linkedin_note": note}


def draft_followup(ctx, orig):
    import main
    cfg = ctx.cfg
    if replied(orig):
        return {"skipped": "they already replied"}
    if db.q1("SELECT id FROM emails WHERE kind='followup' AND in_reply_to=%s AND state<>'cancelled'",
             (orig["message_id"],)):
        return {"skipped": "a follow-up already exists"}
    row = db.get_job(orig["job_id"]) if orig.get("job_id") else None
    resume = utils.load_resume(cfg["profile"]["resume_file"])
    prof = apply_bot.applicant(cfg, resume)
    system = ("Write ONE short, polite follow-up email (50-90 words) to an application email that got no reply. "
              "First person, as the candidate. Restate the role, say they are still very interested, add one "
              "concrete fit point ONLY from the resume, offer to share anything else, thank them. No guilt, no "
              "pressure, no placeholders, never invent anything. JSON with subject and body.")
    user = (f"ORIGINAL EMAIL (sent {orig.get('sent_at')} to {orig['to_addr']}):\nSubject: {orig['subject']}\n\n"
            f"{orig['body'][:2000]}\n\nJOB: {(row or {}).get('title', '')} @ {(row or {}).get('company', '')}\n\n"
            f"CANDIDATE: {prof.get('full_name', '')}\n\nRESUME:\n{resume[:3500]}")
    ctx.step(f"The AI is writing a follow-up to {orig['to_addr']}")
    out = main.make_llm(cfg).ask_json(system, user, schema=SCHEMA, purpose="write follow-up email")
    body, _, _ = _clean(cfg, out.get("body", ""), resume, row, prof)
    if prof.get("full_name") and prof["full_name"] not in body:
        body += "\n\n" + _signature(prof)
    subject = orig["subject"] if orig["subject"].lower().startswith("re:") else f"Re: {orig['subject']}"
    eid = db.email_create(orig.get("job_id"), None, orig["to_addr"], subject[:300], body, [], kind="followup",
                          in_reply_to=orig.get("message_id"))
    if orig.get("job_id"):
        db.add_event(orig["job_id"], "followup:drafted", f"to {orig['to_addr']}")
    ctx.step("Follow-up draft ready (Waiting for you). Nothing is sent until you approve it.")
    return {"email_id": eid}


ASKS_FOR_CV = re.compile(r"\b(resume|cv|curriculum)\b", re.I)


def draft_reply(ctx, mail):
    import main
    cfg = ctx.cfg
    row = db.get_job(mail["job_id"]) if mail.get("job_id") else None
    resume = utils.load_resume(cfg["profile"]["resume_file"])
    prof = apply_bot.applicant(cfg, resume)
    answers = "\n".join((cfg.get("applicant") or {}).get("answers") or [])
    extra = cfg.get("applicant") or {}
    system = ("Write a short, professional reply (60-150 words) from the candidate to this recruiter / company "
              "email. First person. Answer what they ask using ONLY the resume and the candidate's saved answers "
              "(notice period, salary, location...). If they ask something not covered, say the candidate will "
              "confirm it, never guess. Keep their subject. No placeholders. JSON with subject and body.")
    user = (f"THEIR EMAIL from {mail.get('from_name') or ''} <{mail['from_addr']}>:\nSubject: {mail['subject']}\n\n"
            f"{(mail.get('body') or mail.get('snippet') or '')[:3500]}\n\nCANDIDATE: {prof.get('full_name', '')} · "
            f"{prof.get('phone', '')} · {prof.get('linkedin', '')}\nNotice period: {extra.get('notice_period', '')}\n"
            f"Current CTC: {extra.get('current_ctc', '')} · Expected CTC: {extra.get('expected_ctc', '')}\n"
            f"SAVED ANSWERS:\n{answers}\n\nRESUME:\n{resume[:3500]}")
    ctx.step(f"The AI is writing a reply to {mail['from_addr']}")
    out = main.make_llm(cfg).ask_json(system, user, schema=SCHEMA, purpose="write reply to recruiter")
    body, _, _ = _clean(cfg, out.get("body", ""), resume, row, prof)
    subject = mail["subject"] if (mail["subject"] or "").lower().startswith("re:") else f"Re: {mail['subject']}"
    att = []
    if ASKS_FOR_CV.search(mail.get("body") or ""):
        base = utils.resolve_path(cfg["profile"]["resume_file"])
        base = base if base.is_absolute() else utils.ROOT / base
        if row and row.get("folder"):
            row, pdf, _, _ = apply_bot.ensure_files(cfg, row, ctx.step)
            att = [{"name": f"{utils.slug(prof.get('full_name') or 'Resume', 30)}_Resume.pdf", "path": str(pdf)}]
        elif base.suffix.lower() == ".pdf" and base.exists():
            att = [{"name": base.name, "path": str(base)}]
        else:
            pdf = utils.ROOT / "data" / "resume_for_replies.pdf"
            utils.markdown_to_pdf(resume, pdf)
            att = [{"name": f"{utils.slug(prof.get('full_name') or 'Resume', 30)}_Resume.pdf", "path": str(pdf)}]
    eid = db.email_create(mail.get("job_id"), None, mail["from_addr"], subject[:300], body, att, kind="reply",
                          in_reply_to=mail.get("message_id"), inbox_id=mail["id"])
    db.x("UPDATE inbox_mails SET state='replying' WHERE id=%s", (mail["id"],))
    ctx.step("Reply draft ready (Waiting for you). Nothing is sent until you approve it.")
    return {"email_id": eid}


def h_draft_outreach(ctx):
    """Worker handler for referral / follow-up / reply drafts (never sends)."""
    p = ctx.payload
    kind = p.get("kind")
    if kind == "referral":
        c = db.contact_get(int(p["contact_id"]))
        if not c:
            return {"skipped": "contact not found"}
        if not db.q1("SELECT id FROM approvals WHERE action='referral' AND ref=%s AND decision='granted'",
                     (str(c["id"]),)):
            raise ValueError("No permission recorded for this referral request.")
        return draft_referral(ctx, c)
    if kind == "followup":
        e = db.email_get(int(p["email_id"]))
        if not e or e["state"] != "sent":
            return {"skipped": "original email not sent"}
        return draft_followup(ctx, e)
    if kind == "reply":
        m = db.inbox_get(int(p["inbox_id"]))
        if not m:
            return {"skipped": "mail not found"}
        return draft_reply(ctx, m)
    raise ValueError(f"Unknown draft kind {kind}")


# ---------------- follow-ups: which application emails need one ----------------
def replied(e):
    """Did anyone answer this email? (needs inbox reading; without it only your status changes count)"""
    if db.q1("SELECT id FROM inbox_mails WHERE email_id=%s LIMIT 1", (e["id"],)):
        return True
    dom = (e.get("to_addr") or "").split("@")[-1].lower()
    if dom and db.q1("SELECT id FROM inbox_mails WHERE from_addr LIKE %s AND ts >= %s LIMIT 1",
                     (f"%@{dom}", e.get("sent_at") or db.now())):
        return True
    if e.get("job_id"):
        j = db.get_job(e["job_id"]) or {}
        if j.get("status") in ("interview", "offer", "rejected"):
            return True
    return False


def queue_followups(cfg, enqueue, limit=5):
    """Queue follow-up DRAFTS for application emails sent N days ago with no reply. Returns how many."""
    days = int(mailer.load().get("followup_days") or 0)
    if days <= 0:
        return 0
    rows = db.q("SELECT * FROM emails WHERE kind='application' AND state='sent' AND message_id IS NOT NULL "
                "AND sent_at <= DATE_SUB(%s, INTERVAL %s DAY) AND sent_at >= DATE_SUB(%s, INTERVAL 30 DAY) "
                "ORDER BY sent_at LIMIT 50", (db.now(), days, db.now()))
    n = 0
    for e in rows:
        if n >= limit:
            break
        if db.q1("SELECT id FROM emails WHERE kind='followup' AND in_reply_to=%s", (e["message_id"],)):
            continue
        if db.q1("SELECT id FROM tasks WHERE kind='draft_outreach' AND ref=%s", (f"fu{e['id']}",)):
            continue
        if replied(e) or db.blocked_address(e["to_addr"]):
            continue
        enqueue("draft_outreach", f"Follow-up draft: {(e.get('company') or e['to_addr'])[:50]}",
                {"kind": "followup", "email_id": e["id"]}, ref=f"fu{e['id']}")
        n += 1
    return n

