#!/usr/bin/env python3
"""JobBot from Termux: control your laptop and work on the project from the phone's terminal.

Setup in Termux (once):
    pkg install python
    curl -o ~/jobbot.py <copy this file to the phone, e.g. via the Code tab's download, or git clone>
    python ~/jobbot.py login http://100.84.239.121:8000 YOUR_TOKEN

Commands:
    status                      laptop, Ollama, MySQL, counts
    run                         start a job search on the laptop
    stop                        stop the running task
    log                         follow the running task's log
    jobs [status]               list jobs (scored, ready, applying, applied, ...)
    chat [model]                talk to your Ollama model (Ctrl+C or /exit to leave)
    sh <command>                run a command on the laptop, in the project folder
    ls [folder]                 list project files
    pull <file> [local]         download a project file to the phone
    push <local> [file]         upload a phone file into the project
    edit <file>                 pull, open in $EDITOR (nano), push back if changed
Uses only the Python standard library.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

CONF = os.path.expanduser("~/.jobbot.json")


def conf():
    if not os.path.exists(CONF):
        sys.exit("Run first: python jobbot.py login <laptop-url> <token>")
    return json.load(open(CONF))


def call(path, body=None, method=None, raw=False):
    c = conf()
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(c["url"].rstrip("/") + "/api" + path, data=data, method=method or ("POST" if data else "GET"),
                                 headers={"Authorization": "Bearer " + c["token"], "Content-Type": "application/json"})
    try:
        r = urllib.request.urlopen(req, timeout=900)
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read()).get("detail")
        except Exception:  # noqa: BLE001
            msg = e.reason
        sys.exit(f"Error {e.code}: {msg}")
    except urllib.error.URLError as e:
        sys.exit(f"Can't reach the laptop ({e.reason}). Is Tailscale on and the server running?")
    return r if raw else json.loads(r.read() or b"null")


def follow(since=0):
    while True:
        t = call(f"/task?since={since}")
        for line in t["lines"]:
            print(line)
        since = t["total"]
        if t["state"] != "running":
            return
        time.sleep(2)


def chat(model=None):
    st = call("/status")
    model = model or st["model"]
    print(f"chat with {model} on your laptop. /exit to leave, /clear to reset.")
    msgs = []
    while True:
        try:
            text = input("\033[94myou ›\033[0m ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if text in ("/exit", "/quit"):
            return
        if text == "/clear":
            msgs = []
            continue
        if not text:
            continue
        msgs.append({"role": "user", "content": text})
        r = call("/chat", {"messages": msgs, "model": model}, raw=True)
        reply = ""
        sys.stdout.write("ai  › ")
        while True:
            chunk = r.read1(512) if hasattr(r, "read1") else r.read(64)
            if not chunk:
                break
            s = chunk.decode("utf-8", errors="replace")
            reply += s
            sys.stdout.write(s)
            sys.stdout.flush()
        print()
        msgs.append({"role": "assistant", "content": reply})


def sh(cmd):
    jid = call("/ide/exec", {"cmd": cmd, "shell": "powershell"})["id"]
    since = 0
    try:
        while True:
            r = call(f"/ide/exec/{jid}?since={since}")
            sys.stdout.write(r["out"])
            sys.stdout.flush()
            since = r["total"]
            if r["done"]:
                print(f"\n[exit {r['code']}]")
                return r["code"]
            time.sleep(0.7)
    except KeyboardInterrupt:
        call(f"/ide/exec/{jid}/kill", {})
        print("\n[stopped]")


def main():
    a = sys.argv[1:]
    if not a or a[0] in ("-h", "--help", "help"):
        print(__doc__)
        return
    cmd, args = a[0], a[1:]
    if cmd == "login":
        if len(args) != 2:
            sys.exit("login <laptop-url> <token>")
        json.dump({"url": args[0], "token": args[1]}, open(CONF, "w"))
        os.chmod(CONF, 0o600)
        print("Saved.", call("/status")["server_time"])
    elif cmd == "status":
        s = call("/status")
        print(f"Ollama: {'ok' if s['ollama_ok'] else 'OFF'} ({s['model']}) · MySQL: {s.get('db')} · task: {s['task'].get('label', '-')} [{s['task']['state']}]")
        print("Jobs:", s.get("counts"), "· needs you:", s.get("needs_you"), "· applied today:", s.get("applied_today"))
    elif cmd == "run":
        call("/run", {})
        follow()
    elif cmd == "stop":
        print(call("/stop", {})["message"])
    elif cmd == "log":
        follow()
    elif cmd == "jobs":
        for j in call(f"/jobs?status={args[0] if args else 'scored'}"):
            app = f" [{j['app']['state']}]" if j.get("app") else ""
            print(f"{str(j['score'] or '-'):>3} {str(j['shortlist_chance'] or '-'):>3}%  {j['title'][:38]:38} {j['company'][:20]}{app}")
    elif cmd == "chat":
        chat(args[0] if args else None)
    elif cmd == "sh":
        sys.exit(sh(" ".join(args)) or 0)
    elif cmd == "ls":
        for i in call("/ide/tree?path=" + urllib.parse.quote(args[0] if args else ""))["items"]:
            print(("📁 " if i["dir"] else "   ") + i["path"])
    elif cmd == "pull":
        f = call("/ide/file?path=" + urllib.parse.quote(args[0]))
        out = args[1] if len(args) > 1 else os.path.basename(args[0])
        open(out, "w", encoding="utf-8", newline="").write(f["text"])
        print(f"saved {out}")
    elif cmd == "push":
        dest = args[1] if len(args) > 1 else os.path.basename(args[0])
        call("/ide/file", {"path": dest, "text": open(args[0], encoding="utf-8").read()}, method="PUT")
        print(f"uploaded to {dest}")
    elif cmd == "edit":
        f = call("/ide/file?path=" + urllib.parse.quote(args[0]))
        tmp = os.path.join(tempfile.gettempdir(), os.path.basename(args[0]))
        open(tmp, "w", encoding="utf-8", newline="").write(f["text"])
        subprocess.call([os.environ.get("EDITOR", "nano"), tmp])
        new = open(tmp, encoding="utf-8").read()
        if new != f["text"]:
            call("/ide/file", {"path": args[0], "text": new}, method="PUT")
            print("saved on the laptop")
        else:
            print("no changes")
    else:
        sys.exit(f"unknown command: {cmd}. Try: python jobbot.py help")


if __name__ == "__main__":
    main()
