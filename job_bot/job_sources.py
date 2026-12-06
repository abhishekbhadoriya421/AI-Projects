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


def remotive(keyword, limit, **_):
    r = requests.get("https://remotive.com/api/remote-jobs",
                     params={"search": keyword, "limit": limit}, headers=UA, timeout=30)
    r.raise_for_status()
    return [_job("remotive", j["title"], j["company_name"],
                 j.get("candidate_required_location") or "Remote", j["url"],
                 j.get("description"), j.get("publication_date"))
            for j in r.json().get("jobs", [])]


def remoteok(keyword, limit, **_):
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


def arbeitnow(keyword, limit, **_):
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


def jobicy(keyword, limit, **_):
    tag = next((w for w in keyword.lower().split() if w not in GENERIC), keyword)
    r = requests.get("https://jobicy.com/api/v2/remote-jobs",
                     params={"count": 50, "tag": tag}, headers=UA, timeout=30)
    r.raise_for_status()
    return [_job("jobicy", j.get("jobTitle"), j.get("companyName"),
                 f"{j.get('jobGeo') or 'Anywhere'} (Remote)", j.get("url"),
                 j.get("jobDescription"), j.get("pubDate"))
            for j in r.json().get("jobs", [])][:limit]


def himalayas(keyword, limit, **_):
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


# ---------------- LinkedIn and Naukri: public search pages only (never logs in) ----------------
# Both sites limit automated reading: a few requests per run, with pauses. If a site blocks the request,
# the search for that site just returns nothing; your LinkedIn/Naukri job-alert emails (read by inbox.py)
# still bring their jobs in.
BROWSER_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                            "Chrome/131.0 Safari/537.36", "Accept-Language": "en-IN,en;q=0.9"}


def _text(fragment):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", fragment or ""))).strip()


def linkedin_description(job_id):
    """The public (logged-out) job page's description, or ''."""
    import time
    time.sleep(1.5)
    r = requests.get(f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{job_id}", headers=BROWSER_UA,
                     timeout=30)
    if r.status_code != 200 or "show-more-less-html__markup" not in r.text:
        r = requests.get(f"https://www.linkedin.com/jobs/view/{job_id}/", headers=BROWSER_UA, timeout=30)
    if r.status_code != 200:
        return ""
    m = re.search(r'<div class="show-more-less-html__markup[^"]*"[^>]*>(.*?)</div>', r.text, re.S)
    return m.group(1) if m else ""


def linkedin(keyword, limit, location="India", hours_old=72, details=10, **_):
    """LinkedIn's public job search (the page you see logged out). Apply on LinkedIn yourself."""
    params = {"keywords": keyword, "location": location, "f_TPR": f"r{int(hours_old) * 3600}", "start": 0}
    r = requests.get("https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search", params=params,
                     headers=BROWSER_UA, timeout=30)
    if r.status_code != 200 or "base-search-card" not in r.text:   # fall back to the normal public search page
        r = requests.get("https://www.linkedin.com/jobs/search", params=params, headers=BROWSER_UA, timeout=30)
    if r.status_code == 429:
        raise RuntimeError("LinkedIn is limiting requests right now (429): try again later, or rely on your "
                           "LinkedIn job-alert emails")
    r.raise_for_status()
    out = []
    for card in re.findall(r"<li>(.*?)</li>", r.text, re.S):
        jid = re.search(r"urn:li:jobPosting:(\d+)", card) or re.search(r"/jobs/view/[^\"]*?-(\d+)\?", card)
        title = re.search(r'base-search-card__title[^>]*>(.*?)</h3>', card, re.S)
        if not jid or not title:
            continue
        company = re.search(r'base-search-card__subtitle[^>]*>(.*?)</h4>', card, re.S)
        loc = re.search(r'job-search-card__location[^>]*>(.*?)</span>', card, re.S)
        date = re.search(r'datetime="([^"]+)"', card)
        out.append(_job("linkedin", _text(title.group(1)), _text(company.group(1) if company else ""),
                        _text(loc.group(1) if loc else location),
                        f"https://www.linkedin.com/jobs/view/{jid.group(1)}/", "", date.group(1) if date else ""))
        if len(out) >= limit:
            break
    for j in out[:details]:               # descriptions: one public page per job, slowly
        try:
            j["description"] = clean_html(linkedin_description(j["url"].rstrip("/").rsplit("/", 1)[-1]))
        except requests.RequestException:
            break
    for j in out:
        if not j["description"]:
            j["description"] = f"{j['title']} at {j['company']} ({j['location']}). Open the LinkedIn posting to read it."
    return out


NAUKRI_HEADERS = BROWSER_UA | {"appid": "109", "systemid": "Naukri", "Accept": "application/json",
                               "Referer": "https://www.naukri.com/"}


def naukri(keyword, limit, location="", **_):
    """Naukri's public search. Naukri sometimes answers automated requests with a captcha: then this
    returns nothing and you get Naukri's jobs from your job-alert emails instead. Apply on Naukri yourself."""
    seo = re.sub(r"[^a-z0-9]+", "-", keyword.lower()).strip("-") + "-jobs"
    if location:
        seo += "-in-" + re.sub(r"[^a-z0-9]+", "-", location.lower()).strip("-")
    r = requests.get("https://www.naukri.com/jobapi/v3/search",
                     params={"noOfResults": min(int(limit), 40), "urlType": "search_by_keyword",
                             "searchType": "adv", "keyword": keyword, "location": location, "pageNo": 1,
                             "k": keyword, "l": location, "seoKey": seo, "src": "jobsearchDesk",
                             "jobAge": 3},
                     headers=NAUKRI_HEADERS, timeout=30)
    if r.status_code in (403, 406) or "recaptcha" in r.text[:500].lower():
        raise RuntimeError("Naukri asked for a captcha (it blocks automated searches at times). Your Naukri "
                           "job-alert emails still bring its jobs in.")
    r.raise_for_status()
    out = []
    for j in (r.json().get("jobDetails") or [])[:limit]:
        ph = {p.get("type"): p.get("label") for p in j.get("placeholders") or []}
        url = j.get("jdURL") or ""
        if url.startswith("/"):
            url = "https://www.naukri.com" + url
        desc = (f"Experience: {ph.get('experience', '')}\nSalary: {ph.get('salary', '')}\n"
                f"Skills: {j.get('tagsAndSkills', '')}\n\n{j.get('jobDescription', '')}")
        out.append(_job("naukri", j.get("title"), j.get("companyName"), ph.get("location") or location, url,
                        desc, j.get("footerPlaceholderLabel") or j.get("createdDate") or ""))
    return out


SOURCES = {"linkedin": linkedin, "naukri": naukri, "remotive": remotive, "remoteok": remoteok, "arbeitnow": arbeitnow,
           "jobicy": jobicy, "himalayas": himalayas}


def search_jobs(cfg, log=print):
    s = cfg["search"]
    jobs = []
    for kw in s["keywords"]:
        for name in s["sources"]:
            try:
                found = [j for j in SOURCES[name](kw, s.get("max_jobs_per_source", 25),
                                               location=s.get("search_location", "India"))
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
