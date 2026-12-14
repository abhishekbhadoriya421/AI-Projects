# PyPocket: offline Python IDE for Android

A small Python IDE for your phone. Python 3.10 runs inside the app through
[Chaquopy](https://chaquo.com/chaquopy/), with no server or internet needed, and
comes with the AI/ML basics: **numpy, pandas, scikit-learn, matplotlib, requests**
(plus **jedi** for code suggestions).

Built for arm64-v8a only (Galaxy S26 and every other modern phone).

## Features

| | |
|---|---|
| Editor | Dark theme, Python syntax highlighting, line numbers, auto-indent (Enter after `:` indents, Backspace removes a whole indent level), undo/redo, phone "smart quotes" fixed automatically |
| Code suggestions | Tappable completions above the keyboard (`np.` → numpy functions, `df.` → DataFrame methods, your own variables) plus the function signature with the current argument highlighted. Works offline. Turn off in ⋮ menu |
| Symbol bar | `⇥ : ( ) [ ] { } = " ' # _` plus `← → ⇤ . , + - * / < > ! %` |
| Run / Stop | Runs on a background thread, output streams live; Stop interrupts loops |
| Output | stdout, and stderr in red; tracebacks show your line with a "Go to line" button |
| Plots | `plt.show()` / `plt.savefig()` / leftover figures are shown in-app; tap to zoom |
| `input()` | Type input lines in **Program input** on the Output tab |
| IntelliSense | Project-aware completions (your own modules too), signatures, **snippets** (`def`, `class`, `for`, `try`, `main`, `plot`, `sklearn`, `test`…). Long-press a suggestion for its docs. Ctrl+Space forces suggestions |
| Python tooling | **ⓘ Docs** (hover info), **Go to Definition** (F12, across files), **Find All References** (Shift+F12), **Rename Symbol** (F2, whole project), **Format Document** (autopep8, optional format on save), **Outline / Go to Symbol** (@ in the palette) |
| Problems | Live pyflakes + syntax check as you type: red/yellow underlines, coloured line numbers, Problems tab, ✗/⚠ counts in the status bar |
| Run and Debug | Tap a line number for a breakpoint (or `breakpoint()`), ▶ Start debugging: stops there, Continue / Step Over / Into / Out / Stop, Variables (locals + globals), Call stack, Watch / debug console to evaluate expressions |
| Editing | Auto-closing brackets/quotes, toggle comment, duplicate / move / delete line, indent/outdent selection, Find & Replace (case, whole word, regex), Search in all files, Go to line |
| Command palette | 🔍 or ⚡ key: type to open files, `>` for every command (with its VS Code shortcut), `@` symbols, `:` line, `%` search all files |
| Run selection | Shift+Enter / palette: runs the selected lines in the Python console, keeping variables (like Jupyter) |
| Tests | `pytest` built in: palette → Run Tests, or `pytest` / `python -m pytest` / `python -m unittest` in the Terminal |
| Keyboard | With a Bluetooth keyboard or DeX, VS Code shortcuts work: Ctrl+S, Ctrl+Z/Y, Ctrl+/, Ctrl+F/H, Ctrl+P, Ctrl+Shift+P, F5, F9, F10, F11, F12, F2, Alt+↑/↓, Shift+Alt+F, Ctrl+` … |
| Explorer (☰) | VS Code-style file tree: create **files of any type and folders** (also `a/b.py` in one go), rename, delete, import, run. Tap a folder to open it, ⋮ or long-press for actions |
| Editor tabs | Every opened file gets a tab; tap to switch, × to close. Tabs are remembered. Syntax colours for `.py`, plain text for `.txt/.csv/.json/.md` |
| Terminal tab | Real Android shell in your project folder: `ls`, `cd`, `mkdir`, `cat`, `cp`, `mv`, `rm`, `grep`, `find`… plus `python file.py args` (with live `input()`), `python -c "…"`, `python` (>>> console), `pip list`, `code file.py` (opens in editor). Keys: ^C, ↑ ↓ history, symbols |
| Termux link | ⋮ → **Connect Termux**: run app Python from Termux (`pypocket run train.py`), push/pull files and folders, and/or keep the project in **Internal storage/PyPocket** so Termux edits the very same files |
| Files | Autosaves on Run, on tab switch and when you leave the app |
| Lessons | `lessons/01_python_basics.py`, `02_numpy_arrays.py`, `03_ml_intro.py` |

Scripts run with their own folder as the working directory and on `sys.path`, so
`open("data.csv")`, `pd.read_csv("data.csv")` and `import helpers` (a `helpers.py`
next to the script) all work. Edited modules are re-imported fresh on every run.

## Using it with Termux

**Option 1: shared folder (same files in both apps).** ⋮ → Connect Termux → turn on
*Shared project folder* and allow "All files access". Your files move to
`Internal storage/PyPocket` (old ones are copied). In Termux:

```bash
termux-setup-storage
cd ~/storage/shared/PyPocket     # edit with vim/nano, use git, etc.
```

**Option 2: the `pypocket` command (run code with the app's numpy/pandas/sklearn).**
⋮ → Connect Termux → turn on *Termux connection* → **Copy setup command** and paste
it in Termux. It installs the `pypocket` command and logs in with the token. Then:

```bash
pypocket ls                         # list the app's files
pypocket run lessons/03_ml_intro.py # live output in Termux; plots saved to plots/
pypocket run my_local.py            # a file in Termux: uploaded to termux/ and run
pypocket run quiz.py < answers.txt  # feed input()
pypocket push my_project            # folder Termux → app
pypocket pull my_project            # folder app → Termux
pypocket exec 'import sklearn; print(sklearn.__version__)'
pypocket open notes.py              # open in the app editor
pypocket help
```

The link listens on `127.0.0.1:8765` only (not the network) and needs the token, so
other devices and apps can't use it. A notification shows while it's on; tap
**Turn off** there or in the dialog.

## Project layout

```
pyide_android/
├── settings.gradle.kts, build.gradle.kts, gradle.properties
└── app/
    ├── build.gradle.kts          ← Chaquopy: Python 3.10, arm64-v8a, pip packages
    ├── pypocket-debug.keystore   ← fixed signing key so updates install over old versions
    └── src/main/
        ├── AndroidManifest.xml
        ├── python/runner.py      ← runs code, streams stdout/stderr, captures plots, Stop
        ├── python/completer.py   ← jedi code suggestions + snippets (+ fallback)
        ├── python/langserver.py  ← docs, definition, references, rename, outline, pyflakes, autopep8
        ├── assets/starters/      ← the 3 lesson files
        ├── assets/pypocket_client.sh ← the Termux `pypocket` command (served at /client)
        └── java/com/pypocket/ide/
            ├── MainActivity.kt   ← screen layout, top bar, dialogs
            ├── IdeViewModel.kt   ← all state: editor, undo, run, files, suggestions
            ├── PythonEngine.kt   ← Kotlin ↔ Python bridge, console buffer
            ├── Workspace.kt      ← project folder: tree, files/folders, private or /sdcard/PyPocket
            ├── TerminalSession.kt← Terminal tab: shell commands + built-in python/pip/code
            ├── RemoteServer.kt   ← localhost API used by the Termux `pypocket` command
            ├── ServerService.kt  ← foreground service keeping that link alive
            └── ui/ CodeEditor, Explorer (+ editor tabs), TerminalPanel, ConnectDialog,
                    PythonHighlighter, EditorLogic, Toolbars, OutputPanel, FileDialogs, Theme
```

## Why the library versions are pinned

Chaquopy can only install packages it has prebuilt for Android. Its scikit-learn
build exists **only for Python 3.10**, which fixes everything else:

| Package | Version | Reason |
|---|---|---|
| Python | 3.10 | only version with an Android scikit-learn wheel |
| numpy | 1.23.3 | scipy 1.8.1 (needed by scikit-learn) requires numpy < 1.25 |
| pandas | 2.1.3 | newest Android build |
| scikit-learn | 1.3.2 | newest Android build |
| matplotlib | 3.6.0 | newest Android build for 3.10 |
| pyflakes / autopep8 / pytest | 3.2.0 / 2.3.2 / 8.3.5 | pure Python: Problems, Format Document, tests |

Everything you'll learn in the next year works on these versions.

---

## Step 4: build and install

### Option A (recommended): GitHub Actions builds it, Termux installs it

Building **inside Termux isn't practical**: Chaquopy needs Python **3.10** on the
build machine (Termux ships 3.12+), and the Android build tools (`aapt2`)
Gradle downloads are x86-only. So a free GitHub Actions machine builds the APK
(about 10–15 min) and you use Termux to start the build and install the result.

The workflow is `.github/workflows/build-pyide-apk.yml`. It runs on every push
that changes `pyide_android/`.

**One-time Termux setup**

```bash
pkg update && pkg install git gh
termux-setup-storage          # allow Termux to write to Downloads
gh auth login                 # log in to GitHub (choose HTTPS + browser)
git clone https://github.com/abhishekbhadoriya421/AI-Projects.git
cd AI-Projects
```

**Build and install** (repeat after every change)

```bash
cd ~/AI-Projects
git pull                                        # get latest code
# ...edit files if you like, then:
git add pyide_android && git commit -m "Update PyPocket" && git push

gh run watch                                    # pick the "Build PyPocket APK" run; waits until done
gh run download --name PyPocket-apk --dir ~/storage/downloads/pypocket
termux-open ~/storage/downloads/pypocket/PyPocket-arm64.apk
```

`termux-open` opens Android's installer. The first time, Android asks you to
allow **Termux → Install unknown apps**. Turn it on, go back, and tap **Install**.
(You can also open the APK from **My Files → Downloads → pypocket**.)

> Play Protect may warn that the app is from an unknown developer. That's
> expected for any app you build yourself: choose **More details → Install anyway**.

Without Termux: open the repo's **Actions** tab in your phone browser → latest
"Build PyPocket APK" run → download **PyPocket-apk** (a zip containing the APK).

### Option B: Android Studio on a PC

1. Install [Android Studio](https://developer.android.com/studio) and **Python 3.10**
   (on Windows, make sure `py -3.10` works).
2. *File → Open* → `pyide_android/`. Let Gradle sync (first sync downloads
   ~300 MB of Python packages).
3. Plug in the phone with USB debugging on → ▶ Run. Or *Build → Build APK(s)*,
   which writes `app/build/outputs/apk/debug/app-debug.apk`.

Command line instead: `gradle assembleDebug` (Gradle 8.9+, JDK 17), adding
`-PbuildPython=C:\path\to\python.exe` if Python 3.10 isn't found automatically.

### First launch

The first start takes ~10–20 s while the app unpacks Python and the libraries
(the status line under the file name shows progress). After that it starts in
about a second; the first `import pandas` / plot of each session takes a few seconds.

### Updating

Every build is signed with the same key (`app/pypocket-debug.keystore`), so a new
APK installs **over** the old one and your scripts are kept. Uninstalling the
app deletes your scripts, so use **⋮ → Share / export script** first for anything
you want to keep. (The key is a throwaway debug key, fine for a personal app.
Don't reuse it for a Play Store release.)

## Adding another library later

Add a line in `app/build.gradle.kts` → `chaquopy { pip { install("...") } }`.
Pure-Python packages always work. Packages with C code only work if Chaquopy has
an Android build of them for Python 3.10; check https://chaquo.com/pypi-13.1/.
Big frameworks like TensorFlow/PyTorch aren't available this way.

## Known limits

- **Stop** interrupts at the next Python line. A single long C call
  (`time.sleep(60)`, one huge matrix op) finishes first.
- No `pip install` inside the app. Libraries are fixed at build time.
- The Terminal is a simple line terminal, not a full-screen one: `vim`, `top`
  and other full-screen programs don't work there (use Termux for those).
  Each command runs on its own, so `cd` sticks but `export` doesn't.
- Not included from VS Code: extensions marketplace, git UI, Jupyter notebooks,
  multi-cursor, code folding, minimap. (Use Termux + git with the shared folder.)
- Android's built-in shell tools (toybox) are basic; there's no `git` or `gcc`
  in the app. Use Termux with the shared folder for those.
- Code suggestions come from static analysis (jedi). They're very good for
  libraries and your own definitions, but can't know values that only exist at runtime.
