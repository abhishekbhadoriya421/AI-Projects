"""Minimal client for a local Ollama server (http://localhost:11434)."""
import json
import re

import requests

THINK_RE = re.compile(r"^.*?</think>\s*", re.S)  # reasoning some models print before answering


class OllamaError(RuntimeError):
    pass


class OllamaClient:
    def __init__(self, host="http://localhost:11434", model="qwen2.5:7b",
                 num_ctx=8192, temperature=0.3, timeout=900, think=None):
        self.host = host.rstrip("/")
        self.model = model
        self.num_ctx = num_ctx
        self.temperature = temperature
        self.timeout = timeout
        self.think = think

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
    def chat(self, messages, fmt=None, temperature=None):
        """messages: [{'role': 'system'|'user'|'assistant', 'content': str}]
        fmt: None, 'json', or a JSON-schema dict (structured output)."""
        payload = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "options": {
                "num_ctx": self.num_ctx,
                "temperature": self.temperature if temperature is None else temperature,
            },
        }
        if fmt is not None:
            payload["format"] = fmt
        if self.think is not None:
            payload["think"] = self.think
        try:
            r = requests.post(f"{self.host}/api/chat", json=payload, timeout=self.timeout)
        except requests.RequestException as e:
            raise OllamaError(f"Request to Ollama failed: {e}")
        if r.status_code != 200:
            raise OllamaError(f"Ollama returned {r.status_code}: {r.text[:500]}")
        content = r.json()["message"]["content"]
        return THINK_RE.sub("", content, count=1).strip()

    def stream_chat(self, messages, model=None):
        """Yield text chunks as the model generates them (for the chat terminal)."""
        payload = {"model": model or self.model, "messages": messages, "stream": True,
                   "options": {"num_ctx": self.num_ctx, "temperature": 0.7}}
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
                    yield chunk
                if data.get("done"):
                    break

    def ask(self, system, user, temperature=None):
        return self.chat([{"role": "system", "content": system},
                          {"role": "user", "content": user}], temperature=temperature)

    def ask_json(self, system, user, schema=None, retries=2):
        """Ask for JSON (optionally matching a schema) and return a dict."""
        last = ""
        for _ in range(retries + 1):
            last = self.chat([{"role": "system", "content": system},
                              {"role": "user", "content": user}],
                             fmt=schema or "json", temperature=0)
            start, end = last.find("{"), last.rfind("}")  # ignore ```json fences / stray text
            try:
                data = json.loads(last[start:end + 1] if start != -1 else last)
            except json.JSONDecodeError:
                continue
            if isinstance(data, dict) and not (schema and "error" in data and len(data) == 1):
                return data
        raise OllamaError(f"Model did not return valid JSON: {last[:300]}")
