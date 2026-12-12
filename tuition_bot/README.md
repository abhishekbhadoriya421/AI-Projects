# AI Tuition

Your personal AI/ML tutor: short daily lessons, exercises and quizzes on your phone, powered by Claude.
The server runs on this laptop; progress lives in your local MySQL; passed topics are added to your resume
(the same resume JobBot uses to find and apply for jobs).

## Open it on your phone

    https://abhisek.taila8570e.ts.net:8700      (Tailscale on the phone)

First time: open the **login link** (run `show_login.bat` on the laptop for the link, QR code and access key).
Then Chrome menu ⋮ → **Install app**. The key is remembered on the phone.

First run asks for two things, once:
1. **MySQL root password**: creates database `tuition` + user `tutor` (only that database), then forgets the
   root password. Or double-click `setup_db.bat` on the laptop.
2. **Claude API key** (More → Tutor): create one at platform.claude.com → API keys. It needs a Console account
   with credits (separate from a claude.ai plan). Until a key works, the tutor uses the local Ollama model, which
   shares the GPU with JobBot and can take minutes per answer.

## How learning works

Learn tab: **▶ Today's lesson** → the tutor recaps yesterday, asks a warm-up on a weak area, teaches the current
topic in small parts (**Next**, **Simpler please**, **Exercise**). Ask any doubt in the box; paste code or errors.
When the topic is covered, tap **📝 Quiz**. Pass (70%+) → topic done, next topic starts, and if the topic carries a
🎓 skill it is added to your resume.

**Chat tools (made for coding in Termux on the phone):**
- **▶ Termux** on every Python code block copies one command; paste it in Termux and it saves the file
  (named by the code's `# file:` line) and runs it. **Copy** copies just the code.
- **📋 Paste output**: copy what Termux printed (long-press → Copy), tap the chip, add a question, send.
- **💡 Hint** (twice = stronger hint, three times = solution), **📱 Termux steps** (install + file + run + expected
  output for the current lesson), **Hinglish** (re-explains in Hinglish).
- After each answer: tap-able **quick replies**, **📋** copy, **🔊** read aloud, **↻** answer again.
- While it answers, the send button becomes **■ Stop**. **🎤** voice input (long-press for Hindi).
- More → Tutor → **Where I code**: phone on weekdays + laptop on weekends (default), always phone, or always laptop.
  On phone days the tutor uses `pkg install`, `savefig` + `termux-open` for plots, short lines, and marks heavy
  work as "🖥 Weekend laptop task".

**🎬 Videos** (Learn chip, Progress card, or any topic in Plan): hand-ranked YouTube tutorials for the topic, in
**English** and **हिंदी Hindi**. They play inside the app (or tap YouTube ↗ to open the YouTube app). Tap **Mark ✓**
when done: it counts as study time and the tutor knows you watched it ("💬 Ask a doubt about it" pre-fills the chat).
✕ hides a bad pick for good; **↻ Find new picks** searches again. Picks come from YouTube's public search (no key):
teaching channels first (✓ e.g. StatQuest, 3Blue1Brown, Krish Naik, CampusX, Corey Schafer, freeCodeCamp),
lesson-length videos, title must match the topic, newer videos for GenAI/cloud topics. The server fills in all
106 topics in the background (current topic first, one every 90 s) and refreshes unfinished topics after 45 days.

Memory: before every answer the server reads MySQL (current topic, last study day's notes and doubts, recent quiz
scores, weak areas, resume skills, JobBot's skills gap) and gives it to Claude. More → Memory shows exactly what.
Study notes for each day are written automatically after midnight.

## Resume + JobBot

- A skill is added only after a **passed quiz** (never for "mark done", never for future topics), because JobBot
  lets its AI claim only what the resume says.
- Saved through JobBot's API (`PUT /api/resume`, which keeps a backup in `job_bot/data/resume_backups/`), or
  directly to `job_bot/my_resume.md` (also backed up) if JobBot is off.
- Resume tab: skills earned (× to remove), coming up, "Employers want" (JobBot's skills gap), and
  "Add a project you built" (the tutor writes bullets from your own description; invented numbers are dropped;
  you review before saving).

## Folder

    tuition_bot/
    ├── server.py            FastAPI app (port 8400), API + web app, background jobs
    ├── tutor.py             Claude API (streaming, fallbacks, caching) + local Ollama fallback, prompts, quiz
    ├── db.py                MySQL: setup, pool, queries, memory snapshot
    ├── resume_link.py       resume editing + JobBot API link
├── videos.py            YouTube tutorial picks per topic (search, ranking, cache)
    ├── config.py            settings (data/settings.json) + encrypted secrets (data/secrets.json)
    ├── security.py          DPAPI secrets, Tailscale-only access, lockout
    ├── setup_db.py/.bat     one-time MySQL setup from the laptop
    ├── sql/schema.sql       tables + views
    ├── sql/seed_roadmap.sql 7 phases · 33 weeks · 106 topics
    ├── web/                 phone app (index.html, app.js, style.css, sw.js, manifest)
    ├── start_server.bat     run in a window      show_login.bat   login link/QR/key
    ├── install_autostart.ps1  start hidden at every Windows login (-Remove to undo)
    └── data/                token, settings, secrets, MySQL login, server.log (not in git)

## Database (`tuition`)

| table | what |
|---|---|
| study_plan | roadmap topics: phase, week, module, topic, status (pending/in_progress/completed), resume skill |
| daily_logs | per day + topic: topic learned, summary notes, doubts asked, minutes |
| quiz_scores | date, topic, score, total, percent, weak areas, questions + your answers |
| chat_messages | the tutor conversation |
| skills_earned | skills added to the resume (audit trail) |
| topic_videos | tutorial videos picked per topic (English/Hindi), watched / hidden marks |

Views `v_current_topic`, `v_progress`, `v_recent_quizzes`, `v_phase_progress` feed the tutor's memory.

## Safety

- The server listens on 127.0.0.1 only. Your phone reaches it through `tailscale serve` (HTTPS, your devices only).
- Every request needs the access key; 20 wrong keys from one device → locked out 15 minutes.
- Plain Wi-Fi (`http://192.168.x.x:8400`) is refused: it is unencrypted. To allow it anyway set
  `"allow_wifi": true` in data/settings.json (not recommended). Internet tunnels (ngrok, Cloudflare Tunnel,
  Tailscale Funnel) are refused unless `"allow_internet": true`; don't: Tailscale already gives you access from
  anywhere, privately.
- Claude key, MySQL password and access key are encrypted with your Windows login (DPAPI). A copy of data/ on
  OneDrive or another PC can't be read.
- New access key (logs out all phones): delete data/token.txt and restart.

## Run / restart

- Autostart is installed (Startup shortcut "AI Tuition"); it runs hidden, logs in data/server.log.
- Restart after code changes: stop the `pythonw server.py` process on port 8400, then
  `explorer.exe "<this folder>\start_server.bat"` (or log out/in).
- Tailscale mapping (set once, survives reboots): `tailscale serve --bg --https=8700 http://127.0.0.1:8400`

## Cost (Claude API)

Rough estimate at ~25 tutor messages a day with Claude Opus 5.5 (the default): about US$25/month. Claude Sonnet 5.5
is about half that; Claude Haiku 5.5 is well under $1/month but teaches less well. Change it in More → Tutor
(effort "low" also reduces cost). Prompt caching is on, so repeated context is billed at a fraction.
