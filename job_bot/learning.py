"""Self-improvement with permission.

How the bot "learns" (nothing changes without your approval):
  1. You give feedback in the app: thumbs up/down + comment on a score, resume or cover letter,
     your own edits to a tailored resume/letter, and real outcomes (interview / rejected).
  2. "Analyze feedback" asks the model to turn that feedback into short, concrete LESSONS
     (e.g. "Keep the summary to 2 sentences"). They are saved as PENDING.
  3. You approve / edit / reject each lesson. Only APPROVED lessons are added to the prompts.
  4. Optionally you approve building a custom Ollama model ("jobbot") that has the approved
     lessons built into its system prompt, for the chat terminal and the pipeline.
  5. Approved edits are exported as a training dataset (JSONL) for real fine-tuning later on
     stronger hardware. Weight fine-tuning is not possible on a 4 GB GPU.

The hard safety rules (never invent skills, etc.) live in code (agent.sanitize) and cannot be
overridden by a lesson.
"""
import difflib
import json
import threading
import time
import uuid
from pathlib import Path

import requests

ROOT = Path(__file__).parent
DATA = ROOT / "data"
FEEDBACK = DATA / "feedback.jsonl"
LESSONS = DATA / "lessons.json"
DATASET = DATA / "training_dataset.jsonl"
KINDS = ["score", "resume", "cover", "chat", "all"]
_lock = threading.RLock()

LESSON_SCHEMA = {
    "type": "object",
    "properties": {"lessons": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": KINDS},
            "text": {"type": "string"},
            "why": {"type": "string"},
        },
        "required": ["kind", "text", "why"],
    }}},
    "required": ["lessons"],
}


def _now():
    return time.strftime("%Y-%m-%d %H:%M")


# ---------- feedback ----------
def add_feedback(kind, rating="", comment="", job=None, before="", after=""):
    """rating: 'up' | 'down' | outcome such as 'interview' / 'rejected' / 'edit'."""
    DATA.mkdir(exist_ok=True)
    item = {"id": uuid.uuid4().hex[:8], "ts": _now(), "kind": kind, "rating": rating,
            "comment": comment.strip(), "job": job or {}, "analyzed": False}
    if before or after:
        item["before"], item["after"] = before, after
    with _lock, FEEDBACK.open("a", encoding="utf-8") as f:
        f.write(json.dumps(item, ensure_ascii=False) + "\n")
    return item


def list_feedback():
    if not FEEDBACK.exists():
        return []
    with _lock:
        return [json.loads(l) for l in FEEDBACK.read_text(encoding="utf-8").splitlines() if l.strip()]


def _save_feedback(items):
    with _lock:
        FEEDBACK.write_text("".join(json.dumps(i, ensure_ascii=False) + "\n" for i in items),
                            encoding="utf-8")


# ---------- lessons ----------
def lessons():
    if not LESSONS.exists():
        return []
    with _lock:
        return json.loads(LESSONS.read_text(encoding="utf-8"))


def _save_lessons(items):
    DATA.mkdir(exist_ok=True)
    with _lock:
        LESSONS.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")


def set_lesson(lesson_id, status=None, text=None, kind=None):
    items = lessons()
    for l in items:
        if l["id"] == lesson_id:
            if status in ("pending", "approved", "rejected", "disabled"):
                l["status"] = status
                l["decided"] = _now()
            if text:
                l["text"] = text.strip()
            if kind in KINDS:
                l["kind"] = kind
            _save_lessons(items)
            return l
    return None


def add_lesson(text, kind="all", status="approved", why="added by you"):
    items = lessons()
    item = {"id": uuid.uuid4().hex[:8], "kind": kind, "text": text.strip(), "why": why,
            "status": status, "created": _now(), "source": "manual"}
    items.append(item)
    _save_lessons(items)
    return item


def addendum(kind):
    """Extra prompt text with the approved lessons for this kind of task."""
    rules = [l["text"] for l in lessons() if l["status"] == "approved" and l["kind"] in (kind, "all")]
    if not rules:
        return ""
    return ("\n\nLEARNED PREFERENCES (approved by the candidate; follow them unless they conflict "
            "with the strict rules above):\n" + "\n".join(f"- {r}" for r in rules))


def _describe(fb):
    job = fb.get("job") or {}
    head = f"[{fb['kind']}] rating={fb['rating']} job={job.get('title', '')} @ {job.get('company', '')}"
    parts = [head]
    if fb.get("comment"):
        parts.append(f"comment: {fb['comment']}")
    if fb.get("before") is not None and fb.get("after"):
        diff = difflib.unified_diff(fb["before"].splitlines(), fb["after"].splitlines(),
                                    lineterm="", n=0)
        lines = [l for l in diff if l[:1] in "+-" and not l.startswith(("+++", "---"))][:30]
        parts.append("user's edit (- removed, + added):\n" + "\n".join(lines))
    return "\n".join(parts)


def propose_lessons(llm, log=print):
    """Turn not-yet-analyzed feedback into PENDING lessons. Returns the new lessons."""
    items = list_feedback()
    new_fb = [f for f in items if not f.get("analyzed")]
    if not new_fb:
        log("No new feedback to learn from. Rate or edit some results first.")
        return []
    log(f"Analyzing {len(new_fb)} feedback item(s)...")
    existing = [l["text"] for l in lessons() if l["status"] in ("approved", "pending")]
    system = (
        "You improve a job-application assistant. From the user's feedback, write at most 5 "
        "short, concrete, reusable instructions (lessons) for future outputs. Each lesson must be "
        "one sentence, actionable, and generalize beyond one job. kind = which task it applies "
        "to: score (job-fit scoring), resume (tailored resume), cover (cover letter), chat, or all. "
        "NEVER propose anything that adds skills, experience or facts the candidate does not have. "
        "Do not repeat existing lessons. Reply in JSON.")
    user = ("EXISTING LESSONS:\n" + ("\n".join(f"- {t}" for t in existing) or "(none)") +
            "\n\nFEEDBACK:\n" + "\n\n".join(_describe(f) for f in new_fb[-25:]))
    out = llm.ask_json(system, user, schema=LESSON_SCHEMA)
    have = {t.lower() for t in existing}
    added = []
    all_lessons = lessons()
    for l in out.get("lessons", [])[:5]:
        text = " ".join(l.get("text", "").split())
        if not text or text.lower() in have:
            continue
        item = {"id": uuid.uuid4().hex[:8], "kind": l.get("kind", "all"), "text": text,
                "why": l.get("why", ""), "status": "pending", "created": _now(),
                "source": f"{len(new_fb)} feedback item(s)"}
        all_lessons.append(item)
        added.append(item)
    _save_lessons(all_lessons)
    for f in items:
        f["analyzed"] = True
    _save_feedback(items)
    log(f"Proposed {len(added)} new lesson(s). Review them in the Learn tab.")
    return added


# ---------- custom model ----------
PERSONA = ("You are JobBot, a local assistant that helps the candidate find jobs, tailor their "
           "resume and write cover letters. Be concise and practical. Never invent experience, "
           "skills or facts about the candidate.")


def build_model(host, base_model, name="jobbot", log=print):
    """Create an Ollama model = base model + persona + approved lessons (needs your approval)."""
    rules = [l["text"] for l in lessons() if l["status"] == "approved"]
    system = PERSONA + ("\n\nLearned preferences:\n" + "\n".join(f"- {r}" for r in rules)
                        if rules else "")
    log(f"Creating Ollama model '{name}' from {base_model} with {len(rules)} lesson(s)...")
    r = requests.post(f"{host.rstrip('/')}/api/create",
                      json={"model": name, "from": base_model, "system": system, "stream": False},
                      timeout=600)
    if r.status_code != 200:
        raise RuntimeError(f"Ollama create failed: {r.status_code} {r.text[:300]}")
    log(f"Model '{name}' is ready. Pick it in Settings or in the chat terminal.")
    return name


def export_dataset():
    """Approved edits -> JSONL (instruction/input/output) for future fine-tuning."""
    rows = []
    for f in list_feedback():
        if f.get("after") and f["kind"] in ("resume", "cover"):
            job = f.get("job") or {}
            rows.append({"instruction": f"Write the {f['kind']} for: {job.get('title', '')} "
                                        f"at {job.get('company', '')}",
                         "input": f.get("before", ""), "output": f["after"]})
    DATA.mkdir(exist_ok=True)
    DATASET.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
                       encoding="utf-8")
    return len(rows)


def summary():
    fb = list_feedback()
    ls = lessons()
    count = lambda s: sum(1 for l in ls if l["status"] == s)
    return {"feedback_total": len(fb), "feedback_new": sum(1 for f in fb if not f.get("analyzed")),
            "pending": count("pending"), "approved": count("approved"),
            "lessons": sorted(ls, key=lambda l: (l["status"] != "pending", l["created"]),
                              reverse=False)}
