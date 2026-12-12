"""Open AI Tuition on this laptop at http://localhost:8400 (no Tailscale needed).

Starts the server in the background if it isn't running, then opens the browser
already logged in. Run via open_local.bat (or the "AI Tuition (laptop)" desktop shortcut).
"""
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).parent
sys.path.insert(0, str(ROOT))
import security  # noqa: E402

URL = "http://localhost:8400"


def running():
    try:
        urllib.request.urlopen(URL + "/", timeout=2)
        return True
    except Exception:
        return False


if not running():
    pyw = Path(sys.executable).with_name("pythonw.exe")
    subprocess.Popen([str(pyw if pyw.exists() else sys.executable), str(ROOT / "server.py")], cwd=ROOT,
                     creationflags=0x00000008 | 0x00000200)  # DETACHED_PROCESS | NEW_PROCESS_GROUP
    for _ in range(60):
        time.sleep(1)
        if running():
            break
    else:
        print("AI Tuition did not start. See tuition_bot\\data\\server.log")
        input("Press Enter to close")
        sys.exit(1)

token = security.unprotect((ROOT / "data" / "token.txt").read_text().strip())
webbrowser.open(f"{URL}/#login={token}")
