# JobBot on your phone: setup and guide

Your laptop does all the work (Ollama, MySQL, job search, applying). Your phone is the remote
control: an app on the home screen that reaches the laptop from anywhere through Tailscale.

```
 Samsung S26 (JobBot app / Termux)  ──Tailscale──▶  Laptop: server.py + Ollama + MySQL
        anywhere: 4G/5G, any Wi-Fi                     at home, on 24/7
```

Nothing is deployed to the internet. Only your Tailscale devices can reach the laptop, and
every request also needs your access key. The key, your MySQL password and your Gmail app password are
**encrypted with your Windows account** (a copy of the files on OneDrive, a backup or another PC can't be
used). Plain Wi-Fi is **off** by default, and the internet (Tailscale Funnel, tunnels) is always refused.
More → **🔒 Security** shows all of this and lets you change it.

**Your app address:** `https://abhisek.taila8570e.ts.net`
(If you rename the laptop in Tailscale, run `tailscale serve reset` then `tailscale serve --bg 8000`,
and reinstall the app from the new address.)

---

## 1. One-time setup on the laptop

1. Install the requirements and the queue server (Redis):
   ```
   pip install -r requirements.txt
   python -m playwright install chromium
   winget install taizod1024.redis-windows-fork
   ```
   Redis is a community Windows build of Redis. You never start it yourself: the JobBot server starts
   it, on this laptop only (`127.0.0.1`), in memory only. Every task and step is stored in MySQL.
2. Start the server: double-click **`start_server.bat`**. It shows the QR code and the login link
   (later, to log in another device, double-click **`show_login.bat`**),
   starts Redis and opens a second console window, **JobBot workers**, where every step of the background
   work is printed. Closing that window is fine: the workers restart hidden (log in `data\logs\worker.log`).
   `watch.bat` opens a read-only console with the same live feed.
3. **Database:** open the app. The first time, it asks for your **MySQL root password** once and
   creates a database `jobbot` with its own MySQL user. The root password is not saved.
   (Or on the laptop: `python setup_db.py`.) Your old jobs, feedback and lessons are imported, and so is
   `data\carry_over.json` if it exists (a saved copy of all your data).
   **Moving to another MySQL later:** More → **Database** → *Move everything to another MySQL*. It copies
   every job, application, permission, email, task and AI call, then switches over.
4. **Keep it running 24/7:** `powershell -ExecutionPolicy Bypass -File install_autostart.ps1`
   (starts hidden at every login, logs in `data\server.log`) and stop the laptop sleeping when plugged in:
   `powercfg /change standby-timeout-ac 0`.
5. **Optional, to apply by email:** More → **Email account** (see *Applying by email* below).

## 2. On the phone

1. Tailscale app **on**, then scan the QR code from `show_login.bat` (it opens
   `https://abhisek.taila8570e.ts.net/#login=…`; the key after `#` never reaches any server or log).
2. Chrome menu **⋮ → Install app**.

---

## What JobBot does now

### Nothing happens without your permission
**More → Permissions** shows what JobBot may do by itself, as switches you can turn off:
searching on the schedule, letting the local AI analyse new jobs, tailoring resumes for the best
matches, and letting the AI answer open questions on forms. These **always ask you**:
- applying to a job (you tick the permission box for the jobs you picked);
- submitting a filled form in *check first* mode (you see the screenshot first);
- sending an email (you approve the exact email; any change afterwards needs a new approval);
- adding search keywords the AI suggests.

Every decision (given, refused or taken back) is stored in MySQL (`approvals`) with the device it came
from, and listed under the switches.

### Waiting for you: the To-do tab
Home shows **N things ready for your OK**, and the **✅ To-do** tab lists them: forms to submit (with the
screenshot), questions the bot couldn't answer, emails to approve, replies, keyword suggestions. Approve,
submit or skip right there. Nothing in that list goes ahead until you act on it.

Home also has a **Get set up** checklist (profile, Gmail, auto-apply…) and your funnel
(matched → applying → applied → interview → offer).

### Auto-apply (off until you turn it on)
More → **Permissions** → *Auto-apply*. After every search JobBot prepares applications for your best
matches (score at least 75, at most 5 per search; change both in Settings → Apply profile): it fills the
form and waits for your **Submit**, or drafts the email to HR and waits for your **Approve**. Jobs on sites
that need your login (LinkedIn, Naukri…) get a referral search instead. It never applies twice to the same
job and never sends an email without your approval. *Auto-submit* (a second switch, off) lets it submit
forms without the screenshot step. Home → **Prepare applications now** runs it at once.

### See everything: the Live tab
- **Workers:** what each background worker is doing right now, and its current step.
- **Queues:** how many tasks wait, per kind of work.
- **Live feed:** every step and every AI call as it happens. Tap a line to open its task.
- **Task:** all its steps with timings, and every **AI call**: the exact prompt, the answer, tokens and
  speed. More → **AI calls** lists them all.
- **⏸ Pause** stops new work starting; **Cancel** on a task stops it within about a second, even in the
  middle of an AI answer. *Workers: how many run at once* changes the number of parallel workers.

Several tasks run at the same time: searches on 4 workers, forms in 2 browsers, emails, and one AI task
(the GPU has room for one model). The first analysis starts while the searches are still running.

### Automatic search every 5 hours
Searches the job sites, skips jobs you've already seen, and for **every new job** writes:
- a **summary** of the job (role, stack, seniority, location, salary if given)
- a **fit score** and your **shortlist chance** (with the reason)
- the **resume changes** that would make your resume fit that job, using only facts you already have
- the **skills** you'd need to learn for it

Jobs that ask for far more experience than you have (3+ years more, set in Settings) are skipped
without using the AI. The best matches get a tailored resume (PDF + DOCX) and cover letter.
Home shows **Latest results** after every run. Change the interval in Settings (0 = off).

### Apply for you, only with your permission
- **One job:** open it → **📤 Apply for me**.
- **Bulk:** Jobs → **☑ Select** → tick jobs → **📤 Apply**.

A sheet shows exactly what will be sent (name, email, phone, LinkedIn, tailored resume, cover letter)
and nothing happens until you tick **"I give JobBot permission…"**. Then for each job the laptop opens
the application form in a hidden browser and fills it.

| Mode | What happens |
|---|---|
| **Show me each form first** (default) | It fills the form and stops. You see a screenshot and tap **✅ Submit application**. |
| **Submit directly** | It fills and submits. |

It never solves CAPTCHAs, never logs in to LinkedIn/Naukri/Workday, and never invents answers.
Questions it can't answer honestly come back as **🙋 needs you**: type the answers in the app (it can
remember them for next time) and it fills the form again, or tap **Open form ↗** and finish yourself.
At most 15 applications are submitted per day (Settings).

**Before your first bulk apply:** Settings → **Apply profile**: notice period, expected salary, and
common answers such as `sponsorship = No`, `relocate = Yes`.

Before applying, each job shows **how** it can be applied to: a form JobBot can fill, an email address the
posting gives, or *apply yourself* (LinkedIn, Naukri, Workday and other sites that need your login are
never automated; they are listed for you with the link).

### Applying by email
Some postings say "send your CV to jobs@company.com". For those, the AI writes a short email from your
resume and the posting, and JobBot attaches your tailored resume PDF. Then it waits:
1. You read it in the app (**Waiting for you → Read & approve**) and change anything.
2. **Approve** records your permission with a fingerprint of that exact email (recipient, subject, text,
   attachments). If anything changes afterwards, it is not sent until you approve again.
3. The email goes out from **your own mailbox**, so a copy is in your Sent folder.

Set it up once in More → **Email account**: your Gmail address and a Google **app password**
(Google Account → Security → 2-Step Verification → App passwords). The password stays on the laptop,
encrypted (`data\mail.json`). If you change the mail server or address, the saved password is removed
(it is only ever sent to the server you typed it for): enter it again. *Send me a test email* sends only to yourself. Emails count toward the daily limit.
The AI never adds skills or numbers that aren't in your resume: sentences that do are removed, and the
record of the application says which.

### The record of each application
Open a job → the application → **📜 Full application trace**: every step JobBot took for you (pages
opened, each field filled and where the value came from, AI answers, screenshots, the submit and the
site's confirmation, or the email and its sending), every permission you gave for it, and its background
tasks. **⬇ Download JSON** saves the same record. It is stored in MySQL (`applications.trace`).

### Skills to study
The **Skills** tab counts the skills recent jobs ask for that your resume doesn't have (weighted toward
jobs you nearly match) and, once a day, writes a study plan: what to start with, a small project that
builds on your existing projects, and roughly how many hours.

### Everything is saved in MySQL
Database `jobbot`: `jobs` (every job with its analysis), `job_events` (each job's history: found,
scored, tailored, approved, submitted…), `runs`, `logs` (every log line of every run), `applications`
(with the step-by-step `trace`), `tasks` (every background task and its steps), `llm_calls` (every AI
prompt and answer), `approvals` (your decisions), `emails`, `feedback`, `lessons`, `skill_reports`,
`train_runs`. In the app: **More → History & logs**, the **Live** tab, and the **History** tab on each job.

### jobbot-mini: a model trained on this laptop
**More → My mini model.** A small model (SmolLM2-360M) **fine-tuned on your GTX 1650** from the big
model's analyses of your jobs, leaving out scores you marked 👎. It rates a job in about a second, so
once you switch it on it **pre-screens** new jobs and the big model only analyses the promising ones.
- Needs 40 analysed jobs (the automatic search collects them in a day or two).
- Only trains when you press **Train** and confirm. It downloads the base model once (~0.7 GB) and
  takes about 10–40 minutes; the AI and form workers pause meanwhile (the GPU can't do both).
- Needs about **2 GB of free RAM**: close VS Code and other heavy apps first. With less, training stops
  with a memory error and nothing else is affected.
- After training you see how close it is to the big model on jobs it hasn't seen. You decide whether
  to switch pre-screening on.

The other learning (👍/👎, edits → lessons you approve) works as before in **More → Learning**.

---

## Coding from your phone

### Option A: the Code tab (no Termux needed)
- **📁 Files:** browse the project, open a file in the editor (syntax highlighting), **💾 Save**
  straight to the laptop, create / rename / delete files, **▶ Run** a Python file.
- **⌨️ Shell:** run commands on the laptop in the project folder (PowerShell, Git Bash or cmd):
  `git status`, `git add -A; git commit -m "msg"; git push`, `pip install …`, `python main.py test`.
  No interactive prompts.
- **↻ Restart server** after you change the server's code; the app reconnects by itself.

For safety the Code tab only works through Tailscale (the `https://…ts.net` address) or on the laptop,
never over plain Wi-Fi. It never shows or opens the files holding your key and passwords, and every save,
delete and command is in your decision log. Turn it off in More → **Security**.

### Option B: Termux
Same project, from the phone's terminal. In Termux:
```
pkg install python
```
Copy `termux/jobbot.py` to the phone (open it in the Code tab and copy it, or `git clone` your repo),
then:
```
python jobbot.py login http://100.84.239.121:8000 <your token>
python jobbot.py status
python jobbot.py chat                 # talk to your Ollama model
python jobbot.py run                  # start a job search and follow the log
python jobbot.py jobs applying
python jobbot.py sh "git status"      # any command, runs on the laptop
python jobbot.py edit agent.py        # opens in nano, saves back to the laptop
python jobbot.py pull config.yaml / push file.py
```
Use the laptop's Tailscale IP (`100.84.239.121`) in Termux: its DNS doesn't always resolve
`*.ts.net` names. The Tailscale app must be on.

To run git on the phone itself instead: `pkg install git`, `git clone` your GitHub repo, edit, push,
then **Shell → git pull** on the laptop.

---

## Troubleshooting

| Problem | Fix |
|---|---|
| "Can't reach your laptop" | Laptop on and awake? Tailscale on (both)? Server running (`data\server.log`)? |
| App opens the database setup | MySQL not set up yet, or the `MySQL94` service is stopped (Windows Services) |
| "Ollama off" | Start the Ollama app on the laptop |
| Asked to log in again | Double-click `show_login.bat` on the laptop and scan the QR code |
| Lost a phone or shared the key | More → **Security** → **New key**: every other device is logged out |
| "Not allowed from this network" | You opened the Wi-Fi `http://192.168…` / `http://10…` address: use `https://…ts.net`, or allow Wi-Fi in More → Security |
| "Too many wrong keys" | That device typed a wrong key 20 times: wait 15 minutes, or restart the server |
| Gmail / database "can't read the saved password" | The files were copied from another PC or Windows user: enter the password again (More → Email account / Database) |
| An application keeps "needing you" | The form has a CAPTCHA, a login or custom widgets: tap **Open form ↗** and finish it yourself |
| A run is slow | Normal: 20–45 s per analysed job on the GPU, 1–2 min per tailored job. If it's minutes per job, the model isn't fully on the GPU: check `num_gpu: 99` in `config.yaml` and that nothing else uses the GPU |
| Live says "Queue (Redis) not running" | `winget install taizod1024.redis-windows-fork`, then restart the server (it starts Redis itself) |
| Workers say "paused" | Someone tapped ⏸ Pause on Live (tap Resume), or the GPU is training jobbot-mini |
| "Can't reach the database" | The MySQL service is stopped (Windows Services → `MySQL94` → Start), or set up / move the database: More → Database |
| An email wasn't sent: "changed after you approved it" | Something changed the email after your approval. Read it again and approve it |
