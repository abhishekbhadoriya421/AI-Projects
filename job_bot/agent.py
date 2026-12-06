"""LLM tasks: score job fit, tailor resume, write cover letter, check for fabrication."""

import re

import learning

MAX_JD_CHARS = 6000  # keep prompts inside the context window

SCORE_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "score": {"type": "integer", "minimum": 0, "maximum": 100},
        "verdict": {"type": "string", "enum": ["apply", "maybe", "skip"]},
        "shortlist_chance": {"type": "integer", "minimum": 0, "maximum": 100},
        "chance_reason": {"type": "string"},
        "matching_skills": {"type": "array", "items": {"type": "string"}},
        "missing_skills": {"type": "array", "items": {"type": "string"}},
        "keywords_to_use": {"type": "array", "items": {"type": "string"}},
        "resume_changes": {"type": "array", "items": {"type": "string"}},
        "skills_to_learn": {"type": "array", "items": {"type": "string"}},
        "reason": {"type": "string"},
        "how_to_apply": {"type": "string"},
        "apply_email": {"type": "string"},
    },
    "required": ["summary", "score", "verdict", "shortlist_chance", "chance_reason",
                 "matching_skills", "missing_skills", "keywords_to_use", "resume_changes",
                 "skills_to_learn", "reason", "how_to_apply", "apply_email"],
}

VERIFY_SCHEMA = {
    "type": "object",
    "properties": {
        "fabricated_claims": {"type": "array", "items": {"type": "string"}},
        "ok": {"type": "boolean"},
    },
    "required": ["fabricated_claims", "ok"],
}


def _job_text(job):
    return (f"Title: {job['title']}\nCompany: {job['company']}\nLocation: {job['location']}\n\n"
            f"{job['description'][:MAX_JD_CHARS]}")


YEARS_RE = re.compile(r"(\d{1,2}(?:\.\d)?)\s*\+?\s*(?:(?:-|–|to)\s*\d{1,2}\s*)?\+?\s*"
                      r"(?:years?|yrs?)\b(?:\W+\w+){0,4}?\W+(?:experience|exp\b|professional|"
                      r"industry|working|hands-on|building|developing|in\b|of\b|with\b)", re.I)


def years_required(text):
    """Minimum years of experience the job asks for, or None. '3-5 years' -> 3, '5+ yrs' -> 5."""
    found = [float(m.group(1)) for m in YEARS_RE.finditer(text or "")]
    found = [y for y in found if 0 < y <= 15]
    return max(found[:3]) if found else None


def score_job(llm, resume, job, years_exp=None):
    """One AI call: fit score, short job summary, shortlist chance, resume changes, skills to learn."""
    system = (
        "You are a strict technical recruiter. Compare the candidate's resume with the job.\n"
        "summary: 2-3 short sentences ONLY about the job (not the candidate): what the role is, "
        "main tech stack, seniority, location/remote, and salary if the job states one.\n"
        "score 0-100: how well the candidate meets the REQUIRED qualifications (experience level, "
        "core skills, location/eligibility). Be honest; do not inflate.\n"
        "shortlist_chance 0-100: realistic chance a recruiter shortlists this candidate for an "
        "interview. Lower it for missing must-have skills, fewer years than asked, location or "
        "work-permit limits, and very competitive worldwide-remote roles. chance_reason: one "
        "sentence.\n"
        "keywords_to_use: important job keywords the candidate genuinely has.\n"
        "resume_changes: up to 5 concrete edits that make the resume fit THIS job using only facts "
        "already in the resume (e.g. move a relevant bullet up, mirror the job's wording, put a "
        "matching project first). Never suggest adding skills or experience the candidate lacks.\n"
        "skills_to_learn: up to 5 short skill names the job wants that the candidate lacks "
        "(e.g. 'Docker', 'AWS Lambda').\n"
        "how_to_apply: one short sentence on how the posting says to apply (e.g. 'Apply through "
        "the job link', 'Email your CV to jobs@acme.com with the subject Backend Developer').\n"
        "apply_email: the email address the posting asks applications to be sent to, copied "
        "exactly; empty string if it does not ask for applications by email.\n"
        "Reply in JSON.")
    if years_exp:
        system += f"\nThe candidate has about {years_exp} years of professional experience."
    user = f"RESUME:\n{resume}\n\n---\nJOB:\n{_job_text(job)}"
    a = llm.ask_json(system + learning.addendum("score"), user, schema=SCORE_SCHEMA, purpose="analyse job")
    return clean_analysis(adjust(a, years_required(job.get("description", "")), years_exp), resume)


def clean_analysis(a, resume):
    """Keep the analysis honest: 'matching' skills must be in the resume, suggested edits must
    not add skills, summary stays short. Also applied to older stored analyses when shown."""
    a = dict(a)
    a["matching_skills"] = [s for s in a.get("matching_skills") or [] if _in_resume(s, resume)
                            or all(_in_resume(w, resume) for w in re.split(r"[/,]| and ", s) if w.strip())]
    a["resume_changes"] = honest_changes(a.get("resume_changes") or [], resume, forbidden_terms(resume, a))
    if a.get("summary"):
        a["summary"] = " ".join(re.split(r"(?<=[.!?])\s+", a["summary"].strip())[:3])
    return a


TECH_TOKEN = re.compile(r"\b(?:[A-Za-z]+\d[\w.+#]*|[A-Za-z]+\.(?:js|ts|io|net)|[A-Z]{2,}[a-z]*\d*|"
                        r"[a-z]+[A-Z]\w*)\b")


def honest_changes(changes, resume, forbidden):
    """Drop suggested resume edits that would add skills or tools the resume doesn't have."""
    keep = []
    for c in changes:
        if re.search(r"familiar(ity)? with|basic knowledge|exposure to|learn(ing)?\b", c, re.I):
            continue
        if any(_has(t, c) for t in forbidden):
            continue
        quoted = " ".join(re.findall(r"['\"‘“]([^'\"’”]{4,})['\"’”]", c))
        if any(not _in_resume(tok, resume) for tok in TECH_TOKEN.findall(quoted) if len(tok) > 2):
            continue
        keep.append(c)
    return keep


def _in_resume(tok, resume):
    """'Express.js' ~ 'Express JS' ~ 'Express', 'RESTful' ~ 'REST'."""
    variants = {tok, re.sub(r"\.?js$", "", tok, flags=re.I), re.sub(r"ful$", "", tok)}
    return any(len(v) > 1 and _has(v, resume) for v in variants)


def adjust(a, need, have):
    """Code-level sanity checks on the model's numbers."""
    a["score"] = max(0, min(100, int(a.get("score") or 0)))
    chance = max(0, min(100, int(a.get("shortlist_chance") or 0)))
    chance = min(chance, a["score"] + 10)           # can't be much likelier than the fit itself
    if need and have:
        gap = need - float(have)
        if gap >= 2:
            chance = min(chance, 20)
            a["chance_reason"] = (f"Asks for {need:g}+ years, you have {have}. "
                                  + a.get("chance_reason", ""))
        elif gap > 0.5:
            chance = min(chance, 45)
    a["shortlist_chance"] = chance
    a["years_required"] = need
    for k in ("resume_changes", "skills_to_learn", "missing_skills", "matching_skills",
              "keywords_to_use"):
        a[k] = [str(i).strip() for i in (a.get(k) or []) if str(i).strip()][:8]
    a.setdefault("summary", a.get("reason", ""))
    return a


ANSWER_SCHEMA = {"type": "object", "properties": {"answer": {"type": "string"}},
                 "required": ["answer"]}


def answer_question(llm, resume, job, question):
    """Short honest answer to an open application question (e.g. 'Why do you want to join?')."""
    system = ("You fill in a job application for the candidate, in the first person.\n"
              "Motivation or experience questions ('Why do you want to work here?', 'Tell us "
              "about a project', 'Why are you a good fit?'): answer in 2-4 sentences by linking "
              "what the job does to the candidate's REAL experience, projects and skills from "
              "the resume. Never invent experience, employers, numbers or skills.\n"
              "Factual questions the resume does not state (salary, notice period, visa or work "
              "permit, dates, legal or personal questions): answer with an empty string.\n"
              "No placeholders. Reply in JSON.")
    user = (f"RESUME:\n{resume}\n\n---\nJOB:\n{_job_text(job)[:2500]}\n\n---\n"
            f"QUESTION: {question}")
    return llm.ask_json(system, user, schema=ANSWER_SCHEMA, purpose="answer a form question").get("answer", "").strip()


# ---------- code-level guards (small models don't always obey prompt rules) ----------
def _has(term, text):
    return re.search(r"(?<![\w.])" + re.escape(term) + r"(?![\w])", text, re.I) is not None


def resume_skills(resume):
    """Skills listed in the resume's skills section ('- **Backend:** Node.js, Express, ...')."""
    out, inside = [], False
    for line in resume.splitlines():
        s = line.strip()
        if s.startswith("#"):
            inside = "skill" in s.lower()
            continue
        if inside and s:
            s = re.sub(r"^[-*•]\s*(\*\*[^*]+\*\*:?|[^:]{1,40}:)?", "", s)
            for part in re.split(r"[,;|]|\s/\s", s):
                part = re.sub(r"\([^)]*\)", "", part).strip(" .*")
                if 1 < len(part) <= 40:
                    out.append(part)
    return list(dict.fromkeys(out))


def skill_overlap(skills, text):
    """Which of your skills a job posting mentions (no AI: plain text matching)."""
    return [s for s in skills if _in_resume(s, text)]


def forbidden_terms(resume, analysis):
    """Skills the job wants that the original resume never mentions: must not appear in output."""
    terms = set()
    for skill in analysis.get("missing_skills", []):
        core = re.sub(r"\b(experience|knowledge|skills?|proficiency|familiarity|"
                      r"with|in|of|hands-on|strong|expertise)\b", " ", skill, flags=re.I)
        for part in re.split(r"[,/;()]| and | or ", core):
            part = " ".join(part.split())
            if 2 <= len(part) <= 30 and not _has(part, resume):
                terms.add(part)
    return sorted(terms, key=len, reverse=True)


UNSUPPORTED = [r"\bavailable to (join|start)\b", r"\bjoin immediately\b", r"\bnotice period\b",
               r"\bsalary\b", r"\brelocat"]


def sanitize(text, resume, forbidden):
    """Remove sentences / list items that mention forbidden skills, and stray notes.
    Returns (clean_text, removed_snippets)."""
    removed = []
    patterns = [re.compile(r"(?<![\w.])" + re.escape(t) + r"(?![\w])", re.I) for t in forbidden]
    patterns += [re.compile(p, re.I) for p in UNSUPPORTED]
    out = []
    for line in text.splitlines():
        s = line.strip()
        if re.match(r"^(\*?_?note:|\*note|---+$)", s, re.I):   # model commentary / separators
            continue
        if not any(p.search(line) for p in patterns):
            out.append(line)
            continue
        m = re.match(r"^(\s*(?:[-*•]\s+)?(?:\*\*[^*]+\*\*:?\s*)?)(.*)$", line)
        prefix, body = m.group(1), m.group(2)
        if "," in body and not re.search(r"[.!?]\s", body):    # a comma list, e.g. skills
            items = [i for i in re.split(r",\s*(?![^()]*\))", body)]
            keep = [i for i in items if not any(p.search(i) for p in patterns)]
            removed += [i.strip() for i in items if i not in keep]
            body = ", ".join(keep)
        else:                                                  # prose: drop whole sentences
            sents = re.split(r"(?<=[.!?])\s+", body)
            keep = [x for x in sents if not any(p.search(x) for p in patterns)]
            removed += [x.strip() for x in sents if x not in keep]
            body = " ".join(keep)
        if body.strip():
            out.append(prefix + body)
    clean = "\n".join(out).strip()
    if not _has("senior", resume):                             # don't promote the candidate
        clean = re.sub(r"\bSenior\s+(?=[A-Z]?\w*\s*(Node|Software|Backend|Full|Developer|Engineer))",
                       "", clean)
    return clean, removed


# ---------- numbers: the AI must not invent figures ("99.9% uptime", "50,000 users") ----------
NUM_TOKEN = re.compile(r"(?<![\w.])(\d[\d,]*(?:\.\d+)?)\s*(k\b|K\b|%|\+)?")
# lines checked as a whole elsewhere or not claims: links, email addresses, phone numbers, a date line
LEAVE_LINE = re.compile(r"https?://|www\.|\S@\S|(?:\+?\d[\s()-]{0,3}){10,}|"
                        r"^\W*(\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}|[A-Za-z]+\.?\s+\d{1,2},?\s+\d{4}|"
                        r"\d{1,2}\s+[A-Za-z]+\.?,?\s+\d{4})\W*$")


def _num_forms(tok, suffix=""):
    """'1,00,000' -> {'100000'}; '100K' -> {'100', '100000'}; '2.50' -> {'2.50', '2.5'}"""
    n = tok.replace(",", "")
    forms = {n}
    try:
        f = float(n)
        forms.add(f"{f:g}")
        if suffix.lower() == "k":
            forms.add(f"{f * 1000:g}")
    except ValueError:
        pass
    return forms


def known_numbers(*texts):
    have = set()
    for t in texts:
        for m in NUM_TOKEN.finditer(str(t or "")):
            have |= _num_forms(m.group(1), m.group(2) or "")
    return have


def drop_unsupported_numbers(text, *sources):
    """Remove sentences containing a number that appears in none of the sources (your resume, the
    job posting...). Small models sometimes add impressive-sounding figures. Returns (text, removed)."""
    have = known_numbers(*sources)

    def made_up(s):
        return [m.group(0).strip() for m in NUM_TOKEN.finditer(s)
                if not _num_forms(m.group(1), m.group(2) or "") & have]

    out, removed = [], []
    for line in (text or "").splitlines():
        if not line.strip() or LEAVE_LINE.search(line) or not made_up(line):
            out.append(line)
            continue
        m = re.match(r"^(\s*(?:[-*•]\s+)?(?:\*\*[^*]+\*\*:?\s*)?)(.*)$", line)
        prefix, body = m.group(1), m.group(2)
        sents = re.split(r"(?<=[.!?])\s+", body)
        keep = [x for x in sents if not made_up(x)]
        removed += [x.strip() for x in sents if made_up(x)]
        if keep:
            out.append(prefix + " ".join(keep))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip(), removed


def tailor_resume(llm, resume, job, analysis, forbidden=()):
    system = (
        "You are an expert resume writer. Rewrite the candidate's resume so it targets the job "
        "below and passes ATS keyword screening.\n"
        "STRICT RULES:\n"
        "1. NEVER invent jobs, employers, dates, degrees, certifications, skills, tools or numbers "
        "that are not in the original resume. A skill the job asks for but the resume lacks must "
        "NOT appear anywhere, not even as 'familiarity'.\n"
        "2. You MAY reorder sections and bullets, rephrase bullets with strong action verbs, "
        "mirror the job's wording for skills the candidate really has, and drop irrelevant items.\n"
        "3. Start with a 2-3 line professional summary aimed at this role, describing the "
        "candidate by their REAL title and experience from the resume (never the target job's "
        "title or seniority).\n"
        "4. Keep contact details, job titles, employer names and dates EXACTLY as in the "
        "original.\n"
        "5. Keep every bullet under the job or project it came from. Never move project work "
        "into Work Experience or vice versa.\n"
        "6. Output ONLY the resume in clean Markdown (# Name, ## Sections, - bullets). "
        "No notes, no commentary.")
    user = (f"ORIGINAL RESUME:\n{resume}\n\n---\nTARGET JOB:\n{_job_text(job)}\n\n---\n"
            f"Keywords the candidate genuinely has (emphasise these): "
            f"{', '.join(analysis.get('keywords_to_use', []))}")
    if forbidden:
        user += f"\n\nThe candidate does NOT have these. Do not mention them: {', '.join(forbidden)}"
    return llm.ask(system + learning.addendum("resume"), user, purpose="tailor resume")


def cover_letter(llm, resume, job, forbidden=()):
    system = ("Write a concise, specific cover letter (max 250 words) for this job using ONLY facts "
              "from the resume. Start directly with 'Dear Hiring Manager,' (no address block, no "
              "date). Mention the company and role, 2-3 concrete relevant achievements, and a short "
              "closing signed with the candidate's real name from the resume. Never use "
              "placeholders in square brackets. Do not mention availability, joining date, notice "
              "period, salary or relocation. Output only the letter.")
    user = f"RESUME:\n{resume}\n\n---\nJOB:\n{_job_text(job)}"
    if forbidden:
        user += f"\n\nThe candidate does NOT have these. Do not mention them: {', '.join(forbidden)}"
    letter = llm.ask(system + learning.addendum("cover"), user, temperature=0.5, purpose="cover letter")
    # drop leftover placeholder lines such as "[Recipient's Name]"
    lines = [l for l in letter.splitlines() if not re.fullmatch(r"\s*\[[^\]]+\]\s*,?\s*", l)]
    return "\n".join(lines).strip()


def verify(llm, original, tailored):
    system = ("You are a fact checker. List every claim in the TAILORED resume (employer, title, "
              "date, degree, certification, skill, tool, metric) that is NOT supported by the "
              "ORIGINAL resume. Rephrasing is fine; new facts are not. ok=true if none. JSON only.")
    user = f"ORIGINAL:\n{original}\n\n---\nTAILORED:\n{tailored}"
    return llm.ask_json(system, user, schema=VERIFY_SCHEMA, purpose="fact-check resume")
