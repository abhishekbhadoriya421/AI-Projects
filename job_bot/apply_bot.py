"""Apply to jobs on your behalf, only with your permission.

Flow (an application is only ever created by you, in the app, for jobs you picked; your permission
is stored in the `approvals` table and checked again by the worker before it starts):
  queued  -> a browser worker opens the job link in a hidden browser, finds the application form,
             fills your details, uploads your tailored resume (PDF), pastes the cover letter
  review  -> (default mode) it stops and shows you a screenshot of the filled form
  submit  -> you tapped "Submit" (a second permission) -> it fills the form again and submits it
  submitted / needs_you / failed

Every step is written to applications.trace (JSON): which page it opened, which link it followed,
each field it filled with the value and where the value came from (your profile, a saved answer,
the AI, you), the screenshot, the submit click and the confirmation text it saw.

It never solves CAPTCHAs, never logs in to sites (LinkedIn, Naukri, Workday...), and never
invents answers: questions it can't answer from your profile or resume go to "needs_you",
with the link so you can finish the form yourself. Jobs that ask you to apply by email go to
mailer.py instead (draft -> your approval -> send).
"""
import re
import time
from pathlib import Path

import agent
import db
import utils

ROOT = Path(__file__).parent
SHOTS = ROOT / "data" / "apply"

ATS = [("greenhouse", r"greenhouse\.io"), ("lever", r"lever\.co"), ("ashby", r"ashbyhq\.com"),
       ("workable", r"workable\.com"), ("smartrecruiters", r"smartrecruiters\.com"),
       ("recruitee", r"recruitee\.com"), ("breezy", r"breezy\.hr"), ("bamboohr", r"bamboohr\.com"),
       ("personio", r"personio\.(de|com)"), ("teamtailor", r"teamtailor\.com"),
       ("jazzhr", r"applytojob\.com")]
LOGIN_WALLS = (r"linkedin\.com|naukri\.com|indeed\.|myworkdayjobs\.com|workday\.com|glassdoor\.|"
               r"taleo\.net|successfactors|accounts\.google\.com|/login|/signin|/sign-in")

FIELD_RULES = [
    (r"first\s*name|given name|forename", "first_name"),
    (r"last\s*name|surname|family name", "last_name"),
    (r"full\s*name|^name\b|your name|legal name|^\s*name\s*\*?\s*$", "full_name"),
    (r"e-?mail", "email"),
    (r"phone|mobile|telephone|contact number|whatsapp", "phone"),
    (r"linkedin", "linkedin"),
    (r"github", "github"),
    (r"portfolio|personal (web)?site|website|blog|other (url|link)", "portfolio"),
    (r"current (company|employer|organi[sz]ation)|^company\b|^org", "current_company"),
    (r"current (job )?title|current role|current position", "current_title"),
    (r"(total|years of|how many years).{0,25}experience|experience \(?in years", "years_experience"),
    (r"notice period|when can you (start|join)|earliest start|start date", "notice_period"),
    (r"current (ctc|salary|compensation)", "current_ctc"),
    (r"expected (ctc|salary|compensation)|salary expectation|desired (salary|pay|compensation)|"
     r"compensation expectation", "expected_ctc"),
    (r"\bcity\b|location|where are you (based|located)|current address", "location"),
    (r"how did you (hear|find|learn)|where did you (hear|find)", "how_heard"),
]
COVER_RE = (r"cover letter|additional information|anything else|message to|"
            r"tell us (more )?about yourself|introduce yourself|^comments?")
OPEN_Q_RE = r"\bwhy\b|tell us|describe|what (excites|interests|attracts)|motivat|how would you"
CONSENT_RE = r"privacy|consent|i agree|agree to|terms|gdpr|data (protection|processing)|acknowledge"
CAPTCHA_SEL = ("iframe[src*='recaptcha/api2/anchor'], iframe[src*='hcaptcha.com'][title*='checkbox'],"
               " iframe[src*='challenges.cloudflare'], .cf-turnstile")
CONFIRM_RE = re.compile(r"thank(s| you) for (your )?appl|application (has been |was )?(received|submitted|"
                        r"sent)|we('ve| have) received your application|successfully (submitted|applied)|"
                        r"application (is )?complete", re.I)
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
NOT_APPLY_EMAIL = re.compile(r"^(no-?reply|donotreply|privacy|abuse|dpo|legal|security|unsubscribe|"
                             r"press|media|sales|billing|accessibility)\b", re.I)
APPLY_CONTEXT = re.compile(r"\b(send|email|e-mail|mail|submit|forward|share|apply)\b.{0,80}"
                           r"\b(cv|c\.v\.|resume|résumé|application|portfolio|profile)\b|"
                           r"\b(cv|resume|résumé|applications?)\b.{0,80}\b(to|at|on)\b", re.I | re.S)

SCAN_JS = r"""
() => {
  const out = [];
  const txt = (n) => (n ? (n.innerText || n.textContent || '') : '').trim();
  [...document.querySelectorAll('input, textarea, select')].forEach((el, i) => {
    const type = (el.type || el.tagName).toLowerCase();
    if (['hidden', 'submit', 'button', 'image', 'reset', 'search'].includes(type) || el.disabled) return;
    const shown = el.offsetParent !== null || type === 'file';
    if (!shown) return;
    let label = '';
    if (el.id) { const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l) label = txt(l); }
    if (!label && el.closest('label')) label = txt(el.closest('label'));
    if (!label) label = el.getAttribute('aria-label') || '';
    if (!label && el.getAttribute('aria-labelledby'))
      label = el.getAttribute('aria-labelledby').split(' ').map((id) => txt(document.getElementById(id))).join(' ');
    let group = '';
    if (type === 'radio' || type === 'checkbox') {
      const fs = el.closest('fieldset');
      group = fs ? txt(fs.querySelector('legend')) : '';
      if (!group) { const c = el.closest('[role=radiogroup], [role=group], .field, .application-question, li, div');
        const q = c && c.parentElement && c.parentElement.querySelector('label, legend, .label, .text');
        group = q ? txt(q) : ''; }
    }
    if (!label) { const c = el.closest('div, li, fieldset');
      const q = c && c.querySelector('label, legend, .label, .application-label');
      label = q ? txt(q) : ''; }
    label = (label || el.placeholder || el.name || '').replace(/\s+/g, ' ').slice(0, 200);
    const required = el.required || el.getAttribute('aria-required') === 'true' || /\*\s*$/.test(label);
    el.setAttribute('data-jb', String(i));
    out.push({ i, tag: el.tagName.toLowerCase(), type, name: el.name || '', label,
      group: group.replace(/\s+/g, ' ').slice(0, 200), required, value: el.value || '',
      checked: !!el.checked, options: el.tagName === 'SELECT' ? [...el.options].map((o) => o.text.trim()) : null });
  });
  return out;
}
"""

APPLY_LINK_JS = r"""
() => {
  const items = [...document.querySelectorAll('a, button')].filter((e) => {
    const t = (e.innerText || e.value || '').trim();
    return /\bapply\b/i.test(t) && !/applied|how to apply/i.test(t) && e.offsetParent !== null;
  });
  return items.slice(0, 8).map((e, k) => { e.setAttribute('data-jb-apply', String(k));
    return { k, href: e.href || '', text: (e.innerText || '').trim().slice(0, 60) }; });
}
"""


class NeedsYou(Exception):
    pass


def ats_of(url):
    for name, rx in ATS:
        if re.search(rx, url or "", re.I):
            return name
    return None


def domain(url):
    m = re.match(r"https?://([^/]+)", url or "")
    return m.group(1).removeprefix("www.") if m else ""


# ---------------- how to apply (code first; the AI's reading is checked against the posting) -------
def detect_method(job, analysis=None):
    """{'method': form|email|manual, 'target': url or address, 'action': next step in plain words}"""
    text, url = job.get("description") or "", job.get("url") or ""
    email = ""
    ai = ((analysis or {}).get("apply_email") or "").strip().strip(".").strip()
    if ai and EMAIL_RE.fullmatch(ai) and ai.lower() in text.lower() and not NOT_APPLY_EMAIL.search(ai):
        email = ai                                   # only if the address really is in the posting
    if not email:
        for m in EMAIL_RE.finditer(text):
            e = m.group(0).strip(".")
            if NOT_APPLY_EMAIL.search(e):
                continue
            if APPLY_CONTEXT.search(text[max(0, m.start() - 160): m.end() + 60]):
                email = e
                break
    how = (analysis or {}).get("how_to_apply") or ""
    if email:
        return {"method": "email", "target": email, "how": how,
                "action": f"Apply by email to {email}: JobBot writes the email, you approve it, then it's sent"}
    if not url.startswith("http"):
        return {"method": "manual", "target": "", "how": how,
                "action": "No link: apply yourself, then mark it Applied"}
    if re.search(LOGIN_WALLS, url, re.I):
        return {"method": "manual", "target": url, "how": how,
                "action": f"Apply on {domain(url)} yourself (the site needs your login)"}
    ats = ats_of(url)
    return {"method": "form", "target": url, "how": how,
            "action": f"Apply via the {ats + ' ' if ats else ''}form: JobBot fills it, you check it before it submits"}


# ---------------- your applicant profile ----------------
def contact_from_resume(text):
    first = next((l.lstrip("# ").strip() for l in text.splitlines() if l.strip()), "")
    email = re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", text)
    phone = re.search(r"\+?\d[\d\s-]{8,}\d", text)
    li = re.search(r"https?://(?:www\.)?linkedin\.com/in/[^\s|)\]]+", text)
    gh = re.search(r"https?://(?:www\.)?github\.com/[^\s|)\]]+", text)
    parts = first.split()
    return {"full_name": first, "first_name": parts[0] if parts else "",
            "last_name": " ".join(parts[1:]), "email": email.group(0) if email else "",
            "phone": phone.group(0).strip() if phone else "", "linkedin": li.group(0) if li else "",
            "github": gh.group(0) if gh else ""}


def applicant(cfg, resume_text=None):
    """Your details for application forms: resume contact info + what you set in Settings."""
    resume_text = resume_text or utils.load_resume(cfg["profile"]["resume_file"])
    prof = contact_from_resume(resume_text)
    prof["years_experience"] = str(cfg.get("profile", {}).get("years_experience") or "")
    prof["how_heard"] = "Job board"
    for k, v in (cfg.get("applicant") or {}).items():
        if v not in (None, "", []):
            prof[k] = v
    if prof.get("first_name") and prof.get("last_name"):
        prof["full_name"] = f"{prof['first_name']} {prof['last_name']}".strip()
    answers = []
    for line in prof.get("answers") or []:
        if "=" in str(line):
            k, v = str(line).split("=", 1)
            if k.strip() and v.strip():
                answers.append((k.strip().lower(), v.strip()))
    prof["answers"] = answers
    return prof


def answer_source(label, prof):
    """(answer, where it came from) for a form question."""
    low = label.lower()
    for kw, ans in prof["answers"]:
        if kw in low:
            return ans, f"your saved answer '{kw}'"
    for rx, key in FIELD_RULES:
        if re.search(rx, low) and prof.get(key):
            return str(prof[key]), f"your profile ({key})"
    return "", ""


def answer_for(label, prof):
    return answer_source(label, prof)[0]


# ---------------- the trace: every step of an application, as JSON in MySQL ----------------
class Trace:
    def __init__(self, app_id, ctx=None):
        self.app_id, self.ctx = app_id, ctx

    def __call__(self, step, text, **data):
        item = {"t": time.strftime("%Y-%m-%d %H:%M:%S"), "step": step, "text": text}
        if data:
            item["data"] = data
        try:
            db.app_trace(self.app_id, item)
        except Exception:  # noqa: BLE001
            pass
        if self.ctx is not None:
            small = {k: (v if len(str(v)) < 300 else str(v)[:300] + "…") for k, v in data.items()}
            self.ctx.step(text, app_step=step, **small)
        else:
            print(f"    [{step}] {text}")


# ---------------- browser steps ----------------
def _has_form(page):
    try:
        return page.evaluate("""() => {
          const vis = [...document.querySelectorAll('input, textarea')].filter(e => e.offsetParent && !['hidden','submit','button','search'].includes(e.type));
          return !!document.querySelector('input[type=file]') && vis.length >= 3
              || !!document.querySelector('input[type=email]') && vis.length >= 3; }""")
    except Exception:  # noqa: BLE001
        return False


def find_form(page, url, trace):
    trace("open", f"Opening the job page: {url}", url=url)
    page.goto(url, wait_until="domcontentloaded", timeout=45000)
    page.wait_for_timeout(2500)
    for _ in range(4):
        page = page.context.pages[-1]
        cur = page.url
        if re.search(LOGIN_WALLS, cur, re.I):
            raise NeedsYou(f"{domain(cur)} asks you to log in (LinkedIn / Naukri / Workday...). "
                           "JobBot never logs in for you: open the link and apply there.")
        ats = ats_of(cur)
        frame = page.locator("iframe#grnhse_iframe, iframe[src*='greenhouse.io/embed']")
        if frame.count():
            src = frame.first.get_attribute("src")
            trace("navigate", "The form is embedded (Greenhouse): opening it directly", url=src)
            page.goto(src, wait_until="domcontentloaded")
            page.wait_for_timeout(2000)
            continue
        base = cur.split("?")[0].split("#")[0].rstrip("/")
        if ats == "lever" and not base.endswith("/apply"):
            trace("navigate", "Lever posting: going to its /apply page", url=base + "/apply")
            page.goto(base + "/apply", wait_until="domcontentloaded")
            page.wait_for_timeout(2000)
            continue
        if ats == "ashby" and not base.endswith("/application"):
            trace("navigate", "Ashby posting: going to its /application page", url=base + "/application")
            page.goto(base + "/application", wait_until="domcontentloaded")
            page.wait_for_timeout(2500)
            continue
        if _has_form(page):
            return page, ats or "generic"
        links = page.evaluate(APPLY_LINK_JS)
        if not links:
            break
        best = next((l for l in links if ats_of(l["href"])), links[0])
        trace("navigate", f"Following the '{best['text']}' link", url=best["href"] or "(button)")
        if best["href"] and best["href"].startswith("http"):
            page.goto(best["href"], wait_until="domcontentloaded", timeout=45000)
        else:
            page.locator(f"[data-jb-apply='{best['k']}']").first.click()
        page.wait_for_timeout(3000)
    page = page.context.pages[-1]
    if _has_form(page):
        return page, ats_of(page.url) or "generic"
    raise NeedsYou("Couldn't find an application form on the job page. Open the link to apply.")


def fill_form(page, prof, resume_pdf, cover_pdf, cover_text, ask_ai, prev):
    """Returns (filled, missing). filled = [[question, value, where the value came from], ...]
    prev = {question: (value, source)} from the previous fill (and your answers): reused as-is, so the
    form that is submitted has exactly the values you reviewed."""
    fields = page.evaluate(SCAN_JS)
    filled, missing, groups, uploaded = [], [], {}, False

    def put(label, value, source):
        filled.append([label[:200], str(value), source])

    for f in fields:
        loc = page.locator(f"[data-jb='{f['i']}']").first
        label, low = f["label"], f["label"].lower()
        try:
            if f["type"] == "file":
                if "cover" in low:
                    loc.set_input_files(str(cover_pdf))
                    put(label or "Cover letter", "cover_letter.pdf", "your tailored cover letter")
                elif not uploaded or re.search(r"resume|cv\b|curriculum", low):
                    loc.set_input_files(str(resume_pdf))
                    put(label or "Resume", "resume.pdf", "your tailored resume")
                    uploaded = True
                continue
            if f["type"] == "radio":
                groups.setdefault(f["name"] or f["group"], []).append(f)
                continue
            if f["type"] == "checkbox":
                text = f"{f['group']} {label}".strip()[:200]
                yes = str(prev.get(text, ("",))[0]).lower() in ("yes", "y", "true", "checked")
                if f["required"] and re.search(CONSENT_RE, text, re.I):
                    loc.check()
                    put(label, "checked", "required consent box")
                elif yes:
                    loc.check()
                    put(text, "yes", "your answer")
                elif f["required"] and not f["checked"]:
                    missing.append(text)
                continue
            if f["tag"] == "select":
                ans, src = prev[label] if prev.get(label) else answer_source(label, prof)
                choice = next((o for o in f["options"] if ans and ans.lower() in o.lower()), None)
                if choice:
                    loc.select_option(label=choice)
                    put(label, choice, src)
                elif f["required"] and f["value"] in ("", None):
                    missing.append(label)
                continue
            if f["value"]:
                continue
            val, src = prev[label] if prev.get(label) else answer_source(label, prof)
            if not val and re.search(COVER_RE, low):
                val, src = cover_text, "your tailored cover letter"
            if not val and f["tag"] == "textarea" and len(label) > 12 and re.search(OPEN_Q_RE, low):
                val, src = ask_ai(label), "AI answer from your resume"
            if val:
                loc.fill(str(val))
                put(label, val, src)
            elif f["required"]:
                missing.append(label or f["name"])
        except Exception as e:  # noqa: BLE001 - one odd field must not stop the rest
            if type(e).__name__ in ("Cancelled", "Interrupted"):
                raise                                   # you cancelled (or the worker is stopping)
            if f["required"]:
                missing.append(label or f["name"])

    for name, opts in groups.items():
        question = opts[0]["group"] or name
        ans, src = prev[question] if prev.get(question) else answer_source(question, prof)
        ans = ans.lower()
        pick = next((o for o in opts if ans and (o["label"].lower() == ans or
                                                 o["label"].lower().startswith(ans))), None)
        if pick:
            page.locator(f"[data-jb='{pick['i']}']").first.check()
            put(question, pick["label"], src)
        elif any(o["required"] for o in opts) and not any(o["checked"] for o in opts):
            missing.append(question)
    if not uploaded:
        missing.append("Resume upload (no file field found)")
    return filled, list(dict.fromkeys(m for m in missing if m))


def captcha_visible(page):
    loc = page.locator(CAPTCHA_SEL)
    return any(loc.nth(i).is_visible() for i in range(min(loc.count(), 5)))


def submit(page, trace):
    buttons = page.locator("button[type=submit], input[type=submit], button")
    target, label = None, ""
    for i in range(min(buttons.count(), 60)):
        b = buttons.nth(i)
        try:
            t = (b.inner_text() or b.get_attribute("value") or "").strip()
        except Exception:  # noqa: BLE001
            continue
        if b.is_visible() and re.search(r"submit|send application|^apply\b|apply now", t, re.I):
            target, label = b, t
    if target is None:
        raise NeedsYou("Couldn't find the Submit button.")
    trace("submit", f"Clicking the '{label[:40]}' button", button=label[:60])
    target.click()
    for _ in range(20):
        page.wait_for_timeout(1000)
        body = page.inner_text("body")[:20000]
        m = CONFIRM_RE.search(body)
        if m or re.search(r"thank|confirm|success", page.url, re.I):
            snippet = body[max(0, m.start() - 60): m.end() + 100].strip() if m else page.url
            trace("confirmation", "The site confirmed the application", seen=snippet[:300], url=page.url)
            return True
    errors = page.locator("[aria-invalid=true], .error:visible, .field-error:visible").count()
    raise NeedsYou("Submitted, but no confirmation appeared" +
                   (f" ({errors} field(s) show errors)." if errors else ".") +
                   " Check the screenshot or finish from the link.")


# ---------------- one application ----------------
def ensure_files(cfg, row, log):
    import main
    if not row.get("folder") or not Path(row["folder"]).exists():
        log("No tailored resume yet: tailoring it first (AI)")
        main.tailor_job(cfg, row["id"], log)
        row = db.get_job(row["id"])
    folder = Path(row["folder"])
    pdf = folder / "resume.pdf"
    md = folder / "resume.md"
    if not pdf.exists() or pdf.stat().st_mtime < md.stat().st_mtime:
        utils.markdown_to_pdf(md.read_text(encoding="utf-8"), pdf)
    cover_text = (folder / "cover_letter.txt").read_text(encoding="utf-8")
    cover_pdf = folder / "cover_letter.pdf"
    if not cover_pdf.exists():
        utils.markdown_to_pdf(cover_text.replace("\n", "\n\n"), cover_pdf)
    return row, pdf, cover_pdf, cover_text


def take_submit_slot(cfg):
    """Daily limit, safe with several browsers working at once (Redis counter)."""
    cap = int(cfg.get("apply", {}).get("max_per_day", 15))
    try:
        import jobqueue as jq
        key = jq.P + f"submits:{time.strftime('%Y-%m-%d')}"
        n = jq.r().incr(key)
        jq.r().expire(key, 2 * 86400)
        if n == 1 and db.submitted_today():         # Redis was restarted today: start from MySQL's count
            n = jq.r().incrby(key, db.submitted_today())
        if n > cap:
            jq.r().decr(key)
            return False
        return True
    except Exception:  # noqa: BLE001 - no Redis (command line): fall back to MySQL's count
        return db.submitted_today() < cap


def release_submit_slot():
    try:
        import jobqueue as jq
        jq.r().decr(jq.P + f"submits:{time.strftime('%Y-%m-%d')}")
    except Exception:  # noqa: BLE001
        pass


def apply_one(cfg, app, trace, check=lambda: None):
    from playwright.sync_api import sync_playwright
    row = db.get_job(app["job_id"])
    SHOTS.mkdir(parents=True, exist_ok=True)
    shot = SHOTS / f"app{app['id']}_{int(time.time())}.jpg"
    submitting = app["state"] == "submit"
    trace("start", f"{'Submitting' if submitting else 'Filling'} the application for {row['title']} @ "
                   f"{row['company']} (mode: {'check first' if app['mode'] == 'review' else 'submit directly'})",
          attempt=(app.get("attempts") or 0) + 1)
    db.app_update(app["id"], state="submitting" if submitting else "filling", started=db.now(), error=None)
    if not str(row["url"]).startswith("http"):
        db.app_update(app["id"], state="needs_you", finished=db.now(),
                      error="This job has no link. Apply yourself, then mark it Applied.")
        trace("needs_you", "This job has no link: apply yourself, then mark it Applied")
        return "needs_you"
    row, resume_pdf, cover_pdf, cover_text = ensure_files(cfg, row, lambda m: trace("files", m))
    trace("files", "Using your tailored resume and cover letter", resume=resume_pdf.name,
          folder=Path(row["folder"]).name)
    resume_md = utils.load_resume(cfg["profile"]["resume_file"])
    prof = applicant(cfg, resume_md)
    prev = {f[0]: (f[1], f[2] if len(f) > 2 else "earlier fill") for f in (app.get("filled") or [])
            if f and str(f[1]).strip()}
    acfg = cfg.get("apply", {})
    llm = None

    def ask_ai(question):
        nonlocal llm
        if not acfg.get("ai_answers", True):
            return ""
        import main
        llm = llm or main.make_llm(cfg)
        job = main.job_from_row(row)
        ans, made_up = agent.drop_unsupported_numbers(agent.answer_question(llm, resume_md, job, question),
                                                      resume_md, agent._job_text(job))
        if made_up:
            trace("honesty", f"Removed {len(made_up)} sentence(s) with a number that isn't in your resume",
                  removed=made_up)
        trace("ai_answer", f"AI answered '{question[:80]}' from your resume" if ans else
              f"AI left '{question[:80]}' for you (not in your resume)", question=question, answer=ans)
        return ans

    page = None
    check()
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=acfg.get("headless", True))
        ctx = browser.new_context(viewport={"width": 900, "height": 1100}, locale="en-US")
        try:
            page, ats = find_form(ctx.new_page(), row["url"], trace)
            db.app_update(app["id"], ats=ats, apply_url=page.url)
            trace("form_found", f"Application form found ({ats})", url=page.url, ats=ats)
            check()
            filled, missing = fill_form(page, prof, resume_pdf, cover_pdf, cover_text, ask_ai, prev)
            for q, v, src in filled:
                trace("field", f"{q[:70]} = {str(v)[:70]}  ({src})", question=q, value=v, source=src)
            page.screenshot(path=str(shot), full_page=True, type="jpeg", quality=65)
            trace("screenshot", f"Filled {len(filled)} field(s); screenshot saved", file=shot.name)
            if missing:
                db.app_update(app["id"], state="needs_you", filled=filled, missing=missing,
                              screenshot=str(shot), finished=db.now(),
                              error="Some questions need your answer.")
                trace("needs_you", f"{len(missing)} question(s) need your answer", questions=missing)
                return "needs_you"
            if app["state"] == "queued" and app["mode"] == "review":
                db.app_update(app["id"], state="review", filled=filled, missing=[],
                              screenshot=str(shot), finished=db.now())
                db.add_event(row["id"], "apply:review", "Form filled; waiting for your OK")
                trace("review", "Form filled. Waiting for you to check the screenshot and tap Submit")
                return "review"
            if captcha_visible(page):
                raise NeedsYou("The form has a CAPTCHA. JobBot never solves CAPTCHAs: open the link and submit it yourself.")
            check()
            if not take_submit_slot(cfg):
                raise NeedsYou(f"Daily limit of {acfg.get('max_per_day', 15)} submitted applications reached. "
                               "Tap Retry tomorrow (or raise the limit in Settings).")
            try:
                submit(page, trace)
            except Exception:
                release_submit_slot()
                raise
            page.screenshot(path=str(shot), full_page=True, type="jpeg", quality=65)
            db.app_update(app["id"], state="submitted", filled=filled, missing=[],
                          screenshot=str(shot), finished=db.now())
            db.update_job(row["id"], status="applied", note="Applied by JobBot")
            trace("done", "Submitted. The job is marked Applied", file=shot.name)
            return "submitted"
        except NeedsYou as e:
            if page is not None:
                try:
                    page.screenshot(path=str(shot), full_page=True, type="jpeg", quality=65)
                except Exception:  # noqa: BLE001
                    pass
            db.app_update(app["id"], state="needs_you", error=str(e), finished=db.now(),
                          screenshot=str(shot) if shot.exists() else None)
            trace("needs_you", str(e))
            return "needs_you"
        except Exception as e:  # noqa: BLE001
            db.app_update(app["id"], state="failed", error=f"{type(e).__name__}: {str(e)[:400]}",
                          finished=db.now(), screenshot=str(shot) if shot.exists() else None)
            trace("failed", f"{type(e).__name__}: {str(e)[:300]}")
            if type(e).__name__ in ("Cancelled", "Interrupted"):
                raise
            return "failed"
        finally:
            browser.close()


def permission_for(app):
    """The approval you gave for this application, or None."""
    a = db.approval_get(app["approval_id"]) if app.get("approval_id") else None
    return a if a and a["decision"] == "granted" else None


def submit_permission(app):
    return db.q1("SELECT id, ts FROM approvals WHERE action='submit' AND ref=%s AND decision='granted' "
                 "ORDER BY id DESC LIMIT 1", (str(app["id"]),))


NO_PERMISSION = ("No permission is recorded for this application. Cancel it, then apply again with the "
                 "permission box ticked.")


def blocked(app, ctx, why, state="needs_you"):
    """Stop for a missing permission and leave the application where you see it (your inbox), never
    stuck 'in progress'. Returns the exception to raise."""
    import jobqueue as jq
    db.app_update(app["id"], state=state, error=why, finished=db.now())
    Trace(app["id"], ctx)("blocked", f"Stopped before doing anything: {why}")
    return jq.NeedsPermission(why)


def h_apply(ctx):
    """Worker handler. Checks your permission again before touching anything."""
    app = db.app_get(int(ctx.payload["app_id"]))
    if not app:
        return {"skipped": "application not found"}
    if app["state"] in ("cancelled", "submitted"):
        ctx.step(f"Nothing to do: the application is {app['state']}")
        return {"skipped": app["state"]}
    if not permission_for(app):
        raise blocked(app, ctx, NO_PERMISSION)
    if app["state"] == "submit" and app["mode"] == "review" and not submit_permission(app):
        raise blocked(app, ctx, "You haven't approved submitting this form: check it and tap Submit.", "review")
    trace = Trace(app["id"], ctx)
    return {"result": apply_one(ctx.cfg, app, trace, ctx.check)}
