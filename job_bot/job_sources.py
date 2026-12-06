"""Job search from free public job APIs (+ optional JobSpy scraper)."""
import html
import re

import requests

UA = {"User-Agent": "Mozilla/5.0 (personal job-search bot)"}
GENERIC = {"developer", "engineer", "senior", "junior", "remote", "jobs", "job", "and", "the"}


def relevant(keyword, title, text=""):
    """True if all the keyword's important words appear in the title/tags/description."""
    words = [w for w in keyword.lower().split() if w not in GENERIC] or keyword.lower().split()
    title, text = title.lower(), text.lower()
    return all(re.search(r"\b" + re.escape(w) + r"\b", title + " " + text) for w in words)


def clean_html(text):
    text = re.sub(r"<(br|/p|/li|/h\d)[^>]*>", "\n", text or "", flags=re.I)
    text = re.sub(r"<li[^>]*>", "- ", text, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


def _job(source, title, company, location, url, description, date=""):
    return {"source": source, "title": (title or "").strip(),
            "company": (company or "").strip(), "location": (location or "").strip(),
            "url": url, "description": clean_html(description), "date": str(date or "")}


def remotive(keyword, limit):
    r = requests.get("https://remotive.com/api/remote-jobs",
                     params={"search": keyword, "limit": limit}, headers=UA, timeout=30)
    r.raise_for_status()
    return [_job("remotive", j["title"], j["company_name"],
                 j.get("candidate_required_location") or "Remote", j["url"],
                 j.get("description"), j.get("publication_date"))
            for j in r.json().get("jobs", [])]


def remoteok(keyword, limit):
    r = requests.get("https://remoteok.com/api", headers=UA, timeout=30)
    r.raise_for_status()
    out = []
    for j in r.json()[1:]:  # first element is a legal notice
        if relevant(keyword, j.get("position", ""),
                    " ".join(j.get("tags") or []) + " " + (j.get("description") or "")[:3000]):
            out.append(_job("remoteok", j.get("position"), j.get("company"),
                            j.get("location") or "Remote", j.get("url"),
                            j.get("description"), j.get("date")))
    return out[:limit]


def arbeitnow(keyword, limit):
    r = requests.get("https://www.arbeitnow.com/api/job-board-api", headers=UA, timeout=30)
    r.raise_for_status()
    out = []
    for j in r.json().get("data", []):
        if relevant(keyword, j.get("title", ""),
                    " ".join(j.get("tags") or []) + " " + (j.get("description") or "")[:3000]):
            loc = j.get("location", "") + (" (Remote)" if j.get("remote") else "")
            out.append(_job("arbeitnow", j.get("title"), j.get("company_name"), loc,
                            j.get("url"), j.get("description"), j.get("created_at")))
    return out[:limit]


def jobicy(keyword, limit):
    tag = next((w for w in keyword.lower().split() if w not in GENERIC), keyword)
    r = requests.get("https://jobicy.com/api/v2/remote-jobs",
                     params={"count": 50, "tag": tag}, headers=UA, timeout=30)
    r.raise_for_status()
    return [_job("jobicy", j.get("jobTitle"), j.get("companyName"),
                 f"{j.get('jobGeo') or 'Anywhere'} (Remote)", j.get("url"),
                 j.get("jobDescription"), j.get("pubDate"))
            for j in r.json().get("jobs", [])][:limit]


def himalayas(keyword, limit):
    r = requests.get("https://himalayas.app/jobs/api/search",
                     params={"q": keyword}, headers=UA, timeout=30)
    r.raise_for_status()
    out = []
    for j in r.json().get("jobs", []):
        locs = ", ".join(j.get("locationRestrictions") or []) or "Worldwide"
        out.append(_job("himalayas", j.get("title"), j.get("companyName"), f"{locs} (Remote)",
                        j.get("applicationLink") or j.get("guid"), j.get("description"),
                        j.get("pubDate")))
    return out[:limit]


def jobspy_search(keyword, cfg):
    try:
        from jobspy import scrape_jobs
    except ImportError:
        print("  [jobspy] not installed: pip install python-jobspy")
        return []
    df = scrape_jobs(site_name=cfg.get("sites", ["indeed"]), search_term=keyword,
                     location=cfg.get("location", ""), results_wanted=cfg.get("results_wanted", 20),
                     hours_old=cfg.get("hours_old", 72),
                     country_indeed=cfg.get("country_indeed", "India"))
    out = []
    for _, row in df.iterrows():
        def val(k):
            v = row.get(k)
            return "" if v is None or (isinstance(v, float) and v != v) else str(v)
        out.append(_job(f"jobspy:{val('site')}", val("title"), val("company"), val("location"),
                        val("job_url"), val("description"), val("date_posted")))
    return out


SOURCES = {"remotive": remotive, "remoteok": remoteok, "arbeitnow": arbeitnow,
           "jobicy": jobicy, "himalayas": himalayas}


def search_jobs(cfg, log=print):
    s = cfg["search"]
    jobs = []
    for kw in s["keywords"]:
        for name in s["sources"]:
            try:
                found = [j for j in SOURCES[name](kw, s.get("max_jobs_per_source", 25))
                         if relevant(kw, j["title"], j["description"][:3000])]
                log(f"  {name:10s} '{kw}': {len(found)} jobs")
                jobs += found
            except Exception as e:
                log(f"  {name:10s} '{kw}': failed ({e})")
        if cfg.get("jobspy", {}).get("enabled"):
            try:
                found = jobspy_search(kw, cfg["jobspy"])
                log(f"  jobspy     '{kw}': {len(found)} jobs")
                jobs += found
            except Exception as e:
                log(f"  jobspy     '{kw}': failed ({e})")

    locs = [l.lower() for l in s.get("locations") or []]
    bad = [w.lower() for w in s.get("exclude_title_words") or []]
    seen, result = set(), []
    for j in jobs:
        if not j["url"] or j["url"] in seen or not j["description"]:
            continue
        if locs and not any(l in j["location"].lower() for l in locs):
            continue
        if any(b in j["title"].lower() for b in bad):
            continue
        seen.add(j["url"])
        result.append(j)
    return result
