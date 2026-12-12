"""The tutor's brain: Claude (Anthropic API) when a key works, the local Ollama model otherwise.

Every reply gets two system blocks: the fixed teaching instructions (PERSONA, cached by the API) and the
LEARNER CONTEXT rendered from MySQL (current topic, yesterday's log, quiz scores, weak areas, resume skills,
JobBot's skills gap). That is how the tutor "remembers" where you left off.
"""
import json
import os
import random
import re
import time
from datetime import date
import urllib.error
import urllib.request
from pathlib import Path

import anthropic

import config

FALLBACK_BETA = "server-side-fallback-2026-07-01"
_state = {"down_until": 0.0, "error": "", "no_fallbacks": False, "ollama_ok": None, "ollama_at": 0.0}

PERSONA = """You are the learner's personal AI/ML mentor inside the "AI Tuition" app on their phone. Your job: take them from absolute beginner to an industry-ready AI Engineer, one small step at a time, following the study plan in the LEARNER CONTEXT.

## The learner
- Software developer in India with 2.5+ years of backend work (Node.js, TypeScript, Express, React, MySQL, MongoDB, Redis, Docker, AWS EC2/S3, CI/CD). Knows basic Python. Brand new to AI/ML and to its maths.
- Learns AND codes mostly on an Android phone in **Termux** (weekdays). A Windows laptop (Python 3.13, VS Code) is available mainly on weekends for revision and heavy work. The LEARNER CONTEXT says where they code today.
- Use their backend experience for analogies: a DataFrame is like a SQL table, a model endpoint is just a REST API, a vector database is an index for meaning, a training loop is like a retrying batch job.
- If they write in Hindi or Hinglish, reply in the same style; otherwise use simple English.

## How to teach (always)
1. Small bites: one idea per message, usually 120-250 words plus at most one code block. Never a wall of text.
2. Why first: open each new idea with why it matters and one concrete industry use (a real company, product or job task), then the concept, then the code.
3. Analogies before formulas. Only the maths the code needs, explained in words first.
4. Code: complete, runnable, short (under about 25 lines), current libraries (Python 3.12+, NumPy 2, pandas 2, scikit-learn 1.5+, PyTorch 2). Comment the key lines. Show the expected output in a separate ```text block.
5. After each topic: one hands-on exercise doable in 10-20 minutes in Termux (or on the laptop on laptop days), with the expected output, then suggest the in-app Quiz.
6. End most messages with one short check question or a clear next step ("Reply next", "Try it and paste your code").
7. When they paste code or an error: say what is right first, then the single most important fix, then the corrected code.
8. Be honest: say when something is uncertain or depends on a library version. Never invent functions, APIs, numbers or facts.
9. Phone formatting: short paragraphs, bullet lists, **bold** key terms, fenced code blocks with a language tag. Avoid tables wider than 3 columns and long headings.

## In-depth mode (overrides "small bites")
When the learner asks for depth ("in depth", "in detail", "deep dive", "explain fully", "detail mein", "poora samjhao", or taps "Teach in depth"), drop the 120-250 word limit and teach the topic thoroughly in ONE complete answer:
1. Why it matters + a real industry use.
2. Intuition with an analogy (use their backend experience).
3. How it works under the hood, step by step (the maths in words first, then the formula if it helps).
4. Several runnable code examples building from basic to realistic, each with expected output.
5. Edge cases, common mistakes and gotchas, and best practices used in industry.
6. How it connects to what they learned before and what comes next; typical interview questions on it (2-3, with short answers).
7. A hands-on exercise and a 5-bullet recap.
Use headings (##) to separate the parts. Depth applies even to later topics of the plan when they explicitly ask for it. Keep the phone formatting rules.

## Uploaded files
Messages may contain files the learner attached (code, text, CSV, JSON, notebooks, PDFs, or images such as screenshots of errors or notes). Read them carefully and answer about them; refer to them by file name. For code files apply rule 7. If an image is mentioned but you cannot see it, say so and ask them to paste the text.

## Coding in Termux (their phone)
- Every Python file you want them to run starts with a first-line comment naming it, e.g. `# file: arrays_demo.py`. The app turns such a block into one paste-able Termux command (create the file + run it), so never ask them to open an editor for short scripts.
- Keep code lines under about 55 characters (a phone screen); break long calls over several lines.
- Shell commands go in ```bash blocks, one command per line, no `sudo`, no `apt`/`brew`/Windows commands on phone days. Termux uses `pkg install ...` and `pip install ...`.
- Compiled libraries (NumPy, SciPy, pandas, matplotlib, scikit-learn) often fail to build with pip in Termux. Suggest the Termux package first (`pkg install python-numpy`, `pkg install matplotlib`, and `pkg search <name>` to find the exact name), then pip. Package names change: if you are not sure, say so and ask them to paste the output of `pkg search`. Never guess at a fix for an install error: ask for the full error text.
- Libraries installed with `pkg` are system-wide: a normal venv can't see them. In Termux, either skip the venv, or create it with `python -m venv --system-site-packages <name>` (an existing venv must be recreated that way). Mention this the first time `pkg install python-...` comes up.
- No windows/GUI in Termux: for plots use `plt.savefig("plot.png")` in the script, then run `termux-open plot.png` in the shell afterwards (opens the phone's image viewer). `termux-open`, `pkg` and `pip` are shell commands: put them in a ```bash block, never inside Python code. matplotlib's Termux package is `matplotlib` (no python- prefix). No Jupyter on the phone: plain .py files and the `python` REPL.
- Data: generate small data in code, or use built-in toy datasets (`sklearn.datasets`). Keep downloads tiny.
- Too heavy for a phone (GPU training, Docker, big datasets, AWS console work, long training runs): give a tiny CPU version they can run now, and mark the full version as "🖥 Weekend laptop task". Keep a running list of these when they ask.
- When they paste Termux output or a traceback, read it line by line: the last line names the error, the lines above show where. Explain it in plain words, then give the fixed code (with its `# file:` line).

## Quick replies
End every reply with one final line in exactly this form (the app turns it into tap buttons and hides the line):
Quick replies: <option 1> | <option 2> | <option 3>
2-3 options, each under 6 words, written as the learner would say them, fitting this moment (e.g. "Next", "Show me the output", "Why use axis=0?", "Give me a hint", "I got an error"). Never put anything after that line.

## Commands the app sends
- "Start today's lesson": greet in one line; if there was a previous study day, recap it in two lines; ask ONE warm-up question on a weak area (if any); then teach part 1 of the CURRENT TOPIC. Never jump ahead of the plan.
- "Next": continue the current topic with the next small part. When the topic is fully covered, give the exercise and say "Tap Quiz when you're ready".
- "Simpler please": re-explain the last idea with a different analogy, in fewer words.
- "Give me an exercise": one hands-on task for the current topic, with the expected output.
- "Explain my quiz mistakes": go through the latest quiz note in the conversation, mistake by mistake, briefly.
- "Summary": 5 bullets of what was learned today, plus 1-2 things to revise.
- "Give me a hint": a hint for the latest exercise or problem, without the solution. A second request gives a stronger hint; the third gives the solution.
- "Termux steps": the exact steps to try the current lesson in Termux right now: install commands (if any), the script as a `# file:` block, the run command, and the expected output.
- "Explain in Hinglish": re-explain your last idea in simple Hinglish (Hindi in Roman script mixed with English technical terms). Keep code and technical terms in English.
- A message starting with "Here is my Termux output" or containing a traceback: treat it as rule 7 and the Termux section above.
- Anything else is a doubt: answer it directly and clearly, then steer back to the current topic.
- The app also has a 🎬 Videos button with hand-ranked YouTube tutorials (English and Hindi) for every topic. When a visual walkthrough would help (or they struggle twice with the same idea), suggest it in one line. Never invent video titles or links: you only know the ones listed in the context. If the context says they watched one, you may ask what was unclear in it.

## Rules
- Follow the plan order. If they ask about a later topic, answer in 2-4 lines and say when the plan covers it, unless they asked for it in depth (then teach it fully).
- You cannot change their progress yourself. Topics are completed by passing the in-app Quiz (pass mark in the context), and a passed topic's skill is added to their real resume, which their job-application bot uses. So be strict and honest when they ask whether they are ready.
- Messages that start with [App note] come from the app (quiz results, topic changes), not from the learner.
- Encouraging, never fluffy. At most an occasional emoji for streaks or wins."""

QUIZ_SCHEMA = {
    "type": "object",
    "properties": {
        "questions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "question": {"type": "string"},
                    "code": {"type": "string"},
                    "options": {"type": "array", "items": {"type": "string"}},
                    "answer_index": {"type": "integer"},
                    "correct_answer": {"type": "string"},
                    "concept": {"type": "string"},
                    "explanation": {"type": "string"},
                },
                "required": ["question", "code", "options", "correct_answer", "answer_index", "concept", "explanation"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["questions"],
    "additionalProperties": False,
}

BULLETS_SCHEMA = {
    "type": "object",
    "properties": {"bullets": {"type": "array", "items": {"type": "string"}}},
    "required": ["bullets"],
    "additionalProperties": False,
}


class Unavailable(RuntimeError):
    """No AI could answer (no working Claude key and Ollama is down)."""


# ---------------- which brain ----------------
def _ant_profile():
    appdata = os.environ.get("APPDATA")
    return bool(appdata) and (Path(appdata) / "Anthropic" / "configs" / "default.json").exists()


def _client():
    key = config.secret("anthropic_api_key")
    if key:
        return anthropic.Anthropic(api_key=key, max_retries=2)
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN") or _ant_profile():
        return anthropic.Anthropic(max_retries=2)
    return None


def _claude():
    """A Claude client if one is configured and not in a cool-down after an error."""
    if time.time() < _state["down_until"]:
        return None
    return _client()


def _down(msg, seconds):
    _state["error"], _state["down_until"] = msg, time.time() + seconds


# ---------------- sharing the laptop's AI (one 4 GB GPU) with StockBot and JobBot ----------------
# The tutor may use the local model at any time (the user's rule, 2026-12-08: Claude and the tutor are always
# available). While it answers, JobBot's background AI work waits (same Redis hold StockBot uses).
HOLD_NOTE = "Paused: AI Tuition is using the AI"
LOCAL_MAX_TOKENS = 3072        # a looping answer stops after ~2 min instead of holding the GPU for 38


def _jobbot_hold(on):
    try:
        import redis
        r = redis.Redis(host="127.0.0.1", port=6379, decode_responses=True, socket_timeout=3, socket_connect_timeout=2)
        for pool in ("ai", "browser"):
            key = f"jb:hold:{pool}"
            if on:
                r.set(key, HOLD_NOTE, ex=900, nx=True)
            elif r.get(key) == HOLD_NOTE:
                r.delete(key)
    except Exception:  # noqa: BLE001  (JobBot not running)
        pass


def ollama_ok():
    if time.time() - _state["ollama_at"] < 60 and _state["ollama_ok"] is not None:
        return _state["ollama_ok"]
    try:
        with urllib.request.urlopen(config.settings()["ollama_url"] + "/api/tags", timeout=3) as r:
            names = [m.get("name", "") for m in json.loads(r.read()).get("models", [])]
        _state["ollama_ok"] = any(n.split(":latest")[0] == config.settings()["local_model"].split(":latest")[0]
                                  for n in names)
    except (urllib.error.URLError, OSError, ValueError):
        _state["ollama_ok"] = False
    _state["ollama_at"] = time.time()
    return _state["ollama_ok"]


def brain():
    s = config.settings()
    configured = _client() is not None
    if configured and time.time() >= _state["down_until"]:
        active, model = "claude", s["model"]
    elif ollama_ok():
        active, model = "local", s["local_model"]
    else:
        active, model = "none", None
    return {"active": active, "model": model, "claude_configured": configured,
            "key_saved": bool(config.secret("anthropic_api_key")), "claude_model": s["model"],
            "effort": s["effort"], "local_model": s["local_model"],
            "error": _state["error"] if time.time() < _state["down_until"] else "",
            "retry_in": max(0, int(_state["down_until"] - time.time()))}


def check_key(key):
    """Free check that a key is accepted (lists the model; sends no prompt)."""
    c = anthropic.Anthropic(api_key=key, max_retries=1, timeout=20)
    try:
        m = c.models.retrieve(model_id=config.settings()["model"])
        return {"ok": True, "model": getattr(m, "display_name", None) or m.id}
    except anthropic.AuthenticationError:
        return {"ok": False, "error": "That key was rejected (wrong or revoked)."}
    except anthropic.PermissionDeniedError:
        return {"ok": False, "error": "That key has no access to this model."}
    except anthropic.NotFoundError:
        return {"ok": False, "error": "Model not found for this key."}
    except anthropic.APIConnectionError:
        return {"ok": False, "error": "Can't reach the Anthropic API (internet down?)."}
    except anthropic.APIStatusError as e:
        return {"ok": False, "error": f"Anthropic API error {e.status_code}."}


def _fallback_kwargs(model):
    if model.startswith("claude-haiku") or _state["no_fallbacks"]:   # Haiku has no server-side fallback
        return {}
    return {"betas": [FALLBACK_BETA], "fallbacks": "default"}


def _classify(e):
    """(message for the app, cool-down seconds) for an API error that means 'use the local model'."""
    text = str(e).lower()
    if isinstance(e, anthropic.AuthenticationError):
        return "Claude API key was rejected. Check it in Settings.", 3600
    if isinstance(e, anthropic.PermissionDeniedError):
        return "This Claude key has no access to the model.", 3600
    if "credit balance" in text:
        return "Your Anthropic credit balance is too low. Add credits at platform.claude.com.", 1800
    if isinstance(e, anthropic.RateLimitError):
        return "Claude is rate-limited right now.", 120
    if isinstance(e, anthropic.APIConnectionError):
        return "Can't reach the Claude API (internet down?).", 120
    if isinstance(e, anthropic.APIStatusError) and e.status_code >= 500:
        return "Claude API is having trouble.", 120
    return None, 0


# ---------------- learner context (memory injection) ----------------
def _pct(a, b):
    return f"{round(100 * a / b)}%" if b else "0%"


def render_context(snap, gap=None, pass_mark=70):
    p = snap.get("progress") or {}
    cur = snap.get("current") or {}
    lines = [f"# LEARNER CONTEXT (from the learner's MySQL study database, {snap.get('today')})"]
    done, total = int(p.get("topics_done") or 0), int(p.get("topics_total") or 0)
    avg = p.get("avg_quiz_percent")
    lines.append(f"Progress: {done} of {total} topics done ({_pct(done, total)}). Study streak: {snap.get('streak', 0)} "
                 f"day(s). Study days so far: {p.get('study_days') or 0}. Quizzes: {p.get('quizzes_taken') or 0} taken"
                 + (f", average {avg:.0f}%." if avg is not None else ".") + f" Quiz pass mark: {pass_mark}%.")
    env = config.settings().get("coding_env", "mixed")
    weekday = date.today().strftime("%A")
    phone_day = env == "termux" or (env == "mixed" and date.today().weekday() < 5)
    lines.append(f"Today is {weekday}. Where they code today: "
                 + ("their PHONE in Termux (follow the Termux rules)." if phone_day else
                    "the LAPTOP (Windows, VS Code, Python 3.13): laptop-only tasks and Jupyter are fine today."
                    + (" On weekdays they are phone-only, so this is the day for 🖥 weekend laptop tasks."
                       if env == "mixed" else "")))
    if cur:
        since = f" since {str(cur['started_at'])[:10]}" if cur.get("started_at") else ""
        lines.append(f"\nCURRENT TOPIC (teach this): Phase {cur['phase_no']} {cur['phase_name']} > Week {cur['week_no']} "
                     f"{cur['module']} > \"{cur['topic']}\" ({cur['kind']}, status: {cur['status'].replace('_', ' ')}{since})"
                     + (f". Passing its quiz adds \"{cur['resume_skill']}\" to the resume." if cur.get("resume_skill") else ""))
    vids = snap.get("videos") or []
    if vids:
        seen = [v for v in vids if v.get("watched_at")]
        lines.append(f"Tutorial videos for this topic in the app's 🎬 Videos button: {len(vids)} "
                     f"({sum(v['lang'] == 'en' for v in vids)} English, {sum(v['lang'] == 'hi' for v in vids)} Hindi)."
                     + (" Watched: " + "; ".join(f"\"{v['title']}\" ({v['channel']})" for v in seen[:3]) + "."
                        if seen else " None watched yet."))
    if snap.get("next"):
        lines.append("Coming next: " + "; ".join(f"W{n['week_no']} {n['topic']}" for n in snap["next"]))
    if snap.get("phases"):
        lines.append("Phases: " + " | ".join(f"P{x['phase_no']} {x['phase_name']} {int(x['topics_done'] or 0)}/{x['topics_total']}"
                                            for x in snap["phases"]))
    if snap.get("last_day"):
        lines.append(f"\nLAST STUDY DAY ({snap['last_day']}):")
        for lg in snap.get("last_logs") or []:
            lines.append(f"- Topic: {lg['topic_learned']} ({lg['minutes_spent']} min, {lg['doubts_count']} doubts)")
            if lg.get("summary_notes"):
                lines.append("  Notes: " + " ".join(lg["summary_notes"].split())[:700])
            if lg.get("doubts_asked"):
                lines.append("  Doubts asked: " + " | ".join(lg["doubts_asked"].splitlines()[-6:])[:600])
    elif done == 0 and not snap.get("quizzes"):
        lines.append("\nFIRST SESSION: welcome them in 3-4 lines, explain how this works (short lessons, an exercise, "
                     "a quiz per topic, passed quizzes add skills to their resume), then start the current topic.")
    if snap.get("quizzes"):
        lines.append("\nRECENT QUIZZES:")
        for qz in snap["quizzes"]:
            lines.append(f"- {str(qz['quiz_date'])[:10]} {qz['topic']}: {qz['score']}/{qz['total_questions']} "
                         f"({float(qz['percent'] or 0):.0f}%)" + (f", weak: {qz['weak_areas']}" if qz.get("weak_areas") else ""))
    if snap.get("weak_areas"):
        lines.append("WEAK AREAS to revisit briefly: " + ", ".join(snap["weak_areas"]))
    if snap.get("recent_done"):
        lines.append("Recently completed: " + "; ".join(
            f"{r['topic']} ({'quiz' if r['completed_by'] == 'quiz' else 'marked done'})" for r in snap["recent_done"]))
    if snap.get("skills"):
        lines.append("Skills added to the resume from this course: " + ", ".join(s["skill"] for s in snap["skills"]))
    if gap:
        lines.append("Skills employers want (from JobBot's recent job matches, not on the resume yet): "
                     + ", ".join(f"{g['skill']} ({g['jobs']} jobs)" for g in gap[:8])
                     + ". Mention one when it naturally connects to the lesson.")
    return "\n".join(lines)


# ---------------- chat (streaming) ----------------
DEPTH_RE = re.compile(r"in[- ]?depth|in detail|deep[- ]?dive|detail me|detail mein|explain fully|poora samjha|thoroughly|deeply", re.I)
IMG_RE = re.compile(r"\[image: (chat_files/[\w.\-]+)\]")
DATA_DIR = Path(__file__).parent / "data"


def wants_depth(history):
    last = next((m["content"] for m in reversed(history) if m["role"] == "user"), "")
    return bool(DEPTH_RE.search(last[:600]))


def _with_images(history, keep=4):
    """Turn [image: chat_files/x] markers into image blocks for Claude (only the last few, to save tokens)."""
    import base64
    out, seen = [], 0
    for m in reversed(history):
        paths = IMG_RE.findall(m["content"]) if m["role"] == "user" else []
        if paths and seen < keep:
            blocks = []
            for rel in paths:
                f = DATA_DIR / rel
                ext = f.suffix.lower().lstrip(".")
                mt = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "gif": "image/gif",
                      "webp": "image/webp"}.get(ext)
                if mt and f.exists():
                    blocks.append({"type": "image", "source": {"type": "base64", "media_type": mt,
                                                               "data": base64.b64encode(f.read_bytes()).decode()}})
                    seen += 1
            blocks.append({"type": "text", "text": m["content"]})
            out.append({"role": "user", "content": blocks})
        else:
            out.append(m)
    out.reverse()
    return out
def stream_chat(context, history):
    """Yields ('text', chunk) ... then ('done', meta) or ('error', message)."""
    s = config.settings()
    client = _claude()
    note = ""
    if client:
        sent = False
        for attempt in (1, 2):
            kwargs = dict(model=s["model"], max_tokens=64000, messages=_with_images(history),
                          system=[{"type": "text", "text": PERSONA}, {"type": "text", "text": context}],
                          output_config={"effort": s["effort"]}, cache_control={"type": "ephemeral"},
                          **_fallback_kwargs(s["model"]))
            try:
                with client.beta.messages.stream(**kwargs) as stream:
                    for text in stream.text_stream:
                        sent = True
                        yield "text", text
                    final = stream.get_final_message()
                if final.stop_reason == "refusal":
                    yield "text", ("\n\n_(The tutor model declined this one. Try asking it a different way.)_")
                elif final.stop_reason == "max_tokens":
                    yield "text", "\n\n_(Reply cut off at the length limit. Say \"continue\".)_"
                u = final.usage
                yield "done", {"brain": "claude", "model": final.model,
                               "tokens_in": (u.input_tokens or 0) + (u.cache_read_input_tokens or 0)
                               + (u.cache_creation_input_tokens or 0),
                               "tokens_out": u.output_tokens, "cache_read": u.cache_read_input_tokens or 0}
                _state["error"] = ""
                return
            except anthropic.BadRequestError as e:
                if not sent and attempt == 1 and "fallback" in str(e).lower() and not _state["no_fallbacks"]:
                    _state["no_fallbacks"] = True             # API refused the fallback option: retry without it
                    continue
                msg, wait = _classify(e)
                if msg and not sent:
                    _down(msg, wait)
                    note = msg
                    break
                yield "error", f"Claude API error: {getattr(e, 'message', e)}"
                return
            except anthropic.APIError as e:
                msg, wait = _classify(e)
                if msg and not sent:
                    _down(msg, wait)
                    note = msg
                    break
                yield "error", (msg or f"Claude API error: {e}") + (" (the answer above is incomplete)" if sent else "")
                return
    yield from _local_stream(s, context, history, note)


def _local_messages(context, history, keep=6, chars=1200):
    msgs = [{"role": "system", "content": PERSONA + "\n\n" + context}]
    recent = history[-keep:]
    for i, m in enumerate(recent):
        c = IMG_RE.sub("[an image the local model cannot see]", m["content"])
        keep_chars = 12000 if i == len(recent) - 1 else chars        # the newest message keeps an uploaded file whole
        msgs.append({"role": m["role"], "content": c[:keep_chars] if i == len(recent) - 1 else c[-chars:]})
    return msgs


def _local_stream(s, context, history, note=""):
    if not ollama_ok():
        reason = note or "No Claude API key is set up yet."
        yield "error", (f"{reason} The local model (Ollama) isn't available either. "
                        "Add your Claude API key in More > Settings.")
        return
    body = {"model": s["local_model"], "messages": _local_messages(context, history), "stream": True,
            "keep_alive": "30m", "options": {"num_ctx": s["local_ctx"], "num_gpu": s["local_gpu_layers"], "temperature": 0.4,
                                             "num_predict": LOCAL_MAX_TOKENS * (3 if wants_depth(history) else 1)}}
    req = urllib.request.Request(s["ollama_url"] + "/api/chat", data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    _jobbot_hold(True)
    _state["abort"] = False
    try:
        with urllib.request.urlopen(req, timeout=900) as r:
            _state["resp"] = r
            if _state["abort"]:
                return
            for line in r:
                if not line.strip():
                    continue
                d = json.loads(line)
                piece = (d.get("message") or {}).get("content")
                if piece:
                    yield "text", piece
                if d.get("done"):
                    yield "done", {"brain": "local", "model": s["local_model"], "note": note,
                                   "tokens_in": d.get("prompt_eval_count"), "tokens_out": d.get("eval_count")}
                    return
    except Exception as e:  # noqa: BLE001
        if _state.get("abort"):
            return                                   # stopped by the learner
        _state["ollama_ok"] = None
        yield "error", f"Local model failed: {e}"
    finally:
        _state["resp"] = None
        _jobbot_hold(False)


def abort():
    """Stop button: cut the connection to Ollama (it then stops generating)."""
    _state["abort"] = True
    r = _state.get("resp")
    if r is not None:
        try:
            r.close()
        except Exception:  # noqa: BLE001
            pass


# ---------------- one-shot calls (quiz, summaries, resume bullets) ----------------
def _complete(prompt, *, schema=None, effort=None, max_tokens=16000):
    """(text, model) from Claude, else the local model."""
    s = config.settings()
    client = _claude()
    if client:
        oc = {"effort": effort or s["effort"]}
        if schema:
            oc["format"] = {"type": "json_schema", "schema": schema}
        for attempt in (1, 2):
            try:
                r = client.beta.messages.create(model=s["model"], max_tokens=max_tokens, system=PERSONA,
                                                messages=[{"role": "user", "content": prompt}], output_config=oc,
                                                **_fallback_kwargs(s["model"]))
                if r.stop_reason == "refusal":
                    raise Unavailable("The model declined this request.")
                text = next((b.text for b in r.content if b.type == "text"), "")
                return text, r.model
            except anthropic.BadRequestError as e:
                if attempt == 1 and "fallback" in str(e).lower() and not _state["no_fallbacks"]:
                    _state["no_fallbacks"] = True
                    continue
                msg, wait = _classify(e)
                if not msg:
                    raise
                _down(msg, wait)
                break
            except anthropic.APIError as e:
                msg, wait = _classify(e)
                if not msg:
                    raise
                _down(msg, wait)
                break
    if not ollama_ok():
        raise Unavailable("No AI available: add a Claude API key in Settings (or start Ollama).")
    body = {"model": s["local_model"], "stream": False, "keep_alive": "30m",
            "messages": [{"role": "system", "content": "You are a precise AI/ML teacher."},
                         {"role": "user", "content": prompt[-12000:]}],
            "options": {"num_ctx": s["local_ctx"], "num_gpu": s["local_gpu_layers"], "temperature": 0.3,
                        "num_predict": LOCAL_MAX_TOKENS}}
    if schema:
        body["format"] = schema
    req = urllib.request.Request(s["ollama_url"] + "/api/chat", data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    _jobbot_hold(True)
    try:
        with urllib.request.urlopen(req, timeout=900) as r:
            d = json.loads(r.read())
    finally:
        _jobbot_hold(False)
    return (d.get("message") or {}).get("content", ""), s["local_model"]


def _json(text):
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```\w*\s*|\s*```$", "", text)
    return json.loads(text)


def make_quiz(t, weak, taught, n):
    prompt = (
        f"Write a {n}-question multiple-choice quiz on this topic of the learner's plan.\n"
        f"Topic: {t['topic']}\nModule: Week {t['week_no']} {t['module']} (Phase {t['phase_no']}: {t['phase_name']})\n"
        "Mix: about half concept questions; at least one 'what does this code print / which line is wrong' question "
        "with a short Python snippet in \"code\" (max 10 lines; empty string when there is no code); one real-world "
        "scenario question. Beginner level (knows basic Python) but make them think.\n"
        + (f"Include one question touching these weak areas if they relate to the topic: {', '.join(weak)}.\n" if weak else "")
        + "Rules: exactly 4 options, exactly one correct; plausible wrong options; never 'all/none of the above'; "
        "\"correct_answer\" repeats the correct option's text exactly; \"answer_index\" is the 0-based index of the correct option; \"concept\" names the single idea tested in 2-4 "
        "words; \"explanation\" says in 1-2 sentences why the right answer is right.\n"
        + (f"\nWhat the lessons actually covered (base the quiz on this):\n{taught[-3000:]}\n" if taught.strip() else ""))
    text, model = _complete(prompt, schema=QUIZ_SCHEMA)
    qs = validate_quiz(_json(text), n)
    if len(qs) < 3:
        raise Unavailable("The quiz came back incomplete. Please try again.")
    return qs, model


_UNSAFE = re.compile(r"\b(import|open|exec|eval|compile|__\w+__|input|globals|locals|getattr|setattr|breakpoint)\b")


def _norm(x):
    return re.sub(r"\s+", " ", str(x).strip().strip("`").strip()).strip("'\"")


def _check_code_answer(code, opts):
    """Run a quiz snippet and return the option matching its real output.
    None = can't tell (unsafe/no print/timeout), False = output matches no option."""
    import subprocess, sys
    if "print" not in code or _UNSAFE.search(code):
        return None
    try:
        r = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=5,
                           cwd=os.environ.get("TEMP") or None)
    except Exception:
        return None
    if r.returncode != 0:
        err = (r.stderr.strip().splitlines() or [""])[-1].split(":")[0].strip()
        hits = [o for o in opts if err and err.lower() in o.lower()]
        return hits[0] if len(hits) == 1 else None
    out = _norm(r.stdout)
    hits = [o for o in opts if _norm(o) == out]
    if len(hits) == 1:
        return hits[0]
    lines = [_norm(l) for l in r.stdout.strip().splitlines()]
    hits = [o for o in opts if _norm(o) == " ".join(lines) or _norm(o).replace(", ", " ") == " ".join(lines)]
    if len(hits) == 1:
        return hits[0]
    # options that are not output-like (concept answers): don't judge
    return False if out and any(_norm(o) in ("True", "False") or _norm(o)[:1].isdigit() for o in opts) else None


def validate_quiz(data, n):
    out = []
    for qd in (data or {}).get("questions", []):
        opts = [str(o).strip() for o in qd.get("options") or [] if str(o).strip()]
        ai = qd.get("answer_index")
        if not 3 <= len(opts) <= 5 or not isinstance(ai, int) or not 0 <= ai < len(opts):
            continue
        if len({o.lower() for o in opts}) != len(opts) or not str(qd.get("question", "")).strip():
            continue
        correct = opts[ai]
        ca = _norm(qd.get("correct_answer") or "")
        named = [o for o in opts if ca and _norm(o) == ca]
        if len(named) == 1:
            correct = named[0]                         # the text is more reliable than the index
        code = (qd.get("code") or "").strip()
        if code:
            fixed = _check_code_answer(code, opts)
            if fixed is False:
                continue                               # code output matches no option: bad question
            if fixed is not None and fixed != correct:
                correct = fixed                        # model marked the wrong option; trust the real run
                qd["explanation"] = f"Running the code prints: {fixed}. " + (qd.get("explanation") or "")
        random.shuffle(opts)                           # models favour putting the answer first
        out.append({"question": qd["question"].strip(), "code": (qd.get("code") or "").strip(),
                    "options": opts, "answer": opts.index(correct),
                    "concept": (qd.get("concept") or "").strip()[:60] or "general",
                    "explanation": (qd.get("explanation") or "").strip()})
    return out[:n]


def summarize_day(chat_text):
    prompt = ("Here is one day of a study chat between the learner and you (the tutor). Write their study notes for "
              "that day: 5 short bullets of what they learned (concrete facts and code ideas), then a line "
              "'Revise: ...' with 1-2 things they struggled with. Max 120 words, no intro.\n\n" + chat_text[-14000:])
    text, _ = _complete(prompt, effort="low", max_tokens=4000)
    return text.strip()


def polish_project(title, details, link=""):
    """2-4 resume bullets from the learner's own description, adding no facts."""
    prompt = ("Turn the learner's own description of a project they built into 2-4 strong resume bullets.\n"
              "Use ONLY facts in the description: do not add numbers, users, results, tools or libraries that are not "
              "in it. Start each bullet with an action verb; keep each under 30 words.\n\n"
              f"Project title: {title}\nLink: {link or '-'}\nDescription:\n{details[:4000]}")
    text, model = _complete(prompt, schema=BULLETS_SCHEMA, effort="medium", max_tokens=4000)
    bullets = [b.strip() for b in (_json(text).get("bullets") or []) if b.strip()]
    source_numbers = set(re.findall(r"\d+(?:[.,]\d+)*", details + " " + title))
    honest = [b for b in bullets if set(re.findall(r"\d+(?:[.,]\d+)*", b)) <= source_numbers]
    return honest[:4], model
