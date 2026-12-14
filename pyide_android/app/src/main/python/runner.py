"""
PyPocket execution bridge.

Kotlin calls into this module through Chaquopy:

    warmup()                          -> pre-imports numpy/pandas/matplotlib once
    run_code(code, stdin, cwd, sink, filename, argv, reader, root)
                                      -> runs a script, returns a result dict
    repl_push(line, sink, cwd, reader)-> one line of the interactive >>> console
    repl_reset()                      -> forget the console's variables
    stop()                            -> raises KeyboardInterrupt in the running code

`sink` is a Kotlin object with a `write(text: String, isError: Boolean)` method.
`reader` (optional) is a Kotlin object whose `readLine()` blocks until the user
types a line in the terminal and returns it (or None at end of input).
Output is streamed to it line by line, so long-running scripts (model training
loops, etc.) show progress live instead of all at the end.
"""

import builtins
import code as _code_mod
import ctypes
import json
import runpy
import io
import linecache
import os
import sys
import threading
import time
import traceback

# Matplotlib must never try to open a GUI window on Android: force the
# non-interactive Agg renderer before anything imports pyplot.
os.environ["MPLBACKEND"] = "Agg"
# Chaquopy sets HOME to the app's private files dir. Give matplotlib a stable,
# writable cache dir so its font cache is built only once (on first launch).
os.environ.setdefault(
    "MPLCONFIGDIR", os.path.join(os.environ.get("HOME", "."), ".matplotlib")
)

SCRIPT_NAME = "main.py"
MAX_IMAGES = 24
PLOT_DPI = 110

_lock = threading.Lock()
_run_thread_id = None
_images = []            # PNG bytes collected during the current run
_saved_fig_ids = set()  # figures already captured through savefig()
_mpl_patched = False


# --------------------------------------------------------------------------
# Output streaming
# --------------------------------------------------------------------------
class _SinkStream(io.TextIOBase):
    """File-like object that forwards text to the Kotlin sink, one line at a time."""

    def __init__(self, sink, is_error):
        super().__init__()
        self._sink = sink
        self._is_error = is_error
        self._buf = []

    @property
    def encoding(self):
        return "utf-8"

    def writable(self):
        return True

    def isatty(self):
        return False

    def write(self, s):
        if not isinstance(s, str):
            s = str(s)
        if not s:
            return 0
        self._buf.append(s)
        # Flush whenever a line completes, or if a lot of text piled up
        # without a newline (e.g. print(x, end="") in a loop).
        if "\n" in s or sum(len(b) for b in self._buf) > 4096:
            self.flush()
        return len(s)

    def flush(self):
        if self._buf:
            text = "".join(self._buf)
            self._buf = []
            try:
                self._sink.write(text, self._is_error)
            except Exception:
                pass  # never let a UI problem crash the user's script


class _ReaderStream(io.TextIOBase):
    """sys.stdin backed by the terminal: readline() waits for the user to type."""

    def __init__(self, reader, echo):
        super().__init__()
        self._reader = reader
        self._echo = echo

    def readable(self):
        return True

    def isatty(self):
        return True

    def readline(self, size=-1):
        line = self._reader.readLine()
        if line is None:
            return ""
        line = str(line)
        return line + "\n"

    def read(self, size=-1):
        parts = []
        while True:
            line = self.readline()
            if not line:
                break
            parts.append(line)
        return "".join(parts)

    def __iter__(self):
        return self

    def __next__(self):
        line = self.readline()
        if not line:
            raise StopIteration
        return line


def _make_input(out, stdin, live):
    def _input(prompt=""):
        out.write(str(prompt))
        out.flush()
        line = stdin.readline()
        if not line:
            raise EOFError(
                "input() ran out of data." if live else
                "input() ran out of data. Type your input lines in the "
                "'Program input' box on the Output tab, one per line, "
                "or run the file from the Terminal tab to type answers live."
            )
        line = line.rstrip("\n")
        if not live:  # the terminal already shows what the user typed
            out.write(line + "\n")
        return line
    return _input


def _purge_user_modules(roots):
    """Forget modules imported from the workspace so edits are picked up next run."""
    roots = [os.path.abspath(r) + os.sep for r in roots if r]
    for name, mod in list(sys.modules.items()):
        f = getattr(mod, "__file__", None) or ""
        if f and any(os.path.abspath(f).startswith(r) for r in roots):
            sys.modules.pop(name, None)


# --------------------------------------------------------------------------
# Debugger (breakpoints, step over / into / out, variables, watch)
# --------------------------------------------------------------------------
class _StopDebugging(BaseException):
    pass


def _short_repr(v, limit=300):
    try:
        r = repr(v)
    except Exception as e:  # pragma: no cover
        r = "<repr failed: %s>" % e
    return r if len(r) <= limit else r[:limit] + "…"


def _type_name(v):
    t = type(v)
    name = t.__name__
    try:
        if hasattr(v, "shape"):
            return "%s %s" % (name, tuple(v.shape))
        if isinstance(v, (list, tuple, dict, set, str)):
            return "%s[%d]" % (name, len(v))
    except Exception:
        pass
    return name


def _variables(frame):
    import types
    out = []
    items = list(frame.f_locals.items())
    if frame.f_code.co_name == "<module>":
        scope = "global"
    else:
        scope = "local"
    for k, v in items:
        if k.startswith("__") or isinstance(v, (types.ModuleType, types.FunctionType, type)) and scope == "global":
            continue
        out.append({"name": k, "type": _type_name(v), "value": _short_repr(v), "scope": scope})
    return out[:200]


class _Debugger:
    """sys.settrace-based debugger. `ctl` is a Kotlin DebugController:
        ctl.paused(file, line, vars_json, stack_json) -> command (blocks)
        ctl.evalResult(text)
    Commands: continue, over, into, out, stop, eval:<expression>."""

    def __init__(self, ctl, breakpoints, roots):
        self.ctl = ctl
        self.bps = {}
        for b in breakpoints or []:
            f, _, ln = str(b).rpartition(":")
            self.bps.setdefault(os.path.abspath(f), set()).add(int(ln))
        self.roots = [os.path.abspath(r) + os.sep for r in roots if r]
        self.mode = "continue"
        self.base_depth = 0
        self.target_depth = 0

    def _mine(self, filename):
        if not filename or filename.startswith("<"):
            return False
        f = os.path.abspath(filename)
        return any(f.startswith(r) for r in self.roots) or f in self.bps

    def _depth(self, frame):
        d = 0
        while frame is not None:
            d += 1
            frame = frame.f_back
        return d

    def trace(self, frame, event, arg):
        if event != "call":
            return None
        if not self._mine(frame.f_code.co_filename):
            return None  # never trace library code: keeps numpy/pandas fast
        return self.local

    def local(self, frame, event, arg):
        if event == "line":
            f = os.path.abspath(frame.f_code.co_filename)
            hit = frame.f_lineno in self.bps.get(f, ())
            d = self._depth(frame)
            stop = (hit or self.mode == "into"
                    or (self.mode == "over" and d <= self.target_depth)
                    or (self.mode == "out" and d < self.target_depth))
            if stop:
                self.pause(frame, d)
        return self.local

    def request_pause(self):
        self.mode = "into"

    def pause(self, frame, depth):
        stack = []
        fr = frame
        while fr is not None:
            if self._mine(fr.f_code.co_filename):
                stack.append({"file": os.path.abspath(fr.f_code.co_filename), "line": fr.f_lineno,
                              "func": fr.f_code.co_name})
            fr = fr.f_back
        variables = _variables(frame)
        if frame.f_code.co_name != "<module>":
            g = [v for v in _variables_globals(frame)]
            variables += g
        while True:
            cmd = self.ctl.paused(os.path.abspath(frame.f_code.co_filename), frame.f_lineno,
                                  json.dumps(variables), json.dumps(stack))
            cmd = str(cmd) if cmd is not None else "stop"
            if cmd.startswith("eval:"):
                expr = cmd[5:]
                try:
                    try:
                        res = _short_repr(eval(expr, frame.f_globals, frame.f_locals), 2000)
                    except SyntaxError:
                        exec(expr, frame.f_globals, frame.f_locals)
                        res = "(done)"
                except BaseException as e:
                    res = "%s: %s" % (type(e).__name__, e)
                self.ctl.evalResult(res)
                variables = _variables(frame)
                continue
            break
        if cmd == "stop":
            raise _StopDebugging()
        self.mode = cmd if cmd in ("over", "into", "out") else "continue"
        self.target_depth = depth


def _variables_globals(frame):
    import types
    out = []
    for k, v in list(frame.f_globals.items()):
        if k.startswith("__") or isinstance(v, (types.ModuleType, types.FunctionType, type)):
            continue
        out.append({"name": k, "type": _type_name(v), "value": _short_repr(v), "scope": "global"})
    return out[:100]


_debugger = None


def _breakpointhook(*args, **kwargs):
    """breakpoint() in your code pauses the debugger (when debugging)."""
    if _debugger is not None:
        _debugger.request_pause()


# --------------------------------------------------------------------------
# Matplotlib capture
# --------------------------------------------------------------------------
def _fig_to_png(fig):
    buf = io.BytesIO()
    # Call the *original* savefig so our own capture does not recurse.
    _ORIGINAL_SAVEFIG[0](fig, buf, format="png", dpi=PLOT_DPI, bbox_inches="tight")
    return buf.getvalue()


_ORIGINAL_SAVEFIG = [None]


def _capture(fig):
    if len(_images) >= MAX_IMAGES:
        return
    try:
        _images.append(_fig_to_png(fig))
    except Exception as e:  # pragma: no cover - rendering edge cases
        sys.stderr.write("[PyPocket] could not render figure: %s\n" % e)


def _patch_matplotlib():
    """Make plt.show() and savefig() also send the figure to the app."""
    global _mpl_patched
    if _mpl_patched:
        return
    import matplotlib

    matplotlib.use("Agg", force=True)
    import matplotlib.pyplot as plt
    from matplotlib.figure import Figure

    _ORIGINAL_SAVEFIG[0] = Figure.savefig

    def savefig(self, fname, *args, **kwargs):
        result = _ORIGINAL_SAVEFIG[0](self, fname, *args, **kwargs)
        if _run_thread_id is not None and id(self) not in _saved_fig_ids:
            _saved_fig_ids.add(id(self))
            _capture(self)
        return result

    def show(*args, **kwargs):
        # Like a real non-interactive show(): render every open figure,
        # then close them so the next plot starts on a clean canvas.
        for num in plt.get_fignums():
            fig = plt.figure(num)
            if id(fig) not in _saved_fig_ids:
                _capture(fig)
        plt.close("all")
        _saved_fig_ids.clear()

    Figure.savefig = savefig
    plt.show = show
    _mpl_patched = True


def _flush_leftover_figures():
    """Figures created but never shown/saved are still displayed after the run."""
    if not _mpl_patched or "matplotlib.pyplot" not in sys.modules:
        return
    import matplotlib.pyplot as plt

    for num in plt.get_fignums():
        fig = plt.figure(num)
        if id(fig) not in _saved_fig_ids:
            _capture(fig)
    plt.close("all")
    _saved_fig_ids.clear()


def _configure_pandas():
    """The console scrolls sideways, so show whole tables instead of '...' columns."""
    if "pandas" not in sys.modules:
        return
    try:
        import pandas as pd

        pd.set_option("display.width", 200)
        pd.set_option("display.max_columns", 30)
    except Exception:
        pass


# --------------------------------------------------------------------------
# Public API
# --------------------------------------------------------------------------
def warmup():
    """Import the heavy libraries once in the background so the first Run is fast."""
    t0 = time.time()
    loaded = []
    for name in ("numpy", "pandas", "matplotlib.pyplot", "sklearn"):
        try:
            __import__(name)
            loaded.append(name.split(".")[0])
        except Exception as e:
            loaded.append("%s (failed: %s)" % (name, e))
    try:
        _patch_matplotlib()
    except Exception:
        pass
    _configure_pandas()
    return "Python %d.%d ready · %s · %.1fs" % (
        sys.version_info[0], sys.version_info[1], ", ".join(loaded), time.time() - t0
    )


def stop():
    """Ask the running script to stop by raising KeyboardInterrupt inside it.

    Takes effect at the next Python bytecode, so a script blocked inside one
    long C call (a big numpy op, time.sleep) stops once that call returns.
    """
    tid = _run_thread_id
    if tid is None:
        return False
    fn = _set_async_exc()
    if fn is None:
        return False
    n = fn(ctypes.c_ulong(tid), ctypes.py_object(KeyboardInterrupt))
    return n == 1


def _set_async_exc():
    # On Android libpython may not be in the global symbol namespace that
    # ctypes.pythonapi searches, so fall back to opening it by name.
    candidates = [lambda: ctypes.pythonapi]
    candidates.append(lambda: ctypes.PyDLL("libpython%d.%d.so" % sys.version_info[:2]))
    for get_lib in candidates:
        try:
            fn = get_lib().PyThreadState_SetAsyncExc
            fn.argtypes = [ctypes.c_ulong, ctypes.py_object]
            fn.restype = ctypes.c_int
            return fn
        except (AttributeError, OSError):
            continue
    return None


def _error_line_from_tb(tb, filename=SCRIPT_NAME):
    line = None
    while tb is not None:
        if tb.tb_frame.f_code.co_filename == filename:
            line = tb.tb_lineno
        tb = tb.tb_next
    return line


def run_code(code, stdin_text, cwd, sink, filename=None, argv=None, reader=None, root=None,
             module=None, debug=None, breakpoints=None):
    """Execute `code` as if it were a fresh `python <filename>` run.

    cwd      -> working directory (the script's own folder); also sys.path[0]
                so `import helpers` finds helpers.py next to the script
    filename -> absolute path of the script (for tracebacks and __file__)
    argv     -> list of extra command-line arguments (sys.argv[1:])
    reader   -> live terminal input, else `stdin_text` is used for input()
    root     -> workspace root, also put on sys.path
    module   -> run this module instead of `code` (python -m module)
    debug    -> Kotlin DebugController: run under the debugger
    breakpoints -> list of "abs_path:line"

    Returns a dict:
        ok         -> bool, False if an uncaught exception happened
        error_line -> int | None, last line of the script in the traceback
        images     -> list[bytes], PNG plots produced during the run
        elapsed    -> float seconds
    """
    global _run_thread_id, _debugger
    filename = str(filename) if filename else SCRIPT_NAME
    with _lock:  # one script at a time
        _images.clear()
        _saved_fig_ids.clear()

        out = _SinkStream(sink, False)
        err = _SinkStream(sink, True)
        old_out, old_err, old_in = sys.stdout, sys.stderr, sys.stdin
        old_input = builtins.input
        old_cwd = os.getcwd()
        old_argv = sys.argv
        old_path = list(sys.path)
        live = reader is not None
        stdin = _ReaderStream(reader, True) if live else io.StringIO(stdin_text or "")

        # Make tracebacks show the offending source line.
        lines = code.splitlines(True)
        linecache.cache[filename] = (len(code), None, lines, filename)

        ok = True
        error_line = None
        t0 = time.time()
        sys.stdout, sys.stderr, sys.stdin = out, err, stdin
        builtins.input = _make_input(out, stdin, live)
        sys.argv = [filename] + [str(a) for a in (list(argv) if argv is not None else [])]
        _run_thread_id = threading.get_ident()
        try:
            if cwd:
                cwd = str(cwd)
                os.makedirs(cwd, exist_ok=True)
                os.chdir(cwd)
                sys.path.insert(0, cwd)
            if root and str(root) != cwd:
                sys.path.insert(1, str(root))
            if "matplotlib" in code or "matplotlib" in sys.modules:
                _patch_matplotlib()
            _configure_pandas()

            if debug is not None:
                _debugger = _Debugger(debug, list(breakpoints or []), [cwd, root])
                sys.breakpointhook = _breakpointhook
                threading.settrace(None)
                sys.settrace(_debugger.trace)
            if module:
                sys.argv = [str(module)] + sys.argv[1:]
                runpy.run_module(str(module), run_name="__main__", alter_sys=True)
            else:
                compiled = compile(code, filename, "exec")
                namespace = {"__name__": "__main__", "__file__": filename,
                             "__builtins__": builtins}
                exec(compiled, namespace)
        except _StopDebugging:
            ok = False
            err.write("\n■ Debugging stopped\n")
        except SystemExit as e:
            if e.code not in (None, 0):
                err.write("SystemExit: %s\n" % (e.code,))
                ok = False
        except KeyboardInterrupt:
            ok = False
            err.write("\n■ Stopped by user\n")
        except SyntaxError as e:
            ok = False
            if e.filename == filename:
                error_line = e.lineno
            traceback.print_exception(type(e), e, None, file=err)
        except BaseException as e:
            ok = False
            # Drop our own exec() frame so the traceback starts at the user's code.
            tb = e.__traceback__.tb_next if e.__traceback__ else None
            error_line = _error_line_from_tb(tb, filename)
            traceback.print_exception(type(e), e, tb, file=err)
        finally:
            sys.settrace(None)
            _debugger = None
            sys.breakpointhook = sys.__breakpointhook__
            _run_thread_id = None
            try:
                _flush_leftover_figures()
            except BaseException as e:
                err.write("[PyPocket] plot capture failed: %s\n" % e)
            out.flush()
            err.flush()
            sys.stdout, sys.stderr, sys.stdin = old_out, old_err, old_in
            builtins.input = old_input
            sys.argv = old_argv
            sys.path[:] = old_path
            _purge_user_modules([cwd, root])
            try:
                os.chdir(old_cwd)
            except OSError:
                pass

        return {
            "ok": ok,
            "error_line": error_line,
            "images": list(_images),
            "elapsed": time.time() - t0,
        }


# --------------------------------------------------------------------------
# Interactive console (">>>" in the Terminal tab)
# --------------------------------------------------------------------------
_repl = None


def repl_reset():
    global _repl
    _repl = None


def repl_push(line, sink, cwd=None, reader=None):
    """Feed one line to the console. Returns True if more lines are needed
    (e.g. after `def f():`). Plots made here are returned as PNG bytes via
    repl_images()."""
    global _repl, _run_thread_id
    with _lock:
        if _repl is None:
            _repl = _code_mod.InteractiveConsole({"__name__": "__console__"})
        _images.clear()
        out = _SinkStream(sink, False)
        err = _SinkStream(sink, True)
        old_out, old_err, old_in = sys.stdout, sys.stderr, sys.stdin
        old_input = builtins.input
        old_cwd = os.getcwd()
        stdin = _ReaderStream(reader, True) if reader is not None else io.StringIO("")
        sys.stdout, sys.stderr, sys.stdin = out, err, stdin
        builtins.input = _make_input(out, stdin, reader is not None)
        _run_thread_id = threading.get_ident()
        more = False
        try:
            if cwd:
                os.chdir(str(cwd))
                if str(cwd) not in sys.path:
                    sys.path.insert(0, str(cwd))
            if "matplotlib" in str(line) or "matplotlib" in sys.modules:
                _patch_matplotlib()
            more = _repl.push(str(line))
        except KeyboardInterrupt:
            err.write("\nKeyboardInterrupt\n")
            _repl.resetbuffer()
        except SystemExit:
            _repl = None
            raise
        finally:
            _run_thread_id = None
            out.flush()
            err.flush()
            sys.stdout, sys.stderr, sys.stdin = old_out, old_err, old_in
            builtins.input = old_input
            try:
                os.chdir(old_cwd)
            except OSError:
                pass
        return bool(more)


def repl_exec(code, sink, cwd=None, reader=None):
    """Run a block of code (a selection) in the console's namespace, like
    VS Code's "Run Selection in Python Terminal". Shows the last expression's value."""
    global _repl, _run_thread_id
    with _lock:
        if _repl is None:
            _repl = _code_mod.InteractiveConsole({"__name__": "__console__"})
        _images.clear()
        out = _SinkStream(sink, False)
        err = _SinkStream(sink, True)
        old_out, old_err, old_in = sys.stdout, sys.stderr, sys.stdin
        old_input = builtins.input
        old_cwd = os.getcwd()
        stdin = _ReaderStream(reader, True) if reader is not None else io.StringIO("")
        sys.stdout, sys.stderr, sys.stdin = out, err, stdin
        builtins.input = _make_input(out, stdin, reader is not None)
        _run_thread_id = threading.get_ident()
        try:
            if cwd:
                os.chdir(str(cwd))
                if str(cwd) not in sys.path:
                    sys.path.insert(0, str(cwd))
            if "matplotlib" in str(code) or "matplotlib" in sys.modules:
                _patch_matplotlib()
            import ast as _ast
            src = str(code)
            tree = _ast.parse(src, "<selection>", "exec")
            last = None
            if tree.body and isinstance(tree.body[-1], _ast.Expr):
                last = _ast.Expression(tree.body.pop().value)
            ns = _repl.locals
            exec(compile(tree, "<selection>", "exec"), ns)
            if last is not None:
                v = eval(compile(last, "<selection>", "eval"), ns)
                if v is not None:
                    out.write(repr(v) + "\n")
            _flush_leftover_figures()
        except KeyboardInterrupt:
            err.write("\nKeyboardInterrupt\n")
        except SystemExit:
            pass
        except BaseException as e:
            tb = e.__traceback__.tb_next if e.__traceback__ else None
            traceback.print_exception(type(e), e, tb, file=err)
        finally:
            _run_thread_id = None
            out.flush()
            err.flush()
            sys.stdout, sys.stderr, sys.stdin = old_out, old_err, old_in
            builtins.input = old_input
            try:
                os.chdir(old_cwd)
            except OSError:
                pass


def repl_images():
    """PNG bytes of figures shown by the last console line."""
    imgs = list(_images)
    _images.clear()
    return imgs


def pip_list():
    """Installed packages, like `pip list` (pip itself isn't available on Android)."""
    try:
        from importlib import metadata
        rows = sorted({(d.metadata["Name"] or "?", d.version) for d in metadata.distributions()},
                      key=lambda r: r[0].lower())
    except Exception as e:  # pragma: no cover
        return "could not list packages: %s\n" % e
    width = max([len(n) for n, _ in rows] + [7])
    lines = ["%s %s" % ("Package".ljust(width), "Version"), "%s %s" % ("-" * width, "-------")]
    lines += ["%s %s" % (n.ljust(width), v) for n, v in rows]
    return "\n".join(lines) + "\n"
