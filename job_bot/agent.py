"""LLM tasks: score job fit, tailor resume, write cover letter, check for fabrication."""

import re

import learning

MAX_JD_CHARS = 6000  # keep prompts inside the context window

SCORE_SCHEMA = {
    "type": "object",
    "properties": {
        "score": {"type": "integer", "minimum": 0, "maximum": 100},
        "verdict": {"type": "string", "enum": ["apply", "maybe", "skip"]},
        "matching_skills": {"type": "array", "items": {"type": "string"}},
        "missing_skills": {"type": "array", "items": {"type": "string"}},
        "keywords_to_use": {"type": "array", "items": {"type": "string"}},
        "reason": {"type": "string"},
    },
    "required": ["score", "verdict", "matching_skills", "missing_skills",
                 "keywords_to_use", "reason"],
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


def score_job(llm, resume, job):
    system = ("You are a strict technical recruiter. Compare the candidate's resume with the job. "
              "Score 0-100 for how well the candidate meets the REQUIRED qualifications "
              "(experience level, core skills, location/eligibility). Be honest; do not inflate. "
              "keywords_to_use = important job keywords the candidate genuinely has. "
              "Reply in JSON.")
    user = f"RESUME:\n{resume}\n\n---\nJOB:\n{_job_text(job)}"
    return llm.ask_json(system + learning.addendum("score"), user, schema=SCORE_SCHEMA)


# ---------- code-level guards (small models don't always obey prompt rules) ----------
def _has(term, text):
    return re.search(r"(?<![\w.])" + re.escape(term) + r"(?![\w])", text, re.I) is not None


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
    return llm.ask(system + learning.addendum("resume"), user)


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
    letter = llm.ask(system + learning.addendum("cover"), user, temperature=0.5)
    # drop leftover placeholder lines such as "[Recipient's Name]"
    lines = [l for l in letter.splitlines() if not re.fullmatch(r"\s*\[[^\]]+\]\s*,?\s*", l)]
    return "\n".join(lines).strip()


def verify(llm, original, tailored):
    system = ("You are a fact checker. List every claim in the TAILORED resume (employer, title, "
              "date, degree, certification, skill, tool, metric) that is NOT supported by the "
              "ORIGINAL resume. Rephrasing is fine; new facts are not. ok=true if none. JSON only.")
    user = f"ORIGINAL:\n{original}\n\n---\nTAILORED:\n{tailored}"
    return llm.ask_json(system, user, schema=VERIFY_SCHEMA)
