"""Apply to jobs on your behalf, only with your permission.

Flow (an application is only ever created by you, in the app, for jobs you picked):
  queued  -> the bot opens the job link in a hidden browser, finds the application form,
             fills your details, uploads your tailored resume (PDF), pastes the cover letter
  review  -> (default mode) it stops and shows you a screenshot of the filled form
  submit  -> you tapped "Submit" -> it fills the form again and submits it
  submitted / needs_you / failed

It never solves CAPTCHAs, never logs in to sites (LinkedIn, Naukri, Workday...), and never
invents answers: questions it can't answer from your profile or resume go to "needs_you",
with the link so you can finish the form yourself.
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


def answer_for(label, prof):
    low = label.lower()
    for kw, ans in prof["answers"]:
        if kw in low:
            return ans
    for rx, key in FIELD_RULES:
        if re.search(rx, low) and prof.get(key):
            return str(prof[key])
    return ""


# ---------------- browser steps ----------------
def _has_form(page):
    try:
        return page.evaluate("""() => {
          const vis = [...document.querySelectorAll('input, textarea')].filter(e => e.offsetParent && !['hidden','submit','button','search'].includes(e.type));
          return !!document.querySelector('input[type=file]') && vis.length >= 3
              || !!document.querySelector('input[type=email]') && vis.length >= 3; }""")
    except Exception:  # noqa: BLE001
        return False


def find_form(page, url, log):
    page.goto(url, wait_until="domcontentloaded", timeout=45000)
    page.wait_for_timeout(2500)
    for _ in range(4):
        page = page.context.pages[-1]
        cur = page.url
        if re.search(LOGIN_WALLS, cur, re.I):
            raise NeedsYou("This site asks you to log in (LinkedIn / Naukri / Workday...). "
                           "Open the link and apply there.")
        ats = ats_of(cur)
        frame = page.locator("iframe#grnhse_iframe, iframe[src*='greenhouse.io/embed']")
        if frame.count():
            page.goto(frame.first.get_attribute("src"), wait_until="domcontentloaded")
            page.wait_for_timeout(2000)
            continue
        base = cur.split("?")[0].split("#")[0].rstrip("/")
        if ats == "lever" and not base.endswith("/apply"):
            page.goto(base + "/apply", wait_until="domcontentloaded")
            page.wait_for_timeout(2000)
            continue
        if ats == "ashby" and not base.endswith("/application"):
            page.goto(base + "/application", wait_until="domcontentloaded")
            page.wait_for_timeout(2500)
            continue
        if _has_form(page):
            return page, ats or "generic"
        links = page.evaluate(APPLY_LINK_JS)
        if not links:
            break
        best = next((l for l in links if ats_of(l["href"])), links[0])
        log(f"    following '{best['text']}' link")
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
    fields = page.evaluate(SCAN_JS)
    filled, missing, groups, uploaded = [], [], {}, False

    def put(label, value):
        filled.append([label[:200], str(value)])

    for f in fields:
        loc = page.locator(f"[data-jb='{f['i']}']").first
        label, low = f["label"], f["label"].lower()
        try:
            if f["type"] == "file":
                if "cover" in low:
                    loc.set_input_files(str(cover_pdf))
                    put(label or "Cover letter", "cover_letter.pdf")
                elif not uploaded or re.search(r"resume|cv\b|curriculum", low):
                    loc.set_input_files(str(resume_pdf))
                    put(label or "Resume", "resume.pdf")
                    uploaded = True
                continue
            if f["type"] == "radio":
                groups.setdefault(f["name"] or f["group"], []).append(f)
                continue
            if f["type"] == "checkbox":
                text = f"{f['group']} {label}".strip()[:200]
                yes = str(prev.get(text, "")).lower() in ("yes", "y", "true", "checked")
                if f["required"] and re.search(CONSENT_RE, text, re.I):
                    loc.check()
                    put(label, "checked (consent)")
                elif yes:
                    loc.check()
                    put(text, "yes")
                elif f["required"] and not f["checked"]:
                    missing.append(text)
                continue
            if f["tag"] == "select":
                ans = prev.get(label) or answer_for(label, prof)
                choice = next((o for o in f["options"] if ans and ans.lower() in o.lower()), None)
                if choice:
                    loc.select_option(label=choice)
                    put(label, choice)
                elif f["required"] and f["value"] in ("", None):
                    missing.append(label)
                continue
            if f["value"]:
                continue
            val = prev.get(label) or answer_for(label, prof)
            if not val and re.search(COVER_RE, low):
                val = cover_text
            if not val and f["tag"] == "textarea" and len(label) > 12 and re.search(OPEN_Q_RE, low):
                val = ask_ai(label)
            if val:
                loc.fill(str(val))
                put(label, val)
            elif f["required"]:
                missing.append(label or f["name"])
        except Exception:  # noqa: BLE001 - one odd field must not stop the rest
            if f["required"]:
                missing.append(label or f["name"])

    for name, opts in groups.items():
        question = opts[0]["group"] or name
        ans = (prev.get(question) or answer_for(question, prof)).lower()
        pick = next((o for o in opts if ans and (o["label"].lower() == ans or
                                                 o["label"].lower().startswith(ans))), None)
        if pick:
            page.locator(f"[data-jb='{pick['i']}']").first.check()
            put(question, pick["label"])
        elif any(o["required"] for o in opts) and not any(o["checked"] for o in opts):
            missing.append(question)
    if not uploaded:
        missing.append("Resume upload (no file field found)")
    return filled, list(dict.fromkeys(m for m in missing if m))


def captcha_visible(page):
    loc = page.locator(CAPTCHA_SEL)
    return any(loc.nth(i).is_visible() for i in range(min(loc.count(), 5)))


def submit(page):
    buttons = page.locator("button[type=submit], input[type=submit], button")
    target = None
    for i in range(min(buttons.count(), 60)):
        b = buttons.nth(i)
        try:
            t = (b.inner_text() or b.get_attribute("value") or "").strip()
        except Exception:  # noqa: BLE001
            continue
        if b.is_visible() and re.search(r"submit|send application|^apply\b|apply now", t, re.I):
            target = b
    if target is None:
        raise NeedsYou("Couldn't find the Submit button.")
    target.click()
    for _ in range(20):
        page.wait_for_timeout(1000)
        body = page.inner_text("body")[:20000]
        if CONFIRM_RE.search(body) or re.search(r"thank|confirm|success", page.url, re.I):
            return True
    errors = page.locator("[aria-invalid=true], .error:visible, .field-error:visible").count()
    raise NeedsYou("Submitted, but no confirmation appeared" +
                   (f" ({errors} field(s) show errors)." if errors else ".") +
                   " Check the screenshot or finish from the link.")


# ---------------- one application ----------------
def ensure_files(cfg, row, log):
    import main
    if not row.get("folder") or not Path(row["folder"]).exists():
        log("    tailoring resume first...")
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


def apply_one(cfg, app, log):
    from playwright.sync_api import sync_playwright
    row = db.get_job(app["job_id"])
    SHOTS.mkdir(parents=True, exist_ok=True)
    shot = SHOTS / f"app{app['id']}_{int(time.time())}.jpg"
    log(f"Applying: {row['title']} @ {row['company']} ({'submit' if app['state'] == 'submit' else app['mode']})")
    db.app_update(app["id"], state="filling" if app["state"] == "queued" else "submitting",
                  started=db.now(), error=None)
    if not str(row["url"]).startswith("http"):
        db.app_update(app["id"], state="needs_you", finished=db.now(),
                      error="This job has no link. Apply yourself, then mark it Applied.")
        return "needs_you"
    row, resume_pdf, cover_pdf, cover_text = ensure_files(cfg, row, log)
    resume_md = utils.load_resume(cfg["profile"]["resume_file"])
    prof = applicant(cfg, resume_md)
    prev = {k: v for k, v in (app.get("filled") or [])}
    acfg = cfg.get("apply", {})
    llm = None

    def ask_ai(question):
        nonlocal llm
        if not acfg.get("ai_answers", True):
            return ""
        import main
        llm = llm or main.make_llm(cfg)
        return agent.answer_question(llm, resume_md, main.job_from_row(row), question)

    page = None
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=acfg.get("headless", True))
        ctx = browser.new_context(viewport={"width": 900, "height": 1100}, locale="en-US")
        try:
            page, ats = find_form(ctx.new_page(), row["url"], log)
            db.app_update(app["id"], ats=ats, apply_url=page.url)
            log(f"    form found ({ats}): {page.url[:90]}")
            filled, missing = fill_form(page, prof, resume_pdf, cover_pdf, cover_text, ask_ai, prev)
            log(f"    filled {len(filled)} field(s); {len(missing)} need you")
            page.screenshot(path=str(shot), full_page=True, type="jpeg", quality=65)
            if missing:
                db.app_update(app["id"], state="needs_you", filled=filled, missing=missing,
                              screenshot=str(shot), finished=db.now(),
                              error="Some questions need your answer.")
                return "needs_you"
            if app["state"] == "queued" and app["mode"] == "review":
                db.app_update(app["id"], state="review", filled=filled, missing=[],
                              screenshot=str(shot), finished=db.now())
                db.add_event(row["id"], "apply:review", "Form filled; waiting for your OK")
                log("    waiting for your review in the app")
                return "review"
            if captcha_visible(page):
                raise NeedsYou("The form has a CAPTCHA. Open the link and submit it yourself.")
            submit(page)
            page.screenshot(path=str(shot), full_page=True, type="jpeg", quality=65)
            db.app_update(app["id"], state="submitted", filled=filled, missing=[],
                          screenshot=str(shot), finished=db.now())
            db.update_job(row["id"], status="applied", note="Applied by JobBot")
            log("    ✅ submitted")
            return "submitted"
        except NeedsYou as e:
            if page is not None:
                try:
                    page.screenshot(path=str(shot), full_page=True, type="jpeg", quality=65)
                except Exception:  # noqa: BLE001
                    pass
            db.app_update(app["id"], state="needs_you", error=str(e), finished=db.now(),
                          screenshot=str(shot) if shot.exists() else None)
            log(f"    needs you: {e}")
            return "needs_you"
        except Exception as e:  # noqa: BLE001
            db.app_update(app["id"], state="failed", error=f"{type(e).__name__}: {str(e)[:400]}",
                          finished=db.now(), screenshot=str(shot) if shot.exists() else None)
            log(f"    failed: {e}")
            return "failed"
        finally:
            browser.close()


def process_queue(cfg, log=print, stop=None):
    """Work through the applications you approved, one by one."""
    cap = int(cfg.get("apply", {}).get("max_per_day", 15))
    done = {}
    for app in db.apps_todo():
        if stop is not None and stop.is_set():
            break
        if app["state"] == "submit" or app["mode"] == "auto":
            if db.submitted_today() >= cap:
                log(f"Daily limit of {cap} submitted applications reached; the rest wait until tomorrow.")
                break
        r = apply_one(cfg, app, log)
        done[r] = done.get(r, 0) + 1
        time.sleep(3)
    log(f"Applications: {done or 'nothing to do'}")
    return done
