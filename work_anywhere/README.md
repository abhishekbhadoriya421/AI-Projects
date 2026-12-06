# Work Anywhere: Claude Code from your phone

Claude Code runs on the laptop, inside your project folders, with your own Claude login.
Your phone is the remote control: you browse the code, send Claude a task, watch it work and
review what it changed.

```
 Samsung S26 (Work Anywhere app)  ──Tailscale──▶  Laptop: server.py → claude.exe, in NewProjects\
```

| App          | Laptop port | Phone address                               |
|--------------|-------------|---------------------------------------------|
| JobBot       | 8000        | https://abhisek.taila8570e.ts.net           |
| DB Console   | 8100        | https://abhisek.taila8570e.ts.net:8443      |
| Work Anywhere| 8200        | https://abhisek.taila8570e.ts.net:10000     |

Each app has its own server, so all three run on their own and side by side.

## Laptop
- Start: double-click `start.bat` (shows the QR code), or start it hidden at every login:
  `powershell -ExecutionPolicy Bypass -File install_autostart.ps1`
- The laptop must be on and awake: `powercfg /change standby-timeout-ac 0`
- Tailscale route (already done): `tailscale serve --bg --https=10000 8200`

## Phone (one time)
1. Tailscale app **on**.
2. Scan `data\connect_qr.png` (or open the App link printed by `start.bat`).
3. Chrome **⋮ → Add to Home screen → Install**.

## Using it
- **Top bar:** pick the project folder Claude works in, and see how much of your 5-hour Claude limit is used.
- **Claude tab:** type a task, choose what Claude may do, then press Send.
  - *Plan only*: Claude reads and proposes. Nothing changes.
  - *Edit files*: Claude may change files, but commands that need your approval are refused.
  - *Full access*: Claude may also run commands (tests, pip, git) without asking. Use it for real work.

  Tap a tool line to see its output. Messages in the same chat continue the same conversation.
  **☰ Chats** shows earlier conversations. **■ Stop** stops Claude straight away.
- **Files tab:** browse and read any file. 🔍 finds a file by name. *Ask Claude* starts a prompt about the open file.
- **Changes tab:** uncommitted git changes, and the diff of each file, so you can review Claude's work.

Only one task runs at a time, so two tasks never edit the same files.

## Security
Only Tailscale devices and this laptop can connect, and every request needs the token in
`config.json`. Delete the token there and restart to get a new one (then rescan the QR).
`config.json` and `data/` (chat history) are git-ignored.
