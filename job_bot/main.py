"""Job Bot: search jobs -> analyse each one with a local Ollama model (summary, fit score,
shortlist chance, resume changes, skills to learn) -> tailor resume + cover letter for the
best matches -> apply with your permission. Everything is stored in MySQL (db.py).

Usage:
  python main.py test                      # check the Ollama connection
  python main.py run                       # search, analyse, tailor the best matches
  python main.py tailor --jd job.txt       # tailor for a job you found yourself
  python main.py status                    # show your jobs
  python main.py skills                    # skills to study, from recent job searches
"""
import argparse
import copy
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

import yaml

import agent
import db
import utils
from job_sources import search_jobs
from ollama_client import OllamaClient, OllamaError

ROOT = Path(__file__).parent
os.chdir(ROOT)
OUT = ROOT / "output"
SETTINGS = ROOT / "data" / "settings.json"   # changes made from the phone / web app


class Stopped(Exception):
    pass


_cfg_cache = {"key": None, "cfg": None}


def load_cfg():
    """config.yaml = defaults; data/settings.json (written by the app) overrides them.
    Parsed again only when one of the two files changes (it is read on every request)."""
    files = (ROOT / "config.yaml", SETTINGS)
    key = tuple((f.stat().st_mtime_ns, f.stat().st_size) if f.exists() else None for f in files)
    if key != _cfg_cache["key"]:
        cfg = yaml.safe_load(files[0].read_text(encoding="utf-8"))
        if SETTINGS.exists():
            for section, values in json.loads(SETTINGS.read_text(encoding="utf-8")).items():
                if isinstance(values, dict):
                    cfg.setdefault(section, {}).update(values)
                else:
                    cfg[section] = values
        _cfg_cache.update(key=key, cfg=cfg)
    return copy.deepcopy(_cfg_cache["cfg"])          # callers may change their copy


def llm_options(cfg):
    """Extra Ollama options. num_gpu: how many layers go on the GPU (99 = all of them)."""
    o = cfg["ollama"]
    return {"num_gpu": int(o["num_gpu"])} if o.get("num_gpu") not in (None, "", "auto") else {}


def make_llm(cfg, model=None):
    o = cfg["ollama"]
    llm = OllamaClient(o["host"], model or o["model"], o.get("num_ctx", 8192),
                       o.get("temperature", 0.3), o.get("timeout", 900), o.get("think"),
                       options=llm_options(cfg))
    llm.check()
    return llm


def years_exp(cfg):
    return cfg.get("profile", {}).get("years_experience")


def process_job(llm, cfg, resume, job, analysis, log=print):
    """Tailor resume + cover letter for one job and save everything to a folder."""
    folder = OUT / f"{datetime.now():%Y%m%d}_{utils.slug(job['company'], 25)}_{utils.slug(job['title'], 35)}"
    folder.mkdir(parents=True, exist_ok=True)

    forbidden = agent.forbidden_terms(resume, analysis)
    if forbidden:
        log(f"    skills you don't list (will be kept out): {', '.join(forbidden)}")

    log("    tailoring resume...")
    tailored, removed = agent.sanitize(
        agent.tailor_resume(llm, resume, job, analysis, forbidden), resume, forbidden)
    check = {}
    if cfg["matching"].get("verify_no_fabrication", True):
        log("    checking for invented facts...")
        check = agent.verify(llm, resume, tailored)
        if not check.get("ok") and check.get("fabricated_claims"):
            log(f"    ! possible invented claims, regenerating: {check['fabricated_claims'][:3]}")
            tailored, removed2 = agent.sanitize(agent.tailor_resume(
                llm, resume, job, analysis | {"keywords_to_use": analysis["matching_skills"]},
                list(forbidden) + check["fabricated_claims"]), resume, forbidden)
            removed += removed2
            check = agent.verify(llm, resume, tailored)
        if check.get("fabricated_claims"):
            log("    ! REVIEW the fact-check note before using this resume")

    log("    writing cover letter...")
    letter, removed_l = agent.sanitize(agent.cover_letter(llm, resume, job, forbidden),
                                       resume, forbidden)
    letter, made_up = agent.drop_unsupported_numbers(letter, resume, agent._job_text(job))
    removed += removed_l + made_up
    if removed:
        log(f"    removed {len(removed)} unsupported item(s)")
    utils.save_json(check | {"kept_out_skills": forbidden, "auto_removed": removed},
                    folder / "fact_check.json")

    (folder / "resume.md").write_text(tailored, encoding="utf-8")
    (folder / "cover_letter.txt").write_text(letter, encoding="utf-8")
    utils.markdown_to_docx(tailored, folder / "resume.docx")
    utils.save_json(job | {"analysis": analysis}, folder / "job.json")
    return folder


def cmd_test(cfg):
    llm = make_llm(cfg)
    print(f"Connected to {llm.host}. Installed models: {llm.list_models()}")
    print(f"Using: {llm.model}. Sending a test prompt...")
    t = time.time()
    print("Reply:", llm.ask("You are concise.", "In one sentence, what can you help a job seeker with?"))
    print("JSON mode:", llm.ask_json("Reply in JSON.", "Give {\"skills\": [3 skills of a python developer]}"))
    print(f"OK ({time.time() - t:.1f}s)")
    print("Database:", db.status())


def job_from_row(row):
    return {k: row.get(k) or "" for k in ("source", "title", "company", "location", "url",
                                          "description")} | {"date": row.get("posted") or ""}


def save_analysis(jid, job, a, status, run_id=None):
    db.save_job(jid, job, status=status, score=a.get("score"), verdict=a.get("verdict"),
                shortlist_chance=a.get("shortlist_chance"), years_required=a.get("years_required"),
                summary=a.get("summary") or a.get("reason"), analysis=a, run_id=run_id)


def tailor_job(cfg, jid, log=print, llm=None, resume=None):
    """Tailor resume + cover letter for a job already in the database."""
    row = db.get_job(jid)
    if not row:
        raise FileNotFoundError("Job not found")
    llm = llm or make_llm(cfg)
    resume = resume or utils.load_resume(cfg["profile"]["resume_file"])
    job = job_from_row(row)
    a = row.get("analysis")
    if not a:
        log("    analysing first...")
        a = agent.score_job(llm, resume, job, years_exp(cfg))
        save_analysis(jid, job, a, row["status"])
    folder = process_job(llm, cfg, resume, job, a, log=log)
    keep = row["status"] if row["status"] in ("applied", "interview", "offer") else "ready"
    db.update_job(jid, status=keep, folder=str(folder))
    db.add_event(jid, "tailored", folder.name)
    log(f"    saved: {folder.name}")
    return folder


def prescreen(cfg, job):
    """Optional fast check with your trained jobbot-mini model. Returns a score or None."""
    name = cfg["matching"].get("prescreen_model")
    if not name:
        return None
    import trainer
    try:
        return trainer.prescreen(cfg["ollama"]["host"], name, job)
    except Exception:  # noqa: BLE001 - pre-screen is only an optimisation
        return None


def cmd_run(cfg, log=print, stop=None, run_id=None):
    """Search -> analyse every new job -> tailor the best ones. Returns a digest of the run."""
    def check_stop():
        if stop is not None and stop.is_set():
            raise Stopped()

    llm = make_llm(cfg)
    resume = utils.load_resume(cfg["profile"]["resume_file"])
    m = cfg["matching"]
    have = years_exp(cfg)
    max_gap = float(m.get("max_years_gap", 3))
    stats = {"found": 0, "new": 0, "analysed": 0, "matched": 0, "tailored": 0,
             "skipped_experience": 0, "skipped_prescreen": 0}

    log("Searching jobs...")
    jobs = search_jobs(cfg, log=log)
    stats["found"] = len(jobs)
    by_id = {utils.job_id(j["url"]): j for j in jobs}
    known = db.known_ids(by_id)
    db.touch_jobs(known)
    new = [(jid, j) for jid, j in by_id.items() if jid not in known]
    stats["new"] = len(new)
    limit = int(m.get("max_jobs_to_score", 30))
    log(f"{len(new)} new jobs ({len(known)} already seen). Analysing up to {limit}.")

    matched = []
    for i, (jid, job) in enumerate(new[:limit], 1):
        check_stop()
        log(f"[{i}/{min(len(new), limit)}] {job['title']} @ {job['company']} ({job['location']})")
        need = agent.years_required(job["description"])
        if need and have and need - float(have) >= max_gap:
            log(f"    skipped: asks for {need:g}+ years (you have {have})")
            db.save_job(jid, job, status="skipped", years_required=need, run_id=run_id,
                        summary=f"Asks for {need:g}+ years of experience.", shortlist_chance=5)
            stats["skipped_experience"] += 1
            continue
        pre = prescreen(cfg, job)
        if pre is not None and pre < m["min_score"] - 15:
            log(f"    skipped by jobbot-mini pre-screen (score {pre})")
            db.save_job(jid, job, status="skipped", prescreen_score=pre, run_id=run_id,
                        summary=f"Pre-screened out by jobbot-mini (score {pre}).")
            stats["skipped_prescreen"] += 1
            continue
        try:
            a = agent.score_job(llm, resume, job, have)
        except OllamaError as e:
            log(f"    analysis failed: {e}")
            continue
        stats["analysed"] += 1
        ok = a["score"] >= m["min_score"]
        save_analysis(jid, job, a, "scored" if ok else "skipped", run_id)
        if pre is not None:
            db.update_job(jid, prescreen_score=pre)
        log(f"    score {a['score']} · shortlist chance {a['shortlist_chance']}% · {a['summary'][:120]}")
        if ok:
            matched.append((a["score"] + a["shortlist_chance"] / 2, jid, job, a))
    stats["matched"] = len(matched)

    matched.sort(key=lambda t: t[0], reverse=True)
    for _, jid, job, a in matched[:m["max_jobs_to_tailor"]]:
        check_stop()
        log(f"Tailoring: {job['title']} @ {job['company']}")
        try:
            tailor_job(cfg, jid, log, llm, resume)
            stats["tailored"] += 1
        except OllamaError as e:
            log(f"    tailoring failed: {e}")
    if len(matched) > m["max_jobs_to_tailor"]:
        log(f"{len(matched) - m['max_jobs_to_tailor']} more match(es) saved as 'Matched': "
            "tailor them from the app.")

    top = [{"id": jid, "title": job["title"], "company": job["company"], "score": a["score"],
            "chance": a["shortlist_chance"], "summary": a["summary"][:200]}
           for _, jid, job, a in matched[:5]]
    from collections import Counter
    gaps = Counter(s.strip().lower() for _, _, _, a in matched for s in a.get("skills_to_learn", []))
    digest = stats | {"top": top, "skills": [s for s, _ in gaps.most_common(6)],
                      "finished": db.now().strftime("%Y-%m-%d %H:%M")}
    log(f"Done. {stats['analysed']} analysed, {stats['matched']} matched, "
        f"{stats['tailored']} tailored.")
    if run_id:
        db.run_digest(run_id, digest)

    try:
        import skills
        skills.daily_report(cfg, llm, log)
    except Exception as e:  # noqa: BLE001 - the report is a bonus; never fail the run for it
        log(f"(skills report skipped: {e})")
    return digest


def tailor_text(cfg, description, url="", title="Target role", company="Company", log=print):
    """Analyse + tailor for a job description the user pasted."""
    llm = make_llm(cfg)
    resume = utils.load_resume(cfg["profile"]["resume_file"])
    job = {"source": "manual", "title": title, "company": company, "location": "",
           "url": url or f"manual:{utils.slug(company)}_{utils.slug(title)}_{datetime.now():%H%M%S}",
           "description": description, "date": ""}
    jid = utils.job_id(job["url"])
    a = agent.score_job(llm, resume, job, years_exp(cfg))
    log(f"Fit score {a['score']} · shortlist chance {a['shortlist_chance']}%: {a['summary']}")
    log(f"Missing: {', '.join(a['missing_skills']) or '-'}")
    save_analysis(jid, job, a, "scored")
    tailor_job(cfg, jid, log, llm, resume)
    return jid


def cmd_status(_cfg):
    print(db.counts())
    for r in db.list_jobs("all", 50):
        print(f"  {r['status']:9s} {str(r['score'] or ''):>3s} {str(r['shortlist_chance'] or ''):>3s}%"
              f"  {r['title'][:40]:40s} {r['company'][:25]}")


def cmd_skills(cfg):
    import skills
    rep = skills.make_report(cfg, make_llm(cfg), 7, print)
    print(json.dumps(rep, indent=2, ensure_ascii=False))


def main():
    p = argparse.ArgumentParser(description="Local-LLM job bot")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("test")
    sub.add_parser("run")
    t = sub.add_parser("tailor")
    t.add_argument("--jd", required=True, help="text file with the job description")
    t.add_argument("--url", default="")
    t.add_argument("--title", default="Target role")
    t.add_argument("--company", default="Company")
    sub.add_parser("status")
    sub.add_parser("skills")
    args = p.parse_args()

    cfg = load_cfg()
    try:
        if args.cmd == "tailor":
            tailor_text(cfg, Path(args.jd).read_text(encoding="utf-8"), args.url, args.title,
                        args.company)
        elif args.cmd == "run":
            rid = db.run_start("run", "Find & analyse jobs (command line)")
            state = "error"
            try:
                cmd_run(cfg, log=lambda m: (print(m), db.log(rid, m)), run_id=rid)
                state = "done"
            finally:
                db.run_finish(rid, state)
        else:
            {"test": cmd_test, "status": cmd_status, "skills": cmd_skills}[args.cmd](cfg)
    except (OllamaError, FileNotFoundError, db.NotConfigured) as e:
        sys.exit(f"Error: {e}")


if __name__ == "__main__":
    main()
