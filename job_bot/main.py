"""Job Bot: search jobs -> score fit with a local Ollama model -> tailor resume +
cover letter -> help you apply and track applications.

Usage:
  python main.py test                      # check the Ollama connection
  python main.py run                       # search, score, tailor
  python main.py tailor --jd job.txt       # tailor for a job you found yourself (paste JD in a file)
  python main.py apply                     # review tailored jobs, open them, mark as applied
  python main.py status                    # show the application tracker
"""
import argparse
import json
import os
import sys
import time
import webbrowser
from datetime import datetime
from pathlib import Path

import yaml

import agent
import utils
from job_sources import search_jobs
from ollama_client import OllamaClient, OllamaError

ROOT = Path(__file__).parent
os.chdir(ROOT)
OUT = ROOT / "output"


SETTINGS = ROOT / "data" / "settings.json"   # changes made from the phone / web app


class Stopped(Exception):
    pass


def load_cfg():
    """config.yaml = defaults; data/settings.json (written by the app) overrides them."""
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    if SETTINGS.exists():
        for section, values in json.loads(SETTINGS.read_text(encoding="utf-8")).items():
            if isinstance(values, dict):
                cfg.setdefault(section, {}).update(values)
            else:
                cfg[section] = values
    return cfg


def make_llm(cfg):
    o = cfg["ollama"]
    llm = OllamaClient(o["host"], o["model"], o.get("num_ctx", 8192),
                       o.get("temperature", 0.3), o.get("timeout", 900), o.get("think"))
    llm.check()
    return llm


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
            log(f"    ! REVIEW fact_check.json before using this resume")

    log("    writing cover letter...")
    letter, removed_l = agent.sanitize(agent.cover_letter(llm, resume, job, forbidden),
                                       resume, forbidden)
    removed += removed_l
    if removed:
        log(f"    removed {len(removed)} unsupported item(s) (see fact_check.json)")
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
    data = llm.ask_json("Reply in JSON.", "Give {\"skills\": [3 skills of a python developer]}")
    print("JSON mode:", data)
    print(f"OK ({time.time() - t:.1f}s)")


SKIPPED = ROOT / "data" / "skipped"


def save_skipped(job, analysis):
    SKIPPED.mkdir(parents=True, exist_ok=True)
    utils.save_json(job | {"analysis": analysis}, SKIPPED / f"{utils.job_id(job['url'])}.json")


def load_skipped(jid):
    p = SKIPPED / f"{jid}.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def tailor_skipped(cfg, jid, log=print):
    """Tailor a job the scorer skipped (you decided to apply anyway)."""
    data = load_skipped(jid)
    if not data:
        raise FileNotFoundError("No saved description for this job.")
    analysis = data.pop("analysis")
    llm = make_llm(cfg)
    resume = utils.load_resume(cfg["profile"]["resume_file"])
    folder = process_job(llm, cfg, resume, data, analysis, log=log)
    utils.add_to_tracker(data, "ready", analysis.get("score", ""), folder)
    log(f"Saved: {folder.name}")
    return jid


def cmd_run(cfg, log=print, stop=None):
    """Search -> score -> tailor. `log` receives progress lines; `stop` is a threading.Event."""
    def check_stop():
        if stop is not None and stop.is_set():
            raise Stopped()

    llm = make_llm(cfg)
    resume = utils.load_resume(cfg["profile"]["resume_file"])
    m = cfg["matching"]

    log("Searching jobs...")
    jobs = search_jobs(cfg, log=log)
    known = utils.known_urls()
    jobs = [j for j in jobs if j["url"] not in known]
    log(f"{len(jobs)} new jobs after filters.")

    tailored = 0
    for i, job in enumerate(jobs, 1):
        check_stop()
        if tailored >= m["max_jobs_to_tailor"]:
            log(f"Reached max_jobs_to_tailor={m['max_jobs_to_tailor']}. Run again for more.")
            break
        log(f"[{i}/{len(jobs)}] {job['title']} @ {job['company']} ({job['location']})")
        try:
            a = agent.score_job(llm, resume, job)
        except OllamaError as e:
            log(f"    scoring failed: {e}")
            continue
        log(f"    score {a['score']} ({a['verdict']}): {a['reason'][:150]}")
        if a["score"] < m["min_score"]:
            utils.add_to_tracker(job, "skipped", a["score"])
            save_skipped(job, a)   # so you can still "tailor anyway" from the app
            continue
        check_stop()
        try:
            folder = process_job(llm, cfg, resume, job, a, log=log)
        except OllamaError as e:
            log(f"    tailoring failed: {e}")
            continue
        utils.add_to_tracker(job, "ready", a["score"], folder)
        tailored += 1
        log(f"    saved: {folder.name}")
    log(f"Done. {tailored} job(s) ready to review.")
    return tailored


def tailor_text(cfg, description, url="", title="Target role", company="Company", log=print):
    """Score + tailor for a job description the user pasted."""
    llm = make_llm(cfg)
    resume = utils.load_resume(cfg["profile"]["resume_file"])
    job = {"source": "manual", "title": title, "company": company, "location": "",
           "url": url or f"manual:{utils.slug(company)}_{utils.slug(title)}_{datetime.now():%H%M%S}",
           "description": description, "date": ""}
    a = agent.score_job(llm, resume, job)
    log(f"Fit score {a['score']} ({a['verdict']}): {a['reason']}")
    log(f"Missing: {', '.join(a['missing_skills']) or '-'}")
    folder = process_job(llm, cfg, resume, job, a, log=log)
    utils.add_to_tracker(job, "ready", a["score"], folder)
    log(f"Saved: {folder.name}")
    return utils.job_id(job["url"])


def cmd_tailor(cfg, jd_file, url, title, company):
    tailor_text(cfg, Path(jd_file).read_text(encoding="utf-8"), url, title, company)


def cmd_apply(_cfg):
    rows = utils.read_tracker()
    ready = [r for r in rows if r["status"] == "ready"]
    if not ready:
        print("Nothing ready. Run: python main.py run")
        return
    for r in ready:
        print(f"\n{r['title']} @ {r['company']}  (score {r['score']}, {r['location']})\n  {r['url']}")
        while True:
            c = input("  [o]pen job + files  [a]pplied  [s]kip  [r]eject  [q]uit > ").strip().lower()
            if c == "o":
                if r["url"].startswith("http"):
                    webbrowser.open(r["url"])
                if r["folder"] and Path(r["folder"]).exists():
                    os.startfile(r["folder"])  # resume.docx + cover_letter.txt
                continue
            if c in ("a", "r"):
                r["status"] = "applied" if c == "a" else "rejected"
                r["date"] = datetime.now().strftime("%Y-%m-%d")
                utils.write_tracker(rows)
            if c == "q":
                return
            break


def cmd_status(_cfg):
    rows = utils.read_tracker()
    counts = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    print(counts or "Tracker is empty.")
    for r in rows:
        if r["status"] in ("ready", "applied"):
            print(f"  {r['status']:8s} {r['score']:>3s}  {r['title'][:40]:40s} {r['company'][:25]}")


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
    sub.add_parser("apply")
    sub.add_parser("status")
    args = p.parse_args()

    cfg = load_cfg()
    try:
        if args.cmd == "tailor":
            cmd_tailor(cfg, args.jd, args.url, args.title, args.company)
        else:
            {"test": cmd_test, "run": cmd_run, "apply": cmd_apply, "status": cmd_status}[args.cmd](cfg)
    except (OllamaError, FileNotFoundError) as e:
        sys.exit(f"Error: {e}")


if __name__ == "__main__":
    main()
