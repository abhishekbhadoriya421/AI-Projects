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
  3. LoRA fine-tuning on the GTX 1650
  4. merges the result, writes it as a GGUF file and imports it into Ollama as "jobbot-mini"
  5. tests it through Ollama on held-out jobs (the same way pre-screening calls it)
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
ENV_CACHE = Path(__file__).parent / "data" / "torch_env.json"
STOP_FILE = Path(__file__).parent / "data" / "mini_model" / "STOP"
PROBE = ("import json, torch; c = torch.cuda.is_available(); "
         "print(json.dumps({'torch': True, 'cuda': c, 'gpu': torch.cuda.get_device_name(0) if c else None}))")


def environment(refresh=False):
    """Is PyTorch installed, and which GPU? Checked in a separate, short-lived process (importing torch
    costs ~1 GB of RAM, which the server must not keep) and remembered in data/torch_env.json."""
    if _env and not refresh:
        return _env
    if ENV_CACHE.exists() and not refresh:
        _env.update(json.loads(ENV_CACHE.read_text(encoding="utf-8")))
        return _env
    import sys
    exe = Path(sys.executable)
    py = str(exe.with_name("python.exe") if exe.name.lower() == "pythonw.exe" else exe)
    try:
        out = subprocess.run([py, "-c", PROBE], capture_output=True, text=True, timeout=300,
                             creationflags=0x08000000)
        env = json.loads(out.stdout.strip().splitlines()[-1]) if out.returncode == 0 else \
            {"torch": False, "cuda": False, "gpu": None}
    except Exception:  # noqa: BLE001
        env = {"torch": False, "cuda": False, "gpu": None}
    _env.clear()
    _env.update(env)
    ENV_CACHE.parent.mkdir(exist_ok=True)
    ENV_CACHE.write_text(json.dumps(env), encoding="utf-8")
    return _env


_probing = {"on": False}


def environment_nowait():
    """environment() without waiting: the first check (no cache yet) runs in the background."""
    if _env or ENV_CACHE.exists():
        return environment()
    if not _probing["on"]:
        _probing["on"] = True
        import threading
        threading.Thread(target=environment, daemon=True).start()
    return {"torch": None, "cuda": None, "gpu": None, "checking": True}


class FileStop:
    """Stop signal for a training process: the server creates data/mini_model/STOP."""
    def is_set(self):
        return STOP_FILE.exists()


def status(host):
    n = len(examples())
    try:
        models = [m["name"] for m in requests.get(f"{host}/api/tags", timeout=5).json()["models"]]
    except Exception:  # noqa: BLE001
        models = []
    return {"examples": n, "min_examples": MIN_EXAMPLES, "ready": n >= MIN_EXAMPLES,
            "base": BASE, "name": NAME, "installed": any(m.split(":")[0] == NAME for m in models),
            "training": TRAINING["on"], "env": environment_nowait(), "runs": db.train_runs(5)}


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
        # Straight onto the GPU: this laptop has ~6 GB of RAM, a CPU copy first can run out of it.
        model = AutoModelForCausalLM.from_pretrained(BASE, dtype=torch.float32, device_map=device,
                                                     low_cpu_mem_usage=True)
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
        gguf_path = OUT / f"{name}.gguf"
        to_gguf(mdir, gguf_path, name)
        shutil.rmtree(mdir, ignore_errors=True)
        import_to_ollama(gguf_path, name)

        log("Testing on jobs it has not seen...")
        metrics = evaluate(host, name, test)
        log(f"    score error ±{metrics['score_mae']} · verdict agreement {metrics['verdict_acc']}% · "
            f"answered {metrics['valid_pct']}%")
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


def _permute(w, n_head):
    """HF stores q/k rows per head as [first halves | second halves]; GGUF (llama.cpp) interleaves them."""
    return w.reshape(n_head, 2, w.shape[0] // n_head // 2, *w.shape[1:]).swapaxes(1, 2).reshape(w.shape)


def to_gguf(mdir, out, name=NAME):
    """Write a merged Llama-architecture model (SmolLM2) as an F16 GGUF file.

    Recent Ollama versions import safetensors folders only for their MLX engine, which does not
    exist on Windows, so the model is converted here instead (same layout as llama.cpp's converter).
    """
    import gguf
    import numpy as np
    from safetensors.torch import load_file
    import torch

    mdir = Path(mdir)
    c = json.loads((mdir / "config.json").read_text(encoding="utf-8"))
    tj = json.loads((mdir / "tokenizer.json").read_text(encoding="utf-8"))
    n_head, n_kv = c["num_attention_heads"], c.get("num_key_value_heads") or c["num_attention_heads"]
    head_dim = c.get("head_dim") or c["hidden_size"] // n_head
    theta = c.get("rope_theta") or (c.get("rope_parameters") or {}).get("rope_theta") or 10000.0
    n_vocab = c["vocab_size"]

    w = gguf.GGUFWriter(str(out), "llama")
    w.add_name(name)
    w.add_context_length(c["max_position_embeddings"])
    w.add_embedding_length(c["hidden_size"])
    w.add_block_count(c["num_hidden_layers"])
    w.add_feed_forward_length(c["intermediate_size"])
    w.add_head_count(n_head)
    w.add_head_count_kv(n_kv)
    w.add_rope_freq_base(float(theta))
    w.add_layer_norm_rms_eps(float(c["rms_norm_eps"]))
    w.add_rope_dimension_count(head_dim)
    w.add_vocab_size(n_vocab)
    w.add_file_type(gguf.LlamaFileType.MOSTLY_F16)

    # Byte-level BPE vocabulary, special tokens marked as control tokens.
    tokens = [f"[PAD{i}]" for i in range(n_vocab)]
    types = [gguf.TokenType.UNUSED] * n_vocab
    for tok, i in tj["model"]["vocab"].items():
        if i < n_vocab:
            tokens[i], types[i] = tok, gguf.TokenType.NORMAL
    for a in tj.get("added_tokens", []):
        if a["id"] < n_vocab:
            tokens[a["id"]] = a["content"]
            types[a["id"]] = gguf.TokenType.CONTROL if a.get("special") else gguf.TokenType.USER_DEFINED
    ids = {a["content"]: a["id"] for a in tj.get("added_tokens", [])}
    w.add_tokenizer_model("gpt2")
    w.add_tokenizer_pre("smollm")
    w.add_token_list(tokens)
    w.add_token_types(types)
    w.add_token_merges([" ".join(m) if isinstance(m, list) else m for m in tj["model"]["merges"]])
    w.add_bos_token_id(ids.get("<|im_start|>", c.get("bos_token_id", 1)))
    w.add_eos_token_id(ids.get("<|im_end|>", c.get("eos_token_id", 2)))
    w.add_pad_token_id(ids.get("<|im_end|>", c.get("pad_token_id", 2)))
    w.add_unk_token_id(ids.get("<|endoftext|>", 0))
    w.add_add_bos_token(False)       # the chat template already starts with <|im_start|>
    w.add_add_eos_token(False)

    names = {"input_layernorm": "attn_norm", "post_attention_layernorm": "ffn_norm",
             "self_attn.q_proj": "attn_q", "self_attn.k_proj": "attn_k", "self_attn.v_proj": "attn_v",
             "self_attn.o_proj": "attn_output", "mlp.gate_proj": "ffn_gate", "mlp.up_proj": "ffn_up",
             "mlp.down_proj": "ffn_down"}
    state = {}
    for f in sorted(mdir.glob("*.safetensors")):
        state.update(load_file(str(f)))
    for key in sorted(state):
        a = state.pop(key).to(torch.float32).numpy()     # pop: keep only one copy in RAM
        if key == "model.embed_tokens.weight":
            gname = "token_embd.weight"
        elif key == "model.norm.weight":
            gname = "output_norm.weight"
        elif key == "lm_head.weight":
            if c.get("tie_word_embeddings"):
                continue
            gname = "output.weight"
        else:
            parts = key.split(".")              # model.layers.<n>.<module...>.weight
            if parts[:2] != ["model", "layers"] or parts[-1] != "weight":
                continue
            mod = ".".join(parts[3:-1])
            if mod not in names:
                raise RuntimeError(f"Unexpected tensor in the model: {key}")
            gname = f"blk.{parts[2]}.{names[mod]}.weight"
            if mod == "self_attn.q_proj":
                a = _permute(a, n_head)
            elif mod == "self_attn.k_proj":
                a = _permute(a, n_kv)
        w.add_tensor(gname, a.astype(np.float32 if a.ndim == 1 else np.float16))
    w.write_header_to_file()
    w.write_kv_data_to_file()
    w.write_tensors_to_file()
    w.close()
    return out


def import_to_ollama(gguf_path, name=NAME):
    modelfile = OUT / "Modelfile"
    modelfile.write_text(f'FROM {Path(gguf_path).as_posix()}\nTEMPLATE """{TEMPLATE}"""\n'
                         f'SYSTEM "{MINI_SYSTEM}"\nPARAMETER stop "<|im_end|>"\n'
                         'PARAMETER temperature 0\nPARAMETER num_ctx 2048\n', encoding="utf-8")
    r = subprocess.run([ollama_exe(), "create", name, "-f", str(modelfile)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1800)
    if r.returncode != 0:
        raise RuntimeError(f"ollama create failed: {(r.stderr or r.stdout)[-400:]}")


def rate(host, model, job):
    """jobbot-mini's full answer for one job: {score, verdict, shortlist_chance, summary}."""
    r = requests.post(f"{host}/api/chat", timeout=120, json={
        "model": model, "stream": False, "format": MINI_SCHEMA,
        "options": {"temperature": 0, "num_ctx": 2048, "num_predict": 300},
        "messages": [{"role": "system", "content": MINI_SYSTEM}, {"role": "user", "content": mini_user(job)}]})
    r.raise_for_status()
    return json.loads(r.json()["message"]["content"])


def evaluate(host, model, rows):
    """Compare jobbot-mini with the big model on jobs it was not trained on."""
    errs, cerrs, agree, valid = [], [], 0, 0
    for r in rows:
        try:
            got = rate(host, model, r)
            errs.append(abs(int(got["score"]) - int(r["score"])))
            cerrs.append(abs(int(got.get("shortlist_chance", 0)) - int(r.get("shortlist_chance") or 0)))
            agree += str(got.get("verdict", "")).strip().lower() == str(r.get("verdict") or "").strip().lower()
            valid += 1
        except (requests.RequestException, ValueError, KeyError, TypeError):
            pass
    n = len(rows) or 1
    mean = lambda v: round(sum(v) / len(v), 1) if v else None
    return {"tested": len(rows), "valid_pct": round(100 * valid / n), "score_mae": mean(errs),
            "chance_mae": mean(cerrs), "verdict_acc": round(100 * agree / n)}


def prescreen(host, model, job):
    """Fast fit score from jobbot-mini (used only if you switched pre-screening on)."""
    return max(0, min(100, int(rate(host, model, job)["score"])))


if __name__ == "__main__":
    # The server runs training in its own process (python trainer.py train <host> <epochs>), so the
    # ~1 GB of PyTorch is freed as soon as training ends. Stop: create data/mini_model/STOP.
    import sys
    if len(sys.argv) >= 4 and sys.argv[1] == "train":
        for _s in (sys.stdout, sys.stderr):
            try:
                _s.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
            except (AttributeError, ValueError):
                pass
        STOP_FILE.unlink(missing_ok=True)
        try:
            train(sys.argv[2], lambda m: print(m, flush=True), FileStop(), int(sys.argv[3]))
        except InterruptedError:
            print("■ Stopped by you", flush=True)
            sys.exit(2)
        except Exception as e:  # noqa: BLE001
            print(f"✖ Error: {e}", flush=True)
            sys.exit(1)
        finally:
            STOP_FILE.unlink(missing_ok=True)
    else:
        print("usage: python trainer.py train <ollama host> <epochs>")
