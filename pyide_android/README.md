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
| Files | Save / open / new / rename / delete / import / share `.py` files. Autosaves on Run and when you leave the app |
| Lessons | `01_python_basics.py`, `02_numpy_arrays.py`, `03_ml_intro.py` |

Scripts run with their folder as the working directory, so `open("data.csv")` /
`pd.read_csv("data.csv")` work for files you create there.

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
        ├── python/completer.py   ← jedi code suggestions (+ fallback)
        ├── assets/starters/      ← the 3 lesson files
        └── java/com/pypocket/ide/
            ├── MainActivity.kt   ← screen layout, top bar, dialogs
            ├── IdeViewModel.kt   ← all state: editor, undo, run, files, suggestions
            ├── PythonEngine.kt   ← Kotlin ↔ Python bridge, console buffer
            ├── ScriptRepository.kt
            └── ui/ CodeEditor, PythonHighlighter, EditorLogic, Toolbars, OutputPanel, FileDialogs, Theme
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
- Code suggestions come from static analysis (jedi). They're very good for
  libraries and your own definitions, but can't know values that only exist at runtime.
