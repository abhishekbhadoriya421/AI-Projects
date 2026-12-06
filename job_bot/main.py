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


def load_cfg():
    return yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))


def make_llm(cfg):
    o = cfg["ollama"]
    llm = OllamaClient(o["host"], o["model"], o.get("num_ctx", 8192),
                       o.get("temperature", 0.3), o.get("timeout", 900), o.get("think"))
    llm.check()
    return llm


def process_job(llm, cfg, resume, job, analysis):
    """Tailor resume + cover letter for one job and save everything to a folder."""
    folder = OUT / f"{datetime.now():%Y%m%d}_{utils.slug(job['company'], 25)}_{utils.slug(job['title'], 35)}"
    folder.mkdir(parents=True, exist_ok=True)

    print("    tailoring resume...")
    tailored = agent.tailor_resume(llm, resume, job, analysis)
    if cfg["matching"].get("verify_no_fabrication", True):
        print("    checking for invented facts...")
        check = agent.verify(llm, resume, tailored)
        if not check.get("ok") and check.get("fabricated_claims"):
            print(f"    ! possible invented claims, regenerating: {check['fabricated_claims'][:3]}")
            tailored = agent.tailor_resume(
                llm, resume, job, analysis | {"keywords_to_use": analysis["matching_skills"]})
            check = agent.verify(llm, resume, tailored)
        utils.save_json(check, folder / "fact_check.json")
        if check.get("fabricated_claims"):
            print(f"    ! REVIEW fact_check.json before using this resume")

    print("    writing cover letter...")
    letter = agent.cover_letter(llm, resume, job)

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


def cmd_run(cfg):
    llm = make_llm(cfg)
    resume = utils.load_resume(cfg["profile"]["resume_file"])
    m = cfg["matching"]

    print("Searching jobs...")
    jobs = search_jobs(cfg)
    known = utils.known_urls()
    jobs = [j for j in jobs if j["url"] not in known]
    print(f"{len(jobs)} new jobs after filters.\n")

    tailored = 0
    for i, job in enumerate(jobs, 1):
        if tailored >= m["max_jobs_to_tailor"]:
            print(f"Reached max_jobs_to_tailor={m['max_jobs_to_tailor']}. Run again for more.")
            break
        print(f"[{i}/{len(jobs)}] {job['title']} @ {job['company']} ({job['location']})")
        try:
            a = agent.score_job(llm, resume, job)
        except OllamaError as e:
            print(f"    scoring failed: {e}")
            continue
        print(f"    score {a['score']} ({a['verdict']}): {a['reason'][:150]}")
        if a["score"] < m["min_score"]:
            utils.add_to_tracker(job, "skipped", a["score"])
            continue
        try:
            folder = process_job(llm, cfg, resume, job, a)
        except OllamaError as e:
            print(f"    tailoring failed: {e}")
            continue
        utils.add_to_tracker(job, "ready", a["score"], folder)
        tailored += 1
        print(f"    saved -> {folder}")
    print("\nDone. Next: python main.py apply")


def cmd_tailor(cfg, jd_file, url, title, company):
    llm = make_llm(cfg)
    resume = utils.load_resume(cfg["profile"]["resume_file"])
    job = {"source": "manual", "title": title, "company": company, "location": "",
           "url": url or f"manual:{jd_file}", "description": Path(jd_file).read_text(encoding="utf-8"),
           "date": ""}
    a = agent.score_job(llm, resume, job)
    print(f"Fit score {a['score']} ({a['verdict']}): {a['reason']}")
    print(f"Missing: {', '.join(a['missing_skills']) or '-'}")
    folder = process_job(llm, cfg, resume, job, a)
    utils.add_to_tracker(job, "ready", a["score"], folder)
    print(f"Saved -> {folder}")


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
