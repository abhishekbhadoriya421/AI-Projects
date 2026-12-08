"""
Offline code suggestions for the PyPocket editor.

Uses jedi (pure Python, bundled in the APK) running in-process: Android has no
separate `python` executable for jedi to spawn. Falls back to keywords, builtins
and names found in the file if jedi is unavailable or errors.

Kotlin calls:
    complete(code, line, col) -> {"items": [...], "signature": str|None, "param": int}
      line is 1-based, col is 0-based (jedi's convention).
      Each item: {"name": shown text, "insert": text that replaces the word
      being typed, "type": "function"|"module"|"class"|"keyword"|...}
"""

import builtins
import keyword
import os
import re

MAX_ITEMS = 40
_IDENT_BEFORE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*$")
_IDENT_ALL = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}")

_jedi = None
_env = None
_jedi_failed = False


def _load_jedi():
    global _jedi, _env, _jedi_failed
    if _jedi is not None or _jedi_failed:
        return _jedi
    try:
        import jedi
        from jedi.api.environment import InterpreterEnvironment

        jedi.settings.cache_directory = os.path.join(
            os.environ.get("HOME", "."), ".cache", "jedi"
        )
        jedi.settings.add_bracket_after_function = False
        _env = InterpreterEnvironment()
        _jedi = jedi
    except Exception:
        _jedi_failed = True
    return _jedi


def warmup():
    """Pay jedi's one-time grammar/stub loading cost in the background."""
    complete("import numpy as np\nnp.ar", 2, 5)
    complete("import pandas as pd\npd.Da", 2, 5)
    complete("pri", 1, 3)


def _current_prefix(code, line, col):
    lines = code.split("\n")
    if 1 <= line <= len(lines):
        m = _IDENT_BEFORE.search(lines[line - 1][:col])
        if m:
            return m.group(0)
    return ""


def _fallback(code, prefix):
    if not prefix:
        return []
    seen = set()
    items = []
    pool = (
        [(k, "keyword") for k in keyword.kwlist]
        + [(b, "builtin") for b in dir(builtins) if not b.startswith("_")]
        + [(w, "name") for w in _IDENT_ALL.findall(code)]
    )
    for name, kind in pool:
        if name.startswith(prefix) and name != prefix and name not in seen:
            seen.add(name)
            items.append({"name": name, "insert": name, "type": kind})
    items.sort(key=lambda it: (len(it["name"]), it["name"]))
    return items[:MAX_ITEMS]


def complete(code, line, col):
    prefix = _current_prefix(code, line, col)
    items = []
    signature = None
    param = -1

    jedi = _load_jedi()
    if jedi is not None:
        try:
            script = jedi.Script(code, path="main.py", environment=_env)
            show_private = prefix.startswith("_")
            for c in script.complete(line, col):
                name = c.name_with_symbols
                if not show_private and name.startswith("_"):
                    continue
                items.append({"name": name, "insert": name, "type": c.type})
                if len(items) >= MAX_ITEMS:
                    break
            sigs = script.get_signatures(line, col)
            if sigs:
                signature = sigs[0].to_string()
                param = sigs[0].index if sigs[0].index is not None else -1
        except Exception:
            items = []

    if not items:
        items = _fallback(code, prefix)

    # Right after "(" or "," (no word typed yet) only keyword-argument names are
    # useful; listing every name in scope would just be noise.
    lines = code.split("\n")
    before = lines[line - 1][:col] if 1 <= line <= len(lines) else ""
    if not prefix and not before.endswith("."):
        items = [it for it in items if it["type"] == "param"]

    # Don't suggest exactly what's already typed.
    items = [it for it in items if it["insert"] != prefix]
    return {"items": items, "signature": signature, "param": param, "prefix": prefix}
