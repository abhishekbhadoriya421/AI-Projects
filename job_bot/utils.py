"""Resume loading and Markdown -> DOCX / PDF export. (Job tracking lives in db.py / MySQL.)"""
import hashlib
import json
import re
from pathlib import Path

ROOT = Path(__file__).parent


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


def job_id(url):
    return hashlib.sha1(url.encode("utf-8")).hexdigest()[:10]


RESUME_CSS = """
body{font-family:Calibri,'Segoe UI',Arial,sans-serif;font-size:10.5pt;color:#111;margin:0;line-height:1.35}
h1{font-size:20pt;margin:0 0 2px} h2{font-size:12pt;color:#1e3a8a;border-bottom:1px solid #94a3b8;
margin:12px 0 4px;padding-bottom:2px;text-transform:uppercase;letter-spacing:.03em}
h3{font-size:11pt;margin:8px 0 2px} p{margin:2px 0} ul{margin:2px 0 4px;padding-left:18px} li{margin:1px 0}
a{color:#1e3a8a;text-decoration:none}
"""


def resume_html(md_text):
    """Markdown resume -> printable HTML page (used to make the PDF)."""
    import markdown
    body = markdown.markdown(md_text, extensions=["extra", "sane_lists"])
    return f"<!DOCTYPE html><html><head><meta charset='utf-8'><style>{RESUME_CSS}</style></head><body>{body}</body></html>"


def markdown_to_pdf(md_text, out_path):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.set_content(resume_html(md_text), wait_until="load")
        page.pdf(path=str(out_path), format="A4", print_background=True,
                 margin={"top": "14mm", "bottom": "14mm", "left": "14mm", "right": "14mm"})
        browser.close()
    return out_path


def save_json(obj, path):
    Path(path).write_text(json.dumps(obj, indent=2, ensure_ascii=False), encoding="utf-8")
