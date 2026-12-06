"""jobbot-mini: a small model fine-tuned on THIS laptop from the bot's own work.

What it learns: for a job posting, the fit score, verdict, shortlist chance and summary that
the big model (qwen3:4b-instruct) produced for you, minus the ones you marked as wrong (👎).
Because it is trained only on your jobs, it learns your profile without needing your resume
in the prompt, so it is fast (360M parameters, about 0.7 GB).

How it is used (only if you switch it on): as a pre-screen. Each new job is first rated by
jobbot-mini in about a second; clear mismatches are skipped, so the big model spends its
time only on promising jobs.

Training (only when you press "Train" in the app and confirm):
  1. unloads the Ollama models from the GPU (4 GB is not enough for both)
  2. downloads the base model once from Hugging Face (SmolLM2-360M-Instruct, Apache-2.0)
  3. LoRA fine-tuning on the GTX 1650, then a test on held-out jobs
  4. merges the result and imports it into Ollama as "jobbot-mini"
"""
import json
import os
import random
import shutil
import subprocess
from pathlib import Path

import requests

import db

ROOT = Path(__file__).parent
OUT = ROOT / "data" / "mini_model"
BASE = "HuggingFaceTB/SmolLM2-360M-Instruct"
NAME = "jobbot-mini"
MIN_EXAMPLES = 40
MAX_TOKENS = 1024
TRAINING = {"on": False}

MINI_SYSTEM = "Rate how well this job fits the candidate. Reply in JSON."
MINI_SCHEMA = {
    "type": "object",
    "properties": {"score": {"type": "integer"}, "verdict": {"type": "string"},
                   "shortlist_chance": {"type": "integer"}, "summary": {"type": "string"}},
    "required": ["score", "verdict", "shortlist_chance", "summary"],
}
TEMPLATE = '''{{- if .System }}<|im_start|>system
{{ .System }}<|im_end|>
{{ end }}{{- range .Messages }}<|im_start|>{{ .Role }}
{{ .Content }}<|im_end|>
{{ end }}<|im_start|>assistant
'''


def mini_user(job):
    return (f"Title: {job.get('title', '')}\nCompany: {job.get('company', '')}\n"
            f"Location: {job.get('location', '')}\n\n{(job.get('description') or '')[:1500]}")


def mini_answer(row):
    a = row.get("analysis") or {}
    return json.dumps({"score": int(row["score"]), "verdict": row.get("verdict") or a.get("verdict", ""),
                       "shortlist_chance": int(row.get("shortlist_chance") or a.get("shortlist_chance") or 0),
                       "summary": (row.get("summary") or a.get("summary") or "")[:400]},
                      ensure_ascii=False)


def examples():
    """Training pairs from the database, excluding jobs whose score you marked as wrong."""
    rows = db.q("SELECT id, url, title, company, location, description, score, verdict, "
                "shortlist_chance, summary, analysis FROM jobs "
                "WHERE score IS NOT NULL AND analysis IS NOT NULL")
    bad = {(f.get("job") or {}).get("url") for f in db.fb_list()
           if f["kind"] == "score" and f["rating"] == "down"}
    return [r for r in rows if r["url"] not in bad and r.get("description")]


_env = {}


def environment():
    if not _env:
        try:
            import torch
            _env.update(torch=True, cuda=torch.cuda.is_available(),
                        gpu=torch.cuda.get_device_name(0) if torch.cuda.is_available() else None)
        except ImportError:
            _env.update(torch=False, cuda=False, gpu=None)
    return _env


def status(host):
    n = len(examples())
    try:
        models = [m["name"] for m in requests.get(f"{host}/api/tags", timeout=5).json()["models"]]
    except Exception:  # noqa: BLE001
        models = []
    return {"examples": n, "min_examples": MIN_EXAMPLES, "ready": n >= MIN_EXAMPLES,
            "base": BASE, "name": NAME, "installed": any(m.split(":")[0] == NAME for m in models),
            "training": TRAINING["on"], "env": environment(), "runs": db.train_runs(5)}


def unload_ollama(host, log):
    try:
        for m in requests.get(f"{host}/api/ps", timeout=5).json().get("models", []):
            requests.post(f"{host}/api/generate", json={"model": m["name"], "keep_alive": 0}, timeout=30)
            log(f"    freed GPU memory used by {m['name']}")
    except requests.RequestException:
        pass


def ollama_exe():
    return shutil.which("ollama") or str(Path(os.environ.get("LOCALAPPDATA", "")) /
                                         "Programs" / "Ollama" / "ollama.exe")


def train(host, log=print, stop=None, epochs=3, lr=2e-4, min_examples=MIN_EXAMPLES, name=NAME):
    data = examples()
    if len(data) < min_examples:
        raise RuntimeError(f"Need at least {min_examples} analysed jobs to train; you have {len(data)}. "
                           "Let the automatic search run a few more times.")
    env = environment()
    if not env["torch"]:
        raise RuntimeError("PyTorch is not installed. Run: pip install -r requirements-train.txt")
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
    # Hub kernels (liger etc.) need triton, which has no Windows build: plain PyTorch is enough here.
    os.environ["USE_HUB_KERNELS"] = "0"
    import torch
    from peft import LoraConfig, get_peft_model
    from transformers import AutoModelForCausalLM, AutoTokenizer

    tid = db.train_start(BASE, name, len(data))
    TRAINING["on"] = True
    try:
        unload_ollama(host, log)
        device = "cuda" if env["cuda"] else "cpu"
        log(f"Loading {BASE} on {env['gpu'] or 'CPU'} (downloads ~0.7 GB the first time)...")
        tok = AutoTokenizer.from_pretrained(BASE)
        model = AutoModelForCausalLM.from_pretrained(BASE, dtype=torch.float32).to(device)
        model.gradient_checkpointing_enable()
        model.enable_input_require_grads()
        model = get_peft_model(model, LoraConfig(
            r=16, lora_alpha=32, lora_dropout=0.05, task_type="CAUSAL_LM",
            target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"]))

        def encode(row):
            msgs = [{"role": "system", "content": MINI_SYSTEM}, {"role": "user", "content": mini_user(row)}]
            prompt = tok.apply_chat_template(msgs, tokenize=False, add_generation_prompt=True)
            p_ids = tok(prompt, add_special_tokens=False)["input_ids"]
            a_ids = tok(mini_answer(row) + "<|im_end|>", add_special_tokens=False)["input_ids"]
            p_ids = p_ids[:MAX_TOKENS - len(a_ids)]
            return p_ids, a_ids

        random.seed(7)
        random.shuffle(data)
        n_test = max(3, len(data) // 7)
        test, train_rows = data[:n_test], data[n_test:]
        enc = [encode(r) for r in train_rows]
        opt = torch.optim.AdamW([p for p in model.parameters() if p.requires_grad], lr=lr)
        accum, steps_total = 8, max(1, epochs * len(enc) // 8)
        sched = torch.optim.lr_scheduler.LambdaLR(opt, lambda s: min(1.0, (s + 1) / 5) * max(0.05, 1 - s / steps_total))
        log(f"Training on {len(enc)} jobs ({n_test} kept aside to test), {epochs} epochs...")
        model.train()
        step, running = 0, []
        for ep in range(epochs):
            random.shuffle(enc)
            for i, (p_ids, a_ids) in enumerate(enc, 1):
                if stop is not None and stop.is_set():
                    raise InterruptedError("stopped")
                ids = torch.tensor([p_ids + a_ids], device=device)
                labels = torch.tensor([[-100] * len(p_ids) + a_ids], device=device)
                loss = model(input_ids=ids, labels=labels).loss / accum
                loss.backward()
                running.append(loss.item() * accum)
                if i % accum == 0 or i == len(enc):
                    torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
                    opt.step()
                    sched.step()
                    opt.zero_grad()
                    step += 1
                    if step % 5 == 0:
                        log(f"    epoch {ep + 1}/{epochs} step {step}/{steps_total} loss {sum(running) / len(running):.3f}")
                        running = []

        log("Testing on jobs it has not seen...")
        model.eval()
        metrics = evaluate(model, tok, test, device)
        log(f"    score error ±{metrics['score_mae']} · verdict agreement {metrics['verdict_acc']}% · "
            f"valid answers {metrics['valid_pct']}%")

        log("Saving and importing into Ollama...")
        merged = model.merge_and_unload().half()
        mdir = OUT / "merged"
        if mdir.exists():
            shutil.rmtree(mdir)
        merged.save_pretrained(mdir, safe_serialization=True)
        tok.save_pretrained(mdir)
        del model, merged
        if device == "cuda":
            torch.cuda.empty_cache()
        modelfile = OUT / "Modelfile"
        modelfile.write_text(f'FROM {mdir.as_posix()}\nTEMPLATE """{TEMPLATE}"""\n'
                             f'SYSTEM "{MINI_SYSTEM}"\nPARAMETER stop "<|im_end|>"\n'
                             'PARAMETER temperature 0\nPARAMETER num_ctx 2048\n', encoding="utf-8")
        r = subprocess.run([ollama_exe(), "create", name, "-f", str(modelfile)],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1800)
        if r.returncode != 0:
            raise RuntimeError(f"ollama create failed: {(r.stderr or r.stdout)[-400:]}")
        metrics["examples"] = len(data)
        db.train_finish(tid, "done", metrics)
        log(f"✅ '{name}' is ready in Ollama. Turn on pre-screening in the Mini model screen if the test looks good.")
        return metrics
    except InterruptedError:
        db.train_finish(tid, "stopped")
        raise
    except Exception as e:
        db.train_finish(tid, "error", {"error": str(e)[:400]})
        raise
    finally:
        TRAINING["on"] = False


def evaluate(model, tok, rows, device):
    import torch
    errs, cerrs, agree, valid = [], [], 0, 0
    for r in rows:
        msgs = [{"role": "system", "content": MINI_SYSTEM}, {"role": "user", "content": mini_user(r)}]
        prompt = tok.apply_chat_template(msgs, tokenize=False, add_generation_prompt=True)
        ids = tok(prompt, return_tensors="pt", add_special_tokens=False).to(device)
        with torch.no_grad():
            out = model.generate(**ids, max_new_tokens=180, do_sample=False,
                                 pad_token_id=tok.eos_token_id)
        text = tok.decode(out[0][ids["input_ids"].shape[1]:], skip_special_tokens=True)
        try:
            got = json.loads(text[text.find("{"): text.rfind("}") + 1])
            valid += 1
            errs.append(abs(int(got["score"]) - int(r["score"])))
            cerrs.append(abs(int(got.get("shortlist_chance", 0)) - int(r.get("shortlist_chance") or 0)))
            agree += got.get("verdict") == r.get("verdict")
        except (ValueError, KeyError, TypeError):
            pass
    n = len(rows)
    mean = lambda v: round(sum(v) / len(v), 1) if v else None
    return {"tested": n, "valid_pct": round(100 * valid / n), "score_mae": mean(errs),
            "chance_mae": mean(cerrs), "verdict_acc": round(100 * agree / n)}


def prescreen(host, model, job):
    """Fast fit score from jobbot-mini (used only if you switched pre-screening on)."""
    r = requests.post(f"{host}/api/chat", timeout=60, json={
        "model": model, "stream": False, "format": MINI_SCHEMA, "options": {"temperature": 0, "num_ctx": 2048},
        "messages": [{"role": "system", "content": MINI_SYSTEM}, {"role": "user", "content": mini_user(job)}]})
    r.raise_for_status()
    return max(0, min(100, int(json.loads(r.json()["message"]["content"])["score"])))
