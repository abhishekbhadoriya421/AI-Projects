"""
PyPocket language features (the "Python extension" of the editor).

Everything runs offline, in-process, on the editor's single completion thread
(jedi isn't thread-safe). Kotlin calls these with the editor text, the file's
absolute path and the workspace root, so jedi can see the other files of the
project (go to definition / references / rename across files).

    doc(code, line, col, path, root)              -> str | None   hover-style docs
    completion_doc(code, line, col, path, root, name) -> str | None
    goto(code, line, col, path, root)             -> list[dict]
    references(code, line, col, path, root)       -> list[dict]
    rename(code, line, col, path, root, new_name) -> dict
    outline(code, path, root)                     -> list[dict]
    diagnostics(code, path)                       -> list[dict]   (pyflakes + syntax)
    format_code(code)                             -> str | None   (autopep8)

line is 1-based, col is 0-based (jedi's convention) everywhere.
"""

import ast
import os

import completer

_projects = {}


def _project(root, path):
    jedi = completer._load_jedi()
    if jedi is None:
        return None
    root = str(root) if root else None
    if not root:
        return None
    extra = []
    if path:
        d = os.path.dirname(str(path))
        if d and d != root:
            extra.append(d)
    key = (root, tuple(extra))
    p = _projects.get(key)
    if p is None:
        try:
            p = jedi.Project(root, added_sys_path=extra, smart_sys_path=True)
        except Exception:
            p = None
        _projects[key] = p
    return p


def _script(code, path, root):
    jedi = completer._load_jedi()
    if jedi is None:
        return None
    kwargs = {"environment": completer._env}
    proj = _project(root, path)
    if proj is not None:
        kwargs["project"] = proj
    return jedi.Script(code, path=str(path) if path else "main.py", **kwargs)


def _clamp(code, line, col):
    lines = code.split("\n")
    line = max(1, min(int(line), len(lines)))
    col = max(0, min(int(col), len(lines[line - 1])))
    return line, col


def _describe(name):
    """Signature + docstring of a jedi Name, as plain text."""
    parts = []
    try:
        sigs = name.get_signatures()
    except Exception:
        sigs = []
    header = None
    if sigs:
        header = "\n".join(s.to_string() for s in sigs[:3])
    try:
        doc = name.docstring(raw=True) or ""
    except Exception:
        doc = ""
    kind = getattr(name, "type", "") or ""
    full = getattr(name, "full_name", None) or name.name
    parts.append("%s  (%s)" % (full, kind) if kind else full)
    if header:
        parts.append(header)
    if doc:
        parts.append(doc.strip())
    where = _location(name)
    if where:
        parts.append("Defined in %s" % where)
    return "\n\n".join(parts)


def _location(name):
    try:
        mp = name.module_path
    except Exception:
        mp = None
    if mp is None:
        return None
    ln = getattr(name, "line", None)
    return "%s:%s" % (mp, ln) if ln else str(mp)


def doc(code, line, col, path=None, root=None):
    s = _script(code, path, root)
    if s is None:
        return None
    line, col = _clamp(code, line, col)
    try:
        names = s.infer(line, col) or s.help(line, col) or s.goto(line, col)
    except Exception:
        names = []
    if not names:
        # Inside a call: show the function being called.
        try:
            sigs = s.get_signatures(line, col)
        except Exception:
            sigs = []
        if sigs:
            return sigs[0].to_string() + "\n\n" + (sigs[0].docstring(raw=True) or "")
        return None
    return "\n\n────────\n\n".join(_describe(n) for n in names[:3])


def completion_doc(code, line, col, path, root, name):
    s = _script(code, path, root)
    if s is None:
        return None
    line, col = _clamp(code, line, col)
    try:
        for c in s.complete(line, col):
            if c.name_with_symbols == name or c.name == name:
                return _describe(c)
    except Exception:
        pass
    return None


def _ref_dict(n, code, path):
    mp = n.module_path
    p = str(mp) if mp is not None else str(path)
    text = ""
    try:
        if p == str(path):
            text = code.split("\n")[n.line - 1]
        else:
            with open(p, encoding="utf-8", errors="replace") as f:
                for i, l in enumerate(f, 1):
                    if i == n.line:
                        text = l.rstrip("\n")
                        break
    except Exception:
        pass
    return {
        "path": p,
        "line": n.line or 1,
        "col": n.column or 0,
        "name": n.name,
        "type": n.type or "",
        "text": text.strip(),
        "builtin": bool(getattr(n, "in_builtin_module", lambda: False)()),
    }


def goto(code, line, col, path=None, root=None):
    s = _script(code, path, root)
    if s is None:
        return []
    line, col = _clamp(code, line, col)
    out = []
    try:
        names = s.goto(line, col, follow_imports=True, follow_builtin_imports=True)
        if not names:
            names = s.infer(line, col)
    except Exception:
        names = []
    for n in names[:10]:
        if n.line is None:
            out.append({"path": "", "line": 0, "col": 0, "name": n.name, "type": n.type or "",
                        "text": "", "builtin": True, "doc": _describe(n)})
            continue
        d = _ref_dict(n, code, path)
        d["doc"] = _describe(n)
        out.append(d)
    return out


def references(code, line, col, path=None, root=None):
    s = _script(code, path, root)
    if s is None:
        return []
    line, col = _clamp(code, line, col)
    try:
        refs = s.get_references(line, col, include_builtins=False, scope="project")
    except TypeError:
        refs = s.get_references(line, col, include_builtins=False)
    except Exception:
        refs = []
    out = [_ref_dict(n, code, path) for n in refs if n.line is not None]
    root = str(root) if root else ""
    # Only places you can edit (your project), not library internals.
    if root:
        out = [r for r in out if r["path"] == str(path) or r["path"].startswith(root)]
    out.sort(key=lambda r: (r["path"] != str(path), r["path"], r["line"], r["col"]))
    return out[:500]


def rename(code, line, col, path, root, new_name):
    if not str(new_name).isidentifier():
        return {"error": "'%s' isn't a valid Python name" % new_name}
    s = _script(code, path, root)
    if s is None:
        return {"error": "jedi isn't available"}
    line, col = _clamp(code, line, col)
    try:
        ref = s.rename(line, col, new_name=str(new_name))
        files = {}
        for p, changed in ref.get_changed_files().items():
            files[str(p)] = changed.get_new_code()
    except Exception as e:
        return {"error": "Can't rename here: %s" % e}
    root = str(root) if root else ""
    blocked = [p for p in files if root and p != str(path) and not p.startswith(root)]
    for p in blocked:
        files.pop(p)
    if not files:
        return {"error": "Nothing to rename at the cursor"}
    return {"files": files}


def outline(code, path=None, root=None):
    s = _script(code, path, root)
    out = []
    if s is not None:
        try:
            names = s.get_names(all_scopes=True, definitions=True, references=False)
        except Exception:
            names = []
        for n in names:
            if n.type not in ("class", "function", "statement"):
                continue
            depth = 0
            try:
                p = n.parent()
                while p is not None and p.type != "module":
                    depth += 1
                    p = p.parent()
            except Exception:
                pass
            if n.type == "statement" and depth > 0:
                continue  # only top-level variables, like VS Code's outline
            out.append({"name": n.name, "type": n.type, "line": n.line or 1,
                        "col": n.column or 0, "depth": depth})
        if out:
            return out
    # Fallback without jedi: ast.
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return out

    def walk(node, depth):
        for ch in ast.iter_child_nodes(node):
            if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                out.append({"name": ch.name, "type": "class" if isinstance(ch, ast.ClassDef) else "function",
                            "line": ch.lineno, "col": ch.col_offset, "depth": depth})
                walk(ch, depth + 1)
    walk(tree, 0)
    return out


# --------------------------------------------------------------------------
# Problems (lint)
# --------------------------------------------------------------------------
_ERRORS = {
    "UndefinedName", "UndefinedLocal", "UndefinedExport", "DuplicateArgument",
    "ReturnOutsideFunction", "YieldOutsideFunction", "ContinueOutsideLoop",
    "BreakOutsideLoop", "DefaultExceptNotLast", "TwoStarredExpressions",
    "TooManyExpressionsInStarredAssignment", "PercentFormatInvalidFormat",
    "StringDotFormatInvalidFormat", "ForwardAnnotationSyntaxError",
}


def _word_end(lines, line, col):
    try:
        text = lines[line - 1]
    except IndexError:
        return col + 1
    end = col
    while end < len(text) and (text[end].isalnum() or text[end] == "_"):
        end += 1
    return max(end, col + 1)


def diagnostics(code, path=None):
    filename = str(path) if path else "main.py"
    lines = code.split("\n")
    try:
        tree = compile(code, filename, "exec", ast.PyCF_ONLY_AST)
    except SyntaxError as e:
        ln = e.lineno or 1
        col = max(0, (e.offset or 1) - 1)
        return [{"line": ln, "col": col, "end": _word_end(lines, ln, col),
                 "severity": "error", "message": "SyntaxError: %s" % (e.msg or "invalid syntax"),
                 "code": "syntax"}]
    except Exception as e:  # ValueError for null bytes etc.
        return [{"line": 1, "col": 0, "end": 1, "severity": "error", "message": str(e), "code": "syntax"}]
    out = []
    try:
        from pyflakes import checker
    except Exception:
        return out
    try:
        w = checker.Checker(tree, filename=filename)
        msgs = sorted(w.messages, key=lambda m: (m.lineno, getattr(m, "col", 0)))
    except Exception:
        return out
    for m in msgs[:300]:
        kind = type(m).__name__
        ln = m.lineno or 1
        col = getattr(m, "col", 0) or 0
        try:
            text = m.message % m.message_args
        except Exception:
            text = kind
        out.append({
            "line": ln, "col": col, "end": _word_end(lines, ln, col),
            "severity": "error" if kind in _ERRORS else "warning",
            "message": text, "code": kind,
        })
    return out


def format_code(code):
    """PEP 8 formatting (like VS Code's 'Format Document' with autopep8)."""
    try:
        import autopep8
    except Exception:
        return None
    try:
        return autopep8.fix_code(code, options={"max_line_length": 100})
    except Exception:
        return None
