"""Minimal client for a local Ollama server (http://localhost:11434).

Every call is recorded in MySQL (table llm_calls): what was asked, what the model answered, how
many tokens and how long it took, and which background task asked. See it in the app: Live ->
a task -> AI calls, or More -> AI calls.
"""
import json
import re
import time

import requests

THINK_RE = re.compile(r"^.*?</think>\s*", re.S)  # reasoning some models print before answering
KEEP = 60000                                     # characters of prompt/answer kept per call
# Longest answer a background call may write. Real answers are short (llm_calls, Dec 2026: analyse job <= 773
# tokens, tailor resume <= 1,030), but the small model sometimes repeats one sentence until Ollama's own limit
# (61,440 tokens = ~38 min of GPU): 17 of 61 job analyses did, 16 GPU-hours, and StockBot's chat timed out
# waiting behind them. A cut-off JSON answer fails to parse and ask_json() retries. Override with options.
MAX_OUTPUT_TOKENS = 3072


class OllamaError(RuntimeError):
    pass


def _stop_check():
    """The running background task's check(): raises when you cancel it (None outside workers)."""
    try:
        import jobqueue
        return getattr(jobqueue.current, "check", None)
    except Exception:  # noqa: BLE001
        return None


def _record(model, messages, answer, data, seconds, error, purpose):
    """Store the call. Never raises: recording must not break the work."""
    try:
        import db
        if not db.configured():
            return
        try:
            import jobqueue
            cur = jobqueue.current
            task_id, run_id, label = (getattr(cur, "task_id", None), getattr(cur, "run_id", None),
                                      getattr(cur, "label", None))
        except Exception:  # noqa: BLE001
            task_id = run_id = label = None
        if error is not None and not str(error):
            error = type(error).__name__                  # e.g. Cancelled (you cancelled the task)
        system = "\n\n".join(m["content"] for m in messages if m.get("role") == "system")
        prompt = "\n\n".join(f"[{m['role']}] {m['content']}" if len(messages) > 2 else m["content"]
                             for m in messages if m.get("role") != "system")
        ev_n, ev_d = data.get("eval_count"), data.get("eval_duration")
        cid = db.llm_call_add(task_id=task_id, run_id=run_id,
                        purpose=(purpose or label or "AI call")[:120], model=model,
                        prompt_tokens=data.get("prompt_eval_count"), output_tokens=ev_n,
                        seconds=round(seconds, 2),
                        tok_s=round(ev_n / (ev_d / 1e9), 1) if ev_n and ev_d else None,
                        system_text=system[:KEEP], prompt_text=prompt[:KEEP],
                        response_text=(answer or "")[:KEEP], error=(error or None) and str(error)[:2000])
        if task_id:
            jobqueue.emit("ai", f"AI · {purpose or 'call'}: {data.get('prompt_eval_count') or '?'} tokens in, "
                                f"{ev_n or '?'} out, {seconds:.0f}s" + (f" · ERROR {error}" if error else ""),
                          task=task_id, pool="ai", run=run_id, call=cid)
    except Exception:  # noqa: BLE001
        pass


class OllamaClient:
    def __init__(self, host="http://localhost:11434", model="qwen2.5:7b",
                 num_ctx=8192, temperature=0.3, timeout=900, think=None, options=None):
        self.host = host.rstrip("/")
        self.model = model
        self.num_ctx = num_ctx
        self.temperature = temperature
        self.timeout = timeout
        self.think = think
        self.options = dict(options or {})        # e.g. {"num_gpu": 99}: keep every layer on the GPU

    # ---------- server info ----------
    def list_models(self):
        r = requests.get(f"{self.host}/api/tags", timeout=10)
        r.raise_for_status()
        return [m["name"] for m in r.json().get("models", [])]

    def check(self):
        """Raise a helpful error if the server is down or the model is missing."""
        try:
            models = self.list_models()
        except requests.RequestException as e:
            raise OllamaError(
                f"Cannot reach Ollama at {self.host}. Start the Ollama app "
                f"(or run 'ollama serve'). Details: {e}")
        if self.model not in models and f"{self.model}:latest" not in models:
            raise OllamaError(
                f"Model '{self.model}' is not installed. Installed: {models}. "
                f"Run: ollama pull {self.model}")
        return models

    # ---------- generation ----------
    def _post(self, payload):
        try:
            return requests.post(f"{self.host}/api/chat", json=payload, timeout=self.timeout, stream=True)
        except requests.RequestException as e:
            raise OllamaError(f"Request to Ollama failed: {e}")

    def chat(self, messages, fmt=None, temperature=None, purpose=None):
        """messages: [{'role': 'system'|'user'|'assistant', 'content': str}]
        fmt: None, 'json', or a JSON-schema dict (structured output).
        The answer is streamed so that a background task you cancel stops within half a second:
        closing the connection makes Ollama stop generating and frees the GPU for the next task."""
        payload = {
            "model": self.model,
            "messages": messages,
            "stream": True,
            "options": {
                "num_ctx": self.num_ctx,
                "temperature": self.temperature if temperature is None else temperature,
                "num_predict": MAX_OUTPUT_TOKENS,
                **self.options,
            },
        }
        if fmt is not None:
            payload["format"] = fmt
        if self.think is not None:
            payload["think"] = self.think
        stop_check = _stop_check()                         # set while a background task is running
        t0, data, parts, err = time.time(), {}, [], None
        try:
            r = self._post(payload)
            if r.status_code != 200 and "num_gpu" in payload["options"] and \
                    re.search(r"out of memory|cuda|cudaMalloc|unable to allocate", r.text, re.I):
                # the GPU is busy with something else: let Ollama split the model between GPU and CPU
                r.close()
                payload["options"].pop("num_gpu")
                r = self._post(payload)
            if r.status_code != 200:
                raise OllamaError(f"Ollama returned {r.status_code}: {r.text[:500]}")
            last_check = time.time()
            with r:
                for line in r.iter_lines():
                    if not line:
                        continue
                    chunk = json.loads(line)
                    if chunk.get("error"):
                        raise OllamaError(chunk["error"])
                    parts.append(chunk.get("message", {}).get("content", ""))
                    if chunk.get("done"):
                        data = chunk
                        break
                    if stop_check and time.time() - last_check > 0.5:
                        last_check = time.time()
                        stop_check()                       # raises if you cancelled the task
            if not data:
                raise OllamaError("Ollama closed the connection before the answer was complete")
            return THINK_RE.sub("", "".join(parts), count=1).strip()
        except requests.RequestException as e:
            err = OllamaError(f"Request to Ollama failed: {e}")
            raise err from e
        except BaseException as e:
            err = e
            raise
        finally:
            _record(self.model, messages, "".join(parts), data, time.time() - t0, err, purpose)

    def stream_chat(self, messages, model=None):
        """Yield text chunks as the model generates them (for the chat terminal)."""
        model = model or self.model
        payload = {"model": model, "messages": messages, "stream": True,
                   "options": {"num_ctx": self.num_ctx, "temperature": 0.7, **self.options}}
        t0, text, last, err = time.time(), [], {}, None
        try:
            with requests.post(f"{self.host}/api/chat", json=payload, stream=True,
                               timeout=self.timeout) as r:
                if r.status_code != 200:
                    raise OllamaError(f"Ollama returned {r.status_code}: {r.text[:300]}")
                for line in r.iter_lines():
                    if not line:
                        continue
                    data = json.loads(line)
                    if data.get("error"):
                        raise OllamaError(data["error"])
                    chunk = data.get("message", {}).get("content", "")
                    if chunk:
                        text.append(chunk)
                        yield chunk
                    if data.get("done"):
                        last = data
                        break
        except Exception as e:  # noqa: BLE001
            err = e
            raise
        finally:
            _record(model, messages, "".join(text), last, time.time() - t0, err, "AI terminal (you)")

    def ask(self, system, user, temperature=None, purpose=None):
        return self.chat([{"role": "system", "content": system},
                          {"role": "user", "content": user}], temperature=temperature, purpose=purpose)

    def ask_json(self, system, user, schema=None, retries=2, purpose=None):
        """Ask for JSON (optionally matching a schema) and return a dict."""
        last = ""
        for attempt in range(retries + 1):
            last = self.chat([{"role": "system", "content": system},
                              {"role": "user", "content": user}],
                             # at temperature 0 a retry repeats the same loop word for word: vary it a little
                             fmt=schema or "json", temperature=0 if not attempt else 0.4,
                             purpose=purpose if not attempt else f"{purpose or 'JSON'} (retry {attempt})")
            start, end = last.find("{"), last.rfind("}")  # ignore ```json fences / stray text
            try:
                data = json.loads(last[start:end + 1] if start != -1 else last)
            except json.JSONDecodeError:
                continue
            if isinstance(data, dict) and not (schema and "error" in data and len(data) == 1):
                return data
        raise OllamaError(f"Model did not return valid JSON: {last[:300]}")
