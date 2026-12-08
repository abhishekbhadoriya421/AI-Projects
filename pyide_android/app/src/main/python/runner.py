"""
PyPocket execution bridge.

Kotlin calls into this module through Chaquopy:

    warmup()                         -> pre-imports numpy/pandas/matplotlib once
    run_code(code, stdin, cwd, sink) -> runs a script, returns a result dict
    stop()                           -> raises KeyboardInterrupt in the running script

`sink` is a Kotlin object with a `write(text: String, isError: Boolean)` method.
Output is streamed to it line by line, so long-running scripts (model training
loops, etc.) show progress live instead of all at the end.
"""

import builtins
import ctypes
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


def _error_line_from_tb(tb):
    line = None
    while tb is not None:
        if tb.tb_frame.f_code.co_filename == SCRIPT_NAME:
            line = tb.tb_lineno
        tb = tb.tb_next
    return line


def run_code(code, stdin_text, cwd, sink):
    """Execute `code` as if it were a fresh `python main.py` run.

    Returns a dict:
        ok         -> bool, False if an uncaught exception happened
        error_line -> int | None, last line of main.py in the traceback
        images     -> list[bytes], PNG plots produced during the run
        elapsed    -> float seconds
    """
    global _run_thread_id
    with _lock:  # one script at a time
        _images.clear()
        _saved_fig_ids.clear()

        out = _SinkStream(sink, False)
        err = _SinkStream(sink, True)
        old_out, old_err, old_in = sys.stdout, sys.stderr, sys.stdin
        old_input = builtins.input
        old_cwd = os.getcwd()
        old_argv = sys.argv
        stdin = io.StringIO(stdin_text or "")

        def _input(prompt=""):
            # Echo the prompt and the consumed value, like a real terminal would.
            out.write(str(prompt))
            line = stdin.readline()
            if not line:
                out.flush()
                raise EOFError(
                    "input() ran out of data. Type your input lines in the "
                    "'Program input' box on the Output tab, one per line."
                )
            line = line.rstrip("\n")
            out.write(line + "\n")
            return line

        # Make tracebacks show the offending source line.
        lines = code.splitlines(True)
        linecache.cache[SCRIPT_NAME] = (len(code), None, lines, SCRIPT_NAME)

        ok = True
        error_line = None
        t0 = time.time()
        sys.stdout, sys.stderr, sys.stdin = out, err, stdin
        builtins.input = _input
        sys.argv = [SCRIPT_NAME]
        _run_thread_id = threading.get_ident()
        try:
            if cwd:
                os.makedirs(cwd, exist_ok=True)
                os.chdir(cwd)
            if "matplotlib" in code or "matplotlib" in sys.modules:
                _patch_matplotlib()
            _configure_pandas()

            compiled = compile(code, SCRIPT_NAME, "exec")
            namespace = {"__name__": "__main__", "__file__": SCRIPT_NAME,
                         "__builtins__": builtins}
            exec(compiled, namespace)
        except SystemExit as e:
            if e.code not in (None, 0):
                err.write("SystemExit: %s\n" % (e.code,))
        except KeyboardInterrupt:
            ok = False
            err.write("\n■ Stopped by user\n")
        except SyntaxError as e:
            ok = False
            error_line = e.lineno
            traceback.print_exception(type(e), e, None, file=err)
        except BaseException as e:
            ok = False
            # Drop our own exec() frame so the traceback starts at the user's code.
            tb = e.__traceback__.tb_next if e.__traceback__ else None
            error_line = _error_line_from_tb(tb)
            traceback.print_exception(type(e), e, tb, file=err)
        finally:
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
