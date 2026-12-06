"""LLM tasks: score job fit, tailor resume, write cover letter, check for fabrication."""

import re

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
    return llm.ask_json(system, user, schema=SCORE_SCHEMA)


def tailor_resume(llm, resume, job, analysis):
    system = (
        "You are an expert resume writer. Rewrite the candidate's resume so it targets the job "
        "below and passes ATS keyword screening.\n"
        "STRICT RULES:\n"
        "1. NEVER invent jobs, employers, dates, degrees, certifications, skills, tools or numbers "
        "that are not in the original resume.\n"
        "2. You MAY reorder sections and bullets, rephrase bullets with strong action verbs, "
        "mirror the job's wording for skills the candidate really has, and drop irrelevant items.\n"
        "3. Start with a 2-3 line professional summary aimed at this role.\n"
        "4. Keep contact details, job titles, employer names and dates EXACTLY as in the "
        "original (never rename a job title to match the target role).\n"
        "5. Output ONLY the resume in clean Markdown (# Name, ## Sections, - bullets). "
        "No commentary.")
    user = (f"ORIGINAL RESUME:\n{resume}\n\n---\nTARGET JOB:\n{_job_text(job)}\n\n---\n"
            f"Keywords the candidate genuinely has (emphasise these): "
            f"{', '.join(analysis.get('keywords_to_use', []))}")
    return llm.ask(system, user)


def cover_letter(llm, resume, job):
    system = ("Write a concise, specific cover letter (max 250 words) for this job using ONLY facts "
              "from the resume. Start directly with 'Dear Hiring Manager,' (no address block, no "
              "date). Mention the company and role, 2-3 concrete relevant achievements, and a short "
              "closing signed with the candidate's real name from the resume. Never use "
              "placeholders in square brackets. Output only the letter.")
    user = f"RESUME:\n{resume}\n\n---\nJOB:\n{_job_text(job)}"
    letter = llm.ask(system, user, temperature=0.5)
    # drop leftover placeholder lines such as "[Recipient's Name]"
    lines = [l for l in letter.splitlines() if not re.fullmatch(r"\s*\[[^\]]+\]\s*,?\s*", l)]
    return "\n".join(lines).strip()


def verify(llm, original, tailored):
    system = ("You are a fact checker. List every claim in the TAILORED resume (employer, title, "
              "date, degree, certification, skill, tool, metric) that is NOT supported by the "
              "ORIGINAL resume. Rephrasing is fine; new facts are not. ok=true if none. JSON only.")
    user = f"ORIGINAL:\n{original}\n\n---\nTAILORED:\n{tailored}"
    return llm.ask_json(system, user, schema=VERIFY_SCHEMA)
