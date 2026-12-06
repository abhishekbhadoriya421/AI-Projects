"""Resume loading, Markdown -> DOCX export, and the application tracker."""
import csv
import json
import hashlib
import re
import threading
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).parent
TRACKER = ROOT / "applications.csv"
FIELDS = ["date", "status", "score", "title", "company", "location", "source", "url", "folder", "note"]
STATUSES = ["ready", "applied", "interview", "offer", "rejected", "skipped"]
_lock = threading.RLock()  # the web server and the job runner both write the tracker


def resolve_path(path):
    """Accept a plain path, a quoted path, or a browser-style file:///C:/... URL."""
    path = str(path).strip().strip('"').strip("'")
    if path.lower().startswith("file:"):
        from urllib.parse import unquote, urlparse
        path = unquote(urlparse(path).path).lstrip("/")
    return Path(path)


def load_resume(path):
    p = resolve_path(path)
    if not p.is_absolute():
        p = ROOT / p
    if not p.exists():
        raise FileNotFoundError(f"Resume not found: {p.resolve()}  (set profile.resume_file in config.yaml)")
    if p.suffix.lower() == ".pdf":
        from pypdf import PdfReader
        text = "\n".join(page.extract_text() or "" for page in PdfReader(str(p)).pages)
        return re.sub(r"(\w)-\n(\w)", r"\1\2", text).strip()  # re-join "edu-\ncation"
    if p.suffix.lower() == ".docx":
        from docx import Document
        return "\n".join(par.text for par in Document(str(p)).paragraphs).strip()
    return p.read_text(encoding="utf-8").strip()


def slug(text, n=40):
    return re.sub(r"[^a-zA-Z0-9]+", "_", text).strip("_")[:n]


def markdown_to_docx(md, out_path):
    from docx import Document
    from docx.shared import Pt
    doc = Document()
    doc.styles["Normal"].font.size = Pt(10.5)

    def add_runs(par, text):  # handle **bold**
        for i, part in enumerate(re.split(r"\*\*(.+?)\*\*", text)):
            if part:
                par.add_run(part).bold = (i % 2 == 1)

    for line in md.splitlines():
        s = line.strip()
        if not s or s.startswith("```"):
            continue
        if s.startswith("# "):
            doc.add_heading(s[2:], level=0)
        elif s.startswith("## "):
            doc.add_heading(s[3:], level=1)
        elif s.startswith("### "):
            doc.add_heading(s[4:], level=2)
        elif re.match(r"^[-*•]\s+", s):
            add_runs(doc.add_paragraph(style="List Bullet"), re.sub(r"^[-*•]\s+", "", s))
        else:
            add_runs(doc.add_paragraph(), s)
    doc.save(out_path)


# ---------- tracker ----------
def job_id(url):
    return hashlib.sha1(url.encode("utf-8")).hexdigest()[:10]


def read_tracker():
    with _lock:
        if not TRACKER.exists():
            return []
        with TRACKER.open(newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
    for r in rows:
        r["id"] = job_id(r["url"])
        r.setdefault("note", "")
    return rows


def write_tracker(rows):
    with _lock:
        tmp = TRACKER.with_suffix(".tmp")
        with tmp.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore", restval="")
            w.writeheader()
            w.writerows(rows)
        tmp.replace(TRACKER)


def update_tracker(jid, **fields):
    """Change fields of one tracker row (by job id). Returns the updated row or None."""
    with _lock:
        rows = read_tracker()
        for r in rows:
            if r["id"] == jid:
                r.update(fields)
                write_tracker(rows)
                return r
    return None


def known_urls():
    return {r["url"] for r in read_tracker()}


def add_to_tracker(job, status, score="", folder=""):
    with _lock:
        rows = [r for r in read_tracker() if r["url"] != job["url"]]  # re-tailoring replaces
        rows.append({"date": datetime.now().strftime("%Y-%m-%d"), "status": status, "score": score,
                     "title": job["title"], "company": job["company"],
                     "location": job["location"], "source": job["source"], "url": job["url"],
                     "folder": str(folder), "note": ""})
        write_tracker(rows)


def save_json(obj, path):
    Path(path).write_text(json.dumps(obj, indent=2, ensure_ascii=False), encoding="utf-8")
