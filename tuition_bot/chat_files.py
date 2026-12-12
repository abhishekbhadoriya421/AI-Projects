"""Files the learner attaches in the chat: saved under data/chat_files, turned into text for the tutor."""
import base64
import io
import json
import re
import uuid
from pathlib import Path

FOLDER = Path(__file__).parent / "data" / "chat_files"
TEXT_EXT = {"py", "txt", "md", "csv", "json", "js", "ts", "sql", "html", "css", "yaml", "yml", "log", "sh",
            "xml", "ini", "toml", "java", "c", "cpp", "r", "tsv", "out", "err"}
IMG_EXT = {"png", "jpg", "jpeg", "gif", "webp"}
LANG = {"py": "python", "js": "javascript", "ts": "typescript", "md": "markdown", "sh": "bash"}
MAX_BYTES = 10 * 1024 * 1024
MAX_CHARS = 30000


class UploadError(ValueError):
    pass


def _pdf_text(raw):
    import pypdf
    return "\n".join((pg.extract_text() or "") for pg in pypdf.PdfReader(io.BytesIO(raw)).pages[:40])


def _notebook_text(raw):
    nb = json.loads(raw.decode("utf-8", "replace"))
    return "\n\n".join("".join(c.get("source", "")) for c in nb.get("cells", []))


def attach(files):
    """files: [(name, base64 data)] -> text appended to the learner's message."""
    FOLDER.mkdir(parents=True, exist_ok=True)
    parts = []
    for fname, data in files[:5]:
        name = re.sub(r"[^\w.\-]", "_", Path(fname).name)[:80] or "file"
        try:
            raw = base64.b64decode(data.split(",", 1)[-1])
        except Exception:  # noqa: BLE001
            raise UploadError(f"Could not read {name}")
        if len(raw) > MAX_BYTES:
            raise UploadError(f"{name} is over 10 MB")
        ext = name.rsplit(".", 1)[-1].lower() if "." in name else "txt"
        saved = f"{uuid.uuid4().hex[:10]}_{name}"
        (FOLDER / saved).write_bytes(raw)
        if ext in IMG_EXT:
            parts.append(f"📎 {name}\n[image: chat_files/{saved}]")
            continue
        lang = LANG.get(ext, ext)
        try:
            if ext == "pdf":
                body, lang = _pdf_text(raw), "text"
            elif ext == "ipynb":
                body, lang = _notebook_text(raw), "python"
            elif ext in TEXT_EXT or b"\x00" not in raw[:2000]:
                body = raw.decode("utf-8", "replace")
            else:
                parts.append(f"📎 {name} (binary file, can't be read)")
                continue
        except Exception as e:  # noqa: BLE001
            body, lang = f"(could not read this file: {e})", "text"
        body = body.strip()
        if len(body) > MAX_CHARS:
            body = body[:MAX_CHARS] + "\n... (file cut at 30,000 characters)"
        parts.append(f"📎 {name}\n```{lang}\n{body}\n```")
    return "\n\n".join(parts)
