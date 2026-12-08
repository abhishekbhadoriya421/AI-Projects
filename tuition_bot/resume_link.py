"""Your resume, shared with JobBot.

JobBot owns the resume (job_bot/my_resume.md) and reads it fresh every time it scores, tailors or applies
to a job. When you PASS a topic's quiz, the tutor adds that topic's skill to the resume's "Technical Skills"
section through JobBot's own API (PUT /api/resume keeps a backup of every version). If JobBot is not
running, the file is updated directly, with a backup in job_bot/data/resume_backups.

JobBot's AI may only claim skills that are written in the resume. So a skill is added only after a passed
quiz: never for topics you merely marked done, never for topics you have not reached.

The other direction: JobBot's "skills gap" (skills the jobs it found keep asking for) is shown in the app and
given to the tutor, so lessons can point at what employers want.
"""
import json
import re
import shutil
import time
import urllib.error
import urllib.request
from datetime import datetime

import config
import security


class JobBotError(RuntimeError):
    """JobBot answered with an error (or refused our key)."""


class JobBotOffline(RuntimeError):
    """JobBot is not running."""


_state = {"auth_failed_until": 0.0, "last_error": "", "gap": None, "gap_at": 0.0, "gap_jobs": 0}
SKILLS_HEADING = re.compile(r"^##\s+(technical\s+)?skills\b.*$", re.I | re.M)
NEXT_HEADING = re.compile(r"^##\s", re.M)
SKILL_LINE = re.compile(r"^(?P<prefix>\s*[-*]\s+\*\*(?P<label>[^*]+?):?\*\*:?\s*)(?P<items>.*)$")


# ---------------- talking to JobBot ----------------
def jobbot_dir():
    return (config.ROOT / config.settings()["jobbot_dir"]).resolve()


def _token():
    raw = (jobbot_dir() / "data" / "token.txt").read_text(encoding="utf-8").strip()
    return security.unprotect(raw, entropy=security.JOBBOT_ENTROPY)


def _call(method, path, body=None, timeout=15):
    # JobBot locks a device out after 20 wrong keys: after one refusal, wait an hour before trying again
    if time.time() < _state["auth_failed_until"]:
        raise JobBotError("JobBot refused our access key earlier; will try again later")
    try:
        tok = _token()
    except (OSError, security.SecretError) as e:
        raise JobBotError(f"JobBot's access key can't be read: {e}") from e
    if len(tok) < 16:
        raise JobBotError("JobBot's access key looks wrong")
    url = config.settings()["jobbot_url"].rstrip("/") + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": f"Bearer {tok}", "Content-Type": "application/json", "User-Agent": "AI-Tuition/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            _state["last_error"] = ""
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        if e.code in (401, 403, 429):
            _state["auth_failed_until"] = time.time() + 3600
        _state["last_error"] = f"JobBot answered HTTP {e.code}"
        raise JobBotError(_state["last_error"]) from e
    except (urllib.error.URLError, OSError) as e:
        _state["last_error"] = "JobBot is not running"
        raise JobBotOffline(str(e)) from e


def resume_file():
    """The resume path from JobBot's settings (data/settings.json overrides config.yaml)."""
    jd = jobbot_dir()
    name = None
    try:
        s = json.loads((jd / "data" / "settings.json").read_text(encoding="utf-8"))
        name = (s.get("profile") or {}).get("resume_file")
    except (OSError, ValueError):
        pass
    if not name:
        try:
            m = re.search(r"^\s*resume_file:\s*([^#\n]+)", (jd / "config.yaml").read_text(encoding="utf-8"), re.M)
            name = m.group(1).strip().strip("'\"") if m else None
        except OSError:
            pass
    from pathlib import Path
    p = Path(name or "my_resume.md")
    return p if p.is_absolute() else jd / p


def read_resume():
    """(text, source) - from JobBot's API, or the file when JobBot is offline."""
    try:
        d = _call("GET", "/api/resume")
        if d.get("editable") is False:
            raise JobBotError("Your resume is a PDF/DOCX; switch JobBot to my_resume.md to let the tutor update it")
        return d.get("text", ""), "jobbot"
    except JobBotOffline:
        return resume_file().read_text(encoding="utf-8"), "file"


def write_resume(text):
    """Save the resume (JobBot keeps a backup of the old version). Returns 'jobbot' or 'file'."""
    if len(text.strip()) < 200 or not text.lstrip().startswith("#"):
        raise ValueError("Refusing to save: the new resume text looks broken")
    try:
        _call("PUT", "/api/resume", {"text": text})
        return "jobbot"
    except JobBotOffline:
        p = resume_file()
        if p.suffix.lower() not in (".md", ".txt"):
            raise JobBotError("Your resume is a PDF/DOCX; the tutor can only update my_resume.md")
        backups = jobbot_dir() / "data" / "resume_backups"
        backups.mkdir(parents=True, exist_ok=True)
        if p.exists():
            shutil.copy2(p, backups / f"{p.stem}_{datetime.now():%Y%m%d_%H%M%S}{p.suffix}")
        security.write_atomic(p, text)
        return "file"


def status():
    try:
        _call("GET", "/api/resume", timeout=5)
        state = "online"
    except JobBotOffline:
        state = "offline"
    except JobBotError:
        state = "error"
    p = resume_file()
    return {"jobbot": state, "error": _state["last_error"], "resume_file": str(p), "exists": p.exists()}


def skills_gap(max_age=6 * 3600):
    """Skills the jobs JobBot found want and your resume lacks: [{skill, jobs, weight, examples}]."""
    if _state["gap"] is not None and time.time() - _state["gap_at"] < max_age:
        return _state["gap"], _state["gap_jobs"]
    try:
        d = _call("GET", "/api/skills?days=14")
        _state["gap"] = (d.get("live") or [])[:12]
        _state["gap_jobs"] = d.get("jobs", 0)
    except (JobBotError, JobBotOffline):
        if _state["gap"] is None:
            _state["gap"] = []
    _state["gap_at"] = time.time()
    return _state["gap"], _state["gap_jobs"]


# ---------------- editing the skills section ----------------
def _section(text):
    m = SKILLS_HEADING.search(text)
    if not m:
        return None
    nxt = NEXT_HEADING.search(text, m.end())
    return m.end(), (nxt.start() if nxt else len(text))


def _items(s):
    """Split 'a, b (c, d), e' on top-level commas."""
    out, buf, depth = [], [], 0
    for ch in s:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        if ch == "," and depth == 0:
            out.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    out.append("".join(buf).strip())
    return [x for x in out if x]


def _norm(s):
    return re.sub(r"[^a-z0-9+#]+", " ", s.lower()).strip()


def has_skill(text, skill):
    sec = _section(text)
    body = _norm(text[sec[0]:sec[1]] if sec else text)
    core = skill.split(" (")[0]
    return any(f" {_norm(x)} " in f" {body} " for x in {skill, core} if _norm(x))


def add_skill_text(text, skill, group):
    """(new_text, 'added' | 'already_listed')"""
    if has_skill(text, skill):
        return text, "already_listed"
    sec = _section(text)
    if not sec:                                    # no skills section yet: create one before the experience
        m = re.search(r"^##\s+(work\s+)?experience\b", text, re.I | re.M)
        block = f"## Technical Skills\n- **{group}:** {skill}\n\n"
        pos = m.start() if m else len(text)
        return text[:pos] + block + text[pos:], "added"
    start, end = sec
    lines = text[start:end].split("\n")
    last_bullet = None
    for i, line in enumerate(lines):
        m = SKILL_LINE.match(line)
        if not m:
            continue
        last_bullet = i
        if m.group("label").strip().lower() == group.lower():
            lines[i] = line.rstrip().rstrip(".,") + f", {skill}"
            return text[:start] + "\n".join(lines) + text[end:], "added"
    new_line = f"- **{group}:** {skill}"
    if last_bullet is None:
        lines.insert(1, new_line)
    else:
        lines.insert(last_bullet + 1, new_line)
    return text[:start] + "\n".join(lines) + text[end:], "added"


def remove_skill_text(text, skill, group):
    sec = _section(text)
    if not sec:
        return text, False
    start, end = sec
    lines = text[start:end].split("\n")
    for i, line in enumerate(lines):
        m = SKILL_LINE.match(line)
        if not m or m.group("label").strip().lower() != group.lower():
            continue
        items = _items(m.group("items"))
        keep = [x for x in items if _norm(x) != _norm(skill)]
        if len(keep) == len(items):
            return text, False
        if keep:
            lines[i] = m.group("prefix") + ", ".join(keep)
        else:
            del lines[i]
        return text[:start] + "\n".join(lines) + text[end:], True
    return text, False


def add_project_text(text, title, bullets, link=""):
    head = f"### {title.strip()}" + (f" ({link.strip()})" if link.strip() else "")
    block = head + "\n" + "\n".join(f"- {b.strip().lstrip('-• ').strip()}" for b in bullets if b.strip()) + "\n"
    m = re.search(r"^##\s+projects\b.*$", text, re.I | re.M)
    if m:                                          # newest project first
        pos = m.end() + 1
        return text[:pos] + block + "\n" + text[pos:]
    m = re.search(r"^##\s+education\b", text, re.I | re.M)
    pos = m.start() if m else len(text)
    return text[:pos] + "## Projects\n" + block + "\n" + text[pos:]


# ---------------- what the app calls ----------------
def add_skill(skill, group):
    text, _ = read_resume()
    new, state = add_skill_text(text, skill, group)
    if state == "added":
        return {"status": "added", "via": write_resume(new)}
    return {"status": state, "via": None}


def remove_skill(skill, group):
    text, _ = read_resume()
    new, changed = remove_skill_text(text, skill, group)
    if not changed:
        return {"removed": False}
    return {"removed": True, "via": write_resume(new)}


def add_project(title, bullets, link=""):
    text, _ = read_resume()
    return {"via": write_resume(add_project_text(text, title, bullets, link))}
