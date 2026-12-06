"""Which skills to study next, based on the jobs the bot found.

Counts the skills that recent jobs ask for and your resume lacks, weighted toward jobs you
almost match (learning a skill matters most where it would tip a near-match), then asks the
model for a short study plan. One report per day is made automatically after a search.
"""
import re
from collections import defaultdict
from datetime import datetime

import agent
import db
import utils

ALIASES = {
    "nodejs": "node.js", "node": "node.js", "node js": "node.js", "reactjs": "react",
    "react.js": "react", "nextjs": "next.js", "next": "next.js", "postgres": "postgresql",
    "k8s": "kubernetes", "aws cloud": "aws", "amazon web services": "aws", "gcp": "google cloud",
    "google cloud platform": "google cloud", "ci/cd pipelines": "ci/cd", "cicd": "ci/cd",
    "golang": "go", "ts": "typescript", "js": "javascript", "mongo": "mongodb",
    "rest apis": "rest api", "restful apis": "rest api", "restful api": "rest api",
    "graphql apis": "graphql", "micro-services": "microservices", "docker containers": "docker",
    "unit testing": "testing", "automated testing": "testing", "terraform iac": "terraform",
}
NOISE = re.compile(r"\b(experience|knowledge|skills?|proficiency|familiarity|understanding|"
                   r"with|in|of|hands-on|strong|expertise|working|good|basic|advanced|solid)\b", re.I)

PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "headline": {"type": "string"},
        "plan": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "skill": {"type": "string"},
                "why": {"type": "string"},
                "start_with": {"type": "string"},
                "project_idea": {"type": "string"},
                "hours": {"type": "integer"},
            },
            "required": ["skill", "why", "start_with", "project_idea", "hours"],
        }},
    },
    "required": ["headline", "plan"],
}


def norm(skill):
    s = " ".join(NOISE.sub(" ", skill.lower()).replace("(", " ").replace(")", " ").split())
    s = s.strip(" .,-")
    return ALIASES.get(s, s)


def gap_stats(resume, days=7):
    """[{skill, jobs, weight, examples}] for skills recent jobs want and the resume lacks."""
    rows = db.jobs_since(days)
    agg = defaultdict(lambda: {"jobs": 0, "weight": 0.0, "examples": []})
    names = {}
    for r in rows:
        a = r.get("analysis") or {}
        wanted = {norm(s) for s in (a.get("skills_to_learn") or []) + (a.get("missing_skills") or [])}
        weight = 0.4 + (r.get("score") or 0) / 100        # near-matches count more
        keys = set()
        for s in wanted:
            if not s or len(s) > 40 or agent._has(s, resume):
                continue
            words = [w for w in s.split() if w not in ("and", "&", "or")]
            key = " ".join(sorted(words)) if len(words) > 1 else s   # "a and b" == "b and a"
            if key in keys:
                continue
            keys.add(key)
            names.setdefault(key, s)
            g = agg[key]
            g["jobs"] += 1
            g["weight"] += weight
            if len(g["examples"]) < 3:
                g["examples"].append(f"{r['title']} @ {r['company']}")
    out = [{"skill": names[k], **v, "weight": round(v["weight"], 2)} for k, v in agg.items()]
    out.sort(key=lambda d: (d["weight"], d["jobs"]), reverse=True)
    return out, len(rows)


def make_report(cfg, llm, days=7, log=print):
    resume = utils.load_resume(cfg["profile"]["resume_file"])
    stats, n = gap_stats(resume, days)
    if not stats:
        log("No skill gaps yet: run a job search first.")
        return None
    top = stats[:10]
    log(f"Top skill gaps from {n} job(s): {', '.join(s['skill'] for s in top[:6])}")
    system = ("You are a career coach for a software developer. Given the skills that recent job "
              "postings ask for (with how many jobs ask) and the candidate's resume, write a "
              "short, practical study plan for the 4 most valuable skills. start_with: the first "
              "concrete thing to learn. project_idea: a small project that builds on the "
              "candidate's EXISTING projects or stack. hours: realistic hours to become "
              "interview-ready at a basic level. headline: one encouraging sentence. JSON.")
    user = ("SKILLS ASKED FOR (skill: jobs asking):\n" +
            "\n".join(f"- {s['skill']}: {s['jobs']}" for s in top) +
            f"\n\nRESUME:\n{resume[:3500]}")
    plan = llm.ask_json(system, user, schema=PLAN_SCHEMA, purpose="skills study plan")
    rid = db.skill_report_save(days, n, top, plan)
    log("Skills report saved: see the Skills tab.")
    return {"id": rid, "jobs": n, "skills": top, "plan": plan}


def daily_report(cfg, llm, log=print):
    """Make at most one report per day, and only when there is enough new data."""
    last = db.skill_report_latest()
    if last and last["created"][:10] == datetime.now().strftime("%Y-%m-%d"):
        return None
    if len(db.jobs_since(7)) < 5:
        return None
    return make_report(cfg, llm, 7, log)
